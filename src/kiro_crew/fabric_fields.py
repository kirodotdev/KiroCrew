"""The runtime fabric's part of the tool surface: the choosers main's code calls.

Main's tool tables and argument schemas are main's, byte for byte, in both states.
With the fabric on (``edition_locks.runtime_fabric_on``, read per call) the fabric
adds its arguments, bounds and tools per call, from :mod:`kiro_crew.fabric_fields_on`,
which loads only then. With it off nothing here loads that module:
``work_grant_mcp`` is an unknown tool (:func:`tool_off`), a grant list carries
main's ``allowedTools`` (:func:`granted`) and a schema is main's (:func:`narrowed`).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on

#: The fabric's tools: unknown tools while it is off.
FABRIC_TOOLS = frozenset({"work_grant_mcp"})


def tool_off(name: str) -> bool:
    """Whether *name* is one of the fabric's tools and the fabric is off."""
    return name in FABRIC_TOOLS and not runtime_fabric_on()


def granted(refs: tuple[str, ...]) -> tuple[str, ...]:
    """*refs* (``@server/tool`` grants) without the fabric's tools while it is off, so
    an off spec carries main's ``allowedTools``; on, with the fabric's grants added
    (``fabric_fields_on.granted``)."""
    if not runtime_fabric_on():
        return tuple(ref for ref in refs if not tool_off(ref.rpartition("/")[2]))
    from kiro_crew.fabric_fields_on import granted as granted_on

    return granted_on(refs)


def narrowed(schema: Any) -> Any:
    """*schema* as it is while the fabric is off (main's); on, with the fabric's
    arguments and bounds added (``fabric_fields_on.widened``)."""
    if not runtime_fabric_on():
        return schema
    from kiro_crew.fabric_fields_on import widened

    return widened(schema)


def table_served(table: Any) -> Any:
    """The table that serves *table*'s calls while the fabric is on: for the dashboard
    server's ``TABLE``, the fabric's (``dashboard_tools_fabric.table_on``). ``None`` off
    (loading nothing), for every other table, and for that table itself."""
    if not runtime_fabric_on() or table.server != "kirocrew-dashboard":
        return None
    from kiro_crew import mcp_dashboard
    from kiro_crew.dashboard_tools_fabric import table_on

    return table_on() if table is mcp_dashboard.TABLE else None


def schema_of(name: str) -> Any:
    """The fabric's own schema of tool *name* while it is on, else ``None``. Main's
    registries do not hold it, so a validator that finds none there asks here."""
    if not runtime_fabric_on():
        return None
    from kiro_crew.fabric_fields_on import FABRIC_SCHEMAS

    return FABRIC_SCHEMAS.get(name)


def resent(driver: Any, gated: dict[str, Any], message: str) -> Any:
    """*driver*'s pre-output re-send (``driver_fabric.resend_events``) while the fabric is
    on and the driver opted in with ``still_due``; ``None`` off (loading nothing), so
    ``TurnDriver._drive`` iterates main's ``continue_timed_out_calls``."""
    if not runtime_fabric_on() or getattr(driver, "still_due", None) is None:
        return None
    from kiro_crew.messaging.driver_fabric import resend_events

    return resend_events(driver, gated, message)
