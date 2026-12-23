"""``work_dispatch``'s batch form, on the ``kirocrew-dashboard`` server.

Kept out of :mod:`kiro_crew.mcp_dashboard_session_runs` (the one-item dispatch's
module) for size: the batch is one request, and the gateway does the rest
(:mod:`kiro_crew.dashboard.work_dispatch_batch`). That module imports this one only
with the runtime fabric on, and this one reads ``_dispatch_outcome`` through the
``mcp_dashboard`` facade.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import budget_report
from kiro_crew.mcp_dashboard import _dispatch_outcome
from kiro_crew.mcp_tools.dashboard_client import DashboardError
from kiro_crew.mcp_tools.table import ToolContext
from kiro_crew.platform import redact_via_context as redact

#: The gateway route a batch ``work_dispatch`` creates its items through.
_WORK_DISPATCH_ROUTE = "/api/work-ledger/dispatch"

#: How long a batch call waits for the gateway to create its items (not to start
#: them: the starts run in the gateway after the reply).
_BATCH_CREATE_TIMEOUT_SECS = 300.0

#: Starts the gateway runs at once (``work_dispatch_batch.BATCH_START_WIDTH``, which a
#: test holds equal), so this MCP process imports nothing of the gateway's for it.
_START_WIDTH = 4


def run_work_dispatch_batch(args: dict[str, Any], ctx: ToolContext) -> str:
    """``work_dispatch`` with ``items`` (or ``retry_unbound``): one call, many items.

    The gateway creates every item and answers; it opens, binds and seeds the sessions
    afterwards, up to :data:`_START_WIDTH` at a time, and writes any failure on its item
    (``dashboard/work_dispatch_batch.py``). The reply carries counts and the items
    that were not created, never one line per item.
    """
    body = {
        k: args[k]
        for k in (
            "title",
            "acceptance",
            "agent",
            "agent_kind",
            "seed",
            "session_title",
            "model",
            "reasoning_effort",
            "skills",
            "mcp_servers",
            "items",
            "folder",
            "backend",
            "guidance",
        )
        if args.get(k) not in (None, "")
    }
    if args.get("retry_unbound"):
        body["retry_unbound"] = True
    elif isinstance(body.get("items"), list) and body["items"]:
        # One request for the whole batch, so it always asks for its own forecast.
        body["forecast_n"] = len(body["items"])
    try:
        resp = ctx.client.post(
            _WORK_DISPATCH_ROUTE,
            body,
            session_key=ctx.caller_key,
            timeout=_BATCH_CREATE_TIMEOUT_SECS,
        )
    except DashboardError as refused:
        outcome, code = _dispatch_outcome(refused)
        tail = (
            "Read work_ledger_read summary=true before dispatching again: some items may " "exist."
            if outcome == "outcome_unknown"
            else "Nothing was created."
        )
        return redact(
            f"Error: work_dispatch (batch) {outcome} code={code or 'none'}: "
            f"{refused.error}\n{tail}"
        )
    if "retried" in resp:
        queued = (
            f"Queued {resp.get('retried', 0)} unbound item(s) to start again "
            f"({resp.get('queued_before', 0)} start(s) were already queued)."
        )
        if unreadable := resp.get("unreadable_batches"):
            queued += (
                "\nNot queued: the stored plan of batch(es) "
                f"{', '.join(map(str, unreadable))} could not be read. Try again, or close "
                "their unbound items and dispatch them again."
            )
        unfinished = resp.get("unfinished") or {}
        if not unfinished:
            return redact(queued)
        rows = [f"- {item_id}: {str(why)[:300]}" for item_id, why in list(unfinished.items())[:20]]
        head = f"Failed starts, reason not on the item: {resp.get('unfinished_total')}"
        return redact("\n".join([queued, head, *rows]))
    lines = [
        f"Created {resp.get('created', 0)} item(s) (batch {resp.get('batch_id')}, "
        f"{resp.get('first_item_id')} .. {resp.get('last_item_id')}); the gateway is "
        f"starting {resp.get('starting', 0)} session(s), up to {_START_WIDTH} at a time. "
        "A start that fails is written on its item once, or listed under unfinished when "
        "that write is refused too. Track them with work_ledger_read summary=true "
        "(reconcile.open_starting counts the queue)."
    ]
    forecast = budget_report.forecast_line(resp.get("forecast"))
    if forecast:
        lines.append(forecast)
    missed = resp.get("not_created") or []
    if missed:
        lines.append(f"Not created: {resp.get('not_created_total', len(missed))}")
        for row in missed:
            lines.append(f"- item {row.get('index')}: {row.get('code')}: {row.get('error')}")
    unread = resp.get("not_known") or []
    if unread:
        lines.append(
            f"Not known whether created: {resp.get('not_known_total', len(unread))}. Do not "
            "dispatch these again: work_dispatch retry_unbound=true starts the ones that exist."
        )
        for row in unread:
            lines.append(f"- item {row.get('index')} ({row.get('item_id')}): {row.get('error')}")
    return redact("\n".join(lines))
