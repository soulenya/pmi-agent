"""Agent tool for flagging company truth that may be out of date.

The assistant never writes company truth. When something it read disagrees
with it, ``propose_truth_change`` sends the administrator the entry, the
suggested wording, the reason and the evidence, as an approval. Until they
decide, company truth stays in force.
"""

from __future__ import annotations

from typing import Any

from services import company_context
from services import truth_proposals as svc


async def execute_propose_truth_change(ctx: Any, args: dict[str, Any]) -> str:
    current_text = str(args.get("current_text") or "").strip("\n")
    try:
        file_id, name = await svc.resolve_section(ctx.db, str(args.get("section") or ""))
        cached = await company_context._read_setting(ctx.db, company_context.KEY_MD, "")
        if current_text and cached and current_text.strip() not in cached:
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
]

TOOL_EXECUTORS = {"propose_truth_change": execute_propose_truth_change}

PRIMARY_ARGS = {"propose_truth_change": "proposed_text"}

RUNNING_LABELS = {"propose_truth_change": "Suggesting a change to company truth…"}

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
}
