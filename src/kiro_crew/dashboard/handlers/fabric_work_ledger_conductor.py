"""The conductor writes the runtime fabric adds to ``work_ledger_conductor``.

The batch dispatch (``POST /api/work-ledger/dispatch``) and the restart pass's
starts (:mod:`kiro_crew.dashboard.work_dispatch_batch`), the ``close_worker`` mark
``accept_eval settle=true close_workers=true`` sets on a close, and the two steps a
local close or bind takes on top of main's: dropping the worker's ``work_grant_mcp``
grants and noting the bound worker as quiet. Loaded only with the runtime fabric
on: ``work_ledger_conductor`` reads the switch and imports this module in its on
branch. It reads the conductor's names through the ``work_ledger`` facade at call
time, as ``work_dispatch_batch`` does, so a patch through the facade reaches them.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import weakref
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from aiohttp import web

from kiro_crew import conductor_patrol, session_ledger, work_bar_path
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import session_managers
from kiro_crew.dashboard.background_tasks import wake_mark_is_clean
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.outside_text import sender_is_outside
from kiro_crew.dashboard.session_control_parts.caller_access import caller_slot_key
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.ledger_writes_fabric import PRESET_ITEM_ID
from kiro_crew.mcp_work_eval import JUDGED_REPORT_FIELD
from kiro_crew.validation import ValidationError

#: The store, read through the facade: only the two phase-2 seams import it.
work_ledger = routes.work_ledger
WorkLedgerError = routes.WorkLedgerError

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")

#: The body field ``accept_eval settle=true close_workers=true`` marks a close with.
CLOSE_WORKER_FIELD = "close_worker"


def pop_settle_marks(body: dict[str, Any]) -> tuple[dict[str, Any], bool, str]:
    """*body* without a settle's two marks, whether ``close_worker`` asked for a close,
    and the :func:`~kiro_crew.ledger_writes_fabric.report_identity` of the report the
    write was judged for (``""``: none).

    Kept off the schema (the ``work_ledger_record`` tool's input). Once a marked close
    lands, the item's worker chat is closed too; the store refuses a write once the item
    holds another report than the judged one.
    """
    close_worker = body.get(CLOSE_WORKER_FIELD) is True
    judged = body.get(JUDGED_REPORT_FIELD)
    marks = (CLOSE_WORKER_FIELD, JUDGED_REPORT_FIELD)
    rest = {k: v for k, v in body.items() if k not in marks}
    return rest, close_worker, judged if isinstance(judged, str) else ""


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


async def _batch_record(
    state: DashboardState,
    key: str,
    body: dict[str, Any],
    *,
    dispatch: bool = False,
    attested_caller: str = "",
    guidance: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """One conductor write as *key*, the record route's own checks and commit.

    For the batch dispatch (``work_dispatch_batch``), which writes as the conductor
    from the gateway and has no request of its own: the schema, the crew-log field
    screen, a dispatched create's report file (``work_bar_path``), the acting unit and the dirty-cache refusal, then
    :func:`~kiro_crew.dashboard.handlers.work_ledger_conductor._record_conductor_write`. A bind also passes the bind checks the route
    applies under ``HANDOFF_LOCK``, the ownership one included: a handoff may have moved
    the right to bind the session since the batch opened it. A create
    records *guidance*, the record :func:`~kiro_crew.dashboard.handlers.work_ledger_conductor._dispatch_guidance` judged, as the route's does.
    """
    try:
        cleaned = routes.validate_tool_args(
            routes._drop_nulls(body), routes.WORK_LEDGER_RECORD_SCHEMA
        )
        cleaned = crew_log_emit.safe_work_fields(cleaned)
    except (ValidationError, crew_log_emit.WorkFieldError) as exc:
        return 400, {"error": str(exc), "code": work_ledger.CODE_INVALID_VALUE}
    if dispatch and cleaned.get("action") == "create":
        scratch = await asyncio.to_thread(work_bar_path.scratch_refusal, cleaned.get("acceptance"))
        if scratch:
            return 400, {"error": scratch, "code": work_bar_path.CODE_BAR_IN_SCRATCH}
    if guidance:
        cleaned["guidance"] = guidance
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
                    dispatch=dispatch,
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


def _mint_ids(key: str, board: Path, count: int) -> tuple[str, list[str]]:
    """A batch id and *count* item ids, distinct and none in use on *key*'s board. BLOCKING.

    An id is 32 random bits. A create refused for a taken id would read as landed
    (:func:`_landed` finds the other item), so a taken one is never handed out.
    """
    from kiro_crew.dashboard import work_dispatch_batch as batch

    while True:
        batch_id = work_ledger.mint_item_id().replace("it_", "b_")
        if not (board / batch.BATCH_DIR / f"{batch_id}.json").exists():
            break
    ids: dict[str, None] = {}
    while len(ids) < count:
        item_id = work_ledger.mint_item_id()
        if not work_ledger.item_path(key, item_id).exists():
            ids[item_id] = None
    return batch_id, list(ids)


async def api_work_dispatch_batch(request: web.Request) -> web.Response:
    """POST /api/work-ledger/dispatch — ``work_dispatch`` with ``items``.

    Creates every item now (as marked dispatch creates: never opens a ledger), stores
    the batch template, queues the session starts in the gateway
    (:mod:`kiro_crew.dashboard.work_dispatch_batch`) and answers at once with the
    counts and only the items that were not created. ``retry_unbound=true`` instead
    queues a start for every open item of a stored batch that has no worker and no
    queued start (a start that failed, or a queue a restart dropped).
    """
    from kiro_crew.budget_report import forecast_reply
    from kiro_crew.dashboard import work_dispatch_batch as batch
    from kiro_crew.dashboard import yolo_lineage
    from kiro_crew.dashboard.card_send import card_turn_queue_refusal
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
    created: dict[str, dict[str, Any]] = {}
    unknown: dict[str, dict[str, Any]] = {}
    not_known: list[dict[str, Any]] = []
    not_created: list[dict[str, Any]] = []
    # Each spec is stored under an id minted here BEFORE its item is created with that id,
    # so an item never exists without its spec; a spec whose create never ran names no
    # item, and retry_unbound starts only items, so it is never dispatched.
    specs = await asyncio.to_thread(batch.redacted, specs)  # before the first write of them
    planned_at = [i for i, p in enumerate(specs) if not isinstance(p, str)]
    board = await asyncio.to_thread(work_ledger.conductor_dir, key)  # an lstat: off the loop
    batch_id, ids = await asyncio.to_thread(_mint_ids, key, board, len(planned_at))
    minted = dict(zip(planned_at, ids))
    if minted:
        planned_specs = {minted[i]: specs[i] for i in minted}
        await asyncio.to_thread(batch.store_specs, board, batch_id, template, planned_specs)
    for index, planned in enumerate(specs):
        if isinstance(planned, str):
            not_created.append({"index": index, "code": "invalid_value", "error": planned})
            continue
        spec: dict[str, Any] = planned
        preset = PRESET_ITEM_ID.set(minted[index])
        try:
            status, payload = await _batch_record(
                state,
                key,
                {"action": "create", "title": spec["title"], "acceptance": spec["acceptance"]},
                dispatch=True,
                guidance=guided.get("guidance"),
            )
        except Exception as exc:  # noqa: BLE001 - named in the reply; what landed is read below
            status, payload = 500, {"error": batch._say(exc)}
        finally:
            PRESET_ITEM_ID.reset(preset)
        item_id = str((payload.get("item") or {}).get("item_id") or "") if status == 200 else ""
        # A 4xx is the store's own refusal: nothing landed, and an item found under the
        # id is another batch's. Only an answer that does not say is read back.
        landed: bool | None = bool(item_id)
        if not item_id and status >= 500:
            landed = await asyncio.to_thread(_landed, key, minted[index])
        if landed is None:  # not known: its spec stays stored, as when nothing was read
            unknown[minted[index]] = spec
            why = f"{payload.get('error') or status}; its create could not be read"[:300]
            not_known.append({"index": index, "item_id": minted[index], "error": why})
            continue
        if not landed:
            not_created.append(
                {
                    "index": index,
                    "code": str(payload.get("code") or status),
                    "error": str(payload.get("error") or "the reply named no item")[:600],
                }
            )
            continue
        item_id = item_id or minted[index]  # answered as refused, but the create landed
        created[item_id] = spec
    if len(created) < len(minted):  # the stored file keeps only the items that exist
        try:
            await asyncio.to_thread(batch.store_specs, board, batch_id, template, created | unknown)
        except OSError:  # the untrimmed plan holds no item that does not exist: harmless
            logger.warning("batch dispatch: the stored plan was not trimmed", exc_info=True)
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
        resources=f"{len(created)} created, {len(not_created)} not",
    )
    ids = list(created)
    return web.json_response(
        {
            **forecast_reply(body, len(created)),  # only when asked (``forecast_n``)
            "batch_id": batch_id,
            "created": len(created),
            "first_item_id": ids[0] if ids else None,
            "last_item_id": ids[-1] if ids else None,
            "starting": len(created),
            "not_created": not_created[:50],
            "not_created_total": len(not_created),
            # Neither: such an item may exist, and its seed is kept for ``retry_unbound``.
            **({"not_known": not_known[:50], "not_known_total": len(not_known)} if unknown else {}),
        }
    )


async def _close_worker_chat(
    state: DashboardState, key: str, item_id: str, resp: web.Response
) -> web.Response:
    """Close the worker chat of *item_id*, which this write just closed.

    The same archival ``session_close`` performs, as the conductor (``close_target``
    checks the conductor may close it: it opened it). A local worker only; a remote
    item's slot is :func:`~kiro_crew.dashboard.handlers.work_ledger_conductor._close_remote_item`'s. The outcome rides on the reply as
    ``worker_closed`` (``true``, or the refusal's code); a refusal leaves the item
    closed and the chat open, which the conductor's ``session_close`` can still do.
    A worker bound to another item since the close landed is that item's: it stays open
    (``worker_rebound``).
    """
    from kiro_crew.dashboard import session_control as sc

    try:
        payload = json.loads(resp.body) if isinstance(resp.body, bytes | str) else None
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return resp
    item = payload.get("item") or {}
    worker = str(item.get("worker_session_key") or "")
    if not worker or item.get("worker_instance_id"):
        return resp
    outcome: Any = True
    try:
        async with worker_act(worker):
            if not await asyncio.to_thread(_serves, key, item_id, worker):
                raise sc.SessionControlError("bound to another item now", code="worker_rebound")
            await sc.close_target(state, caller_session_key=key, target=worker)
    except sc.SessionControlError as exc:
        outcome = exc.code or "refused"
    except Exception:  # noqa: BLE001 - the item is closed; the chat close is best effort
        logger.exception("work ledger: closing %s's worker chat failed", item_id)
        outcome = "close_failed"
    routes._audit(
        key,
        "work_ledger_record.close_worker",
        "ok" if outcome is True else "failure",
        resources=item_id,
        error="" if outcome is True else str(outcome),
    )
    payload["worker_closed"] = outcome
    return web.json_response(payload)
