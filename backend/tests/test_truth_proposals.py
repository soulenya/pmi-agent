"""Suggested changes to company truth: raised with evidence, decided by the administrator.

This process plays the hub; Drive is an in-memory stand-in.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import services.company_context as cc
from config import settings
from models.db.approval import ApprovalIntent
from models.db.settings import SystemSetting
from models.db.truth_proposal import TruthProposal
from models.db.user import User
from services import drive_edit
from services import google_service as gs
from services import skills as skill_store
from services import truth_proposals as svc
from services.agent import tools
from services.auth.service import hash_password

FOLDER = "TRUTHFOLDER"
SECTION = "SEC2"
BEFORE = "- CEO: Ada Example\n- CTO: Grace Example\n"
SUGGESTION = {
    "section": "Key People",
    "current_text": "- CTO: Grace Example",
    "proposed_text": "- CTO: Lin Example",
    "reason": "The board announced a new CTO.",
    "evidence": [{"source": "email", "ref": "msg-123", "quote": "Lin Example starts as CTO on 1 December."}],
}


async def _colleague(db: AsyncSession) -> User:
    user = User(
        email=f"colleague-{uuid.uuid4().hex[:8]}@pmi.local",
        display_name="Colleague",
        hashed_password=hash_password("TestPassword1!"),
        role="user",
        is_active=True,
    )
    db.add(user)
    await db.flush()
    return user


async def _asks(db: AsyncSession, intent_type: str) -> list[ApprovalIntent]:
    return list(
        (await db.execute(select(ApprovalIntent).where(ApprovalIntent.intent_type == intent_type))).scalars()
    )


@pytest_asyncio.fixture
async def truth(db_session: AsyncSession, monkeypatch, test_user) -> dict[str, str]:
    """A hub whose administrator is conftest's test user, with one truth section."""
    files = {SECTION: BEFORE}
    db_session.add(SystemSetting(key=cc.KEY_DRIVE_FILE_ID, value=FOLDER))
    db_session.add(SystemSetting(key=cc.KEY_SECTIONS, value=[{"name": "02 Key People.md", "file_id": SECTION, "chars": len(BEFORE)}]))
    db_session.add(SystemSetting(key=cc.KEY_MD, value="## Key People\n" + BEFORE.strip()))
    await db_session.flush()
    monkeypatch.setattr(settings, "hub_mode", True)
    monkeypatch.setattr(settings, "admin_email", "test@pmi.local")
    skill_store._forget_index()

    async def meta(file_id: str) -> dict:
        return {"mimeType": "text/markdown", "name": "02 Key People.md", "parents": [FOLDER], "url": ""}

    def update(file_id: str, data: bytes, mime_type=None) -> dict:
        files[file_id] = data.decode("utf-8")
        return {"id": file_id}

    async def synced(db) -> bool:
        return True

    monkeypatch.setattr(drive_edit, "_meta", meta)
    monkeypatch.setattr(drive_edit, "write_access_missing", lambda: None)
    monkeypatch.setattr(gs, "drive_get_content", lambda file_id, max_chars=None: {"content": files[file_id]})
    monkeypatch.setattr(gs, "drive_update_bytes", update)
    monkeypatch.setattr(cc, "sync_company_context_from_drive", synced)
    return files


async def _suggest(db: AsyncSession, user: User, **changes) -> str:
    ctx = tools.ToolContext(db, user.id, uuid.uuid4(), None, agent_name="research")
    return await tools.dispatch_tool(ctx, "propose_truth_change", {**SUGGESTION, **changes})


@pytest.mark.asyncio
async def test_a_suggestion_reaches_the_administrator_and_changes_nothing(db_session, truth, test_user):
    colleague = await _colleague(db_session)

    out = await _suggest(db_session, colleague)

    assert out.startswith('Suggestion sent for "02 Key People.md"') and "stays in force" in out
    assert truth[SECTION] == BEFORE
    (ask,) = await _asks(db_session, svc.PROPOSAL_INTENT)
    assert ask.user_id == test_user.id
    assert ask.intent_payload["current_text"] == "- CTO: Grace Example"
    assert ask.intent_payload["evidence"][0]["quote"].startswith("Lin Example starts")
    assert ask.intent_payload["raised_for"] == "Colleague"

    # Raised once: a second identical one is not put in front of them again.
    assert "already waiting" in await _suggest(db_session, colleague)
    assert len(await _asks(db_session, svc.PROPOSAL_INTENT)) == 1


@pytest.mark.asyncio
async def test_a_suggestion_needs_evidence_and_the_entry_as_it_reads(db_session, truth, test_user):
    assert "needs its evidence" in await _suggest(db_session, test_user, evidence=[])
    assert "not in company truth" in await _suggest(db_session, test_user, current_text="- CFO: Nobody")
    assert "The sections are: Key People" in await _suggest(db_session, test_user, section="Finance")
    assert await _asks(db_session, svc.PROPOSAL_INTENT) == []


@pytest.mark.asyncio
async def test_approving_writes_the_one_change_and_asks_for_the_result_to_be_reviewed(
    client, auth_headers, db_session, truth, test_user
):
    await _suggest(db_session, await _colleague(db_session))
    (ask,) = await _asks(db_session, svc.PROPOSAL_INTENT)

    resp = await client.post(f"/approvals/{ask.id}/resolve", headers=auth_headers, json={"approved": True})

    assert resp.json()["execution_result"]["status"] == "executed"
    assert truth[SECTION] == "- CEO: Ada Example\n- CTO: Lin Example\n"
    (proposal,) = (await db_session.execute(select(TruthProposal))).scalars().all()
    assert proposal.status == "applied" and proposal.resolved_by == test_user.id
    (review,) = await _asks(db_session, cc.TRUTH_REVIEW_INTENT)
    assert review.status == "pending" and review.intent_payload["before"] == BEFORE


@pytest.mark.asyncio
async def test_a_suggestion_turned_down_is_not_raised_again(client, auth_headers, db_session, truth, test_user):
    colleague = await _colleague(db_session)
    await _suggest(db_session, colleague)
    (ask,) = await _asks(db_session, svc.PROPOSAL_INTENT)

    await client.post(
        f"/approvals/{ask.id}/resolve",
        headers=auth_headers,
        json={"approved": False, "rejection_reason": "Lin is interim only."},
    )
    again = await _suggest(db_session, colleague, proposed_text="-  CTO:  lin example")

    assert truth[SECTION] == BEFORE
    assert "turned this same change down" in again and "Lin is interim only." in again
    assert len(await _asks(db_session, svc.PROPOSAL_INTENT)) == 1


@pytest.mark.asyncio
async def test_approving_changes_nothing_when_the_file_has_moved_on(
    client, auth_headers, db_session, truth, test_user
):
    await _suggest(db_session, test_user)
    (ask,) = await _asks(db_session, svc.PROPOSAL_INTENT)
    truth[SECTION] = "- CEO: Ada Example\n- CTO: Someone Else\n"

    resp = await client.post(f"/approvals/{ask.id}/resolve", headers=auth_headers, json={"approved": True})

    result = resp.json()["execution_result"]
    assert result["status"] == "error" and "no longer in" in result["detail"]
    assert truth[SECTION] == "- CEO: Ada Example\n- CTO: Someone Else\n"
    assert await _asks(db_session, cc.TRUTH_REVIEW_INTENT) == []
