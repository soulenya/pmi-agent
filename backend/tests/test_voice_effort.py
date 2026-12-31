"""Settings > Voice > thinking effort: stored, validated, and passed to Claude on spoken turns only."""

from __future__ import annotations

import pytest

from models.db.settings import SystemSetting
from services.agent.executor import _voice_stream_options
from services.llm.anthropic_client import AnthropicClient
from services.llm.openai_client import OpenAIClient


@pytest.mark.asyncio
async def test_effort_is_saved_and_read_back_and_unknown_levels_are_refused(client, auth_headers):
    assert (await client.get("/settings", headers=auth_headers)).json()["voice_effort"] == "default"

    saved = await client.put("/settings", headers=auth_headers, json={"voice_effort": "low"})
    assert saved.status_code == 200 and saved.json()["voice_effort"] == "low"
    assert (await client.get("/settings", headers=auth_headers)).json()["voice_effort"] == "low"

    refused = await client.put("/settings", headers=auth_headers, json={"voice_effort": "turbo"})
    assert refused.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "expected"),
    [(None, {}), ("default", {}), ("medium", {"effort": "medium"}), ("turbo", {})],
)
async def test_a_spoken_turn_sends_the_chosen_level_and_nothing_for_default(db_session, stored, expected):
    if stored is not None:
        db_session.add(SystemSetting(key="voice.effort", value=stored))
        await db_session.flush()

    options = await _voice_stream_options(db_session, AnthropicClient(api_key="x"))

    assert {k: v for k, v in options.items() if k == "effort"} == expected


@pytest.mark.asyncio
async def test_other_providers_are_not_sent_an_effort_they_would_reject(db_session):
    db_session.add(SystemSetting(key="voice.effort", value="low"))
    await db_session.flush()

    assert await _voice_stream_options(db_session, OpenAIClient(api_key="x", model="gpt-x")) == {}


@pytest.mark.asyncio
async def test_push_to_talk_is_off_until_switched_on(client, auth_headers):
    assert (await client.get("/settings", headers=auth_headers)).json()["voice_push_to_talk"] is False

    saved = await client.put("/settings", headers=auth_headers, json={"voice_push_to_talk": True})

    assert saved.status_code == 200 and saved.json()["voice_push_to_talk"] is True
