"""Records what a stop left in a board's store and out of its crew log. Runtime fabric only.

A write goes into the store first and into the crew log second, so a gateway killed in
between leaves a store that holds more than the log. The board then cannot be rebuilt, and
a write sent alone leaves one item that way. A settle
(:func:`~kiro_crew.dashboard.handlers.fabric_work_ledger_conductor.record_settle`) and a
batch (:mod:`~kiro_crew.dashboard.handlers.work_batch_create_fabric`) write hundreds before
their one append, so what they left out is recorded afterwards (:func:`record`): by the
next start, and by the board's next settle where the conductor's chat was not open then.

What the store says stands, as its conductor may have read it since. Each entry carries the
store's own event id and the item as it stands, so one that is recorded twice, as by two
gateways on one store, changes nothing.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from kiro_crew.dashboard import board_notes_fabric
from kiro_crew.dashboard.board_notes_fabric import SETTLES
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers.fabric_work_ledger_conductor import WriteRow, record_rows
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.work_vocab import WORK_FOLD_NAME

work_ledger = routes.work_ledger
WorkLedgerError = routes.WorkLedgerError

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")


async def resume(state: DashboardState) -> None:
    """At gateway start: record what a settle the stop cut short left out, for each
    conductor whose chat is open here."""
    boards = board_notes_fabric.open_boards(state)
    for key in await asyncio.to_thread(board_notes_fabric.of_boards, boards, SETTLES):
        async with routes._board_lock(key):
            await routes._drain_before_cancelling(finish_settle(state, key))


async def finish_settle(state: DashboardState, key: str) -> bool:
    """Record what a settle a stop cut short left out of the log of *key*'s board; whether
    nothing is left. The caller holds the board's lock. What cannot be recorded now stays
    named in the board's file."""
    try:
        ids = await asyncio.to_thread(board_notes_fabric.read, key, SETTLES)
    except OSError:
        logger.warning("work ledger: %s's cut settle could not be read", key, exc_info=True)
        return False
    if not await record(state, key, "work_ledger_record", ids, ("verdict", "close")):
        return False
    if ids:
        await asyncio.to_thread(board_notes_fabric.keep, key, SETTLES, ())
    return True


async def record(
    state: DashboardState,
    key: str,
    operation: str,
    item_ids: list[str],
    actions: tuple[str, ...],
) -> bool:
    """Append the last write of each of *actions* on each of *item_ids* that the store of
    *key*'s board holds and its log does not; whether the log then holds them all.

    The caller holds the board's lock. *operation* is the audit name of the cut write.
    """
    if not item_ids:
        return True
    try:
        unit, refusal = await asyncio.to_thread(
            routes._acting_unit, state, key, operation, " ".join(actions), key
        )
        if refusal is None:
            refusal = await routes._refuse_if_dirty(key, key, operation)
        if refusal is not None:
            return False
        assert unit is not None
        rows = await asyncio.to_thread(_left_out, key, item_ids, actions)
        await record_rows(state, key, unit, operation, rows)
    except Exception:  # noqa: BLE001 - the store stands, and the write that asks goes on
        logger.warning("work ledger: %s's log still lacks a cut write", key, exc_info=True)
        return False
    return all(row.refused is None for row in rows)


def _logged(key: str) -> dict[str, Any]:
    """The board the log of *key* holds. BLOCKING. Never folded here: where nothing has
    folded that log since the start, this waits for the background prime, and raises once
    that takes too long."""
    from kiro_crew.crew_log import slot_prime
    from kiro_crew.crew_log.projection import read_slot_projection
    from kiro_crew.crew_log.projection_slot_memo import SlotFoldNotReady
    from kiro_crew.dashboard_feed import PRIME_WAIT_SECONDS

    try:
        return read_slot_projection(key, WORK_FOLD_NAME, cold=False).value
    except SlotFoldNotReady:
        slot_prime.schedule(key, WORK_FOLD_NAME)
        slot_prime.wait(key, WORK_FOLD_NAME, PRIME_WAIT_SECONDS)
    return read_slot_projection(key, WORK_FOLD_NAME, cold=False).value


def _left_out(key: str, item_ids: list[str], actions: tuple[str, ...]) -> list[WriteRow]:
    """:func:`record`'s rows: what the store holds and the log lacks, as written. BLOCKING."""
    board = _logged(key)
    logged = {item["item_id"]: {ev["id"] for ev in item["events"]} for item in board["items"]}
    let_go = board["forgotten"]["baseline_ids"]
    header = work_ledger.read_conductor(key, strict=True)
    rows: list[WriteRow] = []
    for item_id in item_ids:
        try:
            item = work_ledger.read_work_item(key, item_id, strict=True)
        except WorkLedgerError:  # a line a stop tore names none
            continue
        if item is None:
            continue
        if item_id not in logged and (item.recorded_at or item_id in let_go):
            continue  # closed in the log as well, whose fold keeps only the newest of those
        events = work_ledger.read_events(key, item_id)
        row = WriteRow(item_id, [], stored=True)
        for action in actions:
            event = next((ev for ev in reversed(events) if ev.kind == action), None)
            if event is None or event.id in logged.get(item_id, ()):
                continue
            if action == "close" and not item.is_terminal:
                _take_back(key, item_id, event.id)
                continue
            row.asked.append((action, {}))
            row.took(key, {"conductor": header, "item": item, "event": event})
        if row.wrote:
            rows.append(row)
    return rows


def _take_back(key: str, item_id: str, event_id: str) -> None:
    """Remove the line of a close the stop cut between the store's two files: the item is
    still open, and a commit that fails there takes its line back too. BLOCKING."""
    with work_ledger.item_lock(key, item_id, create=False):
        path = work_ledger.item_events_path(key, item_id)
        events = work_ledger._read_events_unlocked(path, strict=True)
        kept = [json.dumps(ev.to_dict(), ensure_ascii=False) for ev in events if ev.id != event_id]
        work_ledger._restore_text(path, "".join(f"{line}\n" for line in kept))
