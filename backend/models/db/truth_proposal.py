"""A suggested change to company truth, with its evidence and what became of it.

Raised by the assistant when something it read contradicts company truth; only
the administrator decides. A suggestion that was turned down keeps its row, so
the same one is not raised again.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from models.db.base import Base

# pending: waiting for the administrator. applied: written to Drive.
# rejected: turned down. failed: approved, but the file no longer matched.
PROPOSAL_STATUSES = ("pending", "applied", "rejected", "failed")


class TruthProposal(Base):
    __tablename__ = "truth_proposals"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    section_file_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    section_name: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    # "" when the suggestion adds a line and replaces nothing.
    current_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    proposed_text: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # [{"source": str, "ref": str, "quote": str}]
    evidence: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # Same file, same wording out, same wording in: the same suggestion.
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)

    proposed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    origin_agent: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    origin_conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
