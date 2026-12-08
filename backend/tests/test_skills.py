"""Learned skills: what is in use at once, what waits for a person, and who decides.

The store is real (this process plays the hub); nothing here calls a model.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from models.db.approval import ApprovalIntent
from models.db.audit import AuditEvent
from models.db.notification import Notification
from models.db.skill import QualityReviewer, Skill, SkillReview, SkillVersion
from models.db.user import User
from services import skill_scope
from services import skills as svc
from services.agent import tools
from services.auth.service import hash_password
from services.hub import client as hub

OWNER_EMAIL = "test@pmi.local"  # conftest's test_user
PASSWORD = "TestPassword1!"
ROUTINE = {
    "title": "Weekly status digest",
    "description": "When the user asks for the weekly status digest.",
    "body": "1. Call list_notes for the last 7 days.\n2. Call get_tasks.\n3. Summarise both in five lines.",
    "tools": ["list_notes", "get_tasks"],
    "reason": "Asked for three weeks running.",
}
CONSEQUENTIAL = {
    "title": "File the monthly report",
    "description": "When the user asks to file the monthly report on Drive.",
    "body": "1. Call generate_file with the report.\n2. Call upload_to_drive with the file.",
    "tools": ["generate_file", "upload_to_drive"],
}
ALL_TICKED = {key: True for key, _ in skill_scope.REVIEW_CHECKLIST}


async def _person(db: AsyncSession, name: str, *, reviewer: bool = False) -> User:
    user = User(
        email=f"{name.lower()}-{uuid.uuid4().hex[:8]}@pmi.local",
        display_name=name,
        hashed_password=hash_password(PASSWORD),
        role="user",
        is_active=True,
    )
    db.add(user)
    await db.flush()
    if reviewer:
        db.add(QualityReviewer(user_id=user.id))
        await db.flush()
    return user


async def _headers(client, user: User) -> dict[str, str]:
    resp = await client.post("/auth/login", json={"email": user.email, "password": PASSWORD})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _asks(db: AsyncSession, version_id: str) -> list[ApprovalIntent]:
    return list(
        (
            await db.execute(
                select(ApprovalIntent).where(
                    ApprovalIntent.intent_type == svc.SKILL_INTENT,
                    ApprovalIntent.intent_payload["version_id"].astext == version_id,
                )
            )
        ).scalars()
    )


async def _version(db: AsyncSession, slug: str, number: int) -> SkillVersion:
    skill = (await db.execute(select(Skill).where(Skill.slug == slug))).scalar_one()
    return (
        await db.execute(
            select(SkillVersion).where(SkillVersion.skill_id == skill.id, SkillVersion.version_no == number)
        )
    ).scalar_one()


def _ctx(db: AsyncSession, user: User, agent: str = "") -> tools.ToolContext:
    return tools.ToolContext(db, user.id, uuid.uuid4(), None, agent_name=agent)


@pytest_asyncio.fixture
async def store(monkeypatch, test_user):
    """This process is the hub, and conftest's test user is the administrator."""
    monkeypatch.setattr(settings, "hub_mode", True)
    monkeypatch.setattr(settings, "admin_email", OWNER_EMAIL)
    svc._forget_index()
    yield test_user
    svc._forget_index()


@pytest.mark.asyncio
async def test_a_routine_skill_is_in_use_at_once_and_holds_the_turn_to_its_tools(db_session, store):
    colleague = await _person(db_session, "Ada")
    ctx = _ctx(db_session, colleague)

    out = await tools.dispatch_tool(ctx, "save_skill", {**ROUTINE, "when_to_use": ROUTINE["description"], "procedure": ROUTINE["body"]})
    assert out.startswith("Skill saved") and "in use from now" in out
    events = (
        await db_session.execute(select(AuditEvent.event_type).where(AuditEvent.entity_type == "skill"))
    ).scalars().all()
    assert set(events) == {"skill.version_created", "skill.version_activated"}
    assert "- weekly-status-digest: When the user asks" in await svc.prompt_block_for(db_session, colleague.id)

    turn = _ctx(db_session, colleague)
    opened = await tools.dispatch_tool(turn, "view_skill", {"name": "weekly-status-digest"})
    assert "1. Call list_notes" in opened
    refused = await tools.dispatch_tool(turn, "upload_to_drive", {"filename": "x.md"})
    assert refused.startswith("Refused:") and "not approved to use upload_to_drive" in refused
    # Reading stays open, in or out of the skill's list.
    assert not (await tools.dispatch_tool(turn, "get_approvals", {})).startswith("Refused")


@pytest.mark.asyncio
async def test_a_consequential_skill_waits_for_the_administrator(client, auth_headers, db_session, store):
    colleague = await _person(db_session, "Ada")
    saved = await svc.save(db_session, colleague, **CONSEQUENTIAL)

    assert saved["version_state"] == "pending" and saved["status"] == "draft"
    assert await svc.index(db_session) == []
    with pytest.raises(svc.SkillError, match="not approved"):
        await svc.use(db_session, colleague, saved["slug"])
    version = await _version(db_session, saved["slug"], 1)
    (ask,) = await _asks(db_session, str(version.id))
    assert ask.user_id == store.id and ask.intent_payload["review_scope"] == "consequential"
    with pytest.raises(svc.SkillError, match="administrator"):
        await svc.check_decision(db_session, ask, colleague, approved=True, checklist=None)

    resp = await client.post(f"/approvals/{ask.id}/resolve", headers=auth_headers, json={"approved": True})
    assert resp.json()["execution_result"]["status"] == "executed"
    assert (await svc.use(db_session, colleague, saved["slug"]))["version_no"] == 1

    # A change waits too, and the approved wording stays in use until it is decided.
    changed = await svc.save(db_session, colleague, **{**CONSEQUENTIAL, "body": CONSEQUENTIAL["body"] + "\n3. Call add_to_knowledge_base."})
    assert changed["version_state"] == "pending" and changed["status"] == "approved"
    assert (await svc.use(db_session, colleague, saved["slug"]))["version_no"] == 1
    (second,) = [a for a in await _asks(db_session, str((await _version(db_session, saved["slug"], 2)).id))]
    assert "add_to_knowledge_base" in second.intent_payload["allowed_tools"]

    resp = await client.post(
        f"/approvals/{second.id}/resolve",
        headers=auth_headers,
        json={"approved": False, "rejection_reason": "Reports do not go in the Knowledge Base."},
    )
    assert resp.status_code == 200
    rejected = await _version(db_session, saved["slug"], 2)
    assert rejected.state == "rejected" and rejected.decision_note == "Reports do not go in the Knowledge Base."
    assert (await svc.use(db_session, colleague, saved["slug"]))["version_no"] == 1

    # The wording that was turned down is not put in front of the administrator again,
    proposal = {"title": CONSEQUENTIAL["title"], "when_to_use": CONSEQUENTIAL["description"], "tools": CONSEQUENTIAL["tools"]}
    again = await tools.dispatch_tool(
        _ctx(db_session, colleague), "save_skill",
        {**proposal, "procedure": CONSEQUENTIAL["body"] + "\n3. Call add_to_knowledge_base."},
    )
    assert again.startswith("Not proposed") and "Reports do not go in the Knowledge Base." in again
    assert len(await svc._versions(db_session, rejected.skill_id)) == 2
    # and a different wording comes with the reason it has to answer.
    third = await tools.dispatch_tool(
        _ctx(db_session, colleague), "save_skill",
        {**proposal, "procedure": CONSEQUENTIAL["body"] + "\n3. Call create_task to say it is filed."},
    )
    assert "NOT in use" in third and "version 2 was turned down" in third and "Knowledge Base" in third


@pytest.mark.asyncio
async def test_only_the_administrator_designates_a_reviewer(client, auth_headers, db_session, store):
    store.role = "admin"
    lindsey = await _person(db_session, "Lindsey")
    another_admin = await _person(db_session, "Sam")
    another_admin.role = "admin"
    await db_session.flush()

    resp = await client.patch(
        f"/users/{lindsey.id}", headers=await _headers(client, another_admin), json={"quality_reviewer": True}
    )
    assert resp.status_code == 403
    assert await svc.reviewer_ids(db_session) == set()

    resp = await client.patch(f"/users/{lindsey.id}", headers=auth_headers, json={"quality_reviewer": True})
    assert resp.json()["data"]["quality_reviewer"] is True
    assert (await db_session.get(QualityReviewer, lindsey.id)).designated_by == store.id
    listed = {u["id"]: u["quality_reviewer"] for u in (await client.get("/users", headers=auth_headers)).json()["data"]}
    assert listed[str(lindsey.id)] is True and listed[str(another_admin.id)] is False
    assert await svc.can_decide(db_session, lindsey, "regulatory")
    assert not await svc.can_decide(db_session, lindsey, "consequential")

    resp = await client.patch(f"/users/{lindsey.id}", headers=auth_headers, json={"quality_reviewer": False})
    assert resp.json()["data"]["quality_reviewer"] is False
    assert not await svc.can_decide(db_session, lindsey, "regulatory")


@pytest.mark.asyncio
async def test_the_skill_list_has_a_ceiling_in_every_prompt(db_session, store):
    for n in range(40):
        await svc.save(
            db_session, store,
            **{**ROUTINE, "title": f"Digest number {n}", "description": f"When asked for digest {n}. " + "Long detail. " * 40},
        )

    block = await svc.prompt_block_for(db_session, store.id)

    listed = [line for line in block.splitlines() if line.startswith("- digest-number-")]
    assert 0 < len(listed) < 40 and all(len(line) < 230 for line in listed)
    assert f"{40 - len(listed)} less-used skill(s) not listed" in block
    assert sum(len(line) for line in listed) <= svc.MAX_INDEX_CHARS


@pytest.mark.asyncio
async def test_a_hub_that_does_not_answer_does_not_hold_up_chat(db_session, test_user, monkeypatch):
    monkeypatch.setattr(settings, "hub_mode", False)
    monkeypatch.setattr(hub, "configured", lambda: True)
    monkeypatch.setattr(svc, "_INDEX_HUB_WAIT_SECONDS", 0.05)
    svc._forget_index()
    calls = 0

    async def get_link(db, user_id):
        return SimpleNamespace(user_id=user_id)

    async def request(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(5)

    monkeypatch.setattr(hub, "get_link", get_link)
    monkeypatch.setattr(hub, "request", request)

    started = time.monotonic()
    assert await svc.prompt_block_for(db_session, test_user.id) == ""
    assert await svc.prompt_block_for(db_session, test_user.id) == ""
    assert calls == 1 and time.monotonic() - started < 2
    svc._forget_index()


@pytest.mark.asyncio
async def test_a_routine_skill_cannot_widen_itself(db_session, store):
    colleague = await _person(db_session, "Ada")
    await svc.save(db_session, colleague, **ROUTINE)

    # The wider tool is only mentioned in the text, not listed.
    wider = await svc.save(
        db_session, colleague, **{**ROUTINE, "body": ROUTINE["body"] + "\n4. Then call upload_to_drive."}
    )

    assert wider["version_scope"] == "consequential" and wider["version_state"] == "pending"
    in_use = await svc.use(db_session, colleague, wider["slug"])
    assert in_use["version_no"] == 1 and in_use["scope"] == "routine"
    assert "upload_to_drive" not in in_use["allowed_tools"]


@pytest.mark.asyncio
async def test_a_regulatory_skill_needs_a_reviewers_signed_checklist(client, auth_headers, db_session, store):
    lindsey = await _person(db_session, "Lindsey", reviewer=True)
    colleague = await _person(db_session, "Ada")
    ctx = _ctx(db_session, colleague, agent="regulatory")

    out = await tools.dispatch_tool(ctx, "save_skill", {**ROUTINE, "when_to_use": ROUTINE["description"], "procedure": ROUTINE["body"]})
    assert "NOT in use" in out and "regulatory" in out and "2 reviewer(s)" in out
    # The same wording from any agent is regulatory once it names a standard.
    named = await svc.save(db_session, colleague, **{**ROUTINE, "title": "ISO 13485 clause lookup"})
    assert named["version_scope"] == "regulatory" and named["version_state"] == "pending"

    version = await _version(db_session, "weekly-status-digest", 1)
    asks = await _asks(db_session, str(version.id))
    assert {a.user_id for a in asks} == {store.id, lindsey.id}
    mine = next(a for a in asks if a.user_id == lindsey.id)
    headers = await _headers(client, lindsey)

    resp = await client.post(
        f"/approvals/{mine.id}/resolve",
        headers=headers,
        json={"approved": True, "checklist": {**ALL_TICKED, "no_regulatory_decision": False}},
    )
    assert resp.status_code == 400 and "a person decides" in resp.json()["detail"]
    await db_session.refresh(mine)
    assert mine.status == "pending" and version.state == "pending"

    resp = await client.post(
        f"/approvals/{mine.id}/resolve", headers=headers, json={"approved": True, "checklist": ALL_TICKED}
    )
    assert resp.json()["execution_result"]["status"] == "executed"
    await db_session.refresh(version)
    assert version.state == "active" and version.decided_by == lindsey.id
    (review,) = (await db_session.execute(select(SkillReview))).scalars().all()
    assert review.reviewer_id == lindsey.id and review.decision == "approved" and all(review.checklist.values())
    # The administrator was asked as well; Lindsey's decision answers that.
    other = next(a for a in asks if a.user_id == store.id)
    await db_session.refresh(other)
    assert other.status == "approved"

    # Once in use it still only suggests: nothing that writes a document runs.
    turn = _ctx(db_session, colleague)
    assert "suggest references or solutions only" in await tools.dispatch_tool(turn, "view_skill", {"name": "weekly-status-digest"})
    refused = await tools.dispatch_tool(turn, "generate_file", {"filename": "gap.md", "content": "x"})
    assert refused.startswith("Refused:") and "may not create, edit or change a document" in refused
    # The agents still write documents when asked: the skill is kept out of that turn, not the document.
    assert "without opening this skill again" in refused
    assert "do not open a regulatory skill in that turn" in await svc.prompt_block_for(db_session, colleague.id)


@pytest.mark.parametrize(
    ("wording", "scope"),
    [
        ("Follow the SOP for supplier compliance and the quality management system.", "routine"),
        ("Dates go in ISO 8601 format.", "routine"),
        ("Check the FDA guidance first.", "regulatory"),
        ("Look up the clause in 21 CFR 820.", "regulatory"),
        ("Compare against ISO 14971.", "regulatory"),
        ("Note any federal reporting duty.", "regulatory"),
    ],
)
def test_only_fda_federal_and_iso_wording_makes_a_skill_regulatory(wording, scope):
    assert skill_scope.compute_scope(tools=["search_knowledge_base"], text=wording, agent="") == scope


@pytest.mark.asyncio
async def test_a_regulatory_skill_may_suggest_but_not_change_a_document(db_session, store):
    colleague = await _person(db_session, "Ada")
    fda = {**ROUTINE, "title": "FDA guidance lookup"}

    # Listed, or only mentioned in the steps: either way it is refused, even by hand.
    with pytest.raises(svc.SkillError, match="may not create, edit or change a document. Take out: edit_drive_file"):
        await svc.save(db_session, colleague, **{**fda, "tools": ["search_web", "edit_drive_file"]})
    with pytest.raises(svc.SkillError, match="Take out: create_docx"):
        await svc.save(db_session, store, by_hand=True, **{**fda, "body": fda["body"] + "\n4. Then call create_docx."})
    assert (await db_session.execute(select(Skill))).scalars().all() == []

    # The same steps outside regulatory work are an ordinary consequential skill.
    plain = await svc.save(db_session, colleague, **{**ROUTINE, "tools": ["search_web", "edit_drive_file"]})
    assert plain["version_scope"] == "consequential"


@pytest.mark.asyncio
async def test_only_the_administrator_edits_rolls_back_and_retires(client, auth_headers, db_session, store):
    colleague = await _person(db_session, "Ada")
    saved = await svc.save(db_session, colleague, **ROUTINE)
    theirs = await _headers(client, colleague)
    edit = {**ROUTINE, "body": ROUTINE["body"] + "\n4. Keep it under 120 words.", "reason": "Too long last week."}

    resp = await client.put(f"/skills/{saved['id']}", headers=theirs, json=edit)
    assert resp.status_code == 400 and "administrator" in resp.json()["detail"]

    resp = await client.put(f"/skills/{saved['id']}", headers=auth_headers, json=edit)
    assert resp.status_code == 200
    assert [(v["version_no"], v["state"], v["author_kind"]) for v in resp.json()["versions"]] == [
        (2, "active", "user"),
        (1, "superseded", "agent"),
    ]

    resp = await client.post(f"/skills/{saved['id']}/rollback", headers=auth_headers, json={"version_no": 1})
    assert [(v["version_no"], v["state"]) for v in resp.json()["versions"]] == [(2, "superseded"), (1, "active")]
    assert (await client.post(f"/skills/{saved['id']}/retire", headers=theirs, json={})).status_code == 400

    resp = await client.post(f"/skills/{saved['id']}/retire", headers=auth_headers, json={"reason": "Replaced."})
    assert resp.json()["status"] == "retired"
    with pytest.raises(svc.SkillError, match="retired"):
        await svc.use(db_session, colleague, saved["slug"])
    with pytest.raises(svc.SkillError, match="Only the administrator"):
        await svc.save(db_session, colleague, **ROUTINE)


@pytest.mark.asyncio
async def test_a_desktop_asks_the_hub_and_keeps_no_copy(db_session, test_user, monkeypatch):
    monkeypatch.setattr(settings, "hub_mode", False)
    monkeypatch.setattr(hub, "configured", lambda: True)

    async def get_link(db, user_id):
        return SimpleNamespace(user_id=user_id)

    sent: list[tuple[str, str, dict]] = []

    async def request(db, user_id, method, path, *, json_body=None, **_):
        sent.append((method, path, json_body))
        return httpx.Response(200, json={"title": "Weekly status digest", "slug": "weekly-status-digest", "version_no": 1, "version_state": "active"})

    monkeypatch.setattr(hub, "get_link", get_link)
    monkeypatch.setattr(hub, "request", request)
    ctx = _ctx(db_session, test_user, agent="research")

    out = await tools.dispatch_tool(ctx, "save_skill", {**ROUTINE, "when_to_use": ROUTINE["description"], "procedure": ROUTINE["body"]})

    assert out.startswith("Skill saved")
    ((method, path, body),) = sent
    assert (method, path) == ("POST", "/skills/save")
    assert body["agent"] == "research" and body["tools"] == ROUTINE["tools"] and "user_id" not in body
    assert (await db_session.execute(select(Skill))).scalars().all() == []


@pytest.mark.asyncio
async def test_a_long_turn_is_reminded_once_to_write_the_job_down(db_session, store):
    ctx = _ctx(db_session, store)

    results = [await tools.dispatch_tool(ctx, "get_approvals", {}) for _ in range(10)]

    nudged = [i for i, text in enumerate(results, start=1) if "Learning note" in text]
    assert nudged == [tools._skills_tools.NUDGE_AFTER_TOOL_CALLS]

    refused = await tools.execute_request_approval(ctx, {"intent_type": svc.SKILL_INTENT, "title": "x", "payload": {}})
    assert refused.startswith("Error:")


@pytest.mark.asyncio
async def test_a_scheduled_run_follows_skills_but_does_not_write_them(db_session, store):
    ctx = tools.ToolContext(db_session, store.id, uuid.uuid4(), None, unattended=True)

    out = await tools.dispatch_tool(ctx, "save_skill", {**ROUTINE, "when_to_use": ROUTINE["description"], "procedure": ROUTINE["body"]})
    assert out.startswith("Not saved") and (await db_session.execute(select(Skill))).scalars().all() == []

    results = [await tools.dispatch_tool(ctx, "get_approvals", {}) for _ in range(10)]
    assert not any("Learning note" in text for text in results)


async def _left_alone_for(db: AsyncSession, slug: str, days: int) -> Skill:
    """As if nobody had followed or touched this skill for that long."""
    then = datetime.now(timezone.utc) - timedelta(days=days)
    await db.execute(update(Skill).where(Skill.slug == slug).values(updated_at=then, last_used_at=then))
    skill = (await db.execute(select(Skill).where(Skill.slug == slug))).scalar_one()
    await db.refresh(skill)
    return skill


@pytest.mark.asyncio
async def test_a_skill_nobody_uses_is_retired_and_the_administrator_can_bring_it_back(db_session, store):
    colleague = await _person(db_session, "Ada")
    await svc.save(db_session, colleague, **ROUTINE)
    await svc.save(db_session, colleague, **{**ROUTINE, "title": "Daily digest"})
    await _left_alone_for(db_session, "daily-digest", 30)
    stale = await _left_alone_for(db_session, "weekly-status-digest", 100)

    assert await svc.retire_unused(db_session) == ["weekly-status-digest"]

    await db_session.refresh(stale)
    assert stale.status == "retired" and stale.retire_note == "Retired automatically: not used for 100 days."
    assert [r["slug"] for r in await svc.index(db_session)] == ["daily-digest"]
    with pytest.raises(svc.SkillError, match="retired"):
        await svc.use(db_session, colleague, "weekly-status-digest")
    logged = (
        await db_session.execute(
            select(AuditEvent).where(AuditEvent.event_type == "skill.retired", AuditEvent.entity_id == stale.id)
        )
    ).scalar_one()
    assert logged.actor_id is None and logged.payload["automatic"] is True
    (told,) = (await db_session.execute(select(Notification).where(Notification.entity_type == "skill"))).scalars().all()
    assert told.user_id == store.id and "Weekly status digest" in told.message

    # Putting its version back in use brings it back, and starts the clock again.
    back = await svc.rollback(db_session, store, stale.id, 1, "Still how we do it.")
    assert back["status"] == "approved" and back["retire_note"] == "" and back["retires_on"]
    assert await svc.retire_unused(db_session) == []


@pytest.mark.asyncio
async def test_a_skill_with_a_change_waiting_for_review_is_left_for_its_reviewer(client, auth_headers, db_session, store):
    colleague = await _person(db_session, "Ada")
    saved = await svc.save(db_session, colleague, **CONSEQUENTIAL)
    (ask,) = await _asks(db_session, str((await _version(db_session, saved["slug"], 1)).id))
    await client.post(f"/approvals/{ask.id}/resolve", headers=auth_headers, json={"approved": True})
    await svc.save(db_session, colleague, **{**CONSEQUENTIAL, "body": CONSEQUENTIAL["body"] + "\n3. Call create_task."})
    await _left_alone_for(db_session, saved["slug"], 200)

    assert await svc.retire_unused(db_session) == []
