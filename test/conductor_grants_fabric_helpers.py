"""The conductor spec's shipped grants, with and without the Runtime Fabric's own.

Used by ``test_conductor_allowed_tools_survive``.
"""

from __future__ import annotations

from kiro_crew.agent_materialization import conductor_agents

#: The grants the Runtime Fabric ships beyond main's history, written out rather than
#: read from the fabric's own table, so a change there is seen here instead of followed.
_ON_ONLY_GRANTS: dict[str, frozenset[str]] = {
    "kirocrew-conductor": frozenset({"@kirocrew-dashboard/work_grant_mcp"}),
    "kirocrew-ledger-conductor": frozenset({"@kirocrew-dashboard/work_grant_mcp"}),
}


def _shipped_history(name: str, *, on: bool) -> frozenset[str]:
    """*name*'s history (main's table, which this file pins the tuples to), plus the
    fabric's grants when the test runs with the switch *on*."""
    history = conductor_agents._SHIPPED_GRANT_HISTORY[name]
    return history | _ON_ONLY_GRANTS.get(name, frozenset()) if on else history
