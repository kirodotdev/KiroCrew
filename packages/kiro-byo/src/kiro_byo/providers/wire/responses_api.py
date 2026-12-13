"""Native OpenAI/DeepSeek Responses API transport.

The Responses API preserves reasoning/function-call items as first-class objects
instead of flattening them into Chat Completions messages.  Keeping those items
in the Kiro session improves multi-step agent/tool fidelity and lets provider
prompt caches see a stable, authentic prefix.
"""
from __future__ import annotations

from ... import secure_http

import copy
import json
import urllib.request
from collections.abc import Callable
from typing import Any

from ...resource_contracts import ModelSpec, ProviderSpec
from ...bailian_contract import reasoning_contract
from ...cardinal.reasoning_control import effort_is_active
from ..wire_projection import native_token_count, project_function_tools
from ..base import make_chat_text, ChatTurn, ProviderError, ProviderInterrupted, ProviderTransportError, ToolCall, UsageInfo, matching_context as _matching_context
from ..capabilities import ResponsesStatePolicy, responses_capabilities
from ..wire_contracts import responses_off_effort
from ..http_sse import (
    InterruptibleResponse as _InterruptibleResponse,
    open_with_state_fallback as _open_with_state_fallback,
    iter_sse_events as _iter_sse_events,
    parse_sse_json_object as _parse_sse_json_object,
    read_response_bytes as _read_response_bytes,
    safe_request_url as _safe_request_url,
    standard_json_headers as _standard_json_headers, default_header,
    payload_error_message as _error,
)


class ResponsesAPIError(ProviderError):
    pass


class ResponsesAPIInterrupted(ProviderInterrupted, ResponsesAPIError):
    pass


def _missing_completion_marker(failure: ProviderTransportError | None) -> ProviderTransportError:
    """Canonical incomplete-stream failure, preserving the original failure."""
    if failure is not None:
        failure.reason_code = "missing_completion_marker"
        return failure
    marker = ProviderTransportError("upstream streaming response closed without a completion marker")
    marker.transport_phase = "stream_read"
    marker.reason_code = "missing_completion_marker"
    return marker


def _apply_responses_state_policy(
    body: dict[str, Any], policy: ResponsesStatePolicy, *, cache_key: str
) -> None:
    if policy.store is True:
        body["store"] = True
    elif policy.store is False:
        body.setdefault("store", False)
    else:
        body.pop("store", None)
    if policy.drop_cache_key:
        body.pop("prompt_cache_key", None)
    elif policy.send_cache_key and cache_key:
        body.setdefault("prompt_cache_key", cache_key)
    if policy.drop_previous_response_id:
        body.pop("previous_response_id", None)
    if policy.include_encrypted_reasoning:
        include = body.get("include") if isinstance(body.get("include"), list) else []
        if "reasoning.encrypted_content" not in include:
            include = [*include, "reasoning.encrypted_content"]
        body["include"] = include


def _endpoint(provider: ProviderSpec) -> str:
    return f"{provider.base_url.rstrip('/')}/responses"


def _headers(provider: ProviderSpec) -> dict[str, str]:
    headers = _standard_json_headers(provider)
    for name, value in responses_capabilities(provider.type).request_headers:
        default_header(headers, name, value)
    return headers


def _text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content or "")
    out: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") in {"text", "input_text", "output_text"} and isinstance(block.get("text"), str):
            out.append(block["text"])
    return "".join(out)


def _content_parts(content: Any, *, assistant: bool = False) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "output_text" if assistant else "input_text", "text": content}] if content else []
    if not isinstance(content, list):
        text = str(content or "")
        return [{"type": "output_text" if assistant else "input_text", "text": text}] if text else []
    out: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = str(block.get("type") or "")
        if kind in {"text", "input_text", "output_text"}:
            text = block.get("text")
            if isinstance(text, str) and text:
                out.append({"type": "output_text" if assistant else "input_text", "text": text})
        elif kind in {"image_url", "input_image"} and not assistant:
            value = block.get("image_url")
            if isinstance(value, dict):
                value = value.get("url")
            if not isinstance(value, str):
                value = block.get("url") if isinstance(block.get("url"), str) else ""
            if value:
                part: dict[str, Any] = {"type": "input_image", "image_url": value}
                detail = block.get("detail")
                if isinstance(detail, str) and detail in {"low", "high", "original", "auto"}:
                    part["detail"] = detail
                out.append(part)
    return out




def _stateful_tail(provider: ProviderSpec, messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Return the newest provider response id and messages after its anchor.

    Qwen Responses and current Hunyuan/TokenHub native Responses support
    ``previous_response_id``.  Reusing the provider's server-side continuation
    avoids retransmitting the whole Kiro history on every agent/tool step while
    keeping a stateless full-history fallback when the remote id expires.
    """
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not isinstance(message, dict) or str(message.get("role") or "") != "assistant":
            continue
        context = _matching_context(message, provider)
        response_id = str(context.get("response_id") or "") if context else ""
        if response_id:
            return response_id, messages[index + 1:]
    return "", messages


def _input_items(provider: ProviderSpec, messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        if role == "system":
            text = _text_from_content(message.get("content"))
            if text:
                instructions.append(text)
            continue
        if role == "assistant":
            context = _matching_context(message, provider)
            raw_output = context.get("output") if context else None
            if isinstance(raw_output, list) and raw_output:
                # Responses items (reasoning/function/message) are valid input
                # items on the next stateless turn and must remain unmodified.
                items.extend(json.loads(json.dumps(raw_output)))
                continue
            parts = _content_parts(message.get("content"), assistant=True)
            if parts:
                items.append({"role": "assistant", "content": parts})
            raw_calls = message.get("tool_calls")
            if isinstance(raw_calls, list):
                for idx, call in enumerate(raw_calls):
                    if not isinstance(call, dict):
                        continue
                    fn = call.get("function")
                    if not isinstance(fn, dict) or not isinstance(fn.get("name"), str):
                        continue
                    args = fn.get("arguments")
                    if not isinstance(args, str):
                        args = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
                    items.append({
                        "type": "function_call",
                        "call_id": str(call.get("id") or f"call_{idx}"),
                        "name": fn["name"],
                        "arguments": args,
                    })
            continue
        if role == "tool":
            output = message.get("content")
            if not isinstance(output, str):
                output = json.dumps(output, ensure_ascii=False) if output is not None else ""
            images = message.get("_kiro_inline_mcp_images")
            if images and provider.type == "openai-responses":
                output = [{"type": "input_text", "text": output}] + [
                    {"type": "input_image", "image_url": f"data:{mime};base64,{data}", "detail": "auto"}
                    for mime, data in images if mime in {"image/png", "image/jpeg", "image/webp"}
                ]
            items.append({
                "type": "function_call_output",
                "call_id": str(message.get("tool_call_id") or ""),
                "output": output,
            })
            continue
        if role in {"user", "developer"}:
            parts = _content_parts(message.get("content"), assistant=False)
            if parts:
                items.append({"role": role, "content": parts})
            continue
        text = _text_from_content(message.get("content"))
        if text:
            items.append({"role": "user", "content": [{"type": "input_text", "text": text}]})
    return "\n\n".join(instructions), items


def _tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return project_function_tools(tools, shape="flat", strict=True)


def _usage(raw: Any) -> UsageInfo:
    if not isinstance(raw, dict):
        return UsageInfo()
    iv = native_token_count
    inp = raw.get("input_tokens_details") if isinstance(raw.get("input_tokens_details"), dict) else {}
    out = raw.get("output_tokens_details") if isinstance(raw.get("output_tokens_details"), dict) else {}
    return UsageInfo(
        input_tokens=iv(raw.get("input_tokens")),
        output_tokens=iv(raw.get("output_tokens")),
        cached_tokens=iv(inp.get("cached_tokens")),
        reasoning_tokens=iv(out.get("reasoning_tokens")),
        cached_tokens_reported="cached_tokens" in inp,
        reasoning_tokens_reported="reasoning_tokens" in out,
    )


def _output_content_text(
    output: Any, *, item_type: str, content_key: str, part_types: frozenset[str]
) -> str:
    if not isinstance(output, list):
        return ""
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != item_type:
            continue
        content = item.get(content_key)
        if isinstance(content, list):
            parts.extend(
                part["text"] for part in content
                if isinstance(part, dict) and part.get("type") in part_types
                and isinstance(part.get("text"), str)
            )
    return "".join(parts)


def _output_text(output: Any) -> str:
    return _output_content_text(output, item_type="message", content_key="content", part_types=frozenset({"output_text", "text"}))


def _reasoning_summary(output: Any) -> str:
    return _output_content_text(output, item_type="reasoning", content_key="summary", part_types=frozenset({"summary_text", "text"}))


def _tool_calls(output: Any) -> tuple[ToolCall, ...]:
    if not isinstance(output, list):
        return ()
    result: list[ToolCall] = []
    for idx, item in enumerate(output):
        if not isinstance(item, dict) or item.get("type") != "function_call":
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        args = item.get("arguments")
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
        result.append(ToolCall(str(item.get("call_id") or item.get("id") or f"call_{idx}"), name, args))
    return tuple(result)


def _reasoning_effort(provider: ProviderSpec, model: ModelSpec | None, thinking_mode: str, effort: str | None, *, wire_model_id: str = "") -> str:
    capabilities = responses_capabilities(provider.type)
    wire_model_id = wire_model_id or (model.wire_model_id if model is not None else "")
    if capabilities.binary_reasoning:
        # MiMo Responses has a binary switch encoded as effort, not graded effort.
        if thinking_mode == "off":
            return "none"
        if thinking_mode == "on" or effort:
            return "high" if effort != "none" or thinking_mode == "on" else "none"
        return ""
    contract = reasoning_contract(provider.base_url, provider.chat_completions_path,
                                  provider.type, wire_model_id)
    if contract is not None:
        if thinking_mode == "off":
            if not contract.can_disable:
                raise ResponsesAPIError(f"{wire_model_id}: thinking-only; Off is unsupported", failover_allowed=False)
            return "none"
        if effort:
            if effort not in contract.levels:
                raise ResponsesAPIError(f"{wire_model_id}: unsupported Responses reasoning effort {effort!r}", failover_allowed=False)
            return effort
        return contract.default_level if thinking_mode == "on" else ""
    if thinking_mode == "off":
        if model is not None and model.reasoning_can_disable is True:
            # A single effort field cannot encode a separate OFF lock and an
            # independent intensity simultaneously; the hard OFF wins.
            return responses_off_effort(provider.type, model.wire_model_id, model.reasoning_disable_value)
        if model is not None and effort_is_active(model, thinking_mode) and effort and effort in model.effort_supported_levels:
            return effort
        return capabilities.reasoning_off_value
    if effort and (model is None or not model.effort_supported_levels or effort in model.effort_supported_levels):
        return effort
    # `enabled`/`adaptive` are thinking switch literals, not reasoning
    # effort levels on an effort-based Responses wire.
    if thinking_mode == "on" and model is not None and model.reasoning_enable_value in model.effort_supported_levels:
        return model.reasoning_enable_value
    return ""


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
    allow_previous: bool = True,
) -> dict[str, Any]:
    capabilities = responses_capabilities(provider.type)
    previous_response_id = ""
    input_messages = messages
    if allow_previous and capabilities.supports_previous_response_id:
        previous_response_id, input_messages = _stateful_tail(provider, messages)
    instructions, items = _input_items(provider, input_messages)
    if previous_response_id:
        # A continuation carries history, not a new request's instructions.
        instructions = "\n\n".join(text for row in messages if row.get("role") == "system"
                                   and (text := _text_from_content(row.get("content"))))
    body: dict[str, Any] = copy.deepcopy(dict(provider.extra_body))
    # Remote state must originate from the scoped transcript, not static config.
    body.pop("previous_response_id", None)
    body.pop("conversation", None)
    contract = reasoning_contract(provider.base_url, provider.chat_completions_path,
                                  provider.type, model_id)
    if contract is not None:
        for key in ("thinking", "enable_thinking", "reasoning_effort", "thinking_budget", "thinking_token_budget"):
            body.pop(key, None)
        template = body.get("chat_template_kwargs")
        if isinstance(template, dict):
            for key in ("thinking", "enable_thinking", "reasoning_effort", "thinking_budget"):
                template.pop(key, None)
            if not template:
                body.pop("chat_template_kwargs", None)
        saved_reasoning = body.get("reasoning")
        if isinstance(saved_reasoning, dict):
            saved_reasoning.pop("effort", None)
            if not saved_reasoning:
                body.pop("reasoning", None)
    # Distinct native Responses families use either reasoning.effort or a
    # thinking switch, never both. An explicit Off discards the stale opposite
    # wire from an older saved provider configuration before resolving policy.
    if thinking_mode == "off":
        body.pop("thinking", None)
        body.pop("reasoning", None)
    elif thinking_mode == "on" and isinstance(body.get("reasoning"), dict):
        if str(body["reasoning"].get("effort") or "").lower() in {"none", "off", "disabled"}:
            body.pop("reasoning")
    body.update({"model": model_id, "input": items, "stream": provider.stream})
    if previous_response_id:
        body["previous_response_id"] = previous_response_id
    if instructions:
        body["instructions"] = instructions
    if provider.temperature is not None:
        body["temperature"] = provider.temperature
    tool_rows = _tools(tools)
    if tool_rows:
        body["tools"] = tool_rows
        body.setdefault("tool_choice", "auto")
    if contract is not None and contract.off_value == "false" and not contract.levels:
        # Official older Qwen hybrid models expose a boolean switch. There is
        # no reason to fabricate a graded effort. The scoped contract above
        # has already removed stale competing fields.
        if reasoning_effort:
            raise ResponsesAPIError(f"{model_id}: no graded Responses reasoning effort supported", failover_allowed=False)
        if thinking_mode in {"on", "off"}:
            body["enable_thinking"] = thinking_mode == "on"
    elif capabilities.reasoning_wire == "thinking-toggle":
        # Some Responses transports expose a deep-thinking toggle instead of an
        # effort vocabulary. Only emit it when the model profile proves support.
        if model is not None and model.reasoning_supported is True:
            if thinking_mode == "off" and model.reasoning_can_disable is True:
                body["thinking"] = {"type": model.reasoning_disable_value or "disabled"}
            elif thinking_mode in {"on", "auto"}:
                body["thinking"] = {"type": model.reasoning_enable_value or model.reasoning_auto_value or "enabled"}
    else:
        wire_effort = _reasoning_effort(provider, model, thinking_mode, reasoning_effort, wire_model_id=model_id)
        if model is not None and model.reasoning_can_disable is True:
            if thinking_mode == "on" and not wire_effort and model.reasoning_default_enabled is not True:
                raise ResponsesAPIError(
                    f"{model_id}: no verified reasoning-effort wire value can enable thinking"
                )
            if thinking_mode == "off" and not wire_effort:
                raise ResponsesAPIError(
                    f"{model_id}: no verified reasoning-effort wire value can disable thinking"
                )
        if wire_effort:
            body["reasoning"] = {"effort": wire_effort}
            if wire_effort != "none":
                for key in capabilities.strip_when_reasoning:
                    body.pop(key, None)
    if model is not None and model.max_output_tokens:
        body.setdefault("max_output_tokens", model.max_output_tokens)
    if capabilities.state_policy is not None:
        _apply_responses_state_policy(body, capabilities.state_policy, cache_key=cache_key)
    for key in capabilities.unsupported_body_fields:
        body.pop(key, None)
    if capabilities.binary_reasoning:
        # Default is thinking enabled. Sampling settings only apply with explicit none.
        reasoning = body.get("reasoning")
        if not isinstance(reasoning, dict) or reasoning.get("effort") != "none":
            if isinstance(reasoning, dict):
                body["reasoning"] = {"effort": "high"}
            for key in capabilities.strip_when_reasoning:
                body.pop(key, None)
    if capabilities.auto_tool_choice_only and "tool_choice" in body and body["tool_choice"] != "auto":
        # The service would silently reinterpret e.g. `none` as automatic tool
        # selection. Never widen an explicit requested tool restriction.
        raise ResponsesAPIError("selected native protocol supports only automatic tool choice", failover_allowed=False)
    return body


def _require_completed_response(response: dict[str, Any]) -> None:
    """Never dispatch tools from an incomplete/failed native Responses turn."""
    err = _error(response)
    if err:
        raise ResponsesAPIError(err)
    raw_status = response.get("status")
    if raw_status is None or raw_status == "completed":
        return  # Older compatible proxies may omit status.
    status = raw_status if isinstance(raw_status, str) and raw_status in {"incomplete", "failed", "cancelled", "queued", "in_progress"} else "unknown"
    details = response.get("incomplete_details")
    reason = str(details.get("reason") or "") if isinstance(details, dict) else ""
    # Only expose the finite status/reason enum, never arbitrary response content.
    if reason not in {"max_output_tokens", "content_filter"}:
        reason = ""
    raise ResponsesAPIError(f"upstream response not completed ({status!s}{': ' + reason if reason else ''}); no tools executed")


def _turn_from_response(provider: ProviderSpec, model_id: str, response: dict[str, Any], *, emitted_text: bool, emitted_reasoning: bool, on_text: Callable[[str], None], on_reasoning: Callable[[str], None] | None = None) -> ChatTurn:
    _require_completed_response(response)
    output = response.get("output") if isinstance(response.get("output"), list) else []
    text = _output_text(output)
    reasoning = _reasoning_summary(output)
    if reasoning and on_reasoning is not None and not emitted_reasoning:
        on_reasoning(reasoning)
    if text and not emitted_text:
        on_text(text)
    return ChatTurn(
        text=text,
        tool_calls=_tool_calls(output),
        usage=_usage(response.get("usage")),
        served_model=str(response.get("model") or model_id),
        provider_context={
            "provider_id": provider.id,
            "transport": provider.type,
            "data": {"output": output, "response_id": str(response.get("id") or "")},
        },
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
) -> ChatTurn:
    if should_interrupt is not None and should_interrupt():
        raise ResponsesAPIInterrupted("")
    body = _body(provider, model_id, messages, reasoning_effort=reasoning_effort, thinking_mode=thinking_mode, model=model, cache_key=cache_key, tools=tools)

    def _open(payload: dict[str, Any]):
        req = urllib.request.Request(_safe_request_url(_endpoint(provider)), data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=_headers(provider), method="POST")
        return secure_http.open_request(req, timeout=provider.timeout_seconds)

    response = _open_with_state_fallback(
        body, open_request=_open,
        state_field="previous_response_id",
        retry_statuses=responses_capabilities(provider.type).previous_response_retry_statuses,
        make_stateless=lambda: _body(
            provider, model_id, messages, reasoning_effort=reasoning_effort,
            thinking_mode=thinking_mode, model=model, cache_key=cache_key,
            tools=tools, allow_previous=False,
        ),
        should_interrupt=should_interrupt, interrupted_type=ResponsesAPIInterrupted,
        error_type=ResponsesAPIError, timeout_seconds=provider.timeout_seconds,
    )

    with _InterruptibleResponse(response, should_interrupt) as response:
        ctype = response.headers.get("Content-Type", "").lower()
        if not provider.stream or "text/event-stream" not in ctype:
            try:
                payload = json.loads(_read_response_bytes(response, should_interrupt, interrupted_type=ResponsesAPIInterrupted).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ResponsesAPIError("response was not valid JSON") from exc
            if not isinstance(payload, dict):
                raise ResponsesAPIError("response JSON root was not an object")
            turn = _turn_from_response(provider, model_id, payload, emitted_text=False, emitted_reasoning=False, on_text=on_text, on_reasoning=on_reasoning)
            if should_interrupt is not None and should_interrupt():
                raise ResponsesAPIInterrupted(turn.text)
            return turn

        text_parts: list[str] = []
        reasoning_streamed = False
        final_response: dict[str, Any] | None = None
        output_done: list[dict[str, Any]] = []
        served_model = model_id
        usage = UsageInfo()
        stream_finished = False
        stream_failure: ProviderTransportError | None = None

        def _events_with_tail_tolerance():
            # Terminal response events are handled in the loop and break
            # immediately, so a tail failure after them cannot surface here.
            # Keep this guard nonetheless: only a broken body read may be
            # deferred, and only a recorded terminal response can absorb it.
            nonlocal stream_failure
            try:
                yield from _iter_sse_events(response, should_interrupt)
            except ProviderTransportError as exc:
                if not getattr(exc, "response_read_failed", False):
                    raise
                stream_failure = exc

        for event_name, data in _events_with_tail_tolerance():
            if should_interrupt is not None and should_interrupt():
                raise ResponsesAPIInterrupted("".join(text_parts))
            if data == "[DONE]":
                stream_finished = True
                break
            if not data:
                continue
            event = _parse_sse_json_object(data)
            etype = str(event.get("type") or event_name)
            err = _error(event)
            if err or etype == "error":
                raise ResponsesAPIError(err or str(event.get("message") or "upstream stream error")[:600])
            if etype in {"response.reasoning_summary_text.delta", "response.reasoning_text.delta"} and isinstance(event.get("delta"), str):
                reasoning_streamed = True
                if on_reasoning is not None:
                    on_reasoning(event["delta"])
            elif etype == "response.output_text.delta" and isinstance(event.get("delta"), str):
                delta = event["delta"]
                text_parts.append(delta)
                on_text(delta)
            elif etype == "response.output_item.done" and isinstance(event.get("item"), dict):
                output_done.append(event["item"])
            if etype in {"response.completed", "response.incomplete", "response.failed"}:
                candidate = event.get("response")
                if etype != "response.completed":
                    # The event kind wins even if a buggy proxy reports a
                    # contradictory `status: completed` inside the payload.
                    if isinstance(candidate, dict) and _error(candidate):
                        raise ResponsesAPIError(_error(candidate))
                    failed = dict(candidate) if isinstance(candidate, dict) else {}
                    failed["status"] = etype.removeprefix("response.")
                    _require_completed_response(failed)
                if isinstance(candidate, dict):
                    _require_completed_response(candidate)
                    final_response = candidate
                stream_finished = True
            if isinstance(event.get("model"), str):
                served_model = event["model"]
            if isinstance(event.get("usage"), dict):
                usage = _usage(event["usage"])
            if stream_finished:
                break

        if should_interrupt is not None and should_interrupt():
            raise ResponsesAPIInterrupted("".join(text_parts))
        # response.completed/incomplete is the only terminal semantics accepted
        # here; incomplete/failed already raise above. A terminal response also
        # satisfies the completion requirement if the frame that carried it was
        # already parsed when the transport tail broke.
        terminal_recorded = final_response is not None
        if not stream_finished and not terminal_recorded:
            raise _missing_completion_marker(stream_failure)
        if final_response is not None:
            return _turn_from_response(provider, model_id, final_response, emitted_text=bool(text_parts), emitted_reasoning=reasoning_streamed, on_text=on_text, on_reasoning=on_reasoning)
        # Defensive fallback for proxies that omit the terminal response object.
        text = "".join(text_parts) or _output_text(output_done)
        return ChatTurn(
            text=text,
            tool_calls=_tool_calls(output_done),
            usage=usage,
            served_model=served_model,
            provider_context={"provider_id": provider.id, "transport": provider.type, "data": {"output": output_done}},
        )


# Legacy text/compaction API delegates to the current replaceable Turn entry.
chat_completion = make_chat_text(lambda: chat_completion_turn)
