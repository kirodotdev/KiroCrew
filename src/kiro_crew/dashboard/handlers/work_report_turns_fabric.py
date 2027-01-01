"""How the reports of one board's workers wait for its lock, with the runtime fabric on.

The board lock serves its callers in arrival order. With the fabric on one board can
have hundreds of workers working at once, and a report holds the lock across about ten
thread hops, each of which waits for a busy event loop. Everything else that takes the
lock then queued behind every waiting report: a worker's ``work_brief``, the look at the
binding each report starts with, the conductor's own reads and writes, a person's board
page. A brief that waits past its client's 30 seconds is a worker that never starts.

So reports take turns among themselves first (:func:`in_turn`), and only the one whose
turn it is waits at the board lock. Any other caller waits for the holder and for the
non-report callers ahead of it. The turn is taken outside the lock and nothing holding
the lock waits for a turn, so the two cannot deadlock.

A batch's binds take their turn in the same line (:func:`start_turn`). A bind holds the
lock as long as a report does and a batch has up to 1000 of them, so binds that went
ahead of the reports would starve them: a worker whose report waits has finished its
work and still holds its slot, and the sessions the binds open wait for that slot. In
one line a batch starts workers only as fast as the board takes their reports.

The worker's own copy of a report is written after the lock is released
(:func:`file_copy`): the board is never rebuilt from it, and a report whose copy fails
stands, so it needs no hold. On a crew's board it is written at once, because the crew's
log cites the worker's log up to and including that copy.

A worker whose reply was lost sends its ``done`` again. When the item holds that report
already, the call is answered as recorded and nothing is written (:func:`recorded_already`),
so the acceptance that runs for the report stands.

Loaded only with the runtime fabric on: ``work_ledger_worker._work_report`` reads the
switch and imports this module in its on branches.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers.office_slides import _KeyedLocks
from kiro_crew.dashboard.handlers.remote_ingest_peer import _read_work_state
from kiro_crew.ledger_writes_fabric import held_done

#: The store, read through the facade: only the two phase-2 seams import it.
work_ledger = routes.work_ledger

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")

#: One lock per board, held by the report, or the batch's bind, whose turn it is.
_TURNS = _KeyedLocks()

#: The worker-log copies of the report being filed: ``(unit, entry, item id)``.
_COPIES: contextvars.ContextVar[list[tuple[str, dict[str, Any], str]]] = contextvars.ContextVar(
    "work_report_copies"
)


async def file_copy(unit: str, entry: dict[str, Any], item_id: str, *, cited: bool) -> None:
    """Write *entry* to the worker's own log: now when the caller goes on to cite it
    (*cited*), else once :func:`in_turn` has let the board's lock go."""
    copy = (unit, entry, item_id)
    if cited:
        await _write_copies([copy])
    else:
        _COPIES.get().append(copy)


async def _write_copies(copies: list[tuple[str, dict[str, Any], str]]) -> None:
    for unit, entry, item_id in copies:
        if not await asyncio.to_thread(crew_log_emit.on_work_recorded, unit, entry):
            logger.warning(
                "work report for %s landed on the board; the worker's copy did not", item_id
            )


def _held(board: str, item_id: str, report: dict[str, Any]) -> Any | None:
    """The item, when *report* is the ``done`` it holds and the board's log has it. BLOCKING.

    A gateway that stopped between the store's write and the log's leaves a ``done`` the log
    lacks: that one is recorded again, as is one the log cannot be asked about now.
    """
    item = work_ledger.read_work_item(board, item_id)
    event = item and held_done(item, work_ledger.read_events(board, item_id), report)
    if not event:
        return None
    try:
        logged = _read_work_state(board)["items"][item_id]["events"]
    except Exception:  # noqa: BLE001 - not folded yet, or unreadable
        return None
    return item if any(row["id"] == event.id for row in logged) else None


async def recorded_already(
    caller: str, board: str, item_id: str, report: dict[str, Any]
) -> web.Response | None:
    """The answer to *report*, a ``done``, when it is the one the item holds: the reply and
    the audit row of a recorded report, with nothing written. ``None`` for one to record."""
    item = await asyncio.to_thread(_held, board, item_id, report)
    if item is None:
        return None
    routes._audit(caller, "work_report", "ok", resources=f"{item_id} status={item.status}")
    await asyncio.to_thread(work_ledger.clear_undelivered, caller)
    return web.json_response(
        {"ok": True, "item_id": item_id, "status": item.status, "round": item.round}
    )


def start_turn(slot: str) -> contextlib.AbstractAsyncContextManager[None]:
    """*slot*'s turn for one bind of a batch, after the reports that came first."""
    return _TURNS.hold(slot)


async def in_turn(
    slot: str,
    lock: Callable[[str], Any],
    file_report: Callable[[], Awaitable[web.Response]],
) -> web.Response:
    """Run *file_report* under *slot*'s board *lock*, after the reports that came first.

    The copies it left for later (:func:`file_copy`) are written before the answer goes out,
    also when the caller was cancelled after the report landed.
    """
    copies: list[tuple[str, dict[str, Any], str]] = []
    token = _COPIES.set(copies)
    try:
        async with _TURNS.hold(slot), lock(slot):
            return await file_report()
    finally:
        _COPIES.reset(token)
        if copies:
            await routes._drain_before_cancelling(_write_copies(copies))
