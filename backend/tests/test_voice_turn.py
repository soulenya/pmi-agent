"""A spoken turn: the tools it starts with, how its lookups run, and what it already knows."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

import services.agent.executor as executor_mod
import services.agent.tools as tools_mod
from models.db.task import Task
from repositories.conversation_repo import ConversationRepository
from services.agent import voice_tools
from services.agent.tools import TOOL_DEFINITIONS, ToolContext
from services.llm.ollama import StreamChunk
from services.voice import day_context


class _Claude:
    """Plays a script of passes: each is a list of tool calls, or the text of the answer."""

    _model = "fake"

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.passes: list[dict] = []

    async def chat_stream(self, messages, tools=None, **options):
        self.passes.append({
            "tools": [t["function"]["name"] for t in tools or []],
            "messages": json.loads(json.dumps(messages)),
            "options": options,
        })
        step = self.script.pop(0)
        if isinstance(step, str):
            yield StreamChunk(content=step, done=True, model="fake")
        else:
            calls = [{"id": f"call{i}", "function": {"name": n, "arguments": a}} for i, (n, a) in enumerate(step)]
            yield StreamChunk(tool_calls=calls, done=True, model="fake")

    async def chat(self, messages, tools=None, temperature=0.3):
        return StreamChunk(content="title", done=True, model="fake")

    @staticmethod
    def build_tool_result_message(tc_id: str, tool_name: str, result: str) -> dict:
        return {"role": "tool", "tool_call_id": tc_id, "content": result}


@pytest.fixture
def turn(db_session, test_user, monkeypatch):
    """Run one turn against a scripted model; returns (frames, model, what was dispatched)."""
    import services.google_service as gs

    dispatched: list[str] = []

    async def dispatch(ctx, name, args):
        dispatched.append(name)
        return f"{name} result"

    async def no_embeddings(db):
        return None

    monkeypatch.setattr(executor_mod, "dispatch_tool", dispatch)
    monkeypatch.setattr(executor_mod, "get_embedding_service_for_db", no_embeddings)
    monkeypatch.setattr(executor_mod, "_is_claude", lambda client: True)
    monkeypatch.setattr(gs, "get_credentials", lambda: None)
    monkeypatch.setattr(day_context, "cached", lambda user_id: "")
    monkeypatch.setattr(day_context, "refresh_soon", lambda user_id: None)

    async def run(script: list, voice: bool = True):
        conversation = await ConversationRepository(db_session).create(test_user.id, title="Voice")
        model = _Claude(script)
        executor = executor_mod.AgentExecutor(db_session, test_user.id, conversation.id, ollama=model)
        frames = [json.loads(f) async for f in executor._run("a question", voice=voice)]
        return frames, model, dispatched

    return run


@pytest.mark.asyncio
async def test_a_spoken_turn_starts_with_everyday_tools_and_more_tools_brings_the_rest(turn):
    frames, model, dispatched = await turn([
        [(voice_tools.MORE_TOOLS, {"need": "a budget"})],
        [("read_budget", {"budget": "ops"})],
        "Here it is.",
    ])

    first, second = model.passes[0]["tools"], model.passes[1]["tools"]
    assert voice_tools.MORE_TOOLS in first and "get_calendar_events" in first and "read_budget" not in first
    assert len(first) < 30
    assert second == [t["function"]["name"] for t in TOOL_DEFINITIONS] == model.passes[2]["tools"]
    # The switch is not a tool that runs, and nothing about it reaches the screen.
    assert dispatched == ["read_budget"]
    assert voice_tools.MORE_TOOLS not in {f.get("tool_name") for f in frames}
    assert model.passes[0]["options"] == {"cache_system": True}


@pytest.mark.asyncio
async def test_a_typed_turn_is_sent_every_tool_and_no_voice_options(turn):
    _, model, _ = await turn(["Typed answer."], voice=False)

    assert model.passes[0]["tools"] == [t["function"]["name"] for t in TOOL_DEFINITIONS]
    assert model.passes[0]["options"] == {}


@pytest.mark.asyncio
async def test_lookups_asked_for_together_run_together_and_are_announced_first(turn, monkeypatch):
    ran: list[list[str]] = []

    async def together(ctx, calls):
        ran.append([c["function"]["name"] for c in calls])
        return ["contacts result", "mail result"]

    monkeypatch.setattr(voice_tools, "run_together", together)
    both = [("search_contacts", {"query": "Acme"}), ("search_gmail", {"query": "Acme"})]

    frames, model, dispatched = await turn([both, "Found it."])

    assert ran == [["search_contacts", "search_gmail"]] and dispatched == []
    status = [(f["tool_name"], f["status"]) for f in frames if f.get("type") == "tool_status"]
    assert status[:2] == [("search_contacts", "running"), ("search_gmail", "running")]
    results = [m["content"] for m in model.passes[1]["messages"] if m.get("role") == "tool"]
    assert results == ["contacts result", "mail result"]

    # Typed chat, and a step that changes something, keep to one at a time.
    ran.clear()
    _, _, dispatched = await turn([both, "Found it."], voice=False)
    assert ran == [] and dispatched[-2:] == ["search_contacts", "search_gmail"]
    _, _, dispatched = await turn([[("search_contacts", {}), ("create_task", {"title": "x"})], "Done."])
    assert ran == [] and dispatched[-2:] == ["search_contacts", "create_task"]


@pytest.mark.asyncio
async def test_a_spoken_turn_is_given_the_day_and_drops_it_when_something_is_changed(turn, test_user, monkeypatch):
    forgotten: list[uuid.UUID] = []
    monkeypatch.setattr(day_context, "cached", lambda user_id: "# RIGHT NOW\nCalendar: nothing")
    monkeypatch.setattr(day_context, "forget", forgotten.append)

    _, model, _ = await turn([[("get_calendar_events", {})], "Nothing today."])
    system = [m["content"] for m in model.passes[0]["messages"] if m.get("role") == "system"]
    # After the instructions, as its own message: the instructions are cached and this changes.
    assert len(system) == 2 and system[1].startswith("# RIGHT NOW")
    assert forgotten == []

    await turn([[("create_task", {"title": "Call the supplier"})], "Added."])
    assert forgotten == [test_user.id]

    _, model, _ = await turn(["Typed answer."], voice=False)
    assert len([m for m in model.passes[0]["messages"] if m.get("role") == "system"]) == 1


class _Session:
    opened = 0
    committed = 0

    async def __aenter__(self):
        type(self).opened += 1
        return self

    async def __aexit__(self, *_exc):
        return False

    async def commit(self):
        type(self).committed += 1


@pytest.mark.asyncio
async def test_lookups_run_at_the_same_time_each_on_its_own_session(monkeypatch):
    _Session.opened = _Session.committed = 0
    started = asyncio.Event()
    sessions: list[object] = []

    async def first(ctx, args):
        sessions.append(ctx.db)
        await asyncio.wait_for(started.wait(), timeout=2)  # finishes only once the second has begun
        return "one"

    async def second(ctx, args):
        sessions.append(ctx.db)
        started.set()
        return "two"

    monkeypatch.setitem(tools_mod.TOOL_EXECUTORS, "search_contacts", first)
    monkeypatch.setitem(tools_mod.TOOL_EXECUTORS, "search_gmail", second)
    ctx = ToolContext(db=object(), user_id=uuid.uuid4(), conversation_id=uuid.uuid4(), embedding_service=None)
    calls = [{"function": {"name": "search_contacts", "arguments": {}}}, {"function": {"name": "search_gmail", "arguments": {}}}]

    assert voice_tools.can_run_together(calls)
    results = await voice_tools.run_together(ctx, calls, session_factory=_Session)

    assert results == ["one", "two"]
    assert len(sessions) == 2 and sessions[0] is not sessions[1] and ctx.db not in sessions
    assert (_Session.opened, _Session.committed) == (2, 2)
    assert ctx.tool_calls == 2


def test_one_lookup_or_anything_that_writes_is_not_run_together():
    lookup = {"function": {"name": "search_gmail", "arguments": {}}}
    write = {"function": {"name": "create_task", "arguments": {}}}

    assert not voice_tools.can_run_together([lookup])
    assert not voice_tools.can_run_together([lookup, write])
    assert not voice_tools.can_run_together([lookup, {"function": {"name": voice_tools.MORE_TOOLS}}])


def test_calendar_lines_keep_today_and_tomorrow_only():
    today = date(2026, 12, 31)
    events = [
        {"title": "Home", "start": "2026-12-31", "end": "2027-01-02"},  # all day, two days
        {"title": "Design review", "start": "2026-12-31T16:00:00+00:00", "end": "2026-12-31T17:00:00+00:00", "location": "Lab"},
        {"title": "Next week", "start": "2027-01-05T15:00:00+00:00", "end": "2027-01-05T16:00:00+00:00"},
    ]

    lines = day_context._calendar_lines(events, today)

    assert lines[0] == "- Thu Dec 31, all day: Home" and lines[1] == "- Fri Jan 01, all day: Home"
    assert len(lines) == 3 and "Design review, at Lab" in lines[2] and " to " in lines[2]


@pytest.mark.asyncio
async def test_the_day_leaves_out_what_it_could_not_read(db_session, test_user, monkeypatch):
    import services.google_service as gs

    soon = datetime.now(timezone.utc) + timedelta(days=2)
    db_session.add_all([
        Task(title="Send the NDA", created_by=test_user.id, due_date=soon),
        Task(title="Already done", created_by=test_user.id, status="done"),
    ])
    await db_session.flush()

    # Google not connected: the tasks are there, and nothing claims an empty calendar or inbox.
    monkeypatch.setattr(gs, "get_credentials", lambda: None)
    block = await day_context.build(db_session, test_user.id)
    assert "Send the NDA" in block and "Already done" not in block
    assert "Calendar" not in block and "Mail" not in block

    # Connected, calendar empty, mail failing: an empty calendar is said, the mail is left out.
    def mail_down(query, max_results):
        raise RuntimeError("gmail is down")

    monkeypatch.setattr(gs, "get_credentials", lambda: object())
    monkeypatch.setattr(gs, "calendar_events", lambda behind, ahead: [])
    monkeypatch.setattr(gs, "gmail_search", mail_down)
    block = await day_context.build(db_session, test_user.id)
    assert "nothing on the calendar" in block and "Mail" not in block and "RIGHT NOW (read at" in block


def test_the_day_is_used_while_fresh_then_dropped(monkeypatch):
    user = uuid.uuid4()
    clock = [1000.0]
    monkeypatch.setattr(day_context.time, "monotonic", lambda: clock[0])
    monkeypatch.setitem(day_context._cache, user, (1000.0, "block"))

    assert day_context.cached(user) == "block"
    clock[0] += day_context.TTL_SECONDS + 1
    assert day_context.cached(user) == ""

    monkeypatch.setitem(day_context._cache, user, (clock[0], "block"))
    day_context.forget(user)
    assert day_context.cached(user) == ""
