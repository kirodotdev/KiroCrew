"""Alibaba Qwen request policy on the shared native Chat engine."""
from __future__ import annotations

from ... import secure_http

import urllib.request
from typing import Any

from ...resource_contracts import ModelSpec, ProviderSpec
from ...cardinal.reasoning_control import effort_is_active
from ...bailian_contract import reasoning_contract
from ..base import ProviderError, ProviderInterrupted
from ..chat_completions_common import (
    replay_native_messages as _messages,
    native_chat_body,
    make_native_chat_turn,
    make_native_chat_text,
)


class QwenChatError(ProviderError):
    pass


class QwenChatInterrupted(ProviderInterrupted, QwenChatError):
    pass


def _body(
    provider: ProviderSpec,
    model_id: str,
    messages: list[dict[str, Any]],
    *,
    reasoning_effort: str | None,
    thinking_mode: str,
    model: ModelSpec | None,
    tools: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    body = native_chat_body(provider, model_id, messages, tools=tools, include_usage=True, thinking_mode=thinking_mode)

    contract = reasoning_contract(provider.base_url, provider.chat_completions_path,
                                  provider.type, model_id)
    if contract is not None:
        # Official Model Studio GLM/DeepSeek/Kimi Chat uses a top-level boolean,
        # not Zhipu/DeepSeek/Moonshot direct API thinking.type or a legacy budget.
        if thinking_mode == "off" and not contract.can_disable:
            raise QwenChatError(f"{model_id} on Alibaba Model Studio is thinking-only; Off is unsupported",
                                failover_allowed=False)
        # The resolved invocation overrides saved provider-wide reasoning extras.
        # Never allow stale Qwen budgets or an off sentinel on an explicit On.
        saved_budget = body.get("thinking_budget")
        for key in ("thinking", "reasoning", "thinking_budget", "thinking_token_budget",
                    "reasoning_effort", "enable_thinking"):
            body.pop(key, None)
        template = body.get("chat_template_kwargs")
        if isinstance(template, dict):
            for key in ("thinking", "enable_thinking", "reasoning_effort", "thinking_budget"):
                template.pop(key, None)
            if not template:
                body.pop("chat_template_kwargs", None)
        enabled = contract.default_enabled if thinking_mode not in {"on", "off"} else thinking_mode == "on"
        body["enable_thinking"] = enabled
        if model_id.lower() in {"glm-5", "glm-5.1", "glm-5.2", "glm-5.2-fast-preview", "glm-5.2-us", "glm-5.3"} and provider.stream and tools:
            body["tool_stream"] = True
        if enabled and reasoning_effort:
            if reasoning_effort not in contract.levels:
                raise QwenChatError(f"{model_id}: unsupported Alibaba Model Studio reasoning effort {reasoning_effort!r}",
                                    failover_allowed=False)
            body["reasoning_effort"] = reasoning_effort
        elif enabled and contract.allow_budget and type(saved_budget) is int and saved_budget > 0:
            body["thinking_budget"] = saved_budget
        return body

    if model is not None:
        if thinking_mode in {"on", "off"} and model.reasoning_supported is True and model.reasoning_can_disable is True:
            body.pop("thinking", None)
            body.pop("reasoning", None)
        if thinking_mode == "off" and model.reasoning_can_disable is True:
            body["enable_thinking"] = False
        elif thinking_mode == "on" and model.reasoning_supported is True and model.reasoning_can_disable is True:
            body["enable_thinking"] = True
        if effort_is_active(model, thinking_mode) and reasoning_effort and model.effort_supported_levels and reasoning_effort in model.effort_supported_levels:
            # Qwen3.8 rejects requests that contain BOTH a named effort and a
            # legacy numeric thinking_budget. The resolved per-invocation effort
            # takes precedence over the saved provider-level budget.
            body.pop("thinking_budget", None)
            body["reasoning_effort"] = reasoning_effort

    return body


chat_completion_turn = make_native_chat_turn(
    build_body=_body, error_type=QwenChatError,
    interrupted_type=QwenChatInterrupted, opener=lambda: secure_http.open_request,
)


chat_completion = make_native_chat_text(lambda: chat_completion_turn)
