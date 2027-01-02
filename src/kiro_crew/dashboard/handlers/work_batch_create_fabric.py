"""The items of one batch dispatch, created as one write. Runtime fabric only.

``POST /api/work-ledger/dispatch``
(:func:`~kiro_crew.dashboard.handlers.fabric_work_ledger_conductor.api_work_dispatch_batch`)
creates its items here: first every check that needs no lock, then one hold of the board's
lock in which the machine's memory is looked at once, each item is written to the store and
all of them go to the crew log in one append. Each item still has an answer of its own.

A gateway killed in the middle leaves a batch that its next start finishes, item by item.
Before the first item is written, a note beside the batch's stored plan
(``dispatch/<batch>.creating``) holds what the plan does not: each item's title and
acceptance, under the id it gets. The note goes once every item is answered, so one that is
still there names a batch cut short, and :func:`resume` creates the items the board lacks
under the same ids. An item it finds is left as it is, and recorded where the log does not
hold it yet. A batch the conductor dispatches before that ends the one cut short
(:func:`_end_others`).
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from aiohttp import web

from kiro_crew import limits_off, work_bar_path
from kiro_crew.atomic_write import atomic_write, fsync_dir
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import board_notes_fabric, wake_lineage
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers import work_unrecorded_fabric
from kiro_crew.dashboard.handlers.fabric_work_ledger_conductor import (
    WriteRow,
    _landed,
    answering,
    record_rows,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.ledger_writes_fabric import ledger_items_lifted
from kiro_crew.validation import ValidationError

work_ledger = routes.work_ledger
WorkLedgerError = routes.WorkLedgerError

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")

#: The audit name of a batch's writes.
OPERATION = "work_dispatch_batch"

#: The note of a batch whose items are being created, beside its plan (``<batch>.json``).
NOTE_SUFFIX = ".creating"


@dataclass
class Made:
    """What became of one batch's specs."""

    batch_id: str
    #: The spec of each item on the board by the item's id, in the specs' order.
    created: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: ``index``, ``code`` and ``error`` of each spec that is no item.
    not_created: list[dict[str, Any]] = field(default_factory=list)
    #: ``index``, ``item_id`` and ``error`` of each that may be one: its item was not readable.
    not_known: list[dict[str, Any]] = field(default_factory=list)


async def create_items(
    state: DashboardState,
    key: str,
    template: dict[str, Any],
    specs: list[dict[str, Any] | str],
    guidance: dict[str, str] | None,
) -> Made:
    """Create one item on *key*'s board for each of *specs*, as one write.

    *specs* are :func:`~kiro_crew.dashboard.work_dispatch_batch.plan`'s, redacted; *guidance*
    is the record every item carries. The batch's plan is stored before its first item, so no
    item is ever without its seed, and names only items that exist (or may) afterwards.
    """
    board = await asyncio.to_thread(work_ledger.conductor_dir, key)  # an lstat: off the loop
    made = Made(await asyncio.to_thread(_mint_batch_id, board))
    rows = await asyncio.to_thread(lambda: [_row(key, spec) for spec in specs])
    asked = [(row, spec) for row, spec in zip(rows, specs) if row.refused is None]
    if asked:
        async with routes._board_lock(key):
            await routes._drain_before_cancelling(
                _create_under_board(state, key, board, made.batch_id, template, asked, guidance)
            )
    # A 4xx is the store's own refusal: nothing landed. An answer that does not say is read back.
    landed = await asyncio.to_thread(
        lambda: {r.item_id: _landed(key, r.item_id) for r in rows if r.item_id and r.status >= 500}
    )
    unknown: dict[str, Any] = {}
    for index, (row, spec) in enumerate(zip(rows, specs)):
        why = row.refused or {}
        if isinstance(spec, dict) and (row.wrote or landed.get(row.item_id)):
            made.created[row.item_id] = spec
        elif landed.get(row.item_id, False) is None:  # its spec stays stored, as it may exist
            unknown[row.item_id] = spec
            error = f"{why.get('error')}; its create could not be read"[:300]
            made.not_known.append({"index": index, "item_id": row.item_id, "error": error})
        else:
            made.not_created.append(
                {"index": index, "code": why.get("code"), "error": why.get("error")}
            )
    if any(row.item_id for row in rows) and len(made.created) < len(asked):
        kept = made.created | unknown
        try:
            await asyncio.to_thread(batch.store_specs, board, made.batch_id, template, kept)
        except OSError:  # the untrimmed plan holds no item that does not exist: harmless
            logger.warning("batch dispatch: the stored plan was not trimmed", exc_info=True)
    return made


def _mint_batch_id(board: Path) -> str:
    """An id no stored batch under *board* has. BLOCKING."""
    while True:
        batch_id = work_ledger.mint_item_id().replace("it_", "b_")
        if not (board / batch.BATCH_DIR / f"{batch_id}.json").exists():
            return batch_id


def _mint(key: str, count: int) -> list[str]:
    """*count* item ids in use by no item on *key*'s board. BLOCKING, under the conductor's
    file lock. Sorted, as the board lists the items made in one second."""
    items = work_ledger.items_dir(key)
    ids: set[str] = set()
    while len(ids) < count:
        item_id = work_ledger.mint_item_id()
        if not (items / f"{item_id}.json").exists():
            ids.add(item_id)
    return sorted(ids)


def _row(key: str, spec: dict[str, Any] | str) -> WriteRow:
    """*spec* as one create, held to what the record route holds one to before it takes the
    board's lock. BLOCKING."""
    row = WriteRow("", [("create", {})])
    if isinstance(spec, str):  # its own rendering error
        row.refuse(routes._refuse_400(work_ledger.CODE_INVALID_VALUE, spec))
        return row
    with answering(key, OPERATION, row):
        asked = {"action": "create", "title": spec["title"], "acceptance": spec["acceptance"]}
        try:
            fields = routes.validate_tool_args(
                routes._drop_nulls(asked), routes.WORK_LEDGER_RECORD_SCHEMA
            )
            fields = crew_log_emit.safe_work_fields(fields)
        except (ValidationError, crew_log_emit.WorkFieldError) as exc:
            row.refuse(routes._refuse_400(work_ledger.CODE_INVALID_VALUE, str(exc)))
            return row
        scratch = work_bar_path.scratch_refusal(fields.get("acceptance"))
        if scratch:
            row.refuse(routes._refuse_400(work_bar_path.CODE_BAR_IN_SCRATCH, scratch))
            return row
        title = work_ledger._require_text(fields.get("title"), work_ledger.MAX_TITLE_CHARS, "title")
        acceptance = work_ledger._require_acceptance(fields.get("acceptance"))
        row.asked = [("create", {"title": title, "acceptance": acceptance})]
        unfit = _refuse_unfit(key, title, acceptance)
        if unfit is not None:
            row.refuse(unfit)
    return row


def _refuse_unfit(key: str, title: str, acceptance: Any) -> web.Response | None:
    """The refusal of a create whose entry, at its widest, is over one crew-log line: the
    record route's own bound, asked before anything is written."""
    stamp, count, hex_id = routes._WIDEST_STAMP, routes._WIDEST_COUNTER, routes._WIDEST_HEX_ID
    probe, invalid = routes._entry_probe_with_baseline(
        key,
        None,
        None,
        actor="conductor",
        by=key,
        action="create",
        item_id=routes._WIDEST_ITEM_ID,
        generation=hex_id,
        round=count,
        depth=routes.WORK_MAX_DEPTH_MAX,
        parent_item=routes._WIDEST_ITEM_ID,
        title=title,
        acceptance=acceptance,
        state="abandoned",
        fails=count,
        wake_ref="0" * routes.WORK_MAX_WAKE_REF_CHARS,
        event=routes._WIDEST_EVENT_TEXT,
        event_kind="decision",
        event_id=hex_id,
        event_ts=stamp,
        created_at=stamp,
        closed_at=stamp,
        decided_at=stamp,
        pending_since=stamp,
        pending_wake_at=stamp,
    )
    if probe is None or crew_log_emit.work_entry_fits(probe):
        return invalid
    routes._audit(key, OPERATION, "denied", resources="create", error="work_entry_too_large")
    return routes._refuse_400(
        "work_entry_too_large",
        "the action's crew-log record does not fit one log line; shorten it",
    )


async def _create_under_board(
    state: DashboardState,
    key: str,
    board: Path,
    batch_id: str,
    template: dict[str, Any],
    asked: list[tuple[WriteRow, Any]],
    guidance: dict[str, str] | None,
) -> None:
    """:func:`create_items` under the board's lock: the plan, the note, the items, the log."""
    note = board / batch.BATCH_DIR / f"{batch_id}{NOTE_SUFFIX}"
    rows = [row for row, _spec in asked]
    held: dict[str, Any] = {}
    others: list[bool] = []
    wake_ref = await wake_lineage.turn_wake(state, routes._worker_slot(state, key), key)

    def begin(live: Any) -> dict[str, Any]:
        others.append(_end_others(key, board, live))
        for row, item_id in zip(rows, _mint(key, len(rows))):
            row.item_id = item_id
        # The plan first: a note without one would create items that have no seed.
        batch.store_specs(board, batch_id, template, {row.item_id: spec for row, spec in asked})
        held.update(
            created_before=live.created_total,
            guidance=guidance,
            wake_ref=wake_ref,
            items={row.item_id: row.asked[0][1] for row in rows},
        )
        atomic_write(note, json.dumps(held), fsync=True, mode=0o600, restrict_to_owner=True)
        fsync_dir(note.parent)
        return held

    try:
        await _write(state, key, rows, begin)
    except Exception as exc:  # noqa: BLE001 - named in the reply, which reads back what landed
        logger.exception("batch dispatch: creating the items of %s failed", batch_id)
        failed = routes._refuse_503("ledger_write_failed", batch._say(exc))
        for row in rows:
            if not row.wrote and row.refused is None:
                row.refuse(failed)
    await asyncio.to_thread(_end, key, note, held, rows)
    if any(others):
        await work_unrecorded_fabric.finish_settle(state, key)


async def resume(state: DashboardState) -> None:
    """At gateway start: create what a batch the stop cut short still lacks, for each
    conductor whose chat is open here.

    Among the first steps of the workers' start pass (``worker_recovery.resume_after_start``),
    as a conductor that reads half a batch may dispatch the rest a second time. The items are
    then started as every unstarted one is (``work_dispatch_batch.restart_unstarted``). One try a
    batch: an item that is refused now, such as with the machine's memory critically short,
    is answered as the route would have, and a notice in its conductor's chat says so.
    """
    slots = board_notes_fabric.open_boards(state)
    for key, notes in (await asyncio.to_thread(_cut_short, slots)).items():
        refused: list[WriteRow] = []
        try:
            for note in notes:
                # A batch is made under one hold of this lock: a note read here is of none
                # that runs.
                async with routes._board_lock(key):
                    refused += await routes._drain_before_cancelling(
                        _finish_under_board(state, key, note)
                    )
        except Exception:  # noqa: BLE001 - one board's fault must not end the others'
            logger.warning("batch dispatch: %s's batch was not finished", key, exc_info=True)
        if refused:
            count, why = len(refused), str((refused[0].refused or {}).get("error"))
            await batch._tell_unstarted(state, slots[key], count, why, notice(count, why))


def notice(count: int, why: str) -> str:
    """The notice in the conductor's chat for the *count* items :func:`resume` could not
    create: no item of theirs is on the board to say so."""
    items = "1 work item" if count == 1 else f"{count} work items"
    return (
        f"Kiro Crew restarted while this chat was dispatching work and did not create {items} "
        f"of it: {why}. Ask this chat to dispatch them again."
    )


async def _finish_under_board(state: DashboardState, key: str, note: Path) -> list[WriteRow]:
    """Create the items *note*'s batch still lacks; the rows that were refused."""
    read = await asyncio.to_thread(_read_note, key, note)
    if read is None:
        return []
    held, rows = read
    # First, as they were made first. They are named on their own: the batch's note goes,
    # whether or not the log takes them now.
    await asyncio.to_thread(_name_there, key, held, rows)
    await work_unrecorded_fabric.finish_settle(state, key)

    def begin(_live: Any) -> dict[str, Any]:
        # Read again under the file lock: a second gateway on this store may have made them.
        rows[:] = [row for row in rows if _absent(key, row.item_id)]
        return held

    if rows:
        await _write(state, key, rows, begin)
    await asyncio.to_thread(_end, key, note, held, rows)
    return [row for row in rows if not row.wrote]


def _cut_short(keys: Iterable[str]) -> dict[str, list[Path]]:
    """The notes on the board of each of *keys* that has any. BLOCKING."""
    found: dict[str, list[Path]] = {}
    for key in keys:
        try:
            notes = _notes(work_ledger.conductor_dir(key))
        except (WorkLedgerError, OSError):  # no board of its own, or not readable now
            continue
        if notes:
            found[key] = notes
    return found


def _notes(board: Path) -> list[Path]:
    """The notes of the batches on *board* that are not answered. BLOCKING."""
    return sorted((board / batch.BATCH_DIR).glob(f"*{NOTE_SUFFIX}"))


def _absent(key: str, item_id: str) -> bool:
    """Whether *key*'s board holds no readable *item_id*: none, or one a power cut tore.
    BLOCKING. An I/O fault raises, so an item is never written over because of one."""
    return work_ledger.read_work_item(key, item_id, strict=True) is None


def _read_note(key: str, note: Path) -> tuple[dict[str, Any], list[WriteRow]] | None:
    """*note*, and a row for each of its items the board lacks. BLOCKING. ``None`` when the
    note or an item cannot be read now: nothing is created, and the note stays."""
    try:
        raw = json.loads(note.read_text(encoding="utf-8"))
        items = {str(item_id): dict(fields) for item_id, fields in raw["items"].items()}
        held = {name: raw[name] for name in ("guidance", "wake_ref")}
        rows = [WriteRow(i, [("create", fields)]) for i, fields in items.items() if _absent(key, i)]
        return {**held, "created_before": int(raw["created_before"]), "items": items}, rows
    except FileNotFoundError:  # its batch was answered since the folder was listed
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, WorkLedgerError):
        logger.warning("batch dispatch: %s could not be read", note, exc_info=True)
        return None


async def _write(
    state: DashboardState,
    key: str,
    rows: list[WriteRow],
    begin: Callable[[Any], dict[str, Any]],
) -> None:
    """*rows* as one write, under the board's lock: into the store, then into the log."""
    first = rows[0]
    # The board's own unit when the conductor's session is not loaded (a restart's start pass).
    unit, refusal = await asyncio.to_thread(
        routes._acting_unit, state, key, OPERATION, "create", key
    )
    if refusal is None:
        refusal = await routes._refuse_if_dirty(key, key, OPERATION)
    if refusal is None:
        refusal = await routes._refuse_dispatch_without_ledger(key)
    if refusal is not None:
        first.refuse(refusal)
        _refuse_rest(key, rows, first)
        return
    assert unit is not None
    await asyncio.to_thread(_store, key, rows, begin)
    await record_rows(state, key, unit, OPERATION, rows)


def _refuse_rest(key: str, rows: list[WriteRow], why: WriteRow) -> None:
    """Answer every row that has no answer as *why* was: it would meet the same refusal.
    Each is a denied create of its own in the audit, as one sent alone is."""
    assert why.refused is not None
    for row in rows:
        if row.wrote or row.refused is not None:
            continue
        row.status, row.refused = why.status, {**why.refused, "item_id": row.item_id}
        if why.status < 500:
            code = why.refused["code"]
            routes._audit(key, OPERATION, "denied", resources="create", error=code)


def _store(key: str, rows: list[WriteRow], begin: Callable[[Any], dict[str, Any]]) -> None:
    """*rows*' items in the store, under one hold of the conductor's file lock. BLOCKING.

    The checks and the files are those of ``work_ledger_writes._create_item``, with the
    machine's memory looked at, the board counted and the header written once for the
    batch. *begin* runs between the first two and the writes, given the live header: it
    returns the batch's note, which is then on disk. The header counts the batch before its
    items are there, as for one create. A cap the batch itself reaches refuses the items
    after it.
    """
    why = rows[0]
    with answering(key, OPERATION, why), work_ledger._existing_conductor_lock(key):
        live = work_ledger._header_under_lock(key, "no item can be created in it")
        if not work_ledger.may_conduct(live.depth):
            raise WorkLedgerError(
                f"conductor is at depth {live.depth} and {work_ledger.depth_cap_hint()}; it may "
                "not dispatch further work",
                code=work_ledger.CODE_DEPTH_EXCEEDED,
                field="depth",
            )
        live = work_ledger._admit_create_locked(key)
        work_ledger._refuse_if_host_critical()
        held = begin(live)
        if not _counted(live, held):
            live.created_total += len(held["items"])
            _write_header(key, live)
        now = work_ledger._now_iso()
        # As ``_admit_create_locked`` asks it, whose own count would list the board per item.
        lifted = ledger_items_lifted()
        cap = limits_off.unless_unshared(
            None,
            work_ledger.max_items_per_conductor(),
            work_ledger.UNSHARED_MAX_ITEMS_PER_CONDUCTOR,
        )
        open_items = sum(not item.is_terminal for item in work_ledger.list_work_items(key))
        wake_ref = held["wake_ref"] or work_ledger.read_binding_wake(key) or None
        for row in list(rows):
            admitted = False
            with answering(key, OPERATION, row):
                work_ledger._admit_create_on(key, live, lifted, cap, open_items)
                admitted = True
                item = work_ledger.WorkItem(
                    item_id=row.item_id,
                    state="open",
                    round=live.round,
                    created_at=now,
                    guidance=work_ledger.coerce_guidance(held["guidance"]),
                    wake_ref=wake_ref,
                    **row.asked[0][1],
                )
                with work_ledger.item_lock(key, item.item_id):
                    # One cut between its two files left the first: it starts over.
                    work_ledger.item_events_path(key, item.item_id).unlink(missing_ok=True)
                    event = work_ledger._commit_item_locked(key, item, "create", item.title)
                row.took(key, {"conductor": live, "item": item, "event": event})
                open_items += 1
            if not admitted:
                why = row
                break
    if why.refused is not None:
        _refuse_rest(key, rows, why)


def _counted(live: Any, held: dict[str, Any]) -> bool:
    """Whether header *live* counts the items of note *held*: a stop may have come first."""
    return live.created_total >= held["created_before"] + len(held["items"])


def _write_header(key: str, live: Any) -> None:
    path = work_ledger.conductor_dir(key) / work_ledger._CONDUCTOR_FILE
    work_ledger._write_record(path, live.to_stored_dict())


def _name_there(key: str, held: dict[str, Any], rows: list[WriteRow]) -> bool:
    """Name the items of note *held* the board holds, *rows* being those it lacks, as ones
    the log may lack; whether there are any. BLOCKING. In the order they were made."""
    there = sorted(held["items"].keys() - {row.item_id for row in rows})
    board_notes_fabric.add(key, board_notes_fabric.SETTLES, there)
    return bool(there)


def _end_others(key: str, board: Path, live: Any) -> bool:
    """End every batch a stop cut short that no start pass has finished. BLOCKING. Whether
    any item of theirs is there, which the log may lack.

    The conductor makes this call from its board as it is: what such a batch lacks it sends
    again itself, if at all, so creating it later as well would have the work done twice.
    The items that are none come off the count of header *live*, which the caller writes.
    """
    there = False
    for note in _notes(board):
        read = _read_note(key, note)
        if read is not None:
            held, rows = read
            if _counted(live, held):
                live.created_total -= len(rows)
            there |= _name_there(key, held, rows)
            _drop(note)
    return there


def _end(key: str, note: Path, held: dict[str, Any], rows: list[WriteRow]) -> None:
    """*note*'s batch is answered: take its items that are none out of the header's count,
    and remove the note. BLOCKING."""
    missing = sum(not row.wrote for row in rows)
    if held and missing:
        try:
            with work_ledger._existing_conductor_lock(key):
                live = work_ledger._header_under_lock(key, "its count of creates stays high")
                if _counted(live, held):
                    live.created_total -= missing
                    _write_header(key, live)
        except (WorkLedgerError, OSError):  # counted high, the safe side
            logger.warning("batch dispatch: %s's create count stays high", key, exc_info=True)
    _drop(note)


def _drop(note: Path) -> None:
    """Remove *note*. BLOCKING. Synced, so a refused item is not created after a power cut."""
    try:
        note.unlink()
        fsync_dir(note.parent)
    except FileNotFoundError:  # refused before it was written
        pass
    except OSError:
        logger.warning("batch dispatch: %s was not removed", note, exc_info=True)
