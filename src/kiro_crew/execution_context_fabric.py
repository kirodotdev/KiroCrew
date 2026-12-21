"""The Runtime Fabric's bound on the two retained MCP server tuples of an execution.

``ExecutionContext`` carries ``mcp_selection`` and ``mcp_granted`` in every process
(a process the gateway did not start reads the switch as off and must keep what an on
gateway stored). With the switch on, ``execution_context._vouch`` also refuses to vouch
a record whose tuple is over :data:`_MAX_RETAINED_SERVERS` entries or holds an entry
over the string bound, as it refuses an oversized id.

It also keeps the generation mark (:data:`MCP_MARK_KEY`) beside the payload of a
session's record. Main's writers rewrite the payload from main's ``to_record``, which
has no MCP fields, so after a rollback to main a rewrite drops them, and back on the
session reads as no selection: every server, main's answer. A sub-agent run's payload
is rewritten on its first continue (``update_execution_context``); a chat's only where
main publishes its execution again (``bind_session_execution``: an agent or member
switch, a privacy tightening), not on a person's ordinary turn. Main merges into the
record rather than rebuilding it, so the mark outlives that rewrite. With the mark set
and the fields gone, the first read on logs it once (:func:`note_lost_mcp_fields`); the
answer stays main's, nothing is narrowed. This module loads only on.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping, MutableMapping
from typing import TYPE_CHECKING, Any

from kiro_crew.constants import MAX_SHORT_STRING

if TYPE_CHECKING:
    from kiro_crew.execution_context import ExecutionContext

logger = logging.getLogger(__name__)

#: The key beside ``execution_context`` on a session's record (its metadata line, a
#: sub-agent run's ``state.json``): set while the payload the last Runtime Fabric write
#: put there carries an MCP field. Main never writes it, and main's writers merge into
#: the record, so it outlives main's rewrite of the payload.
MCP_MARK_KEY = "execution_mcp_generation"
#: The value of :data:`MCP_MARK_KEY`: the MCP fields ``to_record`` writes today.
MCP_FIELDS_GENERATION = 1
#: The payload fields the mark stands for (``ExecutionContext.to_record`` omits each
#: at its default, so a payload holding none of them carries no selection).
MCP_FIELDS = ("mcp_selection", "mcp_granted", "mcp_bare")

_LOST_LOCK = threading.Lock()
#: Session keys whose lost fields this process has already logged (one line each).
_LOST_LOGGED: set[str] = set()

#: Most entries a retained MCP server tuple (``mcp_selection``, ``mcp_granted``) may hold:
#: 16 times the selection writers' ``MAX_NAMES`` and above any grant union a real spec
#: can reach; over it this process does not vouch the record, as for an oversized id.
_MAX_RETAINED_SERVERS = 1024


def oversized_servers(key: tuple[str, str], execution: ExecutionContext) -> bool:
    """Whether a retained server tuple is over its bound; if so the execution is not
    vouched, and any entry an earlier admission left under *key* is withdrawn."""
    from kiro_crew import execution_context as ec

    for name in ("mcp_selection", "mcp_granted"):
        names = getattr(execution, name) or ()
        if len(names) > _MAX_RETAINED_SERVERS:
            reason = f"{name} holds more than {_MAX_RETAINED_SERVERS} entries"
        elif any(len(n) > MAX_SHORT_STRING for n in names):
            reason = f"{name} exceeds {MAX_SHORT_STRING} chars"
        else:
            continue
        ec._note_vouched_overflow("an execution whose %s was not vouched", reason)
        ec._withdraw_vouched(key)
        return True
    return False


def _carries_mcp_fields(payload: Any) -> bool:
    return isinstance(payload, Mapping) and any(name in payload for name in MCP_FIELDS)


def stamp_mcp_mark(record: MutableMapping[str, Any], written: Mapping[str, Any]) -> None:
    """Set :data:`MCP_MARK_KEY` on *record*, a session's record as this write leaves
    it, when the payload *written* puts there carries an MCP field; drop it when that
    payload carries none. A write that puts no payload leaves the mark as it is."""
    from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY

    if EXECUTION_CONTEXT_KEY not in written:
        return
    if _carries_mcp_fields(record.get(EXECUTION_CONTEXT_KEY)):
        record[MCP_MARK_KEY] = MCP_FIELDS_GENERATION
    else:
        record.pop(MCP_MARK_KEY, None)


def note_lost_mcp_fields(session_key: str, record: Mapping[str, Any]) -> None:
    """Log once per session and process when *record* carries the mark but its payload
    no MCP field: a writer without the Runtime Fabric rewrote the payload since the last
    write on (main after a rollback, or a process that read the switch off). The answer
    is not changed: no selection, so the session keeps every MCP server, as on main."""
    from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY

    if record.get(MCP_MARK_KEY) is None or _carries_mcp_fields(record.get(EXECUTION_CONTEXT_KEY)):
        return
    with _LOST_LOCK:
        if session_key in _LOST_LOGGED:
            return
        _LOST_LOGGED.add(session_key)
    logger.warning(
        "execution record of %s lost the MCP selection a Runtime Fabric run wrote (a "
        "writer without the fabric rewrote it, such as main after a rollback): it keeps "
        "every MCP server, as on main",
        session_key,
    )
