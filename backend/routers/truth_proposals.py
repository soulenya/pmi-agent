"""Suggested changes to company truth, from a desktop's assistant to the hub.

One route: the assistant raising a suggestion for the signed-in person. The
administrator's decision goes through the approvals queue, not through here.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from dependencies import get_current_user
from models.db.user import User
from services import truth_proposals as svc

router = APIRouter(prefix="/truth-proposals", tags=["company truth"])


class ProposalIn(BaseModel):
    section_file_id: str = Field(min_length=1, max_length=255)
    section_name: str = Field(default="", max_length=500)
    current_text: str = Field(default="", max_length=svc.MAX_TEXT_CHARS)
    proposed_text: str = Field(min_length=1, max_length=svc.MAX_TEXT_CHARS)
    reason: str = Field(min_length=1, max_length=2000)
    evidence: list[dict[str, Any]] = Field(min_length=1, max_length=svc.MAX_EVIDENCE)
    agent: str = Field(default="", max_length=50)
    conversation_id: str | None = Field(default=None, max_length=64)


@router.post("")
async def propose(
    body: ProposalIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    if not svc.enabled() or not svc.stored_here():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Suggestions are not kept here.")
    try:
        out = await svc.propose(db, user, **body.model_dump())
    except svc.ProposalUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except svc.ProposalError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await db.commit()
    return out
