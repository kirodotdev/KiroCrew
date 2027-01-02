"""The ``[needs you]`` list: the open work items that wait on their conductor.

Two cases, the two that a wake names only once. A ``stale`` item has a worker
that went quiet (:func:`kiro_crew.work_ledger.is_stale`); its stall wakes the
conductor once per episode. An ``unanswered`` item has a ``blocked``,
``question`` or ``done`` report the conductor has not answered
(:func:`is_unanswered`, by the Board's own answer rule); its report woke the conductor
once, and nothing flags it after that. A conductor busy with other work when
that one wake landed would otherwise have no reminder that the item is still
waiting.

The patrol turn and the heartbeat both carry the list, every time, for as long
as an item stays on it. The patrol copy is STRUCTURAL ONLY (id, case, age,
status, worker state, pull request number), for the reason
:func:`kiro_crew.ledger_wake.wake_brief` gives. Only the heartbeat, a hidden
turn built for the conductor's own thread, carries titles.

Every reader here is blocking IO and TOTAL: a failure answers ``""``, which
leaves the turn exactly as it was without the list.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

#: How many rows one turn shows. The oldest come first; the rest are counted.
MAX_ROWS = 8

#: How much of a title the heartbeat shows.
_TITLE_CHARS = 80

STALE = "stale"
UNANSWERED = "unanswered"

_Resolver = Callable[[str], bool]


@dataclass(frozen=True)
class Row:
    """One open item on the list."""

    item_id: str
    case: str
    #: Seconds the item has waited, or ``None`` when its stamp is unreadable.
    age_secs: float | None
    status: str
    worker: str
    pr: int | None
    title: str
    #: ``stopped_by=person`` or ``closed_by=person`` (:mod:`kiro_crew.worker_ended`).
    ended_by_person: str = ""


def rows(
    conductor_key: str,
    *,
    running: _Resolver,
    closed: _Resolver,
    looping: _Resolver | None = None,
    held: _Resolver | None = None,
    failing: _Resolver | None = None,
    reporting: _Resolver | None = None,
    now: datetime | None = None,
) -> list[Row]:
    """Every open item of *conductor_key*'s ledger that waits on it, oldest first.

    The resolvers are the ones the work-ledger probe passes, so the list and the
    stall wake agree on who is running. Every "answered" and "waits on a person"
    decision is the Board's own function over the Board's event tail
    (``work_ledger_board.answered_since_report``, ``ask_stands``, ``awaits_person``),
    so the list and the Board never disagree; an item whose worker session is closed
    is never exempt as waiting on a person. *failing*
    is the patrol floor's loop-failure check (``ledger_wake.worker_loop_failing``):
    a ``done`` whose worker loop is failing is not an ordinary merge wait.
    *reporting* is ``ledger_wake.worker_loop_can_report``: a ``done`` whose worker
    loops only in its person-wait hold is not one either, as nothing reads the merge.
    """
    from kiro_crew import work_ledger, worker_ended
    from kiro_crew.dashboard.handlers import work_ledger_board

    if runtime_fabric_on():
        from kiro_crew.undelivered_look_fabric import Listed  # noqa: PLC0415 -- on only

        listed: Any = Listed()
    moment = now or datetime.now().astimezone()
    found: list[Row] = []
    for item in work_ledger.list_work_items(conductor_key):
        if item.is_terminal:
            continue
        is_running, is_closed, is_looping, is_held = work_ledger.item_liveness(
            conductor_key, item, running=running, closed=closed, looping=looping, held=held
        )
        tail = _event_tail(conductor_key, item)
        waits_on_person = not is_closed and work_ledger_board.awaits_person(
            item, tail, running=is_running
        )
        is_failing = (
            failing is not None
            and not item.worker_instance_id
            and bool(failing(item.worker_session_key or ""))
        )
        is_reporting = is_looping and (
            reporting is None
            or bool(item.worker_instance_id)
            or bool(reporting(item.worker_session_key or ""))
        )
        if is_unanswered(conductor_key, item, tail) and not _merge_wait(
            item, closed=is_closed, looping=is_reporting, held=is_held, failing=is_failing
        ):
            case, since = UNANSWERED, work_ledger._report_clock(item) or ""
        elif not waits_on_person and work_ledger.is_stale(
            item,
            worker_running=is_running,
            worker_closed=is_closed,
            worker_looping=is_looping,
            worker_loop_held=is_held,
            not_started=bool(
                (listed if runtime_fabric_on() else work_ledger).not_started_at(conductor_key, item)
            ),
            now=moment,
        ):
            case, since = STALE, work_ledger.quiet_since(item, wake=not is_held)
        else:
            continue
        ended = worker_ended.by_person(item) if not is_running else None
        found.append(
            Row(
                item_id=item.item_id,
                case=case,
                age_secs=_age(since, moment),
                status=item.status or "none",
                worker=_worker_state(is_running, is_closed, is_looping),
                pr=item.pr,
                title=item.title,
                ended_by_person=ended.field if ended is not None else "",
            )
        )
    # Unreadable age sorts first: it cannot be shown to be young.
    found.sort(key=lambda row: -(row.age_secs if row.age_secs is not None else float("inf")))
    return found


def block_for_thread(slot_key: str, *, titles: bool, service: Any = None) -> str:
    """:func:`block_for` for the ledger *slot_key*'s own thread conducts. TOTAL.

    The reader for a turn that is not a work-ledger watch's own (the heartbeat, a
    plain loop on the thread): the ledger is the thread's own
    (``session_ledger.ledger_key``), never a supplied key. Blocking IO.
    """
    from kiro_crew import session_ledger

    try:
        key = session_ledger.ledger_key(slot_key)
    except Exception:
        return ""
    return block_for(key, titles=titles, service=service)


def is_unanswered(conductor_key: str, item: Any, events: list[dict] | None = None) -> bool:
    """Whether *item*'s last report waits on the CONDUCTOR, who has not answered it.

    The other half of ``work_ledger.is_stale``, which flags a silent WORKER: a
    ``blocked``, ``question`` or ``done`` report the Board does not count as answered
    (``work_ledger_board.answered_since_report``: a ``decide``, or a ``decision`` or a
    person's ``steer`` after it), and for a ``done`` no verdict either. An ``ask``
    relayed to a person answers it for now while the Board says it still stands
    (``work_ledger_board.ask_stands``: no report and no person's ``steer`` after
    it). Never for a terminal item. *events* is the item's event tail when the caller has read it.
    Blocking IO.
    """
    if item.is_terminal or not item.last_report_at:
        return False
    if item.status not in ("blocked", "question", "done"):
        return False
    if item.status == "done" and item.verdict:
        return False
    from kiro_crew.dashboard.handlers import work_ledger_board

    tail = _event_tail(conductor_key, item) if events is None else events
    if work_ledger_board.ask_stands(item, tail):
        return False
    return not work_ledger_board.answered_since_report(item, tail)


def _event_tail(conductor_key: str, item: Any) -> list[dict]:
    """*item*'s newest events as the Board reads them, or ``[]`` when unreadable."""
    from kiro_crew.dashboard.handlers import work_ledger_board

    try:
        tail = work_ledger_board._tail_events(
            conductor_key, item.item_id, work_ledger_board._MAX_EVENT_TAIL
        )
    except Exception:
        logger.debug("needs-you list: no event tail for %s", item.item_id, exc_info=True)
        return []
    return [event.to_dict() for event in tail]


def render(found: list[Row], *, titles: bool) -> str:
    """The list as turn text, or ``""`` when nothing waits."""
    if not found:
        return ""
    count = len(found)
    noun = "item waits" if count == 1 else "items wait"
    lines = [f"[needs you] {count} open {noun} on you, oldest first:"]
    for row in found[:MAX_ROWS]:
        lines.append(_line(row, titles=titles))
    if count > MAX_ROWS:
        lines.append(f"+{count - MAX_ROWS} more: read them with work_ledger_read.")
    lines.append(
        "For a stale row, read its pull request and the worker's last lines, then "
        "steer it, dispatch it again or close it. For an unanswered row, decide, rule "
        "on it or ask the user. Do it in this turn. This list comes back every turn "
        "until the item leaves it."
    )
    if any(row.ended_by_person for row in found):
        lines.append(
            "A person ended the work of a row with by=person (ended_by_person in "
            "work_ledger_read): ask that person before you send its work again."
        )
    return "\n".join(lines)


def block_for(conductor_key: str, *, titles: bool, service: Any = None) -> str:
    """The rendered list for *conductor_key*, read with *service*'s resolvers. TOTAL.

    *service* is the running auto-nudge service; omitted, the process's own is
    used. With no service there is no one to ask who is running, and guessing
    would flag every quiet worker, so the answer is ``""``.
    """
    if not conductor_key:
        return ""
    try:
        from kiro_crew import ledger_wake

        if service is None:
            from kiro_crew.autonudge import get_instance

            service = get_instance()
        if service is None:
            return ""
        return render(
            rows(
                conductor_key,
                running=service._worker_running,
                closed=service._worker_closed,
                looping=service._worker_looping,
                held=service._worker_loop_held,
                failing=lambda key: ledger_wake.worker_loop_failing(service, key),
                reporting=lambda key: ledger_wake.worker_loop_can_report(service, key),
            ),
            titles=titles,
        )
    except Exception:
        logger.debug("needs-you list for %s could not be read", conductor_key, exc_info=True)
        return ""


def _line(row: Row, *, titles: bool) -> str:
    parts = [f"- {row.item_id}"]
    if titles and row.title:
        title = " ".join(row.title.split())
        if len(title) > _TITLE_CHARS:
            title = title[: _TITLE_CHARS - 3] + "..."
        parts.append(f'"{title}"')
    parts.append(f"{row.case} {_age_text(row.age_secs)}")
    parts.append(f"status={row.status}")
    parts.append(f"worker={row.worker}")
    if row.ended_by_person:
        parts.append(row.ended_by_person)
    if row.pr:
        parts.append(f"pr=#{row.pr}")
    return " ".join(parts)


def _merge_wait(
    item: Any, *, closed: bool, looping: bool, held: bool, failing: bool = False
) -> bool:
    """Whether *item* is a ``done`` whose worker still holds a loop that will report.

    Such a worker is watching its pull request and will report the merge, so a
    ``done`` with no verdict yet is the ordinary wait, the same one the patrol
    floor check stays quiet for. A failing loop is not: the floor wakes for it.
    """
    return item.status == "done" and looping and not held and not closed and not failing


def _worker_state(running: bool, closed: bool, looping: bool) -> str:
    if closed:
        return "closed"
    if running:
        return "running"
    return "looping" if looping else "idle"


def _age(since: str, now: datetime) -> float | None:
    from kiro_crew import work_ledger

    stamp = work_ledger.parse_stamp(since) if since else None
    if stamp is None:
        return None
    try:
        return max(0.0, (now - stamp).total_seconds())
    except TypeError:
        return None


def _age_text(secs: float | None) -> str:
    if secs is None:
        return "age unknown"
    minutes = int(secs // 60)
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h"
    return f"{hours // 24}d"
