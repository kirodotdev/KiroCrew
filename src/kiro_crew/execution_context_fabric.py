"""The Runtime Fabric's bound on the two retained MCP server tuples of an execution.

``ExecutionContext`` carries ``mcp_selection`` and ``mcp_granted`` in every process
(a process the gateway did not start reads the switch as off and must keep what an on
gateway stored). With the switch on, ``execution_context._vouch`` also refuses to vouch
a record whose tuple is over :data:`_MAX_RETAINED_SERVERS` entries or holds an entry
over the string bound, as it refuses an oversized id. This module loads only on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.constants import MAX_SHORT_STRING

if TYPE_CHECKING:
    from kiro_crew.execution_context import ExecutionContext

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
