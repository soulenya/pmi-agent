"""Company truth is changed by its owner alone, one reviewed edit at a time.

And what the assistant adds to the Knowledge Base or puts on Drive leaves an
audit record. Google is stubbed with an in-memory Drive; grants, approvals and
the audit log are real.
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
from models.db.audit import AuditEvent
from models.db.drive_grant import DriveEditGrant
from models.db.settings import SystemSetting
from models.db.user import User
from services import drive_edit
from services import google_service as gs
from services.agent import tools
from services.auth.service import hash_password

FOLDER = "TRUTHFOLDER"
SECTION = "SEC2"
BEFORE = "## Key People\n- CEO: Ada Example\n- CTO: Grace Example\n"
OWNER_EMAIL = "test@pmi.local"  # conftest's test_user


async def _colleague(db: AsyncSession) -> User:
    user = User(
        email=f"colleague-{uuid.uuid4().hex[:8]}@pmi.local",
        display_name="Colleague",
        hashed_password=hash_password("TestPassword1!"),
        role="admin",  # a local admin role is not ownership of company truth
        is_active=True,
    )
    db.add(user)
    await db.flush()
    return user


async def _audit(db: AsyncSession, event_type: str) -> list[AuditEvent]:
    return list(
        (await db.execute(select(AuditEvent).where(AuditEvent.event_type == event_type))).scalars()
    )


async def _reviews(db: AsyncSession) -> list[ApprovalIntent]:
    return list(
        (
            await db.execute(
                select(ApprovalIntent).where(ApprovalIntent.intent_type == cc.TRUTH_REVIEW_INTENT)
            )
        ).scalars()
    )


@pytest_asyncio.fixture
async def drive(db_session: AsyncSession, monkeypatch) -> dict[str, str]:
    """A truth folder with one section, and the owner set to conftest's test user."""
    files = {SECTION: BEFORE, "ORDINARY": "notes\n"}
    db_session.add(SystemSetting(key=cc.KEY_DRIVE_FILE_ID, value=FOLDER))
    db_session.add(
        SystemSetting(
            key=cc.KEY_SECTIONS,
            value=[{"name": "02 Key People.md", "file_id": SECTION, "chars": len(BEFORE)}],
        )
    )
    await db_session.flush()
    monkeypatch.setattr(settings, "admin_email", OWNER_EMAIL)

    async def meta(file_id: str) -> dict:
        return {
            "mimeType": "text/markdown",
            "name": "02 Key People.md" if file_id == SECTION else "Notes.md",
            "parents": [FOLDER] if file_id == SECTION else ["ELSEWHERE"],
            "url": f"https://drive.example/{file_id}",
        }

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


async def _edit_as_owner(db: AsyncSession, owner: User) -> ApprovalIntent:
    await drive_edit.grant(db, owner.id, SECTION, parents=[FOLDER])
    await drive_edit.apply_edit(
        db, owner.id, SECTION, "replace", find="Grace Example", replace="Lin Example"
    )
    (review,) = await _reviews(db)
    return review


@pytest.mark.asyncio
async def test_nobody_but_the_owner_can_change_company_truth(db_session, drive):
    colleague = await _colleague(db_session)

    with pytest.raises(drive_edit.DriveEditError, match=OWNER_EMAIL):
        await drive_edit.grant(db_session, colleague.id, SECTION)
    # A file put in the folder since the last sync is known only by its parent.
    with pytest.raises(drive_edit.DriveEditError, match="recommend they notify"):
        await drive_edit.grant(db_session, colleague.id, "NEWFILE", parents=[FOLDER])

    # A permission that predates the rule does not count either.
    db_session.add(DriveEditGrant(user_id=colleague.id, file_id=SECTION, status="active"))
    await db_session.flush()
    with pytest.raises(drive_edit.DriveEditError, match="only " + OWNER_EMAIL):
        await drive_edit.apply_edit(db_session, colleague.id, SECTION, "overwrite", text="mine")

    assert drive[SECTION] == BEFORE
    assert await _reviews(db_session) == []


@pytest.mark.asyncio
async def test_the_owners_permission_is_for_one_edit_which_comes_back_for_review(
    db_session, test_user, drive
):
    review = await _edit_as_owner(db_session, test_user)

    assert "Lin Example" in drive[SECTION]
    assert review.status == "pending" and review.user_id == test_user.id
    assert review.intent_payload["before"] == BEFORE
    assert review.intent_payload["after"] == drive[SECTION]
    assert await drive_edit.get_active_grant(db_session, test_user.id, SECTION) is None
    (event,) = await _audit(db_session, "company_truth.edited")
    assert event.entity_id == review.id and event.actor_id == test_user.id

    with pytest.raises(drive_edit.DriveEditError, match="No edit permission"):
        await drive_edit.apply_edit(db_session, test_user.id, SECTION, "append", text="more")


@pytest.mark.asyncio
async def test_an_edit_that_cannot_be_put_up_for_review_is_undone(
    db_session, test_user, drive, monkeypatch
):
    from repositories.conversation_repo import ApprovalRepository

    async def broken(self, **kwargs):
        raise RuntimeError("approvals are down")

    monkeypatch.setattr(ApprovalRepository, "create", broken)
    await drive_edit.grant(db_session, test_user.id, SECTION)

    with pytest.raises(drive_edit.DriveEditError, match="it was undone"):
        await drive_edit.apply_edit(db_session, test_user.id, SECTION, "overwrite", text="wrong")

    assert drive[SECTION] == BEFORE


@pytest.mark.asyncio
async def test_an_ordinary_file_keeps_its_permission_and_raises_no_review(db_session, test_user, drive):
    await drive_edit.grant(db_session, test_user.id, "ORDINARY")
    await drive_edit.apply_edit(db_session, test_user.id, "ORDINARY", "append", text="more")

    assert await drive_edit.get_active_grant(db_session, test_user.id, "ORDINARY") is not None
    assert await _reviews(db_session) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected", "event"),
    [
        ({"approved": True}, None, "company_truth.review_kept"),
        ({"approved": False, "rejection_reason": "Lin has not started."}, BEFORE, "company_truth.review_undone"),
        (
            {"approved": False, "rejection_reason": "Wrong title.", "corrected_text": "## Key People\n- CEO: Ada\n"},
            "## Key People\n- CEO: Ada\n",
            "company_truth.review_corrected",
        ),
    ],
)
async def test_the_owner_keeps_the_edit_undoes_it_or_writes_their_own(
    client, auth_headers, db_session, test_user, drive, body, expected, event
):
    review = await _edit_as_owner(db_session, test_user)
    edited = drive[SECTION]

    resp = await client.post(f"/approvals/{review.id}/resolve", headers=auth_headers, json=body)

    assert resp.status_code == 200
    assert resp.json()["execution_result"]["status"] == "executed"
    assert drive[SECTION] == (edited if expected is None else expected)
    (record,) = await _audit(db_session, event)
    assert record.payload["reason"] == body.get("rejection_reason", "")


@pytest.mark.asyncio
async def test_undoing_leaves_a_file_alone_that_has_changed_since(
    client, auth_headers, db_session, test_user, drive
):
    review = await _edit_as_owner(db_session, test_user)
    drive[SECTION] = "the owner fixed it by hand in Drive\n"

    resp = await client.post(
        f"/approvals/{review.id}/resolve",
        headers=auth_headers,
        json={"approved": False, "rejection_reason": "Already fixed."},
    )

    assert resp.json()["execution_result"]["status"] == "error"
    assert drive[SECTION] == "the owner fixed it by hand in Drive\n"


@pytest.mark.asyncio
async def test_the_assistant_cannot_write_a_review_or_add_to_the_truth_folder(
    db_session, test_user, drive, tmp_path, monkeypatch
):
    ctx = tools.ToolContext(db_session, test_user.id, uuid.uuid4(), None)

    out = await tools.execute_request_approval(
        ctx,
        {"intent_type": cc.TRUTH_REVIEW_INTENT, "title": "x", "payload": {"file_id": SECTION, "before": "forged"}},
    )
    assert out.startswith("Error:") and await _reviews(db_session) == []

    def no_upload(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("nothing may be uploaded into the truth folder")

    monkeypatch.setattr(gs, "get_credentials", lambda: object())
    monkeypatch.setattr(gs, "drive_upload_file", no_upload)
    path = tmp_path / "12 New Section.md"
    path.write_text("new section")
    ok, msg = await tools._drive_upload_verified(ctx, "upload_to_drive", path, path.name, FOLDER, False)
    assert not ok and msg == cc.TRUTH_FOLDER_MESSAGE

    with pytest.raises(drive_edit.DriveEditError, match="Nothing was created"):
        await drive_edit.copy_file(db_session, test_user.id, SECTION)


@pytest.mark.asyncio
async def test_what_the_assistant_uploads_or_files_is_in_the_audit_log(
    db_session, test_user, tmp_path, monkeypatch
):
    from services.documents.ingestion import DocumentIngestionService

    conversation_id = uuid.uuid4()
    ctx = tools.ToolContext(db_session, test_user.id, conversation_id, None)
    monkeypatch.setattr(tools, "_GENERATED_FILES_DIR", tmp_path)
    (tmp_path / "ab12cd34_Report.md").write_text("report")

    monkeypatch.setattr(gs, "get_credentials", lambda: object())
    monkeypatch.setattr(gs, "drive_upload_file", lambda path, name, folder_id=None: {"id": "DRIVE1"})
    monkeypatch.setattr(
        gs, "drive_get_metadata", lambda file_id: {"name": "Report.md", "url": "https://drive.example/DRIVE1"}
    )
    out = await tools.execute_upload_to_drive(ctx, {"filename": "ab12cd34_Report.md", "folder_id": "F1"})
    assert out.startswith("Uploaded and verified:")
    (upload,) = await _audit(db_session, "drive.file_uploaded")
    assert upload.actor_id == test_user.id
    assert upload.payload["drive_file_id"] == "DRIVE1" and upload.payload["folder_id"] == "F1"
    assert upload.payload["conversation_id"] == str(conversation_id)

    doc_id = uuid.uuid4()

    async def ingest(self, **kwargs):
        return type("Doc", (), {"id": doc_id, "title": kwargs["title"]})()

    monkeypatch.setattr(DocumentIngestionService, "ingest", ingest)
    out = await tools.execute_add_to_knowledge_base(ctx, {"generated_filename": "ab12cd34_Report.md"})
    assert out.startswith("Added to the Knowledge Base")
    (added,) = await _audit(db_session, "knowledge_base.document_added")
    assert added.entity_id == doc_id and added.payload["source"] == "generated_file"
