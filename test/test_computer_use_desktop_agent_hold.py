"""The desktop agent's hold, its identity check and the idle-time read under them.

``desktop_agent.hold.Hold`` is driven with an injected clock, idle reader and frontmost
probe, so no test reads the real input clock. The FFI read
(``macos_ffi.seconds_since_input``) runs over the shared fake frameworks.
"""

from __future__ import annotations

import json
import threading
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from computer_use_snapshot_macos_helpers import fakes_fixture  # noqa: F401 -- requested by name
from test_computer_use_ffi import _Fakes

from kiro_crew import mcp_computer
from kiro_crew.computer_use import desktop_agent, hid_witness, macos_ffi, structured
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity
from kiro_crew.computer_use.desktop_agent.hold import (
    CG_EVENT_KEY_DOWN,
    CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_LEFT_MOUSE_DRAGGED,
    CG_EVENT_LEFT_MOUSE_UP,
    CG_EVENT_MOUSE_MOVED,
    CG_EVENT_RIGHT_MOUSE_DOWN,
    CG_EVENT_SCROLL_WHEEL,
    COUNTED_EVENT_TYPES,
    HANDS_EVENT_TYPES,
    HANDS_QUIET_SECS,
    HANDS_WAIT_SECS,
    OWN_INPUT_EVENT_TYPES,
    OWN_POST_TOLERANCE_SECS,
    PANEL_MARK_LATE_SECS,
    PANEL_MARK_SECS,
    PANEL_MARKS_KEPT,
    POINTER_IDLE_SECS,
    POINTER_RULE_EVENT_TYPES,
    POLL_INTERVAL_SECS,
    REASON_COMPUTER_USE_OFF,
    REASON_DONE,
    REASON_PERSON,
    REFUSAL_CODE_NOT_RUNNING,
    REFUSAL_NOT_RUNNING,
    REFUSAL_PAUSED,
    REFUSAL_PERSON_ACTIVE,
    REFUSAL_PERSON_THERE,
    REFUSAL_POINT_OLD,
    REFUSAL_POINTER_BUSY,
    REFUSAL_STOPPED,
    RUN_IDLE,
    RUN_PAUSED,
    RUN_RUNNING,
    RUN_STOPPED,
    Hold,
)
from kiro_crew.computer_use.types import ERROR_PREFIX, AppRef, ComputerUseError
from kiro_crew.computer_use.types_tools import (
    ALL_TOOLS,
    MUTATING_TOOLS,
    READ_ONLY_TOOLS,
    TOOL_END_TURN,
)
from kiro_crew.dashboard.state_parts.slot_directory import SlotOrigin
from kiro_crew.testing.ids import UNALLOCATABLE_PID

DESK = "dashboard:chat-1-100"
OTHER = "dashboard:chat-2-100"
NO_INPUT = 3600.0
CLICK = "computer_click"


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Idle:
    """Seconds since each event type, as the person's input clock would answer."""

    def __init__(self) -> None:
        self.by_type: dict[int, float] = {}
        self.error: "Exception | None" = None
        self.asked: list[int] = []

    def __call__(self, event_type: int) -> float:
        self.asked.append(event_type)
        if self.error is not None:
            raise self.error
        return self.by_type.get(event_type, NO_INPUT)


class Front:
    def __init__(self, answer: "bool | None" = True) -> None:
        self.answer: Any = answer

    def __call__(self, pid: int) -> "bool | None":
        if isinstance(self.answer, Exception):
            raise self.answer
        if isinstance(self.answer, set):  # the pids in front
            return pid in self.answer
        return self.answer


@pytest.fixture
def parts() -> tuple[Clock, Idle, Front]:
    return Clock(), Idle(), Front()


@pytest.fixture
def held(parts, monkeypatch: pytest.MonkeyPatch) -> Hold:
    """The gateway's hold, replaced by one on fakes: its sleep passes the time on them."""
    clock, idle, front = parts
    fresh = Hold(
        idle_reader=idle, frontmost=front, clock=clock, wait=lambda secs: _later(clock, idle, secs)
    )
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    yield fresh
    fresh.reset()


def _running_on_target(held: Hold) -> None:
    held.start_run(DESK)
    held.note_target("Calculator", 501)


def _later(clock: Clock, idle: Idle, secs: float) -> None:
    """Time passes: the clock moves on, and every input read gets that much older."""
    clock.now += secs
    for event_type, value in list(idle.by_type.items()):
        if value == value and 0 <= value < float("inf"):
            idle.by_type[event_type] = value + secs


def _wait(held: Hold, pid: int = 501, **kw: Any) -> "str | None":
    return held.wait_for_person("Calculator", pid, lambda: held.refusal_for(CLICK, DESK), **kw)


def _post(clock: Clock, idle: Idle, *event_types: int) -> None:
    """The gateway posts *event_types* to the HID tap, as a global gesture does: each
    shows in the idle time the moment it is posted."""

    def sender(event_type: int):
        def send() -> None:
            idle.by_type[event_type] = 0.0

        return send

    with hid_witness.gesture() as hid:
        for event_type in event_types:
            hid.post(event_type, sender(event_type))


# ── the latch ──


def test_a_fresh_hold_is_idle_and_refuses_every_mutating_tool_and_no_read(held: Hold) -> None:
    """No ask started a run: a desktop session acting now has no Stop."""
    idle = {"state": RUN_IDLE, "reason": "", "target_app": "", "stops": 0}
    assert held.snapshot().as_payload() == idle
    for tool in MUTATING_TOOLS:
        assert held.refusal_for(tool, DESK) == REFUSAL_NOT_RUNNING
    for tool in (*READ_ONLY_TOOLS, TOOL_END_TURN):
        assert held.refusal_for(tool, DESK) is None
    assert set(ALL_TOOLS) == {*MUTATING_TOOLS, *READ_ONLY_TOOLS, TOOL_END_TURN}


def test_the_not_running_refusal_names_its_code_and_the_panel() -> None:
    assert REFUSAL_CODE_NOT_RUNNING == "desktop_agent_not_running"
    assert f"({REFUSAL_CODE_NOT_RUNNING})" in REFUSAL_NOT_RUNNING
    assert "Ask Kiro Crew panel" in REFUSAL_NOT_RUNNING


def test_only_a_running_run_lets_a_mutating_tool_through(held: Hold) -> None:
    held.start_run(DESK)
    assert all(held.refusal_for(tool, DESK) is None for tool in MUTATING_TOOLS)


@pytest.mark.parametrize("root", [OTHER, "", None], ids=["another_chat", "none", "unknown"])
def test_only_the_runs_own_chat_acts_under_it(held: Hold, root: "str | None") -> None:
    """A run is the one desktop chat the ask started it for: any other root, and a root
    that cannot be named, is refused as a request that ended, and reads still answer."""
    held.start_run(DESK)
    for tool in MUTATING_TOOLS:
        assert held.refusal_for(tool, root) == REFUSAL_NOT_RUNNING
        assert held.refusal_for(tool, DESK) is None
    for tool in (*READ_ONLY_TOOLS, TOOL_END_TURN):
        assert held.refusal_for(tool, root) is None


@pytest.mark.parametrize(
    "move, refusal", [("stop", REFUSAL_STOPPED), ("pause", REFUSAL_PAUSED), ("idle", None)]
)
def test_another_chat_reads_a_request_that_ended_in_every_state(
    held: Hold, move: str, refusal: "str | None"
) -> None:
    """The person's Stop and Pause are the run's; another chat is told its own request
    ended, never that this run was stopped or paused."""
    held.start_run(DESK)
    if move == "idle":
        held.turn_ended(DESK)
    else:
        getattr(held, move)()
    assert held.refusal_for(CLICK, DESK) == (refusal or REFUSAL_NOT_RUNNING)
    assert held.refusal_for(CLICK, OTHER) == REFUSAL_NOT_RUNNING


def test_a_new_ask_moves_the_run_to_its_own_chat(held: Hold) -> None:
    held.start_run(DESK)
    held.turn_ended(DESK)
    held.start_run(OTHER)
    assert held.refusal_for(CLICK, OTHER) is None
    assert held.refusal_for(CLICK, DESK) == REFUSAL_NOT_RUNNING
    held.pause()
    held.resume()
    assert held.refusal_for(CLICK, OTHER) is None
    assert held.refusal_for(CLICK, DESK) == REFUSAL_NOT_RUNNING


def test_a_run_whose_turn_ended_refuses_every_mutating_tool(held: Hold) -> None:
    """The parent's turn ended; a sub-agent of it, or the chat's next turn, acts alone."""
    held.start_run(DESK)
    held.turn_ended(DESK)
    assert (held.snapshot().state, held.snapshot().reason) == (RUN_IDLE, REASON_DONE)
    for tool in MUTATING_TOOLS:
        assert held.refusal_for(tool, DESK) == REFUSAL_NOT_RUNNING
    # A pause that outlived its turn resumes to idle, which refuses the same way.
    held.start_run(DESK)
    held.pause()
    held.turn_ended(DESK)
    held.resume()
    assert held.snapshot().state == RUN_IDLE
    assert held.refusal_for(CLICK, DESK) == REFUSAL_NOT_RUNNING


def test_a_pause_since_the_ask_arrived_is_not_undone_by_it(held: Hold) -> None:
    held.start_run(DESK)
    held.turn_left_helpers(held.snapshot().run_id)
    seen = (held.snapshot().stops, held.snapshot().pauses)
    paused = held.pause()
    assert held.start_run(DESK, seen=seen) == paused == held.snapshot()


def test_a_stop_since_the_ask_arrived_keeps_the_run_from_starting(held: Hold) -> None:
    seen = (held.snapshot().stops, held.snapshot().pauses)
    held.stop()
    run = held.start_run(DESK, seen=seen)
    assert (run.state, run.session_key, run.generation) == (RUN_STOPPED, "", 0)
    # No run was started for any chat, so no caller belongs to the stopped latch.
    assert held.refusal_for(CLICK, DESK) == REFUSAL_NOT_RUNNING
    # An ask that saw the stop starts the run, and keeps the count.
    run = held.start_run(DESK, seen=(held.snapshot().stops, held.snapshot().pauses))
    assert (run.state, run.stops) == (RUN_RUNNING, 1)


def test_every_stop_counts_and_nothing_else_does(held: Hold) -> None:
    held.start_run(DESK)
    held.pause()
    held.resume()
    held.turn_ended(DESK)
    assert held.snapshot().stops == 0
    held.pause()  # with no run it still counts for an ask that waits
    assert held.snapshot().pauses == 2
    held.stop()
    held.start_run(DESK)
    held.computer_use_off()
    assert held.snapshot().stops == 2
    held.computer_use_off()
    assert held.snapshot().stops == 3, "an ask whose run has not started is stopped too"


def test_an_ask_starts_a_running_run_for_its_session(held: Hold) -> None:
    run = held.start_run(DESK)
    assert (run.state, run.session_key, run.turn_open) == (RUN_RUNNING, DESK, True)
    assert run.generation == 1
    assert held.start_run(DESK).generation == 2


@pytest.mark.parametrize(
    "move, state, refusal",
    [("stop", RUN_STOPPED, REFUSAL_STOPPED), ("pause", RUN_PAUSED, REFUSAL_PAUSED)],
)
def test_stop_and_pause_refuse_every_mutating_tool_and_no_read(
    held: Hold, move: str, state: str, refusal: str
) -> None:
    held.start_run(DESK)
    getattr(held, move)(REASON_PERSON)
    assert held.snapshot().state == state
    for tool in MUTATING_TOOLS:
        assert held.refusal_for(tool, DESK) == refusal
    for tool in (*READ_ONLY_TOOLS, TOOL_END_TURN):
        assert held.refusal_for(tool, DESK) is None


def test_pause_moves_only_a_running_run(held: Hold) -> None:
    held.pause()
    assert held.snapshot().state == RUN_IDLE
    held.start_run(DESK)
    held.stop()
    held.pause()
    assert held.snapshot().state == RUN_STOPPED


def test_a_pause_with_requests_behind_a_run_that_is_over_is_theirs(held: Hold) -> None:
    held.pause(waits=True)
    assert held.snapshot().state == RUN_PAUSED
    assert held.resume().state == RUN_IDLE
    held.start_run(DESK)
    held.stop()
    # What a Stop ends is never run again by a Resume.
    assert held.pause(waits=True).state == RUN_STOPPED
    held.turn_ended(DESK)
    assert held.pause(waits=True).state == RUN_PAUSED
    assert held.resume().state == RUN_IDLE


def test_resume_runs_again_while_the_turn_is_open_and_goes_idle_after(held: Hold) -> None:
    held.start_run(DESK)
    held.pause()
    run = held.resume()
    assert (run.state, run.reason) == (RUN_RUNNING, "")
    held.pause()
    held.turn_ended(DESK)
    assert held.snapshot().state == RUN_PAUSED
    assert held.resume().state == RUN_IDLE


def test_resume_leaves_a_stopped_run_stopped(held: Hold) -> None:
    held.start_run(DESK)
    held.stop()
    assert held.resume().state == RUN_STOPPED
    assert held.refusal_for("computer_click", DESK) == REFUSAL_STOPPED


def test_the_turn_end_makes_a_running_run_done(held: Hold) -> None:
    held.start_run(DESK)
    run = held.turn_ended(DESK)
    assert (run.state, run.reason, run.turn_open) == (RUN_IDLE, REASON_DONE, False)


@pytest.mark.parametrize("move", ["stop", "pause"])
def test_the_turn_end_keeps_a_stopped_or_paused_run(held: Hold, move: str) -> None:
    held.start_run(DESK)
    getattr(held, move)()
    before = held.snapshot().state
    run = held.turn_ended(DESK)
    assert (run.state, run.turn_open) == (before, False)


def test_another_sessions_turn_end_changes_nothing(held: Hold) -> None:
    held.start_run(DESK)
    assert held.turn_ended(OTHER).state == RUN_RUNNING
    held.reset()
    assert held.turn_ended("").state == RUN_IDLE


def test_turning_computer_use_off_stops_a_live_run(held: Hold) -> None:
    held.computer_use_off()
    assert held.snapshot().state == RUN_IDLE
    for move in (None, "pause"):
        held.start_run(DESK)
        if move:
            getattr(held, move)()
        run = held.computer_use_off()
        assert (run.state, run.reason) == (RUN_STOPPED, REASON_COMPUTER_USE_OFF)


def test_the_next_ask_clears_a_stop(held: Hold) -> None:
    held.start_run(DESK)
    held.stop()
    held.start_run(DESK)
    assert held.refusal_for("computer_click", DESK) is None


def test_the_listener_hears_each_change_once_and_cannot_break_a_move(held: Hold) -> None:
    heard: list[str] = []
    held.set_listener(lambda run: heard.append(run.state))
    held.start_run(DESK)
    held.pause()
    held.pause()
    held.resume()
    assert heard == [RUN_RUNNING, RUN_PAUSED, RUN_RUNNING]

    def boom(_run: Any) -> None:
        raise RuntimeError("listener")

    held.set_listener(boom)
    assert held.stop().state == RUN_STOPPED


def test_the_run_payload_says_what_the_run_does_and_counts_the_stops(held: Hold) -> None:
    held.stop()
    _running_on_target(held)
    assert held.snapshot().as_payload() == {
        "state": RUN_RUNNING,
        "reason": "",
        "target_app": "Calculator",
        "stops": 1,
    }


def test_many_threads_moving_the_latch_leave_it_in_a_known_state(held: Hold) -> None:
    errors: list[BaseException] = []
    start = threading.Barrier(8)

    def churn(n: int) -> None:
        try:
            start.wait(timeout=10)
            for i in range(200):
                (held.start_run, lambda _k: held.pause(), lambda _k: held.resume())[(n + i) % 3](
                    DESK
                )
                held.refusal_for("computer_click", DESK)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=churn, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert all(not thread.is_alive() for thread in threads)
    assert held.snapshot().state in (RUN_RUNNING, RUN_PAUSED)


def test_an_app_that_quit_is_in_front_of_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its frontmost read answers unknown for good, which would wait on every key press."""
    from kiro_crew.computer_use import apps_macos

    monkeypatch.setattr(apps_macos, "is_frontmost", lambda _pid: None)
    gone: list[int] = []
    monkeypatch.setattr(hold_mod.platform_compat, "pid_exists", lambda pid: pid not in gone)
    assert hold_mod._probe_frontmost(501) is None
    gone.append(501)
    assert hold_mod._probe_frontmost(501) is False


def test_a_run_goes_on_with_its_helpers_after_its_turn(held: Hold) -> None:
    _running_on_target(held)
    heard: list[Any] = []
    held.set_listener(lambda run: heard.append(run.as_payload()))
    mine = held.snapshot().run_id
    assert held.turn_left_helpers(mine + 1).helpers is False
    run = held.turn_left_helpers(mine)
    assert (run.state, run.turn_open, run.helpers) == (RUN_RUNNING, True, True)
    assert heard[-1]["helpers"] is True
    assert held.refusal_for(CLICK, DESK) is None
    over = held.turn_ended(DESK, reason=hold_mod.REASON_UNREADABLE)
    assert (over.state, over.reason, over.helpers) == (RUN_IDLE, hold_mod.REASON_UNREADABLE, False)
    assert held.refusal_for(CLICK, DESK) == REFUSAL_NOT_RUNNING
    # An ended run is not brought back by a late word of its helpers.
    assert held.turn_left_helpers(mine).helpers is False


@pytest.mark.parametrize("paused", [False, True])
def test_an_ask_on_the_same_chat_joins_the_run_its_helpers_keep(held: Hold, paused: bool) -> None:
    _running_on_target(held)
    first = held.turn_left_helpers(held.snapshot().run_id)
    if paused:
        held.pause()
    run = held.start_run(DESK)
    assert (run.state, run.helpers, run.target_app) == (RUN_RUNNING, True, "")
    assert run.run_id == first.run_id


@pytest.mark.parametrize("stopping", [False, True])
def test_a_run_that_is_not_over_is_not_taken_from_its_helpers(held: Hold, stopping: bool) -> None:
    """Another chat's ask while they work, and any ask while a Stop still ends them."""
    held.start_run(DESK)
    held.turn_left_helpers(held.snapshot().run_id)
    if stopping:
        held.stop(ending=True)
    before = held.snapshot()
    assert held.start_run(DESK if stopping else OTHER) == before == held.snapshot()


def _at_its_card(held: Hold) -> int:
    """DESK's turn went on without the answer to a card, which alone keeps its run."""
    held.start_run(DESK)
    return held.turn_left_helpers(held.snapshot().run_id).run_id


@pytest.mark.parametrize("paused", [False, True])
def test_another_run_may_go_before_one_that_waits_at_a_card(held: Hold, paused: bool) -> None:
    held.start_run(DESK)
    mine = held.turn_left_helpers(held.snapshot().run_id).run_id
    if paused:
        held.pause()
        before = held.snapshot()
        # Only Resume ends a pause: nothing goes before the run until then.
        assert held.start_run(OTHER, past=mine) == before == held.snapshot()
        assert held.aside() == () and held.refusal_for(CLICK, DESK) == REFUSAL_PAUSED
        assert held.resume().run_id == mine
    # Only the one that was looked at: another ask, or a look at an older run, is refused.
    assert held.start_run(OTHER).session_key == DESK
    assert held.start_run(OTHER, past=mine - 1).session_key == DESK
    other = held.start_run(OTHER, past=mine)
    assert (other.state, other.session_key, other.helpers) == (RUN_RUNNING, OTHER, False)
    assert held.is_aside(DESK) and not held.is_aside(OTHER)
    assert held.is_open(mine) and held.is_open(other.run_id)
    # The screen is the other one's.
    assert held.refusal_for(CLICK, DESK) == REFUSAL_NOT_RUNNING
    assert held.refusal_for(CLICK, OTHER) is None
    held.turn_ended(OTHER)
    assert held.is_open(mine) and not held.is_open(other.run_id)
    again = held.start_run(DESK)
    assert (again.state, again.session_key) == (RUN_RUNNING, DESK)
    assert held.aside() == () and not held.is_open(mine)


@pytest.mark.parametrize("asked", [False, True])
def test_a_pause_stays_on_when_a_run_that_was_set_aside_goes_on(held: Hold, asked: bool) -> None:
    mine = _at_its_card(held)
    other = held.start_run(OTHER, past=mine).run_id
    held.pause()
    held.turn_ended(OTHER)
    again = held.start_run(DESK, asked=asked)
    assert again.session_key == DESK and again.turn_open and held.aside() == ()
    # It is the same run, unless the person asked for something else there.
    assert (again.run_id == mine) is not asked and again.run_id != other
    if not asked:
        assert (again.state, again.reason) == (RUN_PAUSED, REASON_PERSON)
        assert held.refusal_for(CLICK, DESK) == REFUSAL_PAUSED
        again = held.resume()
    assert (again.state, again.reason) == (RUN_RUNNING, "")
    assert held.refusal_for(CLICK, DESK) is None
    held.turn_ended(DESK)
    assert held.start_run(OTHER).run_id > max(mine, other), "no two runs have one number"


def test_no_run_goes_before_one_that_a_stop_is_ending(held: Hold) -> None:
    mine = _at_its_card(held)
    held.stop(ending=True)
    assert held.start_run(OTHER, past=mine).session_key == DESK and held.aside() == ()


@pytest.mark.parametrize(
    ("what", "stays"),
    [
        ("the other one's end", True),
        ("a Stop of the other one", True),
        ("the end of an older run of the chat", True),
        ("its own end", False),
        ("a Stop on its chat page", False),
        ("Computer Use off", False),
    ],
)
def test_what_ends_a_run_that_is_set_aside(held: Hold, what: str, stays: bool) -> None:
    mine = _at_its_card(held)
    held.start_run(OTHER, past=mine)
    if what == "the other one's end":
        held.turn_ended(OTHER)
    elif what == "a Stop of the other one":
        held.stop()
    elif what == "the end of an older run of the chat":
        held.turn_ended(DESK, run_id=mine - 1)
    elif what == "its own end":
        held.turn_ended(DESK, run_id=mine)
    elif what == "a Stop on its chat page":
        held.turn_ended(DESK)
    else:
        held.computer_use_off()
    assert held.is_aside(DESK) is held.is_open(mine) is stays


def test_a_stop_and_what_ends_it_belong_to_one_run(held: Hold) -> None:
    _running_on_target(held)
    stopped = held.stop(ending=True)
    assert stopped.helpers and held.stop_done(stopped.run_id - 1).helpers
    assert held.turn_ended(DESK).helpers
    assert not held.stop_done(stopped.run_id).helpers
    held.start_run(DESK)
    newer = held.turn_left_helpers(held.snapshot().run_id)
    assert newer.run_id == stopped.run_id + 1
    # What is left over from the stopped run moves nothing of this one.
    held.stop_done(stopped.run_id)
    held.turn_ended(DESK, run_id=stopped.run_id)
    assert held.snapshot() == newer


@pytest.mark.parametrize("how", ["stopped", "ended", "another chat"])
def test_no_other_ask_joins(held: Hold, how: str) -> None:
    _running_on_target(held)
    first = held.snapshot().run_id
    if how == "stopped":
        held.stop()
    elif how == "ended":
        held.turn_ended(DESK)
    assert held.start_run(OTHER if how == "another chat" else DESK).run_id == first + 1


# ── the wait for the person ──


@pytest.mark.parametrize("event_type", HANDS_EVENT_TYPES)
def test_a_verb_waits_for_the_persons_hands_and_goes_on_by_itself(
    held: Hold, parts, event_type: int
) -> None:
    clock, idle, _ = parts
    _running_on_target(held)
    shown: list[Any] = []
    held.set_listener(lambda run: shown.append(run.as_payload().get("waits_in")))
    idle.by_type[event_type] = 0.5
    began = clock.now
    assert _wait(held) is None
    assert clock.now - began == pytest.approx(HANDS_QUIET_SECS - 0.5, abs=2 * POLL_INTERVAL_SECS)
    # The panel heard which app it waits in, and that it is over. Nothing else changed.
    assert shown == ["Calculator", None]
    assert held.snapshot().state == RUN_RUNNING and held.snapshot().pauses == 0


@pytest.mark.parametrize("event_type", [CG_EVENT_SCROLL_WHEEL, CG_EVENT_MOUSE_MOVED])
def test_a_scroll_or_a_mouse_move_makes_nothing_wait(held: Hold, parts, event_type: int) -> None:
    clock, idle, _ = parts
    _running_on_target(held)
    idle.by_type[event_type] = 0.0
    began = clock.now
    assert _wait(held) is None and clock.now == began


@pytest.mark.parametrize("where", ["another app", "another window", "long ago"])
def test_a_verb_that_is_no_conflict_does_not_wait(held: Hold, parts, where: str) -> None:
    clock, idle, front = parts
    _running_on_target(held)
    idle.by_type[CG_EVENT_KEY_DOWN] = HANDS_QUIET_SECS if where == "long ago" else 0.0
    front.answer = {700} if where == "another app" else {501}
    began = clock.now
    assert _wait(held, beside=lambda: where == "another window") is None
    assert clock.now == began


@pytest.mark.parametrize("mouse", ["a click", "a drag", "a held button"])
def test_the_keys_in_another_window_say_nothing_of_the_mouse(held: Hold, parts, mouse: str) -> None:
    """Command and a drag move a window that has not the keys."""
    _, idle, _ = parts
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
    if mouse == "a held button":
        held._holds_button = lambda: True
    else:
        drag = mouse == "a drag"
        idle.by_type[CG_EVENT_LEFT_MOUSE_DRAGGED if drag else CG_EVENT_LEFT_MOUSE_DOWN] = 0.5
    assert held.person_there(501, lambda: True)


def test_a_person_who_never_stops_gets_the_verb_refused_not_the_run_paused(
    held: Hold, parts
) -> None:
    clock, idle, _ = parts
    _running_on_target(held)
    held._wait = lambda secs: setattr(clock, "now", clock.now + secs)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
    began = clock.now
    assert _wait(held) == REFUSAL_PERSON_THERE
    assert clock.now - began == pytest.approx(HANDS_WAIT_SECS, abs=2 * POLL_INTERVAL_SECS)
    run = held.snapshot()
    assert (run.state, run.waiting) == (RUN_RUNNING, ())


@pytest.mark.parametrize(
    "move, refusal",
    [
        ("stop", REFUSAL_STOPPED),
        ("pause", REFUSAL_PAUSED),
        ("computer_use_off", REFUSAL_STOPPED),
    ],
)
def test_the_persons_stop_or_pause_ends_a_wait_at_once(
    held: Hold, parts, move: str, refusal: str
) -> None:
    clock, idle, _ = parts
    _running_on_target(held)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
    held._wait = lambda _secs: getattr(held, move)()
    assert _wait(held) == refusal
    assert held.snapshot().waiting == ()


def test_a_pause_while_it_waits_lasts_until_resume(held: Hold, parts) -> None:
    """The person leaves for a while: two seconds without their hands do not start it again."""
    clock, idle, _ = parts
    _running_on_target(held)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
    held._wait = lambda _secs: held.pause()
    assert _wait(held) == REFUSAL_PAUSED
    shown = held.snapshot().as_payload()
    assert shown["state"] == RUN_PAUSED and "waits_in" not in shown
    _later(clock, idle, 10 * HANDS_QUIET_SECS)
    assert _wait(held) == REFUSAL_PAUSED
    held.resume()
    assert _wait(held) is None


@pytest.mark.parametrize("event_type", [CG_EVENT_SCROLL_WHEEL, CG_EVENT_KEY_DOWN])
def test_a_point_is_worth_nothing_once_the_person_used_the_app(
    held: Hold, parts, event_type: int
) -> None:
    clock, idle, front = parts
    idle.by_type[event_type] = 5.0
    assert held.point_refusal(501, clock.now - 1) is None
    assert held.point_refusal(501, clock.now - 9) == REFUSAL_POINT_OLD
    front.answer = {700}
    assert held.point_refusal(501, clock.now - 9) is None
    front.answer = True
    idle.by_type[event_type] = 0.0
    held.note_panel_input()  # a key's mark: it was the panel's. A scroll has none
    scrolled = event_type == CG_EVENT_SCROLL_WHEEL
    assert held.point_refusal(501, clock.now - 9) == (REFUSAL_POINT_OLD if scrolled else None)
    # A press on the panel does not hide what they did in the app before it.
    idle.by_type[event_type] = 5.0
    assert held.point_refusal(501, clock.now - 9) == REFUSAL_POINT_OLD


@pytest.mark.parametrize("also", [None, CG_EVENT_SCROLL_WHEEL, CG_EVENT_LEFT_MOUSE_DOWN])
def test_typing_beside_is_excused_and_nothing_else(held: Hold, parts, also: "int | None") -> None:
    clock, idle, _ = parts
    read = clock.now - 9
    assert held.point_refusal(501, read, beside=lambda: pytest.fail("asked for nothing")) is None
    idle.by_type[CG_EVENT_KEY_DOWN] = 5.0
    if also is not None:
        idle.by_type[also] = 5.0
    assert held.point_refusal(501, read, beside=lambda: False) == REFUSAL_POINT_OLD
    left = None if also is None else REFUSAL_POINT_OLD
    assert held.point_refusal(501, read, beside=lambda: True) == left


def test_a_press_on_the_panel_does_not_claim_a_key_from_before_it(held: Hold, parts) -> None:
    clock, idle, _ = parts
    read_at = clock.now - 9
    idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.0
    held.note_panel_input()  # Allow, say
    assert held.point_refusal(501, read_at) is None
    for ago in (1.0, 0.3):
        idle.by_type[CG_EVENT_KEY_DOWN] = ago
        assert held.point_refusal(501, read_at) == REFUSAL_POINT_OLD


def test_a_mark_that_is_looked_at_late_does_not_claim_a_press_since(held: Hold, parts) -> None:
    """A busy gateway: the click was on the panel, and the key went to the app after it."""
    clock, idle, _ = parts
    read_at, arrived = clock.now - 9, held.now()
    idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.0
    _later(clock, idle, 0.6)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1
    held.note_panel_input(arrived)
    assert held.point_refusal(501, read_at) == REFUSAL_POINT_OLD
    idle.by_type[CG_EVENT_KEY_DOWN] = 99.0
    assert held.point_refusal(501, read_at) is None


@pytest.mark.parametrize("first", [CG_EVENT_KEY_DOWN, CG_EVENT_LEFT_MOUSE_DOWN])
def test_each_mark_is_of_the_press_it_came_with(held: Hold, parts, first: int) -> None:
    """Tab to Allow and a click on it, or a click on the panel and one on Allow."""
    clock, idle, _ = parts
    read_at = clock.now - 9
    idle.by_type[first] = 0.0
    held.note_panel_input()
    _later(clock, idle, 0.3)
    idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.0
    held.note_panel_input()
    assert held.point_refusal(501, read_at) is None
    assert held.person_there(501) is False
    # What they did in the app right before the two takes neither mark.
    kind = CG_EVENT_RIGHT_MOUSE_DOWN if first == CG_EVENT_KEY_DOWN else CG_EVENT_KEY_DOWN
    idle.by_type[kind] = 0.4
    assert held.point_refusal(501, read_at) == REFUSAL_POINT_OLD
    assert held.person_there(501) is True


@pytest.mark.parametrize(
    ("in_the_app", "on_the_panel"),
    [
        (CG_EVENT_KEY_DOWN, CG_EVENT_LEFT_MOUSE_DOWN),
        (CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_KEY_DOWN),
    ],
)
def test_a_press_on_the_panel_does_not_end_the_wait_for_the_app(
    held: Hold, parts, in_the_app: int, on_the_panel: int
) -> None:
    _, idle, _ = parts
    idle.by_type.update({in_the_app: 1.0, on_the_panel: 0.0})
    held.note_panel_input()  # Allow, one second after they worked in the app
    assert held.person_there(501) is True
    idle.by_type[in_the_app] = HANDS_QUIET_SECS
    assert held.person_there(501) is False


class Presses:
    """This Mac's count of presses, in both tables, beside the idle times they show in."""

    def __init__(self, clock: Clock, idle: Idle) -> None:
        self.clock, self.idle = clock, idle
        self.made = dict.fromkeys(COUNTED_EVENT_TYPES, 7)

    def __call__(self) -> "tuple[int, ...]":
        return tuple(self.made.values()) * 2

    def press(self, down: int = CG_EVENT_LEFT_MOUSE_DOWN) -> None:
        for kind in (down, CG_EVENT_LEFT_MOUSE_UP) if down != CG_EVENT_KEY_DOWN else (down,):
            self.made[kind] += 1
            self.idle.by_type[kind] = 0.0


@pytest.fixture
def presses(held: Hold, parts) -> Presses:
    counter = Presses(parts[0], parts[1])
    held.count_presses = counter
    return counter


@pytest.mark.parametrize("panel", [1, 3])
@pytest.mark.parametrize("kind", [CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_KEY_DOWN])
def test_a_press_on_the_panel_does_not_hide_the_one_before_it_from_a_point(
    held: Hold, parts, presses: Presses, kind: int, panel: int
) -> None:
    """They click in the app, and then Allow: only the click on Allow is the newest."""
    clock, idle, _ = parts
    read_at, read = clock.now, presses()
    _later(clock, idle, 1.0)
    presses.press(kind)
    for _ in range(panel):
        _later(clock, idle, 1.0)
        presses.press(kind)
        held.note_panel_input()
    assert held.point_refusal(501, read_at) is None, "the idle times do not tell"
    assert held.point_refusal(501, read_at, presses=read) == REFUSAL_POINT_OLD


def test_each_press_on_the_panel_is_taken_off_the_count_once(
    held: Hold, parts, presses: Presses
) -> None:
    clock, idle, _ = parts
    presses.press()
    held.note_panel_input()  # the one that sent the request, from before the read
    _later(clock, idle, 1.0)
    read_at, read = clock.now, presses()
    for down in (CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_KEY_DOWN, CG_EVENT_LEFT_MOUSE_DOWN):
        _later(clock, idle, 1.0)
        presses.press(down)
        held.note_panel_input()
        held.note_panel_input()  # a second mark of the same press is no second press
    assert held.point_refusal(501, read_at, presses=read) is None
    # One in the app, hidden by one more on the panel. No mark is left over that could stand for it.
    _later(clock, idle, 1.0)
    presses.press()
    _later(clock, idle, 1.0)
    presses.press()
    held.note_panel_input()
    assert held.point_refusal(501, read_at, presses=read) == REFUSAL_POINT_OLD


def test_the_gateways_own_click_is_no_press_of_the_persons_to_a_point(
    held: Hold, parts, presses: Presses
) -> None:
    """Of another session, say, in another window."""
    clock, idle, _ = parts
    read_at, read = clock.now, presses()
    clock.now += 0.01
    for _ in range(2):
        with held.own_input():
            _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_LEFT_MOUSE_UP)
        presses.press()
        _later(clock, idle, HANDS_QUIET_SECS + 1)
    assert held.point_refusal(501, read_at, presses=read) is None
    presses.made[CG_EVENT_LEFT_MOUSE_DOWN] += 1
    assert held.point_refusal(501, read_at, presses=read) == REFUSAL_POINT_OLD


def test_a_mark_that_came_late_does_not_hide_the_next_click_from_a_point(
    held: Hold, parts, presses: Presses
) -> None:
    clock, idle, _ = parts
    read_at, read = clock.now, presses()
    _later(clock, idle, 1.0)
    presses.press()  # Allow
    _later(clock, idle, 0.1)
    presses.press()  # and in the app, before the mark of the first is here
    held.note_panel_input()
    assert held.point_refusal(501, read_at, presses=read) == REFUSAL_POINT_OLD


@pytest.mark.parametrize(
    ("read", "now"),
    [((), (1,) * 14), ((1,) * 14, ()), ((1,) * 14, (1,) * 7), ((2,) * 14, (1,) * 14)],
    ids=["none at the read", "none now", "another count", "started again"],
)
def test_a_count_that_cannot_be_told_reads_as_a_press(
    held: Hold, parts, read: "tuple[int, ...]", now: "tuple[int, ...]"
) -> None:
    clock, _, front = parts
    held.count_presses = lambda: now
    assert held.point_refusal(501, clock.now - 1, presses=read) == REFUSAL_POINT_OLD
    front.answer = {700}
    assert held.point_refusal(501, clock.now - 1, presses=read) is None


def test_only_so_many_marks_are_kept(held: Hold, parts, presses: Presses) -> None:
    clock, idle, _ = parts
    for _ in range(PANEL_MARKS_KEPT + 3):
        _later(clock, idle, 1.0)
        presses.press()
        held.note_panel_input()
    assert len(held._marks) == PANEL_MARKS_KEPT
    assert held._marks[-1] == (CG_EVENT_LEFT_MOUSE_DOWN, clock.now)


def test_a_drag_goes_with_the_button_that_went_down_before_it(held: Hold, parts) -> None:
    _, idle, _ = parts
    idle.by_type.update({CG_EVENT_LEFT_MOUSE_DOWN: 0.4, CG_EVENT_LEFT_MOUSE_DRAGGED: 0.0})
    assert held.person_there(501) is True
    held.note_panel_input()  # the panel, moved by hand
    held._holds_button = lambda: True
    assert held.person_there(501) is False
    # The button went down on the panel after a drag in the app.
    idle.by_type.update({CG_EVENT_LEFT_MOUSE_DOWN: 0.0, CG_EVENT_LEFT_MOUSE_DRAGGED: 1.0})
    held.note_panel_input()
    assert held.person_there(501) is True
    idle.by_type[CG_EVENT_LEFT_MOUSE_DRAGGED] = HANDS_QUIET_SECS
    assert held.person_there(501) is False


def test_a_release_is_an_input_of_its_own_and_goes_with_its_button(held: Hold, parts) -> None:
    """A control acts as the button comes up, however long it was held."""
    clock, idle, _ = parts
    idle.by_type.update({CG_EVENT_LEFT_MOUSE_DOWN: 30.0, CG_EVENT_LEFT_MOUSE_UP: 0.0})
    assert held.person_there(501) is True
    assert held.point_refusal(501, clock.now - 5) == REFUSAL_POINT_OLD
    # A click on the panel: its mark comes with the button down.
    idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.0
    idle.by_type[CG_EVENT_LEFT_MOUSE_UP] = 30.0
    held.note_panel_input()
    _later(clock, idle, 0.1)
    idle.by_type[CG_EVENT_LEFT_MOUSE_UP] = 0.0
    assert held.person_there(501) is False
    assert held.point_refusal(501, clock.now - 5) is None


def test_a_button_held_still_is_a_hand_in_the_app(held: Hold, parts) -> None:
    _, idle, front = parts
    idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 30.0
    assert not held.person_there(501)
    held._holds_button = lambda: True
    assert held.person_there(501)
    front.answer = {700}
    assert not held.person_there(501)


def test_the_gateways_own_click_does_not_count_as_the_persons_later(held: Hold, parts) -> None:
    clock, idle, _ = parts
    read_at = clock.now
    clock.now += 5
    for kind in (CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_RIGHT_MOUSE_DOWN):
        began = held._before_post(kind)
        idle.by_type[kind] = 0.0
        held._posted(kind, began)
        clock.now += 5
        idle.by_type = {made: ago + 5 for made, ago in idle.by_type.items()}
    assert held.point_refusal(501, read_at) is None


def test_the_gateways_own_click_does_not_hide_the_persons_before_it(held: Hold, parts) -> None:
    clock, idle, _ = parts
    read_at = clock.now
    clock.now += 5
    idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 1.0
    for _ in range(2):  # the second one's own housekeeping keeps it too
        began = held._before_post(CG_EVENT_LEFT_MOUSE_DOWN)
        idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.0
        held._posted(CG_EVENT_LEFT_MOUSE_DOWN, began)
        clock.now += 5
        idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 5.0
    assert held.point_refusal(501, read_at) == REFUSAL_POINT_OLD
    assert held.point_refusal(501, clock.now - 1) is None


def test_a_point_stays_old_when_the_person_went_to_another_app(held: Hold, parts) -> None:
    clock, idle, front = parts
    read_at = clock.now
    clock.now += 9
    idle.by_type[CG_EVENT_SCROLL_WHEEL] = 5.0
    front.answer = {700}
    assert held.point_refusal(501, read_at, in_front=True) == REFUSAL_POINT_OLD
    # A read that found it behind the person's app: what they do there does not count.
    assert held.point_refusal(501, read_at, in_front=False) is None


def test_only_so_many_wait_at_once_and_each_ends_its_own_wait(held: Hold, parts) -> None:
    _, idle, _ = parts
    _running_on_target(held)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
    passes, inner = held._wait, []

    def another(secs: float) -> None:
        held._wait = passes
        # A second one starts while the first waits, and a third finds no room.
        assert held._add_waiting(("second", "Notes"))
        inner.append(_wait(held))
        passes(secs)

    held._wait = another
    assert _wait(held) is None
    assert inner == [REFUSAL_PERSON_THERE]
    assert held.snapshot().waiting == (("second", "Notes"),)


def test_a_newer_ask_meanwhile_is_not_told_of_the_old_wait(held: Hold, parts) -> None:
    clock, idle, _ = parts
    _running_on_target(held)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.0
    held._wait = lambda _secs: held.start_run(OTHER)
    assert _wait(held) == REFUSAL_NOT_RUNNING
    assert "waits_in" not in held.snapshot().as_payload()


@pytest.mark.parametrize("answer", [None, RuntimeError("probe"), "yes"])
def test_a_frontmost_answer_it_cannot_read_counts_as_in_front(
    held: Hold, parts, answer: Any
) -> None:
    _, idle, front = parts
    front.answer = answer
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.5
    assert held.person_there(501) is True


@pytest.mark.parametrize("bad", [RuntimeError("read"), float("nan"), float("inf"), -1.0])
def test_an_idle_read_that_fails_counts_as_input_now(held: Hold, parts, bad: Any) -> None:
    _, idle, _ = parts
    if isinstance(bad, Exception):
        idle.error = bad
    else:
        idle.by_type[CG_EVENT_KEY_DOWN] = bad
    assert held.person_there(501) is True and held.input_readable() is False
    assert held.pointer_refusal() == REFUSAL_PERSON_ACTIVE


def test_the_gateways_own_click_is_not_the_persons(held: Hold, parts) -> None:
    clock, idle, _ = parts
    with held.own_input():
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN)
        _later(clock, idle, 0.05)
        assert held.person_there(501) is False
        idle.by_type[CG_EVENT_KEY_DOWN] = 0.0  # a key is never the gateway's
        assert held.person_there(501) is True


def test_posts_no_read_can_reach_are_dropped(held: Hold, parts) -> None:
    clock, idle, _ = parts
    for _ in range(3):
        with held.own_input():
            _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN)
            _later(clock, idle, 0.1)
    assert len(held._own_posts) == 3
    _later(clock, idle, HANDS_QUIET_SECS + OWN_POST_TOLERANCE_SECS)
    with held.own_input():
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN)
    assert len(held._own_posts) == 1
    assert held.person_there(501) is False


@pytest.mark.parametrize("mark", ["just after", "late", "lost", "stale"])
def test_input_on_the_panel_makes_nothing_wait_once_its_mark_is_here(
    held: Hold, parts, mark: str
) -> None:
    """Allow, clicked in the panel, and the call it lets through."""
    clock, idle, _ = parts
    if mark == "stale":
        idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.0
        held.note_panel_input()
        _later(clock, idle, PANEL_MARK_SECS + 0.01)
    idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.0
    if mark in ("just after", "late"):
        assert held.person_there(501) is True
        _later(clock, idle, 0.02 if mark == "just after" else PANEL_MARK_LATE_SECS + 0.01)
        held.note_panel_input()
    assert held.person_there(501) is (mark != "just after")


def test_a_panel_mark_that_cannot_read_the_clock_is_dropped(parts) -> None:
    _clock, idle, front = parts

    def broken() -> float:
        raise RuntimeError("clock")

    fresh = Hold(idle_reader=idle, frontmost=front, clock=broken)
    fresh.note_panel_input()
    assert fresh._marks == ()


# ── the pointer rule ──


@pytest.mark.parametrize("event_type", POINTER_RULE_EVENT_TYPES)
def test_recent_input_refuses_a_pointer_move(held: Hold, parts, event_type: int) -> None:
    _, idle, _ = parts
    idle.by_type[event_type] = 0.5
    assert held.pointer_refusal() == REFUSAL_PERSON_ACTIVE


def test_input_a_second_old_lets_the_pointer_move(held: Hold, parts) -> None:
    _, idle, _ = parts
    assert held.pointer_refusal() is None
    idle.by_type[CG_EVENT_MOUSE_MOVED] = 1.5
    assert held.pointer_refusal() is None


def test_the_gateways_own_drag_does_not_trip_the_pointer_rule(held: Hold, parts) -> None:
    clock, idle, _ = parts
    with held.own_input():
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_LEFT_MOUSE_DRAGGED)
        _later(clock, idle, 0.02)
    assert held.pointer_refusal() is None


def test_the_persons_mouse_move_trips_the_pointer_rule_after_an_own_call(held: Hold, parts) -> None:
    clock, idle, _ = parts
    with held.own_input():
        clock.now += 0.2
        idle.by_type[CG_EVENT_MOUSE_MOVED] = 0.1
    assert held.pointer_refusal() == REFUSAL_PERSON_ACTIVE


@pytest.mark.parametrize("event_type", [None, CG_EVENT_RIGHT_MOUSE_DOWN, CG_EVENT_MOUSE_MOVED])
def test_a_pointer_move_is_refused_while_another_pointer_call_is_in_flight(
    held: Hold, parts, event_type: "int | None"
) -> None:
    clock, idle, _ = parts
    with held.own_input():
        clock.now += 0.2
        if event_type is not None:
            idle.by_type[event_type] = 0.1
        assert held.pointer_refusal() == REFUSAL_POINTER_BUSY
    clock.now += POINTER_IDLE_SECS + OWN_POST_TOLERANCE_SECS
    idle.by_type.clear()
    assert held.pointer_refusal() is None


def test_the_own_input_types_are_only_the_ones_a_global_gesture_posts() -> None:
    assert CG_EVENT_KEY_DOWN not in OWN_INPUT_EVENT_TYPES
    assert CG_EVENT_SCROLL_WHEEL not in OWN_INPUT_EVENT_TYPES
    assert CG_EVENT_MOUSE_MOVED not in OWN_INPUT_EVENT_TYPES


def test_the_pointer_rule_refuses_when_the_clock_fails(held: Hold, parts) -> None:
    clock, _, _ = parts

    def broken() -> float:
        raise RuntimeError("clock")

    held._clock = broken
    assert held.pointer_refusal() == REFUSAL_PERSON_ACTIVE


# ── the package wrappers ──


def test_the_wrappers_fail_closed_when_the_hold_breaks(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Hold:
        raise RuntimeError("hold")

    monkeypatch.setattr(hold_mod, "get_hold", broken)
    caller = desktop_agent.DesktopCaller(desktop=True, root=DESK)
    assert desktop_agent.hold_refusal("computer_click", caller) == REFUSAL_STOPPED
    assert desktop_agent.hold_refusal("computer_get_state", caller) is None
    assert desktop_agent.pointer_refusal() == REFUSAL_PERSON_ACTIVE
    desktop_agent.note_target("Calculator", 1)
    target: Any = SimpleNamespace(name="Calculator", pid=UNALLOCATABLE_PID)
    for ask in (desktop_agent.person_wait, desktop_agent.person_refusal):
        assert ask(target, lambda: None, lambda: False) == REFUSAL_PERSON_THERE


@pytest.mark.parametrize("paused", [True, False])
def test_a_call_of_a_run_that_may_not_go_on_says_why(held: Hold, paused: bool) -> None:
    """A pause takes the leave of a fast run as its end does, and the person resumes it."""
    held.start_run(DESK)
    caller = desktop_agent.DesktopCaller(desktop=True, root=DESK)
    still = partial(desktop_agent.admitted_refusal, CLICK, caller, desktop_agent.run_generation())
    assert still() is None
    if paused:
        held.pause()
    target = AppRef(name="Music", pid=UNALLOCATABLE_PID)
    with structured._collecting(None, structured.Leave(lambda: False)):
        said = desktop_agent.person_wait(target, still, lambda: False)
    assert said == (REFUSAL_PAUSED if paused else REFUSAL_NOT_RUNNING)


def test_screenshots_are_withheld_when_the_check_breaks(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_key: str, *, attested: bool) -> Any:
        raise RuntimeError("identity")

    monkeypatch.setattr(desktop_agent, "desktop_caller", broken)
    assert desktop_agent.screenshots_withheld(DESK, attested=True) is True


# ── identity ──


class Dash:
    """The two lookups over a small slot and sub-agent table."""

    def __init__(self) -> None:
        self.origins: dict[str, "str | None"] = {}
        self.parents: dict[str, "str | None"] = {}
        self.error: "Exception | None" = None

    def origin(self, key: str) -> "str | None":
        if self.error is not None:
            raise self.error
        return self.origins.get(key, "")

    def parent(self, key: str) -> "str | None":
        return self.parents.get(key, "")

    def install(self) -> None:
        identity.install_lookups(slot_origin=self.origin, parent_of=self.parent)


@pytest.fixture
def dash() -> Dash:
    table = Dash()
    table.install()
    return table


def test_the_constants_match_the_dashboard_and_the_shim() -> None:
    assert identity.DESKTOP_AGENT_ORIGIN == SlotOrigin.DESKTOP_AGENT
    assert identity.UNRESOLVED_PREFIX == mcp_computer.UNRESOLVED_SESSION_PREFIX


def test_the_runs_own_session_is_a_desktop_session(held: Hold, dash: Dash) -> None:
    held.start_run(DESK)
    assert identity.is_desktop_session(DESK) is True
    assert identity.is_desktop_session(OTHER) is False


def test_a_slot_of_desktop_origin_is_a_desktop_session(held: Hold, dash: Dash) -> None:
    dash.origins[OTHER] = SlotOrigin.DESKTOP_AGENT
    assert identity.is_desktop_session(OTHER) is True
    dash.origins[OTHER] = SlotOrigin.USER
    assert identity.is_desktop_session(OTHER) is False


def test_a_sub_agent_of_the_desktop_chat_is_a_desktop_session(held: Hold, dash: Dash) -> None:
    dash.origins[DESK] = SlotOrigin.DESKTOP_AGENT
    dash.parents["subagent:b"] = "subagent:a"
    dash.parents["subagent:a"] = DESK
    assert identity.is_desktop_session("subagent:b") is True
    dash.parents["subagent:c"] = OTHER
    assert identity.is_desktop_session("subagent:c") is False


def test_a_callers_root_is_the_nearest_desktop_chat_of_its_lineage(held: Hold, dash: Dash) -> None:
    """The run's chat, any chat of desktop origin, and a sub-agent's nearest desktop
    ancestor: never a further one, and never the run's chat for another chat's child."""
    third = "dashboard:chat-3-100"
    dash.origins[DESK] = dash.origins[third] = SlotOrigin.DESKTOP_AGENT
    dash.parents["subagent:a"] = DESK
    dash.parents["subagent:a2"] = "subagent:a"
    dash.parents["subagent:b"] = third
    held.start_run(third)
    assert identity.desktop_root(third) == third
    assert identity.desktop_root(DESK) == DESK
    assert identity.desktop_root("subagent:a2") == DESK
    assert identity.desktop_root("subagent:b") == third
    dash.parents["subagent:o"] = OTHER
    assert identity.desktop_root("subagent:o") == ""
    assert identity.desktop_root(OTHER) == ""
    # The run's own chat is its root even with no lookups to read.
    identity.clear_lookups()
    assert identity.desktop_root(third) == third


def test_a_root_that_cannot_be_named_is_none(held: Hold, dash: Dash) -> None:
    dash.origins["subagent:x"] = None
    dash.parents["subagent:lost"] = None
    dash.parents["subagent:loop"] = "subagent:loop2"
    dash.parents["subagent:loop2"] = "subagent:loop"
    for n in range(identity.MAX_LINEAGE_DEPTH + 2):
        dash.parents[f"subagent:d{n}"] = f"subagent:d{n + 1}"
    held.start_run(DESK)
    for key in (
        "",
        "unresolved:4242",
        "subagent:x",
        "subagent:lost",
        "subagent:loop",
        "subagent:d0",
    ):
        assert identity.desktop_root(key) is None, key
    dash.error = RuntimeError("lookup")
    assert identity.desktop_root(OTHER) is None
    identity.clear_lookups()
    assert identity.desktop_root(OTHER) is None


def test_the_wrapper_asks_the_hold_with_the_callers_root(held: Hold, dash: Dash) -> None:
    dash.origins[DESK] = dash.origins[OTHER] = SlotOrigin.DESKTOP_AGENT
    dash.parents["subagent:a"] = DESK
    dash.parents["subagent:b"] = OTHER
    dash.parents["subagent:lost"] = None
    held.start_run(DESK)
    held.turn_ended(DESK)
    held.start_run(OTHER)

    def refusal(tool: str, key: str) -> "str | None":
        return desktop_agent.hold_refusal(tool, desktop_agent.desktop_caller(key, attested=True))

    assert refusal(CLICK, OTHER) is None
    assert refusal(CLICK, "subagent:b") is None
    for key in (DESK, "subagent:a", "subagent:lost", "unresolved:1"):
        assert refusal(CLICK, key) == REFUSAL_NOT_RUNNING, key
        assert refusal("computer_get_state", key) is None


@pytest.mark.parametrize("key", ["", "unresolved:4242"])
def test_a_caller_it_cannot_name_is_desktop_only_while_a_turn_is_live(
    held: Hold, dash: Dash, key: str
) -> None:
    assert identity.is_desktop_session(key) is False
    held.start_run(DESK)
    assert identity.is_desktop_session(key) is True
    held.turn_ended(DESK)
    assert identity.is_desktop_session(key) is False


def test_an_unknown_answer_a_loop_or_a_deep_lineage_reads_as_live(held: Hold, dash: Dash) -> None:
    dash.origins["subagent:x"] = None
    dash.parents["subagent:loop"] = "subagent:loop2"
    dash.parents["subagent:loop2"] = "subagent:loop"
    for n in range(identity.MAX_LINEAGE_DEPTH + 2):
        dash.parents[f"subagent:d{n}"] = f"subagent:d{n + 1}"
    keys = ("subagent:x", "subagent:loop", "subagent:d0")
    assert [identity.is_desktop_session(k) for k in keys] == [False, False, False]
    held.start_run(DESK)
    assert [identity.is_desktop_session(k) for k in keys] == [True, True, True]


def test_a_lookup_that_raises_reads_as_live(held: Hold, dash: Dash) -> None:
    dash.error = RuntimeError("lookup")
    assert identity.is_desktop_session(OTHER) is False
    held.start_run("dashboard:chat-9-1")
    assert identity.is_desktop_session(OTHER) is True


def test_no_lookups_reads_as_live(held: Hold) -> None:
    identity.clear_lookups()
    assert identity.is_desktop_session(OTHER) is False
    held.start_run(DESK)
    assert identity.is_desktop_session(OTHER) is True


# ── the caller reading: an attested key and an unattested one ──


def test_an_attested_key_reads_as_its_lineage(held: Hold, dash: Dash) -> None:
    dash.origins[DESK] = SlotOrigin.DESKTOP_AGENT
    held.start_run(DESK)
    assert identity.desktop_caller(DESK, attested=True) == identity.DesktopCaller(True, DESK)
    assert identity.desktop_caller(OTHER, attested=True) == identity.DesktopCaller(False, "")


@pytest.mark.parametrize("key", [DESK, OTHER, "", "unresolved:4242"])
def test_an_unattested_key_has_no_root_while_a_desktop_turn_is_live(
    held: Hold, dash: Dash, key: str
) -> None:
    """Running, paused, or stopped with its turn still open: every unattested key is a
    desktop caller with no root, the running run's own key included."""
    dash.origins[DESK] = SlotOrigin.DESKTOP_AGENT
    expected = identity.DesktopCaller(desktop=True, root=None)
    held.start_run(DESK)
    assert identity.desktop_caller(key, attested=False) == expected
    held.pause()
    assert identity.desktop_caller(key, attested=False) == expected
    held.stop()
    assert identity.desktop_caller(key, attested=False) == expected


def test_an_unattested_key_reads_its_lineage_but_no_root_outside_a_live_turn(
    held: Hold, dash: Dash
) -> None:
    """Before any run, after a run's turn ended, and in a process with no lookups."""
    dash.origins[DESK] = SlotOrigin.DESKTOP_AGENT
    readings = {
        DESK: identity.DesktopCaller(True, None),
        OTHER: identity.DesktopCaller(False, None),
        "": identity.DesktopCaller(False, None),
        "unresolved:4242": identity.DesktopCaller(False, None),
    }
    assert {k: identity.desktop_caller(k, attested=False) for k in readings} == readings
    held.start_run(DESK)
    held.turn_ended(DESK)
    assert held.snapshot().session_key == DESK
    assert {k: identity.desktop_caller(k, attested=False) for k in readings} == readings
    identity.clear_lookups()
    assert identity.desktop_caller(OTHER, attested=False) == identity.DesktopCaller(False, None)


def test_an_unattested_key_has_no_root_when_its_run_starts_after_the_reading(
    held: Hold, dash: Dash
) -> None:
    dash.origins[DESK] = SlotOrigin.DESKTOP_AGENT
    caller = identity.desktop_caller(DESK, attested=False)
    held.start_run(DESK)
    assert desktop_agent.hold_refusal(CLICK, caller) == REFUSAL_NOT_RUNNING


def test_an_unattested_key_is_a_desktop_caller_with_no_root_when_the_hold_breaks(
    dash: Dash, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> Hold:
        raise RuntimeError("hold")

    monkeypatch.setattr(hold_mod, "get_hold", broken)
    expected = identity.DesktopCaller(desktop=True, root=None)
    assert identity.desktop_caller(OTHER, attested=False) == expected


def test_the_call_record_answers_for_its_own_key_and_is_restored() -> None:
    assert desktop_agent.call_attested(OTHER) is True
    with desktop_agent.calling(OTHER, attested=False):
        assert desktop_agent.call_attested(OTHER) is False
        with desktop_agent.calling(DESK, attested=True):
            assert desktop_agent.call_attested(DESK) is True
            assert desktop_agent.call_attested(OTHER) is False
        assert desktop_agent.call_attested(OTHER) is False
        assert desktop_agent.call_attested(DESK) is False
    assert desktop_agent.call_attested(OTHER) is True


def test_the_call_record_is_cleared_when_the_call_raises() -> None:
    with pytest.raises(RuntimeError):
        with desktop_agent.calling(OTHER, attested=False):
            raise RuntimeError("driver")
    assert desktop_agent.call_attested(OTHER) is True


def test_the_call_record_is_this_threads_alone() -> None:
    seen: list[bool] = []
    with desktop_agent.calling(OTHER, attested=False):
        reader = threading.Thread(target=lambda: seen.append(desktop_agent.call_attested(OTHER)))
        reader.start()
        reader.join(timeout=10)
    assert not reader.is_alive()
    assert seen == [True]


# ── the idle-time read ──


@pytest.mark.usefixtures("fresh_darwin_libc_handles")
@pytest.mark.parametrize("hid, session", [(2.5, 90.0), (59000.0, 2.5)])
def test_the_idle_read_is_the_newer_of_this_mac_and_screen_sharing(
    fakes: _Fakes, hid: float, session: float
) -> None:
    fakes.cg.idle_seconds[CG_EVENT_KEY_DOWN] = hid
    fakes.cg.session_idle_seconds[CG_EVENT_KEY_DOWN] = session
    assert macos_ffi.seconds_since_input(CG_EVENT_KEY_DOWN) == 2.5


@pytest.mark.usefixtures("fresh_darwin_libc_handles")
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -0.5])
@pytest.mark.parametrize("table", ["idle_seconds", "session_idle_seconds"])
def test_an_idle_read_that_is_not_a_time_raises(fakes: _Fakes, table: str, bad: float) -> None:
    fakes.cg.idle_seconds[CG_EVENT_KEY_DOWN] = 2.5
    fakes.cg.session_idle_seconds[CG_EVENT_KEY_DOWN] = 2.5
    getattr(fakes.cg, table)[CG_EVENT_KEY_DOWN] = bad
    with pytest.raises(ComputerUseError):
        macos_ffi.seconds_since_input(CG_EVENT_KEY_DOWN)


@pytest.mark.usefixtures("fresh_darwin_libc_handles")
def test_the_press_count_has_every_key_and_button_of_the_session_and_no_scroll(
    fakes: _Fakes,
) -> None:
    counts = fakes.cg.event_counts
    shift = hold_mod.CG_EVENT_FLAGS_CHANGED
    for bit, event_type in enumerate((*hold_mod.PRESS_EVENT_TYPES, shift)):
        counts[(0, event_type)] = 1 << bit
        counts[(1, event_type)] = 1_000  # At this Mac alone: Screen Sharing is not in it.
    counts[(0, CG_EVENT_SCROLL_WHEEL)] = 1_000
    assert hold_mod.presses_so_far() == 0b11111


def test_a_press_count_that_can_not_be_read_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_event_type: int) -> int:
        raise ComputerUseError("no frameworks")

    monkeypatch.setattr(macos_ffi, "inputs_so_far", broken)
    assert hold_mod.presses_so_far() is None


def test_a_hold_on_given_idle_times_counts_no_press_of_this_computer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(macos_ffi, "inputs_so_far", lambda *_which: 5)
    assert Hold(idle_reader=Idle()).count_presses() == ()
    assert set(Hold().count_presses()) == {5}


@pytest.mark.usefixtures("fresh_darwin_libc_handles")
def test_the_presses_are_counted_in_both_tables(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    hid, session = macos_ffi.INPUT_SOURCE_STATES
    fakes.cg.event_counts = {(hid, CG_EVENT_KEY_DOWN): 4, (session, CG_EVENT_LEFT_MOUSE_UP): 9}
    counts = hold_mod.count_presses()
    kinds = len(COUNTED_EVENT_TYPES)
    assert len(counts) == 2 * kinds
    assert counts[COUNTED_EVENT_TYPES.index(CG_EVENT_KEY_DOWN)] == 4
    assert counts[kinds + COUNTED_EVENT_TYPES.index(CG_EVENT_LEFT_MOUSE_UP)] == 9
    assert sum(counts) == 13

    def broken(_kind: int, _table: int) -> int:
        raise RuntimeError("no such call")

    monkeypatch.setattr(macos_ffi, "inputs_so_far", broken)
    assert hold_mod.count_presses() == ()


def test_the_panel_reads_a_refusal_by_the_lead_the_tools_write() -> None:
    """The desktop agent panel marks a step not done when its answer starts with
    the Computer Use error lead, which it reads from
    ``website/src/lib/backendPhrases.json`` (backend prose the UI matches). A
    changed lead must fail here, not leave a refused step checked."""
    phrases = json.loads(
        (Path(__file__).resolve().parents[1] / "website/src/lib/backendPhrases.json").read_text(
            encoding="utf-8"
        )
    )
    assert phrases["computerUseErrorPrefix"] == ERROR_PREFIX


def test_the_waiting_tip_tells_the_seconds_that_a_call_waits() -> None:
    """In every language, and without the word of the Stop or the Pause button, since the red Stop
    is right beside it."""
    locales = Path(__file__).resolve().parents[1] / "website/src/i18n/locales"
    for path in sorted(locales.glob("*.json")):
        if path.stem == "en.manual":
            continue
        panel = json.loads(path.read_text(encoding="utf-8"))["desktopAgent"]["panel"]
        tip = panel["status_waiting_hint"]
        assert "".join(filter(str.isdigit, tip)) == f"{HANDS_QUIET_SECS:g}", path.stem
        for button in ("stop", "pause"):
            assert panel[button].casefold() not in tip.casefold(), path.stem
