"""Through a host memory stall the watchdog exits only once the guard has nothing left.

``LoopStallWatchdog`` with a ``tree_hold``: when a silence that read a memory stall
reaches its budget, each poll asks the guard's off-loop step to stop the one tree it
would pick, and holds while it stops one, while one is left, and for the settle after
the last stop. It exits once nothing is left, or at the outer bound. A wedge with no
stall exits on the budget as before. Each hold and exit writes a reason record. The
fake-clock tests record every arm, exit, step and record.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import session_memory_guard as guard
from kiro_crew import session_memory_guard_hold as hold
from kiro_crew.dashboard import watchdog_reasons
from kiro_crew.dashboard.loop_watchdog import (
    HOST_STALL_GRACE_MAX_SECS,
    HOST_STALL_SETTLE_SECS,
    PAGING_GRACE_MAX_SECS,
    LoopStallWatchdog,
)

_BUDGET = 25.0
_POLL = 5.0


def _tree(label: str, rss_mb: int = 4096, owners: tuple[str, ...] = ("chat-1",)) -> hold.TreeNote:
    return hold.TreeNote(label, guard.TIER_TEST, rss_mb, 3, owners, "it_1")


class _ModuleOs:
    """``os`` for :mod:`kiro_crew.atomic_write` alone (which writes the spool), with
    ``write`` replaced: patching that module's own binding leaves the stdlib
    ``os.write`` every other thread uses alone."""

    def __init__(self, write: Any) -> None:
        self.write = write

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)


def _patch_spool_write(monkeypatch: pytest.MonkeyPatch, write: Any) -> None:
    from kiro_crew import atomic_write

    monkeypatch.setattr(atomic_write, "os", _ModuleOs(write))


class _Hold:
    """A guard step that returns the scripted steps, then "nothing left"."""

    def __init__(self, steps: list[hold.Step]) -> None:
        self.steps = list(steps)
        self.calls = 0
        self.resets = 0
        self.last_psi: float | None = 40.0
        self.last_free_gb: float | None = 1.0

    def step(self) -> hold.Step:
        self.calls += 1
        return self.steps.pop(0) if self.steps else hold.Step(True)

    def reset(self) -> None:
        self.resets += 1

    def reading(self) -> dict[str, Any]:
        return {"psi_full_avg10": self.last_psi, "free_gb": self.last_free_gb}

    def survey(self) -> tuple[hold.TreeNote, ...]:
        return (_tree("heavy", 9000),)


class _Fixture:
    def __init__(
        self, steps: list[hold.Step], *, desktop_hosted: bool = False, stall_after: float = 20.0
    ) -> None:
        self.t = 1000.0
        self.arms: list[float] = []
        self.exits: list[float] = []
        self.records: list[dict[str, Any]] = []
        self.stalled = False
        # When True the loop thread keeps taking major faults: a paging deferral.
        self.paging = False
        self.fault_count = 0
        self.hold = _Hold(steps)
        self.wd = LoopStallWatchdog(
            # A managed budget (at or over stall_after): this thread makes the exit.
            stall_after=stall_after,
            exit_after=_BUDGET,
            poll_interval=_POLL,
            enrich_after=1000.0,
            now=lambda: self.t,
            suspend_clock=lambda: None,
            dump=lambda: None,
            arm_later=self.arms.append,
            cancel_later=lambda: None,
            exit_now=lambda: self.exits.append(self.t - self.wd._last_beat),
            loop_major_faults=self._faults,
            log=logging.getLogger("test.loop_stall_guard_hold"),
            host_stalled=lambda: self.stalled,
            desktop_hosted=desktop_hosted,
            tree_hold=self.hold,  # type: ignore[arg-type]
            reasons=self.records.append,
        )
        self.wd._run = lambda: None  # type: ignore[method-assign]
        self.wd.start()
        self.wd.beat()

    def _faults(self, _tid: int | None) -> int | None:
        if not self.paging:
            return None
        self.fault_count += 10
        return self.fault_count

    def poll_to(self, silence: float) -> None:
        """Poll every interval from the last poll up to *silence*."""
        start = self.t - self.wd._last_beat
        at = (int(start // _POLL) + 1) * _POLL
        while at <= silence and not self.exits:
            self.t = self.wd._last_beat + at
            self.wd.check()
            at += _POLL

    def close(self) -> None:
        self.wd.stop()


@pytest.fixture
def fx_factory():
    made: list[_Fixture] = []

    def make(steps: list[hold.Step], **kwargs: Any) -> _Fixture:
        fixture = _Fixture(steps, **kwargs)
        made.append(fixture)
        return fixture

    yield make
    for fixture in made:
        fixture.close()


def _stop_one(label: str, left: tuple[hold.TreeNote, ...] = ()) -> hold.Step:
    return hold.Step(True, stopped=(_tree(label),), left=left)


def test_stall_with_trees_holds_while_the_guard_stops_them_and_a_recovery_never_exits(
    fx_factory,
) -> None:
    fx = fx_factory([_stop_one("pytest", left=(_tree("node"),)), _stop_one("node")])
    fx.stalled = True
    # Stops at the budget and one poll later, then settles: still up at the end.
    fx.poll_to(_BUDGET + _POLL + HOST_STALL_SETTLE_SECS - 1)
    assert fx.exits == []
    assert fx.hold.calls >= 2
    holds = [r for r in fx.records if r["event"] == "hold"]
    assert [r["stopped"][0]["label"] for r in holds] == ["pytest", "node"]
    assert holds[0]["why"] == watchdog_reasons.WHY_STOPPING
    assert holds[0]["left"][0]["label"] == "node"
    # The loop comes back: no exit at all, and the heartbeat is told to deliver.
    fx.wd.beat()
    assert fx.wd.take_reasons_pending() is True
    assert fx.wd.take_reasons_pending() is False
    fx.stalled = False
    for _ in range(3):
        fx.wd.beat()
        fx.poll_to(4.0)
    assert fx.exits == []
    assert not [r for r in fx.records if r["event"] == "exit"]


def test_stall_with_nothing_left_exits_after_the_settle_with_a_reason(fx_factory) -> None:
    fx = fx_factory([_stop_one("pytest")])
    fx.stalled = True
    fx.poll_to(_BUDGET + HOST_STALL_SETTLE_SECS + 3 * _POLL)
    assert len(fx.exits) == 1
    # Stopped at the budget, held through the settle, exited on the next poll past it.
    assert (
        _BUDGET + HOST_STALL_SETTLE_SECS <= fx.exits[0] <= _BUDGET + HOST_STALL_SETTLE_SECS + _POLL
    )
    exit_record = fx.records[-1]
    assert exit_record["event"] == "exit"
    assert exit_record["why"] == watchdog_reasons.WHY_NOTHING_LEFT
    assert exit_record["stopped"][0]["label"] == "pytest"
    assert exit_record["heaviest"][0]["label"] == "heavy"
    assert exit_record["psi_full_avg10"] == 40.0
    assert exit_record["budget_secs"] == _BUDGET
    assert exit_record["threads"] >= 1


def test_stall_with_no_tree_at_all_exits_on_the_budget(fx_factory) -> None:
    fx = fx_factory([])
    fx.stalled = True
    fx.poll_to(_BUDGET + 2 * _POLL)
    assert fx.exits == [_BUDGET]
    assert fx.records[-1]["why"] == watchdog_reasons.WHY_NOTHING_LEFT


def test_a_wedge_with_no_stall_exits_on_the_budget_and_asks_the_guard_nothing(
    fx_factory,
) -> None:
    fx = fx_factory([_stop_one("pytest")])
    fx.poll_to(_BUDGET + 2 * _POLL)
    assert fx.exits == [_BUDGET]
    assert fx.hold.calls == 0
    assert [r["event"] for r in fx.records] == ["exit"]
    assert fx.records[0]["why"] == watchdog_reasons.WHY_WEDGE


def test_the_outer_bound_exits_whatever_is_left(fx_factory) -> None:
    endless = [_stop_one(f"t{i}", left=(_tree("more"),)) for i in range(200)]
    fx = fx_factory(endless)
    fx.stalled = True
    fx.poll_to(_BUDGET + HOST_STALL_GRACE_MAX_SECS + _POLL)
    assert len(fx.exits) == 1
    bound = _BUDGET + HOST_STALL_GRACE_MAX_SECS - 3 * _POLL
    assert bound <= fx.exits[0] < _BUDGET + HOST_STALL_GRACE_MAX_SECS
    assert fx.records[-1]["why"] == watchdog_reasons.WHY_OUTER_BOUND
    # The kernel alarm stays three polls past the bound, as the backstop.
    assert fx.wd._alarm_due_at - fx.wd._last_beat == _BUDGET + HOST_STALL_GRACE_MAX_SECS


def test_a_tree_that_refuses_to_die_is_held_once_then_the_watchdog_exits(fx_factory) -> None:
    refused = hold.Step(
        True, failed=(hold.TreeNote("rg", "tool", 8000, 1, ("c",), None, 0, "KILL"),)
    )
    fx = fx_factory([refused])
    fx.stalled = True
    fx.poll_to(_BUDGET + HOST_STALL_SETTLE_SECS + 3 * _POLL)
    assert len(fx.exits) == 1
    assert fx.records[0]["event"] == "hold" and fx.records[0]["failed"][0]["ended"] == 0
    assert fx.records[-1]["failed"][0]["label"] == "rg"


def test_a_stall_that_ends_mid_hold_settles_then_exits_as_nothing_left(fx_factory) -> None:
    fx = fx_factory([_stop_one("pytest")])
    fx.stalled = True
    fx.poll_to(_BUDGET)
    fx.stalled = False
    fx.poll_to(_BUDGET + HOST_STALL_SETTLE_SECS + 2 * _POLL)
    assert len(fx.exits) == 1 and fx.exits[0] >= _BUDGET + HOST_STALL_SETTLE_SECS
    assert fx.records[-1]["why"] == watchdog_reasons.WHY_NOTHING_LEFT


def test_a_paging_deferral_moves_neither_the_guards_turn_nor_the_outer_bound(
    fx_factory,
) -> None:
    endless = [_stop_one(f"t{i}", left=(_tree("more"),)) for i in range(200)]
    fx = fx_factory(endless)
    fx.stalled = True
    fx.paging = True  # every poll sees new faults, so the exit keeps moving
    fx.poll_to(_BUDGET + _POLL)
    assert fx.exits == [] and fx.hold.calls >= 1  # the guard steps at its own budget
    # Past the held bound the paging deferral keeps it up, as on main.
    fx.poll_to(_BUDGET + HOST_STALL_GRACE_MAX_SECS + _POLL)
    assert fx.exits == []
    fx.poll_to(_BUDGET + PAGING_GRACE_MAX_SECS + _POLL)
    assert len(fx.exits) == 1
    assert fx.exits[0] > _BUDGET + HOST_STALL_GRACE_MAX_SECS
    assert fx.exits[0] <= _BUDGET + PAGING_GRACE_MAX_SECS
    assert fx.records[-1]["why"] == watchdog_reasons.WHY_OUTER_BOUND


def test_a_paging_loop_with_nothing_left_ends_only_at_the_paging_cap(fx_factory) -> None:
    """A stalled, paging gateway whose guard has nothing to stop keeps main's deferral."""
    fx = fx_factory([])
    fx.stalled = True
    fx.paging = True
    fx.poll_to(_BUDGET + HOST_STALL_GRACE_MAX_SECS + _POLL)
    assert fx.exits == []
    fx.poll_to(_BUDGET + PAGING_GRACE_MAX_SECS + _POLL)
    assert len(fx.exits) == 1
    assert _BUDGET + HOST_STALL_GRACE_MAX_SECS < fx.exits[0] <= _BUDGET + PAGING_GRACE_MAX_SECS


def test_a_loop_that_beats_while_the_step_stops_a_tree_still_records_the_stop(
    fx_factory,
) -> None:
    fx = fx_factory([])

    def _stop_then_recover() -> hold.Step:
        fx.wd.beat()  # the freed memory lets the loop beat before the step returns
        return _stop_one("pytest")

    fx.hold.step = _stop_then_recover  # type: ignore[method-assign]
    fx.stalled = True
    fx.poll_to(_BUDGET)
    assert fx.exits == []
    (record,) = fx.records
    assert record["event"] == "hold" and record["stopped"][0]["label"] == "pytest"
    assert fx.wd.take_reasons_pending() is True


def test_an_exit_the_loop_cancels_after_the_survey_leaves_no_exit_record(fx_factory) -> None:
    fx = fx_factory([])

    def _survey_then_recover() -> tuple[hold.TreeNote, ...]:
        fx.wd.beat()  # the loop comes back while this thread reads /proc
        return ()

    fx.hold.survey = _survey_then_recover  # type: ignore[method-assign]
    fx.stalled = True
    fx.poll_to(_BUDGET)
    assert fx.exits == []
    assert [r for r in fx.records if r["event"] == "exit"] == []


def test_the_desktop_hosted_gateway_keeps_its_budget(fx_factory) -> None:
    fx = fx_factory([_stop_one("pytest")], desktop_hosted=True, stall_after=30.0)
    fx.stalled = True
    fx.poll_to(60.0)
    # Desktop budget: the kernel alarm, not this thread, ends it; nothing is held.
    assert fx.exits == []
    assert fx.hold.calls == 0
    assert set(fx.arms) == {_BUDGET}


def test_a_step_that_raises_does_not_hold(fx_factory) -> None:
    fx = fx_factory([])

    def _boom() -> hold.Step:
        raise RuntimeError("scan failed")

    fx.hold.step = _boom  # type: ignore[method-assign]
    fx.stalled = True
    fx.poll_to(_BUDGET + _POLL)
    assert fx.exits == [_BUDGET]


# ── The off-loop step itself ────────────────────────────────────────────────────


def _candidate(
    root: int, rss_mb: int, tier: str = guard.TIER_TEST, key: str = "chat-1"
) -> guard.Candidate:
    return guard.Candidate(
        session_key=key,
        runtime_pid=10,
        tier=tier,
        root_pid=root,
        root_start=f"s{root}",
        label=f"p{root}",
        rss_mb=rss_mb,
        procs=2,
        targets=((root, f"s{root}"),),
    )


def _inputs() -> hold.Inputs:
    return hold.Inputs(
        {10: "chat-1"}, frozenset({10}), {10: "x"}, {10: ["chat-1"]}, {}, lambda key: "it_9"
    )


def _step_hold(
    found: list[guard.Candidate] | None,
    *,
    free: float | None = 0.5,
    psi: float | None = 50.0,
    lines: tuple[float, float] = (4.0, 1.0),
    inputs: hold.Inputs | None = None,
    ended: int = 2,
    can_stop: bool = True,
) -> tuple[hold.TreeHold, list[int]]:
    stopped: list[int] = []

    def _stop(c: guard.Candidate, _protected: frozenset[int]) -> tuple[int, str]:
        stopped.append(c.root_pid)
        return ended, "TERM"

    th = hold.TreeHold(
        scan=lambda *_a: found,
        stop=_stop,
        can_stop=lambda: can_stop,
        free_gb=lambda: free,
        psi=lambda: psi,
        state=lambda: (inputs or _inputs(), *lines),
    )
    return th, stopped


def test_the_step_stops_the_guards_pick_one_per_call_and_lists_the_rest() -> None:
    th, stopped = _step_hold([_candidate(1, 2000), _candidate(2, 6000), _candidate(3, 100)])
    first = th.step()
    assert stopped == [2]
    assert first.stopped[0].item == "it_9" and first.stopped[0].owners == ("chat-1",)
    assert [t.label for t in first.left] == ["p1"]  # p3 is under the floor
    second = th.step()
    assert stopped == [2, 1] and second.left == ()
    assert th.step() == hold.Step(True)


def test_a_tree_that_would_not_end_is_not_tried_again_in_one_silence() -> None:
    th, stopped = _step_hold([_candidate(1, 2000)], ended=0)
    assert th.step().failed
    assert th.step() == hold.Step(True)
    assert stopped == [1]
    th.reset()  # a new silence may try it again
    assert th.step().failed


@pytest.mark.parametrize(
    ("kwargs", "idle"),
    [
        ({"lines": (4.0, 0.0)}, "guard off"),
        ({"free": 3.0, "psi": None}, "guard trigger not held"),  # tight, PSI missing
        ({"free": 3.0, "psi": 5.0}, "guard trigger not held"),  # tight, PSI low
        ({"free": None}, "guard trigger not held"),
        ({"can_stop": False}, "host cannot stop trees"),
    ],
)
def test_the_step_stops_nothing_where_the_guard_would_not(
    kwargs: dict[str, Any], idle: str
) -> None:
    th, stopped = _step_hold([_candidate(1, 2000)], **kwargs)
    assert th.step() == hold.Step(False, idle=idle)
    assert stopped == []


@pytest.mark.parametrize("free", [9.2, 8.5])
def test_the_step_uses_the_resized_critical_line(
    monkeypatch: pytest.MonkeyPatch, free: float
) -> None:
    from types import SimpleNamespace

    from kiro_crew import resource_status

    monkeypatch.setattr(resource_status, "_load_config", SimpleNamespace)
    monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: 178.0)

    def _headroom(pressure: float, critical: float) -> float:
        assert (pressure, critical) == pytest.approx((26.7, 8.9))
        return free

    monkeypatch.setattr(resource_status, "_read_posture_available_gb", _headroom)
    stopped: list[int] = []

    def _stop(c: guard.Candidate, _protected: frozenset[int]) -> tuple[int, str]:
        stopped.append(c.root_pid)
        return 1, "TERM"

    th = hold.TreeHold(
        scan=lambda *_a: [_candidate(1, 2000)],
        stop=_stop,
        can_stop=lambda: True,
        psi=lambda: 0.0,
        state=lambda: (_inputs(), 28.8, 9.6),  # 192 GB before the resize
        lines=hold.fresh_lines,
    )
    if free == 9.2:
        assert th.step() == hold.Step(False, idle="guard trigger not held")
        assert stopped == []
    else:
        assert th.step().stopped and stopped == [1]


def test_fresh_lines_fall_back_when_threshold_resolution_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import resource_status

    def _unreadable(_cfg: object) -> tuple[float, float]:
        raise OSError("memory limit unavailable")

    monkeypatch.setattr(resource_status, "_load_config", object)
    monkeypatch.setattr(resource_status, "_resolve_thresholds", _unreadable)
    assert hold.fresh_lines(28.8, 9.6) == (28.8, 9.6)


def test_fresh_lines_preserve_a_disabled_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from kiro_crew import resource_status

    cfg = SimpleNamespace(agent=SimpleNamespace(resource_critical_gb=0.0))
    monkeypatch.setattr(resource_status, "_load_config", lambda: cfg)
    monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: 10.0)
    assert hold.fresh_lines(4.0, 2.0) == (4.0, 0.0)
    assert hold.fresh_lines(0.0, 0.0) == (0.0, 0.0)


def test_tight_with_a_psi_stall_acts_like_the_guard() -> None:
    th, stopped = _step_hold([_candidate(1, 2000)], free=3.0, psi=12.0)
    assert th.step().stopped and stopped == [1]


def test_no_published_inputs_stops_nothing() -> None:
    th = hold.TreeHold(
        scan=lambda *_a: pytest.fail("no inputs, no scan"),
        free_gb=lambda: 0.1,
        psi=lambda: 90.0,
        state=lambda: (None, 4.0, 1.0),
    )
    assert th.step() == hold.Step(False, idle="no guard inputs published")


def test_posture_low_falls_back_to_the_published_tight_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import resource_status

    monkeypatch.setattr(resource_status, "_load_config", lambda: None)
    hold.reset_published()
    try:
        assert hold.posture_low(lambda: 0.1) is False  # nothing published: guard not wired
        hold.publish(lines=(4.0, 1.0))
        assert hold.posture_low(lambda: 3.0) is True
        assert hold.posture_low(lambda: 5.0) is False
        assert hold.posture_low(lambda: None) is False
        hold.publish(lines=(4.0, 0.0))
        assert hold.posture_low(lambda: 0.1) is False  # guard off
    finally:
        hold.reset_published()


# ── The reason record and its delivery ──────────────────────────────────────────


def _record(**extra: Any) -> dict[str, Any]:
    return {
        "event": "exit",
        "why": watchdog_reasons.WHY_NOTHING_LEFT,
        "pid": 7,
        "budget_secs": 25.0,
        "silence_secs": 41.0,
        "psi_full_avg10": 37.0,
        "free_gb": 1.2,
        "stopped": [_tree("pytest", 6144, ("chat-a",)).as_record()],
        "failed": [],
        "left": [],
        "heaviest": [
            _tree("pytest", 6144, ("chat-a",)).as_record(),
            hold.TreeNote("node", "tool", 3000, 4, ("chat-b", "chat-c"), None).as_record(),
        ],
        **extra,
    }


def test_append_writes_one_json_line_per_record(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    assert watchdog_reasons.append(_record(), path)
    assert watchdog_reasons.append(_record(why=watchdog_reasons.WHY_WEDGE), path)
    lines = path.read_bytes().splitlines()
    assert len(lines) == 2
    first, second = (json.loads(line) for line in lines)
    assert first["why"] == watchdog_reasons.WHY_NOTHING_LEFT and first["v"] == 1 and first["ts"]
    assert second["why"] == watchdog_reasons.WHY_WEDGE
    assert all(len(line) < watchdog_reasons.MAX_LINE_BYTES for line in lines)
    if os.name == "posix":  # Windows reports synthesized permission bits
        assert (path.stat().st_mode & 0o777) == 0o600


def test_the_watchdog_writes_through_the_real_writer(tmp_path: Path, fx_factory) -> None:
    path = tmp_path / "r.jsonl"
    fx = fx_factory([])
    fx.wd._reasons = lambda record: watchdog_reasons.append(record, path)
    fx.poll_to(_BUDGET)
    assert fx.exits == [_BUDGET]
    (line,) = path.read_bytes().splitlines()
    assert json.loads(line)["why"] == watchdog_reasons.WHY_WEDGE


class _Sessions:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def on_memory_guard_stop(
        self, key: str, message: str, summary: str | None, item: str | None = None
    ) -> None:
        self.calls.append((key, message, summary, item))


class _State:
    def __init__(self) -> None:
        self.sessions = _Sessions()


@pytest.mark.asyncio
async def test_delivery_tells_each_owning_chat_once_and_reports_on_the_bound_item(
    tmp_path: Path,
) -> None:
    path = tmp_path / "r.jsonl"
    watchdog_reasons.append(_record(), path)
    watchdog_reasons.append(_record(why=watchdog_reasons.WHY_WEDGE), path)
    state = _State()
    assert await watchdog_reasons.deliver(state, path) == 3
    by_chat = {call[0]: call for call in state.sessions.calls}
    assert set(by_chat) == {"chat-a", "chat-b", "chat-c"}
    _key, message, summary, item = by_chat["chat-a"]
    assert "restarted its gateway" in message and "Crew stopped `pytest` (6.0 GB" in message
    assert item == "it_1"
    assert summary is not None and summary.startswith("loop watchdog: restarted the gateway")
    assert "stopped pytest (6.0 GB)" in summary and len(summary) <= 500
    # A tree several chats share names no item: each gets the notice only.
    assert by_chat["chat-b"][2] is None and by_chat["chat-b"][3] is None
    # ... and is not told it started a tree only one of its co-tenants may have.
    assert "which this chat started" not in by_chat["chat-b"][1]
    assert "shares with 1 other chat(s)" in by_chat["chat-b"][1]
    assert "which this chat started" in by_chat["chat-a"][1]
    # The second boot finds nothing: told once, not twice.
    assert await watchdog_reasons.deliver(state, path) == 0
    assert len(state.sessions.calls) == 3
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_an_oversized_record_is_split_and_every_owner_is_still_told(
    tmp_path: Path,
) -> None:
    path = tmp_path / "r.jsonl"

    def _many(prefix: str, count: int) -> list[dict[str, Any]]:
        return [
            {
                **_tree(f"{prefix}{i}", 600, (f"chat-{prefix}{i}",)).as_record(),
                "root": f"{prefix}:{i}",
            }
            for i in range(count)
        ]

    record = _record(silence="7-1", stopped=_many("s", 100), left=_many("l", 120), heaviest=[])
    assert watchdog_reasons.append(record, path)
    lines = path.read_bytes().splitlines()
    assert len(lines) > 1 and all(len(line) <= watchdog_reasons.MAX_LINE_BYTES for line in lines)
    state = _State()
    assert await watchdog_reasons.deliver(state, path) == 220
    told = {call[0] for call in state.sessions.calls}
    assert told == {f"chat-s{i}" for i in range(100)} | {f"chat-l{i}" for i in range(120)}


@pytest.mark.asyncio
async def test_one_silences_records_tell_each_chat_once(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    first = {**_tree("pytest", 6144, ("chat-a",)).as_record(), "root": "1:a"}
    second = {**_tree("node", 2048, ("chat-a",)).as_record(), "root": "2:b"}
    hold_1 = _record(
        event="hold", why=watchdog_reasons.WHY_STOPPING, silence="7-3", heaviest=[], stopped=[first]
    )
    hold_1["left"] = [second]
    hold_2 = _record(
        event="hold",
        why=watchdog_reasons.WHY_STOPPING,
        silence="7-3",
        heaviest=[],
        stopped=[second],
    )
    exit_ = _record(silence="7-3", stopped=[first, second], heaviest=[])
    other = _record(event="hold", why=watchdog_reasons.WHY_STOPPING, silence="7-9", heaviest=[])
    for record in (hold_1, hold_2, exit_, other):
        watchdog_reasons.append(record, path)
    state = _State()
    assert await watchdog_reasons.deliver(state, path) == 2  # one per silence
    (_k1, message, summary, item), _second_silence = state.sessions.calls
    assert "restarted its gateway" in message
    assert message.count("`pytest`") == 1 and message.count("`node`") == 1
    assert "Still running" not in message
    assert summary is not None and item == "it_1"


@pytest.mark.asyncio
async def test_a_hold_record_tells_its_stopped_tree(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    watchdog_reasons.append(
        _record(event="hold", why=watchdog_reasons.WHY_STOPPING, heaviest=[]), path
    )
    state = _State()
    assert await watchdog_reasons.deliver(state, path) == 1
    ((_key, message, summary, item),) = state.sessions.calls
    assert "so Crew stopped tool processes" in message
    assert summary is not None and "held the gateway" in summary and item == "it_1"


@pytest.mark.asyncio
async def test_delivery_with_no_file_or_no_seam_tells_nothing(tmp_path: Path) -> None:
    assert await watchdog_reasons.deliver(_State(), tmp_path / "none.jsonl") == 0
    path = tmp_path / "r.jsonl"
    watchdog_reasons.append(_record(), path)
    assert await watchdog_reasons.deliver(object(), path) == 0
    assert not path.exists()


# ── What the loop publishes for the step ────────────────────────────────────────


class _Boundary:
    def session_runtime_pids(self) -> list[tuple[str, int, Any]]:
        client = type("C", (), {"_start_time": "st", "session_id": "acp-1"})()
        session = type("S", (), {"provider": type("P", (), {"client": client})()})()
        return [("chat-1", 4242, session)]


class _Manager:
    memory_guard_binding = staticmethod(lambda key: f"item-of-{key}")

    def _cleanup_boundary(self) -> _Boundary:
        return _Boundary()

    def _pool_pids(self) -> set[int]:
        return {7}

    def _in_flight_pids(self) -> set[int]:
        return {8}

    def _companion_runtimes(self) -> list[tuple[Any, int]]:
        return [(object(), 9)]

    def _companion_runtime_pids(self) -> set[int]:
        return {9}


@pytest.mark.parametrize(("posture", "published"), [("tight", True), ("ample", False)])
def test_each_sample_publishes_the_lines_and_while_tight_the_inputs(
    posture: str, published: bool
) -> None:
    import os

    from kiro_crew.dashboard.memory_guard_events import _publish_guard_inputs

    status = type("St", (), {"pressure_gb": 6.0, "critical_gb": 2.0, "decision_posture": posture})()
    hold.reset_published()
    try:
        _publish_guard_inputs(_Manager(), status)
        inputs, pressure, critical = hold.published()
        assert (pressure, critical) == (6.0, 2.0)
        if not published:
            assert inputs is None
            return
        assert inputs is not None
        assert inputs.runtimes == {4242: "chat-1"} and inputs.spawned == {4242: "st"}
        assert inputs.protected == frozenset({4242, 7, 8, 9, os.getpid()})
        assert inputs.acp_ids == {"chat-1": "acp-1"}
        assert inputs.binding is not None and inputs.binding("chat-1") == "item-of-chat-1"
    finally:
        hold.reset_published()


def test_the_notifier_calls_the_publisher_on_every_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.notifications import resource_pressure
    from kiro_crew.resource_status import POSTURE_AMPLE, ResourceStatus

    monkeypatch.setattr(resource_pressure, "check_agents_slice_pressure", lambda: None)
    monkeypatch.setattr(resource_pressure, "reclaim_agents_slice_page_cache", lambda: None)
    status = ResourceStatus(
        available_gb=50.0,
        cpu_count=4,
        load_per_cpu=None,
        posture=POSTURE_AMPLE,
        pressure_gb=6.0,
        critical_gb=2.0,
    )
    notifier = resource_pressure.ResourcePressureNotifier(
        SimpleNamespace(push=lambda _note: None),
        probe_fn=lambda: status,
        disk_fn=lambda: (POSTURE_AMPLE, "", None),
        on_posture_change=lambda: None,
        psi_fn=lambda: None,
        view_stall_fn=lambda: None,
    )
    seen: list[object] = []
    notifier.guard_inputs = seen.append
    asyncio.run(notifier.maybe_sample())
    assert seen == [status]


def test_boot_tells_the_reasons_only_after_the_chats_are_restored() -> None:
    import inspect

    from kiro_crew.dashboard import server

    # ``tab_restore`` calls it once the last chat is back (test_ready_before_every_chat).
    assert inspect.getsource(server._start_after_tabs).count("_spawn_watchdog_reasons(state)") == 1
    assert "_spawn_watchdog_reasons" not in inspect.getsource(server.start_dashboard)


def test_free_memory_is_the_notifiers_clamped_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    """A container's cgroup headroom, not the host's MemAvailable, decides the posture."""
    from kiro_crew import resource_status

    seen: list[tuple[float, float]] = []

    def _reading(pressure: float, critical: float) -> float:
        seen.append((pressure, critical))
        return reading

    monkeypatch.setattr(resource_status, "_load_config", object)
    monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: 40.0)
    monkeypatch.setattr(resource_status, "_read_posture_available_gb", _reading)
    hold.publish(lines=(4.0, 2.0))
    reading = 5.0  # between the published and current tight lines
    assert hold.posture_low() is True
    assert seen == [(6.0, 2.0)]
    reading = -1.0  # a cgroup usage it cannot read: unknown, not low
    assert hold.posture_low() is False


def test_the_spool_lives_in_the_sandbox_masked_diag_folder() -> None:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.sandbox_leaves import _CREW_HIDDEN_LEAVES

    path = watchdog_reasons.reasons_path()
    assert path.parent == config_dir() / "diag"
    assert "diag" in _CREW_HIDDEN_LEAVES


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW")
def test_a_link_in_the_spools_place_is_neither_written_nor_read(tmp_path: Path) -> None:
    policy = tmp_path / "security_policy.json"
    policy.write_text('{"ceiling": true}')
    path = tmp_path / "r.jsonl"
    path.symlink_to(policy)
    assert watchdog_reasons.append(_record(), path) is False
    assert policy.read_text() == '{"ceiling": true}'
    policy.write_text(json.dumps(_record()) + "\n")
    assert watchdog_reasons.claim(path) == []
    assert policy.exists()


def test_the_guard_pass_and_the_notifier_share_one_inputs_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The protected pids the off-loop step honours are the ones the pass builds."""
    import asyncio

    built: list[object] = []
    sentinel = _inputs()

    def _build(manager: object) -> hold.Inputs:
        built.append(manager)
        return sentinel

    monkeypatch.setattr(hold, "inputs_of", _build)
    manager = _Manager()
    manager._lock = asyncio.Lock()  # type: ignore[attr-defined]
    assert asyncio.run(guard.guard_inputs(manager)) is sentinel
    assert built == [manager]


def test_an_append_and_a_claim_never_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write and the claim's rename both run under one lock, so a claim cannot
    rename the file away from a write that still holds it open."""
    path = tmp_path / "r.jsonl"
    held: list[tuple[str, bool]] = []
    real_write, real_rename = os.write, watchdog_reasons.rename_with_retry

    def _write(fd: int, data: bytes) -> int:
        held.append(("write", watchdog_reasons._SPOOL_LOCK.locked()))
        return real_write(fd, data)

    def _rename(src: Any, dst: Any) -> None:
        held.append(("rename", watchdog_reasons._SPOOL_LOCK.locked()))
        real_rename(src, dst)

    _patch_spool_write(monkeypatch, _write)
    monkeypatch.setattr(watchdog_reasons, "rename_with_retry", _rename)
    assert watchdog_reasons.append(_record(), path)
    assert len(watchdog_reasons.claim(path)) == 1
    assert held == [("write", True), ("rename", True)]


def test_the_item_is_read_before_the_stop_not_after() -> None:
    """A worker the recovered loop rebinds during the stop's grace keeps the report on
    the item the tree ran for."""
    bound = ["it_A"]
    inputs = hold.Inputs(
        {10: "chat-1"}, frozenset({10}), {10: "x"}, {10: ["chat-1"]}, {}, lambda key: bound[0]
    )

    def _stop(_c: guard.Candidate, _p: frozenset[int]) -> tuple[int, str]:
        bound[0] = "it_B"  # rebound while the tree was being stopped
        return 2, "TERM"

    th = hold.TreeHold(
        scan=lambda *_a: [_candidate(1, 2000)],
        stop=_stop,
        can_stop=lambda: True,
        free_gb=lambda: 0.5,
        psi=lambda: 50.0,
        state=lambda: (inputs, 4.0, 1.0),
    )
    step = th.step()
    assert step.stopped[0].item == "it_A" and step.stopped[0].ended == 2


def test_a_new_silence_carries_no_reading_from_the_last_one() -> None:
    th, _stopped = _step_hold([_candidate(1, 2000)])
    th.step()
    assert th.last_psi == 50.0 and th.last_free_gb == 0.5
    th.reset()
    assert th.last_psi is None and th.last_free_gb is None


def test_a_record_with_only_a_free_memory_reading_keeps_it(fx_factory) -> None:
    """A host without PSI reads the stall from free memory alone; the record names it."""
    fx = fx_factory([_stop_one("pytest")])
    fx.hold.last_psi, fx.hold.last_free_gb = None, 0.7
    fx.stalled = True
    fx.poll_to(_BUDGET)
    assert fx.records[0]["free_gb"] == 0.7 and fx.records[0]["psi_full_avg10"] is None


@pytest.mark.parametrize(
    ("psi", "low", "named"),
    [
        (41.0, False, "memory PSI full avg10 41"),
        (None, True, "free memory under the guard's tight line, no PSI reading"),
        (3.0, True, "free memory under the guard's tight line, PSI full avg10 3"),
    ],
)
def test_the_stall_log_names_the_signal_that_read_it(
    monkeypatch: pytest.MonkeyPatch, psi: float | None, low: bool, named: str
) -> None:
    from kiro_crew.dashboard import loop_watchdog

    monkeypatch.setattr(loop_watchdog, "linux_memory_psi_full_avg10", lambda: psi)
    monkeypatch.setattr(hold, "posture_low", lambda: low)
    assert loop_watchdog.host_memory_stalled() is True
    assert loop_watchdog._last_stall_signal == named


def test_a_short_write_is_cut_back_so_the_next_record_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk that takes half a line must not glue it to the next record."""
    path = tmp_path / "r.jsonl"
    real_write = os.write
    calls = {"n": 0}

    def _short(fd: int, data: Any) -> int:
        calls["n"] += 1
        if calls["n"] == 1:
            return real_write(fd, bytes(data)[:40])  # the disk takes 40 bytes
        if calls["n"] == 2:
            raise OSError(28, "No space left on device")
        return real_write(fd, data)

    _patch_spool_write(monkeypatch, _short)
    assert watchdog_reasons.append(_record(), path) is False
    assert path.read_bytes() == b""
    assert watchdog_reasons.append(_record(why=watchdog_reasons.WHY_WEDGE), path) is True
    (record,) = watchdog_reasons.claim(path)
    assert record["why"] == watchdog_reasons.WHY_WEDGE


def test_a_write_that_makes_no_progress_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "r.jsonl"
    _patch_spool_write(monkeypatch, lambda _fd, _data: 0)
    assert watchdog_reasons.append(_record(), path) is False
    assert path.read_bytes() == b""


def test_the_stall_signal_starts_at_its_default_in_every_test() -> None:
    """A per-test reset puts the signal back, so an earlier reading cannot leak in."""
    from kiro_crew.dashboard import loop_watchdog

    assert loop_watchdog._last_stall_signal == loop_watchdog.DEFAULT_STALL_SIGNAL


def test_an_engine_child_tree_is_listed_as_left() -> None:
    th, _stopped = _step_hold(
        [_candidate(1, 6000), _candidate(2, 2000, tier=guard.TIER_ENGINE_CHILD)]
    )
    step = th.step()
    assert [t.label for t in step.left] == ["p2"]


def test_the_reading_names_how_old_the_published_inputs_were(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    clock = SimpleNamespace(t=500.0)
    monkeypatch.setattr(hold, "time", SimpleNamespace(monotonic=lambda: clock.t))
    hold.reset_published()
    try:
        hold.publish(_inputs(), lines=(4.0, 1.0))
        clock.t += 12.5  # the loop goes silent; the step reads the snapshot later
        th = hold.TreeHold(
            scan=lambda *_a: [],
            can_stop=lambda: True,
            free_gb=lambda: 0.5,
            psi=lambda: 50.0,
        )
        th.step()
        assert th.reading()["inputs_age_secs"] == 12.5
        th.reset()
        assert th.reading()["inputs_age_secs"] is None
    finally:
        hold.reset_published()


def test_a_stall_the_guard_would_not_act_on_exits_as_a_wedge(fx_factory) -> None:
    """Tight free memory read a stall, but the guard's trigger did not hold and nothing
    was stopped: the record says wedge, so no chat gets a memory notice."""
    fx = fx_factory([hold.Step(False, idle="guard trigger not held")] * 3)
    fx.stalled = True
    fx.poll_to(_BUDGET + _POLL)
    assert fx.exits == [_BUDGET]
    assert fx.records[-1]["why"] == watchdog_reasons.WHY_WEDGE


def test_a_torn_tail_left_by_a_kill_does_not_swallow_the_next_record(tmp_path: Path) -> None:
    """A kill mid-write leaves half a line; the next record still starts its own line."""
    path = tmp_path / "r.jsonl"
    path.write_bytes(b'{"v":1,"why":"half')  # no handler ran: no newline, no truncate
    assert watchdog_reasons.append(_record(why=watchdog_reasons.WHY_WEDGE), path) is True
    (record,) = watchdog_reasons.claim(path)
    assert record["why"] == watchdog_reasons.WHY_WEDGE


def test_a_stall_that_ends_before_any_step_exits_as_a_wedge(fx_factory) -> None:
    """Tight free memory read a stall early, then rose again before the budget: no
    step ran and nothing was stopped, so no chat is told memory caused the exit."""
    fx = fx_factory([_stop_one("pytest")])
    fx.stalled = True
    fx.poll_to(_POLL)
    fx.stalled = False
    fx.poll_to(_BUDGET + _POLL)
    assert fx.exits == [_BUDGET]
    assert fx.hold.calls == 0
    assert fx.records[-1]["why"] == watchdog_reasons.WHY_WEDGE
