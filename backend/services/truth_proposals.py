"""Suggested changes to company truth: raised by the assistant, decided by its owner.

When something the assistant reads contradicts company truth, company truth
stays in force and the conflict goes to the administrator as an approval: the
entry, what it would say instead, why, and the evidence. Approving writes that
one change to the Drive file (``drive_edit.apply_approved_truth_change``) and
puts the result back in front of them; turning it down is remembered, so the
same suggestion is not raised twice.

An audit is the same thing in bulk, at the administrator's request: the
assistant checks every entry against the company's own records and sends one
list, grouped by file. The administrator ticks the changes to make, corrects
any wording, and approves; each file is written once and reviewed once.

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
# One approval listing everything an audit of company truth recommends.
AUDIT_INTENT = "truth_audit"
MAX_TEXT_CHARS = 4_000
MAX_EVIDENCE = 8
MAX_AUDIT_ITEMS = 40
# An audit checks company truth against the company's own records only.
_OUTSIDE_SOURCES = ("web", "internet", "online")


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


def _clean_evidence(raw: Any, *, internal_only: bool = False) -> list[dict[str, str]]:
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
        if internal_only and any(word in entry["source"].lower() for word in _OUTSIDE_SOURCES):
            continue
        if entry["ref"] or entry["quote"]:
            out.append(entry)
    return out


async def _in_truth(db: AsyncSession, wording: str) -> bool:
    """Whether this wording is in company truth as this install has it.

    The copy here is refreshed from Drive once before saying no, so an entry
    quoted from the current file is not refused over a stale copy.
    """
    cached = await company_context._read_setting(db, company_context.KEY_MD, "")
    if not cached or wording.strip() in cached:
        return True
    if not await company_context.sync_company_context_from_drive(db):
        return False
    return wording.strip() in await company_context._read_setting(db, company_context.KEY_MD, "")


async def _checked(
    db: AsyncSession,
    *,
    section_file_id: str,
    current_text: str,
    proposed_text: str,
    reason: str,
    evidence: Any,
    internal_only: bool = False,
) -> tuple[str, str, str, list[dict[str, str]]]:
    """One suggestion, cleaned: (current, proposed, reason, evidence). Raises ProposalError."""
    current_text = (current_text or "").strip("\n")
    proposed_text = (proposed_text or "").strip("\n")
    reason = " ".join((reason or "").split())
    proof = _clean_evidence(evidence, internal_only=internal_only)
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
            "An audit takes evidence from the company's own records only (email, Drive, the "
            "Knowledge Base, meetings, the company brain), not the web: source, ref and quote."
            if internal_only
            else "A suggestion needs its evidence: where the newer information came from "
            "(source, ref) and what it says (quote)."
        )
    if not await company_context.is_company_truth(db, section_file_id):
        raise ProposalError("That is not a company-truth section here.")
    if current_text and not await _in_truth(db, current_text):
        raise ProposalError(
            "That wording is not in company truth. Quote the entry exactly as company truth "
            "has it, or leave current_text empty to suggest a new line."
        )
    return current_text, proposed_text, reason[:2000], proof


async def _earlier(db: AsyncSession, mark: str) -> TruthProposal | None:
    """The last time this same suggestion was raised, unless that attempt failed."""
    return (
        await db.execute(
            select(TruthProposal)
            .where(TruthProposal.fingerprint == mark, TruthProposal.status != "failed")
            .order_by(TruthProposal.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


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
    current_text, proposed_text, reason, proof = await _checked(
        db,
        section_file_id=section_file_id,
        current_text=current_text,
        proposed_text=proposed_text,
        reason=reason,
        evidence=evidence,
    )

    mark = fingerprint(section_file_id, current_text, proposed_text)
    earlier = await _earlier(db, mark)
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
        reason=reason,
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
    if outcome == "applied":
        # The approved wording is in Drive: answer from it here from now on.
        await company_context.sync_company_context_from_drive(db)
    return _result(status, detail)


# ── An audit: many suggestions, one decision ────────────────────────────────────


def _section_heading(name: str) -> str:
    return company_context._section_title(name) if name else "Company truth"


async def submit_audit(
    db: AsyncSession,
    actor: User,
    *,
    items: list[dict[str, Any]],
    summary: str = "",
    checked: list[str] | None = None,
    agent: str = "",
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Record what an audit of company truth recommends and ask the administrator once.

    Each item is ``{section_file_id, section_name, current_text, proposed_text,
    reason, evidence}``. One that is not sound, repeats another, or was already
    raised or turned down is left out and reported in ``skipped``. Everything
    else becomes one approval that lists the changes file by file, each to be
    ticked, edited or left. Does not commit.
    """
    if not company_context.may_change_company_truth(actor):
        raise ProposalError(
            f"Only {company_context.truth_owner_email() or 'the administrator'} audits company "
            "truth. Anyone can flag a single entry with propose_truth_change."
        )
    if not isinstance(items, list) or not items:
        raise ProposalError("The audit recommends nothing: pass its changes, or say none were found.")
    if len(items) > MAX_AUDIT_ITEMS:
        raise ProposalError(
            f"An audit list holds at most {MAX_AUDIT_ITEMS} changes. Send the most important "
            "ones, or audit one section at a time."
        )

    accepted: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(items, start=1):
        item = raw if isinstance(raw, dict) else {}
        file_id = str(item.get("section_file_id") or "")
        try:
            current, proposed, reason, proof = await _checked(
                db,
                section_file_id=file_id,
                current_text=str(item.get("current_text") or ""),
                proposed_text=str(item.get("proposed_text") or ""),
                reason=str(item.get("reason") or ""),
                evidence=item.get("evidence"),
                internal_only=True,
            )
        except ProposalError as exc:
            skipped.append({"item": index, "why": str(exc)})
            continue
        mark = fingerprint(file_id, current, proposed)
        earlier = await _earlier(db, mark)
        if mark in seen:
            skipped.append({"item": index, "why": "The same change is in this list twice."})
        elif earlier is not None and earlier.status == "rejected":
            when = earlier.resolved_at.date().isoformat() if earlier.resolved_at else "an earlier date"
            why = f" Reason given: {earlier.resolution_note}" if earlier.resolution_note else ""
            skipped.append({"item": index, "why": f"The administrator turned this change down on {when}.{why}"})
        elif earlier is not None:
            skipped.append(
                {
                    "item": index,
                    "why": "This change is already waiting for the administrator."
                    if earlier.status == "pending"
                    else "This change was already approved and made.",
                }
            )
        else:
            seen.add(mark)
            accepted.append(
                {
                    "section_file_id": file_id,
                    "section_name": str(item.get("section_name") or "")[:500],
                    "current_text": current,
                    "proposed_text": proposed,
                    "reason": reason,
                    "evidence": proof,
                    "fingerprint": mark,
                }
            )
    if not accepted:
        return {"status": "nothing_new", "accepted": 0, "skipped": skipped, "approvers": 0}

    from repositories.conversation_repo import ApprovalRepository
    from services.audit.logger import AuditLogger

    agent = (agent or "").strip().lower()[:50]
    files: dict[str, dict[str, Any]] = {}
    for entry in accepted:
        proposal = TruthProposal(
            section_file_id=entry["section_file_id"],
            section_name=entry["section_name"],
            current_text=entry["current_text"],
            proposed_text=entry["proposed_text"],
            reason=entry["reason"],
            evidence=entry["evidence"],
            fingerprint=entry["fingerprint"],
            status="pending",
            proposed_by=actor.id,
            origin_agent=agent,
            origin_conversation_id=conversation_id,
        )
        db.add(proposal)
        await db.flush()
        group = files.setdefault(
            entry["section_file_id"],
            {
                "file_id": entry["section_file_id"],
                "name": entry["section_name"],
                "title": _section_heading(entry["section_name"]),
                "url": f"https://drive.google.com/open?id={entry['section_file_id']}",
                "items": [],
            },
        )
        group["items"].append(
            {
                "proposal_id": str(proposal.id),
                "current_text": entry["current_text"],
                "proposed_text": entry["proposed_text"],
                "reason": entry["reason"],
                "evidence": entry["evidence"],
            }
        )

    ordered = sorted(files.values(), key=lambda f: f["name"].lower())
    sources = [" ".join(str(s).split())[:80] for s in (checked or []) if str(s).strip()][:20]
    payload = {
        "summary": " ".join((summary or "").split())[:1000],
        "checked": sources,
        "files": ordered,
        "not_raised": len(skipped),
        "raised_for": actor.display_name or actor.email,
        "conversation_id": conversation_id,
    }
    count = len(accepted)
    owners = await skill_store._approvers(db, "consequential")
    for owner in owners:
        await ApprovalRepository(db).create(
            user_id=owner.id,
            intent_type=AUDIT_INTENT,
            intent_title=(
                f"Company truth audit: {count} recommended change{'s' if count != 1 else ''} "
                f"in {len(ordered)} file{'s' if len(ordered) != 1 else ''}"
            ),
            intent_description=(
                f"{get_brand().assistant_name} checked company truth against the company's own "
                "records. Tick the changes to make, correct any wording, then approve. Nothing "
                "changes until you do."
            ),
            intent_payload=payload,
            risk_level="high",
        )
    await AuditLogger(db).log(
        "company_truth.audit_submitted",
        actor_id=actor.id,
        entity_type="truth_audit",
        payload={
            "proposal_ids": [i["proposal_id"] for f in ordered for i in f["items"]],
            "files": [f["name"] for f in ordered],
            "checked": sources,
            "not_raised": len(skipped),
            "agent": agent,
            "conversation_id": conversation_id,
            "via": "assistant",
        },
    )
    return {
        "status": "raised",
        "accepted": count,
        "files": [{"name": f["title"], "changes": len(f["items"])} for f in ordered],
        "skipped": skipped,
        "approvers": len(owners),
    }


def _choices(selections: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for raw in selections or []:
        item = raw if isinstance(raw, dict) else getattr(raw, "model_dump", dict)()
        proposal_id = str(item.get("proposal_id") or "")
        if proposal_id:
            out[proposal_id] = {"selected": bool(item.get("selected")), "text": item.get("text")}
    return out


def check_audit_decision(intent, user: User, *, approved: bool, selections: Any) -> None:
    """Raise ProposalError unless this decision on an audit list can be carried out as given."""
    if not company_context.may_change_company_truth(user):
        raise ProposalError("Only the administrator decides on changes to company truth.")
    if not approved:
        return
    listed = {
        str(item.get("proposal_id"))
        for group in (intent.intent_payload or {}).get("files") or []
        for item in group.get("items") or []
    }
    chosen = {pid: c for pid, c in _choices(selections).items() if c["selected"] and pid in listed}
    if not chosen:
        raise ProposalError(
            "Tick the changes to make on the audit card first. To make none of them, reject the list."
        )
    for choice in chosen.values():
        if choice["text"] is not None and len(str(choice["text"])) > MAX_TEXT_CHARS:
            raise ProposalError(f"A change is at most {MAX_TEXT_CHARS} characters. Shorten the wording.")


async def decide_audit(
    db: AsyncSession, intent, user: User, *, approved: bool, selections: Any = None, note: str = ""
) -> dict[str, Any]:
    """Carry out the administrator's decision on an audit list. Commits.

    A ticked change is written, with the administrator's wording when they
    corrected it; each file is written once and its result raised for review.
    Everything else on the list is turned down and not raised again.
    """
    from services import drive_edit
    from services.audit.logger import AuditLogger

    def _result(status: str, detail: str) -> dict[str, Any]:
        return {"status": status, "action": AUDIT_INTENT, "detail": detail}

    try:
        check_audit_decision(intent, user, approved=approved, selections=selections)
    except ProposalError as exc:
        return _result("error", str(exc))

    choices = _choices(selections) if approved else {}
    now = datetime.now(timezone.utc)
    note = (note or "").strip()[:2000]
    made = left = 0
    files_changed = 0
    failures: list[str] = []
    outcomes: list[tuple[TruthProposal, str]] = []

    for group in (intent.intent_payload or {}).get("files") or []:
        chosen: list[tuple[TruthProposal, str]] = []
        for item in group.get("items") or []:
            try:
                proposal = await db.get(TruthProposal, uuid.UUID(str(item.get("proposal_id"))))
            except (ValueError, TypeError):
                proposal = None
            if proposal is None or proposal.status != "pending":
                continue
            proposal.resolved_by = user.id
            proposal.resolved_at = now
            choice = choices.get(str(proposal.id))
            if choice is None or not choice["selected"]:
                proposal.status = "rejected"
                proposal.resolution_note = note or "Not selected when the audit list was reviewed."
                outcomes.append((proposal, "rejected"))
                left += 1
                continue
            wording = str(choice["text"]).strip("\n") if choice["text"] is not None else ""
            if wording.strip() and wording != proposal.proposed_text:
                proposal.resolution_note = (
                    f"The administrator corrected the wording. Suggested: {proposal.proposed_text}"
                )[:2000]
                proposal.proposed_text = wording
            chosen.append((proposal, proposal.proposed_text))
        if not chosen:
            continue

        name = group.get("title") or group.get("name") or "company truth"
        try:
            review, problems = await drive_edit.apply_approved_truth_changes(
                db,
                user,
                str(group.get("file_id") or ""),
                [(p.current_text, text) for p, text in chosen],
                summary=f"company truth audit: {len(chosen)} change{'s' if len(chosen) != 1 else ''} approved",
                conversation_id=(intent.intent_payload or {}).get("conversation_id"),
            )
        except drive_edit.DriveEditError as exc:
            review, problems = None, [str(exc)] * len(chosen)
        if review is not None:
            files_changed += 1
        for (proposal, _text), problem in zip(chosen, problems):
            if problem:
                proposal.status = "failed"
                proposal.resolution_note = problem[:2000]
                outcomes.append((proposal, "failed"))
                failures.append(f"{name}: {problem}")
            else:
                proposal.status = "applied"
                outcomes.append((proposal, "applied"))
                made += 1

    audit = AuditLogger(db)
    for proposal, outcome in outcomes:
        await audit.log(
            f"company_truth.proposal_{outcome}",
            actor_id=user.id,
            entity_type="truth_proposal",
            entity_id=proposal.id,
            payload={
                "section_file_id": proposal.section_file_id,
                "fingerprint": proposal.fingerprint,
                "note": proposal.resolution_note,
                "audit_approval": str(intent.id),
            },
        )
    await db.commit()
    if made:
        # The approved wording is in Drive: answer from it here from now on.
        await company_context.sync_company_context_from_drive(db)

    parts: list[str] = []
    if made:
        parts.append(
            f"{made} change{'s' if made != 1 else ''} made in {files_changed} "
            f"file{'s' if files_changed != 1 else ''}. Each file is waiting under Approvals "
            "for you to keep or undo."
        )
    if left:
        parts.append(f"{left} left as {'they are' if left != 1 else 'it is'} and will not be suggested again.")
    if failures:
        parts.append(f"{len(failures)} could not be made: " + " | ".join(failures[:5]))
    if not parts:
        parts.append("There was nothing left on this list to decide.")
    return _result("error" if failures and not made else "executed", " ".join(parts))


# ── From wherever the assistant is running ──────────────────────────────────────


async def _ask_hub(db: AsyncSession, user_id: uuid.UUID, path: str, body: dict[str, Any]) -> dict[str, Any]:
    from services.hub import client as hub

    if not hub.configured() or await hub.get_link(db, user_id) is None:
        raise ProposalUnavailable(
            "Suggestions for company truth go to the administrator through the hub. Connect "
            "this computer to the hub in Settings → Connections."
        )
    try:
        resp = await hub.request(db, user_id, "POST", f"/truth-proposals{path}", json_body=body)
    except hub.HubError as exc:
        raise ProposalUnavailable(str(exc)) from exc
    if resp.status_code == 200 and isinstance(resp.json(), dict):
        return resp.json()
    if resp.status_code in (404, 405):
        raise ProposalUnavailable("The hub is not running a version that takes these yet.")
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    message = detail if isinstance(detail, str) and detail else f"The hub refused ({resp.status_code})."
    if resp.status_code >= 500:
        raise ProposalUnavailable(message)
    raise ProposalError(message)


async def _actor(db: AsyncSession, user_id: uuid.UUID) -> User:
    actor = await db.get(User, user_id)
    if actor is None:
        raise ProposalError("That user no longer exists.")
    return actor


async def propose_for(db: AsyncSession, user_id: uuid.UUID, **fields: Any) -> dict[str, Any]:
    """Raise a suggestion from wherever the assistant is running."""
    if stored_here():
        return await propose(db, await _actor(db, user_id), **fields)
    return await _ask_hub(db, user_id, "", fields)


async def submit_audit_for(db: AsyncSession, user_id: uuid.UUID, **fields: Any) -> dict[str, Any]:
    """Send an audit's recommendations from wherever the assistant is running."""
    if stored_here():
        return await submit_audit(db, await _actor(db, user_id), **fields)
    return await _ask_hub(db, user_id, "/audit", fields)
