"""The patrol shadow: the Event side works out the patrol's wakes and records them.

Drives the real work-ledger store, the real ``WorkLedgerProbe`` and the real floor check
through :class:`kiro_crew.events.ledger_source.LedgerShadow`, on a clock the test sets.
The old patrol's own state (its rate file) must come out of every shadow tick untouched.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import ledger_wake as lw
from kiro_crew import work_ledger
from kiro_crew.events import ledger_report, ledger_shadow_store
from kiro_crew.events.ledger_shadow_store import SIDE_OLD, SIDE_SHADOW, ShadowStore, Wake
from kiro_crew.events.ledger_source import (
    TICK_SECS,
    LedgerShadow,
    Liveness,
    OldFire,
    OldPatrol,
    identity,
    reason_of,
)

CONDUCTOR = "chat-conductor"
WORKER = "chat-worker"
T0 = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


class _Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now


def _item(decision: str = "") -> str:
    work_ledger.ensure_conductor(CONDUCTOR, goal="ship it")
    created = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title="port the gate", acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    work_ledger.apply_conductor_action(
        CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER
    )
    if decision:
        work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision=decision)
    return item_id


def _shadow(tmp_path, clock: _Clock, **live) -> LedgerShadow:
    store = ShadowStore(tmp_path / "shadow.db")
    return LedgerShadow(store, Liveness(**live), clock=clock)


ACTIVE = {CONDUCTOR: OldPatrol(state="active")}


def _ticks(shadow: LedgerShadow, clock: _Clock, count: int, patrols=None) -> list[Wake]:
    rows: list[Wake] = []
    for _ in range(count):
        clock.now += TICK_SECS
        rows += shadow.tick(ACTIVE if patrols is None else patrols)
    return [row for row in rows if not row.reason.startswith("state:")]


def _real_probe_wakes() -> list[str]:
    """One tick of the probe on the OLD patrol's own budget, as its gate runs it."""
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    class _Job:
        id = "loop-1"

    class _Ctx:
        message = json.dumps({"conductor": CONDUCTOR})
        job = _Job()

    probe = WorkLedgerProbe()
    probe.identity(_Ctx())
    return [o.key for o in probe.observe(_Ctx()).observations]


def test_a_question_report_is_recorded_with_its_item_and_status(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="question", summary="which?")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=lambda _k: True)
    rows = _ticks(shadow, clock, 1)
    assert [(r.side, r.item, r.reason) for r in rows] == [(SIDE_SHADOW, item_id, "report:question")]
    assert _ticks(shadow, clock, 1) == [], "a re-read wakes nobody"


def test_the_shadow_never_spends_or_masks_the_old_patrols_wake(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="blocked", summary="no rights")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=lambda _k: True)
    assert len(_ticks(shadow, clock, 2)) == 1
    assert not lw._rate_path(CONDUCTOR).exists(), "the old patrol's rate file is not written"
    assert lw._rate_path(identity(CONDUCTOR)).exists()
    assert len(_real_probe_wakes()) == 1, "the old patrol still wakes on the same report"


def test_a_closed_worker_with_the_move_is_recorded_stale(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, closed=lambda key: key == WORKER)
    rows = _ticks(shadow, clock, 1)
    assert [(r.item, r.reason) for r in rows] == [(item_id, "stale")]


def test_the_floor_its_code_check_and_the_backstop(tmp_path):
    """Ten quiet ticks reach the floor; a quiet check spends nothing; 2 h without a wake
    is the backstop whatever the check says."""
    item_id = _item(decision="budget: 600m")
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=lambda _k: True)
    assert _ticks(shadow, clock, 9) == []
    floor = _ticks(shadow, clock, 1)
    assert [(r.item, r.reason) for r in floor] == [("", "floor")], "not idle: the check wakes"
    woke_at = clock.now
    assert _ticks(shadow, clock, 10) == [], "idle and in budget: the check is quiet"
    rest = _ticks(shadow, clock, 14)
    assert [(r.reason, r.ts - woke_at) for r in rest] == [("backstop", 7200.0)]


def test_a_restart_carries_the_streak_on(tmp_path):
    item_id = _item(decision="budget: 600m")
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    clock = _Clock()
    assert _ticks(_shadow(tmp_path, clock, running=lambda _k: True), clock, 6) == []
    again = _shadow(tmp_path, clock, running=lambda _k: True)
    assert ShadowStore(tmp_path / "shadow.db").boards()[CONDUCTOR].next_due == clock.now + TICK_SECS
    assert [r.reason for r in _ticks(again, clock, 4)] == ["floor"]


def test_an_old_patrol_that_stops_is_recorded_and_the_shadow_goes_on(tmp_path):
    item_id = _item()
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=lambda _k: True)
    _ticks(shadow, clock, 1)
    stopped = {CONDUCTOR: OldPatrol(state="stopped:fingerprint")}
    clock.now += TICK_SECS
    states = [r for r in shadow.tick(stopped) if r.reason.startswith("state:")]
    assert [(r.side, r.reason) for r in states] == [(SIDE_OLD, "state:stopped:fingerprint")]
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="done", summary="merged")
    assert [r.reason for r in _ticks(shadow, clock, 1, stopped)] == ["report:done"]
    result = ledger_report.pair(ledger_shadow_store.read_wakes(tmp_path / "shadow.db"))
    assert result.summary()["old_stopped"] == 1
    assert result.only_shadow == [] and result.only_old == []


def test_an_old_turn_is_named_by_the_charges_its_probe_landed(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="question", summary="which?")
    event_id = work_ledger.read_events(CONDUCTOR, item_id)[-1].id
    shadow = _shadow(tmp_path, _Clock())
    remove = lw.observe_charges(shadow.note_old_charge)
    try:
        assert lw.note_wake(CONDUCTOR, item_id, token=event_id, watcher="loop-1", now=T0 + 10)
    finally:
        remove()
    shadow.note_old_charge(identity(CONDUCTOR), item_id, "ev-shadow", T0 + 11)
    shadow.note_old_fire(OldFire(CONDUCTOR, T0 + 20, T0, frozenset({"wake"})))
    shadow.note_old_fire(OldFire(CONDUCTOR, T0 + 9000, T0 + 20, frozenset({"floor"})))
    shadow.note_old_fire(OldFire(CONDUCTOR, T0 + 9100, T0 + 9000, frozenset()))
    rows = ledger_shadow_store.read_wakes(tmp_path / "shadow.db")
    assert [(r.side, r.item, r.reason, r.token) for r in rows] == [
        (SIDE_OLD, item_id, "report:question", event_id),
        (SIDE_OLD, "", "backstop", ""),
        (SIDE_OLD, "", "other", ""),
    ]


def test_a_charge_observer_that_raises_never_touches_the_wake():
    told: list[tuple] = []

    def broken(*args):
        told.append(args)
        raise RuntimeError("observer defect")

    remove = lw.observe_charges(broken)
    try:
        assert lw.note_wake(CONDUCTOR, "it_aaaa1111", token="ev-1", watcher="w", now=T0)
    finally:
        remove()
    assert told == [(CONDUCTOR, "it_aaaa1111", "ev-1", T0)]
    assert lw.already_woke(CONDUCTOR, "it_aaaa1111", "ev-1", watcher="w")
    assert lw._CHARGE_OBSERVERS == []


def test_a_shadow_started_late_does_not_replay_a_wake_already_given(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="question", summary="which?")
    assert len(_real_probe_wakes()) == 1, "the old patrol woke on it before the shadow ran"
    before = lw._rate_path(CONDUCTOR).read_bytes()
    clock = _Clock()
    assert _ticks(_shadow(tmp_path, clock, running=lambda _k: True), clock, 1) == []
    assert lw._rate_path(CONDUCTOR).read_bytes() == before, "the old budget is only read"


def test_a_replaced_old_loop_starts_the_board_over(tmp_path):
    _item(decision="budget: 600m")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=lambda _k: True)
    first = {CONDUCTOR: OldPatrol(state="active", loop_id="nl-1")}
    _ticks(shadow, clock, 3, first)
    assert ShadowStore(tmp_path / "shadow.db").boards()[CONDUCTOR].streak == 3
    clock.now += TICK_SECS
    rows = shadow.tick({CONDUCTOR: OldPatrol(state="active", loop_id="nl-2")})
    assert [r.reason for r in rows if r.reason.startswith("state:")] == ["state:started"]
    board = ShadowStore(tmp_path / "shadow.db").boards()[CONDUCTOR]
    assert (board.old_loop, board.streak) == ("nl-2", 1)


def test_an_unreadable_item_does_not_end_a_stopped_board(tmp_path):
    item_id = _item()
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=lambda _k: True)
    _ticks(shadow, clock, 1)
    (work_ledger.items_dir(CONDUCTOR) / f"{item_id}.json").write_text("{", encoding="utf-8")
    clock.now += TICK_SECS
    rows = shadow.tick({CONDUCTOR: OldPatrol(state="stopped:user-stopped")})
    assert "state:ended" not in [r.reason for r in rows]
    assert not ShadowStore(tmp_path / "shadow.db").boards()[CONDUCTOR].ended


def test_a_failed_conductor_turn_keeps_the_floor_awake(tmp_path):
    """``gate._ledger_is_idle``: never idle while the conductor's turns fail."""
    item_id = _item(decision="budget: 600m")
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=lambda _k: True)
    assert [r.reason for r in _ticks(shadow, clock, 10)] == ["floor"]
    failing = {CONDUCTOR: OldPatrol(state="active", failures=1)}
    assert [r.reason for r in _ticks(shadow, clock, 10, failing)] == ["floor"]


def test_a_charge_recorded_by_a_tick_that_died_is_not_recorded_twice(tmp_path):
    store = ShadowStore(tmp_path / "shadow.db")

    def wake(ts: float) -> Wake:
        return Wake(ts, CONDUCTOR, SIDE_SHADOW, "it_aaaa1111", "report:done", "ev-1")

    assert store.add_charge(wake(T0 + 10), after=T0)
    assert not store.add_charge(wake(T0 + 20), after=T0), "the same charge, re-charged"
    assert store.add_charge(wake(T0 + 30), after=T0 + 20), "a later charge of the token"


def test_seed_from_gives_the_target_the_sources_seen_set_and_leaves_it_alone():
    lw.note_wake(CONDUCTOR, "it_aaaa1111", token="ev-1", watcher="loop-1", now=T0)
    before = lw._rate_path(CONDUCTOR).read_bytes()
    assert lw.seed_from(CONDUCTOR, "copy", watcher="mine")
    assert lw.already_woke("copy", "it_aaaa1111", "ev-1", watcher="mine")
    assert lw._rate_path(CONDUCTOR).read_bytes() == before


def test_a_long_board_key_is_kept_whole(tmp_path):
    key = "chat-" + "x" * 400
    store = ShadowStore(tmp_path / "shadow.db")
    store.save([ledger_shadow_store.Board(key, T0)], [Wake(T0, key, SIDE_OLD, "", "floor")], now=T0)
    assert list(store.boards()) == [key]
    assert ledger_shadow_store.read_wakes(tmp_path / "shadow.db")[0].board == key


@pytest.mark.parametrize(
    "token, reason",
    [
        ("stall:3", "stale"),
        ("deliverable:4", "deliverable"),
        ("undelivered:t", "undelivered"),
        ("recheck:t", "recheck"),
        ("posture:tight", "posture"),
        ("growth:1.0", "growth"),
        ("all-accepted:x", "all-closed"),
        ("", "wake"),
        ("ev-unknown", "report"),
        ("ev-1", "report:blocked"),
    ],
)
def test_each_charge_token_names_its_reason(token, reason):
    assert reason_of(token, "it_aaaa1111", lambda _item: {"ev-1": "blocked"}) == reason


def test_the_records_hold_no_message_text(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(
        CONDUCTOR, item_id, status="question", summary="SECRET-SUMMARY-TEXT"
    )
    clock = _Clock()
    _ticks(_shadow(tmp_path, clock, running=lambda _k: True), clock, 1)
    assert b"SECRET-SUMMARY-TEXT" not in (tmp_path / "shadow.db").read_bytes()


def test_the_wake_rows_are_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger_shadow_store, "MAX_WAKE_ROWS", 3)
    store = ShadowStore(tmp_path / "shadow.db")
    store.save([], [Wake(T0 + i, CONDUCTOR, SIDE_OLD, "", "floor") for i in range(5)], now=T0)
    assert [r.ts for r in ledger_shadow_store.read_wakes(tmp_path / "shadow.db")] == [
        T0 + 2,
        T0 + 3,
        T0 + 4,
    ]
    store.save([], [Wake(T0, CONDUCTOR, SIDE_OLD, "", "floor")], now=T0 + 31 * 86400)
    assert ledger_shadow_store.read_wakes(tmp_path / "shadow.db") == []


def test_nothing_is_written_before_the_first_tick(tmp_path):
    assert ShadowStore(tmp_path / "shadow.db").boards() == {}
    assert not (tmp_path / "shadow.db").exists()


def test_the_report_pairs_within_one_tick_and_lists_the_rest():
    def wake(ts: float, side: str, item: str = "it_aaaa1111", reason: str = "report:done"):
        return Wake(T0 + ts, CONDUCTOR, side, item, reason)

    rows = [
        wake(0, SIDE_OLD),
        wake(200, SIDE_SHADOW),
        wake(1000, SIDE_OLD, reason="report:blocked"),
        wake(1400, SIDE_SHADOW, reason="report:blocked"),
        wake(3000, SIDE_SHADOW, item="", reason="floor"),
    ]
    result = ledger_report.pair(rows)
    assert result.summary() == {
        "paired": 1,
        "only_old": 1,
        "only_shadow": 2,
        "old_stopped": 0,
        "fixed_before_look": 0,
        "old_quiet_ticks": 0,
        "old_refused_ticks": 0,
        "max_gap_secs": 200.0,
    }
    assert "only shadow: 2" in ledger_report.render(result)


def test_the_report_pairs_in_time_order():
    def wake(ts: float, side: str) -> Wake:
        return Wake(T0 + ts, CONDUCTOR, side, "it_aaaa1111", "report:done")

    rows = [wake(0, SIDE_SHADOW), wake(250, SIDE_OLD), wake(305, SIDE_SHADOW), wake(550, SIDE_OLD)]
    assert ledger_report.pair(rows).summary()["paired"] == 2


def test_the_floor_and_the_backstop_pair_as_one_quiet_floor_turn():
    rows = [
        Wake(T0, CONDUCTOR, SIDE_OLD, "", "backstop"),
        Wake(T0 + 100, CONDUCTOR, SIDE_SHADOW, "", "floor"),
    ]
    assert ledger_report.pair(rows).summary()["paired"] == 1


def test_a_stop_before_the_window_still_counts(tmp_path):
    store = ShadowStore(tmp_path / "shadow.db")
    store.save(
        [],
        [
            Wake(T0, CONDUCTOR, SIDE_OLD, "", "state:stopped:user-stopped"),
            Wake(T0 + 9000, CONDUCTOR, SIDE_SHADOW, "it_aaaa1111", "report:done"),
        ],
        now=T0 + 9000,
    )
    rows = ledger_shadow_store.read_wakes(tmp_path / "shadow.db", since=T0 + 3600)
    assert ledger_report.pair(rows).summary()["old_stopped"] == 1


def test_the_newest_state_of_a_board_outlives_the_row_bounds(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger_shadow_store, "MAX_WAKE_ROWS", 1)
    store = ShadowStore(tmp_path / "shadow.db")
    store.save([], [Wake(T0, CONDUCTOR, SIDE_OLD, "", "state:none")], now=T0)
    store.save([], [Wake(T0 + i, CONDUCTOR, SIDE_OLD, "", "floor") for i in (1, 2)], now=T0)
    reasons = [r.reason for r in ledger_shadow_store.read_wakes(tmp_path / "shadow.db")]
    assert reasons == ["state:none", "floor"]


def test_a_new_waking_report_ticks_the_board_at_once(tmp_path):
    """Before the conductor can close the item, as the old patrol's push does."""
    item_id = _item()
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=lambda _k: True)
    _ticks(shadow, clock, 1)
    assert shadow.poll(ACTIVE) == [], "the first look is a baseline"
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    assert shadow.poll(ACTIVE) == [], "progress wakes nobody"
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="done", summary="merged")
    clock.now += 10
    rows = [r for r in shadow.poll(ACTIVE) if not r.reason.startswith("state:")]
    assert [(r.item, r.reason) for r in rows] == [(item_id, "report:done")]
    assert shadow.poll(ACTIVE) == [], "nothing new since"


def test_an_ended_board_starts_over_when_its_resumed_loop_has_new_work(tmp_path):
    first = _item()
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=lambda _k: True)
    looped = {CONDUCTOR: OldPatrol(state="active", loop_id="nl-1")}
    paused = {CONDUCTOR: OldPatrol(state="stopped:manual", loop_id="nl-1")}
    _ticks(shadow, clock, 1, looped)
    work_ledger.apply_conductor_action(CONDUCTOR, "close", item_id=first, state="abandoned")
    clock.now += TICK_SECS
    assert "state:ended" in [r.reason for r in shadow.tick(paused)]
    clock.now += TICK_SECS
    assert [r.reason for r in shadow.tick(looped)] == ["state:active"], "no open work yet"
    second = _item()
    assert shadow.poll(looped) != [], "the resumed loop's new work starts the board over"
    work_ledger.apply_worker_report(CONDUCTOR, second, status="question", summary="which?")
    clock.now += TICK_SECS
    assert [(r.item, r.reason) for r in shadow.tick(looped)] == [(second, "report:question")]


# -- the turn-end clock (S1) -------------------------------------------------------


def _worker_only(key: str) -> bool:
    return key == WORKER


def _board(tmp_path) -> ledger_shadow_store.Board:
    return ShadowStore(tmp_path / "shadow.db").boards()[CONDUCTOR]


def _at(shadow: LedgerShadow, clock: _Clock, when: float, patrols=None) -> list[Wake]:
    clock.now = when
    rows = shadow.poll(ACTIVE if patrols is None else patrols)
    return [row for row in rows if not row.reason.startswith("state:")]


def test_after_a_wake_the_next_tick_counts_from_the_conductors_turn_end(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="question", summary="which?")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=_worker_only)
    assert [r.reason for r in _at(shadow, clock, T0)] == ["report:question"]
    assert (_board(tmp_path).next_due, _board(tmp_path).await_end) == (T0 + TICK_SECS, True)
    clock.now = T0 + 200
    shadow.note_turn_end(CONDUCTOR)
    _at(shadow, clock, T0 + 499)
    assert _board(tmp_path).last_tick == T0, "not due yet: one interval after the turn end"
    _at(shadow, clock, T0 + 500)
    assert _board(tmp_path).last_tick == T0 + 500
    clock.now = T0 + 700
    shadow.note_turn_end(CONDUCTOR)
    assert _board(tmp_path).next_due == T0 + 800, "a quiet tick waits on no turn"


def test_the_floor_comes_ten_ticks_after_the_turn_end(tmp_path):
    """The old patrol's floor lands 3001 to 3009 s after the turn end (F1): ten quiet
    ticks counted from the turn end, not from the wake."""
    item_id = _item(decision="budget: 600m")
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=_worker_only)
    failing = {CONDUCTOR: OldPatrol(state="active", streak=9, failures=1)}
    assert [r.reason for r in _at(shadow, clock, T0, failing)] == ["floor"]
    clock.now = T0 + 240
    shadow.note_turn_end(CONDUCTOR)
    end = T0 + 240
    rows: list[Wake] = []
    for k in range(1, 10):
        rows += _at(shadow, clock, end + k * TICK_SECS, failing)
    rows += _at(shadow, clock, end + 10 * TICK_SECS - 1, failing)
    assert rows == []
    assert [(r.reason, r.ts - end) for r in _at(shadow, clock, end + 3000, failing)] == [
        ("floor", 3000.0)
    ]


def test_a_due_tick_waits_while_the_conductor_is_mid_turn(tmp_path):
    _item(decision="budget: 600m")
    clock = _Clock()
    busy = {"on": False}
    shadow = _shadow(
        tmp_path, clock, running=lambda _k: True, turn=lambda key: key == CONDUCTOR and busy["on"]
    )
    _at(shadow, clock, T0)
    _at(shadow, clock, T0 + TICK_SECS)
    assert _board(tmp_path).last_tick == T0 + TICK_SECS, "background work holds no tick"
    busy["on"] = True
    _at(shadow, clock, T0 + 2 * TICK_SECS)
    _at(shadow, clock, T0 + 4 * TICK_SECS)
    assert _board(tmp_path).last_tick == T0 + TICK_SECS, "no tick into a running turn"
    busy["on"] = False
    _at(shadow, clock, T0 + 4 * TICK_SECS + 10)
    assert _board(tmp_path).last_tick == T0 + 4 * TICK_SECS + 10, "it runs once the turn ended"


def test_news_does_not_wait_for_a_running_turn(tmp_path):
    item_id = _item()
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, turn=lambda _k: True)
    _at(shadow, clock, T0)
    _at(shadow, clock, T0 + 10)
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="done", summary="merged")
    assert [(r.item, r.reason) for r in _at(shadow, clock, T0 + 20)] == [(item_id, "report:done")]


def test_a_turn_end_before_the_wake_is_not_the_one_it_waits_on(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="question", summary="which?")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock, running=_worker_only)
    _at(shadow, clock, T0)
    clock.now = T0 - 5
    shadow.note_turn_end(CONDUCTOR)
    assert (_board(tmp_path).next_due, _board(tmp_path).await_end) == (T0 + TICK_SECS, True)
    _at(shadow, clock, T0 + TICK_SECS)
    assert _board(tmp_path).last_tick == T0 + TICK_SECS, "no turn end: one interval out"


# -- two clocks are never compared ----------------------------------------------------


_GRID_SCHEMA = """
CREATE TABLE wake(seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
  board TEXT NOT NULL, side TEXT NOT NULL, item TEXT NOT NULL, reason TEXT NOT NULL,
  token TEXT NOT NULL DEFAULT '');
CREATE TABLE board(board TEXT PRIMARY KEY, created REAL NOT NULL,
  streak INTEGER NOT NULL DEFAULT 0, last_wake REAL, delivered_rev TEXT NOT NULL DEFAULT '',
  seen_fp TEXT NOT NULL DEFAULT '', last_tick REAL, old_state TEXT NOT NULL DEFAULT '',
  old_loop TEXT NOT NULL DEFAULT '', ended INTEGER NOT NULL DEFAULT 0);
"""


def _grid_file(path) -> None:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(str(path))) as db, db:
        db.executescript(_GRID_SCHEMA)
        db.execute(
            "INSERT INTO wake(ts, board, side, item, reason) VALUES (?, ?, 'old', '', 'floor')",
            (T0, CONDUCTOR),
        )
        db.execute(
            "INSERT INTO board(board, created, streak, last_tick, old_state)"
            " VALUES (?, ?, 7, ?, 'active')",
            (CONDUCTOR, T0, T0),
        )


def test_a_file_of_the_grid_clock_reads_as_that_clock(tmp_path):
    path = tmp_path / "shadow.db"
    _grid_file(path)
    assert [r.clock for r in ledger_shadow_store.read_wakes(path)] == [
        ledger_shadow_store.CLOCK_GRID
    ], "read-only, before any open by this build"
    board = ShadowStore(path).boards()[CONDUCTOR]
    assert (board.clock, board.streak, board.next_due) == (ledger_shadow_store.CLOCK_GRID, 7, None)


def test_a_board_of_the_grid_clock_starts_over_on_the_turn_end_clock(tmp_path):
    _item(decision="budget: 600m")
    _grid_file(tmp_path / "shadow.db")
    clock = _Clock()
    clock.now = T0 + TICK_SECS
    shadow = _shadow(tmp_path, clock, running=_worker_only)
    rows = shadow.poll(ACTIVE)
    assert [(r.side, r.reason, r.clock) for r in rows] == [
        (SIDE_SHADOW, "state:started", ledger_shadow_store.CLOCK_TURN_END)
    ]
    board = _board(tmp_path)
    assert (board.clock, board.streak) == (ledger_shadow_store.CLOCK_TURN_END, 1)


def test_the_report_pairs_each_clock_apart():
    grid, turn_end = ledger_shadow_store.CLOCK_GRID, ledger_shadow_store.CLOCK_TURN_END
    rows = [
        Wake(T0, CONDUCTOR, SIDE_OLD, "it_aaaa1111", "report:done", clock=grid),
        Wake(T0 + 5, CONDUCTOR, SIDE_SHADOW, "it_aaaa1111", "report:done", clock=turn_end),
        Wake(T0 + 900, CONDUCTOR, SIDE_OLD, "", "floor", clock=turn_end),
        Wake(T0 + 950, CONDUCTOR, SIDE_SHADOW, "", "floor", clock=turn_end),
    ]
    assert ledger_report.pair(rows).summary()["paired"] == 1, "never across two clocks"
    results = ledger_report.by_clock(rows)
    assert {c: r.summary()["paired"] for c, r in results.items()} == {turn_end: 1, grid: 0}
    text = ledger_report.render_clocks(results)
    assert text.index("clock turn-end:") < text.index("clock grid:")


# -- what the old side did that the shadow only records (S2, S3) -----------------------


def _old_stale(shadow: LedgerShadow, item_id: str, at: float) -> None:
    from kiro_crew.probes import work_ledger as ledger_probe

    token = f"{ledger_probe._STALL_KEY}:progress::::open"
    shadow.note_old_charge(CONDUCTOR, item_id, token, at - 1)
    shadow.note_old_fire(OldFire(CONDUCTOR, at, T0, frozenset({"wake"})))


def test_an_old_stale_wake_answered_before_the_shadow_looked_is_counted_apart(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock)
    _at(shadow, clock, T0)
    _old_stale(shadow, item_id, T0 + 60)
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="back")
    late = T0 + 4 * TICK_SECS  # the look waited out a long conductor turn
    fixed = [r for r in _at(shadow, clock, late) if r.reason.startswith("fixed:")]
    assert [(r.side, r.item, r.reason) for r in fixed] == [(SIDE_SHADOW, item_id, "fixed:stale")]
    result = ledger_report.pair(ledger_shadow_store.read_wakes(tmp_path / "shadow.db"))
    assert [(r.item, r.reason) for r in result.fixed_before_look] == [(item_id, "stale")]
    assert result.only_old == [], "not read as a wake the shadow missed"


def test_an_old_stale_wake_still_open_at_the_shadows_look_stays_a_miss(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock)
    _at(shadow, clock, T0)
    _old_stale(shadow, item_id, T0 + 60)
    rows = _at(shadow, clock, T0 + TICK_SECS)
    assert [r for r in rows if r.reason.startswith("fixed:")] == []
    result = ledger_report.pair(ledger_shadow_store.read_wakes(tmp_path / "shadow.db"))
    assert [(r.item, r.reason) for r in result.only_old] == [(item_id, "stale")]


def test_the_old_sides_quiet_and_refused_ticks_are_recorded_not_paired(tmp_path):
    clock = _Clock()
    shadow = _shadow(tmp_path, clock)
    shadow.note_old_tick(CONDUCTOR, "quiet")
    clock.now += 15
    shadow.note_old_tick(CONDUCTOR, "refused")
    result = ledger_report.pair(ledger_shadow_store.read_wakes(tmp_path / "shadow.db"))
    summary = result.summary()
    assert (summary["old_quiet_ticks"], summary["old_refused_ticks"]) == (1, 1)
    assert (summary["only_old"], summary["paired"]) == (0, 0)
    assert "old refused ticks: 1" in ledger_report.render(result)
    only_ticks = ledger_report.by_clock(ledger_shadow_store.read_wakes(tmp_path / "shadow.db"))
    assert [r.summary()["old_refused_ticks"] for r in only_ticks.values()] == [1]


def test_an_item_missing_from_a_partial_read_is_not_answered(tmp_path):
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock)
    _at(shadow, clock, T0)
    _old_stale(shadow, item_id, T0 + 60)
    (work_ledger.items_dir(CONDUCTOR) / f"{item_id}.json").write_text("{", encoding="utf-8")
    rows = _at(shadow, clock, T0 + TICK_SECS)
    assert [r for r in rows if r.reason.startswith("fixed:")] == []


@pytest.mark.parametrize("fails_at", ["the old wake", "the look"])
def test_a_failed_event_read_is_not_an_answer(tmp_path, monkeypatch, fails_at):
    """The store answers an unreadable event log with no events, so an empty read at
    either look must not count as a changed report."""
    item_id = _item()
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on it")
    clock = _Clock()
    shadow = _shadow(tmp_path, clock)
    _at(shadow, clock, T0)
    real = work_ledger.read_events

    def empty(*_args, **_kwargs):
        return []

    if fails_at == "the old wake":
        monkeypatch.setattr(work_ledger, "read_events", empty)
    _old_stale(shadow, item_id, T0 + 60)
    monkeypatch.setattr(work_ledger, "read_events", empty if fails_at == "the look" else real)
    rows = _at(shadow, clock, T0 + TICK_SECS)
    monkeypatch.setattr(work_ledger, "read_events", real)
    assert [r for r in rows if r.reason.startswith("fixed:")] == []
