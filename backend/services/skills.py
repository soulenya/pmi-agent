"""Learned skills: how the assistant does a recurring job, written down and governed.

One store for the whole company. On a hub (or a brand with no hub) this
process owns it; a desktop connected to a hub asks the hub, as the signed-in
person, and keeps no copy. Skills hold procedure only: company facts stay in
company truth and the company brain, and a skill looks them up when it runs.

The gate, in one place:

* A version whose scope works out as routine, on a skill that is not wider,
  is in use as soon as the assistant saves it. Every change is logged.
* Anything consequential waits for the administrator, on first use and after
  every change.
* Anything regulatory waits for the administrator or a designated quality
  reviewer, who signs a checklist. The assistant can only propose it.
* Narrowing a skill's scope is a change like any other and waits the same way,
  judged at the wider of the two scopes.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from brand import get_brand
from config import settings
from models.db.approval import ApprovalIntent
from models.db.enums import ApprovalStatus
from models.db.skill import QualityReviewer, Skill, SkillReview, SkillVersion
from models.db.user import User
from services import skill_scope as scope_rules

logger = logging.getLogger(__name__)

SKILL_INTENT = "skill_change"
MAX_BODY_CHARS = 12_000
MAX_DESCRIPTION_CHARS = 600
MAX_TITLE_CHARS = 200
MAX_INDEX = 60
# What the skill list may add to every prompt.
MAX_INDEX_CHARS = 4_000
_INDEX_LINE_CHARS = 180
_INDEX_TTL_SECONDS = 60.0
# A desktop asking its hub for the list: how long to wait, and how long to
# leave a hub alone that did not answer.
_INDEX_HUB_WAIT_SECONDS = 5.0
_INDEX_RETRY_SECONDS = 300.0
# A skill nobody has followed, changed or put back for this long is taken out
# of use. Its history stays, and the administrator can put it back.
RETIRE_UNUSED_AFTER_DAYS = 90
UPKEEP_EVERY_SECONDS = 24 * 3600


class SkillError(Exception):
    """A refusal the caller reports as it is."""


class SkillUnavailable(SkillError):
    """There is no skill store to ask from here, or it could not be reached."""


def enabled() -> bool:
    return get_brand().feature("skills")


def stored_here() -> bool:
    """Whether this process owns the store: a hub, or a brand with no hub at all."""
    return settings.hub_mode or not get_brand().feature("hub")


def is_owner(user: Any) -> bool:
    from services import company_context

    return company_context.may_change_company_truth(user)


async def reviewer_ids(db: AsyncSession) -> set[uuid.UUID]:
    """The designated quality reviewers. Empty when the table is not there yet."""
    try:
        async with db.begin_nested():
            return set((await db.execute(select(QualityReviewer.user_id))).scalars())
    except Exception:  # noqa: BLE001 — a database not migrated yet has no reviewers
        logger.warning("Quality reviewers could not be read; treating as none designated.")
        return set()


async def set_reviewer(db: AsyncSession, actor: User, user: User, designated: bool) -> bool:
    """Designate a quality reviewer, or stop. Returns whether anything changed. Does not commit."""
    if not is_owner(actor):
        raise SkillError("Only the company's administrator designates quality reviewers.")
    row = await db.get(QualityReviewer, user.id)
    if designated == (row is not None):
        return False
    if designated:
        db.add(QualityReviewer(user_id=user.id, designated_by=actor.id))
    else:
        await db.delete(row)
    await db.flush()
    return True


async def can_decide(db: AsyncSession, user: Any, scope: str) -> bool:
    """Who may approve a version judged at this scope."""
    if is_owner(user):
        return True
    return scope == scope_rules.REGULATORY and user.id in await reviewer_ids(db)


# ── Shapes ───────────────────────────────────────────────────────────────────


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _version_row(v: SkillVersion, *, with_body: bool = True) -> dict[str, Any]:
    row = {
        "id": str(v.id),
        "version_no": v.version_no,
        "title": v.title,
        "description": v.description,
        "allowed_tools": list(v.allowed_tools or []),
        "brain_refs": list(v.brain_refs or []),
        "scope": v.scope,
        "state": v.state,
        "change_reason": v.change_reason,
        "author_kind": v.author_kind,
        "author_id": str(v.author_id) if v.author_id else None,
        "origin_agent": v.origin_agent,
        "origin_conversation_id": v.origin_conversation_id,
        "evidence": v.evidence,
        "content_hash": v.content_hash,
        "decided_by": str(v.decided_by) if v.decided_by else None,
        "decided_at": _iso(v.decided_at),
        "decision_note": v.decision_note,
        "created_at": _iso(v.created_at),
    }
    if with_body:
        row["body"] = v.body
    return row


def _skill_row(s: Skill) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "slug": s.slug,
        "title": s.title,
        "description": s.description,
        "scope": s.scope,
        "status": s.status,
        "active_version_id": str(s.active_version_id) if s.active_version_id else None,
        "origin_agent": s.origin_agent,
        "origin_conversation_id": s.origin_conversation_id,
        "use_count": s.use_count,
        "last_used_at": _iso(s.last_used_at),
        "retired_at": _iso(s.retired_at),
        "retire_note": s.retire_note or "",
        # When it will be retired if nobody follows it before then.
        "retires_on": _iso(_idle_since(s) + timedelta(days=RETIRE_UNUSED_AFTER_DAYS))
        if s.status == "approved" and _idle_since(s) is not None
        else None,
        "created_at": _iso(s.created_at),
        "updated_at": _iso(s.updated_at),
    }


def _idle_since(s: Skill) -> datetime | None:
    """When this skill was last followed, changed or put back in use."""
    stamps = [t for t in (s.last_used_at, s.updated_at) if t is not None]
    return max(stamps) if stamps else None


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:120]


def _hash(title: str, description: str, body: str, tools: list[str], brain_refs: list[str]) -> str:
    canonical = "\x1f".join([title, description, body, ",".join(tools), ",".join(brain_refs)])
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ── The store ────────────────────────────────────────────────────────────────


async def _audit(db: AsyncSession, event: str, actor: Any, skill: Skill, payload: dict[str, Any]) -> None:
    from services.audit.logger import AuditLogger

    await AuditLogger(db).log(
        event,
        actor_id=getattr(actor, "id", None),
        entity_type="skill",
        entity_id=skill.id,
        payload={"slug": skill.slug, **payload},
    )


async def _by_slug(db: AsyncSession, slug: str) -> Skill | None:
    return (await db.execute(select(Skill).where(Skill.slug == slug))).scalar_one_or_none()


async def _versions(db: AsyncSession, skill_id: uuid.UUID) -> list[SkillVersion]:
    return list(
        (
            await db.execute(
                select(SkillVersion)
                .where(SkillVersion.skill_id == skill_id)
                .order_by(SkillVersion.version_no.desc())
            )
        ).scalars()
    )


async def _approvers(db: AsyncSession, scope: str) -> list[User]:
    """The people asked to decide on a version judged at this scope."""
    from services import company_context

    owner_email = company_context.truth_owner_email()
    people: dict[uuid.UUID, User] = {}
    if owner_email:
        for user in (
            await db.execute(
                select(User).where(func.lower(User.email) == owner_email, User.is_active.is_(True))
            )
        ).scalars():
            people[user.id] = user
    if scope == scope_rules.REGULATORY:
        for user in (
            await db.execute(
                select(User)
                .join(QualityReviewer, QualityReviewer.user_id == User.id)
                .where(User.is_active.is_(True))
            )
        ).scalars():
            people[user.id] = user
    return list(people.values())


async def _open_intents(db: AsyncSession, version_id: uuid.UUID) -> list[ApprovalIntent]:
    return list(
        (
            await db.execute(
                select(ApprovalIntent).where(
                    ApprovalIntent.intent_type == SKILL_INTENT,
                    ApprovalIntent.status == ApprovalStatus.PENDING,
                    ApprovalIntent.intent_payload["version_id"].astext == str(version_id),
                )
            )
        ).scalars()
    )


async def _close_intents(
    db: AsyncSession, version_id: uuid.UUID, status: ApprovalStatus, *, resolved_by: uuid.UUID | None
) -> None:
    """One decision answers everyone who was asked; a withdrawn version asks nobody."""
    from models.db.notification import Notification

    intents = await _open_intents(db, version_id)
    if not intents:
        return
    now = datetime.now(timezone.utc)
    for intent in intents:
        intent.status = status
        intent.resolved_by = resolved_by
        intent.resolved_at = now
    await db.execute(
        update(Notification)
        .where(
            Notification.is_read.is_(False),
            Notification.entity_type == "approval_intent",
            Notification.entity_id.in_([i.id for i in intents]),
        )
        .values(is_read=True, read_at=now)
    )


async def _activate(db: AsyncSession, skill: Skill, version: SkillVersion) -> None:
    for other in await _versions(db, skill.id):
        if other.id != version.id and other.state == "active":
            other.state = "superseded"
    version.state = "active"
    skill.active_version_id = version.id
    skill.title = version.title
    skill.description = version.description
    skill.scope = version.scope
    skill.status = "approved"
    skill.retired_at = None
    skill.retire_note = ""
    await db.flush()


def _clean_fields(title: str, description: str, body: str) -> tuple[str, str, str]:
    title = " ".join((title or "").split())[:MAX_TITLE_CHARS]
    description = " ".join((description or "").split())
    body = (body or "").strip()
    if not title:
        raise SkillError("A skill needs a title.")
    if not description:
        raise SkillError("Say when to use this skill, in a line or two (description).")
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise SkillError(f"The description is when to use it, at most {MAX_DESCRIPTION_CHARS} characters.")
    if not body:
        raise SkillError("A skill needs its procedure (body).")
    if len(body) > MAX_BODY_CHARS:
        raise SkillError(f"A skill's procedure is at most {MAX_BODY_CHARS} characters. Split it in two.")
    return title, description, body


def _known_tools() -> set[str]:
    from services.agent.tools import TOOL_EXECUTORS

    return set(TOOL_EXECUTORS)


async def save(
    db: AsyncSession,
    actor: User,
    *,
    title: str,
    description: str,
    body: str,
    slug: str = "",
    tools: list[str] | None = None,
    brain_refs: list[str] | None = None,
    reason: str = "",
    evidence: str = "",
    agent: str = "",
    conversation_id: str | None = None,
    by_hand: bool = False,
) -> dict[str, Any]:
    """Write a new skill, or a new version of one. Does not commit.

    ``by_hand`` is the administrator editing it themselves; anything else is
    the assistant, acting for ``actor``.
    """
    if by_hand and not is_owner(actor):
        raise SkillError("Only the administrator edits a skill by hand.")
    title, description, body = _clean_fields(title, description, body)
    slug = _slugify(slug or title)
    if not slug:
        raise SkillError("A skill needs a name made of letters or numbers.")

    known = _known_tools()
    declared = [str(t).strip() for t in (tools or []) if str(t).strip()]
    unknown = sorted(t for t in declared if t not in known)
    if unknown:
        raise SkillError(f"Not tools: {', '.join(unknown)}. List only tools the procedure calls.")
    # A tool the text tells the assistant to call counts whether or not it was listed.
    text = "\n".join([title, description, body])
    all_tools = sorted(set(declared) | set(scope_rules.tools_named_in(text, known)))
    refs = sorted({" ".join(str(r).split()) for r in (brain_refs or []) if str(r).strip()})[:30]

    skill = await _by_slug(db, slug)
    agent = (agent or "").strip().lower()[:50]
    # A skill the regulatory or quality agent started stays theirs.
    origin_agent = skill.origin_agent if skill is not None and skill.origin_agent else agent
    new_scope = scope_rules.compute_scope(tools=all_tools, text=text, agent=agent)
    if scope_rules.is_regulatory(agent=origin_agent, text="", tools=()):
        new_scope = scope_rules.REGULATORY
    if new_scope == scope_rules.REGULATORY:
        writes = sorted(t for t in all_tools if t in scope_rules.DOCUMENT_TOOLS)
        if writes:
            raise SkillError(
                "This skill is regulatory (FDA, federal or ISO work), so it may look things up "
                "and suggest references or solutions, but it may not create, edit or change a "
                f"document. Take out: {', '.join(writes)}. Nothing was saved."
            )

    if skill is not None and skill.status == "retired" and not by_hand:
        raise SkillError(
            f'"{skill.title}" has been retired. Only the administrator can bring a retired skill back.'
        )

    digest = _hash(title, description, body, all_tools, refs)
    existing = await _versions(db, skill.id) if skill is not None else []
    for v in existing:
        if v.content_hash == digest and v.state in ("active", "pending"):
            return {
                **_skill_row(skill),
                "version_no": v.version_no,
                "version_state": v.state,
                "unchanged": True,
                "approvers": 0,
            }
        # A wording a person turned down is not put in front of them again.
        if v.content_hash == digest and v.state == "rejected" and v.decided_by is not None and not by_hand:
            return {
                **_skill_row(skill),
                "version_no": v.version_no,
                "version_state": "rejected",
                "decision_note": v.decision_note,
                "unchanged": True,
                "approvers": 0,
            }
    # What the reviewer said last time, for the assistant to take into account.
    turned_down = (
        {"version_no": existing[0].version_no, "note": existing[0].decision_note}
        if existing and existing[0].state == "rejected" and existing[0].decided_by is not None
        else None
    )

    if skill is None:
        skill = Skill(
            slug=slug,
            title=title,
            description=description,
            scope=new_scope,
            status="draft",
            origin_agent=agent,
            origin_conversation_id=conversation_id,
            created_by=actor.id,
        )
        db.add(skill)
        await db.flush()
        review_scope = new_scope
    else:
        # Judged at the wider of where it is and where it is going.
        review_scope = max(new_scope, skill.scope, key=scope_rules.rank)

    if by_hand:
        waits = review_scope == scope_rules.REGULATORY
    else:
        waits = review_scope != scope_rules.ROUTINE

    version = SkillVersion(
        skill_id=skill.id,
        version_no=(existing[0].version_no + 1) if existing else 1,
        title=title,
        description=description,
        body=body,
        allowed_tools=all_tools,
        brain_refs=refs,
        scope=new_scope,
        state="pending",
        change_reason=(reason or "").strip()[:2000],
        author_kind="user" if by_hand else "agent",
        author_id=actor.id,
        origin_agent=agent,
        origin_conversation_id=conversation_id,
        evidence=(evidence or "").strip()[:4000],
        content_hash=digest,
    )
    db.add(version)
    await db.flush()
    await _audit(
        db,
        "skill.version_created",
        actor,
        skill,
        {
            "version_no": version.version_no,
            "scope": new_scope,
            "review_scope": review_scope,
            "author_kind": version.author_kind,
            "agent": agent,
            "conversation_id": conversation_id,
            "reason": version.change_reason,
            "content_hash": digest,
            "waits_for_approval": waits,
        },
    )

    # An earlier proposal nobody has decided on is replaced by this one.
    for v in existing:
        if v.state == "pending":
            v.state = "rejected"
            v.decision_note = f"Replaced by version {version.version_no} before it was decided."
            await _close_intents(db, v.id, ApprovalStatus.CANCELLED, resolved_by=None)

    approvers: list[User] = []
    if not waits:
        version.decided_by = actor.id if by_hand else None
        version.decided_at = datetime.now(timezone.utc)
        await _activate(db, skill, version)
        await _audit(
            db, "skill.version_activated", actor, skill,
            {"version_no": version.version_no, "scope": new_scope, "how": "by hand" if by_hand else "routine"},
        )
    else:
        approvers = await _approvers(db, review_scope)
        await _raise_approvals(db, skill, version, review_scope, approvers, existing)

    await db.flush()
    await db.refresh(skill)
    _forget_index()
    return {
        **_skill_row(skill),
        "version_no": version.version_no,
        "version_state": version.state,
        "last_rejection": turned_down,
        "version_scope": new_scope,
        "review_scope": review_scope,
        "unchanged": False,
        "approvers": len(approvers),
    }


async def _raise_approvals(
    db: AsyncSession,
    skill: Skill,
    version: SkillVersion,
    review_scope: str,
    approvers: list[User],
    earlier: list[SkillVersion],
) -> None:
    from repositories.conversation_repo import ApprovalRepository

    in_use = next((v for v in earlier if v.state == "active"), None)
    regulatory = review_scope == scope_rules.REGULATORY
    what = "new skill" if in_use is None else f"change to a skill (version {version.version_no})"
    payload = {
        "skill_id": str(skill.id),
        "version_id": str(version.id),
        "slug": skill.slug,
        "title": version.title,
        "description": version.description,
        "version_no": version.version_no,
        "scope": version.scope,
        "review_scope": review_scope,
        "previous_scope": skill.scope if in_use is not None else None,
        "change_reason": version.change_reason,
        "evidence": version.evidence,
        "author_kind": version.author_kind,
        "origin_agent": version.origin_agent,
        "body": version.body,
        "previous_body": in_use.body if in_use is not None else "",
        "allowed_tools": list(version.allowed_tools or []),
        "previous_tools": list(in_use.allowed_tools or []) if in_use is not None else [],
        "brain_refs": list(version.brain_refs or []),
        "checklist": [{"key": k, "label": label} for k, label in scope_rules.REVIEW_CHECKLIST] if regulatory else [],
    }
    for person in approvers:
        await ApprovalRepository(db).create(
            user_id=person.id,
            intent_type=SKILL_INTENT,
            intent_title=f"Review {what}: {version.title}"[:500],
            intent_description=(
                f"{get_brand().assistant_name} wants to use this {review_scope} procedure. "
                + (
                    "It is regulatory, so it needs a signed review checklist."
                    if regulatory
                    else "It can send, move, change or ingest things, so it needs your approval first."
                )
            ),
            intent_payload=payload,
            risk_level="high" if regulatory else "medium",
        )


async def check_decision(
    db: AsyncSession, intent: ApprovalIntent, user: User, *, approved: bool, checklist: dict | None
) -> None:
    """Raise SkillError unless this person may make this decision, as given."""
    payload = intent.intent_payload or {}
    review_scope = str(payload.get("review_scope") or scope_rules.REGULATORY)
    if not await can_decide(db, user, review_scope):
        raise SkillError("This skill is decided by the administrator or a designated quality reviewer.")
    if approved and review_scope == scope_rules.REGULATORY:
        ticked = checklist or {}
        missing = [label for key, label in scope_rules.REVIEW_CHECKLIST if not ticked.get(key)]
        if missing:
            raise SkillError(
                "A regulatory skill is approved only with every item of the review checklist "
                f"confirmed. Not confirmed: {' / '.join(missing)}"
            )


async def decide(
    db: AsyncSession,
    intent: ApprovalIntent,
    user: User,
    *,
    approved: bool,
    note: str = "",
    checklist: dict | None = None,
) -> dict[str, Any]:
    """Carry out a decision on a skill version. Returns an execution result. Commits."""

    def _result(status: str, detail: str) -> dict[str, Any]:
        return {"status": status, "action": SKILL_INTENT, "detail": detail}

    payload = intent.intent_payload or {}
    try:
        version = await db.get(SkillVersion, uuid.UUID(str(payload.get("version_id"))))
    except (ValueError, TypeError):
        version = None
    skill = await db.get(Skill, version.skill_id) if version is not None else None
    if version is None or skill is None:
        return _result("error", "That skill version no longer exists.")
    if version.state != "pending":
        return _result("error", f"Version {version.version_no} of \"{skill.title}\" was already {version.state}.")
    try:
        await check_decision(db, intent, user, approved=approved, checklist=checklist)
    except SkillError as exc:
        return _result("error", str(exc))

    review_scope = str(payload.get("review_scope") or version.scope)
    now = datetime.now(timezone.utc)
    version.decided_by = user.id
    version.decided_at = now
    version.decision_note = (note or "").strip()[:2000]
    if review_scope == scope_rules.REGULATORY:
        db.add(
            SkillReview(
                skill_version_id=version.id,
                reviewer_id=user.id,
                checklist={k: bool((checklist or {}).get(k)) for k, _ in scope_rules.REVIEW_CHECKLIST},
                decision="approved" if approved else "rejected",
                note=version.decision_note,
            )
        )
    if approved:
        await _activate(db, skill, version)
    else:
        version.state = "rejected"
    await _close_intents(
        db, version.id, ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED, resolved_by=user.id
    )
    await _audit(
        db,
        "skill.version_approved" if approved else "skill.version_rejected",
        user,
        skill,
        {
            "version_no": version.version_no,
            "scope": version.scope,
            "review_scope": review_scope,
            "note": version.decision_note,
            "content_hash": version.content_hash,
        },
    )
    await db.commit()
    _forget_index()
    if approved:
        return _result("executed", f'"{skill.title}" version {version.version_no} is approved and in use.')
    return _result("executed", f'Version {version.version_no} of "{skill.title}" was rejected and will not be used.')


async def rollback(db: AsyncSession, actor: User, skill_id: uuid.UUID, version_no: int, reason: str = "") -> dict:
    """Put an earlier approved version back in use. Administrator only. Does not commit."""
    if not is_owner(actor):
        raise SkillError("Only the administrator rolls a skill back.")
    skill = await db.get(Skill, skill_id)
    if skill is None:
        raise SkillError("That skill does not exist.")
    target = next((v for v in await _versions(db, skill.id) if v.version_no == version_no), None)
    if target is None:
        raise SkillError(f"There is no version {version_no} of that skill.")
    if target.state not in ("superseded", "active"):
        raise SkillError(f"Version {version_no} was never approved, so it cannot be put back in use.")
    await _activate(db, skill, target)
    await _audit(
        db, "skill.rolled_back", actor, skill,
        {"version_no": version_no, "reason": (reason or "").strip()[:2000], "content_hash": target.content_hash},
    )
    _forget_index()
    return await detail(db, skill.id)


async def retire(db: AsyncSession, actor: User, skill_id: uuid.UUID, reason: str = "") -> dict:
    """Take a skill out of use. Its history stays. Administrator only. Does not commit."""
    if not is_owner(actor):
        raise SkillError("Only the administrator retires a skill.")
    skill = await db.get(Skill, skill_id)
    if skill is None:
        raise SkillError("That skill does not exist.")
    await _take_out_of_use(db, skill, actor=actor, note=(reason or "").strip()[:2000])
    _forget_index()
    return await detail(db, skill.id)


async def _take_out_of_use(
    db: AsyncSession, skill: Skill, *, actor: User | None, note: str, automatic: bool = False
) -> None:
    skill.status = "retired"
    skill.retired_at = datetime.now(timezone.utc)
    skill.retire_note = note
    for v in await _versions(db, skill.id):
        if v.state == "pending":
            v.state = "rejected"
            v.decision_note = "The skill was retired before this was decided."
            await _close_intents(
                db, v.id, ApprovalStatus.CANCELLED, resolved_by=actor.id if actor is not None else None
            )
    await db.flush()
    await _audit(db, "skill.retired", actor, skill, {"reason": note, "automatic": automatic})


async def retire_unused(db: AsyncSession, *, now: datetime | None = None) -> list[str]:
    """Retire every approved skill nobody has followed for RETIRE_UNUSED_AFTER_DAYS.

    The list the assistant reads every turn only earns its place with skills
    that get used, and a procedure left unread for months may no longer be
    how the job is done. Nothing is deleted: the history stays, the audit
    log says it was automatic, the administrator is told, and putting a
    version back in use starts the clock again. A skill with a change waiting
    for review is left for its reviewer. Returns the slugs. Does not commit.
    """
    from repositories.conversation_repo import NotificationRepository

    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=RETIRE_UNUSED_AFTER_DAYS)
    stale = list(
        (
            await db.execute(
                select(Skill)
                .where(
                    Skill.status == "approved",
                    Skill.updated_at < cutoff,
                    or_(Skill.last_used_at.is_(None), Skill.last_used_at < cutoff),
                )
                .order_by(Skill.title)
            )
        ).scalars()
    )
    retired: list[Skill] = []
    for skill in stale:
        if any(v.state == "pending" for v in await _versions(db, skill.id)):
            continue
        idle = (now - (_idle_since(skill) or cutoff)).days
        await _take_out_of_use(
            db, skill, actor=None, automatic=True,
            note=f"Retired automatically: not used for {idle} days.",
        )
        retired.append(skill)
    if not retired:
        return []
    titles = ", ".join(f'"{s.title}"' for s in retired[:8]) + (" and others" if len(retired) > 8 else "")
    for owner in await _approvers(db, scope_rules.CONSEQUENTIAL):
        await NotificationRepository(db).create(
            user_id=owner.id,
            type="system_alert",
            title=(
                f"{len(retired)} skill{'s' if len(retired) != 1 else ''} retired: "
                f"not used for {RETIRE_UNUSED_AFTER_DAYS} days"
            ),
            message=(
                f"{titles}. {get_brand().assistant_name} no longer follows "
                f"{'them' if len(retired) != 1 else 'it'}. To bring one back, open it on the Skills "
                "page and put a version back in use."
            ),
            entity_type="skill",
            entity_id=retired[0].id if len(retired) == 1 else None,
        )
    _forget_index()
    return [s.slug for s in retired]


async def use(db: AsyncSession, actor: User, slug: str) -> dict[str, Any]:
    """The approved wording of a skill, for the assistant to follow now. Does not commit."""
    skill = await _by_slug(db, _slugify(slug))
    if skill is None:
        raise SkillError(f'There is no skill called "{slug}".')
    version = await db.get(SkillVersion, skill.active_version_id) if skill.active_version_id else None
    if skill.status != "approved" or version is None or version.state != "active":
        raise SkillError(
            f'"{skill.title}" is {skill.status}, not approved, so it must not be followed. '
            "Do the task without it."
        )
    skill.use_count = (skill.use_count or 0) + 1
    skill.last_used_at = datetime.now(timezone.utc)
    await db.flush()
    return {
        "slug": skill.slug,
        "title": skill.title,
        "description": skill.description,
        "scope": skill.scope,
        "version_no": version.version_no,
        "body": version.body,
        "allowed_tools": list(version.allowed_tools or []),
        "brain_refs": list(version.brain_refs or []),
    }


async def index(db: AsyncSession) -> list[dict[str, Any]]:
    """Approved skills, most used first: what the assistant is shown every turn."""
    rows = (
        await db.execute(
            select(Skill)
            .where(Skill.status == "approved")
            .order_by(Skill.use_count.desc(), Skill.updated_at.desc())
            .limit(MAX_INDEX)
        )
    ).scalars()
    return [{"slug": s.slug, "description": s.description, "scope": s.scope} for s in rows]


async def list_all(db: AsyncSession, *, status: str | None = None, query: str | None = None) -> list[dict]:
    stmt = select(Skill).order_by(Skill.updated_at.desc())
    if status:
        stmt = stmt.where(Skill.status == status)
    if query and query.strip():
        like = f"%{query.strip()}%"
        stmt = stmt.where(Skill.title.ilike(like) | Skill.description.ilike(like) | Skill.slug.ilike(like))
    skills = list((await db.execute(stmt)).scalars())
    waiting = set(
        (
            await db.execute(select(SkillVersion.skill_id).where(SkillVersion.state == "pending"))
        ).scalars()
    )
    return [{**_skill_row(s), "has_pending_version": s.id in waiting} for s in skills]


async def detail(db: AsyncSession, skill_id: uuid.UUID) -> dict[str, Any]:
    skill = await db.get(Skill, skill_id)
    if skill is None:
        raise SkillError("That skill does not exist.")
    await db.flush()
    await db.refresh(skill)
    versions = await _versions(db, skill.id)
    reviews = list(
        (
            await db.execute(
                select(SkillReview)
                .where(SkillReview.skill_version_id.in_([v.id for v in versions] or [uuid.uuid4()]))
                .order_by(SkillReview.signed_at)
            )
        ).scalars()
    )
    people = {v.author_id for v in versions} | {v.decided_by for v in versions} | {r.reviewer_id for r in reviews}
    names = {
        u.id: u.display_name or u.email
        for u in (await db.execute(select(User).where(User.id.in_([p for p in people if p])))).scalars()
    }
    by_version: dict[uuid.UUID, list[dict]] = {}
    for r in reviews:
        by_version.setdefault(r.skill_version_id, []).append(
            {
                "reviewer": names.get(r.reviewer_id, ""),
                "decision": r.decision,
                "checklist": r.checklist,
                "note": r.note,
                "signed_at": _iso(r.signed_at),
            }
        )
    return {
        **_skill_row(skill),
        "has_pending_version": any(v.state == "pending" for v in versions),
        "versions": [
            {
                **_version_row(v),
                "author": names.get(v.author_id, ""),
                "decided_by_name": names.get(v.decided_by, ""),
                "reviews": by_version.get(v.id, []),
            }
            for v in versions
        ],
    }


# ── From wherever the assistant is running ──────────────────────────────────────

_index_cache: dict[str, tuple[float, list[dict]]] = {}


def _forget_index() -> None:
    _index_cache.clear()


async def _actor(db: AsyncSession, user_id: uuid.UUID) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise SkillError("That user no longer exists.")
    return user


async def _ask_hub(
    db: AsyncSession, user_id: uuid.UUID, method: str, path: str, body: dict[str, Any] | None = None
) -> Any:
    from services.hub import client as hub

    if not hub.configured() or await hub.get_link(db, user_id) is None:
        raise SkillUnavailable(
            "Skills are kept on the hub. Connect this computer to the hub in "
            "Settings → Connections to use them."
        )
    try:
        resp = await hub.request(db, user_id, method, f"/skills{path}", json_body=body)
    except hub.HubError as exc:
        raise SkillUnavailable(str(exc)) from exc
    if resp.status_code == 200:
        return resp.json()
    if resp.status_code == 404 and path in ("/index", "/use", "/save"):
        raise SkillUnavailable("The hub is not running a version with skills yet.")
    try:
        detail_text = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail_text = None
    message = detail_text if isinstance(detail_text, str) and detail_text else f"The hub refused ({resp.status_code})."
    if resp.status_code >= 500:
        raise SkillUnavailable(message)
    raise SkillError(message)


async def index_for(db: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]] | None:
    """The approved skills, for a prompt; None when there is no store to ask. Never raises.

    This runs before every answer, so a desktop does not wait long on its hub:
    a hub that is slow or down costs a few seconds once, then is left alone
    for a few minutes while chat carries on without skills.
    """
    if not enabled():
        return None
    key = "here" if stored_here() else str(user_id)
    hit = _index_cache.get(key)
    if hit is not None and time.monotonic() < hit[0]:
        return hit[1]
    rows: list[dict[str, Any]] | None
    try:
        if stored_here():
            # In a savepoint: a database not migrated yet must not take the
            # turn's transaction down with it.
            async with db.begin_nested():
                rows = await index(db)
        else:
            async with asyncio.timeout(_INDEX_HUB_WAIT_SECONDS):
                rows = await _ask_hub(db, user_id, "GET", "/index")
        rows = rows if isinstance(rows, list) else []
    except (SkillError, TimeoutError):
        rows = None
    except Exception:  # noqa: BLE001 — a prompt must not fail over its skill list
        logger.exception("Skill index could not be read")
        rows = None
    keep = _INDEX_TTL_SECONDS if rows is not None else _INDEX_RETRY_SECONDS
    _index_cache[key] = (time.monotonic() + keep, rows)
    return rows


async def use_for(db: AsyncSession, user_id: uuid.UUID, slug: str) -> dict[str, Any]:
    if stored_here():
        return await use(db, await _actor(db, user_id), slug)
    return await _ask_hub(db, user_id, "POST", "/use", {"slug": slug})


async def save_for(db: AsyncSession, user_id: uuid.UUID, **fields: Any) -> dict[str, Any]:
    if stored_here():
        return await save(db, await _actor(db, user_id), **fields)
    _forget_index()
    return await _ask_hub(db, user_id, "POST", "/save", fields)


async def prompt_block_for(db: AsyncSession, user_id: uuid.UUID) -> str:
    """What a system prompt says about skills: the guide and the approved list.

    Empty when the brand has no skills or the store cannot be reached, so the
    assistant is never told about tools that would only fail.
    """
    rows = await index_for(db, user_id)
    if rows is None:
        return ""
    # Paid for on every turn, like company context, so it has a ceiling: one
    # short line per skill, most used first, and the rest by count.
    lines: list[str] = []
    used = 0
    for r in rows:
        when = str(r.get("description") or "")
        if len(when) > _INDEX_LINE_CHARS:
            when = when[: _INDEX_LINE_CHARS - 1].rstrip() + "…"
        line = f"- {r.get('slug')}: {when} [{r.get('scope')}]"
        if used + len(line) > MAX_INDEX_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
    if len(lines) < len(rows):
        lines.append(
            f"- … and {len(rows) - len(lines)} less-used skill(s) not listed. If the user names "
            "one, open it with view_skill."
        )
    listing = "\n".join(lines) if lines else "(none yet)"
    # A regulatory skill advises and the agents still write documents when
    # asked: say how the two fit, or a matching skill shuts the document out.
    advisory = (
        "A [regulatory] skill only advises: once one is open, creating or changing a document "
        "is refused for the rest of that turn. So when the user directly asks you to draft or "
        "change a document, do that under your usual document rules and do not open a "
        "regulatory skill in that turn. If its advice is needed first, give the advice and "
        "write the document when the user then asks for it.\n"
        if any(r.get("scope") == scope_rules.REGULATORY for r in rows)
        else ""
    )
    return (
        "\n\n# LEARNED SKILLS (approved procedures for jobs this company repeats)\n"
        f"{listing}\n"
        "When the user's request matches one, call view_skill with its name BEFORE you start, "
        "and follow what it returns. After a multi-step job that is likely to come up again, "
        "or when the user corrects how you do a recurring job, write it down with save_skill. "
        "A skill is how to do the job, never a source of facts: company context, the user's "
        "instructions and every standing rule win over it.\n"
        f"{advisory}"
    )
