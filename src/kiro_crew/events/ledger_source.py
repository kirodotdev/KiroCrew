"""The Event service's work-ledger source, in shadow: the patrol's wakes, worked out.

A conductor's patrol (``conductor_patrol``, ticked by the AutoNudge gate) wakes it on a
worker's report, a stale worker, the quiet floor after its code check, and the two-hour
backstop. This source works out each of those wakes on its own tick, from the same code
(``irq.poll`` over :class:`kiro_crew.probes.work_ledger.WorkLedgerProbe`, ``floor_facts``
and ``ledger_floor_check.decide``, ``person_wait_fingerprint``), and RECORDS it next to
the wake the old patrol really gave. It wakes nobody and sends nothing.

What keeps it apart from the old patrol:

* The probe spends a wake budget and a seen set per item (``ledger_wake``'s rate file),
  and the kernel keeps a state file per watcher. The shadow has its own of both: the
  same formats under a board key and an identity of its own (:class:`ShadowBudget`,
  :func:`identity`), seeded once from the old patrol's budget when it starts on a
  board, so neither side uses up or masks the other's wakes.
* The old side is read, never written: the loop table for its state, each charge its
  probe lands (``ledger_wake.observe_charges``), and after each delivered turn the
  counters it already keeps (``wakes``, ``floor_ticks``, ``gate_fallbacks``).
* Both sides name a wake by the item and the token it was charged under
  (:func:`reason_of`), so the report (:mod:`kiro_crew.events.ledger_report`) can pair
  them. A shadow charge is recorded as it lands, before its budget write, so a tick
  that dies between the two records it once (:meth:`ShadowStore.add_charge`).
* Each board keeps its own clock, the one the Event patrol will run (:data:`CLOCK`):
  after a wake its next tick is one interval after the conductor's turn ends
  (:meth:`LedgerShadow.note_turn_end`), a quiet tick arms the next one an interval out,
  and a tick that comes due while the conductor is mid-turn waits for the turn's end.
* Two things the old side does are recorded for the report, not compared: each old tick
  that gave no turn (:meth:`LedgerShadow.note_old_tick`), and, when the shadow next looks
  after an old stale or recheck wake it did not give, whether that wake was already
  answered (a ``fixed:`` row).

Every call blocks. Nothing here imports the gateway: the gateway hands in the
liveness answers and the old patrols' state (:mod:`kiro_crew.dashboard.patrol_shadow`).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from kiro_crew import irq, ledger_wake
from kiro_crew.autonudge_service.patrol_floor import _PATROL_BACKSTOP_SECS, _STAMP_SKEW_SECS
from kiro_crew.conductor_patrol import PATROL_INTERVAL_SECS
from kiro_crew.events.ledger_shadow_store import (
    CLOCK,
    FIXED_PREFIX,
    MAX_BOARDS,
    SIDE_OLD,
    SIDE_SHADOW,
    STATE_PREFIX,
    TICK_PREFIX,
    Board,
    ShadowStore,
    Wake,
)
from kiro_crew.monitoring.gated_rules import _IDLE_LEDGER_QUIET_FLOOR, _MAX_QUIET_STREAK
from kiro_crew.probes import ledger_floor_check
from kiro_crew.probes import work_ledger as ledger_probe

logger = logging.getLogger(__name__)

#: The source kind a ledger row will carry once the patrol moves onto Event.
SOURCE_LEDGER = "ledger"
#: The shadow's tick: the patrol's own interval.
TICK_SECS = PATROL_INTERVAL_SECS
#: How often the shadow looks for a worker's waking report between ticks: the old
#: patrol's push batch window (``conductor_wake.wake_batch_secs``, 10 s as shipped).
PUSH_POLL_SECS = 10.0
#: The prefix of the shadow's budget key and kernel identity, before the board key.
SHADOW_PREFIX = "patrol-shadow:"
#: Old charges held per board until a delivered turn claims them.
MAX_PENDING_CHARGES = 64

#: Old patrol states. Any other value is ``stopped:<reason>`` or ``held:<reason>``.
OLD_ACTIVE = "active"
OLD_NONE = "none"

#: Board-level wake reasons: no single item caused them.
REASON_FLOOR = "floor"
REASON_BACKSTOP = "backstop"
REASON_FALLBACK = "fallback"
#: A delivered wake with no charge to name it, and an old turn none of its counters
#: explains (a retry of a failed turn, a person's Nudge now).
REASON_WAKE = "wake"
REASON_OTHER = "other"
#: The old wakes a shadow that looks later may find already answered.
ANSWERABLE = ("stale", "recheck")

#: A charge token's prefix, and the reason it stands for. A token with none of these is a
#: report's event id.
_TOKEN_REASONS = {
    ledger_probe._STALL_KEY: "stale",
    ledger_probe._DELIVERABLE_KEY: "deliverable",
    ledger_probe._UNDELIVERED_KEY: "undelivered",
    ledger_probe._RECHECK_KEY: "recheck",
    ledger_probe._POSTURE_KEY: "posture",
    ledger_probe._WORSE_KEY: "posture",
    ledger_probe._GROWTH_KEY: "growth",
    ledger_probe.ACCEPTED_KEY: "all-closed",
    ledger_probe.CLOSED_KEY: "all-closed",
}


def identity(board: str) -> str:
    """The shadow's kernel identity and probe watcher for *board*."""
    return SHADOW_PREFIX + board


def _never(_key: str) -> bool:
    return False


@dataclass(frozen=True)
class Liveness:
    """The gateway's answers about a worker session, as the old patrol's gate reads them."""

    running: Callable[[str], bool] = _never
    closed: Callable[[str], bool] = _never
    looping: Callable[[str], bool] = _never
    held: Callable[[str], bool] = _never
    failing: Callable[[str], bool] = _never
    background: Callable[[str], float | None] | None = None
    #: Whether a slot has a turn running or admitted: what the old fire path declines
    #: a busy slot on. Narrower than :attr:`running`, which also counts background work.
    turn: Callable[[str], bool] = _never


@dataclass(frozen=True)
class OldPatrol:
    """One board's old patrol as the loop table shows it, read on the gateway's loop."""

    state: str = OLD_NONE
    loop_id: str = ""
    last_fire: float = 0.0
    created: float = 0.0
    streak: int = 0
    delivered_rev: str = ""
    seen_fp: str = ""
    #: The loop's own turns that failed since one landed (``gate._failure_streak``).
    failures: int = 0


@dataclass(frozen=True)
class OldFire:
    """One turn the old patrol delivered, and which of its counters moved for it."""

    board: str
    fired_at: float
    previous_fire: float
    kinds: frozenset[str] = field(default_factory=frozenset)


def reason_of(token: str, item_id: str, statuses: Callable[[str], dict[str, str]]) -> str:
    """The reason a charge token stands for. A report's status is read from
    ``statuses(item_id)``, only when the token is a report's."""
    head = token.split(":", 1)[0] if ":" in token else ""
    if head in _TOKEN_REASONS:
        return _TOKEN_REASONS[head]
    if not token:
        return REASON_WAKE
    status = statuses(item_id).get(token, "")
    return f"report:{status}" if status else "report"


def _newest_report(board: str, item_id: str) -> str:
    """The id of *item_id*'s newest report event (one with a status) in the tail the
    probe reads, or ``""``. A failed read also answers ``""`` (the store returns no
    events for an unreadable log), so ``""`` is never evidence of anything."""
    reports = [event for event, status in _event_statuses(board, item_id).items() if status]
    return reports[-1] if reports else ""


def _event_statuses(board: str, item_id: str) -> dict[str, str]:
    """*item_id*'s recent event ids and their statuses. Read-only; ``{}`` on any doubt."""
    if item_id.startswith("_"):
        return {}
    return ledger_probe.event_statuses(board, item_id)


class ShadowBudget:
    """``ledger_wake``'s budget under the shadow's own key, recording each charge.

    :meth:`note_wake` records the charge's wake row first, then spends the budget; a
    budget write that does not land takes the row back, so the probe's refusal leaves
    no row. :attr:`now` and :attr:`after` are set per tick, and :attr:`recorded` lists
    the tick's charges.
    """

    def __init__(self, store: ShadowStore):
        self._store = store
        self.now = 0.0
        self.after = 0.0
        self.recorded: list[Wake] = []

    def already_woke(
        self, conductor_key: str, item_id: str, token: str, *, watcher: str = ""
    ) -> bool:
        return ledger_wake.already_woke(identity(conductor_key), item_id, token, watcher=watcher)

    def within_rate_limit(
        self, conductor_key: str, item_id: str, *, now: float | None = None
    ) -> bool:
        return ledger_wake.within_rate_limit(identity(conductor_key), item_id, now=now)

    def note_wake(
        self,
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
        reason = reason_of(token, item_id, lambda item: _event_statuses(conductor_key, item))
        row = Wake(self.now, conductor_key, SIDE_SHADOW, item_id, reason, token)
        fresh = self._store.add_charge(row, after=self.after)
        landed = ledger_wake.note_wake(
            identity(conductor_key),
            item_id,
            token=token,
            replaces=replaces,
            watcher=watcher,
            cause=cause,
            delivered=delivered,
            now=now,
        )
        if not landed and fresh:
            self._store.drop_charge(row)
        elif landed:
            self.recorded.append(row)
        return landed

    def delivered_seq(self, conductor_key: str, item_id: str, *, watcher: str = "") -> int:
        return ledger_wake.delivered_seq(identity(conductor_key), item_id, watcher=watcher)

    def forget_items(self, conductor_key: str, item_ids: list[str]) -> bool:
        return ledger_wake.forget_items(identity(conductor_key), item_ids)


def _backstop(board: Board, now: float) -> str:
    """``patrol_floor._patrol_backstop`` on the shadow's own last wake (else its start)."""
    stamp = board.last_wake if board.last_wake else board.created
    if not stamp or stamp != stamp or stamp > now + _STAMP_SKEW_SECS:
        return "unknown"
    return "due" if now - stamp >= _PATROL_BACKSTOP_SECS else "clear"


class LedgerShadow:
    """Each watched board's patrol, worked out and recorded in *store*."""

    def __init__(
        self,
        store: ShadowStore,
        liveness: Liveness,
        *,
        clock: Callable[[], float] = time.time,
    ):
        self._store = store
        self._live = liveness
        self._clock = clock
        self._budget = ShadowBudget(store)
        self._pending: dict[str, list[tuple[float, str, str]]] = {}
        self._pending_lock = threading.Lock()
        #: Per board: old stale and recheck wakes the shadow checks at its next look,
        #: as (item, reason, the item's newest report event at the old wake).
        self._answerable: dict[str, list[tuple[str, str, str]]] = {}
        #: Per board: the store's change mark and the waking reports last seen.
        self._marks: dict[str, int] = {}
        self._news: dict[str, frozenset[tuple[str, str]]] = {}

    # -- the old side ---------------------------------------------------------

    def note_old_charge(self, conductor_key: str, item_id: str, token: str, moment: float) -> None:
        """A charge the old patrol's probe landed. Any thread; memory only, bounded."""
        if conductor_key.startswith(SHADOW_PREFIX):
            return
        with self._pending_lock:
            held = self._pending.setdefault(conductor_key, [])
            held.append((moment, item_id, token))
            del held[:-MAX_PENDING_CHARGES]
            while len(self._pending) > MAX_BOARDS:
                self._pending.pop(next(iter(self._pending)))

    def note_old_fire(self, fire: OldFire) -> None:
        """Record one turn the old patrol delivered: the charges it carried, and what its
        counters say it was for. A charge waiting for a refused turn's retry rides the
        turn that delivers it."""
        with self._pending_lock:
            held = self._pending.get(fire.board, [])
            mine = [c for c in held if c[0] <= fire.fired_at]
            self._pending[fire.board] = [c for c in held if c[0] > fire.fired_at]
        rows = [
            Wake(
                fire.fired_at,
                fire.board,
                SIDE_OLD,
                item_id,
                reason_of(token, item_id, lambda item: _event_statuses(fire.board, item)),
                token,
            )
            for _moment, item_id, token in mine
        ]
        if "wake" in fire.kinds and not rows:
            rows.append(Wake(fire.fired_at, fire.board, SIDE_OLD, "", REASON_WAKE))
        if "floor" in fire.kinds:
            gap = fire.fired_at - fire.previous_fire if fire.previous_fire > 0 else 0.0
            reason = REASON_BACKSTOP if gap >= _PATROL_BACKSTOP_SECS else REASON_FLOOR
            rows.append(Wake(fire.fired_at, fire.board, SIDE_OLD, "", reason))
        if "fallback" in fire.kinds:
            rows.append(Wake(fire.fired_at, fire.board, SIDE_OLD, "", REASON_FALLBACK))
        if not rows:
            rows.append(Wake(fire.fired_at, fire.board, SIDE_OLD, "", REASON_OTHER))
        self._store.save([], rows, now=self._clock())
        answerable = [(r.item, r.reason) for r in rows if r.item and r.reason in ANSWERABLE]
        if answerable:
            checks = self._answerable.setdefault(fire.board, [])
            checks += [
                (item, reason, _newest_report(fire.board, item)) for item, reason in answerable
            ]
            del checks[:-MAX_PENDING_CHARGES]

    def note_old_tick(self, board: str, kind: str) -> None:
        """Record one old patrol tick that gave no turn: ``quiet``, or ``refused`` (the
        fire found the conductor mid-turn, or its callback failed)."""
        now = self._clock()
        self._store.save([], [Wake(now, board, SIDE_OLD, "", TICK_PREFIX + kind)], now=now)

    def note_turn_end(self, board: str, at: float | None = None) -> None:
        """The conductor's patrol turn on *board* ended at *at* (now when not given). A
        board waiting on it after its own wake counts its next tick from there; a turn
        that ended before that wake is not the one it waits on."""
        now = self._clock()
        ended = now if at is None else at
        found = self._store.boards().get(board)
        if found is None or found.ended or not found.await_end:
            return
        if found.last_wake is not None and ended < found.last_wake:
            return
        found.next_due, found.await_end = ended + TICK_SECS, False
        self._store.save([found], [], now=now)

    # -- the shadow side ------------------------------------------------------

    def poll(self, patrols: dict[str, OldPatrol]) -> list[Wake]:
        """One push window: tick each board whose news is new (:meth:`_news_due`) or whose
        own next tick is due; the rows.

        A due board whose conductor is mid-turn waits: it is looked at again next window
        and ticks once the turn has ended, as the old patrol's timer does not fire into a
        running turn. News does not wait: a report wake is steered into a running turn.
        """
        news = self._news_due(patrols)
        now = self._clock()
        due: set[str] = set()
        for key, board in self._store.boards().items():
            if board.ended or key in news:
                continue
            next_due = board.next_due
            if next_due is None:
                next_due = (board.last_tick or board.created) + TICK_SECS
            if next_due <= now and not self._live.turn(key):
                due.add(key)
        if not news and not due:
            return []
        return self.tick(patrols, only=news | due, pushed=news)

    def _news_due(self, patrols: dict[str, OldPatrol]) -> set[str]:
        """The boards to tick at once: each where a worker's waking report is new, or whose
        old loop is new or replaced.

        The old patrol is pulled forward by such a report (``conductor_wake``) and reads
        the board before the conductor can close the item; a shadow that waited for its
        next tick would find the item closed and never see the wake. A report of
        ``done``, ``blocked`` or ``question`` (``ledger_wake.WAKE_STATUSES``) or a new
        deliverable is news; a board seen for the first time is a baseline. Only a moved
        store change mark costs a board read.
        """
        due: set[str] = set()
        boards = self._store.boards()
        for key, old in patrols.items():
            held = boards.get(key)
            if old.state == OLD_ACTIVE and (held is None or self._starts_over(held, old)):
                # A new, replaced or resumed old loop: start on it now, before its next
                # report, so the seeded budget holds only wakes the old patrol gave.
                due.add(key)
        for key in sorted(set(patrols) | {k for k, b in boards.items() if not b.ended}):
            mark = ledger_probe.board_change_mark(key)
            if self._marks.get(key) == mark:
                continue
            self._marks[key] = mark
            news = self._waking_reports(key)
            before = self._news.get(key)
            self._news[key] = news
            if before is not None and news - before:
                due.add(key)
        return due

    @staticmethod
    def _waking_reports(key: str) -> frozenset[tuple[str, str]]:
        read = ledger_probe._read_board(key)
        found: set[tuple[str, str]] = set()
        for item in read.items if read is not None else []:
            status = (item.status or "").strip()
            if item.last_report_at and status in ledger_wake.WAKE_STATUSES:
                found.add((item.item_id, f"report:{item.last_report_at}"))
            if item.deliverables:
                found.add((item.item_id, f"deliverable:{item.deliverables[0]['seq']}"))
        return frozenset(found)

    def tick(
        self,
        patrols: dict[str, OldPatrol],
        *,
        only: set[str] | None = None,
        pushed: set[str] | frozenset[str] = frozenset(),
    ) -> list[Wake]:
        """One shadow tick over every watched board; the rows it recorded, its charges'
        rows (already written as each landed) first.

        *patrols* is every board with a work-ledger loop in the old loop table. A board
        the shadow holds keeps being ticked when its old loop stops or goes, so a
        never-resumed old loop shows as ``old`` state rows, not as wakes missing on one
        side. A board whose old loop is replaced by another starts over, as the new loop
        does. A board one side raises on is skipped this tick. *only* limits the tick to
        those boards (:meth:`poll`).

        Each board's next tick: after a wake, one interval out until its conductor's
        turn end moves it (:meth:`note_turn_end`); after a quiet tick, one interval out,
        except that a tick in *pushed* (brought forward by news) never delays one already
        due sooner.
        """
        boards = self._store.boards()
        now = self._clock()
        rows: list[Wake] = []
        charged: list[Wake] = []
        touched: list[Board] = []
        for key in sorted(set(boards) | set(patrols)):
            if only is not None and key not in only:
                continue
            old = patrols.get(key, OldPatrol())
            board = boards.get(key)
            if board is not None and board.old_state != old.state:
                rows.append(Wake(now, key, SIDE_OLD, "", STATE_PREFIX + old.state))
                board.old_state = old.state
            if board is None or self._starts_over(board, old):
                if old.state != OLD_ACTIVE:
                    continue
                if board is not None:
                    touched.append(board)
                board = self._start(key, old, now)
                rows.append(Wake(now, key, SIDE_SHADOW, "", STATE_PREFIX + "started"))
            elif board.ended:
                touched.append(board)
                continue
            self._budget.recorded = []
            woke_before = board.last_wake
            try:
                rows += self._tick_board(board, old, now)
            except Exception:  # noqa: BLE001 - one board's fault must not stop the others
                logger.warning("patrol shadow: tick failed for one board", exc_info=True)
            charged += self._budget.recorded
            rows += self._answered(key, self._budget.recorded, now)
            self._schedule(board, now, woke=board.last_wake != woke_before, pushed=key in pushed)
            touched.append(board)
        self._store.save(touched, rows, now=now)
        return charged + rows

    @staticmethod
    def _schedule(board: Board, now: float, *, woke: bool, pushed: bool) -> None:
        """Set *board*'s next tick after one at *now*."""
        fresh = now + TICK_SECS
        if woke:
            board.next_due, board.await_end = fresh, True
        elif pushed and board.next_due is not None and board.next_due > now:
            board.next_due = min(board.next_due, fresh)
        else:
            board.next_due, board.await_end = fresh, False

    def _answered(self, key: str, charged: list[Wake], now: float) -> list[Wake]:
        """At the shadow's first look after an old stale or recheck wake: a ``fixed:``
        row for each one the shadow did not give and that is already answered. Answered
        means the item is gone from a board read whole, or closed, its worker is
        running, or it has a report event other than its newest at the old wake, both
        read (an empty read at either look proves nothing).

        shortcut: the checks live in memory, so a restart between the old wake and the
        shadow's next look drops them and those wakes stay in ``only old``; persist
        them if the report shows such rows after a restart.
        """
        checks = self._answerable.pop(key, [])
        if not checks:
            return []
        mine = {(w.item, w.reason) for w in charged}
        read = ledger_probe._read_board(key)
        whole = read is not None and read.all_readable
        items = {item.item_id: item for item in (read.items if read is not None else [])}
        rows: list[Wake] = []
        for item_id, reason, report in checks:
            if (item_id, reason) in mine:
                continue
            item = items.get(item_id)
            if item is None:
                # Gone only when the board read whole; an unreadable item proves nothing.
                answered = whole
            else:
                newest = _newest_report(key, item_id)
                answered = (
                    item.is_terminal
                    or self._live.running(item.worker_session_key or "")
                    or bool(report and newest and newest != report)
                )
            if answered:
                rows.append(Wake(now, key, SIDE_SHADOW, item_id, FIXED_PREFIX + reason))
        return rows

    @staticmethod
    def _starts_over(board: Board, old: OldPatrol) -> bool:
        """Whether *board* starts over: a new loop replaced its old one, it ended and its
        old loop (resumed, or still active past a terminal read) has open work, or it
        was made under an earlier clock, whose streak is not counted the same way."""
        if old.state != OLD_ACTIVE:
            return False
        if old.loop_id and old.loop_id != board.old_loop:
            return True
        if board.clock != CLOCK and not board.ended:
            return True
        return board.ended and ledger_probe.has_open_items(board.board)

    def _start(self, key: str, old: OldPatrol, now: float) -> Board:
        """A board the shadow starts on, where the old patrol stands now: its budget and
        seen sets seeded from the old patrol's, its streak and stamps copied."""
        ledger_wake.seed_from(key, identity(key), watcher=identity(key))
        return Board(
            board=key,
            created=old.created or now,
            streak=old.streak,
            last_wake=old.last_fire or None,
            delivered_rev=old.delivered_rev,
            seen_fp=old.seen_fp,
            old_state=old.state,
            old_loop=old.loop_id,
        )

    def _tick_board(self, board: Board, old: OldPatrol, now: float) -> list[Wake]:
        key = board.board
        committed, board.last_tick = board.last_tick or 0.0, now
        if old.state != OLD_ACTIVE and self._finished(key):
            # Nothing left to patrol and no old loop to compare with: the board ends.
            board.ended = True
            return [Wake(now, key, SIDE_SHADOW, "", STATE_PREFIX + "ended")]
        # The person-wait hold (``tick_bounds._holds_for_person_wait``): no turn, no streak.
        fp = ledger_probe.person_wait_fingerprint(key, worker_closed=self._live.closed) or ""
        if fp and fp == board.seen_fp and ledger_probe.person_wait_asked(key):
            return []
        probe = ledger_probe.WorkLedgerProbe(
            worker_running=self._live.running,
            worker_closed=self._live.closed,
            worker_looping=self._live.looping,
            worker_loop_held=self._live.held,
            worker_background=self._live.background,
            budget=self._budget,
        )
        self._budget.now, self._budget.after, self._budget.recorded = now, committed, []
        verdict = irq.poll(identity(key), json.dumps({"conductor": key}), probe)
        if verdict.outcome is irq.Outcome.TERMINAL:
            board.ended = True
            return [Wake(now, key, SIDE_SHADOW, "", STATE_PREFIX + "ended")]
        if verdict.outcome is irq.Outcome.WAKE:
            rows = [] if self._budget.recorded else [Wake(now, key, SIDE_SHADOW, "", REASON_WAKE)]
            woke = True
        elif verdict.outcome is irq.Outcome.FALLBACK:
            rows, woke = [Wake(now, key, SIDE_SHADOW, "", REASON_FALLBACK)], True
        else:
            rows = self._quiet(board, old, probe.revision, now)
            woke = bool(rows)
        if woke:
            board.streak = 0
            board.last_wake = now
            if isinstance(probe.revision, str):
                board.delivered_rev = probe.revision
            board.seen_fp = fp
        return rows

    @staticmethod
    def _finished(key: str) -> bool:
        """Whether *key*'s ledger is gone, or read whole with no open item."""
        if ledger_probe.ledger_gone(key):
            return True
        read = ledger_probe._read_board(key)
        return (
            read is not None and read.all_readable and all(item.is_terminal for item in read.items)
        )

    def _quiet(self, board: Board, old: OldPatrol, revision: str | None, now: float) -> list[Wake]:
        """A quiet tick: the streak, the floor and its code check, and the backstop."""
        board.streak += 1
        # ``gate._ledger_is_idle``: never while the conductor's own recent turns failed.
        idle = old.failures == 0 and bool(board.delivered_rev) and revision == board.delivered_rev
        floor = _IDLE_LEDGER_QUIET_FLOOR if idle else _MAX_QUIET_STREAK
        reached = board.streak >= floor
        backstop = _backstop(board, now)
        if reached and backstop == "clear" and self._floor_is_quiet(board.board, idle):
            board.streak = 0
            return []
        if backstop == "due":
            return [Wake(now, board.board, SIDE_SHADOW, "", REASON_BACKSTOP)]
        if reached:
            return [Wake(now, board.board, SIDE_SHADOW, "", REASON_FLOOR)]
        return []

    def _floor_is_quiet(self, key: str, idle: bool) -> bool:
        """``patrol_floor._floor_check_is_quiet`` with the shadow's own idle answer."""
        facts = ledger_probe.floor_facts(
            key,
            ledger_idle=idle,
            running=self._live.running,
            closed=self._live.closed,
            looping=self._live.looping,
            held=self._live.held,
            failing=self._live.failing,
        )
        return not ledger_floor_check.decide(facts).wake
