"""Suggested changes to company truth: raised by the assistant, decided by its owner.

When something the assistant reads contradicts company truth, company truth
stays in force and the conflict goes to the administrator as an approval: the
entry, what it would say instead, why, and the evidence. Approving writes that
one change to the Drive file (``drive_edit.apply_approved_truth_change``) and
puts the result back in front of them; turning it down is remembered, so the
same suggestion is not raised twice.

Kept where skills are kept: on the hub, or locally for a brand with no hub.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from brand import get_brand
from models.db.truth_proposal import TruthProposal
from models.db.user import User
from services import company_context
from services import skills as skill_store

logger = logging.getLogger(__name__)

PROPOSAL_INTENT = "truth_proposal"
MAX_TEXT_CHARS = 4_000
MAX_EVIDENCE = 8


class ProposalError(Exception):
    """A refusal the caller reports as it is."""


class ProposalUnavailable(ProposalError):
    """There is nowhere to send a suggestion from here."""


def enabled() -> bool:
    return skill_store.enabled()


def stored_here() -> bool:
    return skill_store.stored_here()


def _norm(text: str) -> str:
    return " ".join((text or "").split()).lower()


def fingerprint(file_id: str, current_text: str, proposed_text: str) -> str:
    raw = "\x1f".join([file_id, _norm(current_text), _norm(proposed_text)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clean_evidence(raw: Any) -> list[dict[str, str]]:
    items = raw if isinstance(raw, list) else [raw] if raw else []
    out: list[dict[str, str]] = []
    for item in items[:MAX_EVIDENCE]:
        if isinstance(item, str):
            item = {"source": "", "ref": "", "quote": item}
        if not isinstance(item, dict):
            continue
        entry = {
            "source": " ".join(str(item.get("source") or "").split())[:60],
            "ref": str(item.get("ref") or "").strip()[:500],
            "quote": str(item.get("quote") or "").strip()[:1500],
        }
        if entry["ref"] or entry["quote"]:
            out.append(entry)
    return out


async def resolve_section(db: AsyncSession, section: str) -> tuple[str, str]:
    """(Drive file id, name) of the company-truth section the assistant named."""
    wanted = _norm(section)
    manifest = [s for s in await company_context.get_sections_manifest(db) if isinstance(s, dict)]
    if not manifest:
        root = await company_context.get_drive_file_id(db)
        if not root:
            raise ProposalError("Company truth is not set up on this computer.")
        return root, "Company context"
    for s in manifest:
        name = str(s.get("name") or "")
        if wanted and wanted in (_norm(str(s.get("file_id") or "")), _norm(name), _norm(company_context._section_title(name))):
            return str(s["file_id"]), name
    close = [s for s in manifest if wanted and wanted in _norm(str(s.get("name") or ""))]
    if len(close) == 1:
        return str(close[0]["file_id"]), str(close[0].get("name") or "")
    names = ", ".join(company_context._section_title(str(s.get("name") or "")) for s in manifest)
    raise ProposalError(f"Name the company-truth section the entry is in. The sections are: {names}.")


async def propose(
    db: AsyncSession,
    actor: User,
    *,
    section_file_id: str,
    section_name: str = "",
    current_text: str = "",
    proposed_text: str,
    reason: str,
    evidence: Any,
    agent: str = "",
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Record a suggestion and ask the administrator. Does not commit.

    Returns ``{"status": ...}``: raised, already_waiting, already_applied or
    rejected_before (with when and why).
    """
    current_text = (current_text or "").strip("\n")
    proposed_text = (proposed_text or "").strip("\n")
    reason = " ".join((reason or "").split())
    proof = _clean_evidence(evidence)
    if not proposed_text.strip():
        raise ProposalError("Say what the entry should read instead (proposed_text).")
    if len(current_text) > MAX_TEXT_CHARS or len(proposed_text) > MAX_TEXT_CHARS:
        raise ProposalError(f"Suggest one entry at a time, at most {MAX_TEXT_CHARS} characters.")
    if _norm(current_text) == _norm(proposed_text):
        raise ProposalError("The suggested wording is the same as what is there.")
    if not reason:
        raise ProposalError("Say why company truth may be out of date (reason).")
    if not proof:
        raise ProposalError(
            "A suggestion needs its evidence: where the newer information came from (source, "
            "ref) and what it says (quote)."
        )
    if not await company_context.is_company_truth(db, section_file_id):
        raise ProposalError("That is not a company-truth section here.")
    cached = await company_context._read_setting(db, company_context.KEY_MD, "")
    if current_text and cached and current_text.strip() not in cached:
        raise ProposalError(
            "That wording is not in company truth. Quote the entry exactly as the COMPANY "
            "CONTEXT block has it, or leave current_text empty to suggest a new line."
        )

    mark = fingerprint(section_file_id, current_text, proposed_text)
    earlier = (
        await db.execute(
            select(TruthProposal)
            .where(TruthProposal.fingerprint == mark, TruthProposal.status != "failed")
            .order_by(TruthProposal.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if earlier is not None:
        if earlier.status == "rejected":
            return {
                "status": "rejected_before",
                "when": earlier.resolved_at.date().isoformat() if earlier.resolved_at else "",
                "note": earlier.resolution_note,
            }
        return {"status": "already_waiting" if earlier.status == "pending" else "already_applied"}

    proposal = TruthProposal(
        section_file_id=section_file_id,
        section_name=section_name[:500],
        current_text=current_text,
        proposed_text=proposed_text,
        reason=reason[:2000],
        evidence=proof,
        fingerprint=mark,
        status="pending",
        proposed_by=actor.id,
        origin_agent=(agent or "").strip().lower()[:50],
        origin_conversation_id=conversation_id,
    )
    db.add(proposal)
    await db.flush()

    from repositories.conversation_repo import ApprovalRepository
    from services.audit.logger import AuditLogger

    owners = await skill_store._approvers(db, "consequential")
    for owner in owners:
        await ApprovalRepository(db).create(
            user_id=owner.id,
            intent_type=PROPOSAL_INTENT,
            intent_title=f"Company truth may be out of date: {section_name or 'an entry'}"[:500],
            intent_description=(
                f"{get_brand().assistant_name} found information that disagrees with company "
                "truth and suggests this change. Nothing changes unless you approve it."
            ),
            intent_payload={
                "proposal_id": str(proposal.id),
                "section_file_id": section_file_id,
                "section_name": section_name,
                "file_url": f"https://drive.google.com/open?id={section_file_id}",
                "current_text": current_text,
                "proposed_text": proposed_text,
                "reason": proposal.reason,
                "evidence": proof,
                "raised_for": actor.display_name or actor.email,
                "conversation_id": conversation_id,
            },
            risk_level="high",
        )
    await AuditLogger(db).log(
        "company_truth.change_proposed",
        actor_id=actor.id,
        entity_type="truth_proposal",
        entity_id=proposal.id,
        payload={
            "section_file_id": section_file_id,
            "section_name": section_name,
            "fingerprint": mark,
            "reason": proposal.reason,
            "evidence": proof,
            "agent": proposal.origin_agent,
            "conversation_id": conversation_id,
            "via": "assistant",
        },
    )
    return {"status": "raised", "id": str(proposal.id), "approvers": len(owners)}


async def decide(db: AsyncSession, intent, user: User, *, approved: bool, note: str = "") -> dict[str, Any]:
    """Carry out the administrator's decision on a suggestion. Commits."""
    from services import drive_edit
    from services.audit.logger import AuditLogger

    def _result(status: str, detail: str) -> dict[str, Any]:
        return {"status": status, "action": PROPOSAL_INTENT, "detail": detail}

    payload = intent.intent_payload or {}
    try:
        proposal = await db.get(TruthProposal, uuid.UUID(str(payload.get("proposal_id"))))
    except (ValueError, TypeError):
        proposal = None
    if proposal is None:
        return _result("error", "That suggestion no longer exists.")
    if proposal.status != "pending":
        return _result("error", f"That suggestion was already {proposal.status}.")
    if not company_context.may_change_company_truth(user):
        return _result("error", "Only the administrator decides on changes to company truth.")

    name = proposal.section_name or "company truth"
    proposal.resolved_by = user.id
    proposal.resolved_at = datetime.now(timezone.utc)
    proposal.resolution_note = (note or "").strip()[:2000]
    outcome, detail, status = "rejected", "", "executed"
    if approved:
        try:
            await drive_edit.apply_approved_truth_change(
                db,
                user,
                proposal.section_file_id,
                current_text=proposal.current_text,
                proposed_text=proposal.proposed_text,
                summary=f"suggested change approved: {proposal.reason}"[:300],
                conversation_id=proposal.origin_conversation_id,
            )
            outcome = "applied"
            detail = (
                f'"{name}" is changed in Google Drive. The result is waiting under Approvals '
                "for you to keep or undo."
            )
        except drive_edit.DriveEditError as exc:
            outcome, status, detail = "failed", "error", str(exc)
            proposal.resolution_note = detail[:2000]
    else:
        detail = f'"{name}" is left as it is. The same suggestion will not be raised again.'
    proposal.status = outcome
    await AuditLogger(db).log(
        f"company_truth.proposal_{outcome}",
        actor_id=user.id,
        entity_type="truth_proposal",
        entity_id=proposal.id,
        payload={
            "section_file_id": proposal.section_file_id,
            "fingerprint": proposal.fingerprint,
            "note": proposal.resolution_note,
        },
    )
    await db.commit()
    return _result(status, detail)


async def propose_for(db: AsyncSession, user_id: uuid.UUID, **fields: Any) -> dict[str, Any]:
    """Raise a suggestion from wherever the assistant is running."""
    if stored_here():
        actor = await db.get(User, user_id)
        if actor is None:
            raise ProposalError("That user no longer exists.")
        return await propose(db, actor, **fields)

    from services.hub import client as hub

    if not hub.configured() or await hub.get_link(db, user_id) is None:
        raise ProposalUnavailable(
            "Suggestions for company truth go to the administrator through the hub. Connect "
            "this computer to the hub in Settings → Connections."
        )
    try:
        resp = await hub.request(db, user_id, "POST", "/truth-proposals", json_body=fields)
    except hub.HubError as exc:
        raise ProposalUnavailable(str(exc)) from exc
    if resp.status_code == 200 and isinstance(resp.json(), dict):
        return resp.json()
    if resp.status_code == 404:
        raise ProposalUnavailable("The hub is not running a version that takes suggestions yet.")
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    message = detail if isinstance(detail, str) and detail else f"The hub refused ({resp.status_code})."
    if resp.status_code >= 500:
        raise ProposalUnavailable(message)
    raise ProposalError(message)
