"""A long turn keeps working: its oldest tool results make way for notes.

Without this a job with many large reads grows until the provider refuses
the whole turn and the work is lost.
"""

from __future__ import annotations

import json

import pytest

from config import settings
from models.db.enums import MessageRole
from repositories.conversation_repo import ConversationRepository, MessageRepository
from services.agent import executor as executor_mod
from services.agent.working_memory import NOTES_SYSTEM, WorkingMemory
from services.llm.ollama import StreamChunk


def _memory(budget: int = 900) -> tuple[WorkingMemory, list[str]]:
    """A memory over a plain list standing in for the conversation."""
    return WorkingMemory("Summarise this week's supplier emails", budget=budget), []


def _add(memory: WorkingMemory, held: list[str], tool: str, text: str) -> None:
    at = len(held)
    held.append(text)
    memory.add(tool, {"n": at}, text, lambda new, at=at: held.__setitem__(at, new))


@pytest.mark.asyncio
async def test_the_oldest_results_are_replaced_by_notes_and_the_newest_are_left():
    memory, held = _memory()
    asked: list[str] = []

    async def write_notes(request: str) -> str:
        asked.append(request)
        return "Acme quoted 4,200 USD on 3 December (search_gmail)."

    _add(memory, held, "search_gmail", "A" * 400)
    _add(memory, held, "read_gmail_thread", "B" * 400)
    assert not memory.due()
    _add(memory, held, "search_drive", "C" * 400)
    assert memory.due()

    assert await memory.condense(write_notes) == 2

    assert held[0].startswith("[Cleared to make room: the result of search_gmail(") and "A" * 20 not in held[0]
    assert "Acme quoted 4,200 USD" in held[1] and "do not fill it in from memory" in held[1]
    assert held[2] == "C" * 400
    assert "Summarise this week's supplier emails" in asked[0] and "B" * 400 in asked[0]
    assert not memory.due()


@pytest.mark.asyncio
async def test_a_skill_being_followed_and_the_audit_protocol_are_never_cleared():
    memory, held = _memory()

    async def write_notes(request: str) -> str:
        assert "1. Call list_notes" not in request
        return "notes"

    _add(memory, held, "view_skill", "1. Call list_notes. " * 20)
    _add(memory, held, "audit_company_truth", "AUDIT PROTOCOL " * 30)
    _add(memory, held, "search_gmail", "A" * 400)
    _add(memory, held, "search_drive", "C" * 400)

    assert await memory.condense(write_notes) == 1

    assert held[0].startswith("1. Call list_notes") and held[1].startswith("AUDIT PROTOCOL")
    assert held[2].startswith("[Cleared to make room")


@pytest.mark.asyncio
async def test_when_notes_cannot_be_written_the_model_is_told_to_read_again():
    memory, held = _memory()

    async def write_notes(request: str) -> str:
        raise RuntimeError("model unavailable")

    for tool in ("search_gmail", "read_gmail_thread", "search_drive"):
        _add(memory, held, tool, tool[0].upper() * 400)

    assert await memory.condense(write_notes) == 2

    assert "No notes could be kept" in held[0] and "Call search_gmail again before you rely" in held[0]
    assert "YOUR NOTES" not in held[1] and len(held[0]) < 400 + 300


@pytest.mark.asyncio
async def test_later_notes_take_in_the_earlier_ones():
    memory, held = _memory()
    asked: list[str] = []

    async def write_notes(request: str) -> str:
        asked.append(request)
        return f"notes round {len(asked)}"

    for tool in ("a", "b", "c"):
        _add(memory, held, tool, tool * 400)
    await memory.condense(write_notes)
    for tool in ("d", "e"):
        _add(memory, held, tool, tool * 400)
    assert memory.due()
    await memory.condense(write_notes)

    assert "Your notes from earlier in this task:\nnotes round 1" in asked[1]
    assert sum("YOUR NOTES" in text for text in held) == 1 and "notes round 2" in held[3]
    assert held[4] == "e" * 400


class _FakeModel:
    """Asks for three reads, then answers. Keeps what it was sent each round."""

    _model = "fake"

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def chat_stream(self, messages, tools=None):
        self.sent.append(json.dumps(messages))
        n = len(self.sent)
        if n <= 3:
            call = {"id": f"call{n}", "function": {"name": "read_thing", "arguments": {"n": n}}}
            yield StreamChunk(tool_calls=[call], done=True, model="fake")
        else:
            yield StreamChunk(content="All three read.", done=True, model="fake")

    async def chat(self, messages, tools=None, temperature=0.3):
        return StreamChunk(content="Thing 1 is alpha; thing 2 is beta.", done=True, model="fake")

    @staticmethod
    def build_tool_result_message(tc_id: str, tool_name: str, result: str) -> dict:
        return {"role": "tool", "tool_call_id": tc_id, "content": result}


@pytest.mark.asyncio
async def test_a_long_turn_carries_on_from_notes(db_session, test_user, monkeypatch):
    import services.google_service as gs

    async def dispatch(ctx, name, args):
        return f"thing {args['n']}: " + "x" * 400

    async def no_embeddings(db):
        return None

    monkeypatch.setattr(settings, "agent_context_budget_chars", 900)
    monkeypatch.setattr(executor_mod, "dispatch_tool", dispatch)
    monkeypatch.setattr(executor_mod, "get_embedding_service_for_db", no_embeddings)
    monkeypatch.setattr(gs, "get_credentials", lambda: None)
    conversation = await ConversationRepository(db_session).create(test_user.id, title="Three things")
    model = _FakeModel()
    run = executor_mod.AgentExecutor(db_session, test_user.id, conversation.id, ollama=model)

    frames = [json.loads(frame) async for frame in run._run("Read the three things")]

    assert [f["label"] for f in frames if f.get("tool_name") == "working_memory"] == [
        "Writing notes on what I have read so far…",
        "Notes written; 2 earlier results cleared to make room",
    ]
    # Nothing was cleared while it fitted; then the first two made way and the third stayed.
    assert "Cleared to make room" not in model.sent[2]
    last = json.loads(model.sent[3])
    results = [m["content"] for m in last if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in last if m.get("role") == "tool"] == ["call1", "call2", "call3"]
    assert results[0].startswith("[Cleared to make room") and "Thing 1 is alpha" in results[1]
    assert results[2].startswith("thing 3: ")
    saved = await MessageRepository(db_session).list_for_conversation(conversation.id, limit=5, most_recent=True)
    assert [m.content for m in saved if m.role == MessageRole.ASSISTANT] == ["All three read."]


@pytest.mark.asyncio
async def test_the_specialist_agents_do_the_same(monkeypatch):
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage, ToolMessage

    from services.agent.v2.base_agent import BaseAgent

    class _Db:
        async def commit(self) -> None:
            return None

    class _Llm:
        def __init__(self) -> None:
            self.sent: list[list] = []
            self.noted = 0

        async def ainvoke(self, messages):
            if messages[0].content == NOTES_SYSTEM:  # the notes call: no tools
                self.noted += 1
                return AIMessage(content="Thing 1 is alpha; thing 2 is beta.")
            self.sent.append(list(messages))
            n = len(self.sent)
            if n <= 3:
                return AIMessage(content="", tool_calls=[{"name": "read_thing", "args": {"n": n}, "id": f"call{n}"}])
            return AIMessage(content="All three read.")

    async def call_tool(name, args):
        return f"thing {args['n']}: " + "x" * 400

    monkeypatch.setattr(settings, "agent_context_budget_chars", 900)
    llm = _Llm()
    agent = BaseAgent.__new__(BaseAgent)  # skip __init__ (would build LC tools)
    agent.SYSTEM_PROMPT = "You are a test agent. Today is {today}."
    agent.llm = agent._llm_with_tools = llm
    agent.ctx = SimpleNamespace(db=_Db(), pending_confirmation=None)
    agent._call_tool = call_tool

    events = [e async for e in agent.run([{"role": "user", "content": "Read the three things"}], "2026-12-08", False)]

    assert llm.noted == 1 and events[-1] == {"type": "done"}
    assert {"type": "tool_done", "tool": "working_memory", "label": "Notes written; 2 earlier results cleared to make room"} in events
    results = [m for m in llm.sent[3] if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in results] == ["call1", "call2", "call3"]
    assert results[0].content.startswith("[Cleared to make room") and "Thing 1 is alpha" in results[1].content
    assert results[2].content.startswith("thing 3: ")
