"""ACP/Kiro protocol facts for Kiro BYO.

The running agent's ``initialize`` response is the authority.  Keep protocol
advertisement here, separate from KiroCrew's product-level backend card, so the
App UI never invents a backend-card score that can drift from the host.

Stable ACP v1 is the compatibility floor.  Kiro CLI V3 also negotiates protocol
version 1 and moves model/effort selection to ``session/set_config_option``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

PROTOCOL_VERSION = 1

TYPE_SELECTION_PREFIX = "kiro-byo-type:"
COMPACT_TYPE_PREFIX = "byo:"
TYPE_SELECTION_PREFIXES = (TYPE_SELECTION_PREFIX, COMPACT_TYPE_PREFIX)
_TYPE_SELECTION_ID_RE = re.compile(r"^[a-z0-9_-]+$")


@dataclass(frozen=True)
class TypeSelection:
    """Namespaced virtual execution selection.

    A Type only has meaning inside its owning Mode, so the wire id always
    carries both identities: ``kiro-byo-type:<mode>:<type>``.  The old
    unnamespaced form is intentionally rejected rather than migrated.
    """

    mode_id: str
    type_id: str


def _selection_id_part(value: str, field: str) -> str:
    text = str(value or "").strip().lower()
    if not text or not _TYPE_SELECTION_ID_RE.fullmatch(text):
        raise ValueError(f"{field} must use lowercase a-z, 0-9, '-' or '_'")
    return text


def type_selection_id(mode_id: str, type_id: str) -> str:
    mode = _selection_id_part(mode_id, "mode_id")
    type_value = _selection_id_part(type_id, "type_id")
    return f"{TYPE_SELECTION_PREFIX}{mode}:{type_value}"


def automatic_type_selection(value: str) -> bool:
    selected = parse_type_selection(value)
    return str(value or "").strip().lower() == "auto" or bool(selected and selected.type_id == "auto")


def default_type_selection_id(config: Any) -> str:
    return type_selection_id(config.mode_pack, config.mode_type)


def parse_type_selection(value: str) -> TypeSelection | None:
    text = str(value or "").strip().lower()
    prefix = next((prefix for prefix in TYPE_SELECTION_PREFIXES if text.startswith(prefix)), None)
    if prefix is None:
        return None
    payload = text[len(prefix):]
    parts = payload.split(":")
    if len(parts) != 2:
        return None
    mode_id, type_id = parts
    if not _TYPE_SELECTION_ID_RE.fullmatch(mode_id) or not _TYPE_SELECTION_ID_RE.fullmatch(type_id):
        return None
    return TypeSelection(mode_id=mode_id, type_id=type_id)


def compact_selection_id(value: str) -> str:
    """Short human-facing alias; never replace the persisted Crew wire ID."""
    selection = parse_type_selection(value)
    return (f"{COMPACT_TYPE_PREFIX}{selection.mode_id}:{selection.type_id}"
            if selection is not None else value)


def canonical_selection_id(value: str) -> str:
    selection = parse_type_selection(value)
    return type_selection_id(selection.mode_id, selection.type_id) if selection else value


MODEL_ECHO = "kiro-byo/echo"
MODEL_UPPER = "kiro-byo/echo-uppercase"

AGENT_NAME = "Kiro BYO"
from . import __version__ as AGENT_VERSION

MODEL_CONFIG_ID = "model"
THINKING_CONFIG_ID = "thinkingMode"
EFFORT_CONFIG_ID = "effortLevel"
LEGACY_EFFORT_CONFIG_IDS = frozenset({"reasoning_effort", "effort"})

# Kiro V3 keeps this historical extension name intentionally.
EXTENSION_STEER = "_session/steer"
EXTENSION_STEER_CLEAR = "_session/steer/clear"
# Kiro/Crew-specific helpers retained for older clients; the standard session
# lifecycle methods are advertised separately below.
EXTENSION_COMPACT = "_kiro/session/compact"

# Opt-in visible-streaming capability: ``_meta.kiro.streaming.visible.v1``.
# The agent advertises it in ``initialize`` only when the operator enables it,
# and a host opts in by mirroring the same path in session ``_meta``. Both
# sides must agree; an absent or malformed declaration means "not negotiated".
VISIBLE_STREAMING_GROUP = "streaming"
VISIBLE_STREAMING_NAME = "visible"
VISIBLE_STREAMING_VERSION = "v1"


def visible_streaming_declaration() -> dict[str, Any]:
    """Return the capability payload nested under ``_meta.kiro``."""
    return {
        VISIBLE_STREAMING_GROUP: {
            VISIBLE_STREAMING_NAME: {VISIBLE_STREAMING_VERSION: True},
        }
    }


def host_declares_visible_streaming(meta: Any) -> bool:
    """Whether a host explicitly opted into visible streaming for a session.

    The check is intentionally strict: only a literal ``True`` at the agreed
    path counts. Partial, misspelled or truthy-string payloads fail closed.
    """
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    group = kiro.get(VISIBLE_STREAMING_GROUP) if isinstance(kiro, dict) else None
    named = group.get(VISIBLE_STREAMING_NAME) if isinstance(group, dict) else None
    return isinstance(named, dict) and named.get(VISIBLE_STREAMING_VERSION) is True


def initialize_result(*, visible_streaming: bool = False) -> dict[str, Any]:
    """Return the capabilities Kiro BYO actually implements.

    Do not add a method here until its behavior is covered by protocol tests.
    In particular, fork is omitted rather than guessed. additionalDirectories
    is advertised because the runtime enforces it as part of the filesystem root
    set on new/load/resume, matching stable ACP v1 semantics.

    ``visible_streaming`` is opt-in and defaults to ``False`` so the wire
    advertisement stays byte-identical to the final-only baseline.
    """
    kiro_meta: dict[str, Any] = {
        "extensionMethods": [EXTENSION_STEER, EXTENSION_COMPACT, EXTENSION_STEER_CLEAR],
        # Opt-in host correlation, not a Crew scheduler capability.
        "workCorrelation": {
            "version": 1,
            "bindMethod": "_kiro/work/bind",
            "promptMetadata": "_meta.kiro.byoWorkLink",
            "scope": "diagnostic_only",
        },
    }
    if visible_streaming:
        kiro_meta.update(visible_streaming_declaration())
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "agentCapabilities": {
            "loadSession": True,
            "promptCapabilities": {"image": True, "embeddedContext": False},
            # ACP v1 requires stdio MCP support from every agent. HTTP is
            # optional and advertised only because 0.9.10 implements Streamable
            # HTTP. Legacy SSE stays deliberately unadvertised.
            "mcpCapabilities": {"http": True},
            "sessionCapabilities": {
                "list": {},
                "delete": {},
                "resume": {},
                "close": {},
                "additionalDirectories": {},
            },
            "_meta": {"kiro": kiro_meta},
        },
        "authMethods": [],
        "agentInfo": {
            "name": AGENT_NAME,
            "title": AGENT_NAME,
            "version": AGENT_VERSION,
        },
    }


def runtime_capability_report(*, native_tools: list[str], mcp_transports: list[str]) -> dict[str, Any]:
    """Machine-readable implementation facts for the Kiro BYO App.

    This deliberately is *not* KiroCrew's ten-row backend card.  KiroCrew owns
    that card and derives it from its registered harness/capability sets.
    """
    init = initialize_result()
    session_caps = init["agentCapabilities"]["sessionCapabilities"]
    return {
        "source": "runtime-introspection",
        "acp_protocol_version": PROTOCOL_VERSION,
        "agent_version": AGENT_VERSION,
        "standard_methods": [
            "initialize",
            "session/new",
            "session/load",
            "session/list",
            "session/resume",
            "session/delete",
            "session/close",
            "session/prompt",
            "session/cancel",
            "session/set_mode",
            "session/set_config_option",
        ],
        "session_capabilities": sorted(session_caps),
        "kiro_extensions": list(init["agentCapabilities"]["_meta"]["kiro"]["extensionMethods"]),
        "native_tools": list(native_tools),
        "mcp_transports": list(mcp_transports),
        "notes": [
            "KiroCrew owns the product-level backend capability card; runtime facts never synthesize its score.",
            "MCP stdio and Streamable HTTP auto-negotiate 2026-07-28 with legacy initialize fallback; deprecated SSE is fail-closed.",
            "MCP multi-round input_required is explicitly unsupported until Crew exposes an interactive projection.",
        ],
    }
