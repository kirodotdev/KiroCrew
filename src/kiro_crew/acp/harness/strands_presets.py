"""Per-preset flags for a Strands provider on a vendor's own endpoint.

Some vendors take the ``openai`` or ``anthropic`` wire only with a change the gate
module makes for them: Chat Completions instead of Responses, a vendor ``thinking``
field, a Bearer header instead of ``x-api-key``, Responses fields left out. Those
changes are data, looked up here by preset id and written by Kiro Crew into the
session's one-time key file beside the key and base URL; the gate module
(``agent_sdk/gate_extensions/strands``) reads them from there. They never go in argv
or a launch environment, and a user mapping cannot set them: every
``KIROCREW_`` name is refused in ``agent.strands_env``.

A preset with no row needs no change: Responses when ``OPENAI_BASE_URL`` is set,
the Anthropic swap when ``ANTHROPIC_BASE_URL`` is.
"""

from __future__ import annotations

import json

#: ``chat``: the ``openai`` provider runs on Chat Completions. Absent: Responses.
OPENAI_WIRE_FLAG = "KIROCREW_STRANDS_OPENAI_WIRE"
OPENAI_WIRE_CHAT = "chat"
#: Comma-separated top-level Responses request fields the vendor rejects; only
#: :data:`RESPONSES_DROPPABLE` may be named.
RESPONSES_DROP_FLAG = "KIROCREW_STRANDS_RESPONSES_DROP"
RESPONSES_DROPPABLE = ("include", "prompt_cache_key", "reasoning")
#: A JSON object sent as the Chat request's ``thinking`` field.
CHAT_THINKING_FLAG = "KIROCREW_STRANDS_CHAT_THINKING"
#: ``extended``: a non-Claude id on the Anthropic wire gets extended thinking.
ANTHROPIC_THINKING_FLAG = "KIROCREW_STRANDS_ANTHROPIC_THINKING"
#: ``bearer``: the Anthropic wire sends ``Authorization: Bearer`` from
#: ``ANTHROPIC_AUTH_TOKEN``, never ``x-api-key``.
ANTHROPIC_AUTH_FLAG = "KIROCREW_STRANDS_ANTHROPIC_AUTH"

#: Every flag name the gate module reads, for the key-route proof.
STRANDS_PRESET_FLAG_NAMES = frozenset(
    {
        OPENAI_WIRE_FLAG,
        RESPONSES_DROP_FLAG,
        CHAT_THINKING_FLAG,
        ANTHROPIC_THINKING_FLAG,
        ANTHROPIC_AUTH_FLAG,
    }
)

#: The flags each preset's wire needs, keyed by preset id. The rows carry what the
#: vendors' own APIs document; a preset is offered only after a live check passes on
#: its row.
STRANDS_PRESET_FLAGS: dict[str, dict[str, str]] = {
    "deepseek": {},
    "volcengine": {},
    "moonshot": {
        OPENAI_WIRE_FLAG: OPENAI_WIRE_CHAT,
        CHAT_THINKING_FLAG: json.dumps({"type": "enabled", "keep": "all"}),
    },
    "zhipu": {
        OPENAI_WIRE_FLAG: OPENAI_WIRE_CHAT,
        CHAT_THINKING_FLAG: json.dumps({"type": "enabled", "clear_thinking": False}),
    },
    "qwen": {OPENAI_WIRE_FLAG: OPENAI_WIRE_CHAT},
    "minimax": {ANTHROPIC_AUTH_FLAG: "bearer"},
}


def strands_preset_flags(preset: str) -> dict[str, str]:
    """The key-file flags for *preset*: a copy, ``{}`` for none or an unknown id."""
    return dict(STRANDS_PRESET_FLAGS.get(preset, {}))


def strands_chat_wire(flags: dict[str, str]) -> bool:
    """Whether *flags* put the ``openai`` provider on Chat Completions."""
    return flags.get(OPENAI_WIRE_FLAG) == OPENAI_WIRE_CHAT
