"""What a voice conversation already knows when it starts.

"What's on my calendar?" by voice used to cost a model pass to ask for the
lookup and another to answer. Today's and tomorrow's calendar, the open tasks
and the last day's mail are read once when voice starts, kept a few minutes,
and given to each spoken turn, so the everyday question is answered in one pass.

The block says when it was read and that it is a snapshot; anything else, and
any "check again", still goes through the tools. A section that could not be
read is left out rather than shown as empty.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Past this it is not used at all.
TTL_SECONDS = 600
# Past this a spoken turn still uses it, and a fresh read starts behind it.
REFRESH_AFTER_SECONDS = 180
MAX_TASKS = 12
MAX_MAIL = 8

_cache: dict[uuid.UUID, tuple[float, str]] = {}
_refreshing: set[uuid.UUID] = set()
_background: set[asyncio.Task] = set()


def _local(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone() if parsed.tzinfo else parsed


def _clock(moment: datetime) -> str:
    return moment.strftime("%I:%M %p").lstrip("0")


def _calendar_lines(events: list[dict], today: date) -> list[str]:
    """One line per event that falls on today or tomorrow."""
    tomorrow = today + timedelta(days=1)
    lines = []
    for event in events:
        start, end = str(event.get("start") or ""), str(event.get("end") or "")
        title = str(event.get("title") or "(No title)")
        where = f", at {event['location']}" if event.get("location") else ""
        if len(start) == 10:  # an all-day event: a date, and the end date is the day after it
            try:
                first, last = date.fromisoformat(start), date.fromisoformat(end) - timedelta(days=1)
            except ValueError:
                continue
            for day in (today, tomorrow):
                if first <= day <= last:
                    lines.append(f"- {day.strftime('%a %b %d')}, all day: {title}{where}")
            continue
        begins = _local(start)
        if begins is None or begins.date() not in (today, tomorrow):
            continue
        ends = _local(end)
        span = _clock(begins) + (f" to {_clock(ends)}" if ends else "")
        lines.append(f"- {begins.strftime('%a %b %d')}, {span}: {title}{where}")
    return lines


def _mail_lines(messages: list[dict]) -> list[str]:
    lines = []
    for m in messages[:MAX_MAIL]:
        try:
            received = parsedate_to_datetime(str(m.get("date") or "")).astimezone()
            when = received.strftime("%a ") + _clock(received)
        except (TypeError, ValueError):
            when = str(m.get("date") or "")[:25]
        snippet = " ".join(str(m.get("snippet") or "").split())[:140]
        lines.append(
            f"- {when}, from {str(m.get('from') or '')[:70]}: \"{str(m.get('subject') or '')[:110]}\""
            + (f" — {snippet}" if snippet else "")
            + f" (id {m.get('id')})"
        )
    return lines


async def _task_lines(db: AsyncSession, user_id: uuid.UUID) -> list[str]:
    from models.db.enums import TaskStatus
    from models.db.task import Project, Task

    archived = select(Project.id).where(Project.is_archived == True)  # noqa: E712
    rows = (
        await db.execute(
            select(Task)
            .where(
                (Task.created_by == user_id) | (Task.assignee_id == user_id),
                (Task.project_id.is_(None)) | (Task.project_id.not_in(archived)),
                Task.status.not_in([TaskStatus.DONE.value, TaskStatus.CANCELLED.value]),
            )
            .order_by(Task.due_date.asc().nullslast(), Task.created_at.desc())
            .limit(MAX_TASKS + 1)
        )
    ).scalars().all()
    now = datetime.now(timezone.utc)
    lines = []
    for task in rows[:MAX_TASKS]:
        status = getattr(task.status, "value", task.status)
        priority = getattr(task.priority, "value", task.priority)
        due = ""
        if task.due_date:
            due = f", due {task.due_date.date()}" + (" [OVERDUE]" if task.due_date < now else "")
        lines.append(f"- [{status}][{priority}] {task.title}{due}")
    if len(rows) > MAX_TASKS:
        lines.append("- (more; use get_tasks for the full list)")
    return lines


async def build(db: AsyncSession, user_id: uuid.UUID) -> str:
    """Read the three things now and return the prompt block ("" if nothing could be read)."""
    from services.google_service import calendar_events, get_credentials, gmail_search

    try:
        google = get_credentials() is not None
    except Exception:  # noqa: BLE001
        google = False

    async def calendar() -> list[dict] | None:
        return await asyncio.to_thread(calendar_events, 0, 2) if google else None

    async def mail() -> list[dict] | None:
        return await asyncio.to_thread(gmail_search, "in:inbox newer_than:1d", MAX_MAIL) if google else None

    events, messages, tasks = await asyncio.gather(
        calendar(), mail(), _task_lines(db, user_id), return_exceptions=True
    )
    for name, got in (("calendar", events), ("mail", messages), ("tasks", tasks)):
        if isinstance(got, BaseException):
            logger.warning("Voice day context: could not read %s: %s", name, got)

    now = datetime.now().astimezone()
    sections: list[str] = []
    if isinstance(events, list):
        lines = _calendar_lines(events, now.date())
        sections.append("Calendar, today and tomorrow:\n" + ("\n".join(lines) if lines else "- nothing on the calendar"))
    if isinstance(tasks, list):
        sections.append(
            "Open tasks, soonest due first (shared projects may hold more):\n"
            + ("\n".join(tasks) if tasks else "- no open tasks")
        )
    if isinstance(messages, list):
        lines = _mail_lines(messages)
        sections.append("Mail received in the last day, newest first:\n" + ("\n".join(lines) if lines else "- none"))
    if not sections:
        return ""
    return (
        f"\n\n# RIGHT NOW (read at {_clock(now)} on {now.strftime('%A, %B %d, %Y')})\n"
        "The user's own calendar, tasks and mail, read a moment ago so you can answer "
        "everyday questions without a lookup. It is a snapshot of what is listed and "
        "nothing more: for other dates, for anything not listed, to read a message in "
        "full, or when the user asks you to check again, use the tools.\n\n"
        + "\n\n".join(sections)
        + "\n"
    )


async def refresh(user_id: uuid.UUID) -> str:
    """Read again and keep the result; returns the block. Never raises."""
    from database import AsyncSessionLocal
    from services import google_user_creds

    if user_id in _refreshing:
        return cached(user_id)
    _refreshing.add(user_id)
    # A hub reads Google as the person asking; a desktop ignores this.
    token = google_user_creds.bind_user(user_id)
    try:
        async with AsyncSessionLocal() as db:
            block = await build(db, user_id)
        _cache[user_id] = (time.monotonic(), block)
        return block
    except Exception:  # noqa: BLE001 — context is a convenience; the tools still work without it
        logger.exception("Voice day context refresh failed")
        return ""
    finally:
        google_user_creds.reset_user(token)
        _refreshing.discard(user_id)


def cached(user_id: uuid.UUID) -> str:
    """The block, if it was read recently enough to be used."""
    held = _cache.get(user_id)
    if held is None or time.monotonic() - held[0] > TTL_SECONDS:
        return ""
    return held[1]


def refresh_soon(user_id: uuid.UUID) -> None:
    """Start a fresh read behind the current turn when the held one is getting old."""
    held = _cache.get(user_id)
    if held is not None and time.monotonic() - held[0] <= REFRESH_AFTER_SECONDS:
        return
    if user_id in _refreshing:
        return
    task = asyncio.create_task(refresh(user_id))
    _background.add(task)
    task.add_done_callback(_background.discard)


def forget(user_id: uuid.UUID) -> None:
    """Something was changed by voice: what is held may no longer be true."""
    _cache.pop(user_id, None)
