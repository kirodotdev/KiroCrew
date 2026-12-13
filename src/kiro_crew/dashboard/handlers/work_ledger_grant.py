"""The ledger calls ``work_grant_mcp`` makes: the caller's own item by id, the
``decide`` that names the servers it granted, and whether a revived chat holds an open item.

Served through :mod:`kiro_crew.dashboard.handlers.work_ledger`, which callers and tests
import and patch; this module never imports it. Split out of ``work_ledger_conductor``,
whose one commit-and-record path the decision write takes.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew import session_ledger, work_ledger
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard.handlers.work_ledger_conductor import _record_conductor_write
from kiro_crew.dashboard.handlers.work_ledger_recording import _acting_unit
from kiro_crew.dashboard.handlers.work_ledger_refusals import _refuse_400
from kiro_crew.dashboard.state import DashboardState


def read_own_item(key: str, item_id: str) -> work_ledger.WorkItem | None:
    """Item *item_id* on the ledger of *key*, the caller's own key that
    ``_caller_key`` resolved, or ``None`` when that ledger has no such item.

    For ``work_grant_mcp``, which names an item, never a board. Raises ``OSError``
    when the ledger cannot be read. Blocking.
    """
    try:
        return work_ledger.read_work_item(key, item_id, strict=True)
    except work_ledger.WorkLedgerError:
        return None


def holds_open_item(slot_key: str) -> bool:
    """Whether *slot_key*'s binding names an item that is not terminal. An unreadable
    binding or item reads as none. Blocking."""
    binding = work_ledger.read_binding(session_ledger.ledger_key(slot_key))
    item = work_ledger.read_work_item(*binding) if binding else None
    return item is not None and not item.is_terminal


async def record_decision(
    state: DashboardState, key: str, item_id: str, decision: str, *, operation: str
) -> web.Response:
    """Write a ``decide`` of *decision*, cut to the field's bound, on *key*'s own item.

    For ``work_grant_mcp``, whose decision names the servers it granted. Through
    :func:`_record_conductor_write`, the one commit-and-record path every conductor
    write takes (the board lock and the crew-log entry the ledger is rebuilt from), as
    the ``session_send`` hand-back writes its ``decide``. A 200 when written; any other
    response is the refusal, and nothing is written then.
    """
    unit, refusal = _acting_unit(state, key, operation, item_id)
    if refusal is not None:
        return refusal
    assert unit is not None
    try:
        cleaned = crew_log_emit.safe_work_fields(
            {
                "action": "decide",
                "item_id": item_id,
                "decision": decision[: work_ledger.MAX_DECISION_CHARS],
            }
        )
    except crew_log_emit.WorkFieldError as exc:
        return _refuse_400("invalid_value", str(exc), "decision")
    return await _record_conductor_write(state, key, unit, "decide", cleaned, operation=operation)
