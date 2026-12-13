"""Native Mistral Chat Completions request policy.

Mistral's request body differs from generic OpenAI-shaped Chat Completions, and
its assistant ``content`` can contain provider-authentic ThinkChunk objects.
The HTTP/SSE/tool/usage engine is nevertheless identical, so this module only
owns request policy plus a structured-content codec.
"""
from __future__ import annotations

from ... import secure_http

import json
import urllib.request
from collections.abc import Callable
from typing import Any

from ...resource_contracts import ModelSpec, ProviderSpec
from ..base import make_chat_text, ProviderError, ProviderInterrupted
from ..wire_contracts import native_chat_off_value
from ..chat_completions_common import (
    ChatContentCodec,
    native_chat_body,
    run_native_chat_completion,
)


class MistralChatError(ProviderError):
    pass


class MistralChatInterrupted(ProviderInterrupted, MistralChatError):
    pass


def _body(
    provider: ProviderSpec,
    model_id: str,
    messages: list[dict[str, Any]],
    *,
    reasoning_effort: str | None,
    thinking_mode: str,
    model: ModelSpec | None,
    cache_key: str,
    tools: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    body = native_chat_body(provider, model_id, messages, tools=tools, thinking_mode=thinking_mode)
    # The native Mistral profile owns this wire value; an old extra_body effort
    # must not silently override an explicit Off, even when a saved model
    # capability is incomplete. The envelope keeps other user extensions.
    if thinking_mode == "off":
        body.pop("reasoning_effort", None)

    # Mistral uses one wire parameter for both disabled and enabled effort. Kiro
    # keeps the UI concepts separate so the disable sentinel is never offered as
    # an effort intensity.
    wire = ""
    if thinking_mode == "off":
        wire = native_chat_off_value("mistral-chat-v1", model)
        if model is not None and model.reasoning_can_disable is True and not wire:
            raise MistralChatError("Mistral thinking=off has no declared wire value", failover_allowed=False)
    elif reasoning_effort and (
        model is None or not model.effort_supported_levels or reasoning_effort in model.effort_supported_levels
    ):
        wire = reasoning_effort
    if wire:
        body["reasoning_effort"] = wire

    if cache_key:
        body.setdefault("prompt_cache_key", cache_key)
    return body


def _visible_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        str(block.get("text") or "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    )


def _thinking_text(content: Any) -> str:
    if not isinstance(content, list):
        return ""
    out: list[str] = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "thinking":
            continue
        thinking = block.get("thinking")
        if isinstance(thinking, str):
            out.append(thinking)
        elif isinstance(thinking, list):
            out.extend(
                item["text"]
                for item in thinking
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
            )
    return "".join(out)


def _merge_content(acc: list[dict[str, Any]], incoming: Any) -> None:
    """Merge streamed Mistral chunks while retaining replayable native shape."""

    if isinstance(incoming, str):
        if not incoming:
            return
        if acc and acc[-1].get("type") == "text":
            acc[-1]["text"] = str(acc[-1].get("text") or "") + incoming
        else:
            acc.append({"type": "text", "text": incoming})
        return
    if not isinstance(incoming, list):
        return
    for raw in incoming:
        if not isinstance(raw, dict):
            continue
        block = json.loads(json.dumps(raw))
        kind = str(block.get("type") or "")
        if kind == "text" and isinstance(block.get("text"), str):
            text = block["text"]
            if acc and acc[-1].get("type") == "text":
                acc[-1]["text"] = str(acc[-1].get("text") or "") + text
            else:
                acc.append(block)
            continue
        if kind == "thinking" and isinstance(block.get("thinking"), list):
            text = "".join(
                str(item.get("text") or "")
                for item in block["thinking"]
                if isinstance(item, dict) and item.get("type") == "text"
            )
            if text and acc and acc[-1].get("type") == "thinking" and isinstance(acc[-1].get("thinking"), list):
                inner = acc[-1]["thinking"]
                if inner and isinstance(inner[-1], dict) and inner[-1].get("type") == "text":
                    inner[-1]["text"] = str(inner[-1].get("text") or "") + text
                else:
                    inner.append({"type": "text", "text": text})
            else:
                acc.append(block)
            continue
        acc.append(block)


def _finalize_content(state: list[dict[str, Any]], fallback_text: str) -> Any:
    return state if state else fallback_text


_MISTRAL_CONTENT_CODEC = ChatContentCodec(
    new_stream_state=list,
    merge_stream_content=_merge_content,
    visible_text=_visible_text,
    reasoning_text=_thinking_text,
    finalize_stream_content=_finalize_content,
)


def chat_completion_turn(
    provider: ProviderSpec,
    model_id: str,
    messages: list[dict[str, Any]],
    on_text: Callable[[str], None],
    *,
    on_reasoning: Callable[[str], None] | None = None,
    reasoning_effort: str | None = None,
    thinking_mode: str = "",
    model: ModelSpec | None = None,
    cache_key: str = "",
    tools: list[dict[str, Any]] | None = None,
    should_interrupt: Callable[[], bool] | None = None,
):
    body = _body(
        provider,
        model_id,
        messages,
        reasoning_effort=reasoning_effort,
        thinking_mode=thinking_mode,
        model=model,
        cache_key=cache_key,
        tools=tools,
    )
    return run_native_chat_completion(
        provider,
        model_id,
        body,
        on_text,
        on_reasoning=on_reasoning,
        should_interrupt=should_interrupt,
        error_type=MistralChatError,
        interrupted_type=MistralChatInterrupted,
        content_codec=_MISTRAL_CONTENT_CODEC,
        opener=secure_http.open_request,
    )


# Legacy text/compaction API delegates to the current replaceable Turn entry.
chat_completion = make_chat_text(lambda: chat_completion_turn)
