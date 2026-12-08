"""Learned skills: procedures the assistant wrote down, and who let it use them.

A skill is company-wide. Its text lives in ``skill_versions`` and is never
edited: a change is a new version, and the skill points at the one in use.
That, with the audit log, is the document-control record: what changed, who
or what wrote it, when, why, from what evidence, and who approved it.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from models.db.base import Base

# Narrowest first. A version's scope is worked out from what it does, never chosen.
SCOPES = ("routine", "consequential", "regulatory")
SKILL_STATUSES = ("draft", "approved", "retired")
# pending: waiting for a person. active: the one in use. superseded: was in use.
VERSION_STATES = ("pending", "active", "superseded", "rejected")


class Skill(Base):
    __tablename__ = "skills"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    # When to use it: one or two lines, shown to the assistant in its index.
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scope: Mapped[str] = mapped_column(String(20), nullable=False, default="routine")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", index=True)
    active_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    # Origin: which agent, in which conversation, for whom.
    origin_agent: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    origin_conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    use_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Why it was taken out of use: the administrator's reason, or that nobody used it.
    retire_note: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class SkillVersion(Base):
    """One wording of a skill. Only ``state`` and the decision fields ever change."""

    __tablename__ = "skill_versions"
    __table_args__ = (UniqueConstraint("skill_id", "version_no", name="uq_skill_version_no"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    skill_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("skills.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # Every tool the procedure may call. The scope is worked out from these.
    allowed_tools: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # Company-brain subjects it looks up when it runs, in place of copied facts.
    brain_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    scope: Mapped[str] = mapped_column(String(20), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)

    change_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # "agent" (the assistant, acting for author_id) or "user" (author_id, by hand).
    author_kind: Mapped[str] = mapped_column(String(10), nullable=False, default="agent")
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    origin_agent: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    origin_conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class QualityReviewer(Base):
    """A person, besides the administrator, who may sign a regulatory skill into use.

    Its own table, not a column on ``users``: signing in must not depend on
    this migration having run, and who designated whom, and when, is kept.
    """

    __tablename__ = "quality_reviewers"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    designated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    designated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SkillReview(Base):
    """A reviewer's signed checklist for one version of a regulatory skill."""

    __tablename__ = "skill_reviews"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    skill_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("skill_versions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # {item key: true/false}, as the reviewer ticked it.
    checklist: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    decision: Mapped[str] = mapped_column(String(20), nullable=False)  # approved | rejected
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    signed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
