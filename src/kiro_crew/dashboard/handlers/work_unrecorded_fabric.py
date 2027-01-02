"""Records what a stop left in a board's store and out of its crew log. Runtime fabric only.

A write goes into the store first and into the crew log second, so a gateway killed in
between leaves a store that holds more than the log. The board then cannot be rebuilt, and
a write sent alone leaves one item that way. A settle
(:func:`~kiro_crew.dashboard.handlers.fabric_work_ledger_conductor.record_settle`) and a
batch (:mod:`~kiro_crew.dashboard.handlers.work_batch_create_fabric`) write hundreds before
their one append, so the board's file names their items and what they left out is recorded
afterwards (:func:`finish_settle`): by the next start, and by the board's next settle where
that start could not.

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

#: The audit name of what is recorded here.
_OPERATION = "work_ledger_record"


async def resume(state: DashboardState) -> None:
    """At gateway start: record what a settle the stop cut short left out, for each
    conductor whose chat is open here."""
    boards = board_notes_fabric.open_boards(state)
    for key in await asyncio.to_thread(board_notes_fabric.of_boards, boards, SETTLES):
        async with routes._board_lock(key):
            await routes._drain_before_cancelling(finish_settle(state, key))


async def finish_settle(state: DashboardState, key: str) -> bool:
    """Record what the log of *key*'s board lacks of the items its file names; whether it
    lacks nothing then. The caller holds the board's lock. What cannot be recorded now stays
    named, for the board's next settle or the next start."""
    try:
        ids = await asyncio.to_thread(board_notes_fabric.read, key, SETTLES)
    except OSError:
        logger.warning("work ledger: %s's cut settle could not be read", key, exc_info=True)
        return False
    if not ids:
        return True
    if not await _record(state, key, ids):
        return False
    await asyncio.to_thread(board_notes_fabric.strike, key, SETTLES, ids)
    return True


async def _record(state: DashboardState, key: str, item_ids: list[str]) -> bool:
    """Append what the store of *key*'s board holds of *item_ids* and its log does not;
    whether the log then holds it all."""
    try:
        unit, refusal = await asyncio.to_thread(
            routes._acting_unit, state, key, _OPERATION, "settle", key
        )
        if refusal is None:
            refusal = await routes._refuse_if_dirty(key, key, _OPERATION)
        if refusal is not None:
            return False
        assert unit is not None
        rows = await asyncio.to_thread(_left_out, key, item_ids)
        await record_rows(state, key, unit, _OPERATION, rows)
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


def _left_out(key: str, item_ids: list[str]) -> list[WriteRow]:
    """:func:`_record`'s rows: what the store holds and the log lacks, as written. BLOCKING.

    Every such write of an item and not its newest alone: an item may be judged again
    before the log took the verdict a stop left out.
    """
    board = _logged(key)
    logged = {item["item_id"]: item for item in board["items"]}
    let_go = board["forgotten"]["baseline_ids"]
    header = work_ledger.read_conductor(key, strict=True)
    rows: list[WriteRow] = []
    for item_id in item_ids:
        held = logged.get(item_id)
        try:
            item, events = _stands(key, item_id, held)
        except WorkLedgerError:  # a line a stop tore names none
            continue
        if item is None:
            continue
        if held is None and (item.recorded_at or item_id in let_go):
            continue  # closed in the log as well, whose fold keeps only the newest of those
        # An item the log never held goes there whole with its first verdict, so its create
        # is owed only while nothing else happened to it.
        owed = ("create",) if held is None and len(events) == 1 else ("verdict", "close")
        row = WriteRow(item_id, [], stored=True)
        for event in events:
            if event.kind in owed and not _holds(held, event):
                row.asked.append((event.kind, {}))
                row.took(key, {"conductor": header, "item": item, "event": event})
        if row.wrote:
            rows.append(row)
    return rows


def _holds(held: dict[str, Any] | None, event: Any) -> bool:
    """Whether the log's item *held* has *event*."""
    return held is not None and any(logged["id"] == event.id for logged in held["events"])


def _stands(key: str, item_id: str, held: dict[str, Any] | None) -> tuple[Any, list[Any]]:
    """*item_id* of *key*'s board and its events, both read under its lock. BLOCKING. An I/O
    fault raises.

    The store writes the event line first and the item second. Where a stop came between
    the two, the item does not say what its last line says: that line is taken out, as a
    commit that fails there takes its own out, and nobody was told of that write.
    """
    with work_ledger.item_lock(key, item_id, create=False):
        item = work_ledger.read_work_item(key, item_id, strict=True)
        path = work_ledger.item_events_path(key, item_id)
        events = work_ledger._read_events_unlocked(path, strict=True)
        if item is not None and events and _cut(item, events[-1], held):
            events.pop()
            lines = [json.dumps(event.to_dict(), ensure_ascii=False) for event in events]
            work_ledger._restore_text(path, "".join(f"{line}\n" for line in lines))
    return item, events


def _cut(item: Any, event: Any, held: dict[str, Any] | None) -> bool:
    """Whether *item*, whose log's copy is *held*, lacks what its last line *event* says."""
    if _holds(held, event):
        return False
    if event.kind == "close":
        return not item.is_terminal
    if event.kind != "verdict":
        return False
    # One more fail of a failed item changes nothing but the count.
    same_count = held is not None and item.fails == held["fails"]
    return item.verdict != event.text or (event.text == "fail" and same_count)
