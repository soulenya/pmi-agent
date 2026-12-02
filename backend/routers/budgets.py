"""Budgets API — personal Drive-backed budgets (two surfaces, one ledger).

The Google Sheet is the system of record; these endpoints write through to
it and serve the refreshed mirror. User writes from this API are always
allowed — the per-budget `gerry_write_enabled` flag gates only the AGENT's
tool writes (Phase 2). NOT an official budget center.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from dependencies import get_current_user
from models.db.budget import Budget, BudgetFolder, BudgetReference
from models.db.task import Project
from models.db.user import User
from services import budget_estimate_service, budget_folder_service, budget_service
from services.budget_folder_service import BudgetFolderError, folder_extracted_total
from services.budget_service import BudgetError
from services.projects.access import resolve_role, role_at_least

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/budgets", tags=["budgets"])

# An invoice is a page or two. Anything this size is a mistake, and reading it
# would cost an OCR round-trip to find that out.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


# ── Schemas ──────────────────────────────────────────────────────────────


class BudgetCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    allotment: float | None = Field(None, ge=0)
    currency: str = Field("USD", max_length=8)
    categories: list[str] = Field(default_factory=list)


class BudgetLink(BaseModel):
    file_id: str = Field(..., min_length=10, max_length=500)


class BudgetMirror(BaseModel):
    """An already-created sheet, copied to where the project lives.

    The hub has no Google account, so it cannot make a sheet or read one. The
    desktop does both with the owner's credentials and sends the result here.
    """

    title: str = Field(..., min_length=1, max_length=200)
    drive_file_id: str = Field(..., min_length=10, max_length=255)
    drive_url: str = Field("", max_length=1000)
    allotment: float | None = Field(None, ge=0)
    currency: str = Field("USD", max_length=8)
    external_readonly: bool = False
    cached_ledger: list = Field(default_factory=list)
    cached_categories: list = Field(default_factory=list)
    cached_summary: dict = Field(default_factory=dict)
    cached_estimate: list = Field(default_factory=list)


class BudgetUpdate(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=200)
    allotment: float | None = Field(None, ge=0)
    clear_allotment: bool = False
    gerry_write_enabled: bool | None = None
    gmail_check_enabled: bool | None = None
    project_id: uuid.UUID | None = None
    clear_project: bool = False


class FolderLink(BaseModel):
    kind: str = Field(..., pattern="^(invoice|receipt)$")
    ref: str = Field(..., min_length=10, max_length=500)


class FolderUpdate(BaseModel):
    auto_scan: bool | None = None


class DriveIntake(BaseModel):
    """One Drive file to read: a pasted link or ID, or a pick from a linked
    folder's listing (``folder_row_id`` says which)."""

    ref: str = Field(..., min_length=10, max_length=1000)
    folder_row_id: uuid.UUID | None = None


class ReferenceCreate(BaseModel):
    ref_budget_id: uuid.UUID
    include_as_entry: bool = False


class OdooCompareBody(BaseModel):
    dataset: str = Field("invoices", pattern="^(invoices|sales|purchases|customers|bank_balances)$")
    search: str = Field("", max_length=200)


class FolderOut(BaseModel):
    id: uuid.UUID
    kind: str
    folder_id: str
    folder_name: str
    folder_url: str
    auto_scan: bool
    last_scan_at: datetime | None
    files_scanned: int = 0
    extracted_total: float = 0.0

    @classmethod
    def from_row(cls, f: BudgetFolder) -> "FolderOut":
        return cls(
            id=f.id, kind=f.kind, folder_id=f.folder_id, folder_name=f.folder_name,
            folder_url=f.folder_url, auto_scan=f.auto_scan, last_scan_at=f.last_scan_at,
            files_scanned=len(f.scanned_files or {}),
            extracted_total=folder_extracted_total(f),
        )


#: Spent / Allocated / Collected / Expected. Blank means Spent.
EntryStatus = Literal["Spent", "Allocated", "Collected", "Expected"]


class EntryCreate(BaseModel):
    date: str = Field("", max_length=20)
    description: str = Field(..., min_length=1, max_length=300)
    category: str = Field("", max_length=100)
    amount: float
    note: str = Field("", max_length=500)
    status: EntryStatus = "Spent"


class EntryExpected(BaseModel):
    description: str = ""
    amount: float | None = None


class EntryUpdate(BaseModel):
    expected: EntryExpected
    date: str | None = None
    description: str | None = Field(None, max_length=300)
    category: str | None = Field(None, max_length=100)
    amount: float | None = None
    note: str | None = Field(None, max_length=500)
    status: EntryStatus | None = None


class EntryDelete(BaseModel):
    expected: EntryExpected


EstimateKind = Literal["Labor", "Materials", "Travel", "Subcontract", "Other"]


class EstimateLineCreate(BaseModel):
    phase: str = Field("", max_length=100)
    kind: EstimateKind = "Other"
    description: str = Field(..., min_length=1, max_length=300)
    qty: float | None = Field(None, ge=0)
    unit_cost: float | None = None
    amount: float | None = None
    note: str = Field("", max_length=500)
    category: str = Field("", max_length=100)


class EstimateLineExpected(BaseModel):
    description: str = ""


class EstimateLineUpdate(BaseModel):
    expected: EstimateLineExpected
    phase: str | None = Field(None, max_length=100)
    kind: EstimateKind | None = None
    description: str | None = Field(None, min_length=1, max_length=300)
    qty: float | None = Field(None, ge=0)
    unit_cost: float | None = None
    amount: float | None = None
    note: str | None = Field(None, max_length=500)
    category: str | None = Field(None, max_length=100)


class EstimateLineDelete(BaseModel):
    expected: EstimateLineExpected


class CategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    cap: float | None = Field(None, ge=0)


class EstimateRates(BaseModel):
    mode: Literal["Simple", "Cost build-up"] | None = None
    fringe_pct: float | None = Field(None, ge=0, le=1000)
    overhead_pct: float | None = Field(None, ge=0, le=1000)
    ga_pct: float | None = Field(None, ge=0, le=1000)
    fee_pct: float | None = Field(None, ge=0, le=1000)
    contingency_pct: float | None = Field(None, ge=0, le=1000)


class EstimateCommit(BaseModel):
    set_allotment: bool = True
    force: bool = False


class BudgetOut(BaseModel):
    id: uuid.UUID
    title: str
    drive_file_id: str
    drive_url: str
    allotment: float | None
    currency: str
    project_id: uuid.UUID | None = None
    gerry_write_enabled: bool
    gmail_check_enabled: bool = False
    external_readonly: bool
    cached_summary: dict
    cached_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class BudgetDetailOut(BudgetOut):
    cached_ledger: list = []
    cached_categories: list = []
    cached_estimate: list = []
    folders: list[FolderOut] = []
    references: list[dict] = []


# ── Helpers ──────────────────────────────────────────────────────────────


async def _get_owned(db: AsyncSession, budget_id: uuid.UUID, user_id: uuid.UUID) -> Budget:
    b = (
        await db.execute(
            select(Budget).where(Budget.id == budget_id, Budget.user_id == user_id)
        )
    ).scalar_one_or_none()
    if b is None:
        raise HTTPException(404, "Budget not found")
    return b


async def _budget_folders(db: AsyncSession, budget_id: uuid.UUID) -> list[BudgetFolder]:
    return list(
        (
            await db.execute(
                select(BudgetFolder)
                .where(BudgetFolder.budget_id == budget_id)
                .order_by(BudgetFolder.created_at)
            )
        ).scalars()
    )


async def _detail_out(db: AsyncSession, budget: Budget) -> BudgetDetailOut:
    out = BudgetDetailOut.model_validate(budget)
    out.folders = [FolderOut.from_row(f) for f in await _budget_folders(db, budget.id)]
    try:
        out.references = await budget_service.sync_budget_references(db, budget)
        out.cached_ledger = budget.cached_ledger or []
        out.cached_summary = budget.cached_summary or {}
        await db.commit()  # ref-row sync writes through to the sheet + mirror
    except Exception:  # noqa: BLE001 — references must never break the read
        logger.exception("Reference sync failed for %s", budget.id)
    return out


# ── Endpoints ────────────────────────────────────────────────────────────


@router.get("", response_model=list[BudgetOut])
async def list_budgets(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[BudgetOut]:
    rows = (
        await db.execute(
            select(Budget)
            .where(Budget.user_id == current_user.id)
            .order_by(desc(Budget.updated_at))
        )
    ).scalars()
    return [BudgetOut.model_validate(b) for b in rows]


@router.post("", response_model=BudgetDetailOut, status_code=status.HTTP_201_CREATED)
async def create_budget(
    body: BudgetCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    try:
        budget = await budget_service.create_budget(
            db, current_user.id, body.title, body.allotment, body.currency, body.categories
        )
    except BudgetError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.post("/link", response_model=BudgetDetailOut, status_code=status.HTTP_201_CREATED)
async def link_budget(
    body: BudgetLink,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    try:
        budget = await budget_service.link_external_budget(db, current_user.id, body.file_id)
    except BudgetError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.post("/mirror", response_model=BudgetDetailOut, status_code=status.HTTP_201_CREATED)
async def mirror_budget(
    body: BudgetMirror,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    """Register a sheet made elsewhere, and keep its figures up to date.

    Google is never called here, so this works on the hub. Repeating the call
    for the same sheet refreshes the stored copy instead of making a second one.
    """
    budget = (
        await db.execute(
            select(Budget).where(
                Budget.user_id == current_user.id,
                Budget.drive_file_id == body.drive_file_id,
            )
        )
    ).scalar_one_or_none()
    if budget is None:
        budget = Budget(user_id=current_user.id, drive_file_id=body.drive_file_id)
        db.add(budget)
    budget.title = body.title.strip()[:200]
    budget.drive_url = body.drive_url
    budget.allotment = body.allotment
    budget.currency = body.currency
    budget.external_readonly = body.external_readonly
    budget.cached_ledger = body.cached_ledger
    budget.cached_categories = body.cached_categories
    budget.cached_summary = body.cached_summary
    budget.cached_estimate = body.cached_estimate
    budget.cached_at = datetime.now(timezone.utc)
    await db.flush()
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.get("/{budget_id}", response_model=BudgetDetailOut)
async def get_budget(
    budget_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    # Two-surface contract: every read checks Drive's modifiedTime so edits
    # made directly in Google Sheets appear here without manual action.
    try:
        await budget_service.refresh_budget(db, budget)
        await db.commit()
    except BudgetError:
        logger.warning("Budget %s refresh failed; serving cache", budget_id)
    return await _detail_out(db, budget)


@router.post("/{budget_id}/refresh", response_model=BudgetDetailOut)
async def refresh_budget(
    budget_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        await budget_service.refresh_budget(db, budget, force=True)
    except BudgetError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.patch("/{budget_id}", response_model=BudgetDetailOut)
async def update_budget(
    budget_id: uuid.UUID,
    body: BudgetUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    if body.gerry_write_enabled is not None:
        budget.gerry_write_enabled = body.gerry_write_enabled
    if body.gmail_check_enabled is not None:
        budget.gmail_check_enabled = body.gmail_check_enabled
    if body.clear_project:
        budget.project_id = None
    elif body.project_id is not None:
        # Attaching shows the budget to everyone on the project, so the person
        # doing it has to be entitled to work there.
        project = (
            await db.execute(select(Project).where(Project.id == body.project_id))
        ).scalar_one_or_none()
        if project is None:
            raise HTTPException(404, "Project not found")
        role = await resolve_role(db, project, current_user.id)
        if role is None or not role_at_least(role, "editor"):
            raise HTTPException(403, "You cannot add a budget to that project.")
        budget.project_id = project.id
    try:
        if body.title or body.allotment is not None or body.clear_allotment:
            await budget_service.update_settings(
                db,
                budget,
                title=body.title,
                allotment=(None if body.clear_allotment else (body.allotment if body.allotment is not None else ...)),
            )
    except BudgetError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return await _detail_out(db, budget)


@router.delete("/{budget_id}")
async def unlink_budget(
    budget_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Unlink from Little Gerry. The spreadsheet on Drive is NEVER deleted —
    the user keeps full ownership of their data."""
    budget = await _get_owned(db, budget_id, current_user.id)
    url = budget.drive_url
    await db.delete(budget)
    await db.commit()
    return {"unlinked": str(budget_id), "sheet_kept_at": url}


@router.post("/{budget_id}/entries", response_model=BudgetDetailOut, status_code=201)
async def add_entry(
    budget_id: uuid.UUID,
    body: EntryCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        await budget_service.add_entry(
            db,
            budget,
            date=body.date or datetime.now().strftime("%Y-%m-%d"),
            description=body.description,
            amount=body.amount,
            category=body.category,
            note=body.note,
            source="user",
            status=body.status,
        )
    except BudgetError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.patch("/{budget_id}/entries/{row_index}", response_model=BudgetDetailOut)
async def update_entry(
    budget_id: uuid.UUID,
    row_index: int,
    body: EntryUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    fields = {
        k: v
        for k, v in {
            "date": body.date, "description": body.description,
            "category": body.category, "amount": body.amount, "note": body.note,
            "status": body.status,
        }.items()
        if v is not None
    }
    if not fields:
        raise HTTPException(422, "Nothing to update.")
    try:
        await budget_service.update_entry(
            db, budget, row_index, body.expected.model_dump(), fields
        )
    except BudgetError as exc:
        raise HTTPException(409, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.post("/{budget_id}/entries/{row_index}/delete", response_model=BudgetDetailOut)
async def delete_entry(
    budget_id: uuid.UUID,
    row_index: int,
    body: EntryDelete,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        await budget_service.delete_entry(db, budget, row_index, body.expected.model_dump())
    except BudgetError as exc:
        raise HTTPException(409, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


# ── Categories ───────────────────────────────────────────────────────────────────


@router.post("/{budget_id}/categories", response_model=BudgetDetailOut, status_code=201)
async def add_category(
    budget_id: uuid.UUID,
    body: CategoryCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    """A new row on the sheet's Categories tab, for the dropdowns to offer."""
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        await budget_service.add_category(db, budget, body.name, body.cap)
    except BudgetError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


# ── Estimate (the plan before the money) ─────────────────────────────────


@router.post("/{budget_id}/estimate/lines", response_model=BudgetDetailOut, status_code=201)
async def add_estimate_line(
    budget_id: uuid.UUID,
    body: EstimateLineCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        await budget_estimate_service.add_line(db, budget, **body.model_dump())
    except BudgetError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.patch("/{budget_id}/estimate/lines/{row_index}", response_model=BudgetDetailOut)
async def update_estimate_line(
    budget_id: uuid.UUID,
    row_index: int,
    body: EstimateLineUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    fields = {k: v for k, v in body.model_dump(exclude={"expected"}, exclude_unset=True).items()}
    if not fields:
        raise HTTPException(422, "Nothing to update.")
    try:
        await budget_estimate_service.update_line(
            db, budget, row_index, body.expected.model_dump(), fields
        )
    except BudgetError as exc:
        raise HTTPException(409, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.post("/{budget_id}/estimate/lines/{row_index}/delete", response_model=BudgetDetailOut)
async def delete_estimate_line(
    budget_id: uuid.UUID,
    row_index: int,
    body: EstimateLineDelete,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        await budget_estimate_service.delete_line(db, budget, row_index, body.expected.model_dump())
    except BudgetError as exc:
        raise HTTPException(409, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.patch("/{budget_id}/estimate/rates", response_model=BudgetDetailOut)
async def update_estimate_rates(
    budget_id: uuid.UUID,
    body: EstimateRates,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BudgetDetailOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        await budget_estimate_service.update_rates(db, budget, **body.model_dump())
    except BudgetError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return BudgetDetailOut.model_validate(budget)


@router.post("/{budget_id}/estimate/commit")
async def commit_estimate(
    budget_id: uuid.UUID,
    body: EstimateCommit,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Turn the estimate into Allocated ledger rows (and, by default, the allotment)."""
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        result = await budget_estimate_service.commit(
            db, budget, set_allotment=body.set_allotment, force=body.force
        )
    except BudgetError as exc:
        raise HTTPException(409, str(exc))
    await db.commit()
    return {**result, "budget": BudgetDetailOut.model_validate(budget).model_dump(mode="json")}


# ── Linked folders (Phase 6 — read-only to Gerry) ─────────────────────


@router.post("/{budget_id}/folders", response_model=FolderOut, status_code=201)
async def link_folder(
    budget_id: uuid.UUID,
    body: FolderLink,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FolderOut:
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        folder = await budget_folder_service.link_folder(db, budget, body.kind, body.ref)
    except BudgetFolderError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return FolderOut.from_row(folder)


@router.patch("/{budget_id}/folders/{folder_row_id}", response_model=FolderOut)
async def update_folder(
    budget_id: uuid.UUID,
    folder_row_id: uuid.UUID,
    body: FolderUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FolderOut:
    await _get_owned(db, budget_id, current_user.id)
    folder = (
        await db.execute(
            select(BudgetFolder).where(
                BudgetFolder.id == folder_row_id, BudgetFolder.budget_id == budget_id
            )
        )
    ).scalar_one_or_none()
    if folder is None:
        raise HTTPException(404, "Linked folder not found")
    if body.auto_scan is not None:
        folder.auto_scan = body.auto_scan
    await db.commit()
    return FolderOut.from_row(folder)


@router.delete("/{budget_id}/folders/{folder_row_id}")
async def unlink_folder(
    budget_id: uuid.UUID,
    folder_row_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Unlink only — the Drive folder and its files are never touched."""
    await _get_owned(db, budget_id, current_user.id)
    folder = (
        await db.execute(
            select(BudgetFolder).where(
                BudgetFolder.id == folder_row_id, BudgetFolder.budget_id == budget_id
            )
        )
    ).scalar_one_or_none()
    if folder is None:
        raise HTTPException(404, "Linked folder not found")
    await db.delete(folder)
    await db.commit()
    return {"unlinked": str(folder_row_id)}


@router.post("/{budget_id}/folders/{folder_row_id}/scan")
async def scan_folder(
    budget_id: uuid.UUID,
    folder_row_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """One read-only scan pass (capped per call). New extractable documents
    become accept/dismiss suggestions — nothing is written without consent."""
    budget = await _get_owned(db, budget_id, current_user.id)
    folder = (
        await db.execute(
            select(BudgetFolder).where(
                BudgetFolder.id == folder_row_id, BudgetFolder.budget_id == budget_id
            )
        )
    ).scalar_one_or_none()
    if folder is None:
        raise HTTPException(404, "Linked folder not found")
    try:
        summary = await budget_folder_service.scan_folder(db, budget, folder)
    except BudgetFolderError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return summary


# ── Finding invoices: the inbox, and documents handed over by hand ────


@router.post("/{budget_id}/gmail-scan")
async def gmail_scan(
    budget_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Look through the inbox for invoices right now, rather than waiting for
    the daily pass. Findings are suggestions; nothing is filed or logged.

    ``more`` says the check stopped at its limit and another call carries on;
    ``unread`` says it stopped at an email it could not read and will retry.
    """
    budget = await _get_owned(db, budget_id, current_user.id)
    try:
        found = await budget_folder_service.gmail_check_budget(db, budget)
    except BudgetFolderError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return found


@router.post("/{budget_id}/invoices/upload", status_code=201)
async def upload_invoice(
    budget_id: uuid.UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Read one invoice supplied by hand and propose it for the ledger.

    The file is read and discarded — only the extracted figures are kept, as
    a suggestion the owner still has to accept.
    """
    budget = await _get_owned(db, budget_id, current_user.id)
    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "That file is larger than 20 MB.")
    try:
        result = await budget_folder_service.intake_upload(
            db,
            budget,
            filename=file.filename or "invoice",
            data=data,
            mime=file.content_type or "",
        )
    except BudgetFolderError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return result


@router.post("/{budget_id}/invoices/from-drive", status_code=201)
async def intake_from_drive(
    budget_id: uuid.UUID,
    body: DriveIntake,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Read one invoice picked off Drive and propose it for the ledger."""
    budget = await _get_owned(db, budget_id, current_user.id)
    folder = None
    if body.folder_row_id is not None:
        folder = next(
            (f for f in await _budget_folders(db, budget.id) if f.id == body.folder_row_id), None
        )
        if folder is None:
            raise HTTPException(404, "Folder not found")
    try:
        result = await budget_folder_service.intake_drive_file(
            db, budget, ref=body.ref, folder=folder
        )
    except BudgetFolderError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return result


@router.get("/{budget_id}/folders/{folder_row_id}/files")
async def list_folder_files(
    budget_id: uuid.UUID,
    folder_row_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    """What is in a linked folder, and what the scans made of each file."""
    budget = await _get_owned(db, budget_id, current_user.id)
    folder = next((f for f in await _budget_folders(db, budget.id) if f.id == folder_row_id), None)
    if folder is None:
        raise HTTPException(404, "Folder not found")
    try:
        return await budget_folder_service.list_folder_files(folder)
    except BudgetFolderError as exc:
        raise HTTPException(400, str(exc))


# ── Cross-budget references ─────────────────────────────────────


@router.post("/{budget_id}/references", status_code=201)
async def add_reference(
    budget_id: uuid.UUID,
    body: ReferenceCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    budget = await _get_owned(db, budget_id, current_user.id)
    if body.ref_budget_id == budget_id:
        raise HTTPException(400, "A budget can't reference itself.")
    await _get_owned(db, body.ref_budget_id, current_user.id)  # 404 if not yours
    if body.include_as_entry and budget.external_readonly:
        raise HTTPException(
            400,
            "This budget is a read-only linked sheet — it can show references "
            "but Gerry can't write a line item into it.",
        )
    dup = (
        await db.execute(
            select(BudgetReference).where(
                BudgetReference.budget_id == budget_id,
                BudgetReference.ref_budget_id == body.ref_budget_id,
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(409, "That budget is already referenced.")
    if await budget_service.check_reference_cycle(db, budget_id, body.ref_budget_id):
        raise HTTPException(400, "That reference would create a circle of budgets referencing each other.")
    db.add(
        BudgetReference(
            budget_id=budget_id,
            ref_budget_id=body.ref_budget_id,
            include_as_entry=body.include_as_entry,
        )
    )
    await db.flush()
    try:
        await budget_service.sync_budget_references(db, budget)
    except Exception:  # noqa: BLE001
        logger.exception("Initial reference sync failed for %s", budget_id)
    await db.commit()
    return {"linked": str(body.ref_budget_id)}


@router.delete("/{budget_id}/references/{reference_id}")
async def remove_reference(
    budget_id: uuid.UUID,
    reference_id: uuid.UUID,
    remove_row: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    budget = await _get_owned(db, budget_id, current_user.id)
    ref = (
        await db.execute(
            select(BudgetReference).where(
                BudgetReference.id == reference_id,
                BudgetReference.budget_id == budget_id,
            )
        )
    ).scalar_one_or_none()
    if ref is None:
        raise HTTPException(404, "Reference not found")
    row_removed = False
    if remove_row and ref.include_as_entry and not budget.external_readonly:
        row_removed = await budget_service.remove_reference_row(db, budget, ref.ref_budget_id)
    await db.delete(ref)
    await db.commit()
    return {"removed": str(reference_id), "row_removed": row_removed}


# ── Odoo cross-check (advisory, read-only) ───────────────────────────


@router.post("/{budget_id}/odoo-compare")
async def odoo_compare(
    budget_id: uuid.UUID,
    body: OdooCompareBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Advisory side-by-side of this budget vs live ERP data. Read-only;
    a cross-check, never a reconciliation — the two track different things."""
    from services import erp

    budget = await _get_owned(db, budget_id, current_user.id)
    conn = await erp.load_connection(db, current_user.id)
    if conn is None:
        if erp.default_key() == "odoo":
            raise HTTPException(400, "Odoo is not connected — connect it on the Odoo page first.")
        raise HTTPException(400, erp.NOT_CONNECTED)
    provider = erp.provider_for(conn)
    label = provider.label
    try:
        await budget_service.refresh_budget(db, budget)
        await db.commit()
    except BudgetError:
        pass  # the cached side still makes an honest comparison

    s = budget.cached_summary or {}
    result: dict = {
        "budget": {
            "title": budget.title,
            "total_spent": s.get("total_spent", 0),
            "allotment": s.get("allotment"),
            "remaining": s.get("remaining"),
            "entry_count": s.get("entry_count", 0),
            "currency": budget.currency,
        },
        "advisory": (
            "Advisory only: a personal ledger and ERP data track different "
            "things and may legitimately differ (timing, scope, untracked items)."
        ),
    }
    try:
        if body.dataset == "bank_balances":
            data = await provider.bank_balances(conn)
            result["odoo"] = {
                "label": "Bank & cash balances",
                "total": data.get("total", 0),
                "count": len(data.get("accounts", [])),
                "rows": [
                    f"{a['journal']} ({a['type']}): {a['balance']:,.2f}"
                    for a in data.get("accounts", [])[:10]
                ],
                "currency": data.get("currency", ""),
            }
        else:
            search = body.search.strip() or budget.title
            data = await provider.search_read(conn, body.dataset, search, 100)
            rows = data.get("rows", [])
            total = 0.0
            has_amounts = "amount_total" in data.get("fields", [])
            for row in rows:
                try:
                    total += float(row.get("amount_total") or 0)
                except (TypeError, ValueError):
                    continue
            result["odoo"] = {
                "label": data.get("label", body.dataset),
                "search": search,
                "total": round(total, 2) if has_amounts else None,
                "count": len(rows),
                "rows": [
                    " | ".join(provider.field_text(row.get(f)) or "—" for f in data.get("fields", []))
                    for row in rows[:10]
                ],
            }
        result["odoo"]["provider"] = provider.key
        result["odoo"]["provider_label"] = label
    except erp.ErpError as exc:
        msg = str(exc)
        if "doesn't exist" in msg:
            raise HTTPException(400, f"{label} doesn't have the {body.dataset} module installed — try another dataset.")
        raise HTTPException(400, f"{label} error: {msg[:200]}")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"{label} read failed: {str(exc)[:200]}")
    return result
