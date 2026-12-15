"""Pull a board's remote worker reports on its patrol tick (remote-dispatch RFC OQ 1).

A remote worker's ``work_report`` lands in the peer's ``hub:<conductor>`` mailbox,
and the hub learns it only by pulling (:func:`remote_ingest.ingest_board`). A local
worker needs no pull: its report writes the ledger itself. So the work-ledger
patrol tick (``autonudge_service.firing``) calls :func:`pull_on_patrol` for its
own board just before the person-wait hold and the probe read it. A pulled
report is filed as an ordinary recorded report, so the hold and the gate see it
on that same tick and wake the conductor exactly as for a local one. The pull
itself spends no model turn.

Only a board with an open crew-bound item (or a peer slot still to close) is
pulled; a board with only local items makes no peer call. Each crew is read in one batch call per tick
(``remote_batch_pull``). Nothing new crosses the
tunnel: the hub still pulls and the peer never connects back, through the same
``peer_call`` (path fence, byte cap, ``_redact_peer_payload``).

Bounds. One board per tick, cut off at :data:`BOARD_TIMEOUT_SECS`, and inside it
each item at ``PULL_TIMEOUT_SECS``, so an unreachable crew delays only its own
conductor's tick. A board a read is already pulling is skipped by
``ingest_board``'s own guard. Behind ``work_ledger.remote_dispatch``: off, nothing
is pulled.

Each tick, and once at boot, :func:`sweep_closes` also closes retired peer slots
on every board here, so a slot retired before its conductor stopped patrolling is
still closed when its crew comes back, and a close that failed is tried again on
a later tick once its backoff has passed.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from kiro_crew import work_ledger

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: Seconds one board's pull may take in all, its lock waits included. Above the
#: read path's own pull budget (``remote_ingest.READ_DEADLINE_SECS``) and well
#: under the patrol interval.
BOARD_TIMEOUT_SECS = 10.0


def _needs_pull(board: str) -> bool:
    """Switch on, an open crew-bound item, and a clean cache. BLOCKING.

    A dirty board waits for a rebuild; pulling it would only refuse, and each refusal
    writes a ``denied`` audit row no caller caused, every tick until the rebuild.
    """
    from kiro_crew.remote_dispatch import remote_dispatch_enabled

    return (
        remote_dispatch_enabled()
        and work_ledger.board_has_open_remote(board)
        and work_ledger.cache_dirty(board) is None
    )


async def pull_on_patrol(state: DashboardState, board: str) -> bool:
    """Pull *board*'s remote reports once, for its patrol tick. Never raises.

    True when a pull ran (finished, cut off or failed); False when the board needed
    none, so no peer call was made.
    """
    from kiro_crew.dashboard.handlers import remote_ingest

    try:
        needed = await asyncio.to_thread(_needs_pull, board)
    except Exception:
        logger.debug("remote pull: board check failed", exc_info=True)
        return False
    if not needed:
        return False
    try:
        await asyncio.wait_for(remote_ingest.ingest_board(state, board), BOARD_TIMEOUT_SECS)
    except TimeoutError:
        logger.info("remote pull: pull for one board passed %ss", BOARD_TIMEOUT_SECS)
    except Exception:
        logger.warning("remote pull: pull failed for one board", exc_info=True)
    return True


#: Most boards one close sweep visits; the rest wait for the next tick or boot.
MAX_CLOSE_BOARDS_PER_SWEEP = 64

#: Where the next sweep's window of boards starts, so a capped sweep never leaves
#: the same tail unvisited every time.
_close_cursor = 0


def _close_window(boards: list[str]) -> list[str]:
    """At most :data:`MAX_CLOSE_BOARDS_PER_SWEEP` of *boards*, rotating between sweeps."""
    global _close_cursor
    if len(boards) <= MAX_CLOSE_BOARDS_PER_SWEEP:
        _close_cursor = 0
        return boards
    start = _close_cursor % len(boards)
    _close_cursor = start + MAX_CLOSE_BOARDS_PER_SWEEP
    return (boards[start:] + boards[:start])[:MAX_CLOSE_BOARDS_PER_SWEEP]


def _boards_to_close() -> list[str]:
    """Boards with a peer slot still to close, clean cache, switch on. BLOCKING."""
    from kiro_crew.remote_dispatch import remote_dispatch_enabled

    if not remote_dispatch_enabled():
        return []
    boards = _close_window(work_ledger.boards_with_pending_close())
    return [b for b in boards if work_ledger.cache_dirty(b) is None]


async def sweep_closes(state: "DashboardState") -> list[str]:
    """Start the close of every retired peer slot whose crew reads connected. Never raises.

    The pull closes a retired slot only on a board someone still patrols or reads.
    Once its items close, that conductor's patrol stops, so a crew that comes back
    later would keep the old worker running unwatched. This sweep finds those
    slots from local files alone and hands each board to
    ``remote_ingest._schedule_closes``, which sends a DELETE only to a crew whose
    tunnel already reads connected, and only for a slot that is neither in flight
    nor inside the backoff a failed close left (``remote_ingest._CLOSE_RETRY``),
    so a failed close is tried again by a later sweep, not forgotten. It runs
    once at boot, after the startup tunnel revive, and on every work-ledger patrol
    tick, with no timer of its own. Each board's items are read SETTLED, under its
    board lock as ``ingest_board`` reads them, so a retire still being recorded
    (and possibly rolled back) never closes its worker. The whole sweep is cut off
    at :data:`BOARD_TIMEOUT_SECS`. :func:`_retire_left_bound` first retires closed items left bound.

    shortcut: with no conductor patrolling anywhere, a crew that reconnects after
    boot is closed only at the next boot or patrol tick; add a tunnel-connect hook
    if that wait matters.

    Answers the boards it handed on, for tests and the debug log.
    """
    swept: list[str] = []
    try:
        await asyncio.wait_for(_sweep(state, swept), BOARD_TIMEOUT_SECS)
    except Exception:  # noqa: BLE001 - a timeout or scan fault ends this sweep
        logger.debug("remote close sweep stopped early", exc_info=True)
    return swept


async def _sweep(state: "DashboardState", swept: list[str]) -> None:
    from kiro_crew.dashboard.handlers import remote_ingest
    from kiro_crew.dashboard.handlers.work_ledger import _board_lock

    for board in await asyncio.to_thread(_boards_to_close):
        try:
            async with _board_lock(board):
                if await asyncio.to_thread(work_ledger.cache_dirty, board) is not None:
                    continue
                items = await asyncio.to_thread(work_ledger.list_work_items, board)
            items = await _retire_left_bound(state, board, items)
            remote_ingest._schedule_closes(state, board, items)
            swept.append(board)
        except Exception:  # noqa: BLE001 - one board must never stop the rest
            logger.warning("remote close sweep failed for one board", exc_info=True)


#: How long a closed item may stay bound to its crew before a sweep records its
#: retire itself: the close's own step (``remote_ingest.close_remote_item``) records
#: it right after the close, with that turn's reason. shortcut: an age, not a
#: handshake, so a step stalled past it loses ``owner_closed``; mark it if that shows.
LEFT_BOUND_GRACE_SECS = 600.0

#: When a sweep may next try each left-bound slot's retire, on the awake clock. Its
#: own map, so no close of that slot waits on it (``remote_ingest._CLOSE_RETRY``).
_LEFT_BOUND_DUE: dict[tuple[str, str], float] = {}


def _left_bound(item: work_ledger.WorkItem, started: int) -> bool:
    """Whether *item* is closed and still bound to a crew, with no close step to wait for.

    That is, closed before this process started (*started*, whole epoch seconds) or
    at least the grace ago. A ``closed_at`` that does not parse counts as old.
    """
    if not (item.is_terminal and item.worker_instance_id and item.worker_session_key):
        return False
    closed = work_ledger.parse_stamp(item.closed_at or "")
    stamp = closed.timestamp() if closed else 0.0
    return stamp < started or time.time() - stamp >= LEFT_BOUND_GRACE_SECS


async def _retire_left_bound(
    state: "DashboardState", board: str, items: list[work_ledger.WorkItem]
) -> list[work_ledger.WorkItem]:
    """*items*, each closed one still bound to a connected crew retired first. Never raises.

    A hub that stopped before a close's own step, or a retire there that did not
    land, leaves the item bound with no ``retired`` entry, so its crew keeps the
    worker open and its estimate reserved. This records the entry with the wake
    reason (``item_closed``), so the slot closes as a wake close does. One try an
    hour per slot (:data:`_LEFT_BOUND_DUE`), cut off or refused: its audit row does
    not repeat each sweep, and a second sweep meanwhile leaves it to this one. Only while
    the crew reads connected, so a close can follow: a crew down or removed keeps it as is.
    """
    from kiro_crew.dashboard.handlers import remote_ingest

    started = int(state.start_time)
    mgr = getattr(state, "instances_manager", None)
    out: list[work_ledger.WorkItem] = []
    for item in items:
        key = (item.worker_instance_id or "", item.worker_session_key or "")
        now = remote_ingest._monotonic()
        if (
            _left_bound(item, started)
            and remote_ingest._crew_state(mgr, key[0]) == "connected"
            and _LEFT_BOUND_DUE.get(key, now) <= now
        ):
            _LEFT_BOUND_DUE[key] = now + remote_ingest.CLOSE_RETRY_MAX_SECS
            try:
                resp = await remote_ingest._record_retire(
                    state, board, item, remote_ingest.CLOSE_BY_WAKE
                )
                if remote_ingest._landed(resp):
                    _LEFT_BOUND_DUE.pop(key, None)
                    item = await remote_ingest.settled_item(board, item.item_id) or item
            except Exception:  # noqa: BLE001 - the first sweep past the hour tries again
                logger.warning("remote close sweep: one retire not recorded", exc_info=True)
        out.append(item)
    return out


async def on_patrol_tick(state: "DashboardState", board: str) -> None:
    """The patrol tick's remote step: pull *board*, then sweep closes. Never raises."""
    await pull_on_patrol(state, board)
    await sweep_closes(state)


def ensure_running(_state: DashboardState) -> None:
    """No-op: nothing runs in the background any more.

    shortcut: kept only for the bind route's call (``remote_dispatch_routes``,
    owned by another change); delete with that call.
    """
