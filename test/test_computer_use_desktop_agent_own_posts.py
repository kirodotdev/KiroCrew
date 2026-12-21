"""Only the HID events the gateway posted are its own (``hid_witness``, ``Hold.own_input``).

A ``global`` click or drag tells the hold each event just before and just after it
posts it, and nothing else the call does claims anything: the person's click while
the call checks its target, between two of its events, while it refreshes the window
after posting, or after it ended, is the person's, and pauses a desktop run. The hold
is driven with an injected clock, idle reader and frontmost probe; the posting seam
runs over the shared fake frameworks.
"""

from __future__ import annotations

from typing import Any

import pytest
from computer_use_snapshot_macos_helpers import fakes_fixture  # noqa: F401 -- requested by name
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import hid_witness, macos_ffi
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent.hold import (
    CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_LEFT_MOUSE_DRAGGED,
    PANEL_INPUT_SETTLE_SECS,
    REASON_TAKEOVER,
    REFUSAL_PERSON_ACTIVE,
    RUN_PAUSED,
    RUN_RUNNING,
    Hold,
)

DESK = "dashboard:chat-1-100"
NO_INPUT = 3600.0
#: ``kCGEventLeftMouseUp``: posted by a click, read by nothing.
CG_EVENT_LEFT_MOUSE_UP = 2


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Idle:
    """Seconds since each event type, as the HID system state answers."""

    def __init__(self) -> None:
        self.by_type: dict[int, float] = {}

    def __call__(self, event_type: int) -> float:
        return self.by_type.get(event_type, NO_INPUT)


@pytest.fixture
def parts() -> tuple[Clock, Idle]:
    return Clock(), Idle()


@pytest.fixture
def held(parts, monkeypatch: pytest.MonkeyPatch) -> Hold:
    clock, idle = parts
    fresh = Hold(idle_reader=idle, frontmost=lambda _pid: True, clock=clock)
    monkeypatch.setattr(fresh, "_start_poller_locked", lambda: None)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    yield fresh
    fresh.reset()


def _later(clock: Clock, idle: Idle, secs: float) -> None:
    clock.now += secs
    for event_type, value in list(idle.by_type.items()):
        idle.by_type[event_type] = value + secs


def _person(idle: Idle, event_type: int = CG_EVENT_LEFT_MOUSE_DOWN) -> None:
    """The person makes an event now."""
    idle.by_type[event_type] = 0.0


def _post(clock: Clock, idle: Idle, *event_types: int, between: float = 0.0) -> None:
    """A global gesture posts *event_types*, *between* seconds apart; each shows in
    the idle time the moment it is posted."""

    def sender(event_type: int):
        def send() -> None:
            idle.by_type[event_type] = 0.0

        return send

    with hid_witness.gesture() as hid:
        for index, event_type in enumerate(event_types):
            if index:
                _later(clock, idle, between)
            hid.post(event_type, sender(event_type))


def _decides_takeover(held: Hold, clock: Clock, idle: Idle) -> bool:
    """A poll notices the newest input and one the settle time later decides it."""
    held.poll_once()
    _later(clock, idle, PANEL_INPUT_SETTLE_SECS)
    held.poll_once()
    run = held.snapshot()
    return (run.state, run.reason) == (RUN_PAUSED, REASON_TAKEOVER)


def _running(held: Hold, clock: Clock) -> None:
    held.start_run(DESK)
    held.note_target("Calculator", 501)
    clock.now += 2


def test_a_persons_click_during_the_refresh_after_a_global_click_pauses_the_run(
    held: Hold, parts
) -> None:
    clock, idle = parts
    _running(held, clock)
    with held.own_input():
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_LEFT_MOUSE_UP, between=0.05)
        # The call reads the window again after posting; the person clicks meanwhile.
        _later(clock, idle, 0.3)
        _person(idle)
        assert _decides_takeover(held, clock, idle) is True


def test_a_persons_click_after_the_call_ended_is_not_ignored(held: Hold, parts) -> None:
    clock, idle = parts
    _running(held, clock)
    with held.own_input():
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_LEFT_MOUSE_UP)
    _later(clock, idle, 0.1)
    _person(idle)
    assert _decides_takeover(held, clock, idle) is True


def test_a_click_made_inside_the_call_still_pauses_once_the_call_has_ended(
    held: Hold, parts
) -> None:
    clock, idle = parts
    _running(held, clock)
    with held.own_input():
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN)
        _later(clock, idle, 0.4)
        _person(idle)
    # Read only after the call ended, however much later: still the person's.
    _later(clock, idle, 2)
    assert _decides_takeover(held, clock, idle) is True


def test_the_gateways_own_posted_click_does_not_pause_the_run(held: Hold, parts) -> None:
    clock, idle = parts
    _running(held, clock)
    with held.own_input():
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_LEFT_MOUSE_UP, between=0.05)
        _later(clock, idle, 0.3)
    _later(clock, idle, 3)
    assert _decides_takeover(held, clock, idle) is False
    assert held.snapshot().state == RUN_RUNNING


def test_a_persons_click_the_post_hides_from_the_idle_time_still_pauses(held: Hold, parts) -> None:
    clock, idle = parts
    _running(held, clock)
    with held.own_input():
        # The person clicks while the call checks its target, before anything posts;
        # the gateway's own button down then becomes the newest one the idle time names.
        _later(clock, idle, 0.2)
        _person(idle)
        _later(clock, idle, 0.1)
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN)
    assert _decides_takeover(held, clock, idle) is True


def test_a_persons_button_down_in_the_middle_of_a_global_drag_pauses_the_run(
    held: Hold, parts
) -> None:
    clock, idle = parts
    _running(held, clock)
    with held.own_input():
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_LEFT_MOUSE_DRAGGED, between=0.02)
        _later(clock, idle, 0.15)
        _person(idle)
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DRAGGED, CG_EVENT_LEFT_MOUSE_UP, between=0.02)
    assert _decides_takeover(held, clock, idle) is True


def test_a_persons_click_during_the_refresh_trips_the_pointer_rule_after_the_call(
    held: Hold, parts
) -> None:
    clock, idle = parts
    with held.own_input():
        _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN)
        _later(clock, idle, 0.3)
        _person(idle)
    _later(clock, idle, 0.2)
    assert held.pointer_refusal() == REFUSAL_PERSON_ACTIVE


def test_an_own_call_that_posts_nothing_claims_nothing(held: Hold, parts) -> None:
    clock, idle = parts
    _running(held, clock)
    with held.own_input():
        _later(clock, idle, 0.1)
        _person(idle)
    assert _decides_takeover(held, clock, idle) is True


def test_a_post_outside_an_own_call_is_told_to_no_one(held: Hold, parts) -> None:
    clock, idle = parts
    _running(held, clock)
    _post(clock, idle, CG_EVENT_LEFT_MOUSE_DOWN)
    assert held._own_posts == ()
    # Unclaimed, it reads as the person's, which pauses: the safe side.
    assert _decides_takeover(held, clock, idle) is True


# ── the posting seam ──


class _Told:
    """A witness that records what it is told, and what the fake tap had seen by then."""

    def __init__(self, fakes: _Fakes) -> None:
        self.fakes = fakes
        self.heard: list[tuple[str, int, int]] = []

    def _posts(self) -> int:
        return len(self.fakes.calls_named(self.fakes.cg, "CGEventPost"))

    def before_post(self, event_type: int) -> None:
        self.heard.append(("before", event_type, self._posts()))

    def posted(self, event_type: int) -> None:
        self.heard.append(("posted", event_type, self._posts()))


def _mouse_types(fakes: _Fakes) -> list[int]:
    return [args[1] for args in fakes.calls_named(fakes.cg, "CGEventCreateMouseEvent")]


def test_a_global_click_tells_the_witness_each_event_around_its_post(fakes: _Fakes) -> None:
    told = _Told(fakes)
    with hid_witness.witnessing(told):
        macos_ffi.post_mouse_global(10.0, 20.0, count=2)
    types = _mouse_types(fakes)
    assert len(types) == 4
    expected: list[tuple[str, int, int]] = []
    for index, event_type in enumerate(types):
        expected += [("before", event_type, index), ("posted", event_type, index + 1)]
    assert told.heard == expected


def test_a_global_drag_tells_the_witness_each_event_around_its_post(fakes: _Fakes) -> None:
    told = _Told(fakes)
    with hid_witness.witnessing(told):
        macos_ffi.post_mouse_drag_global((0.0, 0.0), (30.0, 30.0))
    types = _mouse_types(fakes)
    assert [kind for kind, _type, _n in told.heard] == ["before", "posted"] * len(types)
    assert [event_type for _kind, event_type, _n in told.heard[::2]] == types


def test_an_app_scoped_click_tells_the_witness_nothing(fakes: _Fakes) -> None:
    told = _Told(fakes)
    with hid_witness.witnessing(told):
        macos_ffi.post_mouse_click(942, 10.0, 20.0)
    assert told.heard == []


def test_a_witness_that_raises_never_stops_the_gesture(fakes: _Fakes) -> None:
    class Broken:
        def before_post(self, _event_type: int) -> None:
            raise RuntimeError("no")

        def posted(self, _event_type: int) -> None:
            raise RuntimeError("no")

    with hid_witness.witnessing(Broken()):
        macos_ffi.post_mouse_global(10.0, 20.0)
    assert len(fakes.calls_named(fakes.cg, "CGEventPost")) == 2


def test_the_hold_hears_a_real_global_click_through_the_seam(
    fakes: _Fakes, held: Hold, parts
) -> None:
    clock, idle = parts
    _running(held, clock)
    posted: list[Any] = []
    original = fakes.cg.CGEventPost._fn

    def tap(*args: Any) -> Any:
        # The HID system takes the event in: a button down is the newest one now.
        posted.append(args)
        idle.by_type[CG_EVENT_LEFT_MOUSE_DOWN] = 0.0
        return original(*args)

    fakes.cg.CGEventPost._fn = tap
    with held.own_input():
        macos_ffi.post_mouse_global(10.0, 20.0)
    assert posted and held._own_posts
    _later(clock, idle, 1)
    assert _decides_takeover(held, clock, idle) is False


def test_an_event_whose_send_raised_is_never_told_as_posted(fakes: _Fakes) -> None:
    told = _Told(fakes)

    def refused() -> None:
        raise TypeError("the argument check ran before the call")

    with pytest.raises(TypeError):
        hid_witness.Gesture(told).post(CG_EVENT_LEFT_MOUSE_DOWN, refused)
    assert told.heard == [("before", CG_EVENT_LEFT_MOUSE_DOWN, 0)]
