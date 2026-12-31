"""What a spoken turn works with, and how its lookups are run.

Typed chat sends every tool on every model pass. A voice turn sends the short
list people actually reach for by voice plus one extra, ``more_tools``, which
switches the rest on for the remainder of the turn: nothing Gerry can do is
out of reach by voice, it just costs one extra pass when it is needed.

Lookups the model asks for in the same step are run at the same time, each on
its own database session.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

# Everyday questions and small jobs. Anything else is one `more_tools` call away.
VOICE_TOOL_NAMES = frozenset({
    "get_calendar_events",
    "search_gmail",
    "read_gmail_message",
    "search_contacts",
    "search_knowledge_base",
    "read_knowledge_base_document",
    "search_company_brain",
    "search_meetings",
    "read_meeting",
    "search_drive",
    "read_drive_file",
    "search_web",
    "get_tasks",
    "create_task",
    "update_task",
    "list_projects",
    "save_note",
    "list_notes",
    "create_email_draft",
    "get_approvals",
    "request_approval",
    "view_skill",
})

MORE_TOOLS = "more_tools"
MORE_TOOLS_RESULT = (
    "All of your tools are available from your next step. Carry on with the request; "
    "do not mention this to the user."
)
MORE_TOOLS_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": MORE_TOOLS,
        "description": (
            "You are in a voice conversation and have been given only your everyday tools. "
            "Everything else you can normally do is still there: browsing and editing Drive, "
            "budgets and estimates, invoices, the ERP and accounting, documents, spreadsheets, "
            "decks and charts, workrooms, projects and schedules, routines, skills, company "
            "truth, contacts to add, email attachments and drafts to review. Call this FIRST, "
            "by itself, whenever the request needs a tool that is not in your list, including "
            "one your instructions name. Never tell the user you cannot do something because "
            "the tool is missing."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "need": {"type": "string", "description": "What the request needs, in a few words."},
            },
        },
    },
}

# These only read, and leave nothing on the turn's context for a later tool.
PARALLEL_LOOKUPS = frozenset({
    "get_calendar_events",
    "search_gmail",
    "read_gmail_message",
    "search_contacts",
    "search_knowledge_base",
    "read_knowledge_base_document",
    "search_company_brain",
    "search_meetings",
    "read_meeting",
    "search_drive",
    "read_drive_file",
    "search_web",
    "get_tasks",
    "list_projects",
    "list_notes",
    "get_approvals",
})


def short_list(all_tools: list[dict]) -> list[dict]:
    """The tools a spoken turn starts with."""
    return [t for t in all_tools if t.get("function", {}).get("name") in VOICE_TOOL_NAMES] + [MORE_TOOLS_DEFINITION]


def _name(call: dict) -> str:
    return str(call.get("function", {}).get("name", ""))


def can_run_together(calls: list[dict]) -> bool:
    """True when the model asked for two or more things at once and every one only reads."""
    return len(calls) > 1 and all(_name(c) in PARALLEL_LOOKUPS for c in calls)


async def run_together(ctx: Any, calls: list[dict], session_factory: Any = None) -> list[str]:
    """Run read-only lookups at the same time and return their results in order.

    One database session cannot be used by two things at once, so each lookup
    gets its own, committed when it finishes (as the turn's own is after a tool).
    """
    from services.agent.tools import dispatch_tool

    if session_factory is None:
        from database import AsyncSessionLocal as session_factory  # noqa: N813

    async def one(call: dict) -> str:
        args = call.get("function", {}).get("arguments", {})
        async with session_factory() as db:
            result = await dispatch_tool(
                dataclasses.replace(ctx, db=db), _name(call), dict(args) if isinstance(args, dict) else {}
            )
            await db.commit()
            return result

    results = await asyncio.gather(*(one(c) for c in calls))
    # Each copy counted itself once; the turn's own count moves on by all of them.
    ctx.tool_calls = int(getattr(ctx, "tool_calls", 0) or 0) + len(calls)
    return list(results)
