"""Working memory for one long turn.

Every tool result stays in the conversation the model is sent, and every
round sends all of it again. A job with many large reads eventually does not
fit, and the provider refuses the whole turn with the work lost. Before that
point the oldest results are cleared and replaced by notes the model writes
from them (the pattern is Hermes Agent's context compressor, ported).

Never cleared: the system prompt, the conversation, the user's request, the
most recent results, and results that are the turn's instructions (a skill
being followed, the audit protocol and the truth text it quotes from).

Nothing here decides what the assistant may do. Every tool call still goes
through ``dispatch_tool``, and the rules of the turn live in ``ToolContext``,
not in the text that is cleared.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from config import settings

logger = logging.getLogger(__name__)

# Results the rest of the turn is carried out from.
PINNED_TOOLS = frozenset({"view_skill", "audit_company_truth"})
NOTES_MAX_CHARS = 8_000
_EXCERPT_CHARS = 500
_TASK_CHARS = 2_000

NOTES_SYSTEM = (
    "You are taking notes for yourself part-way through a task. You record what tool results "
    "say. You do not answer the task, draw conclusions or add anything the results do not say."
)

NOTES_STATUS = "Writing notes on what I have read so far…"


def cleared_status(count: int) -> str:
    return f"Notes written; {count} earlier result{'s' if count != 1 else ''} cleared to make room"


@dataclass
class _Output:
    tool: str
    args: Any
    text: str  # what the conversation holds for this result now
    put: Callable[[str], None]
    cleared: bool = False


def _call(o: _Output) -> str:
    try:
        args = json.dumps(o.args, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        args = str(o.args)
    return f"{o.tool}({args[:200]})"


class WorkingMemory:
    """The tool results of one turn, and the room they are allowed to take."""

    def __init__(self, task: str, budget: int | None = None) -> None:
        self.task = (task or "").strip()[:_TASK_CHARS]
        self.budget = settings.agent_context_budget_chars if budget is None else budget
        self.notes = ""
        self._outputs: list[_Output] = []
        self._holder: _Output | None = None

    def add(self, tool: str, args: Any, text: str, put: Callable[[str], None]) -> None:
        """Record a result just added to the conversation; ``put`` replaces it in place."""
        self._outputs.append(_Output(tool, args, str(text), put))

    @property
    def size(self) -> int:
        return sum(len(o.text) for o in self._outputs)

    def _clearable(self) -> list[_Output]:
        """Oldest first, leaving alone the newest results up to a third of the budget."""
        outs = self._outputs
        if len(outs) < 2:
            return []
        first_kept = len(outs) - 1
        recent = len(outs[-1].text)
        for i in range(len(outs) - 2, -1, -1):
            if recent + len(outs[i].text) > self.budget // 3:
                break
            recent += len(outs[i].text)
            first_kept = i
        return [o for o in outs[:first_kept] if not o.cleared and o.tool not in PINNED_TOOLS]

    def due(self) -> bool:
        return self.budget > 0 and self.size > self.budget and bool(self._clearable())

    def _request(self, old: list[_Output]) -> str:
        parts = [f"The task you are working on, in the user's words:\n{self.task or '(not given)'}"]
        if self.notes:
            parts.append(f"Your notes from earlier in this task:\n{self.notes}")
        parts.append(
            "The tool results below are about to be cleared from your working memory to make "
            "room. Write the notes you will finish the task from.\n"
            "- Keep, exactly as written, every name, title, date, figure, id, link, file name "
            "and any wording you may need to quote, and say which result each came from.\n"
            "- List what has already been done (anything sent, saved, created, changed or "
            "submitted, with its id or link) so that it is not done twice.\n"
            "- List what was looked for and not found.\n"
            "- Only what the results and your earlier notes say. No conclusions, no guesses, "
            "nothing from memory.\n"
            "- Plain text, at most 1,200 words."
        )
        parts.extend(f"RESULT {n}: {_call(o)}\n{o.text}" for n, o in enumerate(old, start=1))
        return "\n\n".join(parts)

    async def condense(self, write_notes: Callable[[str], Awaitable[str]]) -> int:
        """Clear the oldest results, leaving notes in their place. Returns how many were cleared.

        ``write_notes`` is one model call with no tools. If it fails the
        results are still cleared, each leaving how it began, and the model is
        told to read again what it needs: a turn that carries on a little
        poorer is better than one the provider refuses.
        """
        old = self._clearable()
        if not old:
            return 0
        notes = ""
        try:
            notes = (await write_notes(self._request(old)) or "").strip()[:NOTES_MAX_CHARS]
        except Exception:  # noqa: BLE001 — the turn carries on without notes
            logger.exception("Working-memory notes could not be written")

        for o in old:
            stub = f"[Cleared to make room: the result of {_call(o)}, {len(o.text):,} characters. "
            if notes:
                stub += f"What you needed from it is in your notes. Call {o.tool} again for the full result.]"
            else:
                stub += (
                    f"No notes could be kept. It began: {o.text[:_EXCERPT_CHARS]!r}. Call {o.tool} "
                    "again before you rely on anything from it.]"
                )
            o.text, o.cleared = stub, True
            o.put(stub)
        if notes:
            # The new notes take in the earlier ones, so those are dropped.
            previous = self._holder
            if previous is not None:
                previous.text = previous.text.split("\n\nYOUR NOTES", 1)[0]
                previous.put(previous.text)
            holder = old[-1]
            holder.text += (
                "\n\nYOUR NOTES FROM THE CLEARED RESULTS (they hold only what those results said):\n"
                f"{notes}\n\n"
                "Work from these notes and the results that are still here. For anything they "
                "do not hold, read the source again; do not fill it in from memory."
            )
            holder.put(holder.text)
            self.notes, self._holder = notes, holder
        return len(old)
