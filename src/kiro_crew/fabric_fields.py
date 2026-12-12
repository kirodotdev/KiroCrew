"""The runtime fabric's part of the argument validators, taken out while it is off.

The validator schemas are built at import, before the switch is frozen, so they carry
the fabric's arguments in both states. :func:`narrowed` gives a schema as main has it
while the fabric is off (``edition_locks.runtime_fabric_on``, read per call): the
fabric's arguments are unknown fields, refused with main's text and main's list of
accepted fields, ``work_ledger_record``'s ``concurrency_cap`` is bounded at main's
32 and ``session_broadcast``'s ``targets`` at main's 50. Only Crew's own registered
schemas are narrowed (:func:`_crew_schema`): an app tool's schema answers as it does
on main, whatever its name or fields.
``work_grant_mcp`` is an unknown tool (:func:`tool_off`). The tool lists hide the same part
(``mcp_dashboard_tool_list._FABRIC_ARGS``, ``mcp_work_tool_list._FABRIC_ARGS`` and the
core schemas); ``test_runtime_fabric_validators_off`` holds the two equal.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from kiro_crew.validation_parts.input_bounds import MAX_BROADCAST_TARGETS

#: The fabric's arguments, by tool name.
FABRIC_FIELDS: dict[str, frozenset[str]] = {
    **dict.fromkeys(
        ("spawn_run", "spawn_sub_agents", "spawn_continue", "task_run", "session_create"),
        frozenset({"mcp_servers"}),
    ),
    "work_dispatch": frozenset({"mcp_servers", "items", "retry_unbound"}),
    "work_ledger_read": frozenset({"summary", "limit", "after"}),
    "accept_eval": frozenset({"settle", "close_workers"}),
}
#: The fabric's tools: unknown tools while it is off.
FABRIC_TOOLS = frozenset({"work_grant_mcp"})
#: Main's bound on a goal's ``concurrency_cap`` (``work_ledger_records.
#: MAX_GOAL_CONCURRENCY_CAP``, pinned equal by the test above).
OFF_CONCURRENCY_CAP = 32
#: Each off bound: tool name to (field, ``FieldSpec`` attribute, main's value).
_OFF_BOUNDS: dict[str, tuple[str, str, int]] = {
    "work_ledger_record": ("concurrency_cap", "max_val", OFF_CONCURRENCY_CAP),
    "session_broadcast": ("targets", "max_items", MAX_BROADCAST_TARGETS),
}


def tool_off(name: str) -> bool:
    """Whether *name* is one of the fabric's tools and the fabric is off."""
    from kiro_crew.edition_locks import runtime_fabric_on

    return name in FABRIC_TOOLS and not runtime_fabric_on()


def granted(refs: tuple[str, ...]) -> tuple[str, ...]:
    """*refs* (``@server/tool`` grants) without the fabric's tools while it is off, so
    an off spec carries main's ``allowedTools``."""
    return tuple(ref for ref in refs if not tool_off(ref.rpartition("/")[2]))


def _crew_schema(name: str) -> Any:
    """Crew's own registered schema of tool *name* (one object per tool), or ``None``."""
    from kiro_crew import validation as v

    for registry in (v.MCP_CORE_SCHEMAS, v.MCP_DASHBOARD_SCHEMAS, v.MCP_WORK_SCHEMAS):
        if name in registry:
            return registry[name]
    return v.SPAWN_CONTINUE_SCHEMA if name == "spawn_continue" else None


def narrowed(schema: Any) -> Any:
    """*schema* as main has it while the fabric is off; as it is while it is on."""
    gated = FABRIC_FIELDS.get(schema.tool_name, frozenset())
    bound = _OFF_BOUNDS.get(schema.tool_name)
    if not (gated or bound) or schema is not _crew_schema(schema.tool_name):
        return schema
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        return schema
    fields = [
        dataclasses.replace(f, **{bound[1]: bound[2]}) if bound and f.name == bound[0] else f
        for f in schema.fields
        if f.name not in gated
    ]
    return dataclasses.replace(schema, fields=fields)
