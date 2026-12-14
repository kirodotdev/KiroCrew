"""push_slots_update paces a long slot list by bytes, not by the fixed floor.

Every slots broadcast re-sends the whole list, so a fixed 200 ms window lets a
busy fleet of 100 agents push five ~150 KB frames a second to every socket.
The window after each broadcast is stretched to ``frame bytes / budget``.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.state import (
    _SLOTS_BROADCAST_BYTES_PER_S,
    _SLOTS_BROADCAST_INTERVAL_S,
    _SLOTS_BROADCAST_MAX_INTERVAL_S,
    DashboardState,
    _ChatSlot,
    _slots_broadcast_interval_for,
)


@pytest.fixture
def loop():
    new_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(new_loop)
    yield new_loop
    new_loop.close()
    asyncio.set_event_loop(None)


@pytest.fixture
def state(monkeypatch, tmp_path, loop):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    s = DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
    )
    s.is_yolo_active = lambda: False
    s._serving_loop = loop
    # The pass itself takes no time here, so only the bytes pace the window; the
    # loop-share term has tests of its own below.
    monkeypatch.setattr("kiro_crew.dashboard.state_parts.slots_push._pass_clock", lambda: 0.0)
    return s


def _fill(state: DashboardState, n: int) -> None:
    for i in range(n):
        key = f"chat-{i}-1790000000"
        state._slots[key] = _ChatSlot(key, title=f"Load agent {i} working on its task")


class TestIntervalFor:
    def test_small_frame_stays_on_the_floor(self):
        assert _slots_broadcast_interval_for(0) == _SLOTS_BROADCAST_INTERVAL_S
        assert _slots_broadcast_interval_for(40_000) == _SLOTS_BROADCAST_INTERVAL_S

    def test_large_frame_stretches_to_the_byte_budget(self):
        frame = 150_000
        assert _slots_broadcast_interval_for(frame) == pytest.approx(
            frame / _SLOTS_BROADCAST_BYTES_PER_S
        )
        assert _slots_broadcast_interval_for(frame) > _SLOTS_BROADCAST_INTERVAL_S

    def test_ceiling_bounds_staleness(self):
        assert _slots_broadcast_interval_for(50_000_000) == _SLOTS_BROADCAST_MAX_INTERVAL_S


class _FakeClock:
    """Stands in for ``_slots_broadcast_clock``; moves only when a test says so."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


# Time the fake clock spends building the leading frame. The trailing window is
# measured from the leading-edge stamp, so the armed delay is the window minus this.
_BUILD_S = 0.05


@pytest.fixture
def clock(monkeypatch):
    fake = _FakeClock()
    monkeypatch.setattr("kiro_crew.dashboard.state._slots_broadcast_clock", fake)
    return fake


class TestWindowFollowsFrameSize:
    def test_long_list_arms_a_stretched_trailing_window(self, state, loop, monkeypatch, clock):
        _fill(state, 100)
        sizes: list[int] = []

        def broadcast(note):
            sizes.append(len(note["slots"]))
            clock.now += _BUILD_S

        state._broadcast = broadcast
        delays: list[float] = []

        def capture(delay, callback, *args, **kwargs):
            delays.append(delay)
            return MagicMock()

        async def _run():
            monkeypatch.setattr(loop, "call_later", capture)
            state.push_slots_update()  # leading edge, measures the frame
            state.push_slots_update()  # absorbed, arms the trailing flush

        loop.run_until_complete(_run())
        assert len(sizes) == 1
        assert sizes[0] > 100_000
        assert len(delays) == 1
        window = sizes[0] / _SLOTS_BROADCAST_BYTES_PER_S
        assert _slots_broadcast_interval_for(sizes[0]) == pytest.approx(window)
        # The deadline is the stretched window minus the leading frame's build time.
        assert delays[0] == pytest.approx(window - _BUILD_S)
        assert delays[0] > 2 * _SLOTS_BROADCAST_INTERVAL_S

    def test_short_list_keeps_the_200ms_window(self, state, loop, monkeypatch, clock):
        _fill(state, 5)

        def broadcast(note):
            clock.now += _BUILD_S

        state._broadcast = broadcast
        delays: list[float] = []

        def capture(delay, callback, *args, **kwargs):
            delays.append(delay)
            return MagicMock()

        async def _run():
            monkeypatch.setattr(loop, "call_later", capture)
            state.push_slots_update()
            state.push_slots_update()

        loop.run_until_complete(_run())
        assert delays == [pytest.approx(_SLOTS_BROADCAST_INTERVAL_S - _BUILD_S)]

    def test_sustained_burst_over_100_slots_sends_fewer_frames(self, state, loop):
        """2 s of pushes every 50 ms: the fixed window sent ~11 full lists."""
        _fill(state, 100)
        frames: list[int] = []
        state._broadcast = lambda note: frames.append(len(note["slots"]))

        async def _run():
            end = time.monotonic() + 2.0
            while time.monotonic() < end:
                state.push_slots_update()
                await asyncio.sleep(0.05)  # flake-ok: stimulus pacing; the 50 ms burst is measured
            await asyncio.sleep(_SLOTS_BROADCAST_MAX_INTERVAL_S + 0.1)

        loop.run_until_complete(_run())
        per_second = sum(frames) / 2.0
        assert len(frames) <= 6, f"{len(frames)} full lists in a 2 s burst"
        # Leading frame plus the paced ones; well under the old ~5 frames/s.
        assert per_second < 2.5 * _SLOTS_BROADCAST_BYTES_PER_S

    # Build times that all fit inside the ~0.57 s window a 100-slot frame stretches
    # to. The fake clock makes build time an input: on real time, a loaded runner
    # can take longer than the window to build the leading frame, and then the
    # burst's next push is a second leading edge.
    @pytest.mark.parametrize("build_s", [0.0, _BUILD_S, 0.5])
    def test_trailing_frame_after_stretch_carries_latest_state(
        self, state, loop, monkeypatch, clock, build_s
    ):
        _fill(state, 100)
        payloads: list[dict] = []

        def broadcast(note):
            payloads.append(note)
            clock.now += build_s

        state._broadcast = broadcast
        probe = state._slots["chat-0-1790000000"]
        timers: list[tuple[float, object]] = []

        def capture(delay, callback, *args, **kwargs):
            timers.append((delay, callback))
            return MagicMock()

        async def _run():
            monkeypatch.setattr(loop, "call_later", capture)
            state.push_slots_update()
            probe.title = "changed during the window"
            for _ in range(10):
                state.push_slots_update()

        loop.run_until_complete(_run())
        assert len(payloads) == 1, "every push after the leading edge is absorbed"
        assert len(timers) == 1, "the burst arms exactly one trailing flush"
        delay, flush = timers[0]
        assert delay > 0
        clock.now += delay
        flush()
        assert len(payloads) == 2, "a burst is one leading plus one trailing frame"
        assert any(s["title"] == "changed during the window" for s in payloads[1]["_slots_list"])

    def test_build_slower_than_the_window_makes_the_next_push_a_leading_edge(
        self, state, loop, monkeypatch, clock
    ):
        """The window runs from the leading stamp, not from the end of the build."""
        _fill(state, 100)
        payloads: list[dict] = []

        def broadcast(note):
            payloads.append(note)
            clock.now += _SLOTS_BROADCAST_MAX_INTERVAL_S

        state._broadcast = broadcast
        timers: list[float] = []

        def capture(delay, callback, *args, **kwargs):
            timers.append(delay)
            return MagicMock()

        async def _run():
            monkeypatch.setattr(loop, "call_later", capture)
            state.push_slots_update()
            state.push_slots_update()

        loop.run_until_complete(_run())
        assert len(payloads) == 2
        assert timers == []


class TestOrderingPathsBypassTheStretch:
    def test_deferred_create_flush_still_publishes_immediately(self, state, loop):
        """The create path's deferred flush must not wait out a stretched window."""
        _fill(state, 100)
        frames: list[dict] = []
        state._broadcast = lambda note: frames.append(note)
        state._slots_broadcast_interval = _SLOTS_BROADCAST_MAX_INTERVAL_S
        state._slots_broadcast_last = time.monotonic()

        async def _run():
            state._deferred_slots_flush("create slot 'x'", 1)

        loop.run_until_complete(_run())
        assert len(frames) == 1

    def test_idle_after_a_stretched_window_is_a_leading_edge(self, state, loop):
        _fill(state, 100)
        frames: list[dict] = []
        state._broadcast = lambda note: frames.append(note)
        state._slots_broadcast_interval = 0.3
        state._slots_broadcast_last = time.monotonic() - 0.31

        async def _run():
            state.push_slots_update()

        loop.run_until_complete(_run())
        assert len(frames) == 1

    def test_partially_constructed_state_keeps_the_floor(self):
        s = DashboardState.__new__(DashboardState)
        assert s._slots_broadcast_interval == _SLOTS_BROADCAST_INTERVAL_S


def test_with_the_fabric_off_a_slow_pass_does_not_stretch_the_window(state, monkeypatch):
    """Main sizes the window from the bytes only; the pass-time share is the fabric's."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard.state_parts import slots_push

    _fill(state, 3)
    clock = iter([100.0, 101.0])
    monkeypatch.setattr(slots_push, "_pass_clock", lambda: next(clock))
    state._do_slots_broadcast()
    assert state._slots_broadcast_interval == _SLOTS_BROADCAST_INTERVAL_S


@pytest.mark.usefixtures("runtime_fabric_on")
class TestLoopShare:
    """1000 workers: every pass rebuilds every row on the gateway loop (about
    250 ms at 1000 rows, 800 ms at 4000), and the byte window stops at 2 s, so the
    list took a quarter to two fifths of the loop while workers reported and a
    conductor's own ledger calls timed out. The window also keeps each pass to
    ``_SLOTS_BROADCAST_LOOP_SHARE`` of the loop."""

    def test_a_slow_pass_stretches_the_window_past_the_byte_ceiling(self):
        from kiro_crew.dashboard.state_parts.slots_push_fabric import (
            _SLOTS_BROADCAST_LOOP_SHARE,
            slots_broadcast_interval_for,
        )

        window = slots_broadcast_interval_for(4_000_000, 0.8)
        assert window == pytest.approx(0.8 / _SLOTS_BROADCAST_LOOP_SHARE)
        assert window > _SLOTS_BROADCAST_MAX_INTERVAL_S

    def test_a_quick_pass_keeps_todays_window(self):
        from kiro_crew.dashboard.state_parts.slots_push_fabric import (
            slots_broadcast_interval_for,
        )

        assert slots_broadcast_interval_for(40_000, 0.002) == _SLOTS_BROADCAST_INTERVAL_S
        assert slots_broadcast_interval_for(10**8, 0.01) == _SLOTS_BROADCAST_MAX_INTERVAL_S

    def test_the_broadcast_feeds_its_own_pass_time(self, state, monkeypatch):
        from kiro_crew.dashboard.state_parts import slots_push

        _fill(state, 3)
        clock = iter([100.0, 101.0])
        monkeypatch.setattr(slots_push, "_pass_clock", lambda: next(clock))
        state._do_slots_broadcast()
        assert state._slots_broadcast_interval >= 1.0 / 0.1 - 1e-9
