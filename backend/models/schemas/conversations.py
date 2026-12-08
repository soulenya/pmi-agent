"""Pydantic schemas for conversations, messages, approvals, and notifications."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from models.db.enums import ApprovalStatus, IntentType, RiskLevel


# ── Conversation ──────────────────────────────────────────────────────────────

ConversationKind = Literal["general", "project", "room", "voice", "routine", "ask"]


class ConversationCreate(BaseModel):
    title: str | None = Field(None, max_length=500)
    agent_type: str | None = None
    project_id: uuid.UUID | None = None
    kind: ConversationKind = "general"


class ConversationOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    title: str | None
    agent_type: str | None
    is_pinned: bool
    is_archived: bool
    hub_mirror: bool = False
    project_id: uuid.UUID | None = None
    kind: str = "general"
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ConversationUpdate(BaseModel):
    title: str | None = Field(None, max_length=500)
    is_pinned: bool | None = None
    is_archived: bool | None = None


# ── Conversation attachments (reference files) ────────────────────────────────

class ChatAttachmentOut(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    file_name: str
    mime_type: str | None
    file_size_bytes: int | None
    char_count: int
    created_at: datetime

    model_config = {"from_attributes": True}



# ── Message ───────────────────────────────────────────────────────────────────

class MessageOut(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    role: str
    content: str
    agent_type: str | None
    model_name: str | None
    cited_chunk_ids: list[str]
    tool_calls: list[Any] | None
    tool_results: list[Any] | None
    created_at: datetime

    model_config = {"from_attributes": True}


class MessageAppend(BaseModel):
    """One message a desktop has already stored, offered to the hub.

    The id comes from the caller so that a copy and its original share one
    identity: that is what lets a retried push be recognised rather than
    duplicated, and what lets a desktop tell its own messages apart from a
    colleague's when it reads the conversation back.
    """

    id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    agent_type: str | None = None
    model_name: str | None = None
    created_at: datetime | None = None


class ConversationImport(BaseModel):
    """A whole conversation a desktop began, offered to the hub under its own id.

    Idempotent: a conversation the hub already has gains only the messages it
    lacks. What makes a chat continuable from any device is that both copies
    share ids, so neither side can duplicate the other.
    """

    id: uuid.UUID
    title: str | None = Field(None, max_length=500)
    agent_type: str | None = None
    kind: ConversationKind = "general"
    project_id: uuid.UUID | None = None
    created_at: datetime | None = None
    # Last activity where it came from, so the hub lists it in the same order.
    updated_at: datetime | None = None
    messages: list[MessageAppend] = Field(default_factory=list, max_length=500)


# ── Approvals ─────────────────────────────────────────────────────────────────

class ApprovalOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    intent_type: str
    intent_title: str
    intent_description: str | None
    intent_payload: dict[str, Any]
    risk_level: str
    status: str
    expires_at: datetime | None
    resolved_at: datetime | None
    rejection_reason: str | None
    created_at: datetime
    # Populated on approval execution — not stored in DB, set by resolve endpoint
    execution_result: dict[str, Any] | None = None

    model_config = {"from_attributes": True}


class AuditSelection(BaseModel):
    """One line of a company-truth audit list, as the administrator left it."""

    proposal_id: str = Field(max_length=64)
    selected: bool = False
    # The wording to write. Left out, the suggested wording is used.
    text: str | None = Field(None, max_length=4_000)


class ResolveApprovalRequest(BaseModel):
    approved: bool
    rejection_reason: str | None = Field(None, max_length=1000)
    # Rejecting a company-truth edit: the text its owner wants the file to hold
    # instead. Left out, the file goes back to what it held before the edit.
    corrected_text: str | None = Field(None, max_length=40_000)
    # Approving a regulatory skill: the review checklist as the reviewer ticked it.
    checklist: dict[str, bool] | None = None
    # Approving a company-truth audit: which changes to make, and their wording.
    selections: list[AuditSelection] | None = Field(None, max_length=60)


class EditApprovalRequest(BaseModel):
    """Edit an editable field of a pending email approval before it is sent."""

    to: str | None = None
    cc: str | None = None
    subject: str | None = None
    body: str | None = None


# ── Notifications ─────────────────────────────────────────────────────────────

class NotificationOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    type: str
    title: str
    message: str | None
    entity_type: str | None
    entity_id: uuid.UUID | None
    payload: dict[str, Any] | None = None
    is_read: bool
    created_at: datetime

    model_config = {"from_attributes": True}


# ── WebSocket message envelope ────────────────────────────────────────────────

class WSIncoming(BaseModel):
    """Client → server WebSocket message."""
    type: str = "human"  # "human" | "ping"
    content: str = ""
    # True when the user is speaking (voice session / voice chat mode) — the
    # agent keeps replies short and conversational for text-to-speech.
    voice: bool = False
    # True when the client is a phone-sized screen — short, scannable replies,
    # no tables. Voice wins when both are set.
    phone: bool = False


class WSToken(BaseModel):
    """Server → client: one streaming token chunk."""
    type: str = "token"
    content: str
    conversation_id: str


class WSToolStatus(BaseModel):
    """Server → client: tool call status update."""
    type: str = "tool_status"
    tool_name: str
    status: str  # "running" | "done"
    label: str
    conversation_id: str


class WSDone(BaseModel):
    """Server → client: stream finished."""
    type: str = "done"
    conversation_id: str
    message_id: str
    cited_chunk_ids: list[str] = Field(default_factory=list)
    # True when the turn ended because the user asked it to stop.
    stopped: bool = False


class WSError(BaseModel):
    """Server → client: error during generation."""
    type: str = "error"
    detail: str
