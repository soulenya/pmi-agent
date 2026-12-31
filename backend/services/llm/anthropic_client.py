"""
Anthropic (Claude) chat client — streaming and non-streaming.
Implements the same StreamChunk interface as OllamaClient.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator

import anthropic

from services.llm.ollama import StreamChunk

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-sonnet-5"
# Streaming calls (chat + tool use, incl. file generation) — generous so long
# documents produced inside a single tool-call argument are not truncated.
MAX_TOKENS_STREAM = 32768
# Non-streaming utility calls; kept lower because the SDK discourages large
# max_tokens on non-streaming requests (10-minute limit heuristics).
MAX_TOKENS = 8192

# `temperature` is accepted by chat()/chat_stream() for interface parity with
# OllamaClient and OpenAIClient but is NOT sent to Anthropic: the API deprecated
# it for Claude 5 models and SDK 2.x removed the parameter from
# messages.create()/stream() altogether (passing it raises TypeError, which
# surfaced in chat as "AsyncMessages.stream() got an unexpected keyword
# argument 'temperature'" after the 5.29.0 dependency upgrade).

# A model and effort level the API refused: asked once, then left alone.
_NO_EFFORT: set[tuple[str, str]] = set()


class AnthropicClient:
    """Async Anthropic client matching OllamaClient's interface."""

    def __init__(self, api_key: str, model: str | None = None) -> None:
        self._client = anthropic.AsyncAnthropic(api_key=api_key)
        self._model = model or DEFAULT_MODEL

    def _split_messages(self, messages: list[dict]) -> tuple[str | None, list[dict]]:
        """
        Anthropic requires system prompt separate from messages array.
        Also converts tool-result and assistant-with-tool-calls messages to
        the Anthropic content-block format.
        Returns (system_prompt, user_assistant_messages).
        """
        system: str | None = None
        filtered: list[dict] = []
        for m in messages:
            role = m.get("role", "")
            if role == "system":
                system = (system or "") + m.get("content", "")

            elif role == "tool":
                # Convert OpenAI-style tool result to Anthropic tool_result block
                # (executor uses role=tool for non-prompt-tools providers)
                # We use tc_id stored in the message; fall back to empty string
                tc_id = m.get("tool_use_id") or m.get("tool_call_id") or ""
                filtered.append({
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": tc_id,
                        "content": m.get("content", ""),
                    }],
                })

            elif role == "assistant" and m.get("tool_calls"):
                # Convert internal tool_calls list to Anthropic content blocks
                content_blocks: list[dict] = []
                text = m.get("content") or ""
                if text:
                    content_blocks.append({"type": "text", "text": text})
                for tc in m["tool_calls"]:
                    fn = tc.get("function", {})
                    content_blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id", f"toolu_{fn.get('name', 'fn')}"),
                        "name": fn.get("name", ""),
                        "input": fn.get("arguments", {}),
                    })
                filtered.append({"role": "assistant", "content": content_blocks})

            else:
                # NOTE: content may be a string OR a list of Anthropic content
                # blocks (image / document / text) — vision document extraction
                # relies on list-form content passing through untouched.
                filtered.append({"role": role, "content": m.get("content", "")})
        return system, filtered

    @staticmethod
    def _system_blocks(messages: list[dict]) -> list[dict]:
        """The system messages as separate blocks, the first one cached."""
        blocks = [
            {"type": "text", "text": m.get("content", "")}
            for m in messages
            if m.get("role") == "system" and m.get("content")
        ]
        if blocks:
            blocks[0]["cache_control"] = {"type": "ephemeral"}
        return blocks

    def _convert_tools(self, tools: list[dict]) -> list[dict]:
        """Convert Ollama/OpenAI tool format to Anthropic format."""
        result = []
        for t in tools:
            fn = t.get("function", {})
            result.append({
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
            })
        if result:
            # One cache breakpoint, on the last tool. Tools come first in
            # Anthropic's tools -> system -> messages order, so the whole list
            # (the largest unchanging part of an agent call, re-sent on every
            # tool round) is read from the cache instead of processed again,
            # whatever the system prompt and history then hold. A list below
            # the model's minimum is simply sent as usual.
            result[-1]["cache_control"] = {"type": "ephemeral"}
        return result

    def _usage(self, usage, cached_tools: bool) -> tuple[int, int, int, int]:
        """(prompt tokens, output tokens, read from cache, written to cache)."""
        if not usage:
            return 0, 0, 0, 0
        read = getattr(usage, "cache_read_input_tokens", 0) or 0
        written = getattr(usage, "cache_creation_input_tokens", 0) or 0
        # With a breakpoint set, usage.input_tokens counts only what followed
        # it; the prompt's real size is all three together.
        prompt = (usage.input_tokens or 0) + read + written
        output = usage.output_tokens or 0
        if cached_tools:
            # The only way to tell a cache hit from a miss.
            logger.info(
                "anthropic %s: prompt=%d (cache read=%d, cache write=%d) output=%d",
                self._model, prompt, read, written, output,
            )
        return prompt, output, read, written

    async def chat_stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.3,  # accepted, not sent — see module note
        effort: str | None = None,
        cache_system: bool = False,
    ) -> AsyncGenerator[StreamChunk, None]:
        """Stream chat completion tokens.

        ``effort`` (low … max) is how hard the model thinks before it writes;
        None leaves it to the model. ``cache_system`` caches the first system
        message as well as the tools, for a turn that sends it pass after pass;
        system messages after the first are sent uncached, so what changes
        between turns belongs there.
        """
        system, filtered = self._split_messages(messages)
        kwargs: dict = {
            "model": self._model,
            "max_tokens": MAX_TOKENS_STREAM,
            "messages": filtered,
        }
        if system:
            kwargs["system"] = self._system_blocks(messages) if cache_system else system
        if tools:
            kwargs["tools"] = self._convert_tools(tools)
        if effort and (self._model, effort) not in _NO_EFFORT:
            # Not a named argument of the SDK; this is where the API takes it.
            kwargs["extra_body"] = {"output_config": {"effort": effort}}

        tool_calls: list[dict] = []
        usage = (0, 0, 0, 0)

        while True:
            started = False
            try:
                async with self._client.messages.stream(**kwargs) as stream:
                    started = True
                    # stream.text_stream is the SDK's reliable way to get text tokens.
                    # It handles all internal SSE events correctly across SDK versions.
                    async for text_chunk in stream.text_stream:
                        yield StreamChunk(
                            content=text_chunk,
                            done=False,
                            model=self._model,
                        )

                    # get_final_message() waits for the stream to complete and returns
                    # the full Message object including all tool_use blocks.
                    final = await stream.get_final_message()
                    usage = self._usage(final.usage, bool(tools))

                    for block in final.content:
                        if block.type == "tool_use":
                            tool_calls.append({
                                "id": block.id,
                                "function": {
                                    "name": block.name,
                                    "arguments": block.input,  # already a dict
                                }
                            })
                break
            except anthropic.BadRequestError as exc:
                # A model that does not take the setting answers the turn without it.
                if started or "extra_body" not in kwargs or "effort" not in str(exc):
                    raise
                _NO_EFFORT.add((self._model, effort or ""))
                del kwargs["extra_body"]
                logger.warning("%s does not take effort=%s; continuing without it", self._model, effort)

        yield StreamChunk(
            content="",
            tool_calls=tool_calls,
            done=True,
            model=self._model,
            input_tokens=usage[0],
            output_tokens=usage[1],
            cache_read_tokens=usage[2],
            cache_write_tokens=usage[3],
        )

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.3,  # accepted, not sent — see module note
    ) -> StreamChunk:
        """Non-streaming single call."""
        system, filtered = self._split_messages(messages)
        kwargs: dict = {
            "model": self._model,
            "max_tokens": MAX_TOKENS,
            "messages": filtered,
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = self._convert_tools(tools)

        resp = await self._client.messages.create(**kwargs)

        content = ""
        tool_calls: list[dict] = []
        for block in resp.content:
            if block.type == "text":
                content += block.text
            elif block.type == "tool_use":
                tool_calls.append({
                    "id": block.id,
                    "function": {
                        "name": block.name,
                        "arguments": block.input,
                    }
                })

        usage = self._usage(resp.usage, bool(tools))
        return StreamChunk(
            content=content,
            tool_calls=tool_calls,
            done=True,
            model=self._model,
            input_tokens=usage[0],
            output_tokens=usage[1],
            stop_reason=getattr(resp, "stop_reason", "") or "",
            cache_read_tokens=usage[2],
            cache_write_tokens=usage[3],
        )

    async def is_available(self) -> bool:
        try:
            await self._client.models.list()
            return True
        except Exception:
            return False

    @staticmethod
    def build_tool_result_message(tc_id: str, tool_name: str, result: str) -> dict:
        """Return a properly formatted tool result message for Anthropic."""
        return {
            "role": "user",
            "content": [{
                "type": "tool_result",
                "tool_use_id": tc_id or f"toolu_{tool_name}",
                "content": result,
            }],
        }
