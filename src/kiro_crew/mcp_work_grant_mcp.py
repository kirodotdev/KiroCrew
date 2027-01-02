"""``work_grant_mcp``: the MCP half of a conductor's grant to a running worker.

The gateway route ``POST /api/work-ledger/grant-mcp``
(``dashboard/handlers/work_grant_mcp.py``) holds the fence and the writes; this
body forwards the arguments and renders the answer in one line.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.mcp_tools.dashboard_client import DashboardError
from kiro_crew.mcp_tools.table import Tool, ToolContext

NAME = "work_grant_mcp"

ROUTE = "/api/work-ledger/grant-mcp"

_WHEN = {
    "now": "it reaches the worker now",
    "at_turn_end": "it reaches the worker when its running turn and background commands end",
    "at_next_start": "it reaches the worker when its session next starts",
}


def run_work_grant_mcp(args: dict[str, Any], ctx: ToolContext) -> str:
    body = {k: args[k] for k in ("item_id", "servers", "reason") if args.get(k) is not None}
    try:
        resp = ctx.client.post(ROUTE, body, session_key=ctx.caller_key)
    except DashboardError as refused:
        # Only the route's own coded refusal, or a gateway that took no connection, says
        # nothing was written; a timeout or a fault may leave the servers on the worker.
        if refused.code or refused.body.get("refused") is True:
            return f"Error: nothing was granted: {refused.error}"
        return f"Error: outcome unknown: read the item before granting again ({refused.error})"
    added = [n for n in resp.get("servers_added") or [] if isinstance(n, str)]
    held = [n for n in resp.get("already_granted") or [] if isinstance(n, str)]
    item = resp.get("item_id") or args.get("item_id")
    told_again = not added and bool(resp.get("delivery"))
    if told_again:  # granted before and not delivered then: this call delivered it again
        added = [n for n in resp.get("delivered_again") or [] if isinstance(n, str)] or held
    if not added:
        return (
            f"Item `{item}`: the worker already has {', '.join(held) or 'them'}; nothing changed. "
            "If its question is still open, answer it with your own decide."
        )
    when = _WHEN.get(str(resp.get("delivery") or ""), "its delivery is unknown")
    if told_again and resp.get("delivery") != "not_delivered" and not resp.get("note"):
        return (
            f"The worker of item `{item}` already had {', '.join(added)} on its record; "
            f"delivered again: {when}, and it is told."
        )
    if resp.get("note"):
        return f"Granted {', '.join(added)} to the worker of item `{item}`: {resp['note']}."
    if resp.get("delivery") == "not_delivered":
        return (
            f"Granted {', '.join(added)} to item `{item}`: on the worker's record, it was not told."
        )
    return (
        f"Granted {', '.join(added)} to the worker of item `{item}`; {when}, and it is told. "
        "Its conversation and item are unchanged."
    )


def work_grant_mcp_tool() -> Tool:
    """The ``work_grant_mcp`` row, a ledger write on the strict gate."""
    from kiro_crew.fabric_fields_on import WORK_GRANT_MCP_ROW

    return Tool(
        **WORK_GRANT_MCP_ROW,
        run=run_work_grant_mcp,
        identity="strict",
        routes=(f"POST {ROUTE}",),
    )
