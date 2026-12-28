"""The gateway's own record that a session is a WeCom group's, and the tool gate on it.

Read on every Kiro Crew MCP tool call (``mcp_shared_calls``), so this module imports
nothing heavy: the stdlib, the data home, and the caller identity the MCP servers
already hold. ``channel_host.group_sessions`` writes the record and re-exports these.
A record that is there but cannot be read fails closed.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

#: ``channel_host.boot.STATE_DIRNAME``, named here so a tool call loads no host module.
_STATE_DIRNAME = "channel-host"
#: The fields of one record, in order.
MARKER_FIELDS = ("server", "bot", "group", "crew_bot")
#: The Kiro Crew tools, ``(server, tool)``, a group's session may call: nothing that
#: reads the Bot's memory, history, other sessions, artifacts or sub-agents. Its
#: WeCom tools are its own group's server's, which this gate does not see.
GROUP_ALLOWED_TOOLS = frozenset({("kirocrew-core", "nothing_to_do")})
GROUP_TOOL_REFUSAL = (
    "Error: a WeCom group's session has only its own group's WeCom tools; it cannot use this one."
)


def state_root() -> Path:
    from kiro_crew.config.paths import data_home

    return data_home() / _STATE_DIRNAME


def marker(session_key: str) -> Path:
    """The gateway's own record that *session_key* is a group's session."""
    key = f"dashboard:{session_key.removeprefix('dashboard:')}"
    name = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    return state_root() / "group-sessions" / f"{name}.json"


def route_of(session_key: str) -> tuple[str, str, str, str] | None:
    """``(server, bot, group, crew_bot)`` whose group session *session_key* is, or
    None. Blocking. A record that is there but cannot be read raises ``OSError`` or
    ``ValueError``, so a caller fails closed."""
    try:
        raw = json.loads(marker(session_key).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    fields = [raw.get(k) if isinstance(raw, dict) else None for k in MARKER_FIELDS]
    if not all(isinstance(f, str) and f for f in fields):
        raise ValueError(f"group session record of {session_key} is malformed")
    server, bot, group, crew_bot = (str(f) for f in fields)
    return server, bot, group, crew_bot


def tool_refusal(session_key: str, server: str, tool: str) -> str:
    """Why a Kiro Crew tool call from *session_key* must not run, or ``""``.

    A WeCom group's session, by the gateway's own record, gets
    :data:`GROUP_ALLOWED_TOOLS` alone; a record that cannot be read refuses. Blocking;
    never raises.
    """
    if not session_key or (server, tool) in GROUP_ALLOWED_TOOLS:
        return ""
    try:
        group = route_of(session_key) is not None
    except (OSError, ValueError):
        group = True
    return GROUP_TOOL_REFUSAL if group else ""


def call_refusal(session_key: str, server: str, tool: str) -> str:
    """:func:`tool_refusal` for an MCP call, asked of every session it may be from:
    the key the dispatcher passed (some pass a label, ``mcp_computer``'s
    ``SESSION_KIND``), the gateway's caller stamp, and this process's own identity
    (``mcp_caller.resolve_own_identity``), so a label never stands in for the
    calling session. Blocking; never raises."""
    from kiro_crew.mcp_caller import current_caller, resolve_own_identity

    callers = [session_key]
    try:
        caller = current_caller()
        if caller is not None and caller.session_key:
            callers.append(caller.session_key)
        own = resolve_own_identity(consult_protected_binding=False, skip_pid_mapping=True)
        if own.session_key:
            callers.append(own.session_key)
    except Exception:  # noqa: BLE001 - the passed key is still asked
        pass
    for who in dict.fromkeys(k for k in callers if k):
        why = tool_refusal(who, server, tool)
        if why:
            return why
    return ""
