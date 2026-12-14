"""REST endpoints for conversations, messages, approvals, and notifications."""

from __future__ import annotations

import uuid

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from dependencies import get_current_user
from models.db.enums import MessageRole
from models.db.user import User
from models.schemas.conversations import (
    ApprovalOut,
    ChatAttachmentOut,
    ConversationCreate,
    ConversationImport,
    ConversationOut,
    ConversationUpdate,
    EditApprovalRequest,
    MessageAppend,
    MessageOut,
    NotificationOut,
    ResolveApprovalRequest,
)
from repositories.conversation_repo import (
    ApprovalRepository,
    ConversationAttachmentRepository,
    ConversationRepository,
    MessageRepository,
    NotificationRepository,
)
from services.audit.logger import AuditLogger, get_audit_logger
from services.projects.access import (
    conversation_role,
    resolve_role,
    role_at_least,
    visible_project_ids,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])


async def conversation_for(
    db: AsyncSession,
    conv_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    need: str = "viewer",
):
    """The conversation, if this person may use it. Owner, or on its project."""
    repo = ConversationRepository(db)
    conv = await repo.get(conv_id, user_id)
    if conv is not None:
        return conv
    role = await conversation_role(db, conv_id, user_id)
    if role is None or not role_at_least(role, need):
        return None
    from models.db.conversation import Conversation

    return await db.get(Conversation, conv_id)
approvals_router = APIRouter(prefix="/approvals", tags=["approvals"])
notifications_router = APIRouter(prefix="/notifications", tags=["notifications"])


# ── Conversations ─────────────────────────────────────────────────────────────

@router.get("", response_model=list[ConversationOut])
async def list_conversations(
    include_archived: bool = Query(False),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    project_id: uuid.UUID | None = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ConversationOut]:
    repo = ConversationRepository(db)
    if project_id is not None:
        # A project's conversations belong to the project, whoever started
        # them, so membership decides here rather than ownership.
        from models.db.task import Project

        project = await db.get(Project, project_id)
        if project is None or await resolve_role(db, project, current_user.id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")
        return await repo.list_for_project(project_id, include_archived=include_archived)
    conversations = await repo.list_for_user(
        current_user.id,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
        visible_projects=await visible_project_ids(db, current_user.id),
    )
    return conversations


@router.post("", response_model=ConversationOut, status_code=status.HTTP_201_CREATED)
async def create_conversation(
    body: ConversationCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    repo = ConversationRepository(db)
    conv = await repo.create(
        user_id=current_user.id,
        title=body.title,
        agent_type=body.agent_type,
        project_id=body.project_id,
        kind=body.kind,
    )
    await db.commit()
    return conv


@router.post("/import", response_model=ConversationOut)
async def import_conversation(
    body: ConversationImport,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    """Take a conversation a desktop began, so it can be continued here.

    Only the hub is asked this. The row keeps the desktop's id and the
    messages keep theirs; anything already present is left alone.
    """
    from models.db.conversation import Conversation, Message
    from sqlalchemy import select

    conv = await db.get(Conversation, body.id)
    if conv is None:
        conv = Conversation(
            id=body.id,
            user_id=current_user.id,
            title=body.title,
            agent_type=body.agent_type,
            kind=body.kind,
            project_id=body.project_id,
        )
        if body.created_at is not None:
            conv.created_at = body.created_at
        db.add(conv)
        await db.flush()
    elif conv.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That conversation id belongs to someone else.",
        )
    elif body.title and not conv.title:
        conv.title = body.title

    ids = [m.id for m in body.messages]
    here = set(
        (await db.execute(select(Message.id).where(Message.id.in_(ids)))).scalars().all()
    ) if ids else set()
    latest = body.updated_at
    for m in body.messages:
        if m.id in here or not m.content.strip():
            continue
        msg = Message(
            id=m.id,
            conversation_id=conv.id,
            role=MessageRole(m.role),
            content=m.content,
            agent_type=m.agent_type,
            model_name=m.model_name,
            cited_chunk_ids=[],
            tool_calls=[],
            tool_results=[],
        )
        if m.created_at is not None:
            msg.created_at = m.created_at
            if latest is None or m.created_at > latest:
                latest = m.created_at
        db.add(msg)
    if latest is not None:
        # The list orders by this; a row imported today must not outrank a
        # conversation actually held today.
        conv.updated_at = latest
    await db.commit()
    await db.refresh(conv)
    return conv


@router.get("/{conv_id}", response_model=ConversationOut)
async def get_conversation(
    conv_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    conv = await conversation_for(db, conv_id, current_user.id)
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    return conv


@router.patch("/{conv_id}", response_model=ConversationOut)
async def update_conversation(
    conv_id: uuid.UUID,
    body: ConversationUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    repo = ConversationRepository(db)
    conv = await conversation_for(db, conv_id, current_user.id, need="editor")
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    updates = body.model_dump(exclude_none=True)
    conv = await repo.update(conv, **updates)
    await db.commit()
    if conv.hub_mirror and updates:
        # A rename or archive here should read the same on the hub. Best effort.
        from services.hub import conv_sync

        await conv_sync.mirror_update(db, current_user.id, conv_id, updates)
    return conv


@router.get("/{conv_id}/messages", response_model=list[MessageOut])
async def list_messages(
    conv_id: uuid.UUID,
    response: Response,
    limit: int = Query(100, ge=1, le=500),
    before_id: uuid.UUID | None = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MessageOut]:
    """The NEWEST `limit` messages, oldest→newest. Pass `before_id` to walk back.

    Defaulting to the newest is what a chat window wants: the oldest-first default
    this used to have made every message past the limit invisible, which read as
    the conversation having been truncated.
    """
    conv = await conversation_for(db, conv_id, current_user.id)
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    msg_repo = MessageRepository(db)
    messages = await msg_repo.list_for_conversation(
        conv_id, limit=limit, before_id=before_id, most_recent=True
    )
    # Lets the client decide whether to offer "load earlier" without a second call.
    has_more = bool(messages) and await msg_repo.has_before(conv_id, messages[0].id)
    response.headers["X-Has-More"] = "true" if has_more else "false"
    return messages


@router.post(
    "/{conv_id}/messages",
    response_model=MessageOut,
    status_code=status.HTTP_201_CREATED,
)
async def append_message(
    conv_id: uuid.UUID,
    body: MessageAppend,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MessageOut:
    """Store a message a desktop has already produced.

    Only the hub is asked this. Chat in a shared project runs on the member's
    own machine, where the knowledge base and their Google account are, and the
    answer is offered here afterwards so the rest of the project can read it.
    Editing rights are required for the same reason writing a message is: it
    joins the project's record.
    """
    conv = await conversation_for(db, conv_id, current_user.id, need="editor")
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")

    from models.db.conversation import Message

    existing = await db.get(Message, body.id)
    if existing is not None:
        # A push retried after a dropped reply must not say it twice.
        if existing.conversation_id != conv_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="That message id belongs to another conversation.",
            )
        return existing

    msg = Message(
        id=body.id,
        conversation_id=conv_id,
        role=MessageRole(body.role),
        content=body.content,
        agent_type=body.agent_type,
        model_name=body.model_name,
        cited_chunk_ids=[],
        tool_calls=[],
        tool_results=[],
    )
    if body.created_at is not None:
        msg.created_at = body.created_at
    db.add(msg)
    # A conversation is as recent as its last message, wherever that was said.
    from datetime import datetime, timezone

    conv.updated_at = body.created_at or datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(msg)
    return msg


@router.post("/{conv_id}/stop")
async def stop_turn(
    conv_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Ask the running turn in this conversation to stop.

    HTTP rather than a WebSocket frame: during a turn the socket loop is blocked
    forwarding frames and never reads, and a stop is most wanted precisely when
    the socket has died.
    """
    from services.agent.stream_runner import request_stop

    conv = await ConversationRepository(db).get(conv_id, current_user.id)
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    return {"stopping": request_stop(conv_id)}


@router.get("/{conv_id}/turn")
async def turn_status(
    conv_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Whether the assistant is working on this conversation right now.

    The chat screen asks this before it offers Resend: a message with no
    reply yet is either a turn still running (wait) or one that was lost
    (send it again), and only the server knows which.
    """
    from services.agent.stream_runner import is_running

    conv = await conversation_for(db, conv_id, current_user.id)
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    return {"running": is_running(conv_id)}


# ── Conversation attachments (reference files) ────────────────────────────────

async def _require_conversation(conv_id: uuid.UUID, user: User, db: AsyncSession):
    conv = await ConversationRepository(db).get(conv_id, user.id)
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found."
        )
    return conv


@router.get("/{conv_id}/attachments", response_model=list[ChatAttachmentOut])
async def list_attachments(
    conv_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ChatAttachmentOut]:
    await _require_conversation(conv_id, current_user, db)
    return await ConversationAttachmentRepository(db).list_for_conversation(conv_id)


@router.post(
    "/{conv_id}/attachments",
    response_model=ChatAttachmentOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_attachment(
    conv_id: uuid.UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ChatAttachmentOut:
    from services import chat_attachments as ca

    await _require_conversation(conv_id, current_user, db)

    raw = await file.read()
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="The file is empty."
        )
    if len(raw) > ca.MAX_ATTACHMENT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds the {ca.MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB limit.",
        )

    file_name = file.filename or "attachment"
    try:
        mime_type = ca.resolve_mime_type(file_name, file.content_type)
    except ca.UnsupportedAttachmentError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc)
        )

    try:
        text = await ca.extract_text_smart(db, raw, mime_type, file_name)
    except Exception as exc:  # noqa: BLE001 — surface extraction failure to the user
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Could not read text from this file: {exc}",
        )

    repo = ConversationAttachmentRepository(db)
    att = await repo.create(
        conversation_id=conv_id,
        file_name=file_name,
        mime_type=mime_type,
        file_size_bytes=len(raw),
        stored_path=None,
        extracted_text=text,
        char_count=len(text),
        created_by=current_user.id,
    )
    # Persist the encrypted original under the attachment id, then record its path.
    stored_name = ca.store_attachment_bytes(att.id, raw, file_name)
    att.stored_path = stored_name
    await db.commit()
    await db.refresh(att)
    return att


@router.get("/{conv_id}/attachments/{attachment_id}/download")
async def download_attachment(
    conv_id: uuid.UUID,
    attachment_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    from io import BytesIO

    from services import chat_attachments as ca

    await _require_conversation(conv_id, current_user, db)
    att = await ConversationAttachmentRepository(db).get(attachment_id, conv_id)
    if att is None or not att.stored_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found."
        )
    try:
        data = ca.decrypt_attachment(att.stored_path)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The stored file could not be read.",
        )
    return StreamingResponse(
        BytesIO(data),
        media_type=att.mime_type or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{att.file_name}"'},
    )


@router.delete("/{conv_id}/attachments/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_attachment(
    conv_id: uuid.UUID,
    attachment_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    from services import chat_attachments as ca

    await _require_conversation(conv_id, current_user, db)
    repo = ConversationAttachmentRepository(db)
    att = await repo.get(attachment_id, conv_id)
    if att is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found."
        )
    stored = att.stored_path
    await repo.delete(att)
    await db.commit()
    ca.delete_stored_attachment(stored)


# ── Approvals ─────────────────────────────────────────────────────────────────

@approvals_router.get("/pending", response_model=list[ApprovalOut])
async def list_pending_approvals(
    limit: int = Query(50, ge=1, le=200),
    conversation_id: str | None = Query(None),
    thread_id: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ApprovalOut]:
    repo = ApprovalRepository(db)
    return await repo.list_pending(
        current_user.id, limit=limit, conversation_id=conversation_id, thread_id=thread_id
    )


@approvals_router.get("/count", response_model=dict)
async def count_pending_approvals(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    repo = ApprovalRepository(db)
    count = await repo.count_pending(current_user.id)
    return {"count": count}


def _load_generated_attachments(payload_attachments) -> list[dict]:
    """Resolve draft attachment refs to {filename, mime_type, data} for gmail_send.

    Entries reference files in the generated_files store by safe name. Missing
    files are skipped (logged) rather than blocking the send.
    """
    import logging
    import mimetypes

    from services.agent.tools import _GENERATED_FILES_DIR

    out: list[dict] = []
    for att in payload_attachments or []:
        if not isinstance(att, dict):
            continue
        safe_name = str(att.get("filename", "")).strip()
        if not safe_name:
            continue
        path = (_GENERATED_FILES_DIR / safe_name).resolve()
        if not str(path).startswith(str(_GENERATED_FILES_DIR.resolve())) or not path.is_file():
            logging.getLogger(__name__).warning(
                "Email attachment missing from generated files, skipping: %s", safe_name
            )
            continue
        out.append(
            {
                "filename": str(att.get("display_name") or safe_name),
                "mime_type": mimetypes.guess_type(safe_name)[0] or "application/octet-stream",
                "data": path.read_bytes(),
            }
        )
    return out


async def _set_linked_email_draft_status(db, draft_id_raw, new_status: str) -> None:
    """Best-effort: update the EmailDraft linked to an approval to ``new_status``.

    Used so the Email Drafts view never gets stuck showing ``pending_approval``
    once the approval has been resolved (sent, or returned to draft on failure /
    rejection). Failures here never affect the approval decision.
    """
    if not draft_id_raw:
        return
    try:
        import uuid as _uuid
        from sqlalchemy import select as _select
        from models.db.email_draft import EmailDraft
        draft_uuid = _uuid.UUID(str(draft_id_raw))
        row = (await db.execute(
            _select(EmailDraft).where(EmailDraft.id == draft_uuid)
        )).scalar_one_or_none()
        if row is not None:
            row.status = new_status
            await db.commit()
    except Exception:
        pass  # draft status sync is best-effort


async def _execute_approved_action(
    intent,
    db,
    current_user,
    audit: AuditLogger,
) -> dict:
    """
    Dispatch execution for known intent types after human approval.

    Supported:
      send_email           → gmail_send(to, subject, body)
      create_calendar_event → calendar_create_event(title, start, end, ...)

    All other intent types return {"status": "no_action", ...}.
    Execution failures are caught and returned as {"status": "error", "detail": "..."}.
    The approval decision is NEVER rolled back on execution failure.
    """
    itype = intent.intent_type
    payload = intent.intent_payload or {}

    try:
        if itype == "send_email":
            from services.google_service import gmail_send
            draft_id_raw = payload.get("draft_id")
            to = payload.get("to") or payload.get("recipient_email") or ""
            subject = payload.get("subject") or ""
            body = payload.get("body") or payload.get("draft_body") or ""
            if not to or not subject:
                # Can't send — return the linked draft to an editable state so the
                # user can add the missing recipient/subject and resubmit.
                await _set_linked_email_draft_status(db, draft_id_raw, "draft")
                missing = "a recipient address" if not to else "a subject"
                return {
                    "status": "error",
                    "detail": (
                        f"This email has no {missing}, so it couldn't be sent. "
                        "It's been moved back to your Email Drafts — add the missing "
                        "detail and submit it for approval again."
                    ),
                }
            result = gmail_send(
                to=to,
                subject=subject,
                body=body,
                thread_id=payload.get("thread_id"),
                reply_to_message_id=payload.get("reply_to_message_id"),
                cc=payload.get("cc") or None,
                bcc=payload.get("bcc") or None,
                attachments=_load_generated_attachments(payload.get("attachments")),
            )

            # If this came from an email draft, mark it sent
            await _set_linked_email_draft_status(db, draft_id_raw, "sent")

            await audit.log(
                "approval.action_executed",
                actor_id=current_user.id,
                entity_type="approval_intent",
                entity_id=intent.id,
                payload={"intent_type": itype, "result": result},
            )
            await db.commit()
            return {"status": "executed", "action": "send_email", **result}

        if itype == "create_calendar_event":
            from services.google_service import calendar_create_event
            title = payload.get("title") or payload.get("summary") or "(No title)"
            start = payload.get("start") or payload.get("start_time") or ""
            end = payload.get("end") or payload.get("end_time") or ""
            if not start or not end:
                return {
                    "status": "error",
                    "detail": "Payload is missing 'start' or 'end' fields — cannot create event.",
                }
            result = calendar_create_event(
                title=title,
                start=start,
                end=end,
                description=payload.get("description", ""),
                location=payload.get("location", ""),
                attendees=payload.get("attendees") or [],
            )
            await audit.log(
                "approval.action_executed",
                actor_id=current_user.id,
                entity_type="approval_intent",
                entity_id=intent.id,
                payload={"intent_type": itype, "result": result},
            )
            await db.commit()
            return {"status": "executed", "action": "create_calendar_event", **result}

        from services import erp as _erp

        if itype == "truth_edit_review":
            from services import drive_edit

            return await drive_edit.settle_truth_review(db, current_user, intent, keep=True)

        if itype == "refresh_document":
            from services.documents.sync import apply_document_update
            from services.embeddings.service import get_embedding_service_for_db

            doc_id_raw = payload.get("document_id")
            if not doc_id_raw:
                return {"status": "error", "detail": "This approval names no document."}
            try:
                embedding_svc = await get_embedding_service_for_db(db)
                doc = await apply_document_update(
                    db, embedding_svc, uuid.UUID(str(doc_id_raw)), resolved_by=current_user.id
                )
            except LookupError:
                return {"status": "error", "detail": "That document is no longer in the Knowledge Base."}
            except ValueError as exc:
                # The source is gone, or Drive gave back nothing usable. The
                # stored copy is untouched; say so instead of pretending.
                return {
                    "status": "error",
                    "detail": f"{exc} Your stored copy is unchanged — reject this approval to keep it and stop the reminder.",
                }
            await audit.log(
                "approval.action_executed",
                actor_id=current_user.id,
                entity_type="approval_intent",
                entity_id=intent.id,
                payload={"intent_type": itype, "document_id": str(doc.id)},
            )
            await db.commit()
            return {
                "status": "executed",
                "action": "refresh_document",
                "document_id": str(doc.id),
                "detail": f"{doc.title} re-imported from Google Drive.",
            }

        # "odoo_write" historically; "<provider>_write" for any provider.
        if itype.endswith("_write") and itype[: -len("_write")] in _erp.PROVIDERS:
            conn = await _erp.load_connection(db, current_user.id)
            if conn is None:
                return {"status": "error", "detail": "No ERP connection is configured."}
            provider = _erp.provider_for(conn)
            action = str(payload.get("action") or "")
            params = payload.get("params") or {}
            result = await provider.execute_write(conn, action, params)
            await audit.log(
                "approval.action_executed",
                actor_id=current_user.id,
                entity_type="approval_intent",
                entity_id=intent.id,
                payload={"intent_type": itype, "action": action, "result": result},
            )
            await db.commit()
            return {"status": "executed", "action": f"{provider.key}:{action}", **result}

        # All other types: approved but no automated execution
        return {
            "status": "no_action",
            "detail": f"Intent type '{itype}' was approved but has no automated executor. Carry out the action manually.",
        }

    except Exception as exc:
        # Execution failure must not roll back the approval decision
        err_msg = str(exc)
        # For emails, return the linked draft to an editable state so the user
        # can fix whatever caused the failure and resubmit.
        if itype == "send_email":
            await _set_linked_email_draft_status(
                db, (intent.intent_payload or {}).get("draft_id"), "draft"
            )
        try:
            await audit.log(
                "approval.action_failed",
                actor_id=current_user.id,
                entity_type="approval_intent",
                entity_id=intent.id,
                payload={"intent_type": itype, "error": err_msg},
            )
            await db.commit()
        except Exception:
            pass
        return {"status": "error", "detail": err_msg}


@approvals_router.patch("/{intent_id}", response_model=ApprovalOut)
async def edit_approval(
    intent_id: uuid.UUID,
    body: EditApprovalRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    audit: AuditLogger = Depends(get_audit_logger),
) -> ApprovalOut:
    """Edit an editable field of a pending email approval before it is sent.

    Only ``send_email`` intents that are still ``pending`` can be edited. The
    edited values are written into ``intent_payload`` (and mirrored to the
    linked EmailDraft, if any) so the approved send uses them.
    """
    repo = ApprovalRepository(db)
    intent = await repo.get(intent_id, current_user.id)
    if intent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found.")
    if intent.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Approval is already {intent.status}.",
        )
    if intent.intent_type != "send_email":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only email approvals can be edited.",
        )

    payload = dict(intent.intent_payload or {})
    if body.to is not None:
        payload["to"] = body.to.strip()
        payload["recipient_email"] = body.to.strip()
    if body.cc is not None:
        payload["cc"] = body.cc.strip()
    if body.subject is not None:
        payload["subject"] = body.subject.strip()
    if body.body is not None:
        payload["body"] = body.body
        payload["draft_body"] = body.body
    intent.intent_payload = payload

    # Mirror the edits onto the linked EmailDraft so the Drafts view stays in sync.
    draft_id_raw = payload.get("draft_id")
    if draft_id_raw:
        try:
            from sqlalchemy import select as _select
            from models.db.email_draft import EmailDraft
            draft_uuid = uuid.UUID(str(draft_id_raw))
            row = (await db.execute(
                _select(EmailDraft).where(EmailDraft.id == draft_uuid)
            )).scalar_one_or_none()
            if row:
                if body.subject is not None:
                    row.subject = payload["subject"]
                if body.body is not None:
                    row.draft_body = body.body
                if body.to is not None:
                    row.recipient_email = payload["to"]
        except Exception:
            pass  # draft mirror is best-effort

    await db.commit()
    await db.refresh(intent)

    await audit.log(
        "approval.edited",
        actor_id=current_user.id,
        entity_type="approval_intent",
        entity_id=intent_id,
        payload={"intent_type": intent.intent_type},
    )
    await db.commit()

    return ApprovalOut.model_validate(intent)


async def _sync_notifications_for_resolved_intents(db, user_id, intents) -> None:
    """An approval was resolved (or expired) SOMEWHERE — mark every bell
    notification linked to it as read, so no surface keeps offering
    approve/reject on something already handled. Covers the approval-intent
    notification itself AND the draft-ready notification of a linked email
    draft. Pushes a WS frame so open bells refresh instantly."""
    from datetime import datetime, timezone
    import uuid as _uuid

    from sqlalchemy import and_, or_, update as sa_update

    from models.db.notification import Notification

    conds = []
    for intent in intents:
        conds.append(and_(
            Notification.entity_type == "approval_intent",
            Notification.entity_id == intent.id,
        ))
        draft_id_raw = (intent.intent_payload or {}).get("draft_id")
        if draft_id_raw:
            try:
                conds.append(and_(
                    Notification.entity_type == "email_draft",
                    Notification.entity_id == _uuid.UUID(str(draft_id_raw)),
                ))
            except ValueError:
                pass
    if not conds:
        return
    await db.execute(
        sa_update(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.is_read.is_(False),
            or_(*conds),
        )
        .values(is_read=True, read_at=datetime.now(timezone.utc))
    )
    await db.commit()
    # Nudge any open bell to refetch right away (best-effort).
    try:
        from main import notification_manager

        await notification_manager.push(
            str(user_id), {"type": "notification", "title": "approvals-synced"}
        )
    except Exception:
        pass


@approvals_router.post("/{intent_id}/resolve", response_model=ApprovalOut)
async def resolve_approval(
    intent_id: uuid.UUID,
    body: ResolveApprovalRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    audit: AuditLogger = Depends(get_audit_logger),
) -> ApprovalOut:
    repo = ApprovalRepository(db)
    intent = await repo.get(intent_id, current_user.id)
    if intent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found.")
    if intent.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Approval is already {intent.status}.",
        )
    if intent.intent_type == "skill_change":
        # Before anything is recorded: who may decide on a skill, and whether a
        # regulatory one comes with its review checklist complete.
        from services import skills as skill_store

        try:
            await skill_store.check_decision(
                db, intent, current_user, approved=body.approved, checklist=body.checklist
            )
        except skill_store.SkillError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if intent.intent_type == "truth_audit":
        # Before anything is recorded: an audit list is approved with its
        # ticked changes, never by a bare "approve".
        from services import truth_proposals

        try:
            truth_proposals.check_audit_decision(
                intent, current_user, approved=body.approved, selections=body.selections
            )
        except truth_proposals.ProposalError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    intent = await repo.resolve(
        intent,
        approved=body.approved,
        resolved_by=current_user.id,
        rejection_reason=body.rejection_reason,
    )
    await db.commit()

    # ── Audit log the human decision ─────────────────────────────────────────────────────
    decision = "approved" if body.approved else "rejected"
    await audit.log(
        f"approval.{decision}",
        actor_id=current_user.id,
        entity_type="approval_intent",
        entity_id=intent_id,
        payload={
            "intent_type": intent.intent_type,
            "intent_title": intent.intent_title,
            "risk_level": intent.risk_level,
            "rejection_reason": body.rejection_reason,
        },
    )
    await db.commit()

    # ── Execute the approved action ─────────────────────────────────────────────────────
    execution_result: dict | None = None
    if intent.intent_type == "skill_change":
        # Either way: approving puts the version in use, rejecting records why,
        # and both answer everyone else who was asked.
        from services import skills as skill_store

        execution_result = await skill_store.decide(
            db,
            intent,
            current_user,
            approved=body.approved,
            note=body.rejection_reason or "",
            checklist=body.checklist,
        )
    elif intent.intent_type == "truth_proposal":
        # Approving writes the one change and raises the review of the result;
        # rejecting is remembered so the same suggestion is not raised again.
        from services import truth_proposals

        execution_result = await truth_proposals.decide(
            db, intent, current_user, approved=body.approved, note=body.rejection_reason or ""
        )
    elif intent.intent_type == "truth_audit":
        # The ticked changes are written, one write and one review per file;
        # the rest of the list is turned down and not raised again.
        from services import truth_proposals

        execution_result = await truth_proposals.decide_audit(
            db,
            intent,
            current_user,
            approved=body.approved,
            selections=body.selections,
            note=body.rejection_reason or "",
        )
    elif body.approved:
        execution_result = await _execute_approved_action(intent, db, current_user, audit)
    elif intent.intent_type == "send_email":
        # Rejected email: return the linked draft to an editable state instead of
        # leaving it stuck at "pending_approval" forever.
        await _set_linked_email_draft_status(
            db, (intent.intent_payload or {}).get("draft_id"), "draft"
        )
    elif intent.intent_type == "refresh_document":
        # Rejected refresh: keep the stored copy and re-baseline, so the next
        # Drive check does not raise the same approval again.
        doc_id_raw = (intent.intent_payload or {}).get("document_id")
        if doc_id_raw:
            from services.documents.sync import dismiss_document_update

            try:
                await dismiss_document_update(
                    db, uuid.UUID(str(doc_id_raw)), resolved_by=current_user.id
                )
            except LookupError:
                pass  # the document was deleted meanwhile; nothing to re-baseline
    elif intent.intent_type == "truth_edit_review":
        # Rejected company-truth edit: put the file back, or write the owner's
        # own wording when they gave it.
        from services import drive_edit

        try:
            execution_result = await drive_edit.settle_truth_review(
                db,
                current_user,
                intent,
                keep=False,
                reason=body.rejection_reason or "",
                corrected_text=body.corrected_text,
            )
        except Exception as exc:  # noqa: BLE001 — the decision stands; say what did not happen
            import logging

            logging.getLogger(__name__).exception(
                "Company truth review %s could not be carried out", intent_id
            )
            execution_result = {
                "status": "error",
                "detail": f"The change could not be undone ({exc}). Check the file in Google Drive.",
            }
    # Whatever surface resolved this (Approvals page, Email Drafts card, chat
    # card, or the bell itself), retire its notifications everywhere.
    await _sync_notifications_for_resolved_intents(db, current_user.id, [intent])
    out = ApprovalOut.model_validate(intent)
    out.execution_result = execution_result
    return out


@approvals_router.delete("/expired", response_model=dict)
async def clear_expired_approvals(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Delete all expired (and still 'pending') approval requests for the current user."""
    from datetime import datetime, timezone

    from models.db.approval import ApprovalIntent
    from models.db.enums import ApprovalStatus

    # Retire the bell notifications of the intents about to be deleted.
    expired = list((await db.execute(
        select(ApprovalIntent).where(
            ApprovalIntent.user_id == current_user.id,
            ApprovalIntent.status == ApprovalStatus.PENDING,
            ApprovalIntent.expires_at <= datetime.now(timezone.utc),
        )
    )).scalars())
    if expired:
        await _sync_notifications_for_resolved_intents(db, current_user.id, expired)

    repo = ApprovalRepository(db)
    count = await repo.delete_expired(current_user.id)
    await db.commit()
    return {"deleted": count}


# ── Notifications ─────────────────────────────────────────────────────────────

@notifications_router.get("", response_model=list[NotificationOut])
async def list_notifications(
    unread_only: bool = Query(False),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[NotificationOut]:
    repo = NotificationRepository(db)
    return await repo.list_for_user(current_user.id, unread_only=unread_only, limit=limit)


@notifications_router.post("/{notif_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_notification_read(
    notif_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    repo = NotificationRepository(db)
    await repo.mark_read(notif_id, current_user.id)
    await db.commit()


@notifications_router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
async def mark_all_notifications_read(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    repo = NotificationRepository(db)
    await repo.mark_all_read(current_user.id)
    await db.commit()
