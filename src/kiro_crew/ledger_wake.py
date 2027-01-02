"""Decides whether a conductor's work ledger changed in a way that needs a turn.

The pure half of the ``work-ledger`` watch. It answers three questions about a
conductor's items -- is this revision new, does anything in it need the
conductor, and is the whole goal finished -- and it answers them from values the
caller already holds. Nothing here reads the dashboard, starts a turn or touches
:mod:`kiro_crew.irq` state, so the gate's policy can be tested without a gateway
and a probe defect can never be mistaken for a policy defect.

The generic half is already built and needs no change: :mod:`kiro_crew.irq` owns
state persistence, per-epoch reset, time-bounded dedupe, the coalescing window
and the consecutive-failure backstop, and ``autonudge._monitor_tick_is_quiet``
turns a quiet verdict into a re-arm that spends no model turn.

What this module deliberately does NOT reimplement: the liveness conjunction.
``work_ledger.is_stale`` already requires the staleness window AND a
non-running worker AND a last report that leaves the next move with the worker,
including the case of a ``done`` item its conductor ruled ``verdict: fail`` on
and left open. Restating any of that here would be a second copy of a rule that
already has one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from kiro_crew import irq, platform_compat
from kiro_crew.atomic_write import read_bytes_with_retry, replace_with_retry
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.platform_lock_compat import file_lock, open_lock_file
from kiro_crew.work_vocab import APPROVAL_ANSWERED_TEXT, WORK_WAKE_STATUSES, wake_statuses
from kiro_crew.worker_ended import ASK_FIRST

logger = logging.getLogger(__name__)

#: Mirrors ``work_ledger.MAX_ITEMS_PER_CONDUCTOR`` as a literal: importing the store
#: for one integer would spend a ``_PERMITTED_STORE_IMPORTERS`` slot.
#: ``test_probe_work_ledger.py`` fails if the source cap grows past it.
_MAX_ITEMS_PER_CONDUCTOR = 32

#: Worker statuses whose ARRIVAL needs the conductor, as this gate reads them.
#:
#: DERIVED, not restated: ``work_vocab.WORK_WAKE_STATUSES`` is the set, and the
#: trigger that pulls a conductor's loop forward reads the same tuple. A second
#: spelling here would let a trigger push for news this gate refuses -- a turn's
#: worth of latency bought for nothing, and invisible from either side. The import
#: costs this module nothing it was avoiding: ``work_vocab`` is a leaf with no
#: imports of its own. ``reply`` is in it but wakes only under the remote-dispatch
#: preview: :func:`is_actionable_event` takes that switch from its caller, so this
#: gate stays pure and reads no config.
WAKE_STATUSES = frozenset(WORK_WAKE_STATUSES)

#: Event kinds a worker can produce. Only ``report`` is one -- every other kind in
#: ``work_ledger.EVENT_KINDS`` (``create``, ``bind``, ``decision``, ``verdict``,
#: ``close``) is written by the CONDUCTOR itself, and a gate that wakes on its
#: owner's own writes never sleeps.
WORKER_EVENT_KINDS = frozenset({"report"})

#: Wakes one item may cause per hour. Past it the revision still advances and the
#: board still updates; the wake folds into the next delivered one, so the
#: conductor sees the newest state rather than a queue of superseded ones. This is
#: additive to ``irq``'s coalescing window, which bounds a burst rather than a
#: rate.
MAX_WAKES_PER_ITEM_PER_HOUR = 12

_RATE_WINDOW_SECS = 3600.0

#: Items one conductor tracks in the rate file. ``work_ledger`` caps a conductor
#: at ``MAX_ITEMS_PER_CONDUCTOR`` items, so this is derived from that (mirrored as
#: ``_MAX_ITEMS_PER_CONDUCTOR`` above) rather than guessed, with room for closed
#: items still in the window.
_MAX_TRACKED_ITEMS = 4 * _MAX_ITEMS_PER_CONDUCTOR

#: Tokens remembered per item. They are the item's SEEN set: :func:`already_woke`
#: answers from them, and the probe never re-reports a token found there. Derived, not
#: guessed: every token the probe can still re-read must fit, and that is one per
#: report in its eight-event tail plus the newest silence and the last delivered
#: wait's cause (``note_wake``'s *replaces* and *cause* drop the older ones). The hourly budget dominates both that and
#: everything one window can charge. A smaller bound evicts a token the tail still
#: holds, and the probe then wakes its conductor again for a report it already
#: delivered.
_MAX_REMEMBERED_TOKENS = MAX_WAKES_PER_ITEM_PER_HOUR

#: Watches whose seen sets one item keeps. Each driver polling a ledger -- a loop's
#: own tick, and the gate's terminal recheck under its own identity -- needs its own
#: set, for the reason ``irq`` keeps one dedupe memory per driver: a driver that
#: throws its verdict away must not mark a report delivered for one that does not.
#: One conductor runs one loop, which brings at most those two, so four leaves room
#: for a re-armed loop; the oldest-written set goes first.
_MAX_WATCHERS_PER_ITEM = 4

#: Charge moments stored per item. One more than the budget: the budget's own count
#: is what the window needs, and the extra slot keeps a moment that arrives while the
#: item is already at its cap from displacing one that is still inside the window.
_MAX_STORED_WAKES = MAX_WAKES_PER_ITEM_PER_HOUR + 1


def _seen_tokens(entry: Any, watcher: str) -> tuple[str, ...]:
    """The tokens *watcher* already woke its conductor for on one item, newest first."""
    if not isinstance(entry, dict):
        return ()
    seen = entry.get("seen")
    raw = seen.get(watcher) if isinstance(seen, dict) else None
    if isinstance(raw, list):
        return tuple(str(item) for item in raw if isinstance(item, str))
    return ()


def _wake_times(entry: Any, *, since: float) -> tuple[float, ...]:
    """One item's charge moments at or after *since*, newest first.

    The window is counted from these rather than from a start-of-window marker plus
    a tally. A marker-and-tally resets the tally when the marker expires, which caps
    each hour-long block independently and so permits twice the budget across the
    boundary between two of them: a full allowance late in one block and another full
    allowance early in the next both satisfy it, while an hour containing both does
    not. Counting the moments answers for whichever hour is being asked about.

    Unusable entries read as older than every real moment (:func:`_as_number`), so a
    file without moments reads as an unspent budget, costing at most one window's
    wakes once.

    The comparison is strict: a moment exactly one window old has aged out, so an item
    charged to its cap may spend again exactly one window later.
    """
    if not isinstance(entry, dict):
        return ()
    raw = entry.get("wakes")
    if not isinstance(raw, list):
        return ()
    moments = [_as_number(value) for value in raw]
    kept = sorted((moment for moment in moments if moment > since), reverse=True)
    return tuple(kept[:_MAX_STORED_WAKES])


#: Refuse to parse the rate file past this size: it is a bounded map of short ids to
#: a bounded list of moments and a bounded list of tokens, so anything larger is
#: damage rather than a record to trust.
_MAX_RATE_BYTES = 256_000


def worker_running(slot_table: Any, session_key: str) -> bool:
    """Whether *session_key*'s slot has a TURN IN FLIGHT, per *slot_table*.

    A model-turn question only, as a function of a value so it can be tested without
    a live gateway; nothing in this module imports the dashboard to answer it. It is
    NOT what the gateway injects as the probe's ``worker_running``: that binding asks
    the broader ``session_activity.session_work_pending`` (proven current or queued
    session-owned work). Callers that want only a turn, such as the Slack work
    board's running word, call this.

    RUNNING, not merely open. A worker whose tab is still there but which stopped
    without reporting is exactly the case a stall wake exists to surface, so testing
    existence would never flag it.

    Both slot spellings are tried because a dashboard slot is registered under a
    prefixed key as well as its bare one -- the same lookup the work ledger's own
    HTTP reader performs. Anything unreadable answers False, which is the direction
    that cannot suppress a stall wake.
    """
    if slot_table is None or not session_key:
        return False
    getter = getattr(slot_table, "get_slot", None)
    if not callable(getter):
        return False
    for candidate in (session_key, f"dashboard_{session_key}"):
        try:
            slot = getter(candidate)
        except Exception:
            logger.debug("wake gate: slot lookup failed for %s", candidate, exc_info=True)
            continue
        if slot is not None:
            # ``turn_running``, NOT ``running``. The slot's own docstring says so:
            # ``running`` is an admission predicate, ``turn_running`` the execution
            # one, and only an executing turn proves a live worker. Here that is the
            # dangerous direction -- a worker read as
            # live has its stall wake SUPPRESSED, which is what this module's
            # docstring forbids an uncertain liveness from doing. A slot that does not
            # answer this attribute at all is treated as idle for the same reason.
            return bool(getattr(slot, "turn_running", False))
    return False


def worker_closed(slot_table: Any, session_key: str) -> bool:
    """Whether *session_key*'s slot is GONE from *slot_table*.

    The other half of the gate's liveness question, and a separate function because it
    is a separate question: :func:`worker_running` asks whether a turn is in flight, and
    is False for an idle worker that is still there. This asks whether the session ended.
    ``is_stale`` makes the window apply to the first and not to the second.

    EXISTENCE, not liveness. A slot answering under either spelling means the session is
    open, whatever it is doing -- and that includes a slot still under construction,
    which is why this asks ``slot_exists`` and not ``get_slot``. ``get_slot`` hides a
    slot being built (so nobody acquires a half-finished session), and a worker that is
    rehydrating or resuming would then read as closed; for a worker that already
    reported, that skips the window and records a permanent stall for a live worker.

    Anything unreadable answers False, which is the direction that cannot invent a stall:
    a slot table this cannot interrogate leaves the staleness window measuring time. A
    table with no ``slot_exists`` is unreadable in that sense: no other
    accessor answers existence for a slot being built. Note the asymmetry with
    :func:`worker_running`, whose safe direction is also False -- there "unknown" must not
    SUPPRESS a wake, here it must not CAUSE one, and False happens to be both.
    """
    if slot_table is None or not session_key:
        return False
    exists = getattr(slot_table, "slot_exists", None)
    if not callable(exists):
        return False
    for candidate in (session_key, f"dashboard_{session_key}"):
        try:
            found = bool(exists(candidate))
        except Exception:
            # An unreadable table cannot prove a close, so report none rather than
            # continuing to the next spelling and reading its miss as evidence.
            logger.debug("wake gate: slot lookup failed for %s", candidate, exc_info=True)
            return False
        if found:
            return False
    return True


def _loop_keys(session_key: str) -> tuple[str, ...]:
    """The spellings a worker's loop may be bound under, most specific first.

    A dashboard loop binds to the bare slot key; a ledger may carry the prefixed
    ``dashboard_`` spelling; a channel session binds under its channel key.
    """
    from kiro_crew.session_ledger import ledger_key

    keys = [session_key, ledger_key(session_key)]
    try:
        from kiro_crew.autonudge import binding_key_for

        channel = binding_key_for(session_key)
    except Exception:
        logger.debug("wake gate: binding key lookup failed for %s", session_key, exc_info=True)
        channel = None
    if channel:
        keys.append(channel)
    return tuple(dict.fromkeys(keys))


def worker_looping(nudge_service: Any, session_key: str) -> bool:
    """Whether *session_key*'s own session holds an ACTIVE loop that will wake it.

    The third liveness input to ``work_ledger.is_stale``. A worker waiting on CI
    inside its own ``monitor_start`` loop or structured monitor has no turn in flight
    between cycles, so :func:`worker_running` reads it as idle -- yet the loop is
    what resumes it. One loop table holds both kinds, so one lookup answers both.

    ACTIVE and able to fire again. A stopped loop, one past its runtime budget or
    cycle cap, and one held on an unanswered approval wake nobody, so each answers
    False and the worker stays flaggable.

    Anything unreadable answers False. Here the dangerous direction is True: a worker
    read as looping has its stall wake SUPPRESSED, which an uncertain answer must not
    do -- the same rule :func:`worker_running` keeps.
    """
    return _any_loop(
        nudge_service,
        session_key,
        lambda loop: _loop_can_fire(loop) or _monitor_can_fire(loop),
    )


def _monitor_can_fire(loop: Any) -> bool:
    """Whether *loop* is an active structured monitor (``monitor_watch``) with budget left.

    A structured monitor is always bounded, but by ``monitor.budgets`` (its runtime
    budget is mandatory), not by the prompt loop's ``max_cycles`` and
    ``max_runtime_secs``, which it leaves at zero, so :func:`_loop_can_fire` reads it
    as unbounded. Budget left is the controller's own stop rule
    (``monitor_budget_reason``); a settled watch (``outcome`` set) and one held on an
    approval wake nobody. Anything unreadable answers False.
    """
    try:
        from kiro_crew.autonudge_service.model import is_structured_monitor_loop
        from kiro_crew.monitoring.decision import monitor_budget_reason

        if getattr(loop, "active", False) is not True or not is_structured_monitor_loop(loop):
            return False
        if getattr(loop, "approval_stalled", False):
            return False
        monitor = loop.monitor
        return monitor.outcome is None and not monitor_budget_reason(monitor, now=time.time())
    except Exception:
        logger.debug("wake gate: monitor state unreadable", exc_info=True)
        return False


def worker_loop_will_fire(nudge_service: Any, session_key: str) -> bool:
    """Whether *session_key*'s session holds an ACTIVE loop whose next tick fires a turn.

    :func:`worker_looping` less a structured monitor and a loop in its person-wait
    hold. A structured monitor fires a turn only when its probe has something to
    report, so a wake that skipped on it would skip the worker's check-ins. A
    work-ledger watch holds (``_holds_for_person_wait``, ``waiting_on_person``) while
    every open item waits on a person and nothing moved since its last turn. A held
    tick fires no turn and the hold has no bound of its own, yet
    :func:`worker_looping` still counts the loop, on purpose: the worker it shelters
    stays unflaggable and the crew row keeps reading it as work. A gateway wake that
    skips only while a loop will fire again (``goal_reminder._monitor_loop_drives``)
    reads this one. Judged per loop, so a held patrol under one key spelling does not
    hide a loop that will fire under another.

    Anything unreadable answers False, the same direction :func:`worker_looping`
    takes, so such a wake runs as it would with no loop.
    """
    return _any_loop(
        nudge_service,
        session_key,
        lambda loop: _loop_can_fire(loop) and not getattr(loop, "waiting_on_person", False),
        # A gated watch on MCP events fires turns as its loop does, so the heartbeat
        # skips its chat too; every other reader here keeps to the chat's own loop.
        watches=True,
    )


def worker_loop_can_report(nudge_service: Any, session_key: str) -> bool:
    """Whether *session_key*'s session holds a loop that will run the worker's next check.

    :func:`worker_looping` less a loop in its person-wait hold. A held loop reads no
    pull request and has no bound of its own, so a ``done`` sheltered only by it never
    reports the merge. A structured monitor still counts: it is what watches the merge.
    ``ledger_attention`` reads this to tell a merge wait from a ``done`` nobody follows.
    Anything unreadable answers False, so such a ``done`` is listed.
    """
    return _any_loop(
        nudge_service,
        session_key,
        lambda loop: not getattr(loop, "waiting_on_person", False)
        and (_loop_can_fire(loop) or _monitor_can_fire(loop)),
    )


def _any_loop(
    nudge_service: Any, session_key: str, fires: Callable[[Any], bool], *, watches: bool = False
) -> bool:
    """Whether a loop under one of *session_key*'s spellings satisfies *fires*; with
    *watches*, a watch on MCP events there too (``event_bridge.slot_or_watch``)."""
    if nudge_service is None or not session_key:
        return False
    getter = getattr(nudge_service, "get_by_slot", None)
    if not callable(getter):
        return False
    for candidate in _loop_keys(session_key):
        try:
            loops = [getter(candidate)]
            if watches:
                # Beside the chat's own loop, each on its own: one hides no other.
                loops += _gated_watches(nudge_service, candidate)
        except Exception:
            logger.debug("wake gate: loop lookup failed for %s", candidate, exc_info=True)
            return False
        if any(loop is not None and fires(loop) for loop in loops):
            return True
    return False


def _gated_watches(nudge_service: Any, slot_key: str) -> list[Any]:
    """Every gated watch on MCP events in *slot_key*'s chat. A typed watch fires no turn
    on a clock, so it is not one."""
    from kiro_crew.autonudge_service import event_bridge

    bridge = event_bridge.bridge_of(nudge_service)
    views = bridge.views() if bridge is not None else []
    return [view for view in views if view.slot_key == slot_key and view.gate]


def worker_loop_failing(nudge_service: Any, session_key: str) -> bool:
    """Whether one of *session_key*'s active loops has failed its recent turns.

    A loop whose turns fail still counts as looping until it stands down, yet it
    wakes a worker that does nothing. The quiet-floor check
    (:mod:`kiro_crew.probes.ledger_floor_check`) spends the conductor's turn on it.
    Anything unreadable answers True: here the dangerous direction is False, which
    lets the check stay quiet.
    """
    if nudge_service is None or not session_key:
        return False
    getter = getattr(nudge_service, "get_by_slot", None)
    if not callable(getter):
        return True
    try:
        for candidate in _loop_keys(session_key):
            loop = getter(candidate)
            if loop is not None and getattr(loop, "active", False) is True:
                if (getattr(loop, "consecutive_failed_cycles", 0) or 0) > 0 or (
                    getattr(loop, "consecutive_start_failures", 0) or 0
                ) > 0:
                    return True
    except Exception:
        logger.debug("wake gate: loop failure lookup failed for %s", session_key, exc_info=True)
        return True
    return False


def worker_loop_held(nudge_service: Any, session_key: str) -> bool:
    """Whether *session_key*'s session holds an ACTIVE loop that cannot fire.

    Held on an unanswered approval, or past its runtime budget or cycle cap. Such a
    loop is what a worker's ``progress`` report may lean on ("my loop checks every 20
    minutes"), yet it wakes nobody, so ``work_ledger.is_stale`` stops honouring that
    report's ``wake_at``. A stopped loop is no loop: its worker's ``wake_at`` is a
    plain wait the ``wait_due`` wake ends.

    Anything unreadable answers False, which keeps today's ``wake_at`` deferral.
    """
    if nudge_service is None or not session_key:
        return False
    getter = getattr(nudge_service, "get_by_slot", None)
    if not callable(getter):
        return False
    try:
        from kiro_crew.autonudge_service.model import budget_elapsed, cap_reached

        for candidate in _loop_keys(session_key):
            loop = getter(candidate)
            if loop is not None and getattr(loop, "active", False) is True:
                return bool(
                    getattr(loop, "approval_stalled", False)
                    or budget_elapsed(loop)
                    or cap_reached(loop)
                )
    except Exception:
        logger.debug("wake gate: loop hold lookup failed for %s", session_key, exc_info=True)
    return False


def _loop_can_fire(loop: Any) -> bool:
    """Whether *loop* is active, BOUNDED, and has budget left to wake its session again.

    Bounded means a cycle cap or a wall-clock budget. An unbounded loop would hide a
    stall for as long as it exists, so it is not counted: the exemption ends no later
    than the loop's own bound does.
    """
    try:
        from kiro_crew.autonudge_service.model import (
            _positive_number,
            budget_elapsed,
            cap_reached,
        )

        bounded = bool(
            _positive_number(getattr(loop, "max_cycles", 0))
            or (
                _positive_number(getattr(loop, "max_runtime_secs", 0))
                and _positive_number(getattr(loop, "created_ts", 0))
            )
        )
        return (
            bounded
            and getattr(loop, "active", False) is True
            and not getattr(loop, "approval_stalled", False)
            and not budget_elapsed(loop)
            and not cap_reached(loop)
        )
    except Exception:
        logger.debug("wake gate: loop state unreadable", exc_info=True)
        return False


def revision(newest_event_ids: dict[str, str]) -> str:
    """The epoch token for one tick: a digest over the newest event id per item.

    ``irq`` wipes its dedupe memory when the epoch changes, so this has to change
    exactly when something happened and not otherwise. Event ids are
    content-addressed (``work_ledger.event_id``), which is what makes this stable
    across a re-read of an unchanged ledger -- a wall clock in the token would
    make every tick look like a new revision and defeat the dedupe entirely.

    Sorted by item id so the digest does not depend on directory order, and empty
    for a conductor with no items, which disables epoch resets rather than
    asserting a revision that describes nothing.
    """
    if not newest_event_ids:
        return ""
    packed = json.dumps(sorted(newest_event_ids.items()), separators=(",", ":"))
    return hashlib.sha256(packed.encode("utf-8")).hexdigest()[:16]


def is_actionable_event(kind: str, status: str | None, *, remote_dispatch: bool = False) -> bool:
    """Whether one work-ledger event needs the conductor.

    A worker's ``report`` carrying a waking status, and nothing else. The kind is
    checked as well as the status because a conductor's own ``verdict`` event also
    carries a status-shaped field, and a gate woken by its owner's writes would
    wake on every ruling it made.

    A worker that stopped to wait reports ``progress``, which is not a waking status,
    so a pause is refused here by the status alone and needs no clause of its own.

    *remote_dispatch* is ``work_ledger.remote_dispatch`` as the caller read it: a
    ``reply`` wakes only with it on (:func:`~kiro_crew.work_vocab.wake_statuses`).
    """
    if (kind or "").strip() not in WORKER_EVENT_KINDS:
        return False
    return (status or "").strip() in wake_statuses(remote_dispatch)


#: The waking statuses a same-status repeat may be suppressed for: a wait
#: (``blocked``) or a finish (``done``) said again carries no new ask.
_REPEATABLE_STATUSES = frozenset({"blocked", "done"})


def repeats_status(
    previous_kind: str | None, previous_status: str | None, status: str | None
) -> bool:
    """Whether a report says the same status as the event just before it.

    Such a report does not wake: the conductor already woke on the first one, and
    the board still holds the new text for its next read. Only the event RIGHT
    before counts, so a ``progress`` in between, or any write of the conductor's own
    (a ``decision``, a ``verdict``) makes the next report news again. With no event
    before it (the first report, or a tail cut short) it is news too. A changed
    summary or pr on the same status does not count: telling real news from a
    re-worded wait is not something a status gate can do.

    Only a WAIT repeats (:data:`_REPEATABLE_STATUSES`). A ``question`` or a ``reply``
    is a new answer the conductor must read each time, and a conductor that answers
    by ``session_send`` writes no ledger event between two of them.
    """
    if (status or "").strip() not in _REPEATABLE_STATUSES:
        return False
    if (previous_kind or "").strip() not in WORKER_EVENT_KINDS:
        return False
    return (previous_status or "").strip() == (status or "").strip()


#: The waits whose repeat stays no news across the conductor's own writes: a worker
#: answered with a ``decide`` that says the same ``blocked`` again has nothing new to
#: say. ``done`` keeps :func:`repeats_status`'s back-to-back rule.
_WAIT_STATUSES = frozenset({"blocked", "question"})

#: Seen-set prefix of the CAUSE (status and reason) of the last delivered wait.
CAUSE_KEY = "cause:"


def cause_token(status: str | None, reason: str | None) -> str:
    """The seen-set token naming a delivered wait's cause: its status and reason."""
    return f"{CAUSE_KEY}{(status or '').strip()}:{(reason or '').strip()}"


def previous_report(events: list[Any], index: int) -> Any:
    """The newest report before ``events[index]`` since the item's last ``bind``, or ``None``.

    The conductor's own writes (``decision``, ``verdict``, ``ask``) are skipped: they
    are things the conductor already knows, so a worker saying the same wait on
    either side of one has still said nothing new. A ``bind`` ends the search: it
    starts a new worker's run (a bind needs a released item), and that worker's first
    wait is news even when the worker before it said the same. So does a person's answer
    to the approval the worker waited on: a wait after it is a new one.
    """
    for prior in reversed(events[:index]):
        kind = (getattr(prior, "kind", "") or "").strip()
        if kind in WORKER_EVENT_KINDS:
            return prior
        if kind == "bind" or getattr(prior, "text", "") == APPROVAL_ANSWERED_TEXT:
            return None
    return None


def repeats_wait(
    previous_status: str | None, previous_text: str | None, status: str | None, text: str | None
) -> bool:
    """Whether a ``blocked`` / ``question`` report repeats the worker report before it.

    The same status, and for a ``question`` the same summary too: a re-worded
    question is a new ask, while a ``blocked`` re-worded is the same wait. The
    REASON is not on an event, so the caller checks it against the cause it last
    delivered (:func:`cause_token`) before it treats the newest report as a repeat.
    """
    if runtime_fabric_on():
        from kiro_crew.ledger_wake_fabric import breaks_repeat  # noqa: PLC0415 -- on only

        if breaks_repeat(text, previous_text):
            return False
    current = (status or "").strip()
    if current not in _WAIT_STATUSES or (previous_status or "").strip() != current:
        return False
    return current == "blocked" or (previous_text or "") == (text or "")


def stall_episode(item: Any, events: list[Any], *, closed: bool, handed_back: str | None) -> str:
    """What one stall wake is ABOUT, so the same silence wakes the conductor once.

    The item's status, the newest worker report whose status differs from it (the
    status run's anchor), a ``decide`` the worker has not answered (*handed_back*),
    a ``wake_at`` the worker declared, and whether its session is gone. A
    ``progress`` report that keeps the status moves none of these, so a worker that
    says "still waiting" and stops again is not a second stall; a status change, a
    new unanswered decide, a new ``wake_at`` or the session ending is.

    The anchor is read from the event tail: an anchor rolled out of it reads as
    none, which costs one repeated stall rather than a lost one. The stale flag on
    the board and the patrol's floor turn still show an item that stays quiet.
    """
    status = item.status or "none"
    anchor = ""
    for event in reversed(events):
        if (event.kind or "").strip() in WORKER_EVENT_KINDS and (event.status or "") != (
            item.status or ""
        ):
            anchor = event.id
            break
    return ":".join(
        (status, anchor, handed_back or "", item.wake_at or "", "closed" if closed else "open")
    )


def _rate_path(conductor_key: str):
    """Where this conductor's wake budget lives: under the WATCH state root.

    Deliberately not ``session_ledger.control_dir``. That directory holds
    fence-inherited control state which every purge and sweep skips BY DESIGN, so a
    counter placed there would be actively protected from the cleanup it wants, and
    would sit among files an operator reads as governing a slot's fold. The budget is
    the opposite kind of state: worthless once the watch ends, and safe to lose at any
    moment because losing it costs at most one extra wake.

    ``irq.state_path`` puts it beside the watch state and shares its retention:
    nothing deletes it, but an operator or a sweeper may. The job id is fixed because
    the budget is per ITEM per hour across that conductor's watches, so two watches on
    one ledger share the allowance.
    """
    return irq.state_path("work-ledger-rate", conductor_key, "rate")


@contextmanager
def _rate_lock(conductor_key: str) -> Iterator[None]:
    """Hold this conductor's rate file for one read-change-write.

    Two watches on one ledger share the file (see :func:`_rate_path`), and each
    charge reads it, changes it in memory and renames a new copy over it. Two
    charges that overlap would both start from the same copy, and the second
    rename would drop the first one's wake and seen token: a wake not counted
    against the hour, and a watch that wakes its conductor again for a report it
    already delivered.

    A sidecar beside the file, taken with the shared cross-process helper, which
    raises ``OSError`` rather than letting a caller in unserialized. The directory
    is screened for a link first, as :func:`_write_rate` does, so the lock file is
    never created through one.
    """
    path = _rate_path(conductor_key)
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    if platform_compat.is_link_or_junction(parent):
        raise OSError("the rate file's directory is a symlink or junction")
    with open_lock_file(path.with_name(f"{path.name}.lock")) as fd, file_lock(fd):
        yield


def _read_rate(conductor_key: str, *, strict: bool = False) -> dict[str, Any]:
    """The rate map, or empty when there is nothing to trust.

    Best-effort by contract: a missing map means nothing has been rate-limited
    yet, and a damaged one is discarded rather than half-read, which costs at most
    one extra wake. Never creates the directory -- a read that answers "nothing
    recorded" needs none, and a reader that made one would leave residue for every
    conductor anything ever asked about.

    *strict* is for :func:`note_wake` and :func:`forget_items`, which rewrite the
    whole file from this read: a file that is there but cannot be read (on Windows,
    another program holding it open without read sharing past the retry) raises
    ``OSError`` instead of reading as empty, which would drop every other item's
    wakes and seen tokens.
    """
    try:
        path = _rate_path(conductor_key)
        if not path.is_file():
            return {}
        if path.stat().st_size > _max_rate_bytes():
            logger.warning("wake gate: the rate file is past its own bound; ignoring it")
            return {}
        value = json.loads(read_bytes_with_retry(path).decode("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        if strict and isinstance(exc, OSError):
            raise
        logger.debug("wake gate: reading the rate file failed", exc_info=True)
        return {}
    return value if isinstance(value, dict) else {}


def _max_rate_bytes() -> int:
    """The rate file's size bound: main's, or the runtime fabric's with it on."""
    if runtime_fabric_on():
        from kiro_crew.ledger_wake_fabric import MAX_RATE_BYTES  # noqa: PLC0415 -- on only

        return MAX_RATE_BYTES
    return _MAX_RATE_BYTES


def _max_tracked_items() -> int:
    """Items one conductor tracks in the rate file: main's, or the fabric's with it on."""
    if runtime_fabric_on():
        from kiro_crew.ledger_wake_fabric import MAX_TRACKED_ITEMS  # noqa: PLC0415

        return MAX_TRACKED_ITEMS
    return _MAX_TRACKED_ITEMS


def _read_shared(conductor_key: str) -> dict[str, Any]:
    """The rate map for a reader that changes nothing: main's read; with the runtime
    fabric on, the shared parse (``ledger_wake_fabric.read_rate_shared``)."""
    if runtime_fabric_on():
        from kiro_crew.ledger_wake_fabric import read_rate_shared  # noqa: PLC0415

        return read_rate_shared(conductor_key)
    return _read_rate(conductor_key)


def _read_for_write(conductor_key: str) -> dict[str, Any]:
    """The rate map :func:`note_wake` changes: main's read; with the fabric on, the
    shared parse with each entry copied."""
    if runtime_fabric_on():
        from kiro_crew.ledger_wake_fabric import read_rate_for_write  # noqa: PLC0415

        return read_rate_for_write(conductor_key, strict=True)
    return _read_rate(conductor_key)


def _as_number(value: Any) -> float:
    """*value* as a FINITE float, or ``-1`` when it is not one.

    The file is on disk and its contents are not this module's to promise, so an
    unusable entry reads as older than every real one instead of raising inside a
    comparison.

    Three rejections, not one. ``float()`` raises ``TypeError``/``ValueError`` on the
    obvious junk, ``OverflowError`` on an integer too large to be a float -- which is
    a plain ``int`` in JSON and so entirely reachable from a stored file -- and it
    happily RETURNS ``nan`` for ``"nan"``. A NaN is the worst of the three because it
    does not raise: every comparison against it is false, so the window would neither
    open nor expire and each actionable tick would fall back to the timer it exists to
    replace.
    """
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return -1.0
    if not math.isfinite(number):
        return -1.0
    return number


def within_rate_limit(conductor_key: str, item_id: str, *, now: float | None = None) -> bool:
    """Whether a wake for *item_id* may fire now.

    Read-only: it answers without spending the budget, so an item refused for some
    other reason has not used a wake. :func:`note_wake` is what spends it.

    The window is sliding, so an item noisy for an hour is not muted for the rest of
    the run and no hour permits more than the budget (see :func:`_wake_times`).

    It counts DISTINCT wakes only because the probe asks :func:`already_woke` first:
    a token already charged never reaches this question, so a re-read of an
    unchanged fact cannot spend the hour's allowance.
    """
    moment = time.time() if now is None else now
    entry = _read_shared(conductor_key).get(item_id)
    if not isinstance(entry, dict):
        return True
    charged = _wake_times(entry, since=moment - _RATE_WINDOW_SECS)
    return len(charged) < MAX_WAKES_PER_ITEM_PER_HOUR


def already_woke(conductor_key: str, item_id: str, token: str, *, watcher: str = "") -> bool:
    """Whether *token* already woke the conductor for *item_id*, through *watcher*.

    *watcher* is the polling driver's identity (``irq``'s job id). Each driver keeps
    its own set; see :data:`_MAX_WATCHERS_PER_ITEM`.

    The probe's own dedupe, and it has no clock. ``irq`` masks a sticky key only for
    ``realert_secs`` and then forgets it, while the probe re-reads the same events and
    the same silence on every tick for as long as the item is open. Without this, an
    open item whose last word was ``blocked`` would wake its conductor again every
    ``realert_secs`` about a report it read long ago.

    Read-only. A missing or damaged rate file answers False, which costs at most one
    repeated wake per token rather than a lost one.
    """
    if not token:
        return False
    return token in _seen_tokens(_read_shared(conductor_key).get(item_id), watcher)


def _delivered(entry: Any, watcher: str) -> int:
    """*watcher*'s delivered-deliverable ``seq`` in one item's rate entry, or ``0``."""
    held = entry.get("delivered") if isinstance(entry, dict) else None
    value = held.get(watcher) if isinstance(held, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def delivered_seq(conductor_key: str, item_id: str, *, watcher: str = "") -> int:
    """The newest deliverable ``seq`` *watcher* already woke its conductor for, or ``0``.

    Kept in the item's own ``delivered`` field, outside the seen set: that set is cut
    at :data:`_MAX_REMEMBERED_TOKENS`, and later wakes on a busy item would push a
    deliverable token out of it and re-announce files already handed over. A missing
    or damaged value reads as ``0``.
    """
    return _delivered(_read_shared(conductor_key).get(item_id), watcher)


#: Callbacks told of each charge that landed: ``(conductor_key, item_id, token, moment)``.
#: Empty unless the patrol shadow runs (:mod:`kiro_crew.dashboard.patrol_shadow`).
_CHARGE_OBSERVERS: list[Callable[[str, str, str, float], None]] = []


def observe_charges(callback: Callable[[str, str, str, float], None]) -> Callable[[], None]:
    """Tell *callback* of every charge :func:`note_wake` lands; returns its remover.

    For a reader that records what woke a conductor (the patrol shadow). The callback
    runs on the charging thread and must not block; one that raises is ignored, so it
    can never refuse or delay a wake.
    """
    _CHARGE_OBSERVERS.append(callback)

    def remove() -> None:
        if callback in _CHARGE_OBSERVERS:
            _CHARGE_OBSERVERS.remove(callback)

    return remove


def _tell_charge(conductor_key: str, item_id: str, token: str, moment: float) -> None:
    for callback in list(_CHARGE_OBSERVERS):
        try:
            callback(conductor_key, item_id, token, moment)
        except Exception:  # noqa: BLE001 - an observer must never touch the wake
            logger.debug("wake gate: a charge observer raised", exc_info=True)


def seed_from(source_key: str, target_key: str, *, watcher: str) -> bool:
    """Start *target_key*'s budget where *source_key*'s stands; whether it landed.

    Each item keeps its charge moments, and the seen set and deliverable mark of its
    newest-written watcher become *watcher*'s, so a reader that starts late does not
    take a wake its source already gave for news. *source_key*'s file is only read.
    """
    try:
        seeded: dict[str, Any] = {}
        for item_id, entry in _read_rate(source_key, strict=True).items():
            if not isinstance(entry, dict):
                continue
            fresh: dict[str, Any] = {"wakes": list(_wake_times(entry, since=-1.0))}
            seen = entry.get("seen")
            if isinstance(seen, dict) and seen:
                newest = str(list(seen)[-1])
                fresh["seen"] = {watcher: list(_seen_tokens(entry, newest))}
                mark = _delivered(entry, newest)
                if mark:
                    fresh["delivered"] = {watcher: mark}
            seeded[str(item_id)] = fresh
        with _rate_lock(target_key):
            return _write_rate(target_key, seeded)
    except OSError:
        logger.debug("wake gate: seeding a budget failed", exc_info=True)
        return False


def forget_items(conductor_key: str, item_ids: list[str]) -> bool:
    """Drop *item_ids*' budgets and seen sets; whether the file is as asked.

    The probe calls this for items that closed. A closed item never wakes again, so
    keeping its tokens only grows the file. Writes only when one of the items is
    present, so a quiet tick with closed items costs a read and no write or lock.
    The write re-reads under :func:`_rate_lock`, so a charge another watch made
    since the first read is kept; a lock that cannot be taken, or a file that is
    there but cannot be read, answers False.
    """
    try:
        current = _read_rate(conductor_key, strict=True)
        if not any(item_id in current for item_id in item_ids):
            return True
        with _rate_lock(conductor_key):
            current = _read_rate(conductor_key, strict=True)
            present = [item_id for item_id in item_ids if item_id in current]
            if not present:
                return True
            for item_id in present:
                current.pop(item_id, None)
            return _write_rate(conductor_key, current)
    except OSError:
        logger.debug("wake gate: the rate file could not be locked or read", exc_info=True)
        return False


def note_wake(
    conductor_key: str,
    item_id: str,
    *,
    token: str = "",
    replaces: str = "",
    watcher: str = "",
    cause: str = "",
    delivered: int = 0,
    now: float | None = None,
) -> bool:
    """Spend one wake from *item_id*'s budget; whether the write landed.

    *delivered*, when set, is the newest deliverable ``seq`` this wake names; it
    becomes *watcher*'s :func:`delivered_seq` for the item (never lowered).

    The budget is shared by every watch on the ledger, because the item it would
    wake is the same item. *token* joins *watcher*'s seen set only. *cause*
    (:func:`cause_token`) joins it beside *token* and replaces the older cause,
    because only the last delivered wait's cause is compared against.

    *replaces* is a token prefix whose older tokens can never be read again once
    *token* exists, so they are dropped from the seen set rather than kept. The
    probe passes it for a silence: its token carries ``last_report_at``, which only
    moves forward, so only the newest one can recur. Without it, a worker that
    keeps reporting ``progress`` mints a silence per report, and those crowd out a
    report token the event tail still holds.

    Returns False rather than raising: the caller is a probe tick, and a
    maintenance file it could not persist must not turn a real wake into an error.
    A caller that treats False as authorization has no bound at all, though, because
    an unwritable file leaves every later tick reading an unspent budget -- so the
    probe refuses the wake it could not charge and folds it forward instead.

    The read, the change and the write run under :func:`_rate_lock`, so two watches
    charging at once both land. A lock that cannot be taken, or a file that is there
    but cannot be read, answers False, the same as a write that did not land.
    """
    moment = time.time() if now is None else now
    try:
        with _rate_lock(conductor_key):
            if runtime_fabric_on():
                current = _read_for_write(conductor_key)
            else:
                current = _read_rate(conductor_key, strict=True)
            entry = current.get(item_id)
            remembered = _seen_tokens(entry, watcher)
            charged = [moment] + list(_wake_times(entry, since=moment - _RATE_WINDOW_SECS))
            if not isinstance(entry, dict):
                entry = {}
            entry["wakes"] = charged[:_MAX_STORED_WAKES]
            entry.pop("window_start", None)
            entry.pop("count", None)
            entry.pop("recent_tokens", None)
            if token:
                # Newest first, bounded by what the probe can still re-read; see
                # ``_MAX_REMEMBERED_TOKENS``.
                kept = [
                    t
                    for t in remembered
                    if t != token and not (replaces and t.startswith(replaces))
                ]
                head = [token]
                if cause:
                    kept = [t for t in kept if not t.startswith(CAUSE_KEY)]
                    head.append(cause)
                stored = entry.get("seen")
                seen = {
                    str(key): value
                    for key, value in (stored.items() if isinstance(stored, dict) else ())
                    if key != watcher and isinstance(value, list)
                }
                # Re-inserted last, so dict order is write order and the oldest set goes first.
                seen[watcher] = head + kept[: _MAX_REMEMBERED_TOKENS - len(head)]
                entry["seen"] = dict(list(seen.items())[-_MAX_WATCHERS_PER_ITEM:])
            if delivered > 0:
                stored_marks = entry.get("delivered")
                marks = {
                    str(key): value
                    for key, value in (
                        stored_marks.items() if isinstance(stored_marks, dict) else ()
                    )
                    if key != watcher and isinstance(value, int)
                }
                # Re-inserted last, so the oldest-written watcher goes first.
                marks[watcher] = max(delivered, _delivered(entry, watcher))
                entry["delivered"] = dict(list(marks.items())[-_MAX_WATCHERS_PER_ITEM:])
            current[item_id] = entry
            tracked = _max_tracked_items()
            if len(current) > tracked:
                ordered = sorted(
                    current.items(),
                    key=lambda kv: max(_wake_times(kv[1], since=-1.0), default=-1.0),
                    reverse=True,
                )
                current = dict(ordered[:tracked])
            landed = _write_rate(conductor_key, current)
    except OSError:
        logger.debug("wake gate: the rate file could not be locked or read", exc_info=True)
        return False
    if landed and _CHARGE_OBSERVERS:
        _tell_charge(conductor_key, item_id, token, moment)
    return landed


def _write_rate(conductor_key: str, current: dict[str, Any]) -> bool:
    """Replace the rate file with *current* atomically; whether the write landed."""
    try:
        path = _rate_path(conductor_key)
        parent = path.parent
        parent.mkdir(parents=True, exist_ok=True)
        if platform_compat.is_link_or_junction(parent):
            # The redirect an unpredictable temporary name does not stop, because it
            # is one level up. ``mkdir(exist_ok=True)`` succeeds against a symlink to
            # a directory, and ``mkstemp(dir=...)`` then creates inside whatever it
            # points at, so the rename lands the rate file in a directory of someone
            # else's choosing. The destination rename itself does not follow a link
            # -- ``os.replace`` replaces a symlink at *path* rather than its target --
            # so the directory is the component that has to be checked. An ancestor
            # above the watch root belongs to the module that owns that root.
            #
            # A Windows directory JUNCTION redirects exactly the same way but is not
            # a symlink -- ``Path.is_symlink()`` returns False for it -- so a bare
            # ``is_symlink`` left the redirect open on Windows. ``is_link_or_junction``
            # screens both, which is the platform-complete form of this guard.
            logger.warning(
                "wake gate: the rate file's directory is a symlink or junction; "
                "refusing to write through it"
            )
            return False
        # UNPREDICTABLE temporary name, not "<name>.tmp". A guessable temporary is
        # pre-plantable: an actor who can create entries in this directory puts a
        # symlink there first, and the write below follows it and overwrites the
        # target. ``mkstemp`` picks a name that cannot be guessed AND creates with
        # O_EXCL at 0600, so the create fails rather than following anything that
        # already exists. This is the rule the directory's owner states for its own
        # state files, and the rate file lives beside them.
        fd, tmp_name = tempfile.mkstemp(dir=str(parent), prefix=f"{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                # Insertion order is kept: a seen map's order is its write order,
                # which is what its eviction reads.
                json.dump(current, handle)
            replace_with_retry(tmp_name, path)
        except BaseException:
            # Nothing sweeps this directory, so a temporary left behind by a failed
            # write is permanent: the cleanup is load-bearing, not boilerplate.
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        if runtime_fabric_on():
            from kiro_crew.ledger_wake_fabric import remember_written  # noqa: PLC0415

            remember_written(path, current)
    except (OSError, ValueError, TypeError):
        logger.debug("wake gate: writing the rate file failed", exc_info=True)
        return False
    return True


def wake_brief(*, item_id: str, status: str) -> str:
    """One line of operator-facing text for an item that needs the conductor.

    STRUCTURAL ONLY: an item id and a status, never ledger prose. ``irq`` persists
    an observation's brief into its own watch-state file so a coalescing window
    survives a restart, and that file is not the work ledger -- it is not under the
    store's identity-gated read path, and anything able to read the watch directory
    can read it. A worker's reported summary copied in here would therefore leave
    the boundary the store's importer allowlist exists to draw, without the
    server-resolved identity check that path requires.

    Nothing is lost by it. The conductor reads the record with the tool the footer
    names (``work_ledger_read``, or ``accept_eval`` for a ``done`` item, whose reply
    carries the worker's report), so the wake's job is to name WHICH item moved and
    how, not to restate what the tool returns whole.
    """
    return f"[work-ledger wake] item={item_id} status={status or '(unset)'}"


def stall_brief(
    *,
    item_id: str,
    status: str | None,
    closed: bool = False,
    not_started: bool = False,
    background_launch_secs: float | None = None,
    ended_by_person: str = "",
) -> str:
    """Text for a SILENCE wake, marked as such.

    A different shape from :func:`wake_brief` because it says the opposite thing:
    not "this worker reported" but "this worker has reported nothing and is no
    longer running". A conductor that could not tell them apart would go looking
    for a report that does not exist.

    ``worker=`` says which silence it is: the session is gone (``closed``), its last
    turn ended in an error before the agent got its prompt (``not_started``), or it is
    still open with no turn (``idle``). For an idle worker, *background_launch_secs* is how
    long ago its harness last launched work that runs on after the turn (a
    backgrounded command), so a conductor can tell a worker parked on its own
    command from one that died. It is the newest launch, not proof the work is still
    running: the harness reports no end. Text only; it never decides whether this
    wake fires.

    *ended_by_person* is ``stopped_by=person`` or ``closed_by=person``
    (:mod:`kiro_crew.worker_ended`): the silence is that person's choice, so the wake
    tells the conductor to ask before it sends the work again.

    Structural only, for the reason :func:`wake_brief` gives. The launch's own
    description is left out for the same reason: it is the command the worker ran.
    """
    text = f"[work-ledger wake] item={item_id} reason=stall last_status={status or '(none yet)'}"
    # A failed start drops an earlier Stop's note, so with both set the Stop is the newer.
    never_ran = not_started and not ended_by_person
    state = "closed" if closed else "not_started" if never_ran else "idle"
    text = f"{text} worker={state}"
    launched = background_launch_secs
    if state == "idle" and launched is not None and math.isfinite(launched):
        minutes = max(0, int(launched // 60))
        text = f"{text} background_launched={minutes}m_ago"
    return f"{text} {ended_by_person} {ASK_FIRST}" if ended_by_person else text


def deliverable_brief(
    *, item_id: str, new: int, first_seq: int, last_seq: int, status: str, not_held: int = 0
) -> str:
    """Text for a wake about files or links the worker reported as asked-for output.

    Any status, ``progress`` included: the person asked for the file, so it must not
    wait for the worker's next waking report. Counts and ``seq`` numbers only, never
    the paths, for the reason :func:`wake_brief` gives; the conductor reads the rows
    with ``work_ledger_read(item_id=<id>)``, where ``seq`` in this range marks the new
    ones. *not_held* counts unseen ``seq`` numbers missing from the item's rows (a path
    reported again, or rows past the item's cap), so a conductor knows a gap is there.
    """
    rows = f"seq={first_seq}" if first_seq == last_seq else f"seq={first_seq}-{last_seq}"
    gap = f" not_held={not_held}" if not_held > 0 else ""
    return (
        f"[work-ledger wake] item={item_id} deliverable new={new} {rows}{gap} "
        f"status={status or '(unset)'}"
    )


def recheck_brief(*, item_id: str) -> str:
    """Text for a ``pending`` acceptance whose recheck time has come.

    Neither a report nor a silence: the conductor's own ``pending`` verdict named a
    ``pending_wake_at``, and the patrol reached it. ``status=done`` sends the conductor
    to ``accept_eval`` for the item (:data:`WAKE_READ_POINTER`). Structural only, for
    the reason :func:`wake_brief` gives.
    """
    return f"[work-ledger wake] item={item_id} reason=recheck_due status=done"


def undelivered_wake_brief(*, item_id: str, tool: str) -> str:
    """Text for a worker whose ``work_report`` / ``work_brief`` call never arrived.

    Its own shape for the reason :func:`stall_brief` has one: it says neither "this
    worker reported" nor "this worker went quiet" but "this worker tried, and the
    harness did not deliver the call". *tool* is one of the two worker tool names,
    never anything the worker wrote. Structural only, for the reason
    :func:`wake_brief` gives.
    """
    return f"[work-ledger wake] item={item_id} reason=report_undelivered tool={tool}"


#: Chars the briefs may contribute to a delivered wake. ``irq`` already bounds the
#: list it joins (``irq._MAX_LIST`` entries, then a "(+n more)" tail) and every brief
#: this module builds is one short line, so a body past this is a kernel or probe
#: defect rather than a busy conductor -- and a defect must not be able to push the
#: read pointer out of the turn it rides with.
MAX_WAKE_BRIEF_CHARS = 4_000

#: The POINTER that closes a delivered wake: where the conductor goes for the state,
#: rather than the state itself.
#:
#: No copy of the board: that would cost a payload the size of the whole goal for
#: news about one item. A pointer is constant in size and keeps the ledger the single
#: source of truth.
#:
#: Both read shapes are spelled because the two next moves need different reads: the
#: item that moved is one row, and the conductor's periodic sweep of everything else
#: is the compact board. The ``<id>`` is deliberately a placeholder -- the ids are on
#: the brief lines above this one, and one wake can name several.
#:
#: A ``done`` item is the one move that needs no read first: ``accept_eval`` reads the
#: item's bar from the ledger itself and returns what the worker reported beside the
#: verdict, so pointing a ``done`` at a read would cost the conductor a model round
#: trip for a document it then hands straight back.
WAKE_READ_POINTER = (
    "[work-ledger] for status=done call accept_eval(item_id=<id>): it reads the "
    "item's bar itself and returns the worker's report beside the verdict, so no "
    "read is needed first. "
    "Otherwise read the ledger before acting: work_ledger_read(item_id=<id>) "
    "for an item named above, or work_ledger_read(compact=true) for the board."
)


def wake_turn_text(briefs: str) -> str:
    """The text a work-ledger wake delivers: which items moved, then where to read.

    Assembled here rather than at the delivery site because the ORDER is policy, not
    plumbing: the briefs name what moved and the pointer says what to do about it, so
    a conductor reading top-down learns the news before the instruction that acts on
    it. The delivery site owns where this string goes -- prefixed onto the nudge
    prompt, or steered into a turn already running -- and both get the same text.

    NO BOARD (see :data:`WAKE_READ_POINTER`): ``work_ledger_read`` is the conductor's
    own identity-gated read, available in that same turn.

    Empty briefs answer ``""`` rather than a pointer to nothing -- a tick that
    observed no news has no item to point AT, and the caller then delivers the plain
    nudge.

    The briefs are TRUNCATED rather than dropped at :data:`MAX_WAKE_BRIEF_CHARS`, so
    an over-long body costs the tail of the list and never the pointer beneath it.
    """
    head = (briefs or "").strip()
    if not head:
        return ""
    if len(head) > MAX_WAKE_BRIEF_CHARS:
        head = head[:MAX_WAKE_BRIEF_CHARS].rstrip() + "\n(brief list truncated)"
    if not runtime_fabric_on():
        return f"{head}\n{WAKE_READ_POINTER}"
    from kiro_crew.fabric_texts import text  # noqa: PLC0415 -- on only

    return f"{head}\n{text('wake_read_pointer', WAKE_READ_POINTER)}"
