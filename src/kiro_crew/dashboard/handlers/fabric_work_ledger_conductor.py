"""The conductor writes the runtime fabric adds to ``work_ledger_conductor``.

The batch dispatch (``POST /api/work-ledger/dispatch``, whose items are one write:
:mod:`kiro_crew.dashboard.handlers.work_batch_create_fabric`) and the restart pass's
starts (:mod:`kiro_crew.dashboard.work_dispatch_batch`), the record route's
``action=settle`` (:func:`record_settle`, the one write of ``accept_eval settle=true``),
and the two steps a local close or bind takes on top of main's: dropping the worker's
``work_grant_mcp`` grants and noting the bound worker as quiet. Loaded only with the
runtime fabric on: ``work_ledger_conductor`` reads the switch and imports this module in
its on branch. It reads the conductor's names through the ``work_ledger`` facade at call
time, as ``work_dispatch_batch`` does, so a patch through the facade reaches them.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import weakref
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from aiohttp import web

from kiro_crew import conductor_patrol, session_ledger
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log.work_entries_fabric import on_work_recorded_together
from kiro_crew.dashboard import (
    board_notes_fabric,
    session_managers,
    wake_lineage,
    worker_closes_fabric,
)
from kiro_crew.dashboard.background_tasks import wake_mark_is_clean
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.outside_text import sender_is_outside
from kiro_crew.dashboard.session_control_parts.caller_access import caller_slot_key
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.ledger_writes_fabric import JudgedBar
from kiro_crew.mcp_work_eval import JUDGED_REPORT_FIELD
from kiro_crew.validation import ValidationError

#: The store, read through the facade: only the two phase-2 seams import it.
work_ledger = routes.work_ledger
WorkLedgerError = routes.WorkLedgerError

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")

#: One act on a worker's chat at a time: a bind, a settle's close or an item's seed. Weak
#: values, so an idle worker keeps nothing.
_WORKER_ACTS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


@contextlib.asynccontextmanager
async def worker_act(worker: object) -> AsyncIterator[None]:
    """Hold *worker*'s chat for one act, so no bind lands between a read of its binding
    and the act. The outermost lock: ``HANDOFF_LOCK``, the slot's and the board's are
    taken inside it, never around it.
    """
    lock = _WORKER_ACTS.setdefault(session_ledger.ledger_key(str(worker or "")), asyncio.Lock())
    async with lock:
        yield


@contextlib.asynccontextmanager
async def bind_guard(
    worker: object, inner: contextlib.AbstractAsyncContextManager[Any]
) -> AsyncIterator[None]:
    """A bind's locks: *worker*'s :func:`worker_act`, then *inner* (``HANDOFF_LOCK``)."""
    async with worker_act(worker), inner:
        yield


def _serves(key: str, item_id: str, worker: str) -> bool:
    """Whether *worker*'s binding names *item_id* on *key*'s board. BLOCKING, strict: an
    unreadable binding raises. Asked inside :func:`worker_act`, right before the act."""
    lk = session_ledger.ledger_key
    bound = work_ledger.read_binding(lk(worker), strict=True)
    return bound is not None and bound == (lk(key), item_id)


async def close_unused(state: DashboardState, key: str, worker: str) -> None:
    """Close *worker*, the session a start opened and did not bind, while it serves no
    item: one the conductor bound meanwhile is that item's. Raises as ``close_target``,
    and when its binding cannot be read."""
    from kiro_crew.dashboard import session_control as sc

    async with worker_act(worker):
        lk = session_ledger.ledger_key
        if await asyncio.to_thread(work_ledger.read_binding, lk(worker), strict=True) is None:
            await sc.close_target(state, caller_session_key=key, target=worker)


async def tell_unsent(
    state: DashboardState, key: str, item_id: str, worker: str, text: str, record: Any
) -> bool:
    """File a seed's failure through *record* (``record_setup_failure``) while *worker*
    still serves *item_id*, since *record* reports on whatever item it serves. Whether
    nothing is left to tell."""
    async with worker_act(worker):
        try:
            if not await asyncio.to_thread(_serves, key, item_id, worker):
                return True
        except (WorkLedgerError, OSError):
            return False
        return bool(await record(state, worker, text))


async def send_seed(
    state: DashboardState,
    key: str,
    item_id: str,
    worker: str,
    message: str,
    fence: bool | None,
    *,
    again: bool = False,
    outside_text: bool | None = None,
) -> bool:
    """Send *item_id*'s seed to *worker* while it still serves that open item.

    ``False``, with nothing sent, once the item closed or the worker took another one:
    the seed would tell it to do work its ``work_brief`` does not name. *again*: a seed
    sent after a restart, which a worker that has had a message since does not need.
    *outside_text* is the dispatching turn's answer (``work_dispatch_batch.OUTSIDE_FIELD``);
    without one the conductor's chat as it is now answers.
    """
    from kiro_crew.dashboard import dispatch_handover_fabric
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard import work_dispatch_batch as batch

    async with worker_act(worker):
        item = await asyncio.to_thread(
            work_ledger.read_work_item, session_ledger.ledger_key(key), item_id, strict=True
        )
        if item is None or item.is_terminal:
            return False
        if not await asyncio.to_thread(_serves, key, item_id, worker):
            return False
        if again and not batch._unseeded_slot(state, session_ledger.ledger_key(worker)):
            return False
        answer = await sc.send_to_target(
            state,
            caller_session_key=key,
            target=worker,
            message=message,
            caller_fenced=fence,
            outside_text=outside_text,
            sender_clean=batch.SENDER_CLEAN.get(),
        )
        dispatch_handover_fabric.note_seeded(state, key, item_id, worker, answer)
    return True


async def drop_item_grants(state: DashboardState, action: str, item: Any) -> None:
    """Drop the grants of *item*'s local worker on a ``close`` or ``bind``.

    A grant never outlives its item (``work_grant_mcp``): dropped at its close, and
    again when a new item binds, which covers every other end. A remote item's key
    names a peer's slot, never a local worker's record.
    """
    if (
        action in ("close", "bind")
        and item is not None
        and item.worker_session_key
        and not item.worker_instance_id
    ):
        from kiro_crew.dashboard.handlers.work_grant_mcp import drop_grants

        await drop_grants(state, item.worker_session_key)


def note_bind(state: DashboardState, action: str, worker_slot: str, remote: bool) -> None:
    """Note a local ``bind``'s worker as quiet, a ``release``'s as not (``quiet_workers``)."""
    if action in ("bind", "release") and worker_slot and not remote:
        from kiro_crew.dashboard import quiet_workers

        note = quiet_workers.note_bound if action == "bind" else quiet_workers.note_released
        note(state, worker_slot)


#: The audit name of a settle's writes: the record route's own.
_SETTLE = "work_ledger_record"

#: How long a write of many waits for a crew log that takes nothing: a single write's bound.
LOG_WAIT_SECS = 5.0

#: The stamps an entry carries beside the fields its action sets (``WORK_CONDUCTOR_FIELDS``).
_ENTRY_STAMPS = {
    "create": ("created_at", "wake_ref"),
    "verdict": ("pending_since", "pending_wake_at"),
    "close": ("closed_at", "wake_ref"),
}


@dataclass
class WriteRow:
    """One item's part in a write of many: what it asks for, and what became of it."""

    item_id: str
    #: The writes it asks for, in order: a create, or a verdict and for a pass the close.
    asked: list[tuple[str, dict[str, Any]]]
    #: Each of them the store took, with the store's result, and the crew-log entry it owes.
    wrote: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    entries: list[dict[str, Any]] = field(default_factory=list)
    #: Whether the log took those entries.
    landed: bool = False
    #: Its item's files as they were before the first, for the undo.
    snapshot: dict[str, bytes | None] = field(default_factory=dict)
    #: Whether a write of it broke off, so what it left is taken back.
    broken: bool = False
    #: The answer to a write that did not land, and its HTTP status.
    refused: dict[str, str] | None = None
    status: int = 200

    @property
    def action(self) -> str:
        """The write it is at: the first one the store has not taken."""
        return self.asked[min(len(self.wrote), len(self.asked) - 1)][0]

    @property
    def unrecorded(self) -> bool:
        """Whether the store may hold a write of it that the log does not."""
        return not self.landed and (self.broken or bool(self.wrote))

    def took(self, key: str, result: dict[str, Any]) -> None:
        """The store took the write it is at, with *result*."""
        action = self.action
        self.wrote.append((action, result))
        self.entries.append(_row_entry(key, action, result))

    def record(self, unit: str, patience: float) -> float:
        """Append what it wrote to the log of *unit*, and wait up to *patience* seconds for
        that. BLOCKING. Called right behind its store writes and before the next row's, so a
        gateway killed in the middle of many rows leaves one item ahead of the log, as it
        does for a write sent alone.

        Returns how long the next row may wait: a log that takes nothing is waited for once,
        not once a row, and one that takes a row has the whole time again for the next.
        """
        if self.broken or not self.wrote:
            return patience
        began = time.monotonic()
        self.landed = on_work_recorded_together(unit, self.entries, timeout=patience)
        if self.landed:
            return LOG_WAIT_SECS
        return max(0.0, patience - (time.monotonic() - began))

    def refuse(self, resp: web.Response) -> None:
        """*resp* is the answer to the write it is at, and the row ends there."""
        why = json.loads(resp.text or "{}")
        self.status = resp.status
        self.refused = {
            "item_id": self.item_id,
            "action": self.action,
            "code": str(why.get("code") or ""),
            "error": str(why.get("error") or resp.status)[:600],
        }

    def closed(self) -> Any:
        """Its item, once this write closed it, else ``None``."""
        return next((res["item"] for action, res in self.wrote if action == "close"), None)


@contextlib.contextmanager
def answering(key: str, operation: str, row: WriteRow) -> Iterator[None]:
    """Run *row*'s writes in the store: what stops them is its own answer, and no other's."""
    try:
        yield
    except WorkLedgerError as exc:
        routes._audit(key, operation, "denied", resources=row.action, error=exc.code)
        row.refuse(routes._refuse_store_error(exc))
    except OSError:
        logger.warning("work ledger write failed for %s", key, exc_info=True)
        row.refuse(routes._refuse_503("ledger_write_failed", "ledger write failed; try again"))
    except Exception:  # noqa: BLE001 - its own fault: the other rows' entries are still owed
        logger.exception("work ledger: a write of %s failed", row.item_id or key)
        row.broken = True
        row.refuse(routes._refuse_503("ledger_write_failed", "ledger write failed; try again"))


def _ruling(row: dict[str, Any]) -> WriteRow:
    """*row* of a settle as its writes, checked as the record route checks one before its lock."""
    fields = {k: v for k, v in row.items() if k != JUDGED_REPORT_FIELD}
    ruling = WriteRow(str(row.get("item_id") or ""), [("verdict", fields)])
    try:
        cleaned = routes.validate_tool_args(
            routes._drop_nulls({**fields, "action": "verdict"}), routes.WORK_LEDGER_RECORD_SCHEMA
        )
        cleaned = crew_log_emit.safe_work_fields(cleaned)
    except ValidationError as exc:
        ruling.refuse(routes._refuse_400(routes._validation_code(exc), str(exc)))
        return ruling
    except crew_log_emit.WorkFieldError as exc:
        ruling.refuse(routes._refuse_400(work_ledger.CODE_INVALID_VALUE, str(exc)))
        return ruling
    if cleaned.get("acceptance") and row.get(JUDGED_REPORT_FIELD):
        cleaned["acceptance"] = JudgedBar(cleaned["acceptance"], str(row[JUDGED_REPORT_FIELD]))
    ruling.asked = [("verdict", cleaned)]
    if cleaned.get("verdict") == "pass":
        bar = cleaned.get("acceptance")
        close = {"item_id": ruling.item_id, "state": "accepted", "acceptance": bar}
        ruling.asked.append(("close", close))
    return ruling


def _refuse_unfit(key: str, item_id: str) -> web.Response | None:
    """The refusal of an item the crew log never held whole and cannot hold in one line.

    Asked before its first write, as for a write sent alone: an append is refused whole,
    so one such entry would take every other row's with it.
    """
    item, header = routes._current_item_and_board(key, item_id)
    if item is None or item.recorded_at:
        return None
    probe, invalid = routes._entry_probe_with_baseline(
        key,
        item,
        header,
        actor="conductor",
        by=key,
        action="verdict",
        item_id=item_id,
        generation=routes._WIDEST_HEX_ID,
        verdict="refused",
        fails=routes._WIDEST_COUNTER,
        event="refused",
        event_kind="verdict",
        event_id=routes._WIDEST_HEX_ID,
        event_ts=routes._WIDEST_STAMP,
        pending_since=routes._WIDEST_STAMP,
        pending_wake_at=routes._WIDEST_STAMP,
    )
    if probe is None or crew_log_emit.work_entry_fits(probe):
        return invalid
    return routes._refuse_item_too_large(key, _SETTLE, item_id)


def _row_entry(key: str, action: str, result: dict[str, Any]) -> dict[str, Any]:
    """The crew-log entry of one store write: field for field the one
    ``_record_conductor_write`` appends for that write sent alone."""
    item, header, event = result["item"], result["conductor"], result["event"]
    sets = (*routes.WORK_CONDUCTOR_FIELDS[action], *_ENTRY_STAMPS[action])
    return routes._entry_with_baseline(
        key,
        # A create is its item's first entry, and a close rides in its verdict's append,
        # whose entry carries the baseline.
        item if action == "verdict" else None,
        header,
        actor="conductor",
        by=key,
        action=action,
        item_id=item.item_id,
        generation=header.generation or None,
        depth=header.depth,
        parent_item=header.parent_item,
        event=event.text,
        event_kind=event.kind,
        event_id=event.id or None,
        event_ts=event.ts or None,
        **{name: getattr(item, name) for name in sets},
    )


def _note_closes(key: str, rulings: list[WriteRow]) -> None:
    """Note the items a settle is to close, whose workers' chats close after it. BLOCKING."""
    passes = [r.item_id for r in rulings if r.refused is None and len(r.asked) > 1]
    try:
        board_notes_fabric.add(key, passes)
    except OSError:  # they close all the same, unless the gateway stops first
        logger.warning("work ledger: %s's closes were not noted", key, exc_info=True)


def _settle_store(key: str, unit: str, rulings: list[WriteRow], patience: float) -> float | None:
    """The rows of a settle that are still to write: each in the store and then in the log of
    *unit*. BLOCKING, under the board's lock. A row ends at its first refusal, and the other
    rows go on.

    ``None`` once it is through. It stops behind a row the log did not take, which is taken
    back before the next one is written, and returns how long the next may wait for the log.
    """
    for ruling in rulings:
        if ruling.refused or ruling.landed:
            continue
        with answering(key, _SETTLE, ruling):
            unfit = _refuse_unfit(key, ruling.item_id)
            if unfit is not None:
                ruling.refuse(unfit)
                continue
            ruling.snapshot = work_ledger.snapshot_for_write(key, item_id=ruling.item_id)
            for action, fields in ruling.asked:
                ruling.took(key, routes._write(key, action, fields))
        with answering(key, _SETTLE, ruling):
            patience = ruling.record(unit, patience)
        if ruling.unrecorded:
            return patience
    return None


async def _take_back(key: str, operation: str, rows: list[WriteRow]) -> None:
    """Undo each of *rows* that broke off or that the log did not take, and answer it so."""
    for row in rows:
        if not row.unrecorded:
            continue
        made = row.item_id if row.asked[0][0] == "create" else None
        undone = await routes._refuse_unrecorded(
            key, operation, row.item_id, key, row.snapshot, created=made
        )
        row.wrote.clear()
        row.broken = False
        row.refuse(undone)


def _rows_landed(key: str, operation: str, rows: list[WriteRow]) -> None:
    """What each recorded write of *rows* owes the store and the audit. BLOCKING."""
    for row in rows:
        for action, result in row.wrote:
            item = result["item"]
            if action != "close" and not item.recorded_at:  # a close's verdict marked it
                routes._mark_recorded(key, item.item_id)
            if action == "close" and item.worker_session_key:  # a closed item reads no flag
                work_ledger.forget_undelivered_for_item(item.worker_session_key, key, item.item_id)
            routes._audit(key, operation, "ok", resources=f"{action} {item.item_id}")


async def finish_rows(
    state: DashboardState, key: str, unit: str, operation: str, rows: list[WriteRow]
) -> None:
    """What each write of *rows* owes once the log of *unit* took it, and the undo of the rest.

    Under the same hold of the board's lock as those writes. A row that broke off or that the
    log did not take is taken back and answers so; every other one stands.
    """
    await _take_back(key, operation, rows)
    await asyncio.to_thread(_rows_landed, key, operation, rows)
    for row in rows:
        for action, result in row.wrote:
            item, header = result["item"], result["conductor"]
            await drop_item_grants(state, action, item)
            routes._count_recorded(action, item, header)
            await routes.trace_work.recorded(
                unit,
                key,
                action,
                actor="conductor",
                item=item,
                header=header,
                event_id=result["event"].id,
                root_kind=lambda: routes.trace_binding.root_kind(state, key),
            )
            if action == "close":
                await routes._count_crew_mode_run(state, key, item)


async def _settle_under_board(
    state: DashboardState, key: str, unit: str, rulings: list[WriteRow], close_workers: bool
) -> web.Response:
    """:func:`record_settle` under the board's lock: the writes, what they owe, the reply."""
    refusal = await routes._refuse_if_dirty(key, key, _SETTLE)
    if refusal is None:
        _record, refusal = await routes._own_ledger(key, _SETTLE)
    if refusal is not None:
        return refusal
    if close_workers:  # before this settle's own names are in that file
        await worker_closes_fabric.take_over(state, key)
    # A patrol's turn is for the wake of the items still open. Asked before these close, as
    # the answer holds for what the same turn creates later.
    await wake_lineage.turn_wake(state, routes._worker_slot(state, key), key)
    if close_workers:  # before the first write, so a stop from here on loses no chat's close
        await asyncio.to_thread(_note_closes, key, rulings)
    patience: float | None = LOG_WAIT_SECS
    while patience is not None:
        patience = await asyncio.to_thread(_settle_store, key, unit, rulings, patience)
        await _take_back(key, _SETTLE, rulings)
    await finish_rows(state, key, unit, _SETTLE, rulings)
    payload: dict[str, Any] = {
        "ok": True,
        "action": "settle",
        "refused": [ruling.refused for ruling in rulings if ruling.refused],
    }
    if close_workers:
        closed = [item for ruling in rulings if (item := ruling.closed()) is not None]
        closing, stay = await worker_closes_fabric.hand_over(state, key, closed)
        payload["worker_closing"] = closing
        if stay:
            payload["worker_open"] = stay
    return web.json_response(payload)


async def record_settle(request: web.Request, key: str, body: dict[str, Any]) -> web.Response:
    """The record route's ``action=settle``: what an ``accept_eval settle=true`` found.

    One row of ``items`` is one verdict: ``item_id``, ``verdict``, a fail's ``fails``, the
    ``acceptance`` it was measured against and the ``judged_report`` it was measured for
    (:func:`~kiro_crew.ledger_writes_fabric.report_identity`). A ``pass`` also closes its
    item ``accepted``. The rows are written under one hold of the board's lock, each into
    the store and the crew log before the next, and each stands alone: ``refused`` names
    every write that did not land, such as one whose item changed since its check, and no
    other row pays for it. With ``close_workers`` the chats of the closed items' workers go
    to :mod:`~kiro_crew.dashboard.worker_closes_fabric`: ``worker_closing`` counts them, and
    ``worker_open`` names those of them that stay open because a person is talking there.
    """
    if routes._code_channel_caller(request):
        return routes._refuse_403("code_channel", "settle is not available in a code channel")
    rows = body.get("items")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        return routes._refuse_400(
            work_ledger.CODE_INVALID_VALUE, "settle needs a list of items", "items"
        )
    named = [row["item_id"] for row in rows if isinstance(row.get("item_id"), str)]
    if len(set(named)) < len(named):  # an undo would put its first verdict back
        return routes._refuse_400(
            work_ledger.CODE_INVALID_VALUE, "settle names an item twice", "item_id"
        )
    state: DashboardState = request.app["state"]
    unit, refusal = routes._acting_unit(state, key, _SETTLE, "settle")
    if refusal is not None:
        return refusal
    assert unit is not None
    rulings = await asyncio.to_thread(lambda: [_ruling(row) for row in rows])
    async with routes._board_lock(key):
        resp = await routes._drain_before_cancelling(
            _settle_under_board(state, key, unit, rulings, body.get("close_workers") is True)
        )
    closed = [item for ruling in rulings if (item := ruling.closed()) is not None]
    remote = [item.item_id for item in closed if item.worker_instance_id]
    # At once: each waits seconds for a Crew that does not answer, and the caller for them all.
    await asyncio.gather(*(routes._close_remote_item(state, key, i, request) for i in remote))
    return resp


async def _batch_record(
    state: DashboardState,
    key: str,
    body: dict[str, Any],
    *,
    attested_caller: str = "",
) -> tuple[int, dict[str, Any]]:
    """One bind or decide as *key*, the record route's own checks and commit.

    For the batch dispatch (``work_dispatch_batch``), which writes as the conductor
    from the gateway and has no request of its own: the schema, the crew-log field
    screen, the acting unit and the dirty-cache refusal, then
    :func:`~kiro_crew.dashboard.handlers.work_ledger_conductor._record_conductor_write`. A bind also passes the bind checks the route
    applies under ``HANDOFF_LOCK``, the ownership one included: a handoff may have moved
    the right to bind the session since the batch opened it. The batch's creates are one
    write of their own (``work_batch_create_fabric``).
    """
    try:
        cleaned = routes.validate_tool_args(
            routes._drop_nulls(body), routes.WORK_LEDGER_RECORD_SCHEMA
        )
        cleaned = crew_log_emit.safe_work_fields(cleaned)
    except (ValidationError, crew_log_emit.WorkFieldError) as exc:
        return 400, {"error": str(exc), "code": work_ledger.CODE_INVALID_VALUE}
    action = str(cleaned.get("action") or "")
    operation = "work_dispatch_batch"
    # The board's own unit when the conductor's session is not loaded (a restart's start pass).
    unit, urefusal = await asyncio.to_thread(
        routes._acting_unit, state, key, operation, action, key
    )
    refusal: web.Response | None = urefusal
    if refusal is None:
        refusal = await routes._refuse_if_dirty(key, key, operation)

    async def no_ask() -> web.Response | None:  # under the board lock: a decide clears an ask
        item_id = str(cleaned.get("item_id"))
        here = lambda: work_ledger.item_path(key, item_id).exists()  # noqa: E731
        with contextlib.suppress(OSError):  # strict; a present file read as None is torn
            item = await asyncio.to_thread(work_ledger.read_work_item, key, item_id, strict=True)
            if item is not None and item.ask:
                return routes._refuse_409("item_asked", "it has an open ask")
            if item is not None or not await asyncio.to_thread(here):  # absent: unknown_item
                return None
        return routes._refuse_503("item_unreadable", "its item could not be read; not decided")

    if refusal is None:
        assert unit is not None
        guard: contextlib.AbstractAsyncContextManager[Any] = (
            bind_guard(cleaned.get("worker_session_key"), session_managers.HANDOFF_LOCK)
            if action == "bind"
            else contextlib.nullcontext()
        )
        if action == "bind":
            await asyncio.to_thread(session_managers.load)
        async with guard:
            if action == "bind":
                worker = cleaned.get("worker_session_key")
                asked: Any = SimpleNamespace(app={"state": state})  # what the check reads of it
                refusal = routes._refuse_unowned_worker(asked, key, worker)
                if refusal is None:
                    refusal = await routes._refuse_granted_bind_too_deep(state, key, worker)
                if refusal is None:
                    refusal = await routes._refuse_dispatched_worker(key, worker)
            if refusal is None:
                refusal = await routes._record_conductor_write(
                    state,
                    key,
                    unit,
                    action,
                    cleaned,
                    operation=operation,
                    attested_caller=attested_caller if action == "bind" else "",
                    before_write=no_ask if action == "decide" else None,
                )
    payload = json.loads(refusal.text) if refusal.text else {}
    return refusal.status, payload


def _batch_writers(state: DashboardState, key: str, attested_caller: str = "") -> tuple[Any, Any]:
    """``(write, bind)`` for a batch's starts: *key*'s own record writes and bind checks.

    *attested_caller* is the dispatch request's :func:`conductor_patrol.attested_caller_slot`,
    passed to a bind as the one-item route passes it; a restart's start pass has none.
    """

    from kiro_crew.dashboard import work_dispatch_batch as batch

    async def _write(action: str, fields: dict[str, Any]) -> str:
        body = {"action": action, **fields}
        try:
            status, payload = await _batch_record(state, key, body, attested_caller=attested_caller)
        except Exception as exc:  # noqa: BLE001 - a failing board must not end the caller's loop
            status, payload = 0, {"error": batch._say(exc)}
        if status == 200:
            if action == "bind":  # a bound item needs no kept reason
                batch.STARTS.forget(key, str(fields.get("item_id")))
            return ""
        if action == "decide":  # the board has no reason: keep it for retry_unbound's reply
            batch.STARTS.failed.setdefault(key, {})[str(fields.get("item_id"))] = str(
                fields.get("decision")
            )
        return str(payload.get("error") or status)

    async def _bind(item_id: str, worker: str) -> str:
        from kiro_crew.dashboard.handlers.work_report_turns_fabric import start_turn

        async with start_turn(key):
            return await _write("bind", {"item_id": item_id, "worker_session_key": worker})

    return _write, _bind


async def retry_unbound_as(
    state: DashboardState,
    key: str,
    fence: bool | None,
    label: str,
    *,
    refused: str = "",
    max_starts: int | None = None,
    dry_run: bool = False,
    attested_caller: str = "",
    outside_text: bool = False,
    unreadable: list[str] | None = None,
    lender: "weakref.ref[Any] | None" = None,
    sender_clean: bool = False,
) -> tuple[int, int]:
    """Queue a start for every unstarted item of *key*'s stored batches, audited as *label*.

    Unstarted: open, never bound (no worker now, no retired binding), in a stored
    batch, no start queued. The one rule for the route's ``retry_unbound`` and the
    start pass after a restart (``work_dispatch_batch.restart_unstarted``).
    ``(items queued, queued before)``.

    Each seed goes with its own dispatching turn's ``outside_text``, and with
    *outside_text* (the turn asking for this retry) as outside text whatever that was.
    The workers follow *lender*'s YOLO (``work_dispatch_batch.yolo_lender``), except those
    whose seed is outside text; so with *sender_clean*, whether the asking chat was clean
    (``work_dispatch_batch.SENDER_CLEAN``). *unreadable* gets the id of each stored batch whose file
    cannot be read.
    """
    from kiro_crew.dashboard import work_dispatch_batch as batch

    write, bind = _batch_writers(state, key, attested_caller)
    board = await asyncio.to_thread(work_ledger.conductor_dir, key)  # resolves paths: a stat
    # Under the board's lock: a close whose record is still on its way may be undone, and a
    # batch whose items are all closed is removed by the second read. A dirty board refuses
    # every bind, so a start there would only open and close a session.
    async with routes._board_lock(key):
        if await asyncio.to_thread(work_ledger.cache_dirty, key):
            return 0, len(batch.queued_item_ids(key))
        items = await asyncio.to_thread(work_ledger.list_work_items, key)
        closed = frozenset(item.item_id for item in items if item.is_terminal)
        batch.unfinished(key, closed=closed)  # a closed item's goes
        stored = await asyncio.to_thread(batch.stored_specs, board, closed, unreadable)
    # A damaged record stops the restart pass, whose bound it is, not a retry asked for.
    starts = await asyncio.to_thread(batch.start_counts, board, damaged_ok=not max_starts)
    made = batch.last_made(starts)
    # Read after the last await and added before the next, so two choosers running
    # together never both queue one item.
    queued = batch.queued_item_ids(key)
    retry = [
        item.item_id
        for item in items
        if not item.is_terminal
        and not item.worker_session_key
        and not item.retired_bindings
        and item.item_id in stored
        and item.item_id not in queued
        # Reported on: a worker had it and its chat was deleted since. Only a conductor
        # that asks has the work done again.
        and not (max_starts and item.last_report_at)
    ]
    # The restart pass's bound on starts; the route's own retry has none.
    spent = {i for i in retry if max_starts and starts.get(i, 0) >= max_starts}
    retry = [i for i in retry if i not in spent]
    said = batch.spent_decision(max_starts or 0)
    unsaid = [i.item_id for i in items if i.item_id in spent and i.decision != said and not i.ask]
    if dry_run:  # what a call would do: starts, and decides still owed
        return len(retry) + len(unsaid), len(queued)
    for item_id in unsaid:  # starts nothing, so it is owed whatever the gate answers
        why = await write("decide", {"item_id": item_id, "decision": said})
        if why:
            logger.warning("batch dispatch: the decide on item %r was refused: %r", item_id, why)
    if refused:  # counted and audited as a denied call, nothing queued; each item says so
        note = batch.unstarted_decision(refused)
        held = {i.item_id for i in items if i.decision == note or i.ask}  # a decide clears an ask
        for item_id in (i for i in retry if i not in held):
            await write("decide", {"item_id": item_id, "decision": note})
        routes._audit(
            key, "work_dispatch_batch", "denied", resources=f"{label} {len(retry)}", error=refused
        )
        return len(retry), len(queued)
    by_session: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    sessions: dict[str, dict[str, Any]] = {}
    for item_id in retry:
        stored_session, stored_spec = stored[item_id]
        if outside_text:
            stored_session = {**stored_session, batch.OUTSIDE_FIELD: True}
        tag = json.dumps(stored_session, sort_keys=True)
        sessions[tag] = stored_session
        if item_id in made:  # else the one a one-item dispatch is stored with
            stored_spec = {**stored_spec, batch.MADE_FIELD: made[item_id]}
        by_session.setdefault(tag, []).append((item_id, stored_spec))
    batch.STARTS.add(key, retry)
    for tag, queue in by_session.items():
        ours = not sessions[tag].get(batch.OUTSIDE_FIELD)
        batch.spawn(
            batch.start_items(
                state, key, sessions[tag], queue, fence=fence, write=write, bind=bind
            ),
            sender_clean=sender_clean and ours,
            lender=lender if ours else None,
        )
    routes._audit(key, "work_dispatch_batch", "ok", resources=f"{label} {len(retry)}")
    return len(retry), len(queued)


def batch_item_unstarted(key: str, item_id: str, *, strict: bool = False) -> bool:
    """Whether *item_id* on *key*'s board is open with no worker: one item read. BLOCKING."""
    item = work_ledger.read_work_item(session_ledger.ledger_key(key), item_id, strict=strict)
    return (
        item is not None
        and not item.is_terminal
        and not item.worker_session_key
        and not item.retired_bindings
    )


def _landed(key: str, item_id: str) -> bool | None:
    """Whether a create of *item_id* landed; ``None`` when it cannot be read. BLOCKING."""
    try:
        return batch_item_unstarted(key, item_id, strict=True)
    except (WorkLedgerError, OSError):
        return None


def batch_note_start(key: str, item_id: str) -> bool:
    """Record a start of *item_id* on *key*'s board before it is made; whether it was. BLOCKING."""
    from kiro_crew.dashboard import work_dispatch_batch as batch

    try:
        batch.note_start(work_ledger.conductor_dir(session_ledger.ledger_key(key)), item_id)
    except (WorkLedgerError, OSError):
        return False
    return True


def batch_note_made(key: str, item_id: str, worker: str) -> None:
    """Record the session a start of *item_id* opened, before its bind. BLOCKING; a
    record that fails costs only a second session after a restart."""
    from kiro_crew.dashboard import work_dispatch_batch as batch

    try:
        batch.note_made(work_ledger.conductor_dir(session_ledger.ledger_key(key)), item_id, worker)
    except (WorkLedgerError, OSError):
        logger.warning("batch dispatch: the session of item %r was not recorded", item_id)


def serves_none(worker: str) -> bool:
    """Whether *worker* is bound to no item; an unreadable binding is a no. BLOCKING."""
    try:
        return work_ledger.read_binding(session_ledger.ledger_key(worker), strict=True) is None
    except (WorkLedgerError, OSError, ValueError):
        return False


def batch_board_ready(key: str) -> bool:
    """Whether *key* has a board holding stored batches. BLOCKING."""
    from kiro_crew.dashboard import work_dispatch_batch as batch

    try:
        if work_ledger.read_conductor(key) is None:
            return False
        return (work_ledger.conductor_dir(key) / batch.BATCH_DIR).is_dir()
    except (WorkLedgerError, OSError):
        return False


async def api_work_dispatch_batch(request: web.Request) -> web.Response:
    """POST /api/work-ledger/dispatch — ``work_dispatch`` with ``items``.

    Stores the batch template, creates every item now as one write (as marked dispatch
    creates: never opens a ledger), queues the session starts in the gateway
    (:mod:`kiro_crew.dashboard.work_dispatch_batch`) and answers at once with the
    counts and only the items that were not created. ``retry_unbound=true`` instead
    queues a start for every open item of a stored batch that has no worker and no
    queued start (a start that failed, or a queue a restart dropped).
    """
    from kiro_crew.budget_report import forecast_reply
    from kiro_crew.dashboard import work_dispatch_batch as batch
    from kiro_crew.dashboard import yolo_lineage
    from kiro_crew.dashboard.card_send import card_turn_queue_refusal
    from kiro_crew.dashboard.handlers import work_batch_create_fabric as creates
    from kiro_crew.dashboard.handlers._shared import member_request_scope

    # Read before any await: whose ask these chats are (``yolo_lineage``).
    caller = request.headers.get("X-Session-Key", "")
    asked = yolo_lineage.ask(request.app.get("state"), caller)
    key, refusal = await routes._caller_key(request, "work_dispatch_batch")
    if refusal is None:
        # A batch creates and seeds sessions, so whom main refuses those routes (a card's
        # turn, a remote credential's, the session of an app's grant) is refused here too.
        refusal = card_turn_queue_refusal(request, caller, "dispatch")
    if refusal is not None:
        return refusal
    assert key is not None
    body, bad = await routes._json_object(request)
    if bad is not None:
        return bad
    assert body is not None
    state: DashboardState = request.app["state"]
    if routes._code_channel_caller(request):
        return routes._refuse_403(
            "code_channel", "a code channel's conductor dispatches one item per call"
        )
    # Asked while the dispatching turn runs: its seeds are sent after it may have ended.
    outside = sender_is_outside(state, caller)
    try:
        clean = wake_mark_is_clean(state, caller_slot_key(state, caller))
    except Exception:  # noqa: BLE001 - unreadable: the seeds mark the chats they reach
        clean = False
    try:
        header = await asyncio.to_thread(work_ledger.read_conductor, key, strict=True)
    except OSError:
        routes._audit(key, "work_dispatch_batch", "denied", error="ledger_unreadable")
        return routes._refuse_503(
            "ledger_unreadable",
            "This session's work ledger could not be read right now; retry. Nothing was created.",
        )
    if header is None:
        return routes._refuse_409(
            work_ledger.CODE_NO_LEDGER,
            "work_dispatch never opens a work ledger; record your goal first "
            "(work_ledger_record action=goal)",
        )
    # Main's reader of the caller's scope, under the history key it authenticated.
    scope = await member_request_scope(request)
    fence, denied = await asyncio.to_thread(batch.scope_fence, caller, state, scope)
    if denied:
        routes._audit(caller, "work_dispatch_batch", "denied", error=denied)
        refuse = routes._refuse_409 if denied.endswith("_unavailable") else routes._refuse_403
        return refuse(denied, "this session's memory scope may not open sessions")

    attested = await conductor_patrol.attested_caller_slot(request, state)
    _write, _bind = _batch_writers(state, key, attested)
    if body.get("retry_unbound") is True:
        dirty = await routes._refuse_if_dirty(key, key, "work_dispatch_batch")
        if dirty is not None:
            return dirty
        # Read before this call queues them, which drops them; current items only.
        items = await asyncio.to_thread(work_ledger.list_work_items, key)
        kept = batch.unfinished(key, {i.item_id for i in items if not i.is_terminal})
        unreadable: list[str] = []
        retried, queued_before = await retry_unbound_as(
            state,
            key,
            fence,
            "retry",
            attested_caller=attested,
            outside_text=outside,
            unreadable=unreadable,
            lender=batch.yolo_lender(state, asked, caller),
            sender_clean=clean,
        )
        if unreadable:
            kept["unreadable_batches"] = unreadable
        return web.json_response({"retried": retried, "queued_before": queued_before} | kept)

    try:
        template, specs = batch.plan(body)
    except batch.BatchError as exc:
        return routes._refuse_400(exc.code, str(exc))
    template[batch.OUTSIDE_FIELD] = outside
    # The one-item create's guidance check, once for the batch's one agent: a refusal
    # creates nothing, and every item records the same guidance.
    guided: dict[str, Any] = {}
    extra = {"worker_agent": template["agent"], "worker_agent_kind": template.get("agent_kind")}
    if "guidance" in body:
        extra["guidance"] = body["guidance"]
    grefusal = await routes._dispatch_guidance(request, key, extra, guided)
    if grefusal is not None:
        return grefusal
    # Main's one-item check of a dispatch, asked before anything is stored or created.
    await routes.session_control.load_code_channel_lineage()
    lineage = routes._is_code_channel_worker(state, caller)
    lrefusal = routes._refuse_code_channel_worker(key, lineage, "dispatch")
    if lrefusal is not None:
        return lrefusal
    specs = await asyncio.to_thread(batch.redacted, specs)  # before the first write of them
    made = await creates.create_items(state, key, template, specs, guided.get("guidance"))
    created = made.created
    if created:
        session = {k: template[k] for k in batch.STORED_FIELDS if k in template}
        batch.STARTS.add(key, list(created))
        batch.spawn(
            batch.start_items(
                state, key, session, list(created.items()), fence=fence, write=_write, bind=_bind
            ),
            clean,
            batch.yolo_lender(state, asked, caller),
        )
    routes._audit(
        key,
        "work_dispatch_batch",
        "ok" if created else "denied",
        resources=f"{len(created)} created, {len(made.not_created)} not",
    )
    ids = list(created)
    return web.json_response(
        {
            **forecast_reply(body, len(created)),  # only when asked (``forecast_n``)
            "batch_id": made.batch_id,
            "created": len(created),
            "first_item_id": ids[0] if ids else None,
            "last_item_id": ids[-1] if ids else None,
            "starting": len(created),
            "not_created": made.not_created[:50],
            "not_created_total": len(made.not_created),
            # Neither: such an item may exist, and its seed is kept for ``retry_unbound``.
            **(
                {"not_known": made.not_known[:50], "not_known_total": len(made.not_known)}
                if made.not_known
                else {}
            ),
        }
    )
