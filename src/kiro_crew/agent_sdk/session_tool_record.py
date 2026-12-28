"""What a live session was handed: its agent, tools, exclusions, deny rules and servers.

Written once the harness took the session's start (``HarnessAdapter.note_mcp_servers``),
from the agent batch it registered and the ``mcpServers`` array it was sent, and read
by code outside the ACP layer that must judge a tool on what the session really runs
(``dashboard.mcp_owned_watch``). Only a harness that registers an agent batch with a
``tools`` list per agent (:func:`hands_agent_batch`, KAS today) is recorded; any other
session has no record, which reads as no tool at all.

The record lives exactly as long as the session that holds it: the session handle keeps
the one strong reference, and the registry here is weak. A gateway restart leaves no
record until the chat's next start.

:func:`grants` is the one matcher, as KAS matches an entry: against the tool's id
(``kas_tool_names.kas_mcp_tool_id``) and its tags ``@<server>/<tool>``, ``@<server>``
and ``@mcp``, with ``*`` and ``?``. ``tools`` must grant it, no ``excludedTools`` entry
or ``deny`` rule may take it away, and its server must be one the session mounts (a muted
server is never sent, so it is not mounted).
"""

from __future__ import annotations

import itertools
import threading
import weakref
from collections.abc import Mapping, Sequence
from fnmatch import fnmatchcase
from typing import Any, Optional

__all__ = [
    "SessionToolRecord",
    "grants",
    "hands_agent_batch",
    "live_session_tools",
    "record_session_tools",
    "switch_session_agent",
]

#: Rule capabilities a ``deny`` rule takes an MCP tool away under.
_MCP_CAPABILITIES = frozenset({"mcp", "all"})
_starts = itertools.count(1)


class _AgentLimits:
    __slots__ = ("tools", "excluded", "deny", "servers")

    def __init__(self, entry: Mapping[str, Any]) -> None:
        raw = entry.get("tools")
        self.tools: Any = (
            "*"
            if raw == "*"
            else tuple(t for t in raw if isinstance(t, str)) if isinstance(raw, list) else ()
        )
        excluded = entry.get("excludedTools")
        self.excluded = tuple(e for e in excluded if isinstance(e, str)) if excluded else ()
        self.deny = _deny_patterns(entry.get("permissions"))
        own = entry.get("mcpServers")
        self.servers = frozenset(own) if isinstance(own, Mapping) else frozenset()


class SessionToolRecord:
    """One session start's agents and the servers it mounts. ``start`` is unique per start,
    so a reader can tell a new start of the same chat from the one it judged before."""

    __slots__ = ("session_key", "agent", "start", "_agents", "_wire", "__weakref__")

    def __init__(self, agent: str, batch: Sequence[Any], wire_servers: Sequence[Any]) -> None:
        self.session_key = ""
        self.agent = agent
        self.start = next(_starts)
        self._agents = {
            str(entry["id"]): _AgentLimits(entry)
            for entry in batch
            if isinstance(entry, Mapping) and isinstance(entry.get("id"), str)
        }
        self._wire = frozenset(
            element["name"]
            for element in wire_servers
            if isinstance(element, Mapping) and isinstance(element.get("name"), str)
        )

    def limits(self) -> Optional[_AgentLimits]:
        return self._agents.get(self.agent)


_records: weakref.WeakValueDictionary[str, SessionToolRecord] = weakref.WeakValueDictionary()
_LOCK = threading.Lock()


def hands_agent_batch(batch: Any, agent: str) -> bool:
    """Whether *batch* is an agent batch with a ``tools`` list (or ``"*"``) for *agent*:
    the capability a record needs. A harness that sends none has nothing to record."""
    if not isinstance(batch, Sequence) or isinstance(batch, (str, bytes)):
        return False
    for entry in batch:
        if isinstance(entry, Mapping) and entry.get("id") == agent:
            tools = entry.get("tools")
            return tools == "*" or isinstance(tools, list)
    return False


def record_session_tools(
    session_key: str, agent: str, batch: Any, wire_servers: Any
) -> Optional[SessionToolRecord]:
    """Record what *session_key* was handed; None (and any earlier record forgotten) when
    its harness sends no agent batch for *agent*. The caller keeps the returned record for
    as long as the session lives."""
    if not session_key:
        return None
    record = None
    if hands_agent_batch(batch, agent):
        record = SessionToolRecord(agent, batch, wire_servers or ())
        record.session_key = session_key
    with _LOCK:
        if record is None:
            _records.pop(session_key, None)
        else:
            _records[session_key] = record
    return record


def switch_session_agent(record: Optional[SessionToolRecord], agent: str) -> None:
    """The session now runs *agent* of its batch (a mode switch)."""
    if record is not None and agent:
        record.agent = agent


def live_session_tools(session_key: str) -> Optional[SessionToolRecord]:
    """The record of *session_key*'s live start, or None (no start since the gateway
    started, a harness that sends no batch, or a session that ended)."""
    with _LOCK:
        return _records.get(session_key)


def grants(record: Optional[SessionToolRecord], server: str, tool: str) -> bool:
    """Whether the session of *record* has MCP tool *tool* of *server* (module docstring)."""
    if record is None:
        return False
    limits = record.limits()
    if limits is None:
        return False
    if server not in record._wire and server not in limits.servers:
        return False
    from kiro_crew.agent_sdk.kas_tool_names import kas_mcp_display_name, kas_mcp_tool_id

    names = (
        kas_mcp_tool_id(server, tool),
        kas_mcp_display_name(server, tool),
        f"@{server.lower()}",
        "@mcp",
    )
    if limits.tools != "*" and not any(_hits(entry, names) for entry in limits.tools):
        return False
    if any(_hits(entry, names) for entry in limits.excluded):
        return False
    rule_names = (*names, f"{server}/{tool}", server)
    return not any(_hits(pattern, rule_names) for pattern in limits.deny)


def _hits(entry: str, names: Sequence[str]) -> bool:
    return entry == "*" or any(fnmatchcase(name, entry) for name in names)


def _deny_patterns(permissions: Any) -> tuple[str, ...]:
    """The patterns of every ``deny`` rule that may take an MCP tool away; ``*`` for a rule
    with no ``match``, which denies its whole capability."""
    rules = permissions.get("rules") if isinstance(permissions, Mapping) else None
    out: list[str] = []
    for rule in rules if isinstance(rules, list) else ():
        if not isinstance(rule, Mapping) or rule.get("effect") != "deny":
            continue
        if rule.get("capability") not in _MCP_CAPABILITIES:
            continue
        match = rule.get("match")
        if not match:
            out.append("*")
        elif isinstance(match, list):
            out.extend(p if isinstance(p, str) else "*" for p in match)
        else:
            out.append("*")
    return tuple(out)
