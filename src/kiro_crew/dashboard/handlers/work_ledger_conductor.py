"""The conductor's writes: ``POST /api/work-ledger/record`` and ``/rebuild``.

The one probe, commit and record path every conductor action takes, the counter a
committed write is owed, the ownership check a ``bind`` must pass, the patrol a bind
arms, the rebuild from the crew log, and whether a session holds a ledger at all. The
other checks a bind or dispatch passes are in ``work_ledger_bind_checks``; the ledger
a write opens and its store call are in ``work_ledger_store_route``.

Served through :mod:`kiro_crew.dashboard.handlers.work_ledger`, which callers and tests
import and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import weakref
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from aiohttp import web

from kiro_crew import conductor_patrol, session_ledger, work_ledger
from kiro_crew.constants import env_file_display
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log.errors import CrewLogError
from kiro_crew.dashboard import (
    ready_worker,
    session_control,
    session_control_replay,
    session_managers,
    trace_binding,
)
from kiro_crew.dashboard.handlers.work_ledger_bind_checks import (
    _is_code_channel_worker,
    _refuse_code_channel_worker,
    _refuse_dispatch_without_ledger,
    _refuse_dispatched_worker,
    _refuse_granted_bind_too_deep,
    _worker_slot,
)
from kiro_crew.dashboard.handlers.work_ledger_caller import (
    _caller_key,
    _code_channel_caller,
    _own_ledger,
    _readmit_caller,
    _refuse_non_internal,
)
from kiro_crew.dashboard.handlers.work_ledger_read import _MAX_EVENT_TAIL, _published_payload
from kiro_crew.dashboard.handlers.work_ledger_recording import (
    _WIDEST_COUNTER,
    _WIDEST_EVENT_TEXT,
    _WIDEST_HEX_ID,
    _WIDEST_ITEM_ID,
    _WIDEST_STAMP,
    _acting_unit,
    _baseline_overflows,
    _board_header,
    _board_lock,
    _conductor_unit,
    _crew_store,
    _current_item_and_board,
    _drain_before_cancelling,
    _entry_probe_with_baseline,
    _entry_with_baseline,
    _mark_goal_recorded,
    _mark_recorded,
    _refuse_if_dirty,
    _refuse_item_too_large,
    _refuse_unrecorded,
)
from kiro_crew.dashboard.handlers.work_ledger_refusals import (
    _audit,
    _drop_nulls,
    _json_object,
    _refuse_400,
    _refuse_403,
    _refuse_404,
    _refuse_409,
    _refuse_503,
    _refuse_store_error,
    _validation_code,
)
from kiro_crew.dashboard.handlers.work_ledger_store_route import _bootstrap, _write
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.metrics import work as work_metrics
from kiro_crew.tracing import work as trace_work
from kiro_crew.validation import WORK_LEDGER_RECORD_SCHEMA, ValidationError, validate_tool_args
from kiro_crew.work_ledger import WorkLedgerError
from kiro_crew.work_vocab import (
    WORK_CONDUCTOR_FIELDS,
    WORK_MAX_ARTIFACT_VALUE_CHARS,
    WORK_MAX_DEPTH_MAX,
    WORK_MAX_RETIRE_REASON_CHARS,
)

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")


#: The actions ``work_ledger_record`` accepts. A SUPERSET of the store's
#: :data:`work_ledger.CONDUCTOR_ACTIONS`: ``accept`` promotes a worker's claimed
#: ``pr`` into the item's ``acceptance`` and is served by
#: :func:`work_ledger.apply_acceptance_update`, which is deliberately not a
#: seventh member of that frozenset (see its docstring). ``ask`` records what an
#: item needs from the person (:func:`work_ledger.apply_ask_record`). ``retire``
#: moves a crew-bound item off its crew (:func:`_record_conductor_retire`).
RECORD_ACTIONS: frozenset[str] = work_ledger.CONDUCTOR_ACTIONS | {"accept", "ask", "retire"}


def _count_recorded(action: str, item: Any, header: Any) -> None:
    """The ``kirocrew.work.*`` counter one committed conductor write is owed.

    Four of the six actions carry a number worth counting; ``decide`` and
    ``verdict`` carry none of their own -- a decision's text and a verdict's
    ruling are already visible in the close they lead to, and an item's fail
    count is read off the close rather than off each verdict that raised it.

    Every value comes from the COMMITTED record the caller holds, never from the
    request, so a field the store defaulted or clamped is counted as the store
    holds it. ``goal`` counts only the write that OPENED the board: the committed
    header's ``goal_version`` is 1 on exactly that write and higher on every
    reword, round bump, cap raise and ``new_goal`` after it.
    """
    depth = getattr(header, "depth", None)
    if action == "goal":
        if getattr(header, "goal_version", 0) == 1:
            work_metrics.record_goal_created(depth)
    elif action == "create":
        work_metrics.record_item_created(depth)
    elif action == "close":
        work_metrics.record_item_closed(
            getattr(item, "state", None),
            getattr(item, "fails", None),
            getattr(item, "created_at", None),
            getattr(item, "closed_at", None),
        )
    elif action == "bind":
        # ``session`` is the kind the dispatch this bind records always names; see
        # the ``crew_log_emit.on_crew_dispatch`` call below, which builds the
        # target object, and ``metrics/work.py::record_dispatch``.
        work_metrics.record_dispatch("session")


async def _count_crew_mode_run(state: DashboardState, key: str, item: Any) -> None:
    """A Crew Mode chat's run finished: count how it ended and the steers it took.

    Only for a board a Crew Mode root owns (``metrics.crew_mode.board_is_crew_mode``);
    the steer count is the item's own ``steer`` events. Never raises.
    """
    from kiro_crew.metrics import crew_mode as crew_mode_metrics

    if not crew_mode_metrics.board_is_crew_mode(state, key):
        return
    try:
        events = await asyncio.to_thread(work_ledger.read_events, key, item.item_id)
        steers = sum(1 for event in events if getattr(event, "kind", "") == "steer")
    except Exception:
        steers = None
    crew_mode_metrics.record_run_finished(getattr(item, "state", None), steers)


async def _record_conductor_write(
    state: DashboardState,
    key: str,
    unit: str,
    action: str,
    cleaned: dict[str, Any],
    *,
    operation: str,
    before_write: Callable[[], Awaitable[web.Response | None]] | None = None,
    dispatch: bool = False,
    attested_caller: str = "",
    code_channel: bool = False,
    caller_sk: str = "",
) -> web.Response:
    """Probe, commit and record one conductor-owned write on *key*'s board.

    The one commit-and-record path for every conductor action: the record route
    and the ``session_send`` hand-back (:func:`stamp_send_handback`) both write
    through it. *cleaned* is already validated and redacted. *operation* names
    the write in the audit trail. *before_write*, when given, runs under the
    board lock before the snapshot; a response from it stops the write and is
    returned as is. *dispatch* marks a ``work_dispatch`` create: it never opens a
    ledger, so it is judged under the board lock like every write on an existing
    one, and refused ``no_ledger`` when the caller owns none. *attested_caller*
    is ``conductor_patrol.attested_caller_slot`` for the request, passed on to a
    bind's default patrol; callers with no request leave it blank.

    *code_channel* is :func:`_code_channel_caller` of the record route's request
    and *caller_sk* its ``X-Session-Key``: the goal/create bootstrap and the
    published-fields reply read them. The hand-back keeps the defaults, since its
    reply is only a status and never reaches a channel.
    """
    # Refused BEFORE the ledger is even bootstrapped: the widest entry this action
    # can produce,
    # with the store-generated fields at their widest, must fit one log line. The
    # request's acceptance IS the committed one (the store keeps it verbatim).
    probe_item, probe_header = await asyncio.to_thread(
        _current_item_and_board, key, cleaned.get("item_id")
    )
    # ``close`` logs the item's decision whether or not this request set one, so
    # the probe carries the committed value when the request carries none.
    probe_decision = cleaned.get("decision")
    if probe_decision is None and "decision" in WORK_CONDUCTOR_FIELDS.get(action, ()):
        probe_decision = getattr(probe_item, "decision", None)
    probe, invalid = _entry_probe_with_baseline(
        key,
        probe_item if action != "create" else None,
        probe_header,
        actor="conductor",
        by=key,
        action=action,
        item_id=cleaned.get("item_id") or _WIDEST_ITEM_ID,
        generation=_WIDEST_HEX_ID,
        goal=cleaned.get("goal"),
        round=_WIDEST_COUNTER,
        depth=WORK_MAX_DEPTH_MAX,
        parent_item=_WIDEST_ITEM_ID,
        title=cleaned.get("title"),
        acceptance=cleaned.get("acceptance"),
        worker_session_key=cleaned.get("worker_session_key"),
        worker_instance_id=cleaned.get("worker_instance_id"),
        retired_bindings=(_widest_retired_bindings() if action in ("retire", "destroy") else None),
        decision=probe_decision,
        verdict=cleaned.get("verdict"),
        state="abandoned",
        fails=_WIDEST_COUNTER,
        event=_WIDEST_EVENT_TEXT,
        event_kind="decision",
        event_id=_WIDEST_HEX_ID,
        event_ts=_WIDEST_STAMP,
        created_at=_WIDEST_STAMP,
        closed_at=_WIDEST_STAMP,
        decided_at=_WIDEST_STAMP,
        pending_since=_WIDEST_STAMP,
        pending_wake_at=_WIDEST_STAMP,
        # The record this request would commit, at its widest stamp.
        ask=(
            {
                "what": cleaned.get("what") or "",
                "why": cleaned.get("why") or "",
                "options": cleaned.get("options") or [],
                "pick": cleaned.get("pick") or "",
                "pick_why": cleaned.get("pick_why") or "",
                "written_at": _WIDEST_STAMP,
            }
            if action == "ask"
            else None
        ),
    )
    if invalid is not None:
        return invalid
    assert probe is not None
    if not crew_log_emit.work_entry_fits(probe):
        if action != "create" and _baseline_overflows(
            key,
            probe_item,
            probe_header,
            skip=WORK_CONDUCTOR_FIELDS.get(action, ()),
            actor="conductor",
            by=key,
            action=action,
            item_id=cleaned.get("item_id") or _WIDEST_ITEM_ID,
            generation=_WIDEST_HEX_ID,
            round=_WIDEST_COUNTER,
            depth=WORK_MAX_DEPTH_MAX,
            parent_item=_WIDEST_ITEM_ID,
            fails=_WIDEST_COUNTER,
            event=_WIDEST_EVENT_TEXT,
            event_kind="decision",
            event_id=_WIDEST_HEX_ID,
            event_ts=_WIDEST_STAMP,
            created_at=_WIDEST_STAMP,
            closed_at=_WIDEST_STAMP,
            decided_at=_WIDEST_STAMP,
            pending_since=_WIDEST_STAMP,
            pending_wake_at=_WIDEST_STAMP,
        ):
            return _refuse_item_too_large(key, operation, str(cleaned.get("item_id")))
        _audit(key, operation, "denied", resources=action, error="work_entry_too_large")
        return _refuse_400(
            "work_entry_too_large",
            "the action's crew-log record does not fit one log line; shorten it",
        )

    # The goal/create bootstrap asks whether the caller is a code channel's worker
    # from the code-channel store's loaded snapshot; load it off the loop first.
    await session_control.load_code_channel_lineage()

    async def _under_board() -> web.Response:
        # Re-checked under the lock, for the same reason the report route does.
        dirty = await _refuse_if_dirty(key, key, operation)
        if dirty is not None:
            return dirty
        if before_write is not None:
            stop = await before_write()
            if stop is not None:
                return stop
        # What the header held before this write, when it may open a round (tracing).
        before = await trace_work.header_before(key, action)
        # The worker key is folded through ``session_ledger.ledger_key`` before the
        # store writes the binding (see the ``handlers.work_ledger`` note); the snapshot names the
        # same path, or a failed bind's binding would escape the undo.
        raw_worker = cleaned.get("worker_session_key")
        folded_worker = (
            session_ledger.ledger_key(raw_worker)
            if isinstance(raw_worker, str) and raw_worker and not cleaned.get("worker_instance_id")
            else None
        )
        snapshot = await asyncio.to_thread(
            functools.partial(
                work_ledger.snapshot_for_write,
                key,
                item_id=cleaned.get("item_id"),
                worker_session_key=folded_worker,
            )
        )
        if dispatch:
            # A code channel's worker never conducts, so it is refused before any
            # ledger it may hold is let through, as at a goal or create.
            drefusal = _refuse_code_channel_worker(
                key, _is_code_channel_worker(state, caller_sk), "dispatch"
            )
            if drefusal is not None:
                return drefusal
            # Under the lock, so a purge cannot land between this read and the
            # write; the store's own header check refuses one that lands later.
            drefusal = await _refuse_dispatch_without_ledger(key)
            if drefusal is not None:
                return drefusal
        elif action in ("goal", "create"):
            bootstrapped = await _bootstrap(
                key,
                code_channel=code_channel,
                code_channel_worker=_is_code_channel_worker(state, caller_sk),
            )
            if isinstance(bootstrapped, web.Response):
                return bootstrapped
        else:
            _record, lrefusal = await _own_ledger(key, operation)
            if lrefusal is not None:
                return lrefusal

        try:
            result = await asyncio.to_thread(_write, key, action, cleaned)
        except WorkLedgerError as exc:
            _audit(key, operation, "denied", resources=action, error=exc.code)
            return _refuse_store_error(exc)
        except OSError:
            logger.warning("work ledger write failed for %s", key, exc_info=True)
            return _refuse_503("ledger_write_failed", "ledger write failed; try again")

        item = result.get("item")
        header = result.get("conductor")
        event = result.get("event")
        established, header = await _board_header(key, header)
        if not established:
            return await _refuse_unrecorded(
                key,
                operation,
                getattr(item, "item_id", None),
                key,
                snapshot,
                created=getattr(item, "item_id", None) if action == "create" else None,
                worker_session_key=folded_worker,
            )
        holder = item if item is not None else header
        # Each field comes from the COMMITTED record (item or header), never from the
        # request, so the fold rebuilds what the cache holds; each action logs the
        # fields it sets -- the same table the fold applies (`WORK_CONDUCTOR_FIELDS`).
        sets = WORK_CONDUCTOR_FIELDS.get(action, ())
        landed = await asyncio.to_thread(
            crew_log_emit.on_work_recorded,
            unit,
            _entry_with_baseline(
                key,
                item if action != "create" else None,
                header,
                actor="conductor",
                by=key,
                action=action,
                item_id=getattr(item, "item_id", None),
                generation=getattr(header, "generation", None) or None,
                goal=getattr(header, "goal", None) if action == "goal" else None,
                round=(
                    getattr(holder, "round", None) if action == "goal" or "round" in sets else None
                ),
                goal_version=getattr(header, "goal_version", None) if action == "goal" else None,
                # Lineage is board identity, not an action's delta: every conductor
                # entry carries it, so a board whose goal was never recorded, or
                # whose header is lost, still rebuilds at its depth.
                depth=getattr(header, "depth", None),
                parent_item=getattr(header, "parent_item", None),
                title=getattr(item, "title", None) if "title" in sets else None,
                acceptance=getattr(item, "acceptance", None) if "acceptance" in sets else None,
                worker_session_key=(
                    _set_pair_field(action, getattr(item, "worker_session_key", None))
                    if "worker_session_key" in sets
                    else None
                ),
                worker_instance_id=(
                    _set_pair_field(action, getattr(item, "worker_instance_id", None))
                    if "worker_instance_id" in sets
                    else None
                ),
                retired_bindings=(
                    getattr(item, "retired_bindings", None) if "retired_bindings" in sets else None
                ),
                decision=getattr(item, "decision", None) if "decision" in sets else None,
                verdict=getattr(item, "verdict", None) if "verdict" in sets else None,
                state=getattr(item, "state", None) if "state" in sets else None,
                fails=getattr(item, "fails", None) if "fails" in sets else None,
                event=getattr(event, "text", None),
                event_kind=getattr(event, "kind", None),
                event_id=getattr(event, "id", None) or None,
                event_ts=getattr(event, "ts", None) or None,
                created_at=getattr(item, "created_at", None) if action == "create" else None,
                closed_at=getattr(item, "closed_at", None) if action == "close" else None,
                decided_at=getattr(item, "decided_at", None) if action == "decide" else None,
                pending_since=(
                    getattr(item, "pending_since", None) if action == "verdict" else None
                ),
                pending_wake_at=(
                    getattr(item, "pending_wake_at", None) if action == "verdict" else None
                ),
                ask=getattr(item, "ask", None) if "ask" in sets else None,
            ),
        )
        if not landed:
            return await _refuse_unrecorded(
                key,
                operation,
                getattr(item, "item_id", None),
                key,
                snapshot,
                created=getattr(item, "item_id", None) if action == "create" else None,
                worker_session_key=folded_worker,
            )
        if item is not None:
            await asyncio.to_thread(_mark_recorded, key, item.item_id)
        if action == "close" and item is not None and item.worker_session_key:
            # A closed item reads no undelivered flag, so its record is dead. Dropped
            # only now the close is recorded: an unrecorded close is undone above and
            # its item, still open, keeps its flag.
            await asyncio.to_thread(
                work_ledger.forget_undelivered_for_item,
                item.worker_session_key,
                key,
                item.item_id,
            )
        if (
            action in ("close", "bind")
            and item is not None
            and item.worker_session_key
            and not item.worker_instance_id
        ):
            # A grant never outlives its item (``work_grant_mcp``): dropped at its
            # close, and again when a new item binds, which covers every other end.
            # A remote item's key names a peer's slot, never a local worker's record.
            from kiro_crew.dashboard.handlers.work_grant_mcp import drop_grants

            await drop_grants(state, item.worker_session_key)
        if action == "goal":
            await asyncio.to_thread(_mark_goal_recorded, key)
        # Counted here and not a line earlier: every refusal above returns, and a
        # write whose record did not land is undone above, so this point is
        # reached once per write the route reports as successful.
        _count_recorded(action, item, header)
        await trace_work.recorded(
            unit,
            key,
            action,
            actor="conductor",
            item=item,
            header=header,
            event_id=getattr(event, "id", None),
            before=before,
            root_kind=lambda: trace_binding.root_kind(state, key),
        )
        if action == "close" and item is not None:
            await _count_crew_mode_run(state, key, item)
        # A remote bind names a PEER's slot, which no local crew record can resolve.
        remote = bool(getattr(item, "worker_instance_id", None))
        crew_store = _crew_store(key) if action == "bind" and not remote else ""
        worker_slot = getattr(item, "worker_session_key", "") or ""
        if action == "bind" and worker_slot and not remote:
            from kiro_crew.dashboard.quiet_workers import note_bound  # a leaf, not a served name

            note_bound(state, worker_slot)
        if item is not None and crew_store and worker_slot:
            # The crew-side record of the fact the entry above recorded: a dispatch
            # is a crew handing one item to a target, and ``bind`` is the action
            # that names the target. Written AFTER the work entry landed, so the
            # crew's log cannot claim a dispatch the board does not hold, and
            # best-effort, so a crew log that cannot be written does not fail a
            # ledger write that succeeded.
            await asyncio.to_thread(
                crew_log_emit.on_crew_dispatch,
                crew_store,
                {"item": item.item_id, "target": {"kind": "session", "slot": worker_slot}},
            )
        _audit(
            key,
            operation,
            "ok",
            resources=f"{action} {getattr(item, 'item_id', '') or ''}".strip(),
        )
        payload: dict[str, Any] = {"ok": True, "action": action}
        if item is not None:
            payload["item"] = item.to_dict()
        if action == "bind":
            # A dispatched worker must have a patrol reading its reports. After the
            # bind committed, arm the default one when this conductor has no
            # active loop; never raises, never displaces an active loop or a
            # person's stop, and a refusal does not undo the bind
            # (``conductor_patrol`` module docstring).
            patrol, reason = await conductor_patrol.ensure_patrol(
                state, key, attested_caller=attested_caller
            )
            payload["patrol"] = patrol
            payload["patrol_reason"] = reason
            note = conductor_patrol.patrol_note(state, key, reason)
            if note:
                payload["patrol_note"] = note
        if action == "close" and item is not None:
            warning = _close_warning(state, item.worker_session_key or "")
            if warning:
                payload["warning"] = warning
        conductor = result.get("conductor")
        if conductor is not None:
            payload["conductor"] = conductor.to_dict()
        if code_channel:
            # The reply is the conductor's next words in its code channel: the same
            # published fields a read returns, never the stored item whole.
            published = _published_payload(conductor or header, [(item, False)] if item else [])
            payload.pop("item", None)
            payload["conductor"] = published["conductor"]
            if published["items"]:
                payload["item"] = published["items"][0]
            payload["published_fields_only"] = True
        return web.json_response(payload)

    # Shielding alone detaches this transaction when the handler is cancelled.
    # Drain it instead, as the report route does: the cache commit and the
    # crew-log append both finish -- or the snapshot is restored -- before the
    # cancellation is re-raised and the board lock is released. Without this a
    # cancelled request leaves a committed cache write the log never saw, and
    # the lock goes back with that divergence visible to the next reader.
    async with _board_lock(key):
        return await _drain_before_cancelling(_under_board())


async def api_work_ledger_record(request: web.Request) -> web.Response:
    """POST /api/work-ledger/record — one conductor-owned write.

    An ``action`` selects the operation because the field sets are disjoint and
    one flat schema would accept nonsense combinations. ``goal`` and ``create``
    also BOOTSTRAP the ledger, which is the only way one comes into existence;
    every other action answers ``no_ledger`` until then, so a conductor cannot
    bind or decide against a ledger that was never opened.

    A resend of the same ``request_id`` gets the first write's reply rather than a
    second write (``session_control_replay``).
    """
    refused = _refuse_non_internal(request, "work_ledger_record")
    if refused is not None:
        return refused
    return await session_control_replay.once(
        request,
        "work_ledger_record",
        lambda: _work_ledger_record(request),
        readmit=_readmit_caller,
    )


async def _work_ledger_record(request: web.Request) -> web.Response:
    """:func:`api_work_ledger_record` for one post, run once per ``request_id``."""
    key, refusal = await _caller_key(request, "work_ledger_record")
    if refusal is not None:
        return refusal
    assert key is not None

    body, bad = await _json_object(request)
    if bad is not None:
        return bad
    assert body is not None
    # The tool's resend id, which ``once`` has read; the schema refuses an unknown key.
    body = session_control_replay.without_request_fields(body)
    # ``work_dispatch`` marks its create; the field never reaches the schema, which
    # is also the ``work_ledger_record`` tool's input schema. The mark can only add
    # a refusal, so ANY presence of the key counts as one (rfc-work-dispatch.md,
    # record-route amendment).
    dispatch = DISPATCH_FIELD in body
    # ``accept_eval settle=true close_workers=true`` marks its ``close``: once the
    # close lands, the item's worker chat is closed too. Kept off the schema (the
    # ``work_ledger_record`` tool's input), so the write itself is unchanged. Only
    # with the runtime fabric on: off the field stays in the body and the schema
    # refuses it, as main does.
    from kiro_crew.edition_locks import runtime_fabric_on

    marks = (DISPATCH_FIELD, CLOSE_WORKER_FIELD) if runtime_fabric_on() else (DISPATCH_FIELD,)
    close_worker = CLOSE_WORKER_FIELD in marks and body.get(CLOSE_WORKER_FIELD) is True
    # A dispatch's worker guidance and the agent it will open, which the create
    # judges (``worker_guidance``); like the mark, never seen by the schema.
    dispatch_extra = {k: body.get(k) for k in _DISPATCH_GUIDANCE_FIELDS if k in body}
    body = {
        k: v
        for k, v in body.items()
        if k not in marks and not (dispatch and k in _DISPATCH_GUIDANCE_FIELDS)
    }
    try:
        cleaned = validate_tool_args(_drop_nulls(body), WORK_LEDGER_RECORD_SCHEMA)
    except ValidationError as exc:
        return _refuse_400(_validation_code(exc), str(exc))
    try:
        cleaned = crew_log_emit.safe_work_fields(cleaned)
    except crew_log_emit.WorkFieldError as exc:
        return _refuse_400(work_ledger.CODE_INVALID_VALUE, str(exc))
    if dispatch and cleaned.get("action") == "create":
        grefusal = await _dispatch_guidance(request, key, dispatch_extra, cleaned)
        if grefusal is not None:
            return grefusal

    action = str(cleaned.get("action") or "")
    if action not in RECORD_ACTIONS:
        return _refuse_400(
            work_ledger.CODE_INVALID_ACTION,
            f"unknown action {action!r}; expected one of: {', '.join(sorted(RECORD_ACTIONS))}",
        )

    state: DashboardState = request.app["state"]
    unit, urefusal = _acting_unit(state, key, "work_ledger_record", action)
    if urefusal is not None:
        return urefusal
    dirty = await _refuse_if_dirty(key, key, "work_ledger_record")
    if dirty is not None:
        return dirty
    assert unit is not None

    if action == "retire":
        return await _record_conductor_retire(state, key, cleaned, request)

    # A bind is admitted by who holds the right to bind the worker, which a handoff
    # moves under HANDOFF_LOCK. Held from the admission through the write, so a
    # handoff never lands between them; the board lock is always taken inside it.
    # A goal or create that opens the caller's first ledger holds it too: that
    # ledger's depth comes from the caller's binding, which such a bind rewrites
    # after judging the caller by its having no ledger.
    if action == "bind":
        await asyncio.to_thread(session_managers.load)
    opens_ledger = action in ("goal", "create") and (
        await asyncio.to_thread(work_ledger.read_conductor, key) is None
    )
    guard: contextlib.AbstractAsyncContextManager[Any] = (
        session_managers.HANDOFF_LOCK
        if action == "bind" or opens_ledger
        else contextlib.nullcontext()
    )
    async with guard:
        if action == "bind":
            worker = cleaned.get("worker_session_key")
            refusal = _refuse_unowned_worker(request, key, worker)
            if refusal is None:
                refusal = await _refuse_granted_bind_too_deep(state, key, worker)
            if refusal is None:
                refusal = await _refuse_dispatched_worker(key, worker)
            if refusal is not None:
                return refusal

        # Read from THIS request before the write: only a bind arms a patrol, and only
        # an attested member thread's own bind may take one (``conductor_patrol``).
        attested = (
            await conductor_patrol.attested_caller_slot(request, state) if action == "bind" else ""
        )
        # A dispatch never opens a ledger: only ``kirocrew-work``'s own
        # ``work_ledger_record`` does, so a session without that server is refused,
        # whatever its backend.
        resp = await _record_conductor_write(
            state,
            key,
            unit,
            action,
            cleaned,
            operation="work_ledger_record",
            code_channel=_code_channel_caller(request),
            caller_sk=request.headers.get("X-Session-Key", ""),
            dispatch=dispatch,
            attested_caller=attested,
        )
    if action == "decide" and resp.status == 200:
        resp = await _forward_remote_decide(state, key, cleaned, resp)
    elif resp.status == 200 and cleaned.get("item_id"):
        await _close_remote_item(state, key, str(cleaned["item_id"]), request)
        if close_worker and action == "close":
            resp = await _close_worker_chat(state, key, str(cleaned["item_id"]), resp)
    if action == "goal" and resp.status == 200 and not _code_channel_caller(request):
        # A dispatch follows a goal: its worker's session starts now, in the background.
        await ready_worker.open_after_goal(request, state)
    return resp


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
    screen, the acting unit and the dirty-cache refusal, then
    :func:`_record_conductor_write`. A bind also passes the bind checks the route
    applies under ``HANDOFF_LOCK``; the session-ownership check is the one it skips,
    because the batch opened that session itself as *key* a moment before. A create
    records *guidance*, the record :func:`_dispatch_guidance` judged, as the route's does.
    """
    import json

    try:
        cleaned = validate_tool_args(_drop_nulls(body), WORK_LEDGER_RECORD_SCHEMA)
        cleaned = crew_log_emit.safe_work_fields(cleaned)
    except (ValidationError, crew_log_emit.WorkFieldError) as exc:
        return 400, {"error": str(exc), "code": work_ledger.CODE_INVALID_VALUE}
    if guidance:
        cleaned["guidance"] = guidance
    action = str(cleaned.get("action") or "")
    operation = "work_dispatch_batch"
    # The board's own unit when the conductor's session is not loaded (a restart's start pass).
    unit, urefusal = await asyncio.to_thread(_acting_unit, state, key, operation, action, key)
    refusal: web.Response | None = urefusal
    if refusal is None:
        refusal = await _refuse_if_dirty(key, key, operation)
    if refusal is None:
        assert unit is not None
        guard: contextlib.AbstractAsyncContextManager[Any] = (
            session_managers.HANDOFF_LOCK if action == "bind" else contextlib.nullcontext()
        )
        async with guard:
            if action == "bind":
                worker = cleaned.get("worker_session_key")
                refusal = await _refuse_granted_bind_too_deep(state, key, worker)
                if refusal is None:
                    refusal = await _refuse_dispatched_worker(key, worker)
            if refusal is None:
                refusal = await _record_conductor_write(
                    state,
                    key,
                    unit,
                    action,
                    cleaned,
                    operation=operation,
                    dispatch=dispatch,
                    attested_caller=attested_caller if action == "bind" else "",
                )
    payload = json.loads(refusal.text) if refusal.text else {}
    return refusal.status, payload


def _batch_writers(state: DashboardState, key: str, attested_caller: str = "") -> tuple[Any, Any]:
    """``(write, bind)`` for a batch's starts: *key*'s own record writes and bind checks.

    *attested_caller* is the dispatch request's :func:`conductor_patrol.attested_caller_slot`,
    passed to a bind as the one-item route passes it; a restart's start pass has none.
    """

    async def _write(action: str, fields: dict[str, Any]) -> str:
        body = {"action": action, **fields}
        status, payload = await _batch_record(state, key, body, attested_caller=attested_caller)
        return "" if status == 200 else str(payload.get("error") or status)

    async def _bind(item_id: str, worker: str) -> str:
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
) -> tuple[int, int]:
    """Queue a start for every unstarted item of *key*'s stored batches, audited as *label*.

    Unstarted: open, never bound (no worker now, no retired binding), in a stored
    batch, no start queued. The one rule for the route's ``retry_unbound`` and the
    start pass after a restart (``work_dispatch_batch.restart_unstarted``).
    ``(items queued, queued before)``.
    """
    from kiro_crew.dashboard import work_dispatch_batch as batch

    write, bind = _batch_writers(state, key, attested_caller)
    board = work_ledger.conductor_dir(key)
    items = await asyncio.to_thread(work_ledger.list_work_items, key)
    # Read after the items: a batch whose items are all closed is removed by this read.
    closed = frozenset(item.item_id for item in items if item.is_terminal)
    stored = await asyncio.to_thread(batch.stored_specs, board, closed)
    starts = await asyncio.to_thread(batch.start_counts, board) if max_starts else {}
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
    if refused:  # counted and audited as a denied call, nothing queued
        _audit(
            key, "work_dispatch_batch", "denied", resources=f"{label} {len(retry)}", error=refused
        )
        return len(retry), len(queued)
    by_session: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    sessions: dict[str, dict[str, Any]] = {}
    for item_id in retry:
        stored_session, stored_spec = stored[item_id]
        tag = json.dumps(stored_session, sort_keys=True)
        sessions[tag] = stored_session
        by_session.setdefault(tag, []).append((item_id, stored_spec))
    batch.STARTS.add(key, retry)
    for tag, queue in by_session.items():
        batch.spawn(
            batch.start_items(state, key, sessions[tag], queue, fence=fence, write=write, bind=bind)
        )
    _audit(key, "work_dispatch_batch", "ok", resources=f"{label} {len(retry)}")
    return len(retry), len(queued)


def batch_item_unstarted(key: str, item_id: str) -> bool:
    """Whether *item_id* on *key*'s board is open with no worker: one item read. BLOCKING."""
    item = work_ledger.read_work_item(session_ledger.ledger_key(key), item_id)
    return (
        item is not None
        and not item.is_terminal
        and not item.worker_session_key
        and not item.retired_bindings
    )


def batch_note_start(key: str, item_id: str) -> bool:
    """Record a start of *item_id* on *key*'s board before it is made; whether it was. BLOCKING."""
    from kiro_crew.dashboard import work_dispatch_batch as batch

    try:
        batch.note_start(work_ledger.conductor_dir(session_ledger.ledger_key(key)), item_id)
    except (WorkLedgerError, OSError):
        return False
    return True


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

    Creates every item now (as marked dispatch creates: never opens a ledger), stores
    the batch template, queues the session starts in the gateway
    (:mod:`kiro_crew.dashboard.work_dispatch_batch`) and answers at once with the
    counts and only the items that were not created. ``retry_unbound=true`` instead
    queues a start for every open item of a stored batch that has no worker and no
    queued start (a start that failed, or a queue a restart dropped).
    """
    from kiro_crew.budget_report import forecast_reply
    from kiro_crew.dashboard import work_dispatch_batch as batch
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        # Main has no batch route: not found, before anything is read or created. The
        # MCP tool relays this answer, so the gateway alone decides.
        return web.json_response(
            {
                "error": "work_dispatch takes one item here: `items` and `retry_unbound` "
                "need the Runtime Fabric feature preview, which is off. Dispatch each "
                "item in its own call.",
                "code": "not_found",
            },
            status=404,
        )
    key, refusal = await _caller_key(request, "work_dispatch_batch")
    if refusal is not None:
        return refusal
    assert key is not None
    body, bad = await _json_object(request)
    if bad is not None:
        return bad
    assert body is not None
    state: DashboardState = request.app["state"]
    if _code_channel_caller(request):
        return _refuse_403(
            "code_channel", "a code channel's conductor dispatches one item per call"
        )
    if await asyncio.to_thread(work_ledger.read_conductor, key) is None:
        return _refuse_409(
            work_ledger.CODE_NO_LEDGER,
            "work_dispatch never opens a work ledger; record your goal first "
            "(work_ledger_record action=goal)",
        )
    fence, denied = await asyncio.to_thread(batch.scope_fence, key)
    if denied:
        return _refuse_403(denied, "this session's memory scope may not open sessions")

    attested = await conductor_patrol.attested_caller_slot(request, state)
    _write, _bind = _batch_writers(state, key, attested)
    if body.get("retry_unbound") is True:
        retried, queued_before = await retry_unbound_as(
            state, key, fence, "retry", attested_caller=attested
        )
        return web.json_response({"retried": retried, "queued_before": queued_before})

    try:
        template, specs = batch.plan(body)
    except batch.BatchError as exc:
        return _refuse_400(exc.code, str(exc))
    # The one-item create's guidance check, once for the batch's one agent: a refusal
    # creates nothing, and every item records the same guidance.
    guided: dict[str, Any] = {}
    extra = {"worker_agent": template["agent"], "worker_agent_kind": template.get("agent_kind")}
    if "guidance" in body:
        extra["guidance"] = body["guidance"]
    grefusal = await _dispatch_guidance(request, key, extra, guided)
    if grefusal is not None:
        return grefusal
    created: dict[str, dict[str, Any]] = {}
    not_created: list[dict[str, Any]] = []
    # Each spec is stored under an id minted here BEFORE its item is created with that id,
    # so an item never exists without its spec; a spec whose create never ran names no
    # item, and retry_unbound starts only items, so it is never dispatched.
    minted = {i: work_ledger.mint_item_id() for i, p in enumerate(specs) if not isinstance(p, str)}
    batch_id = work_ledger.mint_item_id().replace("it_", "b_")
    board = work_ledger.conductor_dir(key)
    if minted:
        planned_specs = {minted[i]: specs[i] for i in minted}
        await asyncio.to_thread(batch.store_specs, board, batch_id, template, planned_specs)
    for index, planned in enumerate(specs):
        if isinstance(planned, str):
            not_created.append({"index": index, "code": "invalid_value", "error": planned})
            continue
        spec: dict[str, Any] = planned
        preset = work_ledger.PRESET_ITEM_ID.set(minted[index])
        try:
            status, payload = await _batch_record(
                state,
                key,
                {"action": "create", "title": spec["title"], "acceptance": spec["acceptance"]},
                dispatch=True,
                guidance=guided.get("guidance"),
            )
        finally:
            work_ledger.PRESET_ITEM_ID.reset(preset)
        item_id = str((payload.get("item") or {}).get("item_id") or "")
        if status != 200 or not item_id:
            not_created.append(
                {
                    "index": index,
                    "code": str(payload.get("code") or status),
                    "error": str(payload.get("error") or "the reply named no item")[:300],
                }
            )
            continue
        created[item_id] = spec
    if len(created) < len(minted):  # the stored file keeps only the items that exist
        await asyncio.to_thread(batch.store_specs, board, batch_id, template, created)
    if created:
        session = {k: template[k] for k in batch.SESSION_FIELDS if k in template}
        batch.STARTS.add(key, list(created))
        batch.spawn(
            batch.start_items(
                state, key, session, list(created.items()), fence=fence, write=_write, bind=_bind
            )
        )
    _audit(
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
        }
    )


async def _close_worker_chat(
    state: DashboardState, key: str, item_id: str, resp: web.Response
) -> web.Response:
    """Close the worker chat of *item_id*, which this write just closed.

    The same archival ``session_close`` performs, as the conductor (``close_target``
    checks the conductor may close it: it opened it). A local worker only; a remote
    item's slot is :func:`_close_remote_item`'s. The outcome rides on the reply as
    ``worker_closed`` (``true``, or the refusal's code); a refusal leaves the item
    closed and the chat open, which the conductor's ``session_close`` can still do.
    """
    import json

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
        await sc.close_target(state, caller_session_key=key, target=worker)
    except sc.SessionControlError as exc:
        outcome = exc.code or "refused"
    except Exception:  # noqa: BLE001 - the item is closed; the chat close is best effort
        logger.exception("work ledger: closing %s's worker chat failed", item_id)
        outcome = "close_failed"
    _audit(
        key,
        "work_ledger_record.close_worker",
        "ok" if outcome is True else "failure",
        resources=item_id,
        error="" if outcome is True else str(outcome),
    )
    payload["worker_closed"] = outcome
    return web.json_response(payload)


async def _record_conductor_retire(
    state: DashboardState, key: str, cleaned: dict[str, Any], request: web.Request
) -> web.Response:
    """``action=retire``: the caller's own crew-bound item leaves its crew (RFC §5b).

    Refused ``remote_dispatch_disabled`` while the switch is off, as every crew
    verb is. The retire closes a live peer slot, so before anything is written it
    passes the gate ``session_close(crew=)`` does: ``agent.session_control`` and
    :func:`remote_dispatch_routes.authorize_remote_dispatch`, whose last arm admits
    only a turn the owner sent. A wake or ``session_send`` turn is refused with the
    item and the peer slot untouched. The write itself is the hub's own retire,
    with the conductor's reason; a code channel's conductor gets the published
    fields only, as on every write.
    """
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import remote_dispatch_routes, remote_ingest

    refusal = await remote_dispatch_routes.refuse_if_disabled(key, "work_ledger_record.retire")
    if refusal is not None:
        return refusal
    if not await asyncio.to_thread(sc.session_control_enabled):
        return web.json_response(
            {
                "error": "session control is disabled (agent.session_control)",
                "code": "session_control_disabled",
            },
            status=403,
        )
    try:
        await remote_dispatch_routes.authorize_remote_dispatch(request, "retire")
    except remote_dispatch_routes.CrewCallError as exc:
        if exc.code == remote_dispatch_routes.OWNER_UNVERIFIABLE:
            exc.message = (
                "retire needs a turn the owner sent; nothing was changed. Leave the "
                f"item as it is and let the owner retire it from their own turn ({exc.message})"
            )
        return remote_dispatch_routes._response(exc)
    for name in ("item_id", "reason"):
        if not cleaned.get(name):
            return _refuse_400(work_ledger.CODE_INVALID_VALUE, f"retire needs {name}", name)
    return await remote_ingest.retire_by_conductor(
        state,
        key,
        str(cleaned["item_id"]),
        str(cleaned["reason"]),
        code_channel=_code_channel_caller(request),
        caller_sk=request.headers.get("X-Session-Key", ""),
    )


async def _close_remote_item(
    state: DashboardState, key: str, item_id: str, request: web.Request
) -> None:
    """A write that closed a REMOTE item ends its worker's grant and leaves its slot to close.

    RFC §5c (:func:`remote_ingest.close_remote_item`). Whether the peer slot may be
    DELETEd at once is the gate ``session_close(crew=)`` and ``action=retire``
    pass (``agent.session_control`` and
    :func:`remote_dispatch_routes.authorize_remote_dispatch`): only a turn the owner
    sent. Any other turn, a patrol wake included, only ends the grant and records
    the close as pending, so it never kills a worker that is still running.
    Asked only for a closed item still bound to a crew, so no other write pays
    for the gate or leaves its audit row. Never raises past the write.
    """
    from kiro_crew.dashboard.handlers.work_ledger_read import _remote_dispatch_on

    if not await asyncio.to_thread(_remote_dispatch_on):
        return
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import remote_dispatch_routes, remote_ingest

    item = await remote_ingest.settled_item(key, item_id)
    if item is None or not item.is_terminal or not item.worker_instance_id:
        return
    owner_turn = False
    try:
        if await asyncio.to_thread(sc.session_control_enabled):
            await remote_dispatch_routes.authorize_remote_dispatch(request, "item_close")
            owner_turn = True
    except Exception:  # noqa: BLE001 - any doubt is not an owner turn (fail closed)
        owner_turn = False
    await remote_ingest.close_remote_item(state, key, item_id, owner_turn=owner_turn)


async def _forward_remote_decide(
    state: DashboardState, key: str, cleaned: dict[str, Any], resp: web.Response
) -> web.Response:
    """A recorded ``decide`` on a REMOTE item also reaches its peer copy (RFC §2).

    Only with ``work_ledger.remote_dispatch`` on and for an item bound to a crew;
    every other decide returns *resp* untouched. The PATCH runs after the board
    lock is released. Its outcome is added to the reply as ``remote_decide``; a
    failure leaves the local write standing, and the next decide carries the
    decision again.
    """
    import json

    from kiro_crew.dashboard.handlers.work_ledger_read import _remote_dispatch_on

    item_id = str(cleaned.get("item_id") or "")
    if not await asyncio.to_thread(_remote_dispatch_on):
        return resp
    from kiro_crew.dashboard.handlers import remote_ingest

    item = await remote_ingest.settled_item(key, item_id)
    if item is None or not item.worker_instance_id:
        return resp

    outcome = await remote_ingest.forward_decide(state, key, item_id)
    _audit(
        key,
        "work_ledger_record.remote_decide",
        "ok" if outcome.get("ok") else "failure",
        resources=item_id,
        error=str(outcome.get("code") or ""),
    )
    try:
        payload = json.loads(resp.body) if isinstance(resp.body, bytes | str) else None
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return resp
    payload["remote_decide"] = outcome
    # Reached only for a recorded decide, whose reply is a 200.
    return web.json_response(payload)


#: The body fields ``work_dispatch`` adds to its step-1 create for worker guidance:
#: the ``guidance`` it was called with, and the agent its step 2 opens.
_DISPATCH_GUIDANCE_FIELDS = ("guidance", "worker_agent", "worker_agent_kind")


async def _dispatch_guidance(
    request: web.Request, key: str, extra: dict[str, Any], cleaned: dict[str, Any]
) -> web.Response | None:
    """Judge a dispatch's worker guidance before anything is created.

    Adds the server's ``{name, path, hash}`` record to *cleaned* under ``guidance``
    when the item runs with guidance, after keeping the body by its hash. A refusal
    (``guidance_preview_off``, ``guidance_wrong_agent``, ``guidance_not_allowed``,
    ``guidance_unresolved``) creates nothing. With the preview off and no
    ``guidance`` in the call, nothing is read.
    """
    from kiro_crew import worker_guidance
    from kiro_crew.dashboard.handlers._shared import (
        _effective_key_slot_project,
        requesting_slot_project,
    )

    requested = extra.get("guidance")
    if requested is not None and not isinstance(requested, str):
        return _refuse_400(work_ledger.CODE_INVALID_VALUE, "guidance must be a name")
    state: DashboardState = request.app["state"]
    caller_sk = request.headers.get("X-Session-Key", "")
    # The caller's own slot, or the one slot whose effective key it is (a chat
    # whose turns run under a channel's key), as the turn's project line reads it.
    workspace = requesting_slot_project(state, caller_sk) or _effective_key_slot_project(
        state, caller_sk
    )
    try:
        chosen = await asyncio.to_thread(
            worker_guidance.resolve_for_dispatch,
            key,
            workspace,
            requested=requested or None,
            agent=str(extra.get("worker_agent") or ""),
            agent_kind=str(extra.get("worker_agent_kind") or ""),
        )
        if chosen is not None:
            await asyncio.to_thread(worker_guidance.keep_body, chosen)
    except worker_guidance.GuidanceRefused as exc:
        _audit(key, "work_dispatch", "denied", error=exc.code)
        return _refuse_409(exc.code, str(exc))
    except OSError:
        logger.warning("worker guidance could not be kept for %s", key, exc_info=True)
        return _refuse_503("ledger_write_failed", "worker guidance write failed; try again")
    if chosen is not None:
        cleaned["guidance"] = {"name": chosen.name, "path": chosen.path, "hash": chosen.sha256}
    return None


#: The body field ``work_dispatch`` marks its step-1 create with.
DISPATCH_FIELD = "dispatch"

#: The body field ``accept_eval settle=true close_workers=true`` marks a close with.
CLOSE_WORKER_FIELD = "close_worker"


async def holds_ledger(session_key: str) -> bool:
    """Whether *session_key* holds a readable work ledger.

    For the session-control create route, which arms a work-ledger patrol only
    on a caller that has a ledger to watch. The key is the caller's own,
    resolved from its ``X-Session-Key`` by that route; this answers a yes/no
    and returns nothing from the record.
    """
    try:
        return await asyncio.to_thread(work_ledger.read_conductor, session_key) is not None
    except Exception:  # noqa: BLE001 - an unreadable ledger is no ledger to watch
        return False


async def api_work_ledger_rebuild(request: web.Request) -> web.Response:
    """POST /api/work-ledger/rebuild -- re-materialise this conductor's board.

    The cache under ``work-ledger/<conductor>/`` is rewritten from the crew log's
    ``work`` fold over this session's own slot, so a board whose files were lost
    or damaged comes back from the record. The caller can only rebuild its own
    board: the slot is the caller's key, never a parameter.
    """
    key, refusal = await _caller_key(request, "work_ledger_rebuild")
    if refusal is not None:
        return refusal
    assert key is not None
    if not crew_log_emit.enabled():
        _audit(key, "work_ledger_rebuild", "denied", error="crew_log_off")
        return _refuse_409(
            "crew_log_off",
            "the crew log is off, so there is no record to rebuild from; "
            f"{crew_log_emit.CREW_LOG_ENV} is set to 0, false, no, off or an unrecognised value; "
            f"unset it (or remove it from {env_file_display()}) and restart the gateway",
        )
    try:
        async with _board_lock(key):
            # Drained for the same reason as a write: a rebuild re-materialises
            # every file, so a cancellation that released the board lock mid-way
            # would publish a board half old and half rebuilt.
            counts = await _drain_before_cancelling(
                asyncio.to_thread(work_ledger.rebuild_from_projection, key)
            )
    except CrewLogError as exc:
        _audit(key, "work_ledger_rebuild", "denied", error="crew_log_unreadable")
        return _refuse_409("crew_log_unreadable", f"the crew log could not be read: {exc}")
    except WorkLedgerError as exc:
        _audit(key, "work_ledger_rebuild", "denied", error=exc.code)
        return _refuse_store_error(exc)
    except OSError:
        logger.warning("work ledger rebuild failed for %s", key, exc_info=True)
        return _refuse_503("ledger_write_failed", "ledger write failed; try again")
    _audit(key, "work_ledger_rebuild", "ok", resources=f"items={counts['items']}")
    return web.json_response({"ok": True, **counts})


def _close_warning(state: DashboardState, worker_session_key: str) -> str:
    """The note a ``close`` reply carries when its worker session is still open.

    Closing the item cuts that worker's only upward channel: its ``work_report``
    is refused ``item_closed``, and a session cannot ``session_send`` to the
    session that created it. Said at close time because nothing else tells the
    conductor, and a worker cut off this way goes silent rather than failing loudly.
    """
    if not worker_session_key or _worker_slot(state, worker_session_key) is None:
        return ""
    return (
        f"Worker session {worker_session_key} is still open, and closing its item cut "
        "its report channel: its work_report is now refused item_closed. If it still "
        "has work, create a new item and bind it to that same session; otherwise "
        "session_close it."
    )


def _refuse_unowned_worker(
    request: web.Request, conductor_key: str, worker_session_key: Any
) -> web.Response | None:
    """Refuse a ``bind`` whose worker session this conductor does not own.

    The store checks only that the ITEM is unbound and that the worker does not
    already hold an open item — neither of which says the worker is *this*
    conductor's. Without this, conductor A can bind conductor B's idle worker
    session to A's item, and B's worker then reads A's brief and A's ``decision``
    field, which is the one field a worker treats as an instruction. That is
    cross-session control, and it is the same class the strict identity resolver
    exists to prevent from the other direction.

    Ownership is ``session_create``'s own attribution: it stamps ``_created_by``
    with the calling session's key inside the synchronous window after the mint,
    and it is the only entry point that does — a person's own tab stays
    unattributed. So a bind is admitted only for a live slot this conductor
    created, in the conductor's own workspace (the memory boundary
    ``authorize_target`` already refuses across). A ``session_handoff`` with
    ``bind=true`` moves that right: while it stands, the manager it named is the
    only conductor admitted (:func:`session_managers.bind_holder`), the creator not.

    Returns a refusal, or ``None`` when the bind may proceed.
    """
    if not isinstance(worker_session_key, str) or not worker_session_key:
        return None  # the store's own invalid_value refusal is the better message
    state: DashboardState = request.app["state"]
    slot = _worker_slot(state, worker_session_key)
    if slot is None:
        _audit(
            conductor_key,
            "work_ledger_record",
            "denied",
            resources="bind",
            error="unknown_worker_session",
        )
        return _refuse_404(
            "unknown_worker_session",
            "That worker session is not open, so it cannot be bound. Create the "
            "session first and bind the key session_create returned — binding "
            "before the session exists is what leaves a worker running unbound.",
        )
    # ``session_create`` stamps ``_created_by`` with the creator's SLOT key, while
    # this route addresses the conductor by its SESSION key. For a dashboard
    # session both fold to one spelling (``chat-X``), but a channel-born conductor
    # -- an owner's own DM -- is keyed ``discord:…:genN`` while its slot is that key
    # folded to the filename charset, so a string comparison would refuse every
    # worker such a conductor ever created. Resolve the conductor's slot the way
    # session control identifies every caller (``caller_slot_key``), and fall back
    # to the ledger spelling only when no open slot answers to the key, which is
    # what a dashboard conductor without a live tab has always compared as.
    conductor_slot_key = session_control.caller_slot_key(state, conductor_key) or conductor_key
    holder = session_ledger.ledger_key(session_managers.bind_holder(slot))
    if not holder or holder != session_ledger.ledger_key(conductor_slot_key):
        _audit(
            conductor_key,
            "work_ledger_record",
            "denied",
            resources="bind",
            error="worker_not_owned",
        )
        return _refuse_403(
            "worker_not_owned",
            "This conductor does not hold the right to bind that worker session: "
            "only the session that created it may, unless a session_handoff with "
            "bind=true gave that right to another session.",
        )
    conductor_slot = None
    for candidate in (conductor_slot_key, conductor_key, f"dashboard_{conductor_key}"):
        try:
            conductor_slot = state.get_slot(candidate)
        except Exception:  # pragma: no cover
            conductor_slot = None
        if conductor_slot is not None:
            break
    if conductor_slot is not None:
        mine = str(getattr(conductor_slot, "workspace", "default") or "default")
        theirs = str(getattr(slot, "workspace", "default") or "default")
        if mine != theirs:
            _audit(
                conductor_key,
                "work_ledger_record",
                "denied",
                resources="bind",
                error="worker_cross_workspace",
            )
            return _refuse_403(
                "worker_cross_workspace",
                "That worker session is in a different workspace. Workspace is the "
                "memory boundary, and a conductor cannot bind across it.",
            )
    return None


async def release_on_handoff(
    state: DashboardState, caller_session_key: str, worker_key: str, manager_key: str
) -> tuple[str, str]:
    """Close the caller's open item for *worker_key* once a handoff moved the right to bind it.

    The write lands on the CALLER's own board, through the same commit-and-record
    path as every conductor write, as an ``abandoned`` close whose ``decision`` tells
    the worker to stop reporting here and wait for *manager_key*. An item that waits
    on a person (an open ``ask``, or the Board's ``names_person`` over its event
    tail) is left open. Returns ``(item id or "", note)``; never raises, because the
    handoff itself has already been saved.
    """
    conductor_key = session_ledger.ledger_key(caller_session_key)
    worker = session_ledger.ledger_key(worker_key)
    item_id, kept = "", ""

    async def _kept() -> Literal["gone", "person", ""]:
        # Why the item stays open; "gone" means it is not this worker's open item.
        from kiro_crew.dashboard.handlers.work_ledger_board import names_person

        item = await asyncio.to_thread(work_ledger.read_work_item, conductor_key, item_id)
        if item is None or item.is_terminal or item.worker_session_key != worker:
            return "gone"
        if item.ask:
            return "person"
        tail = await asyncio.to_thread(
            work_ledger.read_events, conductor_key, item_id, limit=_MAX_EVENT_TAIL
        )
        return "person" if names_person(item, [e.to_dict() for e in tail]) else ""

    async def _still_releasable() -> web.Response | None:
        # Judged again under the board lock every report also holds, so a report that
        # landed after the first read and asked a person keeps its item open.
        nonlocal kept
        kept = await _kept()
        return _refuse_409("release_skipped", "the item changed") if kept else None

    try:
        binding = await asyncio.to_thread(work_ledger.read_binding, worker)
        if binding is None or binding[0] != conductor_key:
            return "", ""
        item_id = binding[1]
        kept = await _kept()
        unit, refusal = (
            (None, None)
            if kept
            else _acting_unit(state, conductor_key, "session_handoff_release", item_id)
        )
        if refusal is None and unit is not None:
            cleaned = crew_log_emit.safe_work_fields(
                {
                    "action": "close",
                    "item_id": item_id,
                    "state": "abandoned",
                    "decision": (
                        f"Handed to {manager_key}; stop reporting here and wait for "
                        f"{manager_key} to bind you to its item and send you a brief."
                    ),
                }
            )
            resp = await _record_conductor_write(
                state,
                conductor_key,
                unit,
                "close",
                cleaned,
                operation="session_handoff_release",
                before_write=_still_releasable,
            )
            if resp.status == 200:
                return item_id, (
                    f"Closed item {item_id} as abandoned; {manager_key} binds it and "
                    "sends it a brief."
                )
    except Exception:  # noqa: BLE001 - the handoff is saved; the release is best-effort
        logger.warning("session_handoff release failed for %s", worker, exc_info=True)
    if kept == "person":
        return "", (
            f"Item {item_id} waits on a person, so it stays open: {manager_key} can "
            f"bind {worker_key} once the person answers and you close item {item_id}."
        )
    if not item_id or kept:
        return "", ""
    return (
        "",
        f"Item {item_id} is still open and bound to {worker_key}: close item {item_id} yourself.",
    )


def _set_pair_field(action: str, value: Any) -> Any:
    """A pair field as the entry logs it: a retire that unbound the item logs ``""``,
    since an absent field reads as "unchanged" to the fold."""
    if action in ("retire", "release"):
        return value or ""
    return value


def _widest_retired_bindings() -> list[dict[str, Any]]:
    """A full history at every cap, so a retire's fit probe is its widest entry."""
    entry = {
        "worker_session_key": "w" * work_ledger.MAX_PEER_SLOT_CHARS,
        "worker_instance_id": "c" * work_ledger.MAX_INSTANCE_ID_CHARS,
        "branch": "b" * WORK_MAX_ARTIFACT_VALUE_CHARS,
        "state": "destroyed",
        "reason": "r" * WORK_MAX_RETIRE_REASON_CHARS,
        "retired_at": _WIDEST_STAMP,
        "destroyed_at": _WIDEST_STAMP,
    }
    return [dict(entry) for _ in range(work_ledger.MAX_RETIRED_BINDINGS)]


#: The history delete's refusal when the worker's open item could not be released.
CODE_WORKER_RELEASE_UNRECORDED = "worker_release_unrecorded"


def _refuse_release(worker: str, why: str) -> web.Response:
    logger.warning("History delete refused for worker %s: %s", worker, why)
    return web.json_response(
        {
            "error": (
                "This chat is the worker of an open work-board item, and that item could "
                f"not be released ({why}), so the chat was not deleted. Deleting it now "
                "would let a later chat with the same key report into that item. Try again."
            ),
            "code": CODE_WORKER_RELEASE_UNRECORDED,
        },
        status=409,
    )


#: One lock per worker key, so two overlapping deletes of the same worker release one at a
#: time. The delete-in-flight window counts overlapping deletes, it does not serialize them.
#: Weakly held: an entry goes away when its last holder does.
_RELEASE_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


async def release_deleted_worker(state: DashboardState, history_key: str) -> web.Response | None:
    """Release the open LOCAL item *history_key*'s worker chat is bound to.

    Overlapping calls for one worker run one at a time, from the first binding read to the
    recorded release or its rollback. Without that, a second delete reads the binding the
    first just removed, sees none, unlinks the transcript, and the first release then fails
    and restores the binding for a chat that is gone.
    """
    worker = session_ledger.ledger_key(history_key)
    if not worker or "\0" in worker:
        return None
    lock = _RELEASE_LOCKS.get(worker)
    if lock is None:
        lock = _RELEASE_LOCKS[worker] = asyncio.Lock()
    async with lock:
        return await _release_deleted_worker_locked(state, history_key)


async def _release_deleted_worker_locked(
    state: DashboardState, history_key: str
) -> web.Response | None:
    """Release the open LOCAL item *history_key*'s worker chat is bound to.

    Called by the history delete (``sessions_parts.delete_routes``) inside the row's
    delete-in-flight window and BEFORE the unlink. A worker binding is keyed on the
    slot key, which is recycled, so a later chat under the same key would otherwise
    be routed to this item, and a rebuild would write the binding back. The release
    is a recorded conductor-board ``release`` entry, so the ``work`` fold, and every
    rebuild from it, holds the item open and unbound.

    ``None`` when nothing needed releasing or the release was recorded; otherwise the
    409 ``worker_release_unrecorded`` the delete must answer, with nothing unlinked.
    The worker is ``session_ledger.ledger_key(history_key)``, the exact spelling every
    bind stores under; no other fold is tried, so a chat whose key only folds alike
    under another rule keeps its binding.

    Left alone: no binding; a hub mailbox binding (``close_work_item_for_slot`` closes
    those after the unlink); and a binding whose item is terminal, remote or no
    longer names this worker, since none of those routes the worker.
    """
    # Call-time, as ``remote_work_item`` reads it: the mailbox module is not loaded
    # at boot.
    from kiro_crew.remote_dispatch_mailbox import is_mailbox

    worker = session_ledger.ledger_key(history_key)
    if not worker or "\0" in worker:
        return None
    try:
        binding = await asyncio.to_thread(work_ledger.read_binding, worker, strict=True)
        if binding is None or is_mailbox(binding[0]):
            return None
        board, item_id = binding
        item = await asyncio.to_thread(work_ledger.read_work_item, board, item_id, strict=True)
        # ``None`` reads the same for a gone item and for a file that is there but
        # corrupt. Only the first routes nobody; a rebuild restores the second.
        unreadable = item is None and await asyncio.to_thread(
            work_ledger.item_path(board, item_id).exists
        )
    except (OSError, WorkLedgerError):
        return _refuse_release(worker, "its binding or item could not be read")
    if unreadable:
        return _refuse_release(worker, "its item file is present but unreadable")
    if item is None:
        # A missing item record is not "routes nobody" while the board's conductor still
        # holds its log: a rebuild restores the item and, unreleased, its binding. Fail
        # closed there. With no conductor unit (purged or deleted board) nothing can
        # rebuild it, so the stale binding routes nobody and the delete may go ahead.
        try:
            unit = await asyncio.to_thread(
                functools.partial(_conductor_unit, strict=True), state, board
            )
        except Exception:
            logger.warning(
                "History delete: conductor unit lookup failed for %s", board, exc_info=True
            )
            return _refuse_release(worker, "the board's crew log could not be read")
        if unit:
            return _refuse_release(
                worker, "its item record is missing; rebuild the work ledger, then try again"
            )
        return None
    if item.is_terminal or item.worker_instance_id or item.worker_session_key != worker:
        return None
    if not crew_log_emit.enabled():
        return _refuse_release(worker, "the crew log is off")
    try:
        unit = await asyncio.to_thread(
            functools.partial(_conductor_unit, strict=True), state, board
        )
    except Exception:
        logger.warning("History delete: conductor unit lookup failed for %s", board, exc_info=True)
        return _refuse_release(worker, "the board's crew log could not be read")
    if not unit:
        # No conductor unit (its chat was deleted first) means no record the fold
        # could rebuild the binding from, so the local release is the whole job.
        try:
            await asyncio.to_thread(
                work_ledger.apply_local_release, board, item_id, worker_session_key=worker
            )
        except (OSError, WorkLedgerError):
            return _refuse_release(worker, "the local release could not be written")
        logger.info("History delete: released item %s of board %s locally", item_id, board)
        return None
    try:
        resp = await _record_conductor_write(
            state,
            board,
            unit,
            "release",
            {"action": "release", "item_id": item_id, "worker_session_key": worker},
            operation="history_delete.release",
        )
    except Exception:  # noqa: BLE001 - nothing is unlinked yet, so a refusal is safe
        # A storage read that raises before the write (``snapshot_for_write`` on an
        # unreadable events file) is a refusal, not a 500: a bulk clear then reports this
        # row and still runs the cleanup of the rows it already deleted.
        logger.warning("History delete: recording the release failed for %s", worker, exc_info=True)
        return _refuse_release(worker, "the release could not be recorded")
    if resp.status == 200:
        logger.info("History delete: released item %s of board %s from %s", item_id, board, worker)
        return None
    return _refuse_release(worker, f"the board refused it with HTTP {resp.status}")
