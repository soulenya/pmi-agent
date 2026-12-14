"""Is a turn running? The chat screen asks before it offers Resend.

A message with no reply yet is either a turn still going or one that was
lost. Resend during the first queues the same message behind it and the work
is done twice, so the answer has to be right from the moment a message
arrives, not only once the model is being called.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from config import settings
from services.agent import executor as executor_mod
from services.agent import stream_runner as runner


@pytest.mark.asyncio
async def test_the_screen_can_ask_whether_a_turn_is_running(client, auth_headers):
    conv_id = (await client.post("/conversations", headers=auth_headers, json={})).json()["id"]

    resp = await client.get(f"/conversations/{conv_id}/turn", headers=auth_headers)
    assert resp.status_code == 200 and resp.json() == {"running": False}

    runner.mark_starting(uuid.UUID(conv_id))
    try:
        resp = await client.get(f"/conversations/{conv_id}/turn", headers=auth_headers)
        assert resp.json() == {"running": True}
    finally:
        runner.clear_starting(uuid.UUID(conv_id))

    resp = await client.get(f"/conversations/{uuid.uuid4()}/turn", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_a_turn_is_running_from_the_moment_its_message_arrives_until_it_ends(monkeypatch):
    conv = uuid.uuid4()
    release = asyncio.Event()

    class _Agent:
        stop_event = None

        async def _run(self, content, voice=False, phone=False):
            await release.wait()
            yield '{"type":"done"}'

    async def create(db, user_id, conversation_id):
        return _Agent()

    monkeypatch.setattr(executor_mod.AgentExecutor, "create", staticmethod(create))
    monkeypatch.setattr(settings, "hub_mode", True)  # no hub sync after the turn

    assert not runner.is_running(conv)
    # The message has arrived; a shared project's chat is read from the hub first.
    runner.mark_starting(conv)
    assert runner.is_running(conv)

    frames: asyncio.Queue[str | None] = asyncio.Queue()
    task = runner.spawn_agent_run(uuid.uuid4(), conv, "hello", frames, use_langgraph=False)
    assert runner.is_running(conv)  # before the run has taken a single step
    await asyncio.sleep(0.05)
    assert runner.is_running(conv)  # while the model is working

    release.set()
    await task
    assert not runner.is_running(conv)
    assert [await frames.get(), await frames.get()] == ['{"type":"done"}', None]
