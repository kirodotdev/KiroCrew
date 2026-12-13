"""Passive protocol-family projection for the installed BYO adapter inventory.

One provider can expose several protocols, and one protocol can serve many
providers. This deliberately classifies the *bound transport*, never the model
name, brand, URL, or credentials. It does not claim API support, and performs no
network access, paid probes, or startup discovery.

The families here are not a new execution layer: their wire codecs remain
owned by the existing providers.registry adapters. New manufacturer endpoints
normally reuse one family plus a reviewed feature profile; only genuinely new
wire semantics require a new implementation.
"""
from __future__ import annotations

from dataclasses import dataclass

from .capabilities import responses_transport_ids


@dataclass(frozen=True)
class ProtocolFamily:
    id: str
    request_shape: str
    stream_shape: str
    tool_cycle: str
    tool_request_shape: str = ""

    def public(self) -> dict[str, object]:
        return {
            "id": self.id,
            "request_shape": self.request_shape,
            "stream_shape": self.stream_shape,
            "tool_cycle": self.tool_cycle,
            "source": "installed_wire_adapter",
            "deployment_verified": False,
        }


# The family describes an input/output wire *shape*, not protocol conformance
# of a deployed endpoint. In particular, OpenAI-compatible relays are NOT
# automatically promoted to a native provider or assumed to support tool use.
_CHAT = ProtocolFamily("chat_completions", "messages", "chat_delta", "tool_messages", "tools[].function")
_RESPONSES = ProtocolFamily("responses", "input_items", "response_events", "function_call_outputs", "tools[].name/parameters")
_MESSAGES = ProtocolFamily("messages", "content_blocks", "message_events", "tool_result_blocks", "tools[].input_schema")
_GEMINI = ProtocolFamily("gemini_interactions", "interaction_steps", "interaction_events", "function_result_steps", "tools[].name/parameters")
_GENERATE = ProtocolFamily("gemini_generate_content", "contents", "candidate_parts", "function_response_parts", "tools[].functionDeclarations")
_BEDROCK = ProtocolFamily("bedrock_converse", "messages", "binary_eventstream", "tool_result_blocks", "toolConfig.tools[].toolSpec")
_COHERE = ProtocolFamily("cohere_chat_v2", "messages", "cohere_events", "tool_messages", "tools[].function")

_CHAT_TRANSPORTS = frozenset({
    "openai-compatible", "openai-chat-completions", "qwen-chat-v1",
    "zhipu-chat-v4", "mistral-chat-v1", "moonshot-chat-v1", "xiaomi-mimo-chat",
})
_MESSAGES_TRANSPORTS = frozenset({"anthropic-messages", "minimax-messages"})


def protocol_family(transport: str, *, tool_scope: bool = False) -> ProtocolFamily | None:
    """Describe an installed transport; unknown transports have no inferred wire."""
    from ..cardinal_modules.catalog import installed
    if not installed("tool_layer" if tool_scope else "byom"):
        return None
    tid = str(transport or "").strip().lower()
    if tid in _CHAT_TRANSPORTS:
        return _CHAT
    if tid in responses_transport_ids():
        return _RESPONSES
    if tid in _MESSAGES_TRANSPORTS:
        return _MESSAGES
    if tid == "gemini-interactions":
        return _GEMINI
    if tid == "gemini-generate-content":
        return _GENERATE
    if tid == "bedrock-converse":
        return _BEDROCK
    if tid == "cohere-v2":
        return _COHERE
    return None


def protocol_family_public(transport: str) -> dict[str, object]:
    """Unknown is explicit; do not guess a native encoder for any relay."""
    family = protocol_family(transport)
    if family is None:
        return {"id": "unknown", "source": "installed_wire_adapter", "deployment_verified": False}
    return family.public()
