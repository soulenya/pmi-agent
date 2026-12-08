"""Suggested changes to company truth, from a desktop's assistant to the hub.

Two routes, both the assistant acting for the signed-in person: one
suggestion, or the list an audit produced. The administrator's decision goes
through the approvals queue, not through here.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from dependencies import get_current_user
from models.db.user import User
from services import truth_proposals as svc

router = APIRouter(prefix="/truth-proposals", tags=["company truth"])


class ProposalIn(BaseModel):
    section_file_id: str = Field(min_length=1, max_length=255)
    section_name: str = Field(default="", max_length=500)
    current_text: str = Field(default="", max_length=svc.MAX_TEXT_CHARS)
    proposed_text: str = Field(min_length=1, max_length=svc.MAX_TEXT_CHARS)
    reason: str = Field(min_length=1, max_length=2000)
    evidence: list[dict[str, Any]] = Field(min_length=1, max_length=svc.MAX_EVIDENCE)
    agent: str = Field(default="", max_length=50)
    conversation_id: str | None = Field(default=None, max_length=64)


class AuditIn(BaseModel):
    # Checked one by one by the store, so one bad item does not lose the rest.
    items: list[dict[str, Any]] = Field(min_length=1, max_length=svc.MAX_AUDIT_ITEMS)
    summary: str = Field(default="", max_length=1000)
    checked: list[str] = Field(default_factory=list, max_length=20)
    agent: str = Field(default="", max_length=50)
    conversation_id: str | None = Field(default=None, max_length=64)


def _here() -> None:
    if not svc.enabled() or not svc.stored_here():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Suggestions are not kept here.")


def _refused(exc: svc.ProposalError) -> HTTPException:
    code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if isinstance(exc, svc.ProposalUnavailable)
        else status.HTTP_400_BAD_REQUEST
    )
    return HTTPException(status_code=code, detail=str(exc))


@router.post("")
async def propose(
    body: ProposalIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    _here()
    try:
        out = await svc.propose(db, user, **body.model_dump())
    except svc.ProposalError as exc:
        raise _refused(exc) from exc
    await db.commit()
    return out


@router.post("/audit")
async def submit_audit(
    body: AuditIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    """An audit's recommendations, from the administrator's own assistant."""
    _here()
    try:
        out = await svc.submit_audit(db, user, **body.model_dump())
    except svc.ProposalError as exc:
        raise _refused(exc) from exc
    await db.commit()
    return out
