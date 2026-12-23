"""The board summary and the ``batch`` read option the runtime fabric adds to ``work_ledger_read``.

``summary=true``: counts for the whole board and one page of the rows that need the
conductor (``work_board_summary``), built from the compact rows plus the open items'
event tails for the person-steer flag. ``limit`` pages it; ``batch=false`` (not a
tool argument) leaves ``accept_batch`` out. Loaded only with the runtime fabric on:
``work_ledger_read`` reads the switch and imports this module in its on branch. It
reads the read module's names through the ``work_ledger`` facade.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew import work_board_summary
from kiro_crew.dashboard import work_dispatch_batch
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.validation import WORK_LEDGER_READ_SCHEMA, ValidationError, validate_tool_args

#: The store, read through the facade: only the two phase-2 seams import it.
work_ledger = routes.work_ledger


def summary_asked(options: dict[str, Any]) -> bool:
    """Whether the read asked for the board summary."""
    return bool(options.get("summary", False))


def open_tails(
    key: str, shown: list[work_ledger.WorkItem]
) -> dict[str, list[work_ledger.WorkEvent]]:
    """The newest steer or decision and the newest report of each open shown item, in
    order, from its whole kept log. BLOCKING.

    What ``work_board_summary.steer_pending`` and :func:`_handed_back` read; a display
    tail would lose a steer behind the reports filed after it. Open items only: a steer on
    a closed item asks nothing of anyone.
    """

    def newest(item_id: str) -> list[work_ledger.WorkEvent]:
        answers = ("steer", "decision")
        kept: dict[bool, work_ledger.WorkEvent] = {}
        for event in reversed(work_ledger.read_events(key, item_id)):
            if event.kind in answers or event.kind == "report":
                kept.setdefault(event.kind == "report", event)
        return list(kept.values())[::-1]

    return {item.item_id: newest(item.item_id) for item in shown if not item.is_terminal}


def _handed_back(item: work_ledger.WorkItem, tail: list[work_ledger.WorkEvent]) -> bool:
    """Whether *item*'s last report is answered, so its worker holds the next move. The
    order of *tail* settles a decision and a report stamped in the same second."""
    if not item.status or not work_ledger._worker_owns_next_move(item):
        return False
    if item.status not in work_ledger.WAITING_STATUSES:
        return True
    from kiro_crew.dashboard.handlers.work_ledger_board import answered_since_report

    return answered_since_report(item, [event.to_dict() for event in tail])


def _has_queued(state: DashboardState, worker: str) -> bool:
    """Whether a message waits on *worker*'s idle slot (a paused crew's seed)."""
    return bool(getattr(routes._worker_slot(state, worker), "_queue", None))


def summary_page(
    state: DashboardState,
    key: str,
    record: Any,
    items: list[work_ledger.WorkItem],
    shown: list[work_ledger.WorkItem],
    rows: list[dict[str, Any]],
    event_tails: dict[str, list[work_ledger.WorkEvent]],
    options: dict[str, Any],
) -> dict[str, Any]:
    """One summary page of the board (``work_board_summary.build``)."""
    # Whether each open item's worker has a turn running or queued: an item with
    # no report and no such turn is one nobody is working on yet.
    active = {
        item.item_id: bool(
            item.worker_session_key
            and (
                routes._slot_running(state, item.worker_session_key)
                or routes._slot_pending(state, item.worker_session_key)
                or _has_queued(state, item.worker_session_key)
            )
        )
        for item in shown
        if not item.is_terminal and not item.worker_instance_id
    }
    starting = work_dispatch_batch.queued_item_ids(key)
    # Open, bound or not: a bound item's kept reason is a seed that was not delivered.
    open_ids = {i.item_id for i in items if not i.is_terminal}
    closed = frozenset(i.item_id for i in items if i.is_terminal)
    # The compact row has no ``fails``, which a listed row carries, nor whose move is next.
    rows = [
        {
            **row,
            "fails": item.fails,
            "handed_back": _handed_back(item, event_tails.get(item.item_id, [])),
        }
        for item, row in zip(shown, rows, strict=True)
    ]
    return work_board_summary.build(
        rows,
        event_tails,
        active=active,
        starting=starting,
        limit=int(options.get("limit", work_board_summary.DEFAULT_PAGE)),
        after=options.get("after"),
        created_total=record.created_total,
        board_total=len(items),  # a filter hides items; it does not lose them
    ) | work_dispatch_batch.unfinished(key, open_ids - starting, closed)


def read_options(
    request: web.Request,
) -> tuple[dict[str, Any], None] | tuple[None, web.Response]:
    """The read's query parameters, validated against ``WORK_LEDGER_READ_SCHEMA``.

    The fabric's copy of ``work_ledger_read._read_options``: it also takes ``limit``,
    ``summary`` and ``batch``. A query string carries only text, so ``events`` and ``compact`` are coerced to
    the schema's types first; the rest is the schema's own check, the same one the
    tool layer applies. An unknown or empty parameter is refused rather than
    ignored: a filter that silently did not apply would hand back the whole board
    as if it were the narrowed one.
    """
    raw: dict[str, Any] = {}
    for name in request.query:
        value = request.query.get(name, "")
        if value == "":
            return None, routes._refuse_400(
                work_ledger.CODE_INVALID_VALUE, f"{name}: expected a value", name
            )
        if name in ("events", "limit"):
            try:
                raw[name] = int(value)
            except ValueError:
                return None, routes._refuse_400(
                    work_ledger.CODE_INVALID_VALUE, f"{name}: expected an integer", name
                )
        elif name in ("compact", "summary", "batch"):
            lowered = value.strip().lower()
            if lowered not in routes._QUERY_TRUE | routes._QUERY_FALSE:
                return None, routes._refuse_400(
                    work_ledger.CODE_INVALID_VALUE, f"{name}: expected true or false", name
                )
            raw[name] = lowered in routes._QUERY_TRUE
        else:
            raw[name] = value
    # Not a tool argument: settle's hold check reads one item's events without it.
    batch = raw.pop("batch", True)
    try:
        cleaned = validate_tool_args(raw, WORK_LEDGER_READ_SCHEMA)
    except ValidationError as exc:
        # An unknown key is a wrong VALUE for the query; the store-code mapping
        # reads the field name and would call a stray ``status=`` an
        # ``invalid_status``.
        unknown = "unknown field" in (exc.message or "")
        code = work_ledger.CODE_INVALID_VALUE if unknown else routes._validation_code(exc)
        return None, routes._refuse_400(code, str(exc), exc.field)
    since = cleaned.get("since")
    if since is not None:
        moment = work_ledger.parse_stamp(since)
        if moment is None:
            return None, routes._refuse_400(
                work_ledger.CODE_INVALID_VALUE, "since: expected an ISO-8601 timestamp", "since"
            )
        cleaned["since"] = moment
    cleaned["batch"] = batch
    return cleaned, None
