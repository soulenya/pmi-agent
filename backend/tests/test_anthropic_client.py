"""AnthropicClient must only pass arguments the installed SDK accepts.

SDK 2.x removed `temperature` from messages.create()/stream(); the wrapper
used to forward it and every chat failed with a TypeError. These tests bind the
exact kwargs the wrapper builds against the real signatures, so an SDK upgrade
that drops or renames a parameter fails here instead of in a user's chat.
"""
from __future__ import annotations

import inspect
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from anthropic.resources.messages import AsyncMessages

from services.llm.anthropic_client import AnthropicClient

MESSAGES = [
    {"role": "system", "content": "Be brief."},
    {"role": "user", "content": "hi"},
]
TOOLS = [{"type": "function", "function": {"name": "f", "description": "d", "parameters": {"type": "object", "properties": {}}}}]


def _final_message():
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text="ok")],
        usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        stop_reason="end_turn",
    )


@pytest.mark.asyncio
async def test_chat_kwargs_bind_to_sdk_create_signature():
    captured: dict = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _final_message()

    c = AnthropicClient(api_key="x")
    c._client = SimpleNamespace(messages=SimpleNamespace(create=fake_create))
    await c.chat(MESSAGES, tools=TOOLS, temperature=0.0)

    inspect.signature(AsyncMessages.create).bind(None, **captured)  # raises TypeError on an unknown kwarg
    assert "temperature" not in captured
    assert captured["system"] == "Be brief." and captured["tools"][0]["name"] == "f"


@pytest.mark.asyncio
async def test_chat_stream_kwargs_bind_to_sdk_stream_signature():
    captured: dict = {}

    @asynccontextmanager
    async def fake_stream(**kwargs):
        captured.update(kwargs)

        async def text_stream():
            yield "o"
            yield "k"

        async def get_final_message():
            return _final_message()

        yield SimpleNamespace(text_stream=text_stream(), get_final_message=get_final_message)

    c = AnthropicClient(api_key="x")
    c._client = SimpleNamespace(messages=SimpleNamespace(stream=fake_stream))
    chunks = [ch async for ch in c.chat_stream(MESSAGES, temperature=0.7)]

    inspect.signature(AsyncMessages.stream).bind(None, **captured)
    assert "temperature" not in captured
    assert "extra_body" not in captured
    assert "".join(ch.content for ch in chunks) == "ok" and chunks[-1].done


def _refusal(message: str):
    import anthropic
    import httpx

    response = httpx.Response(400, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    return anthropic.BadRequestError(message, response=response, body=None)


@pytest.mark.asyncio
async def test_effort_goes_in_the_request_body_and_a_model_that_refuses_it_still_answers(monkeypatch):
    import services.llm.anthropic_client as module

    monkeypatch.setattr(module, "_NO_EFFORT", set())
    calls: list[dict] = []

    @asynccontextmanager
    async def fake_stream(**kwargs):
        calls.append(kwargs)
        if kwargs["model"] == "old-model" and "extra_body" in kwargs:
            raise _refusal("output_config.effort: Extra inputs are not permitted")

        async def text_stream():
            yield "ok"

        async def get_final_message():
            return _final_message()

        yield SimpleNamespace(text_stream=text_stream(), get_final_message=get_final_message)

    accepts = AnthropicClient(api_key="x", model="new-model")
    accepts._client = SimpleNamespace(messages=SimpleNamespace(stream=fake_stream))
    await anext(accepts.chat_stream(MESSAGES, effort="low"))
    inspect.signature(AsyncMessages.stream).bind(None, **calls[0])
    assert calls[0]["extra_body"] == {"output_config": {"effort": "low"}}

    calls.clear()
    refuses = AnthropicClient(api_key="x", model="old-model")
    refuses._client = SimpleNamespace(messages=SimpleNamespace(stream=fake_stream))
    first = [ch async for ch in refuses.chat_stream(MESSAGES, effort="low")]
    second = [ch async for ch in refuses.chat_stream(MESSAGES, effort="low")]

    assert "".join(ch.content for ch in first) == "".join(ch.content for ch in second) == "ok"
    # Asked once with the level, answered without it, and not asked that way again.
    assert ["extra_body" in c for c in calls] == [True, False, False]


@pytest.mark.asyncio
async def test_a_spoken_turn_caches_its_instructions_and_not_what_changes(monkeypatch):
    captured: dict = {}

    @asynccontextmanager
    async def fake_stream(**kwargs):
        captured.update(kwargs)

        async def text_stream():
            yield "ok"

        async def get_final_message():
            return _final_message()

        yield SimpleNamespace(text_stream=text_stream(), get_final_message=get_final_message)

    c = AnthropicClient(api_key="x")
    c._client = SimpleNamespace(messages=SimpleNamespace(stream=fake_stream))
    spoken = [MESSAGES[0], {"role": "system", "content": "# RIGHT NOW\nCalendar: nothing"}, MESSAGES[1]]
    [ch async for ch in c.chat_stream(spoken, cache_system=True)]

    inspect.signature(AsyncMessages.stream).bind(None, **captured)
    assert captured["system"] == [
        {"type": "text", "text": "Be brief.", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "# RIGHT NOW\nCalendar: nothing"},
    ]
    assert captured["messages"] == [{"role": "user", "content": "hi"}]


@pytest.mark.asyncio
async def test_a_refusal_that_is_not_about_effort_is_not_swallowed(monkeypatch):
    import anthropic

    import services.llm.anthropic_client as module

    monkeypatch.setattr(module, "_NO_EFFORT", set())

    @asynccontextmanager
    async def fake_stream(**kwargs):
        raise _refusal("prompt is too long")
        yield  # pragma: no cover

    c = AnthropicClient(api_key="x")
    c._client = SimpleNamespace(messages=SimpleNamespace(stream=fake_stream))
    with pytest.raises(anthropic.BadRequestError):
        [ch async for ch in c.chat_stream(MESSAGES, effort="low")]


@pytest.mark.asyncio
async def test_the_tool_list_is_cached_at_its_last_tool_and_usage_counts_the_cache():
    captured: dict = {}
    two_tools = [TOOLS[0], {"type": "function", "function": {"name": "g", "description": "d", "parameters": {"type": "object", "properties": {}}}}]

    async def fake_create(**kwargs):
        captured.update(kwargs)
        message = _final_message()
        # A cache hit: Anthropic reports only the uncached remainder as input_tokens.
        message.usage = SimpleNamespace(input_tokens=40, output_tokens=7, cache_read_input_tokens=25000, cache_creation_input_tokens=300)
        return message

    c = AnthropicClient(api_key="x")
    c._client = SimpleNamespace(messages=SimpleNamespace(create=fake_create))
    chunk = await c.chat(MESSAGES, tools=two_tools)

    inspect.signature(AsyncMessages.create).bind(None, **captured)
    assert [t.get("cache_control") for t in captured["tools"]] == [None, {"type": "ephemeral"}]
    assert "cache_control" not in two_tools[-1] and "cache_control" not in two_tools[-1]["function"]
    assert (chunk.input_tokens, chunk.cache_read_tokens, chunk.cache_write_tokens, chunk.output_tokens) == (25340, 25000, 300, 7)
