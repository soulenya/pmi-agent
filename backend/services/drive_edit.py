"""Gerry's write access to Google Drive — granted one file at a time.

Two responsibilities, kept together because neither is safe without the other:

* grant bookkeeping (``get_active_grant`` / ``grant`` / ``revoke`` / ``list_grants``)
* ``apply_edit``, the ONLY path that modifies a Drive file on the agent's
  behalf — it refuses to run without an active grant for that exact file id.

Grants are created by the signed-in user (permission prompt or Settings), never
by the agent, and cover exactly one file: nothing here ever widens to a folder.
Every edit lands in Drive's own version history, which is the undo path.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.db.drive_grant import DriveEditGrant

logger = logging.getLogger(__name__)

DOC_MIME = "application/vnd.google-apps.document"
SHEET_MIME = "application/vnd.google-apps.spreadsheet"
SLIDES_MIME = "application/vnd.google-apps.presentation"

# Anything else is edited by overwriting bytes, which only makes sense for text.
_TEXT_MIME_PREFIXES = ("text/",)
_TEXT_MIMES = {"application/json", "application/xml", "application/x-yaml"}

# Office formats Drive can turn into a native Google file. Editable only after
# conversion — their bytes are a zip archive, not text.
_CONVERTIBLE_MIMES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "Word",
    "application/msword": "Word",
    "application/rtf": "rich text",
    "text/rtf": "rich text",
    "application/vnd.oasis.opendocument.text": "OpenDocument text",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "Excel",
    "application/vnd.ms-excel": "Excel",
    "application/vnd.oasis.opendocument.spreadsheet": "OpenDocument spreadsheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PowerPoint",
    "application/vnd.ms-powerpoint": "PowerPoint",
    "application/vnd.oasis.opendocument.presentation": "OpenDocument presentation",
}


class DriveEditError(Exception):
    """A refusal or failure the caller should report verbatim to the user."""


RECONNECT_MESSAGE = (
    "The Google connection is read-only — it was authorised before Little Gerry could "
    "edit files. Reconnect Google Workspace in Settings and tick every permission box; "
    "until then documents can be read but not changed."
)

# Full Drive write. Covers every file the account can edit.
_FULL_WRITE = "https://www.googleapis.com/auth/drive"
# Per-file write. Only covers files this app created or the user opened through it,
# which is still enough to edit most of what Gerry produced — so it counts as write
# access here and a file outside that set surfaces as a 403 with a clear explanation.
_FILE_WRITE = "https://www.googleapis.com/auth/drive.file"


def write_access_missing() -> str | None:
    """RECONNECT_MESSAGE when the stored token can't write to Drive at all, else None."""
    from services.google_service import granted_scopes

    scopes = granted_scopes()
    if not scopes:
        return None  # not connected at all — a different error already covers it
    if _FULL_WRITE in scopes or _FILE_WRITE in scopes:
        return None
    return RECONNECT_MESSAGE


def has_full_drive_write() -> bool:
    """True when the token can edit any file, not just ones Little Gerry created."""
    from services.google_service import granted_scopes

    return _FULL_WRITE in granted_scopes()


# ── grants ────────────────────────────────────────────────────────────────

async def get_active_grant(
    db: AsyncSession, user_id: uuid.UUID, file_id: str
) -> DriveEditGrant | None:
    return (
        await db.execute(
            select(DriveEditGrant).where(
                DriveEditGrant.user_id == user_id,
                DriveEditGrant.file_id == file_id,
                DriveEditGrant.status == "active",
            )
        )
    ).scalar_one_or_none()


async def list_grants(
    db: AsyncSession, user_id: uuid.UUID, *, active_only: bool = True
) -> list[DriveEditGrant]:
    stmt = select(DriveEditGrant).where(DriveEditGrant.user_id == user_id)
    if active_only:
        stmt = stmt.where(DriveEditGrant.status == "active")
    return list((await db.execute(stmt.order_by(DriveEditGrant.granted_at.desc()))).scalars())


# ── company truth ─────────────────────────────────────────────────────────
#
# Its owner alone changes it. Permission for one of its files is asked for like
# any other, but only the owner can give it, it covers one edit and ends with
# it, and that edit goes back in front of the owner as an approval.

TRUTH_COPY_MESSAGE = (
    "BLOCKED: a copy of a company-truth file lands beside it in the truth folder, where "
    "it would become a section of its own. Nothing was created. To draft a change, read "
    "the file and write the draft somewhere else."
)


async def _is_truth(db: AsyncSession, file_id: str, parents=()) -> bool:
    from services import company_context

    return await company_context.is_company_truth(db, file_id, parents)


async def _require_truth_owner(db: AsyncSession, user_id: uuid.UUID) -> None:
    from models.db.user import User
    from services import company_context

    user = await db.get(User, user_id)
    if user is None or not company_context.may_change_company_truth(user):
        raise DriveEditError(company_context.truth_blocked_message())


def _is_truth_text(mime: str) -> bool:
    """The kinds of file the company-truth sync reads as a section."""
    return mime == DOC_MIME or mime.startswith("text/")


def _plain(text: str) -> str:
    # What Drive exports from a Google Doc carries a byte-order mark and CRLFs.
    return (text or "").lstrip("\ufeff").replace("\r\n", "\n")


async def _read_text(file_id: str) -> str:
    from services import google_service as gs

    result = await asyncio.get_event_loop().run_in_executor(
        None, lambda: gs.drive_get_content(file_id, max_chars=None)
    )
    return str(result.get("content") or "")


async def _write_text(file_id: str, mime: str, text: str) -> None:
    from services import google_service as gs

    loop = asyncio.get_event_loop()
    if mime == DOC_MIME:
        await loop.run_in_executor(None, lambda: gs.docs_overwrite_text(file_id, _plain(text)))
    else:
        await loop.run_in_executor(
            None, lambda: gs.drive_update_bytes(file_id, text.encode("utf-8"), mime or "text/plain")
        )


def _digest(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def raise_truth_review(
    db: AsyncSession,
    user_id: uuid.UUID,
    meta: dict,
    file_id: str,
    *,
    mode: str,
    summary: str,
    before: str,
    after: str,
    conversation_id: uuid.UUID | str | None = None,
    via: str = "assistant",
):
    """Put a change that is now live in a company-truth file in front of its owner.

    One approval and one audit record, together or not at all. Returns the approval.
    """
    from brand import get_brand
    from repositories.conversation_repo import ApprovalRepository
    from services import company_context
    from services.audit.logger import AuditLogger

    name = meta.get("name") or file_id
    async with db.begin_nested():
        payload = {
            "file_id": file_id,
            "file_name": name,
            "file_url": meta.get("url", ""),
            "mime_type": meta.get("mimeType", ""),
            "mode": mode,
            "summary": summary,
            "before": before,
            "after": after,
        }
        if conversation_id is not None:
            payload["conversation_id"] = str(conversation_id)
        intent = await ApprovalRepository(db).create(
            user_id=user_id,
            intent_type=company_context.TRUTH_REVIEW_INTENT,
            intent_title=f"Review the change to company truth: {name}"[:500],
            intent_description=(
                f"{get_brand().assistant_name} changed this company-truth file with your "
                f"permission ({summary}). Keep it, or undo it and say why."
            ),
            intent_payload=payload,
            risk_level="high",
        )
        await AuditLogger(db).log(
            "company_truth.edited",
            actor_id=user_id,
            entity_type="approval_intent",
            entity_id=intent.id,
            payload={
                "file_id": file_id,
                "file_name": name,
                "mode": mode,
                "summary": summary,
                "before_sha256": _digest(before),
                "after_sha256": _digest(after),
                "via": via,
            },
        )
    return intent


async def _finish_truth_edit(
    db: AsyncSession,
    user_id: uuid.UUID,
    row: DriveEditGrant,
    meta: dict,
    mode: str,
    summary: str,
    before: str,
    conversation_id: uuid.UUID | None,
) -> str:
    """End the permission and raise the owner's review of an edit that is now live.

    An edit that cannot be put up for review is put back: there is no way to
    change company truth that skips the review.
    """
    file_id = row.file_id
    mime = meta.get("mimeType", "")
    name = meta.get("name") or row.file_name or file_id
    try:
        after = await _read_text(file_id)
        if after == before:
            return (
                f'No change: "{name}" reads exactly as it did before. '
                "Your permission for it still stands."
            )
        intent = await raise_truth_review(
            db, user_id, {**meta, "name": name}, file_id,
            mode=mode, summary=summary, before=before, after=after, conversation_id=conversation_id,
        )
    except Exception as exc:  # noqa: BLE001 — an unreviewed edit must not stand
        logger.exception("Company truth edit to %s could not be put up for review", file_id)
        try:
            await _write_text(file_id, mime, before)
        except Exception as undo_exc:  # noqa: BLE001
            logger.exception("Company truth edit to %s could not be undone", file_id)
            raise DriveEditError(
                f'The edit to "{name}" is LIVE in Google Drive but could not be put up for '
                "review, and putting the file back failed too. Tell the user now: they "
                "should check the file and restore it from File → Version history."
            ) from undo_exc
        raise DriveEditError(
            f'The edit to "{name}" could not be put up for review ({exc}), so it was '
            "undone. The file holds what it held before."
        ) from exc

    # The permission was for this edit.
    row.status = "revoked"
    row.revoked_at = datetime.now(timezone.utc)
    await db.flush()
    return (
        f'Edited "{name}" — {summary}. This is company truth, so two things follow. Your '
        "permission for this file has ended: ask again before any further change to it. And "
        f"the change is waiting for the user's review (id={intent.id}): tell them it is on "
        'the Approvals page, where "Keep the change" accepts it and "Undo the change" puts '
        "the file back or takes their own wording. Until they keep it, answer from company "
        "truth as it was."
    )


async def settle_truth_review(
    db: AsyncSession,
    user,
    intent,
    *,
    keep: bool,
    reason: str = "",
    corrected_text: str | None = None,
) -> dict:
    """Carry out the owner's decision on a company-truth edit. Returns an execution result.

    Keeping it refreshes this install's copy. Rejecting it writes the owner's
    own wording when they gave one, otherwise what the file held before; a file
    that has changed in Drive since the edit is left as it is.
    """
    from services import company_context
    from services.audit.logger import AuditLogger

    payload = intent.intent_payload or {}
    file_id = str(payload.get("file_id") or "")
    mime = str(payload.get("mime_type") or "")
    name = str(payload.get("file_name") or file_id)
    before = str(payload.get("before") or "")
    after = str(payload.get("after") or "")

    def _result(status: str, detail: str) -> dict:
        return {"status": status, "action": company_context.TRUTH_REVIEW_INTENT, "detail": detail}

    if not company_context.may_change_company_truth(user):
        return _result("error", "Only the administrator decides on changes to company truth.")

    outcome = "kept"
    written: str | None = None
    if not keep:
        if not file_id:
            return _result("error", "This review names no file, so nothing was written.")
        try:
            current = await _read_text(file_id)
            if current != after:
                outcome = "superseded"
            else:
                mine = corrected_text if corrected_text is not None and corrected_text.strip() else None
                if mine is not None and _plain(mine) != _plain(after):
                    outcome, written = "corrected", mine
                else:
                    outcome, written = "undone", before
                await _write_text(file_id, mime, written)
        except Exception as exc:  # noqa: BLE001 — reported to the owner, not swallowed
            logger.exception("Company truth review for %s could not be carried out", file_id)
            return _result(
                "error",
                f'"{name}" could not be changed back ({exc}). It still holds the edit: restore '
                "it in Google Drive with File → Version history.",
            )

    refreshed = await company_context.sync_company_context_from_drive(db)
    await AuditLogger(db).log(
        f"company_truth.review_{outcome}",
        actor_id=user.id,
        entity_type="approval_intent",
        entity_id=intent.id,
        payload={
            "file_id": file_id,
            "file_name": name,
            "reason": reason,
            "written_sha256": _digest(written) if written is not None else None,
        },
    )
    await db.commit()

    stale = (
        ""
        if refreshed
        else " This computer's copy could not be refreshed from Drive; refresh company truth in Settings."
    )
    if outcome == "superseded":
        return _result(
            "error",
            f'"{name}" has changed in Google Drive since this edit, so nothing was written. '
            "It stands as it is in Drive now." + stale,
        )
    plain_note = (
        " A Google Doc is written back as plain text; File → Version history has the formatting."
        if written is not None and mime == DOC_MIME
        else ""
    )
    detail = {
        "kept": f'Kept. "{name}" is company truth as edited.',
        "undone": f'Undone. "{name}" holds what it held before the edit.',
        "corrected": f'"{name}" now holds your wording.',
    }[outcome]
    return _result("executed", detail + plain_note + stale)


async def apply_approved_truth_change(
    db: AsyncSession,
    owner,
    file_id: str,
    *,
    current_text: str,
    proposed_text: str,
    summary: str,
    conversation_id: uuid.UUID | str | None = None,
):
    """Write one change its owner has just approved into a company-truth file.

    Returns the review raised for the result. Raises ``DriveEditError`` and
    changes nothing when the file no longer reads the way the suggestion assumed.
    """
    review, problems = await apply_approved_truth_changes(
        db, owner, file_id, [(current_text, proposed_text)],
        summary=summary, conversation_id=conversation_id,
    )
    if problems[0]:
        raise DriveEditError(problems[0])
    return review


async def apply_approved_truth_changes(
    db: AsyncSession,
    owner,
    file_id: str,
    changes: list[tuple[str, str]],
    *,
    summary: str,
    conversation_id: uuid.UUID | str | None = None,
):
    """Write changes their owner has just approved into one company-truth file.

    Each change is ``(wording to replace, wording to put there)``; an empty
    first part adds a line at the end. The approval named the exact wording, so
    no per-file grant is involved; the result still goes back to the owner as
    one review for the file, like any other change to company truth.

    Returns ``(review approval or None, problems)``: ``problems`` has one entry
    per change, "" for one that was made, otherwise why it was not (its wording
    is no longer in the file, or is there more than once). The file is written
    once, with the changes that could be made. Raises ``DriveEditError`` and
    changes nothing when the file itself cannot be changed.
    """
    from services import company_context

    if not company_context.may_change_company_truth(owner):
        raise DriveEditError(company_context.truth_blocked_message())
    missing = write_access_missing()
    if missing:
        raise DriveEditError(missing)
    meta = await _meta(file_id)
    name = meta.get("name") or file_id
    mime = meta.get("mimeType", "")
    if not await _is_truth(db, file_id, meta.get("parents") or ()):
        raise DriveEditError(f'"{name}" is not a company-truth file any more. Nothing was changed.')
    if not _is_truth_text(mime):
        raise DriveEditError(f'"{name}" is not a text section. Change it in Google Drive.')

    before = await _read_text(file_id)
    text = _plain(before) if mime == DOC_MIME else before
    new_text = text
    problems: list[str] = []
    for current_text, proposed_text in changes:
        current = current_text or ""
        if not current:
            addition = (proposed_text or "").strip("\n")
            new_text = (new_text.rstrip("\n") + "\n" if new_text.strip() else "") + addition + "\n"
            problems.append("")
            continue
        found = new_text.count(current)
        if found == 0:
            problems.append(
                f'The wording this would replace is no longer in "{name}": the file has '
                "changed since it was suggested. Nothing was changed."
            )
        elif found > 1:
            problems.append(
                f'The wording this would replace appears {found} times in "{name}", so it is '
                "not clear which to change. Nothing was changed."
            )
        else:
            new_text = new_text.replace(current, proposed_text, 1)
            problems.append("")
    if new_text == text:
        return None, [p or f'"{name}" already reads this way.' for p in problems]

    cached = len(await company_context._read_setting(db, company_context.KEY_MD, ""))
    if cached and cached + len(new_text) - len(text) > company_context.MAX_COMPANY_CONTEXT_CHARS:
        raise DriveEditError(
            "That change would take company truth over its size limit "
            f"({company_context.MAX_COMPANY_CONTEXT_CHARS:,} characters), and every assistant "
            "would keep the old copy. Nothing was changed. Trim a section first."
        )

    try:
        await _write_text(file_id, mime, new_text)
    except Exception as exc:  # noqa: BLE001 — surfaced to the owner
        logger.exception("Approved company truth change to %s failed", file_id)
        raise DriveEditError(f'Google would not save the change to "{name}": {exc}') from exc
    try:
        after = await _read_text(file_id)
        review = await raise_truth_review(
            db, owner.id, meta, file_id,
            mode="approved suggestion", summary=summary, before=before, after=after,
            conversation_id=conversation_id, via="approved suggestion",
        )
        return review, problems
    except Exception as exc:  # noqa: BLE001 — an unreviewed change must not stand
        logger.exception("Company truth change to %s could not be put up for review", file_id)
        try:
            await _write_text(file_id, mime, before)
        except Exception as undo_exc:  # noqa: BLE001
            raise DriveEditError(
                f'The change to "{name}" is LIVE in Google Drive but could not be put up for '
                "review, and putting the file back failed too. Check the file and restore it "
                "from File → Version history."
            ) from undo_exc
        raise DriveEditError(
            f'The change to "{name}" could not be put up for review ({exc}), so it was undone.'
        ) from exc


async def grant(
    db: AsyncSession,
    user_id: uuid.UUID,
    file_id: str,
    *,
    file_name: str = "",
    mime_type: str = "",
    file_url: str = "",
    parents=(),
) -> DriveEditGrant:
    """Grant (or re-activate) write access to one file. User action only.

    Raises ``DriveEditError`` for a company-truth file unless the user is its
    owner. ``parents`` are the file's Drive folders, when the caller has them.
    """
    if await _is_truth(db, file_id, parents):
        await _require_truth_owner(db, user_id)
    row = (
        await db.execute(
            select(DriveEditGrant).where(
                DriveEditGrant.user_id == user_id, DriveEditGrant.file_id == file_id
            )
        )
    ).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if row is None:
        row = DriveEditGrant(
            user_id=user_id,
            file_id=file_id,
            file_name=file_name[:500],
            mime_type=mime_type[:255],
            file_url=file_url[:1000],
            status="active",
            granted_at=now,
        )
        db.add(row)
    else:
        row.status = "active"
        row.granted_at = now
        row.revoked_at = None
        if file_name:
            row.file_name = file_name[:500]
        if mime_type:
            row.mime_type = mime_type[:255]
        if file_url:
            row.file_url = file_url[:1000]
    await db.flush()
    return row


async def revoke(db: AsyncSession, user_id: uuid.UUID, file_id: str) -> bool:
    row = await get_active_grant(db, user_id, file_id)
    if row is None:
        return False
    row.status = "revoked"
    row.revoked_at = datetime.now(timezone.utc)
    await db.flush()
    return True


# ── editing ───────────────────────────────────────────────────────────────

def _is_text_file(mime: str) -> bool:
    return mime.startswith(_TEXT_MIME_PREFIXES) or mime in _TEXT_MIMES


async def _meta(file_id: str) -> dict:
    from services.google_service import drive_get_metadata

    meta = await asyncio.get_event_loop().run_in_executor(
        None, lambda: drive_get_metadata(file_id)
    )
    if meta is None:
        raise DriveEditError(
            "That Drive file could not be opened — it may have been deleted, or the "
            "Google account may not have access to it."
        )
    if meta.get("trashed"):
        raise DriveEditError(f"\"{meta.get('name', file_id)}\" is in the Drive trash.")
    return meta


async def describe_file(file_id: str) -> dict:
    """Metadata for a permission prompt. Raises DriveEditError if unreachable."""
    return await _meta(file_id)


def _existing_classification(geometry: dict, theme) -> str:
    """The mark already used on this deck, so a new slide carries the same one.

    Read rather than asked: the deck's own slides are the authority, and a new
    slide that disagrees with its neighbours is worse than one with no mark.
    """
    known = {v for v in theme.classifications.values() if v}
    for page in geometry.get("slides") or []:
        for el in page.get("elements") or []:
            text = (el.get("text") or "").strip()
            if text in known:
                return text
    return ""


async def _add_slide(
    db: AsyncSession,
    file_id: str,
    *,
    slide: dict | None,
    position: int | None,
    run,
) -> str:
    """Build one archetype slide and insert it into an existing deck."""
    from services import google_service as gs
    from services.decks.archetypes import BY_NAME
    from services.decks.drive_theme import get_deck_theme
    from services.decks.slides_renderer import PAGE_TOKEN, record, to_requests

    if not isinstance(slide, dict) or not slide:
        raise DriveEditError(
            "add_slide needs a 'slide' object: an archetype plus its fields, the "
            "same shape create_deck takes. Call list_deck_archetypes to see them."
        )
    archetype = str(slide.get("archetype", "")).strip()
    if not archetype:
        raise DriveEditError(
            "The slide needs an 'archetype'. Call list_deck_archetypes for the "
            "fourteen layouts and the fields each one accepts."
        )
    if archetype not in BY_NAME:
        raise DriveEditError(
            f'"{archetype}" is not a layout. Available: {", ".join(sorted(BY_NAME))}.'
        )

    theme, _ = await get_deck_theme(db)
    geometry = await run(lambda: gs.slides_page_geometry(file_id))
    total = len(geometry.get("slides") or [])
    index = total if position is None else max(0, min(int(position) - 1, total))

    mark = _existing_classification(geometry, theme)
    # A cover in first place carries no page number, matching build_pptx.
    page_no = None if index == 0 and archetype == "cover" else index + 1
    try:
        ops = record(
            archetype, slide, theme,
            page_no=page_no, classification=mark,
        )
    except Exception as exc:  # noqa: BLE001 — a bad field set must read clearly
        raise DriveEditError(
            f"That slide could not be laid out: {exc}. Check the archetype's "
            "fields with list_deck_archetypes."
        ) from exc

    requests = to_requests(ops, PAGE_TOKEN, f"lg{uuid.uuid4().hex[:8]}_")
    page_id = await run(lambda: gs.slides_add_slide(file_id, requests, index=index))
    await run(lambda: gs.slides_set_background(file_id, page_id, theme.palette.background))

    renumbered = await _renumber_pages(file_id, theme, run)

    where = f"at position {index + 1} of {total + 1}"
    marked = f', marked "{mark}"' if mark else " (this deck carries no classification mark)"
    tail = f"; renumbered {renumbered} page number(s)" if renumbered else ""
    return f"added a {archetype} slide {where} (slide id {page_id}){marked}{tail}"


_PAGE_NO_RE = re.compile(r"^\d{1,3}$")


async def _renumber_pages(file_id: str, theme, run) -> int:
    """Rewrite the page-number marks so they match the new slide order.

    Inserting or deleting a slide otherwise leaves every later number stale.
    Only shapes that sit where the theme puts the page number AND contain
    nothing but digits are touched, so body text is never rewritten.
    """
    from services import google_service as gs

    c = theme.chrome
    geometry = await run(lambda: gs.slides_page_geometry(file_id))
    fixed = 0
    for page in geometry.get("slides") or []:
        want = str(page["index"]).zfill(2)
        for el in page.get("elements") or []:
            text = (el.get("text") or "").strip()
            if not _PAGE_NO_RE.match(text) or text == want or "left" not in el:
                continue
            at_corner = (
                abs(el["left"] - c.page_no_l) <= 0.35
                and abs(el["top"] - c.page_no_t) <= 0.35
            )
            if not at_corner:
                continue
            try:
                await run(lambda oid=el["object_id"]: gs.slides_set_shape_text(
                    file_id, oid, want
                ))
                fixed += 1
            except Exception:  # noqa: BLE001 — a stale number must not fail the edit
                logger.exception("Could not renumber page mark %s", el.get("object_id"))
    return fixed


async def _add_slide_text_box(
    db: AsyncSession,
    file_id: str,
    slide_id: str,
    text: str,
    *,
    role: str,
    box: dict | None,
    run,
) -> str:
    """Create a text box styled by the deck theme, refusing to cover anything."""
    from services import google_service as gs
    from services.decks.drive_theme import get_deck_theme
    from services.decks.slide_edit import (
        SlideEditError,
        check_placement,
        resolve_role,
        suggest_footnote_box,
    )

    if not slide_id:
        raise DriveEditError(
            "add_text_box needs the SLIDE's object id in cell_range — read_deck "
            "returns one per slide (not a shape id)."
        )
    if not text.strip():
        raise DriveEditError("add_text_box needs the text to put in the box.")

    theme, _ = await get_deck_theme(db)
    try:
        style = resolve_role(theme, role or "body")
    except SlideEditError as exc:
        raise DriveEditError(str(exc)) from exc

    geometry = await run(lambda: gs.slides_page_geometry(file_id))
    page = next(
        (s for s in geometry["slides"] if s["object_id"] == slide_id), None
    )
    if page is None:
        ids = ", ".join(s["object_id"] for s in geometry["slides"][:12])
        raise DriveEditError(
            f'No slide "{slide_id}" in this deck. Slide ids are: {ids}.'
        )

    canvas_w, canvas_h = geometry["width_in"], geometry["height_in"]
    if box is None:
        if (role or "").strip().lower() != "footnote":
            raise DriveEditError(
                "add_text_box needs a box: left, top, width and height in inches. "
                "Read the deck first — read_deck reports each shape's position, so "
                "you can find a clear area rather than guessing."
            )
        # Footnotes have one obvious home, so placing them is not a guess.
        box = suggest_footnote_box(page["elements"], canvas_w, canvas_h, theme)

    try:
        placement = {k: float(box[k]) for k in ("left", "top", "width", "height")}
    except (KeyError, TypeError, ValueError) as exc:
        raise DriveEditError(
            "box must give left, top, width and height as numbers of inches."
        ) from exc

    try:
        check_placement(placement, page["elements"], canvas_w, canvas_h)
    except SlideEditError as exc:
        raise DriveEditError(str(exc)) from exc

    body = text.upper() if style.pop("upper", False) else text
    object_id = await run(lambda: gs.slides_add_textbox(
        file_id, slide_id, body,
        left_in=placement["left"], top_in=placement["top"],
        width_in=placement["width"], height_in=placement["height"],
        **style,
    ))
    return (
        f"added a {role or 'body'} text box (id {object_id}) at "
        f"{placement['left']:.2f}in, {placement['top']:.2f}in — "
        f"{style['font']} {style['size_pt']:g}pt in the deck's own style"
    )


_SLIDE_FIELDS = "pageSize,slides(objectId,pageElements)"


def _box_text(box: dict) -> str:
    return f"{box['left']:.2f},{box['top']:.2f} {box['width']:.2f}x{box['height']:.2f}in"


async def _retheme(db: AsyncSession, file_id: str, run) -> str:
    """Put the whole deck in the house theme where it is. Nothing is moved or removed."""
    from services import google_service as gs
    from services.decks import retheme
    from services.decks.drive_theme import get_deck_theme

    theme, _ = await get_deck_theme(db)
    deck = await run(lambda: gs.slides_get(file_id))
    if not deck.get("slides"):
        raise DriveEditError("That deck has no slides to restyle.")

    # The deck's own theme first: what follows it changes by itself, and the
    # slide-by-slide pass below has to know which colours the theme now holds.
    scheme = retheme.Scheme.of_deck(deck)
    theme_note = ""
    try:
        requests, themed = retheme.theme_requests(deck, theme)
        await run(lambda: gs.slides_batch(file_id, requests))
        scheme = themed
    except Exception as exc:  # noqa: BLE001 — the slides can still be restyled one by one
        logger.warning("Retheme: the deck's own theme could not be changed (%s)", exc)
        theme_note = (
            " The deck's built-in theme could not be changed, so a slide added by hand "
            "later will come in the old look: apply the theme again after adding any."
        )

    per_slide, counts = retheme.slide_requests(deck, theme, scheme)
    done = 0
    for first, last, requests in retheme.batches(per_slide):
        try:
            await run(lambda r=requests: gs.slides_batch(file_id, r))
        except Exception as exc:  # noqa: BLE001 — say exactly how far it got
            logger.exception("Retheme stopped at slides %d-%d of %s", first, last, file_id)
            raise DriveEditError(
                (f"Slides 1 to {done} are in the house theme. " if done else "Nothing was restyled. ")
                + f"Google refused the change to slides {first} to {last}: {exc}. "
                "Tell the user how far it got; File → Version history in Slides restores the deck as it was."
            ) from exc
        done = last

    if not theme_note:
        try:
            fonts = retheme.master_text_requests(deck, theme)
            await run(lambda: gs.slides_batch(file_id, fonts))
        except Exception as exc:  # noqa: BLE001 — only affects slides added later
            logger.warning("Retheme: placeholder fonts on the master were not changed (%s)", exc)
            theme_note = (
                " A slide added by hand later will have the new colours but the old font."
            )

    def n(count: int, one: str, many: str | None = None) -> str:
        return f"{count} {one if count == 1 else (many or one + 's')}"

    parts = [n(counts.text, "piece of text", "pieces of text")]
    if counts.fills:
        parts.append(n(counts.fills, "filled box", "filled boxes"))
    if counts.lines:
        parts.append(n(counts.lines, "line"))
    if counts.tables:
        parts.append(n(counts.tables, "table"))
    summary = (
        f"put {n(counts.slides, 'slide')} in the house theme "
        f"({theme.fonts.display}, the theme's background and text colours): restyled {', '.join(parts)}"
    )
    summary += (
        f". {n(counts.pictures, 'picture')} left exactly as and where "
        f"{'it was' if counts.pictures == 1 else 'they were'}"
        if counts.pictures else ". Nothing was moved, resized or removed"
    )
    if counts.kept_colours:
        summary += (
            f". Kept {n(counts.kept_colours, 'run')} of coloured text the author chose "
            "that still reads on the new background"
        )
    if counts.picture_backgrounds:
        several = len(counts.picture_backgrounds) > 1
        summary += (
            f". Slide{'s' if several else ''} " + ", ".join(str(i) for i in counts.picture_backgrounds)
            + f" {'have' if several else 'has'} a picture as {'their' if several else 'its'} background, "
            "which was kept, so only the font changed there"
        )
    if counts.word_art:
        summary += f". {n(counts.word_art, 'piece')} of word art cannot be restyled and still looks as before"
    summary += (
        ". Text sizes and positions are unchanged; the classification mark and page "
        "numbers of a built deck are not added" + ("." + theme_note if theme_note else "")
    )
    return summary.rstrip(".")


async def _copy_images(
    file_id: str,
    slide_id: str,
    source_file_id: str,
    source_ids: list[str],
    box: dict | None,
    run,
) -> str:
    """Copy pictures from another deck (or this one) onto one slide of this deck."""
    from services import google_service as gs
    from services.decks import slide_images
    from services.decks.slide_edit import SlideEditError

    if not slide_id:
        raise DriveEditError(
            "copy_image needs the id of the SLIDE the pictures go on in cell_range — "
            "read_deck returns one per slide."
        )
    if not source_ids:
        raise DriveEditError(
            "copy_image needs source_ids: the ids of the pictures to copy, or a slide id "
            "for every picture on that slide. read_deck on the source deck lists them."
        )
    target = await run(lambda: gs.slides_get(file_id, _SLIDE_FIELDS))
    source = target
    if source_file_id and source_file_id != file_id:
        try:
            source = await run(lambda: gs.slides_get(source_file_id, _SLIDE_FIELDS))
        except Exception as exc:  # noqa: BLE001 — the reason is what the user needs
            raise DriveEditError(
                f"Could not read the deck the pictures are in ({exc}). It has to be a Google "
                "Slides deck the account can open; a PowerPoint file is converted first with "
                "convert_drive_file."
            ) from exc
    try:
        batches, placed, problems = slide_images.copy_requests(source, target, slide_id, source_ids, box)
    except SlideEditError as exc:
        raise DriveEditError(str(exc)) from exc

    # One request for all of them; if Google refuses, one picture at a time so
    # a single bad picture does not cost the rest.
    arrived: list[dict] = []
    try:
        await run(lambda: gs.slides_batch(file_id, [r for b in batches for r in b]))
        arrived = placed
    except Exception:  # noqa: BLE001
        for requests, item in zip(batches, placed):
            try:
                await run(lambda r=requests: gs.slides_batch(file_id, r))
                arrived.append(item)
            except Exception as exc:  # noqa: BLE001
                problems.append(f"Google would not copy {item['source_id']} ({exc})")
    if not arrived:
        raise DriveEditError("No picture was copied: " + "; ".join(problems) + ".")

    page = next(p for p in target.get("slides") or [] if p.get("objectId") == slide_id)
    lines = "; ".join(
        f"{p['object_id']} at {_box_text(p)} (from {p['source_id']})" if "left" in p
        else f"{p['object_id']} (from {p['source_id']})"
        for p in arrived
    )
    summary = f"copied {len(arrived)} picture{'s' if len(arrived) != 1 else ''} onto slide {slide_id}: {lines}"
    cropped = [p["object_id"] for p in arrived if p.get("cropped")]
    if cropped:
        summary += (
            f". {len(cropped)} of them ({', '.join(cropped)}) had been cropped in the original; Google "
            "does not copy a crop, so the whole picture now sits in the same frame — tell the user"
        )
    covered = slide_images.covered_text(page, arrived)
    if covered:
        summary += (
            f". The copy now sits over text already on the slide ({', '.join(covered)}): "
            "move one or the other with move_element"
        )
    if problems:
        summary += ". Not copied: " + "; ".join(problems)
    return summary


async def _add_image(file_id: str, slide_id: str, url: str, box: dict | None, run) -> str:
    from services import google_service as gs
    from services.decks import slide_images
    from services.decks.slide_edit import SlideEditError

    if not slide_id:
        raise DriveEditError("add_image needs the SLIDE's object id in cell_range — read_deck returns one per slide.")
    target = await run(lambda: gs.slides_get(file_id, _SLIDE_FIELDS))
    try:
        requests, new_id = slide_images.add_request(target, slide_id, url, box)
    except SlideEditError as exc:
        raise DriveEditError(str(exc)) from exc
    try:
        await run(lambda: gs.slides_batch(file_id, requests))
    except Exception as exc:  # noqa: BLE001 — almost always the address
        raise DriveEditError(
            f"Google could not fetch a picture from that address ({exc}). It has to be a PNG, "
            "JPEG or GIF under 50 MB that opens without signing in."
        ) from exc
    return f"added the picture (id {new_id}) to slide {slide_id}, fitted inside the box you gave"


async def _move_element(file_id: str, object_id: str, box: dict | None, run) -> str:
    from services import google_service as gs
    from services.decks import slide_images
    from services.decks.slide_edit import SlideEditError

    if not object_id:
        raise DriveEditError("move_element needs the element's object id in cell_range — read_deck lists them.")
    deck = await run(lambda: gs.slides_get(file_id, _SLIDE_FIELDS))
    try:
        request, before, after = slide_images.move_request(deck, object_id, box)
    except SlideEditError as exc:
        raise DriveEditError(str(exc)) from exc
    await run(lambda: gs.slides_batch(file_id, [request]))
    return f"moved {object_id} from {_box_text(before)} to {_box_text(after)}"


async def _delete_element(file_id: str, object_id: str, run) -> str:
    """Remove one thing from a slide: a picture, shape, table, line, group or text box."""
    from services import google_service as gs
    from services.decks import deck_elements

    if not object_id:
        raise DriveEditError(
            "delete_element needs the element's object id in cell_range — read_deck lists "
            "every picture, shape, table and text box with its id."
        )
    deck = await run(lambda: gs.slides_get(file_id, "slides(objectId,pageElements)"))
    numbers = {p.get("objectId"): i for i, p in enumerate(deck.get("slides") or [], start=1)}
    if object_id in numbers:
        raise DriveEditError(
            f"{object_id} is slide {numbers[object_id]}, not something on a slide. "
            "Use delete_slide to remove a whole slide."
        )
    hit = deck_elements.find(deck, object_id)
    if hit is None:
        raise DriveEditError(
            f'Nothing with the id "{object_id}" in this deck, so nothing was deleted. '
            "Read it again with read_deck — ids change when a slide is rebuilt."
        )
    page, el, _, _ = hit
    item = deck_elements.describe(el)
    await run(lambda: gs.slides_delete_object(file_id, object_id))
    what = deck_elements.label(item)
    said = f' ("{_quote(item["text"], 40)}")' if item.get("text") else ""
    return f"deleted the {what} {object_id}{said} from slide {numbers[page.get('objectId')]}"


async def copy_file(db: AsyncSession, user_id: uuid.UUID, file_id: str, name: str = "") -> str:
    """Make a copy of a Drive file to work on, leaving the original alone.

    The copy is a new file with a new id. The user's edit grant on the
    original, when there is one, is carried onto it, as it is for a conversion.
    """
    from services import google_service as gs

    meta = await _meta(file_id)
    if await _is_truth(db, file_id, meta.get("parents") or ()):
        raise DriveEditError(TRUTH_COPY_MESSAGE)
    source_name = meta.get("name") or file_id
    if meta.get("mimeType") == "application/vnd.google-apps.folder":
        raise DriveEditError(f'"{source_name}" is a folder. Copy one file at a time.')
    missing = write_access_missing()
    if missing:
        raise DriveEditError(missing)

    loop = asyncio.get_event_loop()
    try:
        copied = await loop.run_in_executor(None, lambda: gs.drive_copy_file(file_id, name))
    except Exception as exc:  # noqa: BLE001 — surfaced to the user, not swallowed
        logger.exception("Drive copy failed for %s", file_id)
        hint = (
            ""
            if has_full_drive_write()
            else (
                " Little Gerry's Google connection can only write to files it created itself, "
                "and copying someone else's file needs more: reconnect Google Workspace in "
                "Settings and tick every permission box."
            )
        )
        raise DriveEditError(f'Could not copy "{source_name}": {exc}.{hint}') from exc
    if not copied.get("id"):
        raise DriveEditError(f'Drive would not copy "{source_name}".')

    inherited = await get_active_grant(db, user_id, file_id) is not None
    if inherited:
        await grant(
            db, user_id, copied["id"],
            file_name=copied.get("name", ""), mime_type=copied.get("mime_type", ""),
            file_url=copied.get("url", ""),
        )
    permission = (
        "Your edit permission carried across, so it is ready to edit now."
        if inherited
        else "Ask for edit permission on this NEW id (request_drive_edit_permission) before changing it."
    )
    return (
        f'Copied "{source_name}".\n'
        f'New file: "{copied.get("name", "")}"\n'
        f'New file_id: {copied["id"]}\n'
        f'Link: {copied.get("url", "")}\n'
        f"{permission} The original is unchanged and keeps its own link. Everything in it "
        "came across as it was, pictures included. Give the user the new link and use the "
        "NEW file_id from now on."
    )


async def convert_to_google(
    db: AsyncSession, user_id: uuid.UUID, file_id: str
) -> str:
    """Make an editable Google copy of a Word/Excel/PowerPoint file on Drive.

    The source is left alone — Drive conversion always produces a new file with
    a new id — and the user's edit grant is carried onto the copy so they are
    not asked to approve the same document twice.
    """
    from services import google_service as gs

    meta = await _meta(file_id)
    if await _is_truth(db, file_id, meta.get("parents") or ()):
        raise DriveEditError(TRUTH_COPY_MESSAGE)
    mime = meta.get("mimeType", "")
    name = meta.get("name") or file_id
    if mime in (DOC_MIME, SHEET_MIME, SLIDES_MIME):
        raise DriveEditError(
            f'"{name}" is already a native Google file and can be edited directly — '
            "no conversion is needed."
        )
    if mime not in _CONVERTIBLE_MIMES:
        raise DriveEditError(
            f'"{name}" is a {mime or "binary"} file, which Drive cannot convert into a '
            "Google document. Word, Excel, PowerPoint, RTF and OpenDocument files can "
            "be converted; PDFs and images cannot."
        )

    missing = write_access_missing()
    if missing:
        raise DriveEditError(missing)

    loop = asyncio.get_event_loop()
    try:
        copied = await loop.run_in_executor(
            None, lambda: gs.drive_convert_to_google(file_id)
        )
    except Exception as exc:  # noqa: BLE001 — surfaced to the user, not swallowed
        logger.exception("Drive conversion failed for %s", file_id)
        raise DriveEditError(f'Could not convert "{name}": {exc}') from exc
    if not copied.get("id"):
        raise DriveEditError(f'Drive would not convert "{name}".')

    inherited = await get_active_grant(db, user_id, file_id) is not None
    if inherited:
        await grant(
            db,
            user_id,
            copied["id"],
            file_name=copied.get("name", ""),
            mime_type=copied.get("mime_type", ""),
            file_url=copied.get("url", ""),
        )

    kind = {DOC_MIME: "Google Doc", SHEET_MIME: "Google Sheet", SLIDES_MIME: "Google Slides deck"}.get(
        copied.get("mime_type", ""), "Google file"
    )
    permission = (
        "Your edit permission carried across, so it is ready to edit now."
        if inherited
        else "Ask for edit permission on this NEW id before changing it."
    )
    return (
        f'Converted "{copied.get("source_name", name)}" into a {kind}.\n'
        f'New file: "{copied.get("name", "")}"\n'
        f'New file_id: {copied["id"]}\n'
        f'Link: {copied.get("url", "")}\n'
        f"{permission} The original {_CONVERTIBLE_MIMES.get(mime, '')} file is unchanged "
        "and keeps its own link — tell the user the copy is a separate document, and "
        "use the NEW file_id from now on."
    )


def _quote(text: str, limit: int = 60) -> str:
    """A single-line, length-capped rendering of text for an error message."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


async def _no_change_report(
    file_id: str, name: str, find: str, replace: str, run
) -> str:
    """Explain a zero-match replace, distinguishing 'already done' from 'not there'.

    A model that is told only "not found" tries again with a different guess;
    told the replacement is already in place, it stops.
    """
    from services import google_service as gs

    try:
        body = await run(lambda: gs.docs_plain_text(file_id))
    except Exception:  # noqa: BLE001 — the diagnosis is optional, the refusal is not
        body = ""
    if replace and body and replace in body:
        return (
            f'No change needed: "{_quote(find)}" is not in "{name}", but '
            f'"{_quote(replace)}" already is — this edit has already been applied. '
            "Do not repeat it. Re-read the document if you are unsure of its current state."
        )
    return (
        f'No change: "{_quote(find)}" does not appear in "{name}". The document was '
        "not modified. Re-read it with read_drive_file and copy the target text "
        "exactly as it appears, including spacing, rather than guessing again."
    )


async def _replace_in_doc(
    file_id: str,
    name: str,
    find: str,
    replace: str,
    occurrence: int | None,
    all_occurrences: bool,
    run,
) -> str | None:
    """Replace one occurrence in a Google Doc. Returns None when nothing matched.

    Refuses an ambiguous multi-match instead of changing them all: form and
    contract templates repeat the same blank placeholder in every field, so a
    replace-everything write scatters one answer across the whole document.
    """
    from services import google_service as gs

    found = await run(lambda: gs.docs_find_occurrences(file_id, find))
    matches = found["matches"]

    if not found["indexable"]:
        # Emoji or other non-BMP text makes index maths unsafe; fall back.
        result = await run(lambda: gs.docs_replace_text(file_id, find, replace))
        n = result["occurrences"]
        if n == 0:
            return None
        return f'replaced {n} occurrence{"s" if n != 1 else ""} of "{_quote(find)}"'

    if not matches:
        return None

    if all_occurrences:
        result = await run(lambda: gs.docs_replace_text(file_id, find, replace))
        n = result["occurrences"]
        return f'replaced all {n} occurrence{"s" if n != 1 else ""} of "{_quote(find)}"'

    if len(matches) > 1 and occurrence is None:
        listing = "\n".join(
            f"  {i}. …{m['before'][-45:]}[{_quote(find, 30)}]{m['after'][:45]}…"
            for i, m in enumerate(matches[:8], start=1)
        )
        more = f"\n  (and {len(matches) - 8} more)" if len(matches) > 8 else ""
        raise DriveEditError(
            f'Nothing was changed. "{_quote(find)}" appears {len(matches)} times in '
            f'"{name}", so replacing it would write the same text into all of them — '
            "that is how a form ends up with one answer in every blank.\n"
            f"{listing}{more}\n"
            "Either pass occurrence=<number from the list above> to change exactly "
            "one, or extend 'find' with enough surrounding text to be unique (for "
            "example include the label that precedes it). Pass all_occurrences=true "
            "only when you genuinely mean every one."
        )

    index = 1 if occurrence is None else occurrence
    if index < 1 or index > len(matches):
        raise DriveEditError(
            f'Nothing was changed. occurrence={index} was requested but '
            f'"{_quote(find)}" appears {len(matches)} time(s) in "{name}".'
        )
    target = matches[index - 1]
    if not target["contiguous"]:
        raise DriveEditError(
            f'Nothing was changed. That occurrence of "{_quote(find)}" straddles a '
            "table cell or section boundary, so it cannot be replaced as one block. "
            "Target a shorter run of text that sits inside a single paragraph or cell."
        )

    await run(lambda: gs.docs_replace_range(file_id, target["start"], target["end"], replace))
    where = f" (occurrence {index} of {len(matches)})" if len(matches) > 1 else ""
    return f'replaced "{_quote(find)}" with "{_quote(replace) or "nothing"}"{where}'


async def _verify_doc_edit(file_id: str, find: str, replace: str, run) -> str:
    """Re-read the doc and show the text around the change.

    Without this the model only knows what it asked for, not what landed, so it
    reports success on a garbled document — or retries an edit that worked.
    """
    from services import google_service as gs

    try:
        body = await run(lambda: gs.docs_plain_text(file_id))
    except Exception:  # noqa: BLE001 — verification is best-effort
        return ""
    at = body.find(replace)
    if at == -1:
        return (
            "\n\nWARNING: re-reading the document does not show the new text. "
            "Read it with read_drive_file before making any further edit."
        )
    window = " ⏎ ".join(body[max(0, at - 120) : at + len(replace) + 120].splitlines())
    note = f"\n\nVerified — the document now reads:\n…{window}…"
    copies = body.count(replace)
    if copies > 1:
        note += (
            f"\n\nWARNING: that text now appears {copies} times in the document. "
            "If it should appear once, read the file and remove the duplicates "
            "before doing anything else."
        )
    if find and find in body:
        note += (
            f'\n\nNote: "{_quote(find)}" still appears elsewhere in the document. '
            "That is expected if you deliberately changed only one occurrence."
        )
    return note


async def apply_edit(
    db: AsyncSession,
    user_id: uuid.UUID,
    file_id: str,
    mode: str,
    *,
    text: str = "",
    find: str = "",
    replace: str = "",
    cell_range: str = "",
    values: list[list] | None = None,
    role: str = "",
    box: dict | None = None,
    slide: dict | None = None,
    position: int | None = None,
    occurrence: int | None = None,
    all_occurrences: bool = False,
    source_file_id: str = "",
    source_ids: list[str] | None = None,
    conversation_id: uuid.UUID | None = None,
) -> str:
    """Perform one edit on a granted Drive file and return a summary line.

    Raises ``DriveEditError`` when there is no active grant, when the mode does
    not suit the file type, or when Google rejects the write.

    A company-truth file is edited only for its owner, the grant ends with the
    edit, and the edit is raised as an approval for the owner to review
    (``conversation_id`` shows it in that chat).
    """
    from googleapiclient.errors import HttpError

    from services import google_service as gs

    # Before the grant, so anyone else is told why and not to ask for permission.
    is_truth = await _is_truth(db, file_id)
    if is_truth:
        await _require_truth_owner(db, user_id)

    row = await get_active_grant(db, user_id, file_id)
    if row is None:
        raise DriveEditError(
            "No edit permission for that file. Ask the user for it with "
            "request_drive_edit_permission — permission is per file and they grant "
            "it by clicking Allow."
        )

    missing = write_access_missing()
    if missing:
        raise DriveEditError(missing)

    meta = await _meta(file_id)
    mime = meta.get("mimeType", "")
    name = meta.get("name") or row.file_name or file_id
    loop = asyncio.get_event_loop()

    def _run(fn):
        return loop.run_in_executor(None, fn)

    # A file put in the truth folder since the last sync is truth as well.
    if not is_truth and await _is_truth(db, file_id, meta.get("parents") or ()):
        is_truth = True
        await _require_truth_owner(db, user_id)
    truth_before: str | None = None
    if is_truth:
        if not _is_truth_text(mime):
            raise DriveEditError(
                f'"{name}" is in the company truth folder but is not a text section, so it '
                "is not edited from here. Change it in Google Drive."
            )
        truth_before = await _read_text(file_id)

    try:
        if mime == DOC_MIME:
            if mode == "append":
                if not text:
                    raise DriveEditError("append needs text.")
                body = text if text.startswith("\n") else "\n" + text
                await _run(lambda: gs.docs_append_text(file_id, body))
                summary = f"appended {len(text):,} characters"
            elif mode == "replace":
                if not find:
                    raise DriveEditError("replace needs find.")
                summary = await _replace_in_doc(
                    file_id, name, find, replace, occurrence, all_occurrences, _run
                )
                if summary is None:
                    return await _no_change_report(file_id, name, find, replace, _run)
            elif mode == "overwrite":
                if not text:
                    raise DriveEditError("overwrite needs the full replacement text.")
                await _run(lambda: gs.docs_overwrite_text(file_id, text))
                summary = f"rewrote the whole document ({len(text):,} characters)"
            else:
                raise DriveEditError(
                    f'Google Docs support append, replace and overwrite — not "{mode}".'
                )

        elif mime == SHEET_MIME:
            if mode == "set_cells":
                if not cell_range or not values:
                    raise DriveEditError("set_cells needs cell_range and values.")
                await _run(lambda: gs.sheets_update_range(file_id, cell_range, values))
                summary = f"updated {cell_range} ({len(values)} row(s))"
            elif mode == "append":
                if not values:
                    raise DriveEditError("appending to a sheet needs values (one row).")
                target = cell_range or "A:Z"
                first = values[0] if isinstance(values[0], list) else list(values)
                await _run(lambda: gs.sheets_append_row(file_id, target, first))
                summary = f"appended a row to {target}"
            elif mode == "add_tab":
                title = (text or "").strip()
                if not title:
                    raise DriveEditError("add_tab needs the new tab's name in text.")
                rows = [r for r in (values or []) if isinstance(r, list)]
                await _run(lambda: gs.sheets_add_tab(file_id, title, frozen_rows=1 if rows else 0))
                if rows:
                    await _run(lambda: gs.sheets_update_range(file_id, f"'{title}'!A1", rows))
                    await _run(lambda: gs.sheets_bold_header(file_id, title))
                    summary = f'added tab "{title}" with {len(rows)} row(s) (header frozen)'
                else:
                    summary = f'added empty tab "{title}"'
            elif mode == "set_dropdown":
                if not cell_range:
                    raise DriveEditError("set_dropdown needs cell_range like 'Tab'!C2:C200 (tab name included).")
                opts = [str(o) for row in (values or []) for o in (row if isinstance(row, list) else [row])]
                if not opts:
                    raise DriveEditError("set_dropdown needs the options in values, e.g. [[\"Open\", \"Done\"]].")
                n = await _run(lambda: gs.sheets_set_dropdown(file_id, cell_range, opts, strict=not all_occurrences))
                where = f"{n} cell(s) in {cell_range}" if n else cell_range
                summary = f"put a dropdown ({', '.join(opts[:6])}{'…' if len(opts) > 6 else ''}) on {where}"
            elif mode == "move_tab":
                title = (text or "").strip()
                if not title or position is None:
                    raise DriveEditError("move_tab needs the tab name in text and the new 1-based position.")
                order = await _run(lambda: gs.sheets_move_tab(file_id, title, int(position)))
                summary = f'moved tab "{title}" to position {position}; tabs are now: {", ".join(order)}'
            else:
                raise DriveEditError(
                    f'Google Sheets support set_cells, append, add_tab, set_dropdown and move_tab — not "{mode}".'
                )

        elif mime == SLIDES_MIME:
            if mode == "replace":
                if not find:
                    raise DriveEditError("replace needs find.")
                result = await _run(lambda: gs.slides_replace_text(file_id, find, replace))
                n = result["occurrences"]
                if n == 0:
                    return (
                        f'No change: "{find}" does not appear in "{name}". '
                        "The deck was not modified."
                    )
                summary = f"replaced {n} occurrence{'s' if n != 1 else ''} of \"{find}\""
            elif mode == "set_shape":
                if not cell_range:
                    raise DriveEditError(
                        "set_shape needs the shape's object id — read the deck first "
                        "with read_deck, which returns one per text box."
                    )
                await _run(lambda: gs.slides_set_shape_text(file_id, cell_range, text))
                summary = f"rewrote shape {cell_range} ({len(text):,} characters)"
            elif mode == "delete_slide":
                if not cell_range:
                    raise DriveEditError(
                        "delete_slide needs the slide's object id — read_deck returns one "
                        "per slide."
                    )
                await _run(lambda: gs.slides_delete_slide(file_id, cell_range))
                from services.decks.drive_theme import get_deck_theme

                theme, _ = await get_deck_theme(db)
                fixed = await _renumber_pages(file_id, theme, _run)
                summary = f"deleted slide {cell_range}" + (
                    f" and renumbered {fixed} page number(s)" if fixed else ""
                )
            elif mode == "add_text_box":
                summary = await _add_slide_text_box(
                    db, file_id, cell_range, text, role=role, box=box, run=_run
                )
            elif mode in ("delete_element", "delete_shape"):
                summary = await _delete_element(file_id, cell_range, _run)
            elif mode == "add_slide":
                summary = await _add_slide(
                    db, file_id, slide=slide, position=position, run=_run
                )
            elif mode == "retheme":
                summary = await _retheme(db, file_id, _run)
            elif mode == "copy_image":
                summary = await _copy_images(
                    file_id, cell_range, source_file_id, source_ids or [], box, _run
                )
            elif mode == "add_image":
                summary = await _add_image(file_id, cell_range, text, box, _run)
            elif mode == "move_element":
                summary = await _move_element(file_id, cell_range, box, _run)
            else:
                raise DriveEditError(
                    "Google Slides support replace, set_shape, add_text_box, add_slide, "
                    "retheme, copy_image, add_image, move_element, delete_element and "
                    f'delete_slide — not "{mode}".'
                )

        elif _is_text_file(mime):
            if mode == "overwrite":
                if not text:
                    raise DriveEditError("overwrite needs the full replacement text.")
                new_text = text
            elif mode in ("append", "replace"):
                current = await _run(lambda: gs.drive_get_content(file_id, max_chars=None))
                existing = current.get("content", "")
                if mode == "append":
                    if not text:
                        raise DriveEditError("append needs text.")
                    new_text = existing + ("" if existing.endswith("\n") else "\n") + text
                else:
                    if not find:
                        raise DriveEditError("replace needs find.")
                    if find not in existing:
                        return (
                            f'No change: "{find}" does not appear in "{name}". '
                            "The file was not modified."
                        )
                    new_text = existing.replace(find, replace)
            else:
                raise DriveEditError(f'Text files support append, replace and overwrite — not "{mode}".')
            await _run(
                lambda: gs.drive_update_bytes(file_id, new_text.encode("utf-8"), mime or "text/plain")
            )
            summary = f"saved {len(new_text):,} characters"

        elif mime in _CONVERTIBLE_MIMES:
            raise DriveEditError(
                f'"{name}" is a {_CONVERTIBLE_MIMES[mime]} file, not a native Google '
                "document, so its text cannot be edited in place — writing to it would "
                "corrupt the file. Call convert_drive_file on it: that makes a Google "
                "Docs copy you can edit immediately, carries your edit permission "
                "across, and leaves the original untouched. Tell the user the copy is "
                "a new file with its own link before you start changing it."
            )

        else:
            raise DriveEditError(
                f'"{name}" is a {mime or "binary"} file — Gerry can edit Google Docs, '
                "Google Sheets, Google Slides and plain-text files in place, but not "
                "this type. Uploading a replacement with upload_to_drive is the "
                "alternative."
            )
    except HttpError as exc:
        status = getattr(getattr(exc, "resp", None), "status", None)
        if status == 403:
            extra = (
                ""
                if has_full_drive_write()
                else (
                    " Little Gerry's Google connection can only write to files it created "
                    "itself; to let it edit anything else in the Drive, reconnect Google "
                    "Workspace in Settings and tick every permission box."
                )
            )
            raise DriveEditError(
                f'Google refused the edit to "{name}" (403) — the account may only have '
                f"view access to that file.{extra}"
            ) from exc
        raise DriveEditError(f'Google rejected the edit to "{name}": {exc}') from exc
    except DriveEditError:
        raise
    except Exception as exc:  # noqa: BLE001 — surfaced to the user, not swallowed
        logger.exception("Drive edit failed for %s", file_id)
        raise DriveEditError(f'Could not edit "{name}": {exc}') from exc

    row.edit_count += 1
    row.last_used_at = datetime.now(timezone.utc)
    if meta.get("name"):
        row.file_name = meta["name"][:500]
    await db.flush()

    if truth_before is not None:
        return await _finish_truth_edit(
            db, user_id, row, meta, mode, summary, truth_before, conversation_id
        )

    check = ""
    if mime == DOC_MIME and mode == "replace" and replace:
        check = await _verify_doc_edit(file_id, find, replace, _run)

    return (
        f'Edited "{name}" — {summary}. The change is live in Google Drive now; '
        "File → Version history there restores the previous version." + check
    )
