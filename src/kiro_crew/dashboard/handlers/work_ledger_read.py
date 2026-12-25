"""The conductor's read of its own board: ``GET /api/work-ledger``.

The query options and filters, the compact row, each item's event tail, and the flags
a row derives at read time -- orphaned, stale, acceptance concrete, unpatrolled and
pending overdue -- from the dashboard's own slot table and the wake gate's resolvers;
and whether a slot is a worker still holding an open item.

Served through :mod:`kiro_crew.dashboard.handlers.work_ledger`, which callers and tests
import and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

from aiohttp import web

from kiro_crew import conductor_patrol, ledger_wake, session_ledger, work_ledger
from kiro_crew.dashboard import session_control
from kiro_crew.dashboard.handlers.work_ledger_caller import (
    _caller_key,
    _code_channel_caller,
    _contained_channel_caller,
    _own_ledger,
)
from kiro_crew.dashboard.handlers.work_ledger_recording import _board_lock, _refuse_if_dirty
from kiro_crew.dashboard.handlers.work_ledger_refusals import (
    _audit,
    _refuse_400,
    _refuse_403,
    _validation_code,
)
from kiro_crew.dashboard.session_activity import (
    session_activity_for_key,
    session_known_execution_active,
    session_work_pending,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.tracing import work as trace_work
from kiro_crew.validation import WORK_LEDGER_READ_SCHEMA, ValidationError, validate_tool_args

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")


# ── conductor half ────────────────────────────────────────────────────────


async def api_work_ledger_get(request: web.Request) -> web.Response:
    """GET /api/work-ledger — the ledger this session owns.

    The conductor record, every item with all its fields, the derived
    ``orphaned`` / ``stale`` / ``acceptance_concrete`` flags, each item's newest
    events, and a ready-to-pipe ``accept_batch`` built from ``acceptance`` ALONE —
    never from a worker's claimed ``pr``, which is surfaced beside the item instead.

    ``accept_batch`` holds only the items whose bar is concrete, so an item still
    carrying a ``"TBD"`` pull request number is absent from it; ``acceptance_concrete``
    on the item row is why. Each entry carries the item's ``status`` so the conductor
    can apply its own "``done`` only" filter without a second lookup — the filter stays
    the conductor's to apply.

    With no query the answer is the whole board. Every parameter NARROWS it:
    ``events=<n>`` shortens each tail, ``item_id`` / ``state`` / ``since`` select
    rows (``accept_batch`` stays built from the WHOLE board, because its contract
    is the whole bar), and ``compact=true`` returns the status columns alone, the
    derived flags among them, with no events, acceptance or batch. A compact or
    ``item_id`` read carries the goal's first line alone (:func:`_goal_line`). The route does
    not size the reply: the MCP tool that carries it to a model fits it to that
    runtime's cut (``mcp_work._fit_ledger``), measured on the text it delivers. For a
    caller on KAS the answer carries ``read_budget``, a bound under that engine's cut.
    """
    key, refusal = await _caller_key(request, "work_ledger_read")
    if refusal is not None:
        return refusal
    assert key is not None
    options, bad = _read_options(request)
    if bad is not None:
        return bad
    assert options is not None
    compact = bool(options.get("compact", False))
    # A code channel's conductor reads the published-fields projection alone, so
    # there is no event tail to read for it.
    published_only = _code_channel_caller(request)
    if published_only:
        compact = True
    summary = False
    if runtime_fabric_on():
        from kiro_crew.dashboard.handlers import fabric_work_ledger_read as fabric

        summary = fabric.summary_asked(options) and not published_only
        compact = compact or summary
    tail = int(options.get("events", _MAX_EVENT_TAIL))
    remote_on = await asyncio.to_thread(_remote_dispatch_on)
    if remote_on:
        # Remote dispatch (preview): pull each open remote item's peer copy and file
        # what is new BEFORE the snapshot below, outside its lock (the pull is network).
        from kiro_crew.dashboard.handlers import remote_ingest

        await remote_ingest.ingest_board(request.app["state"], key)
    # Under the board lock for the same reason the brief read is: a write's
    # cache commit and its record append are two steps, and a read between them
    # would publish a mutation the record may yet roll back. The header and the
    # items are read under one hold, so the response is one snapshot.
    async with _board_lock(key):
        record, lrefusal = await _own_ledger(key, "work_ledger_read")
        if lrefusal is not None:
            return lrefusal
        dirty = await _refuse_if_dirty(key, key, "work_ledger_read")
        if dirty is not None:
            return dirty
        items = await asyncio.to_thread(work_ledger.list_work_items, key)
        shown = [item for item in items if _passes_filters(item, options)]
        event_tails: dict[str, list[work_ledger.WorkEvent]] = {}
        if not compact:
            # Every shown item's tail in one executor hop: this hold is the one the
            # Crew board's build waits on, so it must not grow with the board.
            event_tails = await asyncio.to_thread(
                lambda: {item.item_id: _tail_events(key, item.item_id, tail) for item in shown}
            )
        if runtime_fabric_on() and summary:
            from kiro_crew.dashboard.handlers import fabric_work_ledger_read as fabric

            event_tails = await asyncio.to_thread(fabric.open_tails, key, shown)
        # Only an item carrying an ``ask`` can wait on a person, so only those tails
        # are read for ``awaits_person``, at the Board's own length, so the flag is
        # the Board's on the same events.
        ask_tails = await asyncio.to_thread(
            lambda: {
                item.item_id: [
                    event.to_dict() for event in _tail_events(key, item.item_id, _MAX_EVENT_TAIL)
                ]
                for item in shown
                if item.ask and not item.is_terminal
            }
        )
    assert record is not None

    state: DashboardState = request.app["state"]
    # Liveness is read straight off the dashboard's own slot table rather than
    # over HTTP: this handler runs in the process that owns it. ``orphaned`` asks
    # whether the CONDUCTOR's slot is still open and ``stale`` whether the
    # WORKER's is — the conjunction with the staleness window is what keeps a
    # worker in a thirty-minute build from being flagged. Derived for the compact
    # read too: a patrol that reads only the status columns must still see a dead
    # worker.
    conductor_alive = _conductor_slot_open(state, key)
    # One read for the whole board: an open item whose conductor holds no active
    # work-ledger watch has nobody reading its reports, and the flag puts that in
    # front of the conductor's next turn.
    patrolled = conductor_patrol.has_active_patrol(state, key)
    undelivered = await asyncio.to_thread(
        lambda: {item.item_id: work_ledger.read_undelivered(key, item) for item in shown}
    )
    remote_live = await asyncio.to_thread(work_ledger.remote_liveness_map, key, shown)
    rows: list[dict[str, Any]] = []
    flagged: list[dict[str, Any]] = []
    for item in shown:
        row = _row_with_flags(
            state,
            item,
            conductor_alive=conductor_alive,
            patrolled=patrolled,
            report_undelivered=undelivered.get(item.item_id),
            board=key,
            remote_live=remote_live.get(item.item_id),
            ask_events=ask_tails.get(item.item_id),
        )
        flagged.append(row)
        if item.worker_instance_id or item.retired_bindings:
            row.update(await asyncio.to_thread(_remote_row_fields, key, item))
        if compact:
            compact_row = {name: row[name] for name in _COMPACT_ROW_FIELDS}
            if item.worker_instance_id or item.retired_bindings:
                from kiro_crew.dashboard.handlers.remote_ingest import (
                    REMOTE_ROW_FIELDS,
                    RETIRED_ROW_FIELDS,
                )

                compact_row.update(
                    {
                        name: row[name]
                        for name in REMOTE_ROW_FIELDS + RETIRED_ROW_FIELDS
                        if name in row
                    }
                )
            rows.append(compact_row)
            continue
        events = event_tails[item.item_id]
        row["events"] = [event.to_dict() for event in events]
        rows.append(row)

    if why := _contained_channel_caller(request, request.headers.get("X-Session-Key", "")):
        # Same post-await re-check as ``work_brief``. This payload is larger: every
        # item's acceptance bar plus worker-authored prose for the whole fleet.
        _audit(
            request.headers.get("X-Session-Key", "") or "anonymous",
            "work_ledger_read",
            "denied",
            resources="channel_agent_block_post_read",
        )
        return _refuse_403(
            "channel_session",
            "This session stopped being a private surface while the ledger was being "
            f"read, so it is no longer one to return it to: {why}.",
        )
    _audit(key, "work_ledger_read", "ok", resources=f"{len(rows)} item(s)")
    if _reads_open_board(options):
        # The whole board, or its open part (the patrol's own read): its health goes
        # on the turn reading it (patrol counts).
        trace_work.note_board_health(getattr(state, "sessions", None), key, flagged)
    # KAS saves a tool result of 30,000 characters or more to a file and shows the
    # model only its first and last 500, so a caller on KAS is told that engine's
    # smaller bound, and the MCP tool fits the reply to it.
    from kiro_crew.skills_body_reads import kas_read_budget

    budget = kas_read_budget(
        getattr(state, "sessions", None), request.headers.get("X-Session-Key", "")
    )
    if published_only:
        return web.json_response(
            _published_payload(
                record, [(item, bool(row.get("stale"))) for item, row in zip(shown, rows)]
            )
            | budget
        )
    # ``goal_items_used`` is derived, never stored: the goal's item count, read
    # off the header. The compact read carries it so a round report can state
    # the goal's total from a patrol that reads only the status columns.
    # ``max_depth`` is the conducting depth cap in force right now (never stored),
    # so a conductor can see how many levels may still dispatch below its own.
    # Read off the loop: it consults the config file.
    depth_cap = await asyncio.to_thread(work_ledger.max_depth)
    conductor = dict(
        record.to_dict(),
        goal_items_used=record.goal_items_used,
        max_depth=depth_cap,
    )
    if compact or options.get("item_id") is not None:
        # A patrol or one-item read re-runs every cycle and needs the goal only to
        # recognise it; the whole goal stays on the plain read. ``goal_id`` and
        # ``goal_version`` still say whether it changed since that read.
        conductor["goal"] = _goal_line(record.goal)
    if runtime_fabric_on() and summary:
        from kiro_crew.dashboard.handlers import fabric_work_ledger_read as fabric

        page = fabric.summary_page(state, key, record, items, shown, rows, event_tails, options)
        return web.json_response({"conductor": conductor, **page, **budget})
    payload: dict[str, Any] = {"conductor": conductor, "items": rows, **budget}
    if compact:
        payload["compact"] = True
    elif runtime_fabric_on() and not options.get("batch", True):
        pass  # ``batch=false``, not a tool argument: settle's hold check reads no batch
    else:
        # The whole board, never the filtered rows.
        payload["accept_batch"] = work_ledger.accept_batch(items)
    return web.json_response(payload)


#: What a code channel's ``accept_eval`` answer may carry per item: which item, its
#: verdict, and why one was skipped. Never the bar, the evidence its check printed,
#: or the row facts beside it, since the answer is posted into the channel.
_CHANNEL_ANSWER_FIELDS: tuple[str, ...] = ("id", "verdict", "why")

#: Why a code channel's done item was not evaluated by the gateway.
_UNPLACED_WHY = (
    "its bar is read relative to a working directory (a pull request with no repo, "
    "or a relative file path); record the repo or an absolute path, then ask again"
)


def _bar_is_placed(accept: Any) -> bool:
    """Whether *accept* names everything it checks without a working directory."""
    if not isinstance(accept, dict):
        return True  # the evaluator's own error
    kind = accept.get("kind")
    if kind in ("pr_checks", "pr_merged"):
        return bool(accept.get("repo"))
    if kind == "file":
        path = accept.get("path")
        return not isinstance(path, str) or os.path.isabs(path)
    return True


async def api_work_ledger_accept_eval(request: web.Request) -> web.Response:
    """GET /api/work-ledger/accept-eval — a code channel's conductor's ``accept_eval``.

    That conductor reads published fields only (a derived ``state``, no ``status``
    and no bars), so an evaluation of its own read would call open work "already
    done". The gateway evaluates the stored bars instead, through the tool's own
    evaluator (``mcp_work._accept_eval``: the same selection, path screen and kinds),
    and answers with :data:`_CHANNEL_ANSWER_FIELDS` alone. ``item_id`` narrows it to
    one item. Any other caller evaluates its own full read and is refused here.
    """
    key, refusal = await _caller_key(request, "work_ledger_accept_eval")
    if refusal is not None:
        return refusal
    assert key is not None
    if not _code_channel_caller(request):
        return _refuse_403(
            "not_code_channel",
            "Only a Slack code channel's conductor is evaluated here; call accept_eval, "
            "which evaluates your own ledger read.",
        )
    item_id = request.query.get("item_id")
    if set(request.query) - {"item_id"} or (item_id is not None and not 0 < len(item_id) <= 64):
        return _refuse_400(work_ledger.CODE_INVALID_VALUE, "expected only item_id", "item_id")
    async with _board_lock(key):
        _record, lrefusal = await _own_ledger(key, "work_ledger_accept_eval")
        if lrefusal is not None:
            return lrefusal
        dirty = await _refuse_if_dirty(key, key, "work_ledger_accept_eval")
        if dirty is not None:
            return dirty
        items = await asyncio.to_thread(work_ledger.list_work_items, key)
    from kiro_crew import mcp_work, work_verify

    batch = work_ledger.accept_batch(items)
    rows = [item.to_dict() for item in items]
    # The gateway's working directory is not the channel's worktree, so an item the
    # selection hands the evaluator whose bar leans on one (a PR with no repo, a
    # relative file path) is skipped with that reason rather than judged against the
    # wrong directory.
    chosen, _ = work_verify.select_done({"items": rows, "accept_batch": batch}, item_id)
    unplaced = [entry["id"] for entry in chosen if not _bar_is_placed(entry.get("accept"))]
    board = {
        "items": [row for row in rows if row.get("item_id") not in unplaced],
        "accept_batch": {"items": [e for e in batch["items"] if e["id"] not in unplaced]},
    }
    args = {} if item_id is None else {"item_id": item_id}
    if item_id is not None and item_id in unplaced:
        document: dict[str, Any] = {"results": []}
    else:
        # Off the loop: the evaluator runs ``gh`` and stats files.
        document = json.loads(await asyncio.to_thread(mcp_work._accept_eval, args, board))
    document.setdefault("skipped", []).extend(
        {"id": unplaced_id, "why": _UNPLACED_WHY}
        for unplaced_id in unplaced
        if item_id is None or unplaced_id == item_id
    )
    if why := _contained_channel_caller(request, request.headers.get("X-Session-Key", "")):
        _audit(key, "work_ledger_accept_eval", "denied", resources="channel_agent_block_post_read")
        return _refuse_403(
            "channel_session",
            f"This session's audience changed while its ledger was being evaluated: {why}.",
        )
    answer: dict[str, Any] = {
        name: [
            {field: row[field] for field in _CHANNEL_ANSWER_FIELDS if field in row}
            for row in document.get(name) or []
            if isinstance(row, dict)
        ]
        for name in ("results", "skipped")
    }
    if "error" in document:
        answer["error"] = "the evaluator could not read the ledger's bars"
    for name in ("truncated", "omitted"):
        if name in document:
            answer[name] = document[name]
    answer["published_fields_only"] = True
    _audit(key, "work_ledger_accept_eval", "ok", resources=f"{len(answer['results'])} result(s)")
    return web.json_response(answer)


def _row_with_flags(
    state: DashboardState,
    item: work_ledger.WorkItem,
    *,
    conductor_alive: bool,
    patrolled: bool,
    report_undelivered: dict[str, str] | None = None,
    board: str = "",
    remote_live: tuple[bool, bool] | None = None,
    ask_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """One item as a read row, with the flags the store derives at read time.

    A function rather than four lines inlined per caller because the read route and
    the wake snapshot both publish these flags and must publish the SAME ones: a
    snapshot that said a worker was alive while the route called it stale would be a
    second opinion on the one question a conductor acts on.

    ``report_undelivered`` is ``{"tool", "at"}`` while the worker's last
    ``work_report`` / ``work_brief`` call failed before reaching the ledger (the
    harness could not resolve it) and none has got through since, else ``None``
    (:func:`kiro_crew.work_ledger.read_undelivered`, read by the caller
    off the event loop). It is what tells "couldn't send its report" apart from a
    worker that went quiet.

    Liveness is read straight off the dashboard's own slot table rather than over
    HTTP: every caller runs in the process that owns it. ``orphaned`` asks whether
    the CONDUCTOR's slot is still open and ``stale`` whether the WORKER's is -- the
    conjunction with the staleness window is what keeps a worker in a thirty-minute
    build from being flagged.

    ``acceptance_concrete`` says why an item is (or is not) in ``accept_batch``.
    Without it a conductor sees an item it dispatched simply missing from the batch
    and has no way to tell "bar not filled in yet" from "the read dropped it".

    ``unpatrolled`` marks an open item whose conductor holds no active work-ledger
    watch -- nobody is reading its reports -- and ``patrolled`` is that one read for
    the whole board, passed in rather than re-read per item.

    ``pending_overdue`` marks an item whose acceptance has read ``pending`` past the
    budget, so the conductor stops polling it and asks the user.

    ``awaits_person`` is the Board's own test (``work_ledger_board.awaits_person``)
    over *ask_events*, the item's event tail as the Board reads it: the conductor's
    ``ask`` still stands and the worker's turn is not running. It is what tells an
    ask passed to a person apart from a report nobody answered. With no
    *ask_events* (an item with no ``ask``) it is ``False``.
    """
    row = item.to_dict()
    row["orphaned"] = work_ledger.is_orphaned(item, conductor_slot_exists=conductor_alive)
    # A terminal item is never stale (``is_stale``), so its worker's liveness is not
    # read: the board keeps every closed item, and these reads run on the event loop.
    row["stale"] = False
    row["awaits_person"] = False
    if not item.is_terminal:
        running, closed, looping, held = work_ledger.item_liveness(
            board,
            item,
            running=lambda k: _slot_running(state, k),
            closed=lambda k: _slot_closed(state, k),
            looping=_slot_looping,
            held=_slot_loop_held,
            remote=remote_live if item.worker_instance_id else None,
        )
        pending = (
            False
            if item.worker_instance_id
            else _slot_pending(state, item.worker_session_key or "")
        )
        row["stale"] = work_ledger.is_stale(
            item,
            worker_running=running or pending,
            worker_closed=closed,
            worker_looping=looping,
            worker_loop_held=held,
        )
        if ask_events is not None:
            from kiro_crew.dashboard.handlers import work_ledger_board

            worker_key = item.worker_session_key or ""
            row["awaits_person"] = work_ledger_board.awaits_person(
                item,
                ask_events,
                running=(
                    running if item.worker_instance_id else _slot_turn_running(state, worker_key)
                ),
            )
    row["acceptance_concrete"] = work_ledger.is_acceptance_concrete(item.acceptance)
    row["unpatrolled"] = item.state == "open" and not patrolled
    row["pending_overdue"] = work_ledger.is_pending_overdue(item)
    row["report_undelivered"] = report_undelivered
    return row


#: Why a code channel's conductor reads less than a dashboard conductor does.
_PUBLISHED_NOTE = (
    "This session is a Slack code channel, and what it reads is posted there, so "
    "the ledger answers with the published fields only: the first line of the goal, "
    "and each item's title, state, the first line of its worker's report, its "
    "branch, its PR and CI state. Acceptance bars, decisions and event tails stay "
    "in the dashboard."
)


def _published_payload(
    record: work_ledger.ConductorRecord | None,
    items: list[tuple[work_ledger.WorkItem, bool]],
) -> dict[str, Any]:
    """A ledger read (or a record reply) as a code channel's conductor may see it.

    Built from ``session_control.published_item_fields`` and nothing else, so the
    rule for what reaches a code channel lives in ONE place. The conductor header
    keeps its counters and the goal's first line (``session_control.published_goal``).
    """
    conductor: dict[str, Any] = {}
    if record is not None:
        conductor = {
            "round": record.round,
            "depth": record.depth,
            "goal_items_used": record.goal_items_used,
            "goal": session_control.published_goal(record.goal),
        }
    return {
        "conductor": conductor,
        "items": [
            session_control.published_item_fields(item, stale=stale) for item, stale in items
        ],
        "compact": True,
        "published_fields_only": True,
        "note": _PUBLISHED_NOTE,
    }


#: The most characters of the goal a compact or one-item read carries.
_GOAL_LINE_MAX = 200


def _goal_line(goal: str) -> str:
    """*goal*'s first line, at most :data:`_GOAL_LINE_MAX` characters, ending in an
    ellipsis when anything was left out (a later line or the rest of this one)."""
    text = str(goal or "").strip()
    line = (text.splitlines() or [""])[0].rstrip()
    if len(line) > _GOAL_LINE_MAX:
        return line[: _GOAL_LINE_MAX - 1].rstrip() + "\u2026"
    return line + "\u2026" if line != text else line


#: The fields a ``compact=true`` row carries: what a patrol cycle reads to decide
#: who moves next, the derived flags included, and nothing that is a
#: document in its own right (``acceptance``, ``artifacts``, the events).
_COMPACT_ROW_FIELDS: tuple[str, ...] = (
    "item_id",
    "title",
    "state",
    "created_at",
    "status",
    "reason",
    "summary",
    "decision",
    "verdict",
    "pr",
    "worker_session_key",
    "last_report_at",
    "orphaned",
    "stale",
    "awaits_person",
    "acceptance_concrete",
    "unpatrolled",
    "pending_overdue",
    "report_undelivered",
)

#: Query-string spellings of ``compact``. ``true`` / ``false`` is what the tool
#: layer sends.
_QUERY_TRUE = frozenset({"1", "true", "yes", "on"})
_QUERY_FALSE = frozenset({"0", "false", "no", "off"})


def _read_options(
    request: web.Request,
) -> tuple[dict[str, Any], None] | tuple[None, web.Response]:
    """The read's query parameters, validated against ``WORK_LEDGER_READ_SCHEMA``.

    A query string carries only text, so ``events`` and ``compact`` are coerced to
    the schema's types first; the rest is the schema's own check, the same one the
    tool layer applies. An unknown or empty parameter is refused rather than
    ignored: a filter that silently did not apply would hand back the whole board
    as if it were the narrowed one.
    """
    if runtime_fabric_on():
        from kiro_crew.dashboard.handlers import fabric_work_ledger_read as fabric

        return fabric.read_options(request)
    raw: dict[str, Any] = {}
    for name in request.query:
        value = request.query.get(name, "")
        if value == "":
            return None, _refuse_400(
                work_ledger.CODE_INVALID_VALUE, f"{name}: expected a value", name
            )
        if name == "events":
            try:
                raw[name] = int(value)
            except ValueError:
                return None, _refuse_400(
                    work_ledger.CODE_INVALID_VALUE, "events: expected an integer", "events"
                )
        elif name == "compact":
            lowered = value.strip().lower()
            if lowered not in _QUERY_TRUE | _QUERY_FALSE:
                return None, _refuse_400(
                    work_ledger.CODE_INVALID_VALUE, "compact: expected true or false", "compact"
                )
            raw[name] = lowered in _QUERY_TRUE
        else:
            raw[name] = value
    try:
        cleaned = validate_tool_args(raw, WORK_LEDGER_READ_SCHEMA)
    except ValidationError as exc:
        # An unknown key is a wrong VALUE for the query; the store-code mapping
        # reads the field name and would call a stray ``status=`` an
        # ``invalid_status``.
        unknown = "unknown field" in (exc.message or "")
        code = work_ledger.CODE_INVALID_VALUE if unknown else _validation_code(exc)
        return None, _refuse_400(code, str(exc), exc.field)
    since = cleaned.get("since")
    if since is not None:
        moment = work_ledger.parse_stamp(since)
        if moment is None:
            return None, _refuse_400(
                work_ledger.CODE_INVALID_VALUE, "since: expected an ISO-8601 timestamp", "since"
            )
        cleaned["since"] = moment
    return cleaned, None


def _reads_open_board(options: dict[str, Any]) -> bool:
    """Whether a read with *options* returns every open item of the board.

    True for an unfiltered read and for ``state=open``, the read the patrol makes:
    the board's health counts are over its open items, which such a read keeps.
    """
    return (
        options.get("item_id") is None
        and options.get("since") is None
        and options.get("state") in (None, "open")
    )


def _passes_filters(item: work_ledger.WorkItem, options: dict[str, Any]) -> bool:
    """Whether *item* survives the read's ``item_id`` / ``state`` / ``since`` filters.

    ``since`` is judged on the newest of ``created_at``, ``last_report_at`` and
    ``closed_at``, so it answers "what moved since my last cycle" from the item's
    own fields, without reading any event log.
    """
    item_id = options.get("item_id")
    if item_id is not None and item.item_id != item_id:
        return False
    state = options.get("state")
    if state is not None and item.state != state:
        return False
    since = options.get("since")
    if since is not None:
        stamps = [
            parsed
            for parsed in (
                work_ledger.parse_stamp(value)
                for value in (item.created_at, item.last_report_at, item.closed_at)
                if value
            )
            if parsed is not None
        ]
        if not stamps or max(stamps) < since:
            return False
    return True


#: Events returned per item. The log is append-only and capped at 200 per item,
#: so an unbounded slice would eventually be the largest thing in a conductor's
#: context — the opposite of what a patrol cycle needs. Newest kept, oldest
#: dropped, which is the slice ``read_events``' own ``limit`` already applies.
_MAX_EVENT_TAIL = 20


def _remote_dispatch_on() -> bool:
    """``work_ledger.remote_dispatch``, read on every call. Blocking; fails closed."""
    from kiro_crew.remote_dispatch import remote_dispatch_enabled

    return remote_dispatch_enabled()


def _remote_row_fields(key: str, item: work_ledger.WorkItem) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers.remote_ingest import remote_row_fields

    return remote_row_fields(key, item)


def _tail_events(key: str, item_id: str, limit: int) -> list[work_ledger.WorkEvent]:
    """The newest *limit* events for one item. ``limit`` is keyword-only downstream."""
    return work_ledger.read_events(key, item_id, limit=limit)


def _slot_running(state: DashboardState, key: str) -> bool:
    """Whether positive evidence says *key* executes work now."""
    return session_known_execution_active(session_activity_for_key(state, key))


def _slot_pending(state: DashboardState, key: str) -> bool:
    """Whether current or queued work prevents *key* from being stale."""
    return session_work_pending(session_activity_for_key(state, key))


def _slot_turn_running(state: DashboardState, key: str) -> bool:
    """Whether *key* has an actual model turn, not background work or admission."""
    return "turn" in session_activity_for_key(state, key)


def _slot_closed(state: DashboardState, key: str) -> bool:
    """Whether *key*'s slot is GONE, read the way the work-ledger wake gate reads it.

    ``is_stale`` skips its window for a worker that reported and then closed, and the
    badge must agree with the gate that wakes the conductor: one resolver,
    :func:`ledger_wake.worker_closed`, answers both. It counts a slot being built, an
    unrestored key and any key during a restore as open, so the badge cannot report a
    live worker as gone, and anything unreadable answers False.
    """
    return ledger_wake.worker_closed(state, key)


def _slot_looping(key: str) -> bool:
    """Whether *key*'s session holds an active loop, read the way the wake gate reads it.

    One resolver, :func:`ledger_wake.worker_looping`, answers both the badge and the
    stall wake, so a worker waiting inside its own monitor loop reads the same on
    both. No auto-nudge service, or anything unreadable, answers False.
    """
    from kiro_crew.autonudge import get_instance

    return ledger_wake.worker_looping(get_instance(), key)


def _slot_loop_held(key: str) -> bool:
    """Whether *key*'s session holds an active loop that cannot fire, as the wake gate reads it."""
    from kiro_crew.autonudge import get_instance

    return ledger_wake.worker_loop_held(get_instance(), key)


def worker_holds_open_item(slot_key: str) -> bool:
    """Whether *slot_key* is a worker bound to an OPEN item that names it back. BLOCKING.

    For the slot-retention paths (the open-tab restore budget and the idle
    sweep), which must not leave a worker without its tab: the wake gate reads a
    worker with no slot as closed. The key is the slot's own name, resolved by
    the server, never by a caller. Both spellings are asked, because a binding
    is filed under the ledger's folded key. Any read that fails answers True: an
    unknown binding must not cost a worker its tab.
    """
    try:
        for candidate in dict.fromkeys((slot_key, session_ledger.ledger_key(slot_key))):
            binding = work_ledger.read_binding(candidate, strict=True)
            if binding is None:
                continue
            item = work_ledger.read_work_item(*binding, strict=True)
            if item is not None and not item.is_terminal and item.worker_session_key == candidate:
                return True
    except Exception:  # noqa: BLE001 - unreadable binding means keep the tab
        logger.debug("work-ledger binding read failed for %s", slot_key, exc_info=True)
        return True
    return False


def _find_slot(state: DashboardState, key: str):
    if not key:
        return None
    for candidate in (key, f"dashboard_{key}"):
        try:
            slot = state.get_slot(candidate)
        except Exception:  # pragma: no cover - a slot-table read must not fail a read
            logger.debug("slot lookup failed for %s", candidate, exc_info=True)
            continue
        if slot is not None:
            return slot
    return None


def _conductor_slot_open(state: DashboardState, key: str) -> bool:
    """Whether the conductor *key* (a ledger key) still has an open slot.

    :func:`_slot_open` answers for a dashboard tab, whose slot key is the ledger key
    (or its ``dashboard_`` spelling). An owner-DM channel conductor's tab is named by
    its key's filename fold and linked to the channel key, which is the key its MCP
    process presents and its board is filed under; ``caller_slot_key`` is the
    resolver every session-control verb uses to find a caller's slot, and it finds
    that tab. Anything unreadable answers False, as :func:`_slot_open` does.
    """
    if _slot_open(state, key):
        return True
    if not key:
        return False
    try:
        return bool(session_control.caller_slot_key(state, key))
    except Exception:  # pragma: no cover - a slot-table read must not fail a read
        logger.debug("conductor slot lookup failed for %s", key, exc_info=True)
        return False


def _slot_open(state: DashboardState, key: str) -> bool:
    """Whether *key* still names an open slot. A blank key is never alive."""
    if not key:
        return False
    try:
        return state.get_slot(key) is not None or state.get_slot(f"dashboard_{key}") is not None
    except Exception:  # pragma: no cover - a slot-table read must not fail a read
        logger.debug("slot liveness read failed for %s", key, exc_info=True)
        return False
