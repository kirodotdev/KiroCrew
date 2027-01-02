"""The Runtime Fabric's half of the session MCP array (``acp.client_mcp_array``).

With the switch on, a session's array is narrowed by its MCP selection
(``worker_mcp_selection``) and leaves out the Crew servers the gateway places on the
spec side (``mcp_gateway.crew_placement``). Main's compose reads neither; each seam in
``client_mcp_array`` reads the switch and calls in here only when it is on.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.acp import claude_strict_fabric as strict_fabric
from kiro_crew.mcp_gateway.crew_placement import crew_spec_side_of, drop_crew_spec_side
from kiro_crew.worker_mcp_selection import guard_scope, narrowed_spec, without_selection_withheld

#: Where :func:`compose_scope` keeps its one ``crew_spec_side_of`` read.
SPEC_SIDE_ATTR = "_crew_spec_side"


def compose_scope(client: Any) -> None:
    """Record, for this compose, the selection the array is narrowed by and the spec side.

    The selection is read in this hop under the same key and written on every compose,
    so the unresolved-ref guard judges this array's own. One spec-side read serves both
    halves of the assembly (:func:`without_spec_side`).
    """
    client._mcp_ref_scope = guard_scope(getattr(client, "_session_key", None) or "")
    strict_fabric.arm(client)
    setattr(client, SPEC_SIDE_ATTR, crew_spec_side_of(client))


def without_spec_side(client: Any, items: Any) -> Any:
    """*items* without the Crew servers the gateway places on the spec side.

    Reads the last compose's spec side (:func:`compose_scope`), else a fresh one.
    """
    kept = getattr(client, SPEC_SIDE_ATTR, None)
    return drop_crew_spec_side(items, crew_spec_side_of(client) if kept is None else kept)


def narrowed_ref_spec(client: Any, spec: Any) -> Any:
    """*spec* narrowed by the compose's selection: a server it withheld is not missing."""
    return narrowed_spec(spec, *getattr(client, "_mcp_ref_scope", (None, False)))


def withheld_kept(client: Any, withheld: tuple[Any, ...]) -> Any:
    """*withheld* without what the compose's selection left out on purpose."""
    return without_selection_withheld(
        withheld,
        getattr(client, "_mcp_ref_scope", (None, False)),
        # A client built bare (a test double) has no agent.
        getattr(client, "_agent", ""),
    )
