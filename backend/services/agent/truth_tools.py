"""Agent tools for company truth that may be out of date.

The assistant never writes company truth. When something it read disagrees
with it, ``propose_truth_change`` sends the administrator the entry, the
suggested wording, the reason and the evidence, as an approval. Until they
decide, company truth stays in force.

An audit is the same in bulk, when the administrator asks for one:
``audit_company_truth`` hands over every section as it reads now with the way
to check it (the company's own records, never the web), and
``submit_truth_audit`` sends the recommended changes as one list for the
administrator to tick, correct and approve.
"""

from __future__ import annotations

import json
from typing import Any

from services import company_context
from services import truth_proposals as svc

# Refused while an audit is under way: it checks against the company's own records.
WEB_TOOLS = frozenset({"search_web", "fetch_page"})
WEB_REFUSAL = (
    "Refused: an audit of company truth checks it against the company's own records only "
    "(the Knowledge Base, Gmail, Drive, meetings, the company brain, the ERP), not the web. "
    "Nothing was fetched. If only the web could confirm an entry, say so in your answer."
)

# (tools, what they read): only those this brand ships are named in the protocol.
_AUDIT_SOURCES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("search_knowledge_base", "read_knowledge_base_document"), "the Knowledge Base"),
    (("search_gmail", "read_gmail_message"), "Gmail"),
    (("search_drive_content", "read_drive_file"), "Google Drive (the restricted-folder rules still apply)"),
    (("search_meetings", "read_meeting"), "meeting notes"),
    (("search_company_brain",), "the company brain"),
    (("compile_company_timeline",), "the company's own dated records"),
    (("read_odoo",), "the ERP"),
    (("list_budgets", "read_budget"), "budgets"),
    (("get_calendar_events",), "the calendar"),
    (("list_notes",), "the user's own notes"),
)


async def execute_propose_truth_change(ctx: Any, args: dict[str, Any]) -> str:
    current_text = str(args.get("current_text") or "").strip("\n")
    try:
        file_id, name = await svc.resolve_section(ctx.db, str(args.get("section") or ""))
        if current_text and not await svc._in_truth(ctx.db, current_text):
            raise svc.ProposalError(
                "That wording is not in company truth. Quote the entry exactly as the COMPANY "
                "CONTEXT block has it, or leave current_text empty to suggest a new line."
            )
        out = await svc.propose_for(
            ctx.db,
            ctx.user_id,
            section_file_id=file_id,
            section_name=name,
            current_text=current_text,
            proposed_text=str(args.get("proposed_text") or args.get("input") or ""),
            reason=str(args.get("reason") or ""),
            evidence=args.get("evidence"),
            agent=str(getattr(ctx, "agent_name", "") or ""),
            conversation_id=str(ctx.conversation_id),
        )
    except svc.ProposalError as exc:
        return f"Error: {exc}"

    status = out.get("status")
    stands = (
        " Company truth is unchanged and stays in force: answer from it, and say in your "
        "answer which source disagrees."
    )
    if status == "raised":
        asked = int(out.get("approvers") or 0)
        who = (
            "The administrator has been asked"
            if asked
            else "It is recorded, but the administrator has no account on the hub yet to be asked"
        )
        return f'Suggestion sent for "{name}". {who}.{stands} Tell the user a change has been suggested.'
    if status == "already_waiting":
        return f"The same change is already waiting for the administrator. It was not raised again.{stands}"
    if status == "rejected_before":
        why = f" Their reason: {out.get('note')}" if out.get("note") else ""
        return (
            f"The administrator turned this same change down on {out.get('when') or 'an earlier date'}."
            f"{why} It was not raised again. Company truth stands; do not press the point."
        )
    if status == "already_applied":
        return "This change was already approved and made. Company truth may not have refreshed here yet."
    return f"The suggestion was not confirmed (status: {status or 'unknown'}).{stands}"


# ── Audit ────────────────────────────────────────────────────────────────────


async def _is_owner(ctx: Any) -> bool:
    from models.db.user import User

    user = await ctx.db.get(User, ctx.user_id)
    return user is not None and company_context.may_change_company_truth(user)


def _not_the_owner() -> str:
    owner = company_context.truth_owner_email() or "the administrator"
    return (
        f"Only {owner} can have company truth audited. Nothing was started. If a particular "
        "entry looks wrong or out of date, flag that one with propose_truth_change and its "
        f"evidence, or suggest the user asks {owner} for an audit."
    )


async def _sections_now(db: Any) -> list[dict[str, str]]:
    """Company truth file by file, as this install has it: ``{file_id, name, title, text}``."""
    composed = (await company_context._read_setting(db, company_context.KEY_MD, "")).strip()
    manifest = [
        s
        for s in await company_context.get_sections_manifest(db)
        if isinstance(s, dict) and s.get("file_id") and not s.get("skipped")
    ]
    if not manifest:
        root = await company_context.get_drive_file_id(db)
        if not composed or not root:
            return []
        return [{"file_id": root, "name": "Company context", "title": "Company context", "text": composed}]
    # The copy is the sections joined under "## <title>" headings, in this order.
    marks: list[tuple[int, int, dict]] = []
    position = 0
    for s in manifest:
        heading = f"## {company_context._section_title(str(s.get('name') or ''))}\n"
        at = composed.find(heading, position)
        if at < 0:
            continue
        marks.append((at, at + len(heading), s))
        position = at + len(heading)
    out: list[dict[str, str]] = []
    for n, (_start, body, s) in enumerate(marks):
        end = marks[n + 1][0] if n + 1 < len(marks) else len(composed)
        name = str(s.get("name") or "")
        out.append(
            {
                "file_id": str(s["file_id"]),
                "name": name,
                "title": company_context._section_title(name),
                "text": composed[body:end].strip(),
            }
        )
    return out


def _protocol(sections: int) -> str:
    from services.agent.tools import TOOL_EXECUTORS, erp_tool_name

    sources = [
        f"   - {what}: {', '.join(erp_tool_name(t) for t in tools)}"
        for tools, what in _AUDIT_SOURCES
        if erp_tool_name(tools[0]) in TOOL_EXECUTORS
    ]
    return "\n".join(
        [
            "AUDIT PROTOCOL (follow it in order):",
            f"1. Go through {'the section' if sections == 1 else 'every section'} above entry by "
            "entry: every name, title, date, figure, status and statement of fact.",
            "2. Check each against the company's current records, using those of these you have:",
            *sources,
            "   Do NOT use the web: search_web and fetch_page are refused during an audit, and "
            "evidence from the web is not accepted.",
            "3. Recommend a change only where a record you actually read says something "
            "different or newer. Copy its words exactly as the quote. Prefer the newest dated "
            "record. Where two of the company's own records disagree with each other, do not "
            "pick one: list it as a question in your answer. An entry you could not check is "
            "not a change: list it as not checked.",
            "4. Company truth stays in force throughout. Do not edit any file.",
            "5. You have a limited number of steps in one answer, and what you read is not "
            "kept for your next answer. So spend a few well-aimed searches on each section "
            "rather than many on one, and do not plan to finish in a later message. If you are "
            "running long, stop checking, submit what you have found so far, and tell the "
            "user exactly which sections you did not get to so they can ask for those next.",
            "6. When you have been through everything, call submit_truth_audit ONCE with every "
            "recommended change: the section, current_text copied exactly from above (the one "
            "entry or line, not the whole section; empty to add a line), proposed_text, a "
            "one-sentence reason, and the evidence. Also pass what you checked.",
            "7. Then tell the user, section by section: what you recommend, what agreed with "
            "the records, what you could not check, and any questions. Say the list is waiting "
            "under Approvals, where they tick the changes to make and can correct the wording "
            "of each before approving. If nothing needs changing, do not call "
            "submit_truth_audit: say what you checked and that company truth agrees with it.",
        ]
    )


async def execute_audit_company_truth(ctx: Any, args: dict[str, Any]) -> str:
    if not await _is_owner(ctx):
        return _not_the_owner()
    # Audit what is in Drive now, not what this computer last read.
    refreshed = await company_context.sync_company_context_from_drive(ctx.db)
    sections = await _sections_now(ctx.db)
    if not sections:
        return (
            "Error: company truth is not set up on this computer, or has never been read from "
            "Google Drive here. Refresh it in Settings → Company and try again."
        )
    wanted = " ".join(str(args.get("section") or args.get("input") or "").split()).lower()
    if wanted and wanted not in ("all", "everything"):
        one = [s for s in sections if wanted in (s["title"].lower(), s["name"].lower()) or wanted in s["name"].lower()]
        if len(one) != 1:
            return (
                "Error: name one section to audit, or leave 'section' out to audit them all. "
                "The sections are: " + ", ".join(s["title"] for s in sections) + "."
            )
        sections = one
    ctx.truth_audit = True
    # A built-in procedure: the "write this job down" reminder does not apply.
    ctx.skill_touched = True

    if refreshed:
        freshness = "as it reads in Google Drive now"
    else:
        synced = await company_context._read_setting(ctx.db, company_context.KEY_SYNCED_AT, "")
        freshness = (
            "from this computer's copy"
            + (f", last read from Drive {synced[:16].replace('T', ' ')} UTC" if synced else "")
            + ". It could NOT be refreshed from Drive just now, so tell the user the audit is "
            "against that copy"
        )
    lines = [f"COMPANY TRUTH, {len(sections)} section(s), {freshness}.", ""]
    for s in sections:
        lines += [f'===== SECTION "{s["title"]}" (file: {s["name"]}) =====', s["text"], ""]
    lines.append(_protocol(len(sections)))
    return "\n".join(lines)


async def execute_submit_truth_audit(ctx: Any, args: dict[str, Any]) -> str:
    if not await _is_owner(ctx):
        return _not_the_owner()
    changes = args.get("changes")
    if isinstance(changes, str):
        try:
            changes = json.loads(changes)
        except ValueError:
            changes = None
    if not isinstance(changes, list) or not changes:
        return (
            "Error: pass the recommended changes as a list in 'changes'. If the audit found "
            "nothing to change, do not call this: tell the user what you checked and that "
            "company truth agrees with it."
        )

    items: list[dict[str, Any]] = []
    positions: list[int] = []  # each sent item's number in the list as the assistant gave it
    skipped: list[dict[str, Any]] = []
    for number, raw in enumerate(changes, start=1):
        change = raw if isinstance(raw, dict) else {}
        try:
            file_id, name = await svc.resolve_section(ctx.db, str(change.get("section") or ""))
        except svc.ProposalError as exc:
            skipped.append({"item": number, "why": str(exc)})
            continue
        positions.append(number)
        items.append(
            {
                "section_file_id": file_id,
                "section_name": name,
                "current_text": str(change.get("current_text") or ""),
                "proposed_text": str(change.get("proposed_text") or ""),
                "reason": str(change.get("reason") or ""),
                "evidence": change.get("evidence"),
            }
        )

    out: dict[str, Any] = {"status": "nothing_new", "accepted": 0, "skipped": []}
    if items:
        raw_checked = args.get("checked")
        checked = [raw_checked] if isinstance(raw_checked, str) else raw_checked
        try:
            out = await svc.submit_audit_for(
                ctx.db,
                ctx.user_id,
                items=items,
                summary=str(args.get("summary") or ""),
                checked=[str(c) for c in checked] if isinstance(checked, list) else [],
                agent=str(getattr(ctx, "agent_name", "") or ""),
                conversation_id=str(ctx.conversation_id),
            )
        except svc.ProposalError as exc:
            return f"Error: {exc}"
    for entry in out.get("skipped") or []:
        sent_as = int(entry.get("item") or 0)
        number = positions[sent_as - 1] if 0 < sent_as <= len(positions) else sent_as
        skipped.append({"item": number, "why": str(entry.get("why") or "")})
    skipped.sort(key=lambda e: e["item"])
    left_out = (
        f"\nNot included ({len(skipped)}):\n" + "\n".join(f"- change {e['item']}: {e['why']}" for e in skipped)
        if skipped
        else ""
    )

    if out.get("status") != "raised":
        return (
            f"Nothing was sent: none of the {len(changes)} change(s) could be put on a list."
            f"{left_out}\nCompany truth is unchanged. Tell the user what you found and why it "
            "was not listed; correct what can be corrected and submit once more."
        )
    files = ", ".join(f"{f.get('name')} ({f.get('changes')})" for f in out.get("files") or [])
    count = int(out.get("accepted") or 0)
    asked = (
        ""
        if int(out.get("approvers") or 0)
        else " The administrator has no account on the hub yet, so nobody has been notified."
    )
    return (
        f"Audit list sent: {count} recommended change{'s' if count != 1 else ''}, by file: {files}. "
        "It is waiting under Approvals, where the user ticks the changes to make and can correct "
        f"the wording of each before approving.{asked} Nothing in company truth has changed."
        f"{left_out}\nNow give the user your section-by-section summary."
    )


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "propose_truth_change",
            "description": (
                "Tell the administrator that an entry in company truth (the COMPANY CONTEXT "
                "block) may be wrong or out of date, and suggest the exact change. Use it "
                "whenever a newer email, a revised Drive file, a meeting, a web source or a "
                "company-brain note contradicts company truth. You never change company truth "
                "yourself: this raises an approval showing the current wording, your suggested "
                "wording, the reason and the evidence. Until the administrator decides, company "
                "truth stays in force: keep answering from it and say which source disagrees. "
                "One entry per call."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "section": {
                        "type": "string",
                        "description": "The company-truth section the entry is in, by its heading (e.g. 'Key People').",
                    },
                    "current_text": {
                        "type": "string",
                        "description": "The entry as it reads now, copied exactly. Leave empty to suggest a new line.",
                    },
                    "proposed_text": {
                        "type": "string",
                        "description": "What it should read instead.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Why the entry looks out of date, in a sentence.",
                    },
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string", "description": "email, drive, meeting, web, company brain, knowledge base."},
                                "ref": {"type": "string", "description": "The link, message id, file id or title you read."},
                                "quote": {"type": "string", "description": "The words in that source, copied exactly."},
                            },
                        },
                        "description": "Where the newer information came from and what it says. At least one.",
                    },
                },
                "required": ["section", "proposed_text", "reason", "evidence"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "audit_company_truth",
            "description": (
                "Start an audit of company truth, when the administrator asks you to audit, "
                "check or review it. Returns every section as it reads now, file by file, and "
                "the audit protocol to follow: check each entry against the company's own "
                "current records (Knowledge Base, Gmail, Drive, meetings, the company brain, "
                "the ERP), never the web, then send the recommended changes with "
                "submit_truth_audit. Call this FIRST, before any searching. Only the "
                "administrator can have company truth audited."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "section": {
                        "type": "string",
                        "description": "Optional: one section to audit, by its heading. Leave out to audit them all.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_truth_audit",
            "description": (
                "Finish an audit of company truth: send every recommended change as ONE list. "
                "The administrator sees it under Approvals grouped by file, ticks the changes to "
                "make, can correct the wording of each, and approves. Nothing changes before "
                "that. Call it once, after audit_company_truth and your checks. Each change "
                "needs evidence from the company's own records; web evidence is not accepted. "
                "Do not call it when nothing needs changing."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "changes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "section": {"type": "string", "description": "The section's heading, as audit_company_truth showed it."},
                                "current_text": {"type": "string", "description": "The one entry or line as it reads now, copied exactly. Empty to add a line."},
                                "proposed_text": {"type": "string", "description": "What it should read instead."},
                                "reason": {"type": "string", "description": "Why, in a sentence."},
                                "evidence": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "source": {"type": "string", "description": "email, drive, meeting, knowledge base, company brain, erp, calendar."},
                                            "ref": {"type": "string", "description": "The link, message id, file id or title you read."},
                                            "quote": {"type": "string", "description": "The words in that record, copied exactly."},
                                        },
                                    },
                                },
                            },
                            "required": ["section", "proposed_text", "reason", "evidence"],
                        },
                        "description": "Every recommended change.",
                    },
                    "checked": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "What you checked against, e.g. 'Gmail since October', 'Knowledge Base', 'meeting notes'.",
                    },
                    "summary": {
                        "type": "string",
                        "description": "One or two sentences on what the audit found.",
                    },
                },
                "required": ["changes"],
            },
        },
    },
]

TOOL_EXECUTORS = {
    "propose_truth_change": execute_propose_truth_change,
    "audit_company_truth": execute_audit_company_truth,
    "submit_truth_audit": execute_submit_truth_audit,
}

PRIMARY_ARGS = {"propose_truth_change": "proposed_text", "audit_company_truth": "section"}

RUNNING_LABELS = {
    "propose_truth_change": "Suggesting a change to company truth…",
    "audit_company_truth": "Reading company truth for the audit…",
    "submit_truth_audit": "Sending the audit list…",
}

TOOL_DOCS = {
    "propose_truth_change": (
        "Tell the administrator an entry in company truth (the COMPANY CONTEXT block) may be "
        "wrong or out of date and suggest the exact change, whenever a newer email, Drive file, "
        "meeting, web source or brain note contradicts it. You never change company truth: this "
        "raises an approval. Until it is decided, answer from company truth and say which source "
        "disagrees. One entry per call. "
        "JSON: {\"section\": str (its heading), \"current_text\": str (copied exactly; empty to add a "
        "line), \"proposed_text\": str, \"reason\": str, \"evidence\": [{\"source\": str, \"ref\": str, "
        "\"quote\": str}]}."
    ),
    "audit_company_truth": (
        "Start an audit of company truth when the administrator asks you to audit, check or "
        "review it. Call it FIRST. Returns every section as it reads now, file by file, and the "
        "protocol: check each entry against the company's own current records (never the web), "
        "then send the changes with submit_truth_audit. Administrator only. "
        "JSON: {\"section\": str optional (one section's heading; leave out for all)}."
    ),
    "submit_truth_audit": (
        "Finish an audit of company truth: send every recommended change as ONE list, which the "
        "administrator ticks, corrects and approves under Approvals. Nothing changes before "
        "that. Once, after audit_company_truth and your checks; not when nothing needs changing. "
        "Evidence from the company's own records only. "
        "JSON: {\"changes\": [{\"section\": str, \"current_text\": str (copied exactly; empty to add "
        "a line), \"proposed_text\": str, \"reason\": str, \"evidence\": [{\"source\": str, \"ref\": str, "
        "\"quote\": str}]}], \"checked\": [str], \"summary\": str}."
    ),
}
