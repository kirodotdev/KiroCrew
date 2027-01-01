"""The worker half of the work ledger: the brief and the report.

``GET /api/work-ledger/brief`` returns the one item a worker session was dispatched
for, and ``POST /api/work-ledger/report`` files its status against that item, refused
before the commit when a ``done`` carries no evidence or the record would not fit.

Served through :mod:`kiro_crew.dashboard.handlers.work_ledger`, which callers and tests
import and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable
from typing import Any

from aiohttp import web

from kiro_crew import work_ledger, work_preview
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log.resolve import unit_for_session_key
from kiro_crew.dashboard import session_control_replay, trace_binding
from kiro_crew.dashboard.handlers.work_ledger_caller import (
    _caller_key,
    _contained_channel_caller,
    _readmit_caller,
    _refuse_non_internal,
    _refuse_unattested,
    _worker_binding,
)
from kiro_crew.dashboard.handlers.work_ledger_recording import (
    _WIDEST_COUNTER,
    _WIDEST_EVENT_TEXT,
    _WIDEST_HEX_ID,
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
    _mark_recorded,
    _refuse_if_dirty,
    _refuse_item_too_large,
    _refuse_unrecorded,
)
from kiro_crew.dashboard.handlers.work_ledger_refusals import (
    CODE_NOT_BOUND,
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
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.metrics import work as work_metrics
from kiro_crew.tracing import work as trace_work
from kiro_crew.validation import (
    WORK_REPORT_REMOTE_DISPATCH_SCHEMA,
    WORK_REPORT_SCHEMA,
    ValidationError,
    validate_tool_args,
)
from kiro_crew.work_ledger import WorkLedgerError
from kiro_crew.work_vocab import APPROVAL_ANSWERED_TEXT, merge_deliverables

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")


# ── worker half ───────────────────────────────────────────────────────────


async def api_work_brief(request: web.Request) -> web.Response:
    """GET /api/work-ledger/brief — the ONE item this session was dispatched for.

    Title, acceptance, round, the conductor's latest decision, this worker's
    own last status/summary, and its own session key. Deliberately not the
    conductor's goal and not a sibling's anything: a worker has no reason to see
    its peers.
    """
    key, refusal = await _caller_key(request, "work_brief")
    if refusal is not None:
        return refusal
    assert key is not None
    binding, brefusal = await _worker_binding(key, "work_brief")
    if brefusal is not None:
        return brefusal
    assert binding is not None
    conductor_key, item_id = binding
    # Under the board lock, like every write: a write commits to the cache and
    # then appends to the record, undoing the commit if the append fails, and a
    # rebuild rewrites the cache in place. A read between those steps would serve
    # a state the record never holds. The lock makes the read see either side.
    async with _board_lock(conductor_key):
        dirty = await _refuse_if_dirty(conductor_key, key, "work_brief")
        if dirty is not None:
            return dirty
        try:
            brief = await asyncio.to_thread(
                work_ledger.read_work_brief, conductor_key, item_id, worker_session_key=key
            )
        except WorkLedgerError as exc:
            if exc.field != "worker_session_key":
                raise
            # A stale binding (the item names someone else) is answered as no binding.
            _audit(key, "work_brief", "denied", error=CODE_NOT_BOUND)
            return _refuse_403(
                CODE_NOT_BOUND,
                "This session is not bound to a work item, so it has no brief to read "
                "or report against: the message you were given is your whole task. A "
                "conductor binds an item to a worker session; only that session can use "
                "the worker tools.",
            )
    if why := _contained_channel_caller(request, request.headers.get("X-Session-Key", "")):
        # Re-checked AFTER the await, immediately before the data would be
        # returned. An outbound mirror can be added or retargeted at any moment,
        # so containment decided on entry says nothing about containment now — the
        # same reason ``session_control`` applies ``_refuse_ineligible_creator``
        # twice, once on entry and again just before it allocates. A brief carries
        # a private dispatch's acceptance bar, and a mirrored reply publishes it.
        _audit(
            request.headers.get("X-Session-Key", "") or "anonymous",
            "work_brief",
            "denied",
            resources="channel_agent_block_post_read",
        )
        return _refuse_403(
            "channel_session",
            "This session stopped being a private surface while the brief was being "
            f"read, so it is no longer one to return it to: {why}.",
        )
    if brief is None:
        # The binding names an item that is gone or unreadable. 404 on the ITEM,
        # not 403 on the binding: the caller IS bound, and telling it otherwise
        # would send a worker looking for a grant it already has.
        _audit(key, "work_brief", "denied", resources=item_id, error=work_ledger.CODE_UNKNOWN_ITEM)
        return _refuse_404(
            work_ledger.CODE_UNKNOWN_ITEM,
            f"the item this session is bound to ({item_id}) is not readable",
        )
    _audit(key, "work_brief", "ok", resources=item_id)
    # The call got through, so an earlier undelivered one stops being reported.
    await asyncio.to_thread(work_ledger.clear_undelivered, key)
    # The caller's own key, never another session's (RFC §Visibility model).
    return web.json_response({"brief": {**brief, "session_key": key}})


#: A route refusal rather than a store code: the store never sees the report.
_CODE_DONE_WITHOUT_EVIDENCE = "done_without_evidence"
#: A ``done`` from a session whose background job still runs: the job is live work, and
#: closing the item would close the session and stop it.
_CODE_DONE_WITH_RUNNING_JOBS = "background_jobs_running"


def _running_jobs(key: str) -> int:
    """Running background jobs of the worker session *key*. On the loop; 0 when unreadable.

    shortcut: counts every job of the session, also one started for an earlier item
    the session was bound to; attributing jobs across a rebind is follow-up B1c.
    """
    try:
        from kiro_crew.agent_sdk.background_tasks import STORE

        return STORE.running_for_key(key)
    except Exception:  # noqa: BLE001 - the record is a view; a report must still land
        logger.debug("background job count unreadable for %s", key, exc_info=True)
        return 0


def _dropped(caller: str, item_id: str, why: str) -> web.Response:
    """The answer to a report from a job's turn that no item should take.

    *why* is the item's terminal state: the job's end started the turn after the
    conductor finished with the item. Nobody reads such a report, so it is dropped and
    logged, not refused, and the turn can end quietly.
    """
    logger.info("work report from a background-job turn on item %s dropped (%s)", item_id, why)
    _audit(caller, "work_report", "dropped", resources=item_id, error=why)
    message = (
        f"Item {item_id} is already {why}; this report was not recorded. Nothing more is needed."
    )
    return web.json_response(
        {"ok": True, "dropped": True, "item_id": item_id, "status": None, "message": message}
    )


def _closed_state(conductor_key: str, item_id: str) -> str:
    """*item_id*'s terminal state, or ``""`` while it is open. BLOCKING."""
    item = work_ledger.read_work_item(conductor_key, item_id)
    return item.state if item is not None and item.is_terminal else ""


def _in_job_wake_turn(state: Any, key: str) -> bool:
    """Whether *key*'s slot runs a turn KAS started for a background job's end now.

    A model turn runs (the ``turn`` activity), and it is a job's wake: the turn sets
    ``_turn_kas_wake_sid`` (``chat_runner._note_kas_wake``) and the next turn clears
    it. Read through the same slot spellings as the activity. Anything unreadable
    answers False.
    """
    from kiro_crew.dashboard.session_activity import session_activity_for_key

    try:
        if "turn" not in session_activity_for_key(state, key):
            return False
        for candidate in (key, f"dashboard_{key}"):
            slot = state.get_slot(candidate)
            if slot is not None:
                return bool(getattr(slot, "_turn_kas_wake_sid", ""))
    except Exception:  # noqa: BLE001 - unknown: not a wake turn, so the report is refused
        logger.debug("wake turn read failed for %s", key, exc_info=True)
    return False


async def api_work_report(request: web.Request) -> web.Response:
    """POST /api/work-ledger/report — this worker's status against its own item.

    ``status`` and ``summary`` are required; ``artifacts``, ``pr``, ``reason``,
    ``wake_at``, ``discussion`` and ``deliverables`` are optional. There is no ``item_id``, no ``session``, no ``acceptance``, no
    ``verdict`` and no ``state``, so no round trip through here can write a
    conductor-owned field.

    A resend of the same ``request_id`` gets the first report's reply rather than a
    second report (``session_control_replay``).
    """
    refused = _refuse_non_internal(request, "work_report")
    if refused is None:
        refused = _refuse_unattested(request, "work_report")
    if refused is not None:
        return refused
    return await session_control_replay.once(
        request, "work_report", lambda: _work_report(request), readmit=_readmit_caller
    )


async def _work_report(request: web.Request) -> web.Response:
    """:func:`api_work_report` for one post, run once per ``request_id``."""
    key, refusal = await _caller_key(request, "work_report")
    if refusal is not None:
        return refusal
    assert key is not None
    binding, brefusal = await _worker_binding(key, "work_report")
    if brefusal is not None:
        return brefusal
    assert binding is not None
    conductor_key, item_id = binding
    dirty = await _refuse_if_dirty(conductor_key, key, "work_report")
    if dirty is not None:
        return dirty

    def _names_another(worker: str) -> bool:
        # BLOCKING. Whether the bound item names someone else: another worker, a peer
        # crew's session or nobody. Never on a dirty board, whose cache cannot say.
        try:
            work_ledger.read_work_brief(conductor_key, item_id, worker_session_key=worker)
        except (WorkLedgerError, OSError) as exc:
            stale = getattr(exc, "field", None) == "worker_session_key"
            return stale and not work_ledger.cache_dirty(conductor_key)
        return False

    def _not_named(worker: str) -> web.Response:
        _audit(worker, "work_report", "denied", error=CODE_NOT_BOUND)
        return _refuse_403(
            CODE_NOT_BOUND,
            "This session is not bound to a work item, so it has no brief to read "
            "or report against. A conductor binds an item to a worker session; "
            "only that session can use the worker tools.",
        )

    # Under the board lock, before any other answer: a bind or release whose record
    # fails is undone under it, so a read outside can miss a name about to come back.
    async with _board_lock(conductor_key):
        stale = await asyncio.to_thread(_names_another, key)
    if stale:
        return _not_named(key)

    state: DashboardState = request.app["state"]
    unit, urefusal = await asyncio.to_thread(
        _acting_unit, state, key, "work_report", item_id, conductor_key
    )
    if urefusal is not None:
        return urefusal
    assert unit is not None
    # The closure below reads these; a nested function does not inherit the
    # ``is not None`` narrowing, so it takes them as ``str`` bindings.
    caller: str = key
    acting_unit: str = unit
    # The worker's OWN unit, or "" when the record fell back to the board's unit. Only
    # this unit gets the worker's mirror and is cited as its evidence: the board's log
    # holds no line the worker wrote.
    own_unit: str = unit_for_session_key(getattr(state, "sessions", None), key)

    body, bad = await _json_object(request)
    if bad is not None:
        return bad
    assert body is not None
    # The tool's resend id, which ``once`` has read; the schema refuses an unknown key.
    body = session_control_replay.without_request_fields(body)
    # ``reply`` is a status only under the remote-dispatch preview; with it off the
    # schema, and so the refusal, is the one from before the status existed.
    remote_dispatch = await asyncio.to_thread(work_preview.remote_dispatch)
    schema = WORK_REPORT_REMOTE_DISPATCH_SCHEMA if remote_dispatch else WORK_REPORT_SCHEMA
    try:
        cleaned = validate_tool_args(_drop_nulls(body), schema)
    except ValidationError as exc:
        return _refuse_400(_validation_code(exc), str(exc))
    try:
        cleaned = crew_log_emit.safe_work_fields(cleaned)
    except crew_log_emit.WorkFieldError as exc:
        return _refuse_400(work_ledger.CODE_INVALID_VALUE, str(exc))
    if runtime_fabric_on():  # the recovery counts its tries on the item's summary
        from kiro_crew.dashboard.worker_recovery import worker_words

        cleaned["summary"] = worker_words(str(cleaned.get("summary") or ""))
    # Checked here as well as in the store, so a bad part is refused by name before
    # the fit probe, and the probe measures the complete object the store keeps.
    try:
        discussion = work_ledger._require_discussion(cleaned.get("discussion"))
    except WorkLedgerError as exc:
        _audit(key, "work_report", "denied", resources=item_id, error=exc.code)
        return _refuse_store_error(exc)
    try:
        new_deliverables = work_ledger._require_deliverables(cleaned.get("deliverables"))
    except WorkLedgerError as exc:
        _audit(key, "work_report", "denied", resources=item_id, error=exc.code)
        return _refuse_store_error(exc)
    if cleaned.get("status") == "done" and not cleaned.get("artifacts") and not cleaned.get("pr"):
        # A ``done`` names what the conductor should check. One pointer is enough,
        # and a check that could not run is still a pointer when it says so.
        _audit(
            key,
            "work_report",
            "denied",
            resources=item_id,
            error=_CODE_DONE_WITHOUT_EVIDENCE,
        )
        return _refuse_400(
            _CODE_DONE_WITHOUT_EVIDENCE,
            "a 'done' report must carry its evidence in this report: at least one "
            "artifacts pointer (commit, test command and exit code, path) or a pr. "
            "If a check could not run, say so in an artifact, e.g. "
            '{"tests": "not run: harness unavailable"}',
            field="artifacts",
        )

    # The record is refused BEFORE the cache commits: the widest entry this report
    # can produce (the committed `pr` may be an earlier report's) must fit a line.
    # It is built the way the entry is -- over the baseline an unstamped item is
    # owed, with every store-generated field at its widest -- so a write the probe
    # passes cannot then commit and be undone with a 503 where a 400 was promised.
    probe_item, probe_board = await asyncio.to_thread(
        _current_item_and_board, conductor_key, item_id
    )
    probe, invalid = _entry_probe_with_baseline(
        conductor_key,
        probe_item,
        probe_board,
        actor="worker",
        by=caller,
        action="report",
        item_id=item_id,
        generation=_WIDEST_HEX_ID,
        round=_WIDEST_COUNTER,
        status=cleaned.get("status"),
        reason=cleaned.get("reason"),
        wake_at=_WIDEST_STAMP if cleaned.get("wake_at") is not None else None,
        summary=cleaned.get("summary"),
        artifacts=cleaned.get("artifacts") or {},
        discussion=discussion,
        # The list the commit would hold, at the widest stamp.
        deliverables=merge_deliverables(
            getattr(probe_item, "deliverables", None), new_deliverables, _WIDEST_STAMP
        )
        or None,
        pr=work_ledger.MAX_PR,
        last_report_at=_WIDEST_STAMP,
        last_report_status=cleaned.get("status"),
        event=_WIDEST_EVENT_TEXT,
        event_kind="report",
        event_id=_WIDEST_HEX_ID,
        event_ts=_WIDEST_STAMP,
        # Both copies' marks, so the probe is as wide as either copy.
        board_copy=True,
        mirror=True,
    )
    if invalid is not None:
        return invalid
    assert probe is not None
    if not crew_log_emit.work_entry_fits(probe):
        if _baseline_overflows(
            conductor_key,
            probe_item,
            probe_board,
            skip=_WORKER_REPORT_FIELDS,
            actor="worker",
            by=caller,
            action="report",
            item_id=item_id,
            generation=_WIDEST_HEX_ID,
            round=_WIDEST_COUNTER,
            pr=work_ledger.MAX_PR,
            last_report_at=_WIDEST_STAMP,
            event=_WIDEST_EVENT_TEXT,
            event_kind="report",
            event_id=_WIDEST_HEX_ID,
            event_ts=_WIDEST_STAMP,
            board_copy=True,
            mirror=True,
        ):
            return _refuse_item_too_large(key, "work_report", item_id)
        _audit(key, "work_report", "denied", resources=item_id, error="work_entry_too_large")
        return _refuse_400(
            "work_entry_too_large",
            "the report's crew-log record does not fit one log line; shorten it",
        )

    async def _under_board() -> web.Response:
        # Re-checked under the lock: a write ahead of this one may have marked the
        # cache dirty (its undo failed) after this one's early check passed, and a
        # commit over that would build on the damage.
        dirty = await _refuse_if_dirty(conductor_key, caller, "work_report")
        if dirty is not None:
            return dirty
        # Again in the write's own hold: the item may have moved on since the first check.
        if await asyncio.to_thread(_names_another, caller):
            return _not_named(caller)
        # Under the lock, so a close that is still landing (or rolling back) has settled.
        done = cleaned.get("status") == "done"
        closed = ""
        if done or _in_job_wake_turn(state, caller):
            closed = await asyncio.to_thread(_closed_state, conductor_key, item_id)
            if closed and _in_job_wake_turn(state, caller):
                return _dropped(caller, item_id, closed)
        snapshot = await asyncio.to_thread(
            functools.partial(work_ledger.snapshot_for_write, conductor_key, item_id=item_id)
        )
        # Counted after the last await before the store write, so a job that started or
        # ended during the reads above is seen. A closed item's report goes on to the
        # store, which refuses it ``item_closed``.
        jobs = _running_jobs(caller) if done and not closed else 0
        if jobs:
            # A background job of this session still runs: ``done`` would be a claim over
            # live work, and the conductor's close of this session would stop the job.
            _audit(
                key, "work_report", "denied", resources=item_id, error=_CODE_DONE_WITH_RUNNING_JOBS
            )
            return _refuse_409(
                _CODE_DONE_WITH_RUNNING_JOBS,
                f"{jobs} background job(s) you started still run, so this item is not done. "
                "Report 'progress' and end your turn; when a job ends, a new turn usually "
                "starts that tells you how it ended, and you report then (past the hourly "
                "cap none starts, the item goes stale and your conductor checks). Or stop "
                "the job first.",
                field="status",
            )

        async def _commit_and_record() -> web.Response:
            try:
                result = await asyncio.to_thread(
                    _report,
                    conductor_key,
                    item_id,
                    cleaned.get("status"),
                    cleaned.get("summary"),
                    cleaned.get("artifacts"),
                    cleaned.get("pr"),
                    cleaned.get("reason"),
                    cleaned.get("wake_at"),
                    discussion,
                    new_deliverables,
                    worker_session_key=caller,
                )
            except WorkLedgerError as exc:
                if exc.field == "worker_session_key":
                    return _not_named(caller)
                if exc.code == work_ledger.CODE_ITEM_CLOSED and _in_job_wake_turn(state, caller):
                    return _dropped(caller, item_id, "closed")
                _audit(caller, "work_report", "denied", resources=item_id, error=exc.code)
                return _refuse_store_error(exc)
            except OSError:
                logger.warning("work ledger report failed for %s", item_id, exc_info=True)
                return _refuse_503("ledger_write_failed", "ledger write failed; try again")

            item = result["item"]
            if runtime_fabric_on() and result.get("held"):  # sent again: nothing was written
                from kiro_crew.dashboard.handlers.work_report_turns_fabric import recorded_already

                return await recorded_already(caller, item)
            board = await asyncio.to_thread(work_ledger.read_conductor, conductor_key)
            established, board = await _board_header(conductor_key, board)
            if not established:
                return await _refuse_unrecorded(
                    caller, "work_report", item.item_id, conductor_key, snapshot
                )
            # The entry carries what the COMMIT holds, not what the request said: an
            # omitted `artifacts` clears the map, and the fold reads an absent field as
            # unchanged, so only the committed value keeps the rebuild equal to the cache.
            entry = _entry_with_baseline(
                conductor_key,
                item,
                board,
                actor="worker",
                by=caller,
                action="report",
                item_id=item.item_id,
                generation=getattr(board, "generation", None) or None,
                round=item.round,
                status=item.status,
                reason=item.reason,
                wake_at=item.wake_at,
                summary=item.summary,
                artifacts=item.artifacts,
                discussion=item.discussion,
                deliverables=item.deliverables or None,
                pr=item.pr,
                last_report_at=item.last_report_at,
                event=getattr(result.get("event"), "text", None),
                event_kind="report",
                event_id=getattr(result.get("event"), "id", None) or None,
                event_ts=getattr(result.get("event"), "ts", None) or None,
            )
            # The board's own copy, in the CONDUCTOR's log, FIRST: the board's folds read
            # the conductor's units and no worker's, so this is the copy the board is
            # rebuilt from, and the report has happened exactly when it lands. The gateway
            # is that log's one writer, as it is for a bind or a decide.
            parent_unit = await asyncio.to_thread(_conductor_unit, state, conductor_key)
            if not parent_unit:
                # The board has no unit of its own to record into (its conductor's logs
                # are gone). The worker's copy is then the only record, as it always was.
                landed = await asyncio.to_thread(crew_log_emit.on_work_recorded, acting_unit, entry)
            else:
                # Marked as the board's copy: the operator's rebuild also joins worker
                # logs, and the mark is how it tells this authoritative copy from a
                # worker-log one (a mirror, or a report from before board copies).
                board_copy = {**entry, "board_copy": True}
                landed = await asyncio.to_thread(
                    crew_log_emit.on_work_recorded, parent_unit, board_copy
                )
                if not landed:
                    # The live unit may have no log yet (a session just switched agents,
                    # before its first turn); the slot's newest unit that has one takes it.
                    from kiro_crew import session_ledger

                    fallback = await asyncio.to_thread(
                        session_ledger.newest_work_unit, conductor_key
                    )
                    if fallback and fallback != parent_unit:
                        parent_unit = fallback
                        landed = await asyncio.to_thread(
                            crew_log_emit.on_work_recorded, parent_unit, board_copy
                        )
                    elif not fallback:
                        # No unit of the board's own has a log: the worker's copy is the
                        # record, exactly as when no conductor unit is named at all.
                        parent_unit = ""
                        landed = await asyncio.to_thread(
                            crew_log_emit.on_work_recorded, acting_unit, entry
                        )
            if not landed:
                return await _refuse_unrecorded(
                    caller, "work_report", item.item_id, conductor_key, snapshot
                )
            # Queue the report link before the mirror can wake a patrol turn.
            # shortcut: the board copy's eager publication (crew_log/emit_surfaces._note_eager)
            # can still wake the conductor during this call's thread hop, so a wake turn that
            # binds inside that window misses the link and the next patrol turn takes it; closing
            # it needs a post-append, pre-publication hook in emit_surfaces.
            await trace_work.recorded(
                own_unit,
                conductor_key,
                "report",
                actor="worker",
                item=item,
                header=board,
                event_id=getattr(result.get("event"), "id", None),
                root_kind=lambda: trace_binding.root_kind(state, conductor_key),
            )
            if parent_unit and own_unit and parent_unit != own_unit:
                # The worker's own copy, marked as a mirror of the board's. Nothing reads
                # it to rebuild the board, so a failure here is logged and the report
                # stands.
                if runtime_fabric_on():
                    from kiro_crew.dashboard.handlers.work_report_turns_fabric import file_copy

                    await file_copy(
                        own_unit,
                        {**entry, "mirror": True},
                        item.item_id,
                        cited=bool(_crew_store(conductor_key)),
                    )
                else:
                    mirrored = await asyncio.to_thread(
                        crew_log_emit.on_work_recorded, own_unit, {**entry, "mirror": True}
                    )
                    if not mirrored:
                        logger.warning(
                            "work report for %s landed on the board; the worker's copy did not",
                            item.item_id,
                        )
            await asyncio.to_thread(_mark_recorded, conductor_key, item.item_id)
            # Counted from the COMMITTED item, after its record landed: a refused
            # report -- an unknown or closed item, a ``done`` with no evidence, a
            # status outside the worker's vocabulary -- returned long before here.
            work_metrics.record_report(item.status, item.reason)
            from kiro_crew.metrics import crew_mode as crew_mode_metrics

            if crew_mode_metrics.board_is_crew_mode(state, conductor_key):
                crew_mode_metrics.record_worker_report(item.status, item.reason)
            crew_store = _crew_store(conductor_key)
            if crew_store and item.status:
                # The answer to the dispatch, in the crew's own log: the emitter
                # threads it onto that dispatch's seq and builds the required
                # ``ref`` from this worker's unit, so the claim carries its
                # evidence. An anchor it cannot resolve lands the report
                # unthreaded rather than dropping it, so a dispatch entry that
                # never got written cannot silence this item's whole history.
                # A worker with no unit of its own cites nothing, so none is written.
                # Written after the work entry landed, best-effort.
                await asyncio.to_thread(
                    crew_log_emit.on_crew_report,
                    crew_store,
                    {
                        "item": item.item_id,
                        "status": item.status,
                        **({"summary": item.summary} if item.summary else {}),
                    },
                    cite_unit=own_unit,
                )
            _audit(caller, "work_report", "ok", resources=f"{item_id} status={item.status}")
            await asyncio.to_thread(work_ledger.clear_undelivered, caller)
            return web.json_response(
                {"ok": True, "item_id": item.item_id, "status": item.status, "round": item.round}
            )

        # Shielding alone detaches this transaction when the handler is cancelled.
        # Drain it instead: after the cache commit, either the crew-log append lands
        # or the snapshot is restored before the cancellation is re-raised.
        return await _drain_before_cancelling(_commit_and_record())

    if runtime_fabric_on():
        from kiro_crew.dashboard.handlers.work_report_turns_fabric import in_turn

        return await in_turn(conductor_key, _board_lock, _under_board)
    async with _board_lock(conductor_key):
        return await _under_board()


#: The fields a worker's report sets; removed from a baseline to ask whether the
#: rest -- what the worker cannot change -- is what fails to fit.
_WORKER_REPORT_FIELDS: tuple[str, ...] = (
    "status",
    "reason",
    "wake_at",
    "summary",
    "artifacts",
    "discussion",
    "deliverables",
    "pr",
    "round",
    "last_report_at",
    "last_report_status",
)


def _report(
    conductor_key: str,
    item_id: str,
    status: Any,
    summary: Any,
    artifacts: Any,
    pr: Any,
    reason: Any = None,
    wake_at: Any = None,
    discussion: Any = None,
    deliverables: Any = None,
    worker_session_key: str | None = None,
) -> dict[str, Any]:
    if status == "done" and runtime_fabric_on():
        from kiro_crew.dashboard.handlers.work_report_turns_fabric import held_done

        item = held_done(
            conductor_key, item_id, summary, artifacts, pr, wake_at, discussion, deliverables
        )
        if item is not None:
            return {"item": item, "held": True}
    return work_ledger.apply_worker_report(
        conductor_key,
        item_id,
        status=status,
        summary=summary,
        artifacts=artifacts,
        pr=pr,
        reason=reason,
        wake_at=wake_at,
        discussion=discussion,
        deliverables=deliverables,
        worker_session_key=worker_session_key,
    )


# ── the person's steer ────────────────────────────────────────────────────


#: Why a person's steer wrote no ledger event (the route's ``ledger_error``).
STEER_CREW_LOG_OFF = "crew_log_off"
STEER_NO_UNIT = "crew_log_unit_unknown"
STEER_NOT_RECORDED = "not_recorded"
#: The worker's item is already accepted or closed: nothing to record.
STEER_ITEM_CLOSED = "item_closed"
#: No such item on that ledger, or the item is one the record cannot hold whole.
STEER_NO_ITEM = "no_item"
STEER_ITEM_TOO_LARGE = "work_item_too_large"
#: The caller's ``only_while`` test answered False under the board lock.
STEER_NOT_WAITING = "not_waiting"
#: The board's crew-log units could not be listed, so no unit was chosen: a storage
#: fault a retry can clear, never an answer about the item.
STEER_STORE_UNREADABLE = "ledger_unreadable"


def _steer_unit(state: Any, keys: tuple[str, ...], board_key: str) -> str:
    """The crew-log unit a person's steer appends to, or ``""``. BLOCKING (a listing).

    The live unit of the first of *keys* that has one (the steered worker first, the
    way a worker's own report records into the worker's unit), then the board's
    live unit, then the board's newest recorded work unit: a root with no live
    session (reset by the migration, reaped while idle, before its first turn after
    a restart) still holds its ledger, and the fold reads every unit recorded
    under the board, so the steer lands where the conductor will read it.

    The recorded-unit fallback first takes a strict listing of the whole session
    store, which raises when the store cannot be listed or a unit header it must read
    cannot be. When that listing yields no unit for the board, or a file read under it
    fails (an unreadable work-order hint among the causes), a plain read places the
    listed units by succession. ``""`` means neither read found a unit for the board.
    """
    from kiro_crew import session_ledger
    from kiro_crew.crew_log.errors import CrewLogError
    from kiro_crew.crew_log.resolve import UNKNOWN, unit_for_session_key
    from kiro_crew.crew_log.store import held_listing

    sessions = getattr(state, "sessions", None)
    for key in (*keys, board_key):
        unit = unit_for_session_key(sessions, key)
        if unit and unit != UNKNOWN:
            return unit
    with held_listing():
        try:
            recorded = session_ledger.work_crew_log_units(board_key)
        except (CrewLogError, ValueError, OSError):
            recorded = ()
    if not recorded:
        recorded = session_ledger.work_crew_log_units(board_key)
    return recorded[-1] if recorded else ""


async def record_person_steer_result(
    state: Any,
    board_key: str,
    item_id: str,
    text: str,
    *,
    unit_keys: tuple[str, ...] = (),
    only_while: Callable[[work_ledger.WorkItem, list[dict[str, Any]]], bool] | None = None,
    id_salt: str = "",
) -> tuple[str, str]:
    """One ``steer`` event on *item_id* of *board_key*'s ledger, as the person wrote it.

    *only_while*, when given, is asked under the board lock with the item and its
    event tail as they stand then; ``False`` writes nothing (``STEER_NOT_WAITING``).
    *id_salt* goes into the event's id, so two steers with the same text in the
    same second stay two events.

    The one person-steer transaction: the Crew Mode worker steer route and the
    worker's own composer (``POST /api/chat`` on a worker) both call it, through
    ``crew_workers.person_steer``, after the text was delivered. Identity is
    server-resolved there: *board_key* is the ledger that holds the worker's item
    (its root's, or a sub-conductor's under that root), and *item_id* is that item.
    *text* is already redacted; the store caps it. *unit_keys* are the sessions whose
    live crew-log unit is preferred (the worker); see :func:`_steer_unit`.

    The write takes the board lock, commits the event (no item field moves),
    appends one ``work/recorded`` entry (actor ``person``, action ``steer``,
    ``by`` the board), and undoes the event when that entry does not land, as every
    ledger write does. Returns ``(item id, "")`` or ``("", why)``.
    """
    if not crew_log_emit.enabled():
        _audit(board_key, "crew_mode.steer", "denied", resources=item_id, error="crew_log_off")
        return "", STEER_CREW_LOG_OFF
    try:
        unit = await asyncio.to_thread(_steer_unit, state, unit_keys, board_key)
    except Exception:  # noqa: BLE001 - any listing failure is a storage fault
        logger.warning(
            "crew steer: the crew-log units of %s could not be listed", board_key, exc_info=True
        )
        _audit(
            board_key, "crew_mode.steer", "denied", resources=item_id, error=STEER_STORE_UNREADABLE
        )
        return "", STEER_STORE_UNREADABLE
    if not unit:
        _audit(board_key, "crew_mode.steer", "denied", resources=item_id, error=STEER_NO_UNIT)
        return "", STEER_NO_UNIT
    async with _board_lock(board_key):
        if await _refuse_if_dirty(board_key, board_key, "crew_mode.steer") is not None:
            return "", STEER_NOT_RECORDED
        # Refused BEFORE the cache commits, as every ledger write is: the widest
        # entry this steer can produce (the text at its cap, over the baseline an
        # unstamped item is owed) must fit one crew-log line, or the event would be
        # committed and then undone where a plain refusal was owed.
        probe_item, probe_board = await asyncio.to_thread(
            _current_item_and_board, board_key, item_id
        )
        if probe_item is None:
            _audit(board_key, "crew_mode.steer", "denied", resources=item_id, error=STEER_NO_ITEM)
            return "", STEER_NO_ITEM
        if only_while is not None:
            # Judged under the board lock a worker's report also takes, so a report
            # filed after the caller looked cannot be answered by this event.
            events = await asyncio.to_thread(work_ledger.read_events, board_key, item_id)
            if not only_while(probe_item, [e.to_dict() for e in events]):
                return "", STEER_NOT_WAITING
        probe, invalid = _entry_probe_with_baseline(
            board_key,
            probe_item,
            probe_board,
            actor="person",
            by=board_key,
            action="steer",
            item_id=item_id,
            generation=_WIDEST_HEX_ID,
            event=_WIDEST_EVENT_TEXT,
            event_kind="steer",
            event_id=_WIDEST_HEX_ID,
            event_ts=_WIDEST_STAMP,
        )
        if invalid is not None or probe is None or not crew_log_emit.work_entry_fits(probe):
            _audit(
                board_key,
                "crew_mode.steer",
                "denied",
                resources=item_id,
                error=STEER_ITEM_TOO_LARGE,
            )
            return "", STEER_ITEM_TOO_LARGE

        # Commit then record as one drained transaction, like the worker-report
        # route: once ``apply_person_steer`` commits the event, a cancellation
        # (shutdown) must not land between it and ``on_work_recorded``, or the
        # steer event would sit in the cache with no crew-log entry and no undo,
        # and the next rebuild would silently drop it. Draining finishes the
        # append-or-restore before the cancellation is re-raised.
        async def _commit_and_record() -> tuple[str, str]:
            snapshot = await asyncio.to_thread(
                functools.partial(work_ledger.snapshot_for_write, board_key, item_id=item_id)
            )
            try:
                result = await asyncio.to_thread(
                    functools.partial(
                        work_ledger.apply_person_steer, board_key, item_id, text, id_salt=id_salt
                    )
                )
            except WorkLedgerError:
                _audit(
                    board_key, "crew_mode.steer", "denied", resources=item_id, error=STEER_NO_ITEM
                )
                return "", STEER_NO_ITEM
            if result is None:
                return "", STEER_ITEM_CLOSED
            item, event = result["item"], result["event"]
            board = await asyncio.to_thread(work_ledger.read_conductor, board_key)
            established, board = await _board_header(board_key, board)
            landed = established and await asyncio.to_thread(
                crew_log_emit.on_work_recorded,
                unit,
                _entry_with_baseline(
                    board_key,
                    item,
                    board,
                    actor="person",
                    by=board_key,
                    action="steer",
                    item_id=item.item_id,
                    generation=getattr(board, "generation", None) or None,
                    event=event.text,
                    event_kind="steer",
                    event_id=event.id or None,
                    event_ts=event.ts or None,
                ),
            )
            if not landed:
                await _refuse_unrecorded(
                    board_key, "crew_mode.steer", item.item_id, board_key, snapshot
                )
                return "", STEER_NOT_RECORDED
            await asyncio.to_thread(_mark_recorded, board_key, item.item_id)
            _audit(board_key, "crew_mode.steer", "ok", resources=item.item_id)
            # The person's write: no turn of theirs is streaming, so it sits under the item.
            await trace_work.recorded(
                "",
                board_key,
                "steer",
                actor="person",
                item=item,
                header=board,
                event_id=event.id,
                root_kind=lambda: trace_binding.root_kind(state, board_key),
            )
            return item.item_id, ""

        return await _drain_before_cancelling(_commit_and_record())


# ── the person's answer to a worker's approval ask ───────────────────────


def _last_report_id(events: list[dict[str, Any]]) -> str:
    """The id of the newest ``report`` event on *events*, or ``""``."""
    for event in reversed(events):
        if event.get("kind") == "report":
            return str(event.get("id") or "")
    return ""


def _waits_on_approval(
    worker_key: str, report_id: str | None = None
) -> Callable[[work_ledger.WorkItem, list[dict[str, Any]]], bool]:
    """Whether an item, as it stands, still waits on the person for *worker_key*'s approval.

    Open, still bound to *worker_key*, last report with reason ``approval``, and not
    answered since (``work_ledger_board.names_person``: the worker's own claim, so a
    person's answer is recorded whether or not the conductor relayed it). With *report_id*, that last
    report must also be the one the answer was matched to: asked again under the
    board lock, so a newer report filed in between (an approval ask too) is never
    answered by it.
    """
    from kiro_crew.dashboard.handlers.work_ledger_board import names_person

    def waits(item: work_ledger.WorkItem, events: list[dict[str, Any]]) -> bool:
        return (
            not item.is_terminal
            and item.worker_session_key == worker_key
            and item.reason == "approval"
            and (report_id is None or (bool(report_id) and _last_report_id(events) == report_id))
            and names_person(item, events)
        )

    return waits


def _approval_ask_of(slot_key: str) -> tuple[str, str, str, str]:
    """``(board, item id, worker key, report id)`` *slot_key*'s approval answer meets.

    Blanks when there is none. BLOCKING (file reads). The worker's own binding names
    the item, the way ``work_report`` resolves it, and the item counts only while
    :func:`_waits_on_approval` holds; the report id is the one it answers. Anything
    unreadable answers no item, so a failure writes nothing.
    """
    from kiro_crew import session_ledger

    try:
        for candidate in dict.fromkeys((slot_key, session_ledger.ledger_key(slot_key))):
            binding = work_ledger.read_binding(candidate)
            if binding is None:
                continue
            board, item_id = binding
            item = work_ledger.read_work_item(board, item_id)
            if item is None:
                return "", "", "", ""
            events = [e.to_dict() for e in work_ledger.read_events(board, item_id)]
            report_id = _last_report_id(events)
            if report_id and _waits_on_approval(candidate)(item, events):
                return board, item_id, candidate, report_id
            return "", "", "", ""
    except Exception:  # noqa: BLE001 - an unreadable binding records nothing
        logger.debug("approval answer: binding read failed for %s", slot_key, exc_info=True)
    return "", "", "", ""


async def record_approval_answered(state: Any, slot_key: str) -> str:
    """Record that a person answered a tool approval in worker *slot_key*'s chat.

    The approval a worker's ``blocked``/``question`` report with reason ``approval``
    asked for is answered in the worker's own chat, and that answer reaches no
    ledger by itself: the item kept reading "needs you" on every surface until the
    worker happened to report again. One ``steer`` event (the person's own act on
    the crew member, :func:`record_person_steer_result`) makes
    ``work_ledger_board.answered_since_report`` see it, so the Board, the sidebar
    count and goal-board clear together. It goes into the BOARD's crew-log unit (no
    ``unit_keys``): the ``work`` fold behind the sidebar and goal-board reads the
    board's own units only. Written only while the item still waits on that
    approval, judged again under the board lock, so one event per ask and never an
    answer to a newer report. Returns the item id, or ``""``. Never raises.
    """
    try:
        board, item_id, worker_key, report_id = await asyncio.to_thread(_approval_ask_of, slot_key)
        if not item_id:
            return ""
        landed, _why = await record_person_steer_result(
            state,
            board,
            item_id,
            APPROVAL_ANSWERED_TEXT,
            only_while=_waits_on_approval(worker_key, report_id),
            # The fixed text and a seconds-precision stamp would give two answers in
            # one second one id; the report each one answers keeps them apart.
            id_salt=report_id,
        )
        return landed
    except Exception:  # noqa: BLE001 - an approval answer must not fail on the ledger
        logger.warning("approval answer: the ledger event was not written", exc_info=True)
        return ""


def note_approval_answered(state: Any, slot_key: str) -> None:
    """Schedule :func:`record_approval_answered` off the turn's path. Never raises."""
    try:
        task = asyncio.get_running_loop().create_task(record_approval_answered(state, slot_key))
        tasks = getattr(state, "_background_tasks", None)
        if isinstance(tasks, set):
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    except Exception:  # noqa: BLE001 - no loop, or a stub state: record nothing
        logger.debug("approval answer: could not schedule the ledger write", exc_info=True)
