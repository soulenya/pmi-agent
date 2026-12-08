"""Learned skills — the company's one store of written-down procedures.

Runs where the store lives: on the hub, or on an install whose brand has no
hub. A desktop's assistant comes through ``/index``, ``/use`` and ``/save`` as
the signed-in person; its Skills page comes through the rest by way of the hub
proxy. Anyone signed in may read; only the brand's administrator edits, rolls
back or retires, and approval of a proposed version goes through the
approvals queue, not through here.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from dependencies import get_current_user
from models.db.user import User
from services import skill_scope
from services import skills as svc

router = APIRouter(prefix="/skills", tags=["skills"])


class SkillSave(BaseModel):
    title: str = Field(min_length=1, max_length=svc.MAX_TITLE_CHARS)
    description: str = Field(min_length=1, max_length=svc.MAX_DESCRIPTION_CHARS)
    body: str = Field(min_length=1, max_length=svc.MAX_BODY_CHARS)
    slug: str = Field(default="", max_length=120)
    tools: list[str] = Field(default_factory=list, max_length=80)
    brain_refs: list[str] = Field(default_factory=list, max_length=30)
    reason: str = Field(default="", max_length=2000)
    evidence: str = Field(default="", max_length=4000)
    agent: str = Field(default="", max_length=50)
    conversation_id: str | None = Field(default=None, max_length=64)


class SkillEdit(BaseModel):
    title: str = Field(min_length=1, max_length=svc.MAX_TITLE_CHARS)
    description: str = Field(min_length=1, max_length=svc.MAX_DESCRIPTION_CHARS)
    body: str = Field(min_length=1, max_length=svc.MAX_BODY_CHARS)
    tools: list[str] = Field(default_factory=list, max_length=80)
    brain_refs: list[str] = Field(default_factory=list, max_length=30)
    reason: str = Field(min_length=1, max_length=2000)


class SkillUse(BaseModel):
    slug: str = Field(min_length=1, max_length=120)


class Rollback(BaseModel):
    version_no: int = Field(ge=1)
    reason: str = Field(default="", max_length=2000)


class Retire(BaseModel):
    reason: str = Field(default="", max_length=2000)


def _here() -> None:
    if not svc.enabled() or not svc.stored_here():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Skills are not kept here.")


def _refused(exc: svc.SkillError) -> HTTPException:
    code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if isinstance(exc, svc.SkillUnavailable)
        else status.HTTP_400_BAD_REQUEST
    )
    return HTTPException(status_code=code, detail=str(exc))


@router.get("/index")
async def skill_index(
    _user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    _here()
    return await svc.index(db)


@router.post("/use")
async def use_skill(
    body: SkillUse, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    _here()
    try:
        out = await svc.use(db, user, body.slug)
    except svc.SkillError as exc:
        raise _refused(exc) from exc
    await db.commit()
    return out


@router.post("/save")
async def save_skill(
    body: SkillSave, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    """The assistant writing a skill down for this person. Never by hand."""
    _here()
    try:
        out = await svc.save(db, user, **body.model_dump())
    except svc.SkillError as exc:
        raise _refused(exc) from exc
    await db.commit()
    return out


@router.get("/meta")
async def skill_meta(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    """What the Skills page needs to know about this person and the rules."""
    _here()
    return {
        "can_manage": svc.is_owner(user),
        "quality_reviewer": svc.is_owner(user) or user.id in await svc.reviewer_ids(db),
        "scopes": list(skill_scope._RANK),
        "checklist": [{"key": k, "label": label} for k, label in skill_scope.REVIEW_CHECKLIST],
    }


@router.get("")
async def list_skills(
    status_filter: str | None = Query(None, alias="status", pattern="^(draft|approved|retired)$"),
    q: str | None = Query(None, max_length=200),
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    _here()
    return await svc.list_all(db, status=status_filter, query=q)


@router.get("/{skill_id}")
async def skill_detail(
    skill_id: uuid.UUID, _user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    _here()
    try:
        return await svc.detail(db, skill_id)
    except svc.SkillError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/{skill_id}")
async def edit_skill(
    skill_id: uuid.UUID,
    body: SkillEdit,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The administrator rewriting a skill by hand: a new version, never an overwrite."""
    _here()
    from models.db.skill import Skill

    skill = await db.get(Skill, skill_id)
    if skill is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="That skill does not exist.")
    try:
        await svc.save(db, user, slug=skill.slug, by_hand=True, **body.model_dump())
        out = await svc.detail(db, skill_id)
    except svc.SkillError as exc:
        raise _refused(exc) from exc
    await db.commit()
    return out


@router.post("/{skill_id}/rollback")
async def rollback_skill(
    skill_id: uuid.UUID,
    body: Rollback,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _here()
    try:
        out = await svc.rollback(db, user, skill_id, body.version_no, body.reason)
    except svc.SkillError as exc:
        raise _refused(exc) from exc
    await db.commit()
    return out


@router.post("/{skill_id}/retire")
async def retire_skill(
    skill_id: uuid.UUID,
    body: Retire,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    _here()
    try:
        out = await svc.retire(db, user, skill_id, body.reason)
    except svc.SkillError as exc:
        raise _refused(exc) from exc
    await db.commit()
    return out
