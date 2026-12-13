"""Passive, composable feature contracts for *installed* BYO wire adapters.

A contract reports what the locally installed encoder can serialize; it is
NOT evidence that a model, deployment, subscription, key or region accepts the
feature.  Distinguish user/provider declarations from encoder syntax.  Do not
perform requests, mutate configuration or promote a successful chat turn into a
feature probe.  This shares the existing thinking-off contract with routing.

Feature profiles are purposely defined at wire-family granularity wherever
possible. Small capability exceptions describe actual codec implementation,
not manufacturer-name guesses. Extend these only with body/stream tests.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .capabilities import responses_capabilities
from .chat_completions_common import mistral_cache_target
from .protocol_families import protocol_family
from .wire_contracts import reasoning_off_contract
from .structured_output import schema_wire_contract


@dataclass(frozen=True)
class FeatureContract:
    state: str  # encodable | unmapped | unknown | not_applicable
    model_declared: bool | None = None
    parameter: str = ""
    reason: str = ""
    configured: bool | None = None

    def public(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "model_declared": self.model_declared,
            "parameter": self.parameter,
            "reason": self.reason,
            "configured": self.configured,
            "source": "installed_adapter_contract",
            "deployment_verified": False,
        }


def _profile_bool(model: Any, field: str) -> bool | None:
    if model is None:
        return None
    for item in getattr(model, "active_profile", ()) or ():
        if (isinstance(item, (tuple, list)) and len(item) == 2
                and item[0] == field and type(item[1]) is bool):
            return item[1]
    return None


def _cache_wire(transport: str, provider: Any) -> tuple[str, str]:
    """Only describe real emitted cache *hints*, not provider cache hits.

    Some endpoints transparently cache prompts without a BYO hint; those
    remain unknown here, not declared unsupported.
    """
    if transport.endswith("-responses"):
        policy = responses_capabilities(transport).state_policy
        if policy is not None and policy.send_cache_key and not policy.drop_cache_key:
            return "prompt_cache_key", "responses_cache_key"
    if transport == "mistral-chat-v1":
        return "prompt_cache_key", "native_chat_cache_key"
    if (transport in {"openai-compatible", "openai-chat-completions"}
            and provider is not None and mistral_cache_target(provider)):
        return "prompt_cache_key", "official_mistral_chat_target_cache_key"
    if transport == "minimax-messages":
        return "cache_control", "native_messages_cache_breakpoint"
    # Qwen Responses has a separate provider-specific session-cache header,
    # which is not equivalent to portable prompt-cache-key support.
    if transport == "qwen-responses":
        return "x-dashscope-session-cache", "native_session_cache_header"
    return "", "no_installed_explicit_cache_hint"


def feature_contracts(transport: str, model: Any, *, provider: Any = None) -> dict[str, dict[str, Any]]:
    """One bounded, deterministic feature projection shared by UI and routing.

    No dynamic expressions, headers, arbitrary paths, external profiles, or
    network probes are accepted. A declaration of true NEVER promotes the
    encoder to `encodable` and `encodable` NEVER promotes live API verification.
    """
    tid = str(transport or "").strip().lower()
    family = protocol_family(tid)
    off_declared = getattr(model, "reasoning_can_disable", None)
    if type(off_declared) is not bool:
        off_declared = None
    # A plausible-looking transport suffix is NOT proof that a wire codec is
    # installed. Never advertise an off mapping for an unregistered transport.
    off = reasoning_off_contract(tid, model, provider=provider) if family is not None else None
    features = {
        "thinking_off": (
            FeatureContract(off.state, off_declared, off.parameter, off.reason)
            if off is not None else FeatureContract("unmapped", off_declared, reason="unknown_transport")
        ),
    }

    tool_wire = family.tool_request_shape if family is not None else ""
    declared_tools = getattr(model, "tool_use", None)
    if type(declared_tools) is not bool:
        declared_tools = None
    features["tool_calling"] = FeatureContract(
        "encodable" if tool_wire else "unknown", declared_tools, tool_wire,
        "installed_wire_tool_projection" if tool_wire else "no_installed_tool_projection",
    )

    # Request-scoped schema serialization is available only on reviewed native
    # wire paths. This does NOT verify the model/deployment/relay accepts it.
    structured = _profile_bool(model, "structured_outputs")
    schema_state, schema_parameter, schema_reason = schema_wire_contract(tid)
    features["structured_output"] = FeatureContract(
        schema_state if family is not None else "unknown", structured,
        schema_parameter if family is not None else "",
        schema_reason if family is not None else "unknown_transport",
    )

    streamed = _profile_bool(model, "streaming")
    stream_config = getattr(provider, "stream", None)
    features["streaming"] = FeatureContract(
        "encodable" if family is not None else "unknown", streamed,
        "converse-stream" if tid == "bedrock-converse" else "streamGenerateContent?alt=sse" if tid == "gemini-generate-content" else ("stream=true" if family is not None else ""),
        "installed_stream_reader" if family is not None else "unknown_transport",
        stream_config if type(stream_config) is bool else None,
    )

    cache_declared = _profile_bool(model, "prompt_cache")
    cache_param, cache_reason = _cache_wire(tid, provider) if family is not None else ("", "unknown_transport")
    features["prompt_cache"] = FeatureContract(
        "encodable" if cache_param else ("unknown" if family is None else "unmapped"),
        cache_declared, cache_param, cache_reason,
    )
    return {key: contract.public() for key, contract in features.items()}
