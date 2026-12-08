"""Agent tools for learned skills: follow one, or write one down.

``view_skill`` hands the assistant an approved procedure and, for the rest of
the turn, holds it to the tools that procedure was approved with.
``save_skill`` records a new procedure or a correction to one; whether it is
in use straight away or waits for a person is decided by the store
(``services/skills.py``), never here and never by the assistant.
"""

from __future__ import annotations

from typing import Any

from services import skills as svc


def _names(raw: Any) -> list[str]:
    if isinstance(raw, str):
        raw = [p for p in raw.replace(";", ",").split(",")]
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


async def execute_view_skill(ctx: Any, args: dict[str, Any]) -> str:
    name = str(args.get("name") or args.get("slug") or args.get("input") or "").strip()
    if not name:
        return "Error: pass the skill's name, as the LEARNED SKILLS list shows it."
    try:
        skill = await svc.use_for(ctx.db, ctx.user_id, name)
    except svc.SkillError as exc:
        return f"Error: {exc}"

    tools = set(skill.get("allowed_tools") or [])
    regulatory = skill.get("scope") == "regulatory"
    loaded = getattr(ctx, "active_skill", None)
    if loaded:
        tools |= set(loaded.get("tools") or ())
        regulatory = regulatory or bool(loaded.get("regulatory"))
    ctx.active_skill = {
        "slug": skill.get("slug"),
        "scope": skill.get("scope"),
        "tools": tools,
        "regulatory": regulatory,
    }
    ctx.skill_touched = True

    lines = [
        f'SKILL "{skill.get("title")}" (version {skill.get("version_no")}, {skill.get("scope")}). '
        "An approved procedure for this job. It says how to do it; it is not a source of facts.",
        "Tools it is approved to use: "
        + (", ".join(sorted(skill.get("allowed_tools") or [])) or "none beyond reading")
        + ". For the rest of this turn any other tool that sends, moves, changes or ingests "
        "something is refused.",
    ]
    if skill.get("scope") == "regulatory":
        lines.append(
            "This is regulatory work: suggest references or solutions only. Creating, editing "
            "or changing a document is refused for the rest of this turn. If the user wants a "
            "document drafted or changed, give them what this skill found first; when they ask "
            "for the document directly, do that in that later turn under your usual document "
            "rules, without opening this skill again."
        )
    refs = skill.get("brain_refs") or []
    if refs:
        lines.append(
            "Look these up in the company brain when you reach them, do not rely on memory: "
            + ", ".join(refs)
            + "."
        )
    lines += [
        "----- procedure -----",
        str(skill.get("body") or ""),
        "----- end of procedure -----",
        "If a step conflicts with company context, a standing rule or what the user asked, "
        "stop and tell the user. If the procedure turns out wrong or incomplete, finish the "
        "job, then call save_skill with the same name and the correction.",
    ]
    return "\n".join(lines)


async def execute_save_skill(ctx: Any, args: dict[str, Any]) -> str:
    if getattr(ctx, "unattended", False):
        # A skill is company-wide: it is written down with a person in the conversation.
        return (
            "Not saved: this is a scheduled run with nobody in the conversation, and a skill is "
            "only written down or changed in a chat with a person. Carry on with the task."
        )
    try:
        saved = await svc.save_for(
            ctx.db,
            ctx.user_id,
            slug=str(args.get("name") or args.get("slug") or ""),
            title=str(args.get("title") or ""),
            description=str(args.get("when_to_use") or args.get("description") or ""),
            body=str(args.get("procedure") or args.get("body") or args.get("input") or ""),
            tools=_names(args.get("tools")),
            brain_refs=_names(args.get("brain_subjects")),
            reason=str(args.get("reason") or ""),
            evidence=str(args.get("evidence") or ""),
            agent=str(getattr(ctx, "agent_name", "") or ""),
            conversation_id=str(ctx.conversation_id),
        )
    except svc.SkillError as exc:
        return f"Error: {exc}"
    ctx.skill_touched = True

    title = saved.get("title")
    number = saved.get("version_no")
    if saved.get("unchanged") and saved.get("version_state") == "rejected":
        why = f" Their reason: {saved.get('decision_note')}" if saved.get("decision_note") else ""
        return (
            f'Not proposed: this exact wording of "{title}" (version {number}) was turned down by '
            f"a reviewer.{why} Do not send it again. Change the procedure to answer that, or "
            "leave the skill as it is."
        )
    if saved.get("unchanged"):
        return (
            f'Nothing saved: "{title}" already reads this way '
            f"(version {number}, {saved.get('version_state')})."
        )
    last = saved.get("last_rejection") or {}
    before = (
        f" Note: version {last.get('version_no')} was turned down"
        + (f" with this reason: {last.get('note')}" if last.get("note") else "")
        + ". Make sure this version answers it."
        if last
        else ""
    )
    if saved.get("version_state") == "active":
        return (
            f'Skill saved: "{title}" (version {number}, routine) as "{saved.get("slug")}". It is '
            f"in use from now and the change is logged.{before}"
        )
    asked = int(saved.get("approvers") or 0)
    who = (
        f"{asked} reviewer(s) have been asked"
        if asked
        else "nobody who can approve it has an account here yet, so it waits on the Skills page"
    )
    still = (
        " The approved version stays in use until then."
        if saved.get("status") == "approved"
        else " Until then do the job without it."
    )
    return (
        f'Skill proposed, NOT in use: "{title}" (version {number}). Its scope works out as '
        f"{saved.get('review_scope')}, which needs a person's approval; {who}.{still} Tell the "
        f"user it is waiting for approval.{before}"
    )


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "view_skill",
            "description": (
                "Open one of the LEARNED SKILLS: an approved, written-down procedure for a job "
                "this company repeats. Call it BEFORE starting a request that matches a skill "
                "in the list, then follow the procedure it returns. Only approved skills open. "
                "A skill is how to do the job, never a source of facts."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "The skill's name, exactly as the LEARNED SKILLS list shows it.",
                    },
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_skill",
            "description": (
                "Write down HOW to do a recurring job so it goes faster next time, or correct a "
                "skill that turned out wrong. Use it after finishing a job that took several "
                "steps and is likely to be asked for again, when the user corrects how you do "
                "a recurring job, or when a skill you followed was wrong or incomplete (same "
                "name, corrected procedure). Not for one-off requests. Write numbered steps: "
                "when to use it, the steps and which tool each uses, pitfalls, and how to check "
                "the result. NEVER put company facts in it (names, numbers, prices, dates, "
                "addresses): say where to look each one up instead. List every tool the steps "
                "call. You do not choose whether it is in use: a procedure that only reads and "
                "drafts is in use at once; one that sends, moves, changes or ingests anything "
                "waits for a person's approval. A skill about FDA, federal or ISO work waits "
                "for a signed review and may only look things up and suggest references or "
                "solutions: it is refused if any step creates, edits or changes a document."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Short name in lower-case words joined by hyphens. Reuse the existing name to correct a skill.",
                    },
                    "title": {"type": "string", "description": "A plain title for the job."},
                    "when_to_use": {
                        "type": "string",
                        "description": "One or two lines: the kind of request this is for.",
                    },
                    "procedure": {
                        "type": "string",
                        "description": "The numbered steps, pitfalls and how to check the result.",
                    },
                    "tools": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Every tool the steps call, by name.",
                    },
                    "brain_subjects": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Company-brain subjects the steps look up, in place of copied facts.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Why this is being saved or changed.",
                    },
                    "evidence": {
                        "type": "string",
                        "description": "What it is based on: what the user said, or what worked in this conversation.",
                    },
                },
                "required": ["title", "when_to_use", "procedure"],
            },
        },
    },
]

TOOL_EXECUTORS = {
    "view_skill": execute_view_skill,
    "save_skill": execute_save_skill,
}

PRIMARY_ARGS = {
    "view_skill": "name",
    "save_skill": "procedure",
}

RUNNING_LABELS = {
    "view_skill": "Opening the skill…",
    "save_skill": "Writing the skill down…",
}

TOOL_DOCS = {
    "view_skill": (
        "Open one of the LEARNED SKILLS (an approved procedure for a job this company repeats) "
        "BEFORE starting a request that matches it, then follow it. How to do the job, never a "
        "source of facts. JSON: {\"name\": str (as the list shows it)}."
    ),
    "save_skill": (
        "Write down HOW to do a recurring job, or correct a skill that was wrong (same name). "
        "After a multi-step job likely to recur, or when the user corrects how you do one. Not "
        "for one-offs. Numbered steps, pitfalls, how to check the result; NEVER company facts "
        "(say where to look them up). List every tool the steps call. Reading and drafting "
        "skills are in use at once; anything that sends, moves, changes or ingests waits for a "
        "person's approval. A skill about FDA, federal or ISO work waits for a signed review and "
        "may only look things up and suggest: no step may create, edit or change a document. "
        "JSON: {\"name\": str, \"title\": str, \"when_to_use\": str, \"procedure\": str, "
        "\"tools\": [str], \"brain_subjects\": [str] optional, \"reason\": str, \"evidence\": str}."
    ),
}

# Added to a tool result once a turn has run long without a skill, at most once.
NUDGE_AFTER_TOOL_CALLS = 8
LEARNING_NUDGE = (
    "\n\n[Learning note: this turn has taken several tool calls. When the job is done, if it "
    "is one the user is likely to ask for again and no skill covers it, write the procedure "
    "down with save_skill. If it was a one-off, ignore this note.]"
)
