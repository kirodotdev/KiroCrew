"""Shared engine for native OpenAI-shaped Chat Completions transports.

Zhipu, Moonshot, Qwen and Xiaomi each have real provider-specific reasoning
controls, but their HTTP response envelope, SSE deltas, function calls, usage
shape and native assistant replay are the same. This module owns that common
wire engine; the vendor modules only build their request body and error types.
"""
from __future__ import annotations

from .. import secure_http

import copy
import json
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from ..resource_contracts import ModelSpec, ProviderSpec
from .base import ChatTurn, make_chat_text, ProviderError, ProviderInterrupted, ProviderTransportError, ToolCall, UsageInfo, matching_context
from .http_sse import InterruptibleResponse, iter_sse_events, parse_sse_json_object as _parse_sse_json_object, post_json, read_response_bytes, standard_json_headers


def endpoint(provider: ProviderSpec) -> str:
    path = provider.chat_completions_path or "/chat/completions"
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return f"{provider.base_url.rstrip('/')}/{path.lstrip('/')}"


def official_chat_target(provider: ProviderSpec, host: str, paths: frozenset[str]) -> bool:
    """Gate implicit native extensions on the actual HTTPS request target.

    Preset labels are metadata, not wire or trust evidence.
    """
    try:
        target = urlsplit(endpoint(provider))
        return (target.scheme == "https" and target.hostname == host
                and target.username is None and target.password is None
                and target.port in (None, 443) and not target.query
                and not target.fragment and target.path in paths)
    except (ValueError, TypeError):
        return False


def deepseek_chat_target(provider: ProviderSpec) -> bool:
    return official_chat_target(provider, "api.deepseek.com", frozenset({
        "/chat/completions", "/v1/chat/completions", "/beta/chat/completions",
    }))


def mistral_cache_target(provider: ProviderSpec) -> bool:
    return official_chat_target(provider, "api.mistral.ai", frozenset({
        "/v1/chat/completions",
    }))


def headers(provider: ProviderSpec) -> dict[str, str]:
    return standard_json_headers(provider)


def discard_stale_chat_reasoning(body: dict[str, Any], thinking_mode: str) -> None:
    """Prevent saved provider extras from defeating an explicit thinking lock.

    Native adapters add the *verified* on/off wire value afterwards. Retain
    unrelated extension fields, including other chat-template configuration.
    This works on an independent deep copy of the provider's saved extras.
    """
    if thinking_mode == "off":
        for key in ("thinking", "enable_thinking", "reasoning_effort",
                    "thinking_budget", "thinking_token_budget"):
            body.pop(key, None)
    elif thinking_mode == "on":
        if str(body.get("reasoning_effort") or "").lower() in {"none", "off", "disabled"}:
            body.pop("reasoning_effort")
        if body.get("enable_thinking") is False:
            body.pop("enable_thinking")
        current = body.get("thinking")
        if isinstance(current, dict) and str(current.get("type") or "").lower() in {"off", "disabled"}:
            body.pop("thinking")
    else:
        return
    template = body.get("chat_template_kwargs")
    if isinstance(template, dict):
        for key in ("enable_thinking", "thinking"):
            value = template.get(key)
            if (thinking_mode == "off" or value is False or
                    (isinstance(value, str) and value.lower() in {"off", "disabled"})):
                template.pop(key, None)
        if not template:
            body.pop("chat_template_kwargs")


def native_chat_body(
    provider: ProviderSpec,
    model_id: str,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    allow_temperature: bool = True,
    include_usage: bool = False,
    thinking_mode: str = "",
) -> dict[str, Any]:
    """Shared request envelope; vendor-specific thinking controls stay in adapters.

    Make a fresh envelope with independent nested settings so vendor-specific
    changes cannot leak into another session's ProviderSpec.extra_body.
    """
    body: dict[str, Any] = copy.deepcopy(dict(provider.extra_body))
    discard_stale_chat_reasoning(body, thinking_mode)
    body.update({"model": model_id, "messages": replay_native_messages(provider, messages), "stream": provider.stream})
    if allow_temperature and provider.temperature is not None:
        body["temperature"] = provider.temperature
    if tools:
        body["tools"] = tools
        body.setdefault("tool_choice", "auto")
    if include_usage and provider.stream:
        options = dict(body["stream_options"]) if isinstance(body.get("stream_options"), dict) else {}
        options.setdefault("include_usage", True)
        body["stream_options"] = options
    return body




def replay_native_messages(provider: ProviderSpec, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replay provider-authentic assistant state only to the transport that made it."""

    out: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if str(message.get("role") or "") == "assistant":
            context = matching_context(message, provider)
            native = context.get("message") if context else None
            if isinstance(native, dict) and native.get("role") == "assistant":
                out.append(json.loads(json.dumps(native)))
                continue
        out.append({k: v for k, v in message.items() if not str(k).startswith("_kiro_")})
    return out


def visible_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        text = block.get("text")
        if isinstance(text, str):
            parts.append(text)
    return "".join(parts)


def _no_reasoning(_content: Any) -> str:
    return ""


def _new_text_stream() -> list[str]:
    return []


def _merge_text_stream(state: list[str], incoming: Any) -> None:
    if isinstance(incoming, str) and incoming:
        state.append(incoming)


def _finalize_text_stream(state: list[str], fallback_text: str) -> Any:
    return "".join(state) if state else (fallback_text or None)


@dataclass(frozen=True)
class ChatContentCodec:
    """Inject only the content-shape differences into the shared Chat engine.

    HTTP, SSE, usage and tool-call semantics remain common. A provider whose
    assistant content is structured (Mistral ThinkChunk is the motivating case)
    supplies five pure operations rather than cloning the entire transport.
    """

    new_stream_state: Callable[[], Any]
    merge_stream_content: Callable[[Any, Any], None]
    visible_text: Callable[[Any], str]
    reasoning_text: Callable[[Any], str]
    finalize_stream_content: Callable[[Any, str], Any]


DEFAULT_CHAT_CONTENT_CODEC = ChatContentCodec(
    new_stream_state=_new_text_stream,
    merge_stream_content=_merge_text_stream,
    visible_text=visible_text,
    reasoning_text=_no_reasoning,
    finalize_stream_content=_finalize_text_stream,
)

def usage_info(raw: Any) -> UsageInfo:
    if not isinstance(raw, dict):
        return UsageInfo()

    def _int(value: Any) -> int:
        if isinstance(value, bool):
            return 0
        if isinstance(value, int):
            return max(0, value)
        if isinstance(value, float) and value >= 0:
            return int(value)
        return 0

    prompt_details = raw.get("prompt_tokens_details")
    if not isinstance(prompt_details, dict):
        prompt_details = raw.get("input_tokens_details")
    completion_details = raw.get("completion_tokens_details")
    if not isinstance(completion_details, dict):
        completion_details = raw.get("output_tokens_details")
    if not isinstance(prompt_details, dict):
        prompt_details = {}
    if not isinstance(completion_details, dict):
        completion_details = {}
    return UsageInfo(
        input_tokens=_int(raw.get("prompt_tokens", raw.get("input_tokens"))),
        output_tokens=_int(raw.get("completion_tokens", raw.get("output_tokens"))),
        cached_tokens=_int(prompt_details.get("cached_tokens", raw.get("prompt_cache_hit_tokens"))),
        reasoning_tokens=_int(completion_details.get("reasoning_tokens")),
        cached_tokens_reported="cached_tokens" in prompt_details or "prompt_cache_hit_tokens" in raw,
        reasoning_tokens_reported="reasoning_tokens" in completion_details,
    )


def parse_tool_calls(raw_calls: Any) -> tuple[ToolCall, ...]:
    if not isinstance(raw_calls, list):
        return ()
    out: list[ToolCall] = []
    for idx, raw in enumerate(raw_calls):
        if not isinstance(raw, dict):
            continue
        fn = raw.get("function")
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"]:
            continue
        args = fn.get("arguments")
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
        out.append(ToolCall(str(raw.get("id") or f"call_{idx}"), fn["name"], args))
    return tuple(out)


@dataclass(frozen=True)
class ChatResponseProfile:
    """Wire differences between native and generic Chat Completions responses.

    Generic gateways have no trusted replay context and may expose the older
    ``reasoning`` delta. Keep these differences declarative so neither adapter
    owns a second streaming parser.
    """

    retain_context: bool = True
    reasoning_fallback_key: str = ""
    nonstream_content_text: Callable[[Any], str] | None = None
    parse_calls: Callable[[Any], tuple[ToolCall, ...]] = parse_tool_calls
    reasoning_before_text: bool = False




def provider_context(provider: ProviderSpec, message: dict[str, Any]) -> dict[str, Any]:
    return {
        "provider_id": provider.id,
        "transport": provider.type,
        "data": {"message": json.loads(json.dumps(message))},
    }


def _append_tool_delta(parts: dict[int, dict[str, Any]], raw_calls: Any) -> None:
    if not isinstance(raw_calls, list):
        return
    for raw in raw_calls:
        if not isinstance(raw, dict):
            continue
        idx = raw.get("index")
        if not isinstance(idx, int):
            idx = len(parts)
        acc = parts.setdefault(idx, {"id": "", "name": "", "arguments": []})
        if isinstance(raw.get("id"), str) and not acc["id"]:
            acc["id"] = raw["id"]
        fn = raw.get("function")
        if isinstance(fn, dict):
            if isinstance(fn.get("name"), str) and not acc["name"]:
                acc["name"] = fn["name"]
            if isinstance(fn.get("arguments"), str):
                acc["arguments"].append(fn["arguments"])


def _raw_tool_calls(parts: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx, acc in sorted(parts.items()):
        if not acc["name"]:
            continue
        rows.append({
            "id": acc["id"] or f"call_{idx}",
            "type": "function",
            "function": {"name": acc["name"], "arguments": "".join(acc["arguments"])},
        })
    return rows


def make_native_chat_turn(
    *,
    build_body: Callable[..., dict[str, Any]],
    error_type: type[ProviderError],
    interrupted_type: type[ProviderInterrupted],
    opener: Callable[[], Callable[..., Any]],
) -> Callable[..., ChatTurn]:
    """Bind vendor request policy to the common wire engine once.

    The opener is resolved at call time so runtime instrumentation and test
    overrides of secure_http.open_request keep working after module import.
    """
    def chat_completion_turn(
        provider: ProviderSpec, model_id: str, messages: list[dict[str, Any]],
        on_text: Callable[[str], None], *,
        on_reasoning: Callable[[str], None] | None = None,
        reasoning_effort: str | None = None, thinking_mode: str = "",
        model: ModelSpec | None = None, cache_key: str = "",
        tools: list[dict[str, Any]] | None = None,
        should_interrupt: Callable[[], bool] | None = None,
    ) -> ChatTurn:
        del cache_key  # Native Chat Completions does not use BYO cache keys.
        body = build_body(
            provider, model_id, messages, reasoning_effort=reasoning_effort,
            thinking_mode=thinking_mode, model=model, tools=tools,
        )
        return run_native_chat_completion(
            provider, model_id, body, on_text,
            on_reasoning=on_reasoning, should_interrupt=should_interrupt,
            error_type=error_type, interrupted_type=interrupted_type, opener=opener(),
        )

    chat_completion_turn.__module__ = build_body.__module__
    return chat_completion_turn


def make_native_chat_text(
    get_turn: Callable[[], Callable[..., ChatTurn]],
) -> Callable[..., str]:
    """Compatibility export for native adapters using the shared text API."""
    return make_chat_text(get_turn)


def run_native_chat_completion(
    provider: ProviderSpec,
    model_id: str,
    body: dict[str, Any],
    on_text: Callable[[str], None],
    *,
    on_reasoning: Callable[[str], None] | None,
    should_interrupt: Callable[[], bool] | None,
    error_type: type[ProviderError],
    interrupted_type: type[ProviderInterrupted],
    content_codec: ChatContentCodec = DEFAULT_CHAT_CONTENT_CODEC,
    response_profile: ChatResponseProfile = ChatResponseProfile(),
    opener: Callable[..., Any] = secure_http.open_request,
) -> ChatTurn:
    """Execute the shared native Chat Completions response protocol."""

    if should_interrupt is not None and should_interrupt():
        raise interrupted_type("")

    target = endpoint(provider)
    try:
        if secure_http.origin(target) != secure_http.origin(provider.base_url):
            raise error_type("absolute chat endpoint must match configured provider origin", failover_allowed=False)
    except secure_http.UnsafeEndpoint:
        raise error_type("invalid configured chat endpoint", failover_allowed=False) from None
    response = post_json(
        url=target,
        headers=headers(provider),
        body=body,
        timeout_seconds=provider.timeout_seconds,
        error_type=error_type,
        opener=opener,
    )

    with InterruptibleResponse(response, should_interrupt) as response:
        content_type = response.headers.get("Content-Type", "").lower()
        if (not provider.stream) or ("text/event-stream" not in content_type):
            try:
                payload = json.loads(
                    read_response_bytes(
                        response,
                        should_interrupt,
                        interrupted_type=interrupted_type,
                    ).decode("utf-8")
                )
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise error_type("response was not valid JSON/SSE") from exc
            if not isinstance(payload, dict):
                raise error_type("response JSON root was not an object")
            error = payload.get("error")
            if isinstance(error, dict) and isinstance(error.get("message"), str):
                raise error_type(error["message"])
            choices = payload.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise error_type("response did not contain choices[0]")
            finish_reason = str(choices[0].get("finish_reason") or "")
            if finish_reason in {"length", "content_filter"}:
                failure = error_type(f"upstream chat response incomplete ({finish_reason}); no tools executed")
                failure.reason_code = "output_truncated" if finish_reason == "length" else "content_filtered"
                if isinstance(payload.get("usage"), dict):
                    failure.reported_usage = usage_info(payload["usage"])
                raise failure
            message = choices[0].get("message")
            if not isinstance(message, dict):
                raise error_type("response did not contain choices[0].message")
            content = message.get("content")
            text = (response_profile.nonstream_content_text or content_codec.visible_text)(content)
            content_reasoning = content_codec.reasoning_text(content)
            field_reasoning = message.get("reasoning_content")
            if not isinstance(field_reasoning, str) and response_profile.reasoning_fallback_key:
                field_reasoning = message.get(response_profile.reasoning_fallback_key)
            if content_reasoning and on_reasoning is not None:
                on_reasoning(content_reasoning)
            if isinstance(field_reasoning, str) and field_reasoning and on_reasoning is not None:
                on_reasoning(field_reasoning)
            if text:
                on_text(text)
            if should_interrupt is not None and should_interrupt():
                raise interrupted_type(text)
            native = {
                k: json.loads(json.dumps(v))
                for k, v in message.items()
                if k in {"role", "content", "reasoning_content", "tool_calls", "name"}
            }
            native.setdefault("role", "assistant")
            return ChatTurn(
                text=text,
                tool_calls=response_profile.parse_calls(message.get("tool_calls")),
                usage=usage_info(payload.get("usage")),
                served_model=str(payload.get("model") or model_id),
                provider_context=provider_context(provider, native) if response_profile.retain_context else None,
            )

        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        plain_text = content_codec is DEFAULT_CHAT_CONTENT_CODEC
        content_state = None if plain_text else content_codec.new_stream_state()
        call_parts: dict[int, dict[str, Any]] = {}
        usage = UsageInfo()
        usage_reported = False
        served_model = model_id
        stream_finished = False
        done_received = False
        finish_reason = ""
        try:
            for event_name, data in iter_sse_events(response, should_interrupt):
                if should_interrupt is not None and should_interrupt():
                    raise interrupted_type("".join(text_parts))
                if data == "[DONE]":
                    stream_finished = True
                    done_received = True
                    break
                if not data:
                    continue
                event = _parse_sse_json_object(data)
                error = event.get("error")
                if isinstance(error, dict) and isinstance(error.get("message"), str):
                    raise error_type(error["message"])
                if isinstance(error, str) and error:
                    raise error_type(error)
                if event_name == "error" or event.get("type") == "error":
                    message = event.get("message")
                    raise error_type(message if isinstance(message, str) and message else "upstream stream error")
                if isinstance(event.get("model"), str) and event["model"]:
                    served_model = event["model"]
                if isinstance(event.get("usage"), dict):
                    usage = usage_info(event["usage"])
                    usage_reported = True
                choices = event.get("choices")
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                    continue
                if choices[0].get("finish_reason") is not None:
                    stream_finished = True
                    finish_reason = str(choices[0]["finish_reason"])
                delta = choices[0].get("delta")
                if not isinstance(delta, dict):
                    continue
                content = delta.get("content")
                if plain_text:
                    # Ordinary chat deltas are append-only strings. Never join the
                    # complete accumulated prefix for each token, or retain a
                    # second list of the same chunks just to replay the assistant.
                    visible_delta = content if isinstance(content, str) else ""
                    content_reasoning_delta = ""
                else:
                    before_text = content_codec.visible_text(content_state)
                    before_content_reasoning = content_codec.reasoning_text(content_state)
                    content_codec.merge_stream_content(content_state, content)
                    after_text = content_codec.visible_text(content_state)
                    after_content_reasoning = content_codec.reasoning_text(content_state)
                    visible_delta = after_text[len(before_text):] if after_text.startswith(before_text) else ""
                    content_reasoning_delta = (
                        after_content_reasoning[len(before_content_reasoning):]
                        if after_content_reasoning.startswith(before_content_reasoning)
                        else ""
                    )
                reasoning = delta.get("reasoning_content")
                if not isinstance(reasoning, str) and response_profile.reasoning_fallback_key:
                    reasoning = delta.get(response_profile.reasoning_fallback_key)
                if response_profile.reasoning_before_text and isinstance(reasoning, str) and reasoning:
                    reasoning_parts.append(reasoning)
                    if on_reasoning is not None:
                        on_reasoning(reasoning)
                if visible_delta:
                    text_parts.append(visible_delta)
                    on_text(visible_delta)
                if content_reasoning_delta and on_reasoning is not None:
                    on_reasoning(content_reasoning_delta)
                if not response_profile.reasoning_before_text and isinstance(reasoning, str) and reasoning:
                    reasoning_parts.append(reasoning)
                    if on_reasoning is not None:
                        on_reasoning(reasoning)
                _append_tool_delta(call_parts, delta.get("tool_calls"))

        except ProviderTransportError as exc:
            # A complete choice is authoritative even if the HTTP tail (often
            # only usage/[DONE]) breaks. Never accept a malformed SSE event,
            # partial tool arguments, or an unconfirmed choice as completed.
            if (not getattr(exc, "response_read_failed", False)
                    or finish_reason not in {"stop", "tool_calls", "length", "content_filter"}):
                raise
            # Missing usage remains unreported; no estimated billing receipt.

        if should_interrupt is not None and should_interrupt():
            raise interrupted_type("".join(text_parts))
        if not stream_finished:
            failure = ProviderTransportError("upstream streaming response closed without a completion marker")
            failure.transport_phase = "stream_read"
            failure.reason_code = "missing_completion_marker"
            raise failure
        raw_calls = _raw_tool_calls(call_parts)
        if not done_received and finish_reason in {"stop", "tool_calls"}:
            # Some HTTP clients report a broken chunk tail as plain EOF.
            # Apply the same validation on both EOF and transport failure.
            if (finish_reason == "tool_calls" and not raw_calls
                    or len(raw_calls) != len(call_parts)
                    or (finish_reason == "stop" and raw_calls)):
                raise ProviderTransportError("upstream stream ended with incomplete tool calls")
            try:
                for call in parse_tool_calls(raw_calls):
                    call.validated_arguments()
            except ValueError:
                raise ProviderTransportError("upstream stream ended with invalid tool arguments") from None
        if finish_reason in {"length", "content_filter"}:
            failure = error_type(f"upstream chat stream incomplete ({finish_reason}); no tools executed")
            failure.reason_code = "output_truncated" if finish_reason == "length" else "content_filtered"
            if usage_reported:
                failure.reported_usage = usage
            raise failure
        text = "".join(text_parts)
        native: dict[str, Any] = {
            "role": "assistant",
            "content": (text or None) if plain_text else content_codec.finalize_stream_content(content_state, text),
        }
        if reasoning_parts:
            native["reasoning_content"] = "".join(reasoning_parts)
        if raw_calls:
            native["tool_calls"] = raw_calls
        return ChatTurn(
            text=text,
            tool_calls=response_profile.parse_calls(raw_calls),
            usage=usage,
            served_model=served_model,
            provider_context=provider_context(provider, native) if response_profile.retain_context else None,
        )
