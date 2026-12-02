"""Budget folder scanning — read-only extraction from linked Drive folders.

A budget can link Drive folders (invoices, receipts, project docs). Gerry
scans them WITHOUT touching the sources: lists files, pulls text (PyMuPDF
for PDFs, CSV/plain decode, Drive-OCR-via-temp-Google-Doc for images and
scanned PDFs), asks the configured LLM for vendor/date/amount/category, and
proposes ledger entries as accept/dismiss ``budget_entry`` suggestions —
the exact accept path budgets already use. A per-folder ``scanned_files``
registry guarantees nothing is processed or suggested twice.

Also home to the per-budget Gmail invoice check (suggest-first: found
attachments become ``gmail_invoice`` suggestions whose accept files the
attachment into the budget's linked invoice folder and adds the entry).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.db.assistant import AssistantSuggestion
from models.db.budget import Budget, BudgetFolder
from models.db.enums import NotificationType
from repositories.conversation_repo import NotificationRepository

logger = logging.getLogger(__name__)

# Bound each scan pass: OCR + LLM per file is slow and costs money.
MAX_FILES_PER_SCAN = 8
_TEXT_MIN_CHARS = 40  # under this, a PDF is likely scanned → try OCR

_SCANNABLE_MIMES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/gif",
    "image/bmp",
    "image/tiff",
    "text/csv",
    "text/plain",
}

_MIME_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".csv": "text/csv",
    ".txt": "text/plain",
}


def _document_mime(name: str, mime: str) -> str:
    """The type to read a document as.

    Mail systems send PDFs as ``application/octet-stream`` and Windows hands a
    browser a CSV as ``application/vnd.ms-excel``, so when the stated type is
    not one that can be read, the file's name decides.
    """
    mime = (mime or "").split(";")[0].strip().lower()
    if mime in _SCANNABLE_MIMES:
        return mime
    dot = (name or "").rfind(".")
    return _MIME_BY_EXTENSION.get((name or "")[dot:].lower(), mime) if dot != -1 else mime

_EXTRACT_SYSTEM = (
    "You are Little Gerry, extracting billing data from a document for a "
    "personal budget ledger. Be precise; never invent values."
)

_EXTRACT_INSTRUCTIONS = (
    "From the document text, extract the invoice/receipt data. Respond ONLY "
    "with JSON in this exact shape:\n"
    "{\n"
    '  "vendor": "..." | null,\n'
    '  "date": "YYYY-MM-DD" | null,\n'
    '  "amount": number | null,\n'
    '  "category": "..." | null\n'
    "}\n"
    "amount = the TOTAL amount due/paid (not subtotals or line items). "
    "date = the invoice/receipt date (NOT a due date). category must be one "
    "of the provided budget categories or null when none fits. Use null for "
    "anything not clearly present."
)


class BudgetFolderError(Exception):
    """User-facing folder-linking/scanning failure."""


class _ReaderUnavailable(Exception):
    """A document could not be fetched, or the model that reads it could not
    be reached: nothing is known about the document, as opposed to it having
    been read and found to hold no figures."""


async def _run(fn):
    return await asyncio.get_event_loop().run_in_executor(None, fn)


def _extract_json(text: str) -> dict:
    if not text:
        return {}
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return {}
    try:
        return json.loads(text[start : end + 1])
    except Exception:  # noqa: BLE001
        return {}


# ── linking ───────────────────────────────────────────────────────────────


async def link_folder(db: AsyncSession, budget: Budget, kind: str, ref: str) -> BudgetFolder:
    from services import google_service as gs
    from services.live_document import extract_drive_file_id

    if not gs.get_credentials():
        raise BudgetFolderError("Google Workspace is not connected — connect it in Settings first.")
    kind = kind.strip().lower()
    if kind not in ("invoice", "receipt"):
        raise BudgetFolderError("Folder kind must be 'invoice' or 'receipt'.")
    folder_id = extract_drive_file_id(ref)
    if not folder_id:
        raise BudgetFolderError("Paste the Drive folder's link (or its ID).")
    try:
        meta = await _run(lambda: gs.drive_get_metadata(folder_id))
    except Exception as exc:  # noqa: BLE001
        raise BudgetFolderError(f"Couldn't read that folder: {str(exc)[:200]}") from exc
    if meta is None:
        raise BudgetFolderError(
            "Google couldn't find that folder. Check the link, and make sure "
            "it's shared with the connected Google account."
        )
    existing = (
        await db.execute(
            select(BudgetFolder).where(
                BudgetFolder.budget_id == budget.id,
                BudgetFolder.folder_id == folder_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise BudgetFolderError(f'That folder is already linked ("{existing.folder_name}").')
    folder = BudgetFolder(
        budget_id=budget.id,
        kind=kind,
        folder_id=folder_id,
        folder_name=(meta.get("name") or "Drive folder")[:500],
        folder_url=meta.get("url") or f"https://drive.google.com/drive/folders/{folder_id}",
    )
    db.add(folder)
    await db.flush()
    return folder


# ── extraction ────────────────────────────────────────────────────────────


def _get_text(data: bytes, name: str, mime: str) -> str:
    """Text from file bytes: parse what we can locally, OCR the rest."""
    from services import google_service as gs

    mime = (mime or "").split(";")[0].strip().lower()
    if mime in ("text/csv", "text/plain"):
        return data.decode("utf-8", errors="replace")
    if mime == "application/pdf":
        text = _pdf_local_text(data)
        if len(text.strip()) >= _TEXT_MIN_CHARS:
            return text
        # Likely a scanned PDF → Drive OCR via temp Google Doc.
        return gs.drive_ocr_extract_text(data, name, mime)
    if mime.startswith("image/"):
        return gs.drive_ocr_extract_text(data, name, mime)
    return ""


def _pdf_local_text(data: bytes) -> str:
    try:
        import fitz  # PyMuPDF

        with fitz.open(stream=data, filetype="pdf") as pdf:
            return "\n\n".join(t for t in (p.get_text() for p in pdf) if t.strip())
    except Exception:  # noqa: BLE001
        return ""


async def _get_text_smart(db: AsyncSession, data: bytes, name: str, mime: str) -> str:
    """Like _get_text, but scans/images go vision-first (works without Google),
    with Drive OCR as the fallback."""
    from services import google_service as gs

    mime = (mime or "").split(";")[0].strip().lower()
    if mime in ("text/csv", "text/plain"):
        return data.decode("utf-8", errors="replace")
    if mime == "application/pdf":
        text = await _run(lambda: _pdf_local_text(data))
        if len(text.strip()) >= _TEXT_MIN_CHARS:
            return text
    elif not mime.startswith("image/"):
        return ""
    # Scanned PDF or image → vision transcription first, Drive OCR fallback.
    from services.document_extraction import vision_extract_text

    vtext = await vision_extract_text(
        db, raw=data, file_name=name, mime_type=mime,
        source_kind="budget_scan", source_ref=name,
    )
    if vtext.strip():
        return vtext
    try:
        return await _run(lambda: gs.drive_ocr_extract_text(data, name, mime))
    except Exception as exc:  # noqa: BLE001 — no OCR path left; scanner skips the file
        logger.info("Folder scan: OCR fallback failed for %s (%s)", name, exc)
        return ""


async def _llm_extract(
    db: AsyncSession, text: str, categories: list[str], *, strict: bool = False
) -> dict:
    """Vendor, date, amount and category out of a document's text.

    A model that cannot be reached gives ``{}``, the same as a document with
    nothing in it. ``strict`` raises ``_ReaderUnavailable`` instead, for a
    caller that will come back to the document later.
    """
    from services.llm.router import get_llm_client

    try:
        client = await get_llm_client(db, task="daily_assistant")
    except Exception as exc:  # noqa: BLE001
        logger.info("Folder scan: LLM unavailable (%s)", exc)
        if strict:
            raise _ReaderUnavailable(str(exc)) from exc
        return {}
    prompt = (
        _EXTRACT_INSTRUCTIONS
        + "\nBudget categories: "
        + (", ".join(categories) if categories else "(none defined)")
        + "\n\nDocument text (may be OCR, truncated):\n"
        + text[:6000]
    )
    try:
        chunk = await client.chat(
            [
                {"role": "system", "content": _EXTRACT_SYSTEM},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("Folder scan: LLM call failed (%s)", exc)
        if strict:
            raise _ReaderUnavailable(str(exc)) from exc
        return {}
    return _extract_json(chunk.content)


async def _suggest_entry(
    db: AsyncSession,
    budget: Budget,
    source_id: str,
    title: str,
    summary: str,
    entry: dict,
    source_url: str | None,
    kind: str = "budget_entry",
    extra_payload: dict | None = None,
) -> AssistantSuggestion | None:
    prior = (
        await db.execute(
            select(AssistantSuggestion).where(
                AssistantSuggestion.user_id == budget.user_id,
                AssistantSuggestion.kind == kind,
                AssistantSuggestion.source_id == source_id,
            )
        )
    ).scalar_one_or_none()
    if prior is not None:
        return None
    s = AssistantSuggestion(
        user_id=budget.user_id,
        kind=kind,
        status="pending",
        title=title[:500],
        summary=summary,
        source_type="budget_folder" if kind == "budget_entry" else "gmail_invoice",
        source_id=source_id[:255],
        source_url=source_url,
        payload={
            "budget_id": str(budget.id),
            "budget_title": budget.title,
            "entry": entry,
            **(extra_payload or {}),
        },
    )
    db.add(s)
    await db.flush()
    try:
        await NotificationRepository(db).create(
            user_id=budget.user_id,
            type=NotificationType.APPROVAL_REQUIRED.value,
            title=s.title,
            message=s.summary,
            entity_type="assistant_suggestion",
            entity_id=s.id,
        )
    except Exception:  # noqa: BLE001
        logger.exception("Failed to notify for %s suggestion", kind)
    return s


def _fmt(value, currency: str = "USD") -> str:
    sym = "$" if (currency or "USD").upper() == "USD" else f"{currency} "
    return f"{sym}{float(value):,.2f}"


async def scan_folder(db: AsyncSession, budget: Budget, folder: BudgetFolder) -> dict:
    """One read-only scan pass over a linked folder. Returns a summary dict."""
    from services import google_service as gs

    if not gs.get_credentials():
        raise BudgetFolderError("Google Workspace is not connected — connect it in Settings first.")

    try:
        children = await _run(lambda: gs.drive_list_folder(folder.folder_id, max_results=200))
    except Exception as exc:  # noqa: BLE001
        raise BudgetFolderError(f"Couldn't list the folder: {str(exc)[:200]}") from exc

    registry = dict(folder.scanned_files or {})
    candidates = [
        c for c in children
        if c.get("type") != "folder"
        and c["id"] not in registry
        and (c.get("type") or "").split(";")[0].strip().lower() in _SCANNABLE_MIMES
    ]
    skipped_unsupported = len(
        [c for c in children if c.get("type") != "folder" and c["id"] not in registry]
    ) - len(candidates)
    batch = candidates[:MAX_FILES_PER_SCAN]
    remaining = len(candidates) - len(batch)

    categories = [c["name"] for c in (budget.cached_categories or []) if c.get("name")]
    cur = budget.currency or "USD"
    suggested = 0
    no_amount = 0
    errors = 0

    for f in batch:
        record: dict = {
            "name": f.get("name", ""),
            "scanned_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            blob = await _run(lambda fid=f["id"]: gs.drive_download_bytes(fid))
            text = await _get_text_smart(
                db, blob["content"], f.get("name", ""), blob.get("mime_type", f.get("type", ""))
            )
            extracted = await _llm_extract(db, text, categories) if text.strip() else {}
            amount = extracted.get("amount")
            try:
                amount = float(amount) if amount is not None else None
            except (TypeError, ValueError):
                amount = None
            record.update(
                vendor=extracted.get("vendor"),
                date=extracted.get("date"),
                amount=amount,
                category=extracted.get("category"),
            )
            if amount is not None and amount > 0:
                vendor = str(extracted.get("vendor") or "").strip()
                desc = (f"{vendor} — {f.get('name', '')}" if vendor else f.get("name", ""))[:300]
                cat = str(extracted.get("category") or "").strip()
                s = await _suggest_entry(
                    db,
                    budget,
                    source_id=f"folderdoc:{folder.folder_id}:{f['id']}",
                    title=f'Log {_fmt(amount, cur)} to budget "{budget.title}"?',
                    summary=f'From "{f.get("name", "")}" in the linked {folder.kind} folder "{folder.folder_name}".',
                    entry={
                        "date": str(extracted.get("date") or "") or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                        "description": desc,
                        "amount": amount,
                        # A category the sheet has not met yet is added to it on
                        # accept, so a new kind of cost is not silently dropped.
                        "category": cat,
                        "note": f"Extracted from {folder.kind} folder: {f.get('url', '')}",
                    },
                    source_url=f.get("url"),
                )
                if s is not None:
                    record["status"] = "suggested"
                    record["suggestion_id"] = str(s.id)
                    suggested += 1
                else:
                    record["status"] = "already_suggested"
            else:
                record["status"] = "no_amount"
                no_amount += 1
        except Exception:  # noqa: BLE001 — one bad file must not sink the scan
            logger.exception("Folder scan failed for file %s", f.get("id"))
            record["status"] = "error"
            errors += 1
        registry[f["id"]] = record

    folder.scanned_files = registry
    folder.last_scan_at = datetime.now(timezone.utc)
    await db.flush()
    return {
        "scanned": len(batch),
        "suggested": suggested,
        "no_amount": no_amount,
        "errors": errors,
        "remaining": remaining,
        "skipped_unsupported": skipped_unsupported,
        "total_extracted": folder_extracted_total(folder),
    }


def folder_extracted_total(folder: BudgetFolder) -> float:
    return round(
        sum(
            float(r.get("amount") or 0)
            for r in (folder.scanned_files or {}).values()
            if isinstance(r, dict)
        ),
        2,
    )


# ── manual intake (a document that reached neither Drive nor the inbox) ───


async def intake_upload(
    db: AsyncSession, budget: Budget, *, filename: str, data: bytes, mime: str
) -> dict:
    """Read one hand-supplied invoice and propose it, exactly like a scan.

    Not every invoice arrives by email or lands in a watched folder. This is
    the same extraction and the same accept-or-dismiss review, so a document
    someone was handed on paper ends up in the ledger the same way.
    """
    name = (filename or "invoice").strip()[:300]
    return await _intake_document(
        db,
        budget,
        name=name,
        data=data,
        mime=mime,
        # The bytes identify the document, so the same invoice uploaded twice
        # is recognised rather than counted twice.
        source_id=f"upload:{hashlib.sha256(data).hexdigest()[:40]}",
        summary=f'From "{name}", uploaded by hand.',
        note=f"Uploaded by hand: {name}",
        source_url=None,
    )


async def intake_drive_file(
    db: AsyncSession, budget: Budget, *, ref: str, folder: BudgetFolder | None = None
) -> dict:
    """Read one invoice picked off Drive — by pasted link, or from a linked
    folder's listing — and propose it.

    When the file sits in one of the budget's linked folders it is keyed the
    way the folder scan keys it and recorded in that folder's registry, so
    the daily pass does not offer the same invoice a second time.
    """
    from services import google_service as gs
    from services.live_document import extract_drive_file_id

    if not gs.get_credentials():
        raise BudgetFolderError("Google Workspace is not connected — connect it in Settings first.")
    file_id = extract_drive_file_id(ref)
    if not file_id:
        raise BudgetFolderError("Paste the Drive file's link (or its ID).")
    try:
        meta = await _run(lambda: gs.drive_get_metadata(file_id))
    except Exception as exc:  # noqa: BLE001
        raise BudgetFolderError(f"Couldn't read that file: {str(exc)[:200]}") from exc
    if meta is None or meta.get("trashed"):
        raise BudgetFolderError(
            "Google couldn't find that file. Check the link, and make sure it's "
            "shared with the connected Google account."
        )
    mime = (meta.get("mimeType") or "").split(";")[0].strip().lower()
    if mime == "application/vnd.google-apps.folder":
        raise BudgetFolderError(
            "That's a folder. Link it as an invoice folder instead, then read it."
        )
    if mime not in _SCANNABLE_MIMES:
        raise BudgetFolderError("That file can't be read. Use a PDF, an image, or a CSV.")

    if folder is None:
        parents = set(meta.get("parents") or [])
        if parents:
            folder = (
                await db.execute(
                    select(BudgetFolder).where(
                        BudgetFolder.budget_id == budget.id,
                        BudgetFolder.folder_id.in_(parents),
                    )
                )
            ).scalars().first()

    try:
        blob = await _run(lambda: gs.drive_download_bytes(file_id))
    except Exception as exc:  # noqa: BLE001
        raise BudgetFolderError(f"Couldn't download that file: {str(exc)[:200]}") from exc
    name = (meta.get("name") or blob.get("name") or "invoice").strip()[:300]
    url = meta.get("url") or blob.get("url") or ""
    where = f'the linked {folder.kind} folder "{folder.folder_name}"' if folder else "Drive"

    result = await _intake_document(
        db,
        budget,
        name=name,
        data=blob["content"],
        mime=mime,
        source_id=(
            f"folderdoc:{folder.folder_id}:{file_id}" if folder else f"drivedoc:{file_id}"
        ),
        summary=f'From "{name}" in {where}, picked by hand.',
        note=f"Read from Drive: {url}",
        source_url=url or None,
    )
    if folder is not None:
        registry = dict(folder.scanned_files or {})
        registry[file_id] = {
            "name": name,
            "scanned_at": datetime.now(timezone.utc).isoformat(),
            "vendor": result.get("vendor"),
            "date": result.get("date"),
            "amount": result.get("amount"),
            "category": result.get("category"),
            "status": "suggested" if result.get("suggested") else "already_suggested",
            **({"suggestion_id": result["suggestion_id"]} if result.get("suggestion_id") else {}),
        }
        folder.scanned_files = registry
        await db.flush()
    result.update(name=name, url=url, in_folder=folder.folder_name if folder else None)
    return result


async def list_folder_files(folder: BudgetFolder) -> list[dict]:
    """The files in a linked folder, each with what the scans made of it."""
    from services import google_service as gs

    if not gs.get_credentials():
        raise BudgetFolderError("Google Workspace is not connected — connect it in Settings first.")
    try:
        children = await _run(lambda: gs.drive_list_folder(folder.folder_id, max_results=200))
    except Exception as exc:  # noqa: BLE001
        raise BudgetFolderError(f"Couldn't list the folder: {str(exc)[:200]}") from exc
    registry = folder.scanned_files or {}
    out = []
    for c in children:
        if c.get("type") == "folder":
            continue
        mime = (c.get("type") or "").split(";")[0].strip().lower()
        rec = registry.get(c["id"]) if isinstance(registry.get(c["id"]), dict) else None
        out.append(
            {
                "id": c["id"],
                "name": c.get("name", ""),
                "mime": mime,
                "url": c.get("url", ""),
                "modified": c.get("modified", ""),
                "supported": mime in _SCANNABLE_MIMES,
                "status": (rec or {}).get("status"),
                "amount": (rec or {}).get("amount"),
                "vendor": (rec or {}).get("vendor"),
            }
        )
    return out


async def _intake_document(
    db: AsyncSession,
    budget: Budget,
    *,
    name: str,
    data: bytes,
    mime: str,
    source_id: str,
    summary: str,
    note: str,
    source_url: str | None,
) -> dict:
    """Extract one document's figures and propose them, whatever brought it."""
    mime = _document_mime(name, mime)
    if mime not in _SCANNABLE_MIMES:
        raise BudgetFolderError(
            "That file can't be read. Use a PDF, an image, or a CSV."
        )
    if not data:
        raise BudgetFolderError("That file is empty.")

    text = await _get_text_smart(db, data, name, mime)
    if not text.strip():
        raise BudgetFolderError(
            "No text could be read out of that file. A clearer scan usually works."
        )
    categories = [c["name"] for c in (budget.cached_categories or []) if c.get("name")]
    extracted = await _llm_extract(db, text, categories)
    try:
        amount = float(extracted["amount"]) if extracted.get("amount") is not None else None
    except (TypeError, ValueError, KeyError):
        amount = None
    if amount is None or amount <= 0:
        raise BudgetFolderError(
            "No total could be read out of that file — add the entry by hand instead."
        )

    vendor = str(extracted.get("vendor") or "").strip()
    cur = budget.currency or "USD"
    s = await _suggest_entry(
        db,
        budget,
        source_id=source_id,
        title=f'Log {_fmt(amount, cur)} to budget "{budget.title}"?',
        summary=summary,
        entry={
            "date": str(extracted.get("date") or "")
            or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "description": (f"{vendor} — {name}" if vendor else name)[:300],
            "amount": amount,
            "category": str(extracted.get("category") or "").strip(),
            "note": note,
        },
        source_url=source_url,
    )
    return {
        "suggested": s is not None,
        "duplicate": s is None,
        "suggestion_id": str(s.id) if s is not None else None,
        "vendor": vendor,
        "amount": amount,
        "date": extracted.get("date"),
        "category": extracted.get("category"),
    }


# ── Gmail invoice check (per-budget, suggest-first) ──────────────────────

_GMAIL_TERMS = 'has:attachment (invoice OR receipt OR bill OR "amount due")'
# How far back the first check reaches, and the furthest any check will.
_GMAIL_LOOKBACK_DAYS = 30
# A finished check is taken to have covered the inbox up to an hour before it
# ran, so mail that Gmail was still indexing is seen by the next one.
_GMAIL_OVERLAP = timedelta(hours=1)
_GMAIL_MAX_MESSAGES = 300
# Attachments opened per check: each is a download and a model call. A check
# stops before the email that would start past this and the next one resumes
# there. Must stay above _GMAIL_MAX_PER_EMAIL, or a resumed check could spend
# itself re-reading one email and never reach the next.
GMAIL_READS_PER_CHECK = 8
_GMAIL_MAX_PER_EMAIL = 5
# A check stops at an email it cannot read, to come back to it. The check that
# would be this many in a row to stop that way goes on instead, judging what it
# cannot read by the email's text alone, so one bad file or a model that stays
# down cannot hold the inbox up for good.
_GMAIL_STUCK_TRIES = 3

# Filenames mail clients give to embedded signature logos / pasted screenshots
# (Outlook: image001.png, ~WRD0001.jpg; Gmail: image.png; Apple: Outlook-xxxx.png).
_SIGNATURE_IMAGE_RE = re.compile(
    r"^(image\d*|~wrd\d+|outlook-[\w-]+|oledata|pastedimage\d*)\.(png|jpe?g|gif|bmp)$",
    re.IGNORECASE,
)
_IMAGE_MIMES = ("image/png", "image/jpeg", "image/jpg")
_GMAIL_MIMES = ("application/pdf", *_IMAGE_MIMES, "text/csv")


def _looks_like_signature_image(att: dict) -> bool:
    if att.get("inline"):
        return True
    return bool(_SIGNATURE_IMAGE_RE.match((att.get("filename") or "").strip()))


def _positive_amount(value) -> float | None:
    try:
        amount = float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
    return amount if amount is not None and amount > 0 else None


async def _gmail_check_state(db: AsyncSession, budget: Budget):
    """(row, state) of how far this budget's inbox check has read.

    ``through`` is the time up to which every email has been dealt with, and
    ``tries`` how many checks in a row have stopped at one they could not read.
    """
    from models.db.settings import SystemSetting

    row = (
        await db.execute(
            select(SystemSetting).where(SystemSetting.key == f"budgets.gmail_check.{budget.id}")
        )
    ).scalar_one_or_none()
    return row, dict(row.value) if row is not None and isinstance(row.value, dict) else {}


async def _save_gmail_check_state(db: AsyncSession, budget: Budget, row, state: dict) -> None:
    from models.db.settings import SystemSetting

    if row is None:
        db.add(SystemSetting(key=f"budgets.gmail_check.{budget.id}", value=state))
    else:
        row.value = state
    await db.flush()


async def _gmail_suggested(db: AsyncSession, budget: Budget, *where) -> bool:
    return (
        await db.execute(
            select(AssistantSuggestion.id)
            .where(
                AssistantSuggestion.user_id == budget.user_id,
                AssistantSuggestion.kind == "gmail_invoice",
                *where,
            )
            .limit(1)
        )
    ).first() is not None


async def _read_gmail_attachment(
    db: AsyncSession, msg_id: str, att: dict, mime: str, categories: list[str]
) -> dict:
    """What the attachment itself says: vendor, date, amount and category.

    ``{}`` when it was read and holds nothing of the kind. Raises
    ``_ReaderUnavailable`` when it could not be fetched or the model could not
    be reached, so the caller can tell "not an invoice" from "not read".
    """
    from services import google_service as gs

    try:
        data = await _run(lambda: gs.gmail_get_attachment(msg_id, att["attachment_id"]))
    except Exception as exc:  # noqa: BLE001
        raise _ReaderUnavailable(str(exc)) from exc
    text = await _get_text_smart(db, data, att["filename"], mime) if data else ""
    if not text.strip():
        return {}
    return await _llm_extract(db, text, categories, strict=True)


async def gmail_check_budget(
    db: AsyncSession, budget: Budget, *, max_reads: int = GMAIL_READS_PER_CHECK
) -> dict:
    """Look through the mail that arrived since the last check and suggest the
    invoices in it for this budget.

    Accepting a ``gmail_invoice`` suggestion files the attachment into the
    budget's linked invoice folder (when one exists) and adds the ledger
    entry. Returns ``{"suggested", "more", "unread"}``: the number of new
    suggestions, whether the check stopped at its limit with mail still to go
    through, and whether it stopped at an email it could not read.

    Each check carries on from where the last one got to, however long ago
    that was, so mail that arrived while the app was closed is still seen.
    Emails are taken oldest first and each is dealt with whole, so a check
    that stops early leaves nothing half done behind the point it resumes at.

    The amount, date, vendor and category are read off the attachment, the way
    an uploaded invoice is read: most invoice emails say "please find
    attached" and never state the figure. The email's own text is the
    fallback when the attachment gives none.

    Kept quiet on purpose: embedded signature images are ignored, nothing is
    proposed when accepting could do nothing (no amount AND no invoice
    folder), and the dedup key is the *thread* + filename so a reply in the
    same conversation does not resurface an attachment that was already
    reviewed."""
    from services import google_service as gs
    from services.invoice_service import parse_amount

    if not gs.get_credentials():
        raise BudgetFolderError("Google Workspace is not connected — connect it in Settings first.")

    now = datetime.now(timezone.utc)
    row, state = await _gmail_check_state(db, budget)
    start = now - timedelta(days=_GMAIL_LOOKBACK_DAYS)
    try:
        start = max(start, datetime.fromisoformat(str(state["through"])))
    except (KeyError, ValueError, TypeError):
        pass
    # A second early, so the email the last check ended on is listed again
    # rather than trusted to fall on the right side of a rounded boundary.
    query = f"after:{int(start.timestamp()) - 1} {_GMAIL_TERMS}"
    try:
        # Newest first; past the limit it is the oldest that go unlisted.
        listed = await _run(
            lambda: gs.gmail_list_message_ids(query, max_results=_GMAIL_MAX_MESSAGES)
        )
    except Exception as exc:  # noqa: BLE001
        raise BudgetFolderError(f"The inbox could not be searched: {str(exc)[:200]}") from exc

    folder = (
        await db.execute(
            select(BudgetFolder)
            .where(BudgetFolder.budget_id == budget.id, BudgetFolder.kind == "invoice")
            .order_by(BudgetFolder.created_at)
        )
    ).scalars().first()
    categories = [c["name"] for c in (budget.cached_categories or []) if c.get("name")]

    created = 0
    reads = 0
    more = False
    stopped = False
    patient = int(state.get("tries") or 0) + 1 < _GMAIL_STUCK_TRIES
    # Everything received up to here has been dealt with.
    through = start
    # An email newer than where this check began has been dealt with, so
    # stopping now still leaves the next check further on than this one.
    advanced = False

    for ref in reversed(listed):  # oldest first
        msg_id = ref["id"]
        # Rows created before thread-keying are keyed by message id; never
        # re-propose a message that already has a suggestion in any status.
        if await _gmail_suggested(
            db,
            budget,
            AssistantSuggestion.payload["budget_id"].astext == str(budget.id),
            AssistantSuggestion.payload["message_id"].astext == str(msg_id),
        ):
            continue
        try:
            meta = await _run(lambda mid=msg_id: gs.gmail_get_message(mid))
        except Exception as exc:  # noqa: BLE001
            logger.info("Gmail budget check: could not open %s (%s)", msg_id, exc)
            if patient:
                stopped = True
                break
            continue
        received = (
            datetime.fromtimestamp(meta["received_ms"] / 1000, timezone.utc)
            if meta.get("received_ms")
            else through
        )
        wanted = []
        for att in meta.get("attachments") or []:
            mime = _document_mime(att.get("filename") or "", att.get("mime_type") or "")
            if mime in _GMAIL_MIMES and not _looks_like_signature_image(att):
                wanted.append((att, mime))
        wanted = wanted[:_GMAIL_MAX_PER_EMAIL]
        thread_id = str(meta.get("thread_id") or ref.get("thread_id") or "").strip() or msg_id
        fresh = [
            (att, mime)
            for att, mime in wanted
            if not await _gmail_suggested(
                db,
                budget,
                AssistantSuggestion.source_id == f"gmailinv:{thread_id}:{att['filename']}"[:255],
            )
        ]
        if not fresh:
            through = max(through, received)
            advanced = advanced or received > start + timedelta(seconds=1)
            continue
        just_before = received - timedelta(milliseconds=1)
        if reads >= max_reads and advanced:
            more = True
            through = min(through, just_before)
            break

        email_amount = parse_amount(f"{meta.get('subject', '')}\n{meta.get('body', '')}")
        readings: list[tuple[dict, str, dict]] = []
        unreadable = False
        for att, mime in fresh:
            reads += 1
            try:
                read = await _read_gmail_attachment(db, msg_id, att, mime, categories)
            except _ReaderUnavailable as exc:
                logger.info(
                    "Gmail budget check: could not read %s in %s (%s)", att["filename"], msg_id, exc
                )
                read = {}
                unreadable = True
            readings.append((att, mime, read))
        if unreadable and patient:
            stopped = True
            through = min(through, just_before)
            break

        # The figure in the email speaks for one attachment at most, and for
        # none when an attachment states its own or one was proposed before.
        spare = email_amount
        if len(fresh) < len(wanted) or any(
            _positive_amount(read.get("amount")) for _, _, read in readings
        ):
            spare = None

        sender = (meta.get("from", "").split("<")[0] or "").strip().strip('"')
        action = (
            f'filed to "{folder.folder_name}" and logged' if folder is not None else "logged"
        )
        for att, mime, read in readings:
            amount = _positive_amount(read.get("amount"))
            from_email = amount is None and spare is not None
            if from_email:
                amount, spare = spare, None
            if amount is None and (folder is None or mime in _IMAGE_MIMES):
                # Nothing accept could do (no entry, nowhere to file) — or an
                # image that nothing puts a figure on. Not worth a click.
                continue
            vendor = str(read.get("vendor") or "").strip()
            if amount is None:
                caveat = "No amount could be read from the attachment or the email; only the file is filed."
            elif from_email:
                caveat = "The amount is the one stated in the email, not read from the attachment."
            else:
                caveat = ""
            s = await _suggest_entry(
                db,
                budget,
                source_id=f"gmailinv:{thread_id}:{att['filename']}",
                title=(
                    f'Invoice from {sender or vendor or "email"}: '
                    + (f"{_fmt(amount, budget.currency)} " if amount is not None else "")
                    + f'→ budget "{budget.title}"?'
                ),
                summary=(
                    f'"{att["filename"]}" from "{meta.get("subject", "")[:80]}" — accepting means it is {action}. '
                    + caveat
                ).strip(),
                entry={
                    "date": str(read.get("date") or "")
                    or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                    "description": f"{vendor or sender or 'Email'} invoice — {att['filename']}"[:300],
                    "amount": amount,
                    "category": str(read.get("category") or "").strip(),
                    "note": f"From email: {meta.get('subject', '')[:120]}",
                },
                source_url=None,
                kind="gmail_invoice",
                extra_payload={
                    "message_id": msg_id,
                    "thread_id": thread_id,
                    "attachment_filename": att["filename"],
                    "folder_row_id": str(folder.id) if folder is not None else None,
                },
            )
            if s is not None:
                created += 1
        through = max(through, received)
        advanced = advanced or received > start + timedelta(seconds=1)
    else:
        through = max(through, now - _GMAIL_OVERLAP)

    await _save_gmail_check_state(
        db,
        budget,
        row,
        {
            "through": through.isoformat(),
            "tries": int(state.get("tries") or 0) + 1 if stopped else 0,
        },
    )
    return {"suggested": created, "more": more, "unread": stopped}
