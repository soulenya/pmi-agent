"""Suggested changes to company truth: raised with evidence, decided by the administrator.

This process plays the hub; Drive is an in-memory stand-in.
"""

from __future__ import annotations

import uuid

import httpx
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
FINANCE = "SEC7"
BEFORE = "- CEO: Ada Example\n- CTO: Grace Example\n"
MONEY = "- Runway: 12 months\n"
NAMES = {SECTION: "02 Key People.md", FINANCE: "07 Financial.md"}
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
    """A hub whose administrator is conftest's test user, with two truth sections."""
    files = {SECTION: BEFORE, FINANCE: MONEY}
    db_session.add(SystemSetting(key=cc.KEY_DRIVE_FILE_ID, value=FOLDER))
    db_session.add(
        SystemSetting(
            key=cc.KEY_SECTIONS,
            value=[{"name": name, "file_id": file_id, "chars": len(files[file_id])} for file_id, name in NAMES.items()],
        )
    )
    db_session.add(
        SystemSetting(key=cc.KEY_MD, value=f"## Key People\n{BEFORE.strip()}\n\n## Financial\n{MONEY.strip()}")
    )
    await db_session.flush()
    monkeypatch.setattr(settings, "hub_mode", True)
    monkeypatch.setattr(settings, "admin_email", "test@pmi.local")
    skill_store._forget_index()

    async def meta(file_id: str) -> dict:
        return {"mimeType": "text/markdown", "name": NAMES[file_id], "parents": [FOLDER], "url": ""}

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
    client, auth_headers, db_session, truth, test_user, monkeypatch
):
    await _suggest(db_session, await _colleague(db_session))
    (ask,) = await _asks(db_session, svc.PROPOSAL_INTENT)
    reread: list[bool] = []

    async def synced(db) -> bool:
        reread.append(True)
        return True

    monkeypatch.setattr(cc, "sync_company_context_from_drive", synced)

    resp = await client.post(f"/approvals/{ask.id}/resolve", headers=auth_headers, json={"approved": True})

    assert resp.json()["execution_result"]["status"] == "executed"
    assert truth[SECTION] == "- CEO: Ada Example\n- CTO: Lin Example\n"
    # The approved wording is answered from here at once, not at the next restart.
    assert reread == [True]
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


@pytest.mark.asyncio
async def test_a_desktop_rereads_truth_when_its_owner_decides_a_change_on_the_hub(client, auth_headers, monkeypatch):
    from services.hub import client as hub

    answers = iter([{"intent_type": svc.AUDIT_INTENT}, {"intent_type": "send_email"}])

    async def request(*_args, **_kwargs):
        return httpx.Response(200, json=next(answers))

    reread: list[bool] = []
    monkeypatch.setattr(settings, "hub_mode", False)
    monkeypatch.setattr(hub, "request", request)
    monkeypatch.setattr(cc, "refresh_soon", lambda: reread.append(True))

    for _ in range(2):
        resp = await client.post(
            f"/hub/api/approvals/{uuid.uuid4()}/resolve", headers=auth_headers, json={"approved": True}
        )
        assert resp.status_code == 200

    assert reread == [True]

# ── Audit ────────────────────────────────────────────────────────────────────

EMAIL = [{"source": "email", "ref": "msg-123", "quote": "Lin Example starts as CTO on 1 December."}]
AUDIT = [
    {"section": "Key People", "current_text": "- CTO: Grace Example", "proposed_text": "- CTO: Lin Example", "reason": "New CTO announced.", "evidence": EMAIL},
    {"section": "Key People", "current_text": "- CEO: Ada Example", "proposed_text": "- CEO: Ada B. Example", "reason": "Signs with a middle initial.", "evidence": [{"source": "drive", "ref": "file-9", "quote": "Ada B. Example, CEO"}]},
    {"section": "Marketing", "proposed_text": "- A new line", "reason": "No such section.", "evidence": EMAIL},
    {"section": "Financial", "current_text": "- Runway: 12 months", "proposed_text": "- Runway: 18 months", "reason": "The SAFE closed.", "evidence": [{"source": "meeting", "ref": "Board, 2 December", "quote": "Runway is now 18 months."}]},
    {"section": "Financial", "proposed_text": "- Valuation: 40M", "reason": "Reported in the press.", "evidence": [{"source": "web", "ref": "https://news.example/pmi", "quote": "valued at 40M"}]},
]


async def _audit(db: AsyncSession, user: User, changes=AUDIT) -> str:
    ctx = tools.ToolContext(db, user.id, uuid.uuid4(), None)
    return await tools.dispatch_tool(
        ctx, "submit_truth_audit", {"changes": changes, "checked": ["Gmail", "meeting notes"], "summary": "Three entries are out of date."}
    )


@pytest.mark.asyncio
async def test_an_audit_reads_truth_file_by_file_and_stays_off_the_web(db_session, truth, test_user):
    ctx = tools.ToolContext(db_session, test_user.id, uuid.uuid4(), None)

    out = await tools.dispatch_tool(ctx, "audit_company_truth", {})

    assert '===== SECTION "Key People" (file: 02 Key People.md) =====\n- CEO: Ada Example\n- CTO: Grace Example' in out
    assert '===== SECTION "Financial" (file: 07 Financial.md) =====\n- Runway: 12 months' in out
    assert "search_knowledge_base" in out and "submit_truth_audit ONCE" in out
    refused = await tools.dispatch_tool(ctx, "search_web", {"query": "PMI CTO"})
    assert refused.startswith("Refused:") and "not the web" in refused

    one = await tools.dispatch_tool(tools.ToolContext(db_session, test_user.id, uuid.uuid4(), None), "audit_company_truth", {"section": "financial"})
    assert "1 section(s)" in one and "Key People" not in one.split("AUDIT PROTOCOL")[0]

    # Anyone else is told who can ask, and nothing starts.
    theirs = tools.ToolContext(db_session, (await _colleague(db_session)).id, uuid.uuid4(), None)
    assert "Only test@pmi.local can have company truth audited" in await tools.dispatch_tool(theirs, "audit_company_truth", {})
    assert theirs.truth_audit is False
    assert "Only test@pmi.local" in await _audit(db_session, await _colleague(db_session))
    assert await _asks(db_session, svc.AUDIT_INTENT) == []


@pytest.mark.asyncio
async def test_the_administrator_ticks_corrects_and_approves_an_audit_list(
    client, auth_headers, db_session, truth, test_user
):
    out = await _audit(db_session, test_user)

    assert out.startswith("Audit list sent: 3 recommended changes, by file: Key People (2), Financial (1).")
    # Numbered as the assistant listed them: the unknown section, and the web-only evidence.
    assert "- change 3: Name the company-truth section" in out and "- change 5: An audit takes evidence" in out
    (ask,) = await _asks(db_session, svc.AUDIT_INTENT)
    key_people, financial = ask.intent_payload["files"]
    assert (key_people["title"], len(key_people["items"])) == ("Key People", 2)
    assert (financial["title"], len(financial["items"])) == ("Financial", 1)
    cto, ceo = (item["proposal_id"] for item in key_people["items"])
    runway = financial["items"][0]["proposal_id"]
    assert truth == {SECTION: BEFORE, FINANCE: MONEY}

    # A bare approve is refused: the list is approved with its ticks.
    resp = await client.post(f"/approvals/{ask.id}/resolve", headers=auth_headers, json={"approved": True})
    assert resp.status_code == 400 and "Tick the changes" in resp.json()["detail"]
    await db_session.refresh(ask)
    assert ask.status == "pending" and truth[SECTION] == BEFORE

    resp = await client.post(
        f"/approvals/{ask.id}/resolve",
        headers=auth_headers,
        json={
            "approved": True,
            "selections": [
                {"proposal_id": cto, "selected": True, "text": "- CTO: Lin Example (interim)"},
                {"proposal_id": ceo, "selected": False},
                {"proposal_id": runway, "selected": True},
            ],
        },
    )

    result = resp.json()["execution_result"]
    assert result["status"] == "executed" and result["detail"].startswith("2 changes made in 2 files.")
    assert truth[SECTION] == "- CEO: Ada Example\n- CTO: Lin Example (interim)\n"
    assert truth[FINANCE] == "- Runway: 18 months\n"
    by_id = {str(p.id): p for p in (await db_session.execute(select(TruthProposal))).scalars()}
    assert (by_id[cto].status, by_id[ceo].status, by_id[runway].status) == ("applied", "rejected", "applied")
    assert by_id[cto].proposed_text == "- CTO: Lin Example (interim)"
    assert "Suggested: - CTO: Lin Example" in by_id[cto].resolution_note
    # One review per file changed, as for any other change to company truth.
    reviews = await _asks(db_session, cc.TRUTH_REVIEW_INTENT)
    assert sorted(r.intent_payload["file_name"] for r in reviews) == sorted(NAMES.values())

    # The change left unticked was turned down, so the next audit does not list it again.
    again = await _audit(db_session, test_user, [AUDIT[1]])
    assert again.startswith("Nothing was sent") and "turned this change down" in again


@pytest.mark.asyncio
async def test_rejecting_an_audit_list_changes_nothing(client, auth_headers, db_session, truth, test_user):
    await _audit(db_session, test_user)
    (ask,) = await _asks(db_session, svc.AUDIT_INTENT)

    resp = await client.post(
        f"/approvals/{ask.id}/resolve", headers=auth_headers, json={"approved": False, "rejection_reason": "Not now."}
    )

    assert resp.json()["execution_result"]["detail"].startswith("3 left as they are")
    assert truth == {SECTION: BEFORE, FINANCE: MONEY}
    proposals = (await db_session.execute(select(TruthProposal))).scalars().all()
    assert {(p.status, p.resolution_note) for p in proposals} == {("rejected", "Not now.")}
