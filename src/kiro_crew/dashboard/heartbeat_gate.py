"""The Heartbeat's wake gate: a Heartbeat runs the model only when the Bot's state changed.

:func:`goal_reminder.fire` asks :func:`changes` before it builds a Heartbeat wake.
The answer compares a fingerprint of the Bot's own state with the one stored when its
last Heartbeat wake that reached the model (:func:`sent`, :func:`_settle`). Each part is a list of tokens digested
with ``ledger_wake.revision``, the ledger's own digest, over readers that already exist:

* ``goals``: each goal's text and each milestone's text, target and goal links. A
  reading (``current``, ``readings``, ``updated_at``) is progress, not a change.
* ``ledger``: the thread's own work ledger: ``worker_report_revision`` of each item
  whose newest report is one that wakes a conductor (``work_vocab.wake_statuses``).
  ``progress`` and the conductor's own writes are not news.
* ``waits``: ``person_wait_fingerprint`` while every open item waits on a person, so an
  undelivered report or a host-memory change on that work is news too. Only a change
  while the ledger stays in that state counts; entering it is not news.
* ``stalls``: each open item that went stale (its worker quiet or ended with no report)
  and each report that never reached the ledger, once per episode.
* ``owner``: the newest row a person typed into the thread (``HUMAN_TURN_META_KEY``).
* ``due``: each open item's ``wake_at``, and a due ``pending_wake_at`` recheck, once
  its time has passed, so time alone wakes the Bot once per due time.
* ``owed``: each out-of-date Dashboard field, once per stale period, and the
  page-upgrade hint the wake would carry.

What a Heartbeat writes itself (the page refresh scripts, ``key_result_progress``
readings, ``dashboard_write``, its own ledger writes) is read by no part, so a
Heartbeat never wakes itself. Nothing stored (the first Heartbeat in this process)
always wakes.

shortcut: the stored fingerprints live on the running dashboard state, so a gateway
restart costs one extra wake per Bot. Upgrade to a small book under ``agent_panel.panel_dir()``
(as ``page_upgrade`` keeps its notes) if restarts turn out frequent.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

#: The run-log line of a Heartbeat that found nothing changed since its last wake.
UNCHANGED_SKIP = "skipped: nothing changed since the last wake"
#: The one change name of a Heartbeat with nothing stored to compare with.
FIRST = "first"
#: The one change name of a wake the gate does not judge: a Bot thread without the
#: session tools works in small steps, one per wake, so every Heartbeat of it runs.
UNGATED = "ungated"
PARTS = ("goals", "ledger", "waits", "stalls", "owner", "due", "owed")

#: The attribute of the dashboard state that holds what each Bot has seen,
#: ``{slug: {part: [token, ...]}}``: one book per running dashboard, gone with it.
_BOOK_ATTR = "_heartbeat_gate_seen"
#: The wake each Bot was last sent, ``{slug: (fingerprint, landings before it)}``, until
#: the next Heartbeat learns whether that turn reached the model.
_PENDING_ATTR = "_heartbeat_gate_pending"
_LOCK = threading.Lock()
#: How many check-in turns of each Bot thread have landed on the model, ``{slot_key:
#: count}``, counted by the turn's completion (:func:`reached`). A pending wake holds
#: the count from its send; a higher count later means a turn landed after it.
_REACHED: dict[str, int] = {}


def _book(state: Any, attr: str = _BOOK_ATTR) -> dict[str, Any]:
    book = getattr(state, attr, None)
    if not isinstance(book, dict):
        book = {}
        try:
            setattr(state, attr, book)
        except Exception:
            logger.debug("heartbeat gate: the state takes no book", exc_info=True)
    return book


def reached(slot_key: str) -> None:
    """Record that a check-in turn on *slot_key* landed on the model (``chat_turn.
    turn_stats``: a ``goal_checkin`` turn that ended with ``end_turn``, not synthetic).
    Another check-in settles the pending Heartbeat before it starts (:func:`settle`),
    so its landing is never read as the Heartbeat's."""
    with _LOCK:
        _REACHED[slot_key] = _REACHED.get(slot_key, 0) + 1


def _settle(state: Any, slug: str, slot: Any) -> None:
    """Make the wake last sent to Bot *slug* what it has seen, once its turn reached the
    model: a check-in turn on *slot* landed after its dispatch (:func:`reached`). A
    wake that never reached the model (a refused or failed turn) is dropped, so what it
    carried is still news next time."""
    pending = _book(state, _PENDING_ATTR).pop(slug, None)
    if pending is None:
        return
    fingerprint, landed_before = pending
    if _REACHED.get(getattr(slot, "key", ""), 0) > landed_before:
        _book(state)[slug] = fingerprint


def _digest(value: Any) -> str:
    from kiro_crew import ledger_wake

    return ledger_wake.revision({"v": json.dumps(value, sort_keys=True, default=str)})


def goals_part(rec: dict[str, Any]) -> str:
    """The goals and milestones as the owner set them, without any reading."""
    goals = [[g.get("id"), g.get("text")] for g in rec.get("goals") or []]
    krs = [
        [k.get("id"), k.get("text"), k.get("target"), list(k.get("goal_ids") or [])]
        for k in rec.get("key_results") or []
    ]
    return _digest([goals, krs])


def _ledger_parts(slot_key: str, now: datetime) -> dict[str, list[str]]:
    """The ``ledger``, ``waits`` and ``due`` tokens of the ledger *slot_key*'s thread
    conducts. Blocking IO; a ledger that cannot be read has none, like an empty one."""
    from kiro_crew import session_ledger, work_ledger, work_preview
    from kiro_crew.probes import work_ledger as ledger_probe
    from kiro_crew.work_vocab import wake_statuses

    out: dict[str, list[str]] = {"ledger": [], "waits": [], "stalls": [], "due": []}
    try:
        key = session_ledger.ledger_key(slot_key)
        items = work_ledger.list_work_items(key)
    except Exception:
        logger.debug("heartbeat gate: the ledger of %s is unreadable", slot_key, exc_info=True)
        return out
    waking = set(wake_statuses(work_preview.remote_dispatch()))
    for item in items:
        if item.last_report_status in waking:
            out["ledger"].append(ledger_probe.worker_report_revision([item]))
        if item.is_terminal:
            continue
        stamp = work_ledger.parse_stamp(item.wake_at) if item.wake_at else None
        if stamp is not None and stamp <= now:
            out["due"].append(_digest([item.item_id, "wake_at", item.wake_at]))
        if work_ledger.is_recheck_due(item, now=now):
            out["due"].append(_digest([item.item_id, "recheck", item.pending_wake_at]))
    waits = ledger_probe.person_wait_fingerprint(key) if items else None
    if waits:
        out["waits"].append(waits)
    out["stalls"] = _stall_tokens(key, items)
    return out


def _stall_tokens(key: str, items: list[Any]) -> list[str]:
    """One token per open item on the needs-you list (``ledger_attention.rows`` with the
    probe's resolvers: a worker gone quiet or ended with no report, or a report that waits
    on the Bot, such as a ``done`` whose merge watch failed), per case, and per
    report a worker sent that never reached the ledger (``work_ledger.read_undelivered``),
    so each new stall wakes the Bot once. No auto-nudge service: no stale tokens, as
    ``ledger_attention.block_for`` answers then."""
    from kiro_crew import ledger_attention, ledger_wake, work_ledger

    by_id = {item.item_id: item for item in items}
    tokens: list[str] = []
    try:
        from kiro_crew.autonudge import get_instance

        service = get_instance()
        rows = (
            ledger_attention.rows(
                key,
                running=service._worker_running,
                closed=service._worker_closed,
                looping=service._worker_looping,
                held=service._worker_loop_held,
                failing=lambda k: ledger_wake.worker_loop_failing(service, k),
                reporting=lambda k: ledger_wake.worker_loop_can_report(service, k),
            )
            if service is not None
            else []
        )
    except Exception:
        logger.debug("heartbeat gate: no stale rows for %s", key, exc_info=True)
        rows = []
    for row in rows:
        item = by_id.get(row.item_id)
        if item is not None:
            # Keyed by the case too: a ``done`` that turns unanswered once its worker's
            # merge watch fails is news the report fields do not carry.
            tokens.append(
                _digest([item.item_id, row.case, item.worker_session_key, item.last_report_at])
            )
    for item in items:
        if item.is_terminal:
            continue
        try:
            lost = work_ledger.read_undelivered(key, item)
        except Exception:
            lost = None
        if isinstance(lost, dict):
            tokens.append(_digest([item.item_id, "undelivered", lost.get("at")]))
    return sorted(tokens)


def owner_part(slot: Any) -> list[str]:
    """The newest row a person typed into *slot*'s thread, as one token, or none."""
    from kiro_crew.history_schema import HUMAN_TURN_META_KEY, is_retracted_steer_row

    try:
        rows = slot.sidebar_messages() if slot is not None else []
    except Exception:
        logger.debug("heartbeat gate: the thread's rows are unreadable", exc_info=True)
        return []
    for row in reversed(rows or []):
        if not isinstance(row, dict) or row.get("role") != "user":
            continue
        meta = row.get("meta")
        if not (isinstance(meta, dict) and meta.get(HUMAN_TURN_META_KEY) is True):
            continue
        if is_retracted_steer_row(row):
            continue
        return [_digest([row.get("ts"), row.get("id"), row.get("content")])]
    return []


def owed_part(slug: str, member: str, upgrade: str) -> list[str]:
    """The work the Dashboard page owes: each out-of-date field with the write it went
    stale from (``dashboard_agentic.member_stale_state``), so one stale period is one
    token, and the page-upgrade hint *upgrade* when the wake carries one. A page with no
    warm fold has no token: the gate schedules no backfill."""
    from kiro_crew import dashboard_agentic

    try:
        fields, _line = dashboard_agentic.member_stale_state(slug, member, prime=False)
    except Exception:
        logger.debug("heartbeat gate: no stale fields for %r", slug, exc_info=True)
        fields = []
    tokens = [_digest(["stale", name, at]) for name, at in fields]
    if upgrade:
        tokens.append(_digest(["upgrade", upgrade]))
    return sorted(tokens)


def fingerprint(
    rec: dict[str, Any], slot_key: str, slot: Any, *, slug: str, member: str, upgrade: str = ""
) -> dict[str, list[str]]:
    """Each part of the gate's fingerprint by name, as a list of tokens. Blocking IO. TOTAL."""
    parts = _ledger_parts(slot_key, datetime.now().astimezone())
    return {
        "goals": [goals_part(rec)],
        "ledger": sorted(parts["ledger"]),
        "waits": parts["waits"],
        "stalls": parts["stalls"],
        "owner": owner_part(slot),
        "due": sorted(parts["due"]),
        "owed": owed_part(slug, member, upgrade),
    }


def settle(state: Any, slug: str, slot: Any) -> None:
    """:func:`_settle` under the lock, for a check-in about to start on *slot*."""
    with _LOCK:
        _settle(state, slug, slot)


def changes(
    state: Any, slug: str, current: dict[str, list[str]], slot: Any = None
) -> tuple[str, ...]:
    """The parts of *current* that changed since Bot *slug*'s last started wake.

    ``goals`` changes on any difference: an owner's edit or removal is news. Every other
    part changes only when it holds a token the stored one did not, so a report that
    closes, a purge, a fixed stale field or a wake_at that is replaced is no news: those
    are the Bot's own work ending, and counting them would let a Heartbeat wake itself.
    ``(FIRST,)`` when nothing is stored; ``()`` when nothing changed, and the Heartbeat
    then skips with :data:`UNCHANGED_SKIP`.
    """
    with _LOCK:
        _settle(state, slug, slot)
        seen = _book(state).get(slug)
    if seen is None:
        return (FIRST,)
    out = []
    for part in PARTS:
        now, before = current.get(part, []), seen.get(part, [])
        if part == "goals" and now != before:
            out.append(part)
        elif part == "waits" and not before:
            # Entering the all-waiting state is no news by itself: the report that put
            # an item there moved ``ledger``, and the Bot's own close of the last
            # other item moves nothing. Only a change while in it counts.
            continue
        elif part != "goals" and not set(now) <= set(before):
            out.append(part)
    return tuple(out)


def remember(state: Any, slug: str, current: dict[str, list[str]]) -> None:
    """Store *current* as what Bot *slug* has seen. At a skip *current* holds nothing
    new, so storing it only forgets what left."""
    with _LOCK:
        _book(state)[slug] = {part: list(tokens) for part, tokens in current.items()}


def landed(slot_key: str) -> int:
    """How many check-in turns on *slot_key* have landed so far; read right before a
    Heartbeat's dispatch and handed to :func:`sent`."""
    with _LOCK:
        return _REACHED.get(slot_key, 0)


def sent(state: Any, slug: str, current: dict[str, list[str]], landed_before: int) -> None:
    """Hold *current* as the wake just sent to Bot *slug*, with the thread's landing count
    from before its dispatch; the next Heartbeat makes it seen once a check-in turn landed
    after it (:func:`_settle`)."""
    with _LOCK:
        _book(state, _PENDING_ATTR)[slug] = (
            {part: list(tokens) for part, tokens in current.items()},
            landed_before,
        )


#: How each changed part reads in the wake's prompt.
_CHANGE_WORDS = {
    FIRST: "this is your first heartbeat since the app started, so look at everything",
    "goals": "your goals or milestones were changed",
    "ledger": "a worker reported on your work ledger (done, blocked, a question or a reply)",
    "waits": "something changed on the work that waits on the user",
    "stalls": (
        "a worker went quiet or ended without a report, a report now waits on you, or "
        "a report was lost"
    ),
    "owner": "the user wrote to you",
    "due": "a time set on an open work item has come",
    "owed": "your Dashboard page has work owed (see above)",
}


def change_line(names: tuple[str, ...]) -> str:
    """What changed, for the wake's prompt: the changed part *names* in words."""
    return "; ".join(_CHANGE_WORDS[n] for n in names if n in _CHANGE_WORDS)
