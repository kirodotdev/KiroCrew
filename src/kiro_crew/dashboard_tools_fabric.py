"""The runtime fabric's part of the ``kirocrew-dashboard`` server, loaded only with it on.

:mod:`kiro_crew.mcp_dashboard` keeps main's table (``TABLE``) and main's session
tools; its seams (``_table``, and the ``runtime_fabric_on()`` branches in
:mod:`kiro_crew.mcp_dashboard_session_runs`) import this module only with the switch
on. Here: the table with ``work_grant_mcp`` and the batch dispatch's route, and the
create call's extra fields, wait and texts.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from kiro_crew.mcp_tools.table import Tool, ToolTable

#: How long a ``session_create`` call waits for its reply: the gateway's longest wait for
#: the create window (``create_rate_limit_fabric.TOOL_CALL_WAIT_SECS``, 60 s) plus room
#: for the create itself, inside the 120 s one MCP call lives.
CREATE_TIMEOUT_SECS = 100.0

#: The route the batch form of ``work_dispatch`` reaches (``dispatch_batch_tool_fabric``).
_BATCH_ROUTE = "POST /api/work-ledger/dispatch"

_TABLE: list[ToolTable] = []


def _session_tools_on() -> tuple[Tool, ...]:
    """Main's session rows, with ``work_grant_mcp`` after ``worker_capabilities`` and the
    batch dispatch's route on ``work_dispatch``."""
    from kiro_crew import mcp_dashboard as md
    from kiro_crew.mcp_work_grant_mcp import work_grant_mcp_tool

    rows: list[Tool] = []
    for row in md._session_tools():
        if row.name == "work_dispatch":
            routes = list(row.routes)
            routes.insert(routes.index("POST /api/work-ledger/record") + 1, _BATCH_ROUTE)
            row = dataclasses.replace(row, routes=tuple(routes))
        rows.append(row)
        if row.name == "worker_capabilities":
            rows.append(work_grant_mcp_tool())
    return tuple(rows)


def table_on() -> ToolTable:
    """The server's table with the fabric on, built on its first use (seam pattern b)."""
    if not _TABLE:
        from kiro_crew import mcp_dashboard as md
        from kiro_crew.fabric_fields_on import WORK_GRANT_MCP_SCHEMA

        _TABLE.append(
            ToolTable(
                md.SERVER_NAME,
                (*md._folder_tools(), *md._tag_tools(), *md._board_tools(), *_session_tools_on()),
                # The grant's schema by name, so main's registry may leave it out.
                validators={**md.MCP_DASHBOARD_SCHEMAS, "work_grant_mcp": WORK_GRANT_MCP_SCHEMA},
                strict_gate=md._session_control_gate,
            )
        )
    return _TABLE[0]


def add_create_fields(payload: dict[str, Any], args: dict[str, Any]) -> None:
    """``session_create``'s fabric fields into the create *payload*."""
    if args.get("ledger_item_id"):
        payload["ledger_item_id"] = args["ledger_item_id"]
    if args.get("dispatch_seed"):
        payload["dispatch_seed"] = args["dispatch_seed"]
    if args.get("mcp_servers") is not None:
        payload["mcp_servers"] = args["mcp_servers"]


def create_refusal(args: dict[str, Any]) -> str:
    """``session_create``'s refusal of ``mcp_servers`` for another gateway, or ``""``."""
    if args.get("mcp_servers") is not None and ("crew" in args or args.get("work_item")):
        return "Error: mcp_servers is taken only for a session on this gateway, not with crew."
    return ""


def dispatch_create_fields(args: dict[str, Any], item_id: str) -> dict[str, Any]:
    """``work_dispatch``'s fabric fields of its create call."""
    return {
        # Not counted against the create window: the item bounds it.
        "ledger_item_id": item_id,
        # The gateway sends it when this process dies first (``dispatch_handover_fabric``).
        "dispatch_seed": args["seed"],
        **({"mcp_servers": args["mcp_servers"]} if args.get("mcp_servers") is not None else {}),
    }


def lost_create_note(item_id: str) -> str:
    """What ``work_dispatch`` says of an item whose create reply was lost: it stays open.

    The gateway may still open the worker, and then binds and seeds it itself
    (``dispatch_handover_fabric``), which it does for an open item only.
    """
    return (
        f"Item `{item_id}` stays open: if the session was opened, the gateway binds and seeds "
        "it itself about two minutes later. If the item has no worker after that, close it "
        "and dispatch again."
    )


def cleanup_decision(step: str, error: str) -> str:
    """The abandoned item's decision, with the step's error (redacted by the caller)."""
    why = f": {error[:1500]}" if error else ""
    return f"work_dispatch failed at step {step}{why}; nothing was sent."
