"""The live stream's rules (``computer_use/live_source.py``), on a fake clock and a recording sink.

Every start and stop condition, the pause reasons, the duty cap, the frame-rate ceiling
(across streams too), the idle step-down, the early tick at a dispatch's end within both,
the skip while a dispatch runs, one frame in flight, the late-ack step-down, the
unchanged-frame skip and the panel that arrives to it, the slow call that stalls a stream
until a model capture returns an image, and ``busy`` for a second session. Nothing here starts a thread or sleeps: the clock is a value the test
moves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from kiro_crew.computer_use import live_source as ls
from kiro_crew.computer_use.types import AppRef, ElementRec, Snapshot, SnapshotRequest
from kiro_crew.testing.ids import UNALLOCATABLE_PID

JPEG_A = b"\xff\xd8\xff" + b"a" * 32
JPEG_B = b"\xff\xd8\xff" + b"b" * 32
JPEG_C = b"\xff\xd8\xff" + b"c" * 32


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class Sink:
    frames: list[ls.OutFrame] = field(default_factory=list)
    states: list[tuple[str, str, str, str]] = field(default_factory=list)
    audits: list[tuple[str, dict]] = field(default_factory=list)

    def frame(self, out: ls.OutFrame) -> None:
        self.frames.append(out)

    def state(self, session_key: str, stream: str, state: str, reason: str) -> None:
        self.states.append((session_key, stream, state, reason))

    def audit(self, event: str, record: dict) -> None:
        self.audits.append((event, dict(record)))

    def last_state(self, session_key: str) -> tuple[str, str]:
        mine = [(state, reason) for key, _s, state, reason in self.states if key == session_key]
        return mine[-1] if mine else ("", "")


@dataclass
class Facts:
    computer_use_enabled: bool = True
    live_enabled: bool = True
    max_fps: int = 5
    consent_ready: bool = True
    backend_streams: bool = True

    def __call__(self) -> ls.LiveFacts:
        return ls.LiveFacts(
            computer_use_enabled=self.computer_use_enabled,
            live_enabled=self.live_enabled,
            max_fps=self.max_fps,
            consent_ready=self.consent_ready,
            backend_streams=self.backend_streams,
        )


APP = AppRef(name="TextEdit", pid=UNALLOCATABLE_PID, bundle_id="com.apple.TextEdit", window_id=7)
BUDGET = SnapshotRequest(max_nodes=4000, max_depth=20, text_limit=100, want_image=False)


class Harness:
    def __init__(self) -> None:
        self.clock = Clock()
        self.sink = Sink()
        self.facts = Facts()
        self.registry = ls.DrivingRegistry(clock=self.clock)
        ids = iter(f"s{n}" for n in range(1, 100))
        self.source = ls.LiveSource(
            sink=self.sink,
            facts=self.facts,
            registry=self.registry,
            clock=self.clock,
            new_stream_id=lambda: next(ids),
        )

    def drive(self, session_key: str = "chat-1", *, app: AppRef = APP) -> None:
        """One finished dispatch that walked *app*."""
        self.registry.dispatch_started(session_key)
        self.registry.target_published(session_key, app, BUDGET, had_image=True)
        self.registry.dispatch_ended(session_key)

    def watch(self, session_key: str = "chat-1") -> None:
        self.source.set_visible(session_key, True)

    def tick(self) -> ls.Tick:
        step = self.source.step()
        assert isinstance(step, ls.Tick), step
        return step

    def frame(self, tick: ls.Tick, jpeg: bytes = JPEG_A, *, elapsed: float = 0.05, fp="f1"):
        self.source.tick_done(
            tick, ls.LiveFrame(jpeg=jpeg, width=640, height=400, fingerprint=fp), elapsed
        )

    def acked(self) -> None:
        out = self.sink.frames[-1]
        assert self.source.ack(out.session_key, out.stream, out.seq)


@pytest.fixture
def h() -> Harness:
    return Harness()


def _wait(step: object) -> float:
    assert isinstance(step, ls.Wait), step
    return step.seconds


class TestDrivingRegistry:
    def test_a_session_drives_while_a_dispatch_runs_and_for_ten_seconds_after(self, h):
        h.registry.dispatch_started("chat-1")
        h.registry.target_published("chat-1", APP, BUDGET, had_image=False)
        h.clock.advance(60)
        assert h.registry.view("chat-1").driving(h.clock.now)
        h.registry.dispatch_ended("chat-1")
        h.clock.advance(ls.LIVE_IDLE_STOP_SECS - 0.01)
        assert h.registry.view("chat-1").driving(h.clock.now)
        h.clock.advance(0.02)
        assert not h.registry.view("chat-1").driving(h.clock.now)

    def test_the_end_of_the_turn_stops_driving_and_a_new_dispatch_reopens_it(self, h):
        h.drive()
        h.registry.turn_ended("chat-1")
        assert not h.registry.view("chat-1").driving(h.clock.now)
        h.registry.dispatch_started("chat-1")
        assert h.registry.view("chat-1").driving(h.clock.now)

    def test_no_target_means_not_driving(self, h):
        h.registry.dispatch_started("chat-1")
        assert not h.registry.view("chat-1").driving(h.clock.now)

    def test_an_empty_session_key_is_never_recorded(self, h):
        h.registry.dispatch_started("")
        h.registry.target_published("", APP, BUDGET, had_image=True)
        assert h.registry.view("") is None
        assert not h.registry.any_model_image()

    def test_model_images_are_remembered_per_window(self, h):
        assert not h.registry.any_model_image()
        h.registry.target_published("chat-1", APP, BUDGET, had_image=False)
        assert not h.registry.any_model_image()
        h.clock.advance(1)
        h.registry.target_published("chat-1", APP, BUDGET, had_image=True)
        assert h.registry.any_model_image()
        assert h.registry.model_image_since(APP.window_key, h.clock.now - 0.5)
        assert not h.registry.model_image_since(APP.window_key, h.clock.now)

    def test_the_oldest_idle_session_goes_first_at_the_cap(self, h):
        for n in range(ls.MAX_TRACKED_SESSIONS):
            h.registry.dispatch_started(f"k{n}")
            h.clock.advance(1)
            h.registry.dispatch_ended(f"k{n}")
        h.registry.dispatch_started("busy-0")
        assert h.registry.view("k0") is None
        assert h.registry.view(f"k{ls.MAX_TRACKED_SESSIONS - 1}") is not None
        assert h.registry.view("busy-0") is not None

    def test_a_failing_listener_does_not_stop_the_record(self, h):
        def boom() -> None:
            raise RuntimeError("listener")

        h.registry.add_listener(boom)
        h.drive()
        assert h.registry.view("chat-1").target == APP

    def test_a_folded_key_meets_the_panels_key_and_keeps_the_dispatchs_own(self, h):
        h.registry.set_key_fold(lambda key: key.removeprefix("dashboard:"))
        h.registry.dispatch_started("dashboard:chat-1", agent="a", scope_app="x")
        h.registry.target_published("dashboard:chat-1", APP, BUDGET, had_image=False)
        view = h.registry.view("chat-1")
        assert view is not None and view.in_flight == 1
        assert (view.session_key, view.scope_key) == ("chat-1", "dashboard:chat-1")
        h.registry.dispatch_ended("chat-1")
        h.registry.turn_ended("dashboard:chat-1")
        view = h.registry.view("dashboard:chat-1")
        assert (view.in_flight, view.turn_open) == (0, False)

    @pytest.mark.parametrize("fold", [lambda key: "", lambda key: None, lambda key: 1 / 0])
    def test_a_fold_that_answers_nothing_keeps_the_key_as_named(self, h, fold):
        h.registry.set_key_fold(fold)
        h.registry.dispatch_started("dashboard:chat-1")
        assert h.registry.view("dashboard:chat-1").in_flight == 1


class TestStartAndStop:
    def test_nothing_runs_while_nobody_watches(self, h):
        h.drive()
        assert _wait(h.source.step()) == ls.LIVE_RECHECK_SECS
        assert h.sink.states == [] and h.sink.audits == []

    def test_nothing_runs_while_nobody_drives(self, h):
        h.watch()
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.states == []

    def test_a_watched_driving_session_starts_a_stream_at_the_first_rung(self, h):
        h.drive()
        h.watch()
        tick = h.tick()
        assert (tick.session_key, tick.stream, tick.app) == ("chat-1", "s1", APP)
        assert tick.request.want_image is True
        assert (tick.request.image_max_px, tick.request.image_quality) == (1280, 55)
        # The walk keeps the session's own budget.
        assert (tick.request.max_nodes, tick.request.max_depth) == (4000, 20)
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        assert h.sink.audits == [("start", {"stream": "s1"})]

    @pytest.mark.parametrize(
        ("fact", "value", "reason"),
        [
            ("computer_use_enabled", False, ls.REASON_DISABLED),
            ("live_enabled", False, ls.REASON_LIVE_OFF),
            ("consent_ready", False, ls.REASON_CONSENT_PENDING),
            ("backend_streams", False, ls.REASON_UNSUPPORTED),
        ],
    )
    def test_a_failing_fact_keeps_a_stream_from_starting(self, h, fact, value, reason):
        setattr(h.facts, fact, value)
        h.drive()
        h.watch()
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, reason)
        assert h.sink.audits == []

    @pytest.mark.parametrize(
        ("fact", "value", "reason"),
        [
            ("computer_use_enabled", False, ls.REASON_DISABLED),
            ("live_enabled", False, ls.REASON_LIVE_OFF),
            ("consent_ready", False, ls.REASON_CONSENT_PENDING),
            ("backend_streams", False, ls.REASON_UNSUPPORTED),
        ],
    )
    def test_a_failing_fact_ends_a_running_stream(self, h, fact, value, reason):
        h.drive()
        h.watch()
        h.frame(h.tick())
        setattr(h.facts, fact, value)
        h.clock.advance(ls.LIVE_RECHECK_SECS)
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, reason)
        assert h.sink.audits[-1][0] == "stop"
        assert h.sink.audits[-1][1]["reason"] == reason

    def test_every_step_asks_the_reader_so_one_cache_bounds_how_old_a_fact_is(self, h):
        calls = []
        h.source._facts_reader = lambda: calls.append(1) or h.facts()
        h.source.step()
        h.clock.advance(ls.LIVE_RECHECK_SECS / 2)
        h.source.step()
        assert len(calls) == 2

    def test_ten_seconds_after_the_last_dispatch_ends_the_stream_not_driving(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.acked()
        h.clock.advance(ls.LIVE_IDLE_STOP_SECS + 0.01)
        h.watch()
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_DRIVING)
        stop = h.sink.audits[-1]
        assert stop[0] == "stop"
        assert stop[1]["reason"] == ls.REASON_NOT_DRIVING
        assert stop[1]["frames"] == 1
        assert set(stop[1]) == {"stream", "frames", "duration_s", "reason"}

    def test_the_end_of_the_turn_ends_the_stream(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.registry.turn_ended("chat-1")
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_DRIVING)

    def test_closing_the_panel_ends_the_stream_at_once(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.source.set_visible("chat-1", False)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_WATCHED)
        assert h.sink.audits[-1][1]["reason"] == ls.REASON_NOT_WATCHED
        assert h.source.idle()

    def test_a_silent_panel_stops_being_watched_after_the_timeout(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.acked()
        # Keep it driving so only the heartbeat lapses.
        h.clock.advance(ls.LIVE_WATCH_TIMEOUT_SECS - 1)
        h.drive()
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        assert [event for event, _r in h.sink.audits] == ["start"]
        h.clock.advance(2)
        h.drive()
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_WATCHED)

    def test_a_heartbeat_keeps_the_panel_watched(self, h):
        h.watch()
        for _ in range(4):
            h.clock.advance(ls.LIVE_HEARTBEAT_SECS)
            h.watch()
        assert not h.source.idle()

    def test_a_second_session_is_told_busy(self, h):
        h.drive("chat-1")
        h.watch("chat-1")
        h.drive("chat-2")
        h.watch("chat-2")
        tick = h.tick()
        assert tick.session_key == "chat-1"
        assert h.sink.last_state("chat-2") == (ls.STATE_ENDED, ls.REASON_BUSY)
        # Told once, not on every step.
        h.source.step()
        assert sum(1 for s in h.sink.states if s[0] == "chat-2") == 1

    def test_the_second_session_starts_once_the_first_stops(self, h):
        h.drive("chat-1")
        h.watch("chat-1")
        h.drive("chat-2")
        h.watch("chat-2")
        h.frame(h.tick())
        h.source.set_visible("chat-1", False)
        # Its first tick keeps the rate the last tick of the gateway set.
        assert _wait(h.source.step()) == pytest.approx(0.2)
        h.clock.advance(0.2)
        tick = h.tick()
        assert (tick.session_key, tick.stream) == ("chat-2", "s2")

    def test_a_tick_is_governed_by_the_key_the_dispatch_named(self, h):
        h.registry.set_key_fold(lambda key: key.removeprefix("dashboard:"))
        h.drive("dashboard:chat-1")
        h.watch("chat-1")
        tick = h.tick()
        assert (tick.session_key, tick.scope_key) == ("chat-1", "dashboard:chat-1")

    def test_idle_only_while_nobody_watches_and_nothing_streams(self, h):
        assert h.source.idle()
        h.watch()
        assert not h.source.idle()
        h.clock.advance(ls.LIVE_WATCH_TIMEOUT_SECS + 1)
        assert h.source.idle()
        h.drive()
        h.watch()
        h.tick()
        h.source.set_visible("chat-1", False)
        assert h.source.idle()

    def test_close_ends_the_running_stream(self, h):
        h.drive()
        h.watch()
        h.tick()
        h.source.close()
        assert h.sink.last_state("chat-1")[0] == ls.STATE_ENDED
        assert [event for event, _r in h.sink.audits] == ["start", "stop"]


class TestRate:
    def test_the_duty_cap_spaces_ticks_by_four_times_the_tick(self, h):
        h.drive()
        h.watch()
        tick = h.tick()
        h.frame(tick, elapsed=0.4)
        h.acked()
        # 0.4 s of walk and capture at a 0.25 duty: 1.6 s before the next tick, even
        # at a 5 fps ceiling.
        assert _wait(h.source.step()) == pytest.approx(ls.LIVE_RECHECK_SECS)
        h.clock.advance(1.0)
        assert _wait(h.source.step()) == pytest.approx(0.6)
        h.clock.advance(0.6)
        assert isinstance(h.source.step(), ls.Tick)

    def test_max_fps_bounds_a_cheap_window(self, h):
        h.facts.max_fps = 2
        h.drive()
        h.watch()
        h.frame(h.tick(), elapsed=0.01)
        h.acked()
        assert _wait(h.source.step()) == pytest.approx(0.5)
        h.clock.advance(0.5)
        assert isinstance(h.source.step(), ls.Tick)

    def test_an_unchanged_window_drops_to_the_idle_rate(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick(), JPEG_A, fp="same")
        h.acked()
        for _ in range(int(ls.LIVE_IDLE_STEP_DOWN_SECS / 0.2) + 1):
            h.clock.advance(0.2)
            step = h.source.step()
            if isinstance(step, ls.Tick):
                h.frame(step, JPEG_A, fp="same")
        h.clock.advance(0.2)
        # Idle: a whole second from the last tick, not a fifth.
        assert _wait(h.source.step()) > 0.2
        h.clock.advance(1.0)
        tick = h.tick()
        # A changed window returns to the full rate.
        h.frame(tick, JPEG_B, fp="changed")
        h.acked()
        assert _wait(h.source.step()) == pytest.approx(0.2)

    def test_the_end_of_a_dispatch_never_ticks_sooner_than_max_fps(self, h):
        """A 50 ms capture at 1 fps, and an action that ends 250 ms after it began."""
        h.facts.max_fps = 1
        h.drive()
        h.watch()
        h.frame(h.tick(), elapsed=0.05)
        h.acked()
        h.clock.advance(0.25)
        h.registry.dispatch_started("chat-1")
        h.registry.dispatch_ended("chat-1")
        assert h.source.woken.is_set()
        assert _wait(h.source.step()) == pytest.approx(0.75)
        h.clock.advance(0.75)
        assert isinstance(h.source.step(), ls.Tick)

    def test_the_end_of_a_dispatch_wakes_a_paused_stream_within_both_limits(self, h):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.held(ls.REASON_SECURE_FIELD), 0.01)
        h.clock.advance(0.05)
        h.registry.dispatch_started("chat-1")
        h.registry.dispatch_ended("chat-1")
        # Paused, it ticks once a second; the action brings the next tick to
        # 1 / max_fps after the last one began, and no sooner.
        assert _wait(h.source.step()) == pytest.approx(0.15)

    @pytest.mark.parametrize(("max_fps", "elapsed", "wait"), [(1, 0.05, 0.75), (5, 0.3, 0.95)])
    def test_a_new_stream_keeps_both_limits_from_the_last_tick(self, h, max_fps, elapsed, wait):
        h.facts.max_fps = max_fps
        h.drive()
        h.watch()
        h.frame(h.tick(), elapsed=elapsed)
        h.source.set_visible("chat-1", False)
        h.clock.advance(0.25)
        h.watch()
        assert _wait(h.source.step()) == pytest.approx(wait)
        h.clock.advance(wait)
        assert h.tick().stream == "s2"

    def test_a_tick_that_ends_after_its_stream_still_spaces_the_next(self, h):
        h.drive()
        h.watch()
        tick = h.tick()
        h.source.set_visible("chat-1", False)
        h.source.tick_done(tick, ls.LiveFrame(jpeg=JPEG_A, width=640, height=400), 0.4)
        h.watch()
        assert _wait(h.source.step()) == pytest.approx(ls.LIVE_RECHECK_SECS)
        h.clock.advance(1.0)
        assert _wait(h.source.step()) == pytest.approx(0.6)

    def test_the_early_tick_still_keeps_the_duty_cap(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick(), elapsed=0.25)
        h.acked()
        h.clock.advance(0.1)
        h.registry.dispatch_started("chat-1")
        h.registry.dispatch_ended("chat-1")
        assert _wait(h.source.step()) == pytest.approx(0.9)

    def test_a_tick_is_skipped_while_a_dispatch_runs(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.acked()
        h.registry.dispatch_started("chat-1")
        h.clock.advance(5)
        assert isinstance(h.source.step(), ls.Wait)
        assert len(h.sink.frames) == 1


class TestFlow:
    def test_one_frame_is_in_flight_until_the_card_acks_it(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.clock.advance(1.0)
        assert _wait(h.source.step()) == pytest.approx(ls.LIVE_ACK_TIMEOUT_SECS - 1.0)
        h.acked()
        assert isinstance(h.source.step(), ls.Tick)

    def test_no_ack_within_the_timeout_steps_the_picture_down(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.clock.advance(ls.LIVE_ACK_TIMEOUT_SECS)
        tick = h.tick()
        assert (tick.request.image_max_px, tick.request.image_quality) == (960, 45)

    def test_a_late_ack_steps_the_picture_down(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.clock.advance(ls.LIVE_ACK_TIMEOUT_SECS + 0.1)
        h.acked()
        tick = h.tick()
        assert tick.request.image_max_px == 960

    def test_the_picture_never_steps_below_the_last_rung(self, h):
        h.drive()
        h.watch()
        for n in range(len(ls.LIVE_RUNGS) + 2):
            h.frame(h.tick(), JPEG_A if n % 2 else JPEG_B)
            h.clock.advance(ls.LIVE_ACK_TIMEOUT_SECS)
            h.drive()
        assert h.tick().request.image_max_px == ls.LIVE_RUNGS[-1].max_px

    @pytest.mark.parametrize(
        ("session_key", "stream", "seq_delta"),
        [("chat-2", "s1", 0), ("chat-1", "other", 0), ("chat-1", "s1", 1)],
    )
    def test_an_ack_for_another_frame_is_ignored(self, h, session_key, stream, seq_delta):
        h.drive()
        h.watch()
        h.frame(h.tick())
        seq = h.sink.frames[-1].seq + seq_delta
        assert h.source.ack(session_key, stream, seq) is False
        assert isinstance(h.source.step(), ls.Wait)

    def test_an_unchanged_frame_is_not_sent(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick(), JPEG_A)
        h.acked()
        h.clock.advance(0.2)
        h.frame(h.tick(), JPEG_A)
        assert len(h.sink.frames) == 1
        h.clock.advance(0.2)
        h.frame(h.tick(), JPEG_C)
        assert [f.seq for f in h.sink.frames] == [1, 2]

    def test_the_frame_carries_the_stream_header_fields(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        out = h.sink.frames[-1]
        assert (out.session_key, out.stream, out.seq) == ("chat-1", "s1", 1)
        assert (out.width, out.height, out.app_name, out.jpeg) == (640, 400, "TextEdit", JPEG_A)


class TestPauseAndStall:
    @pytest.mark.parametrize("reason", sorted(ls.PAUSE_REASONS))
    def test_a_held_frame_pauses_the_stream_and_sends_nothing(self, h, reason):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.held(reason), 0.05)
        assert h.sink.frames == []
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, reason)
        assert [event for event, _r in h.sink.audits] == ["start"]

    def test_the_first_passing_frame_resumes_the_stream(self, h):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.held(ls.REASON_SECURE_FIELD), 0.05)
        h.clock.advance(1.0)
        h.frame(h.tick())
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        assert len(h.sink.frames) == 1

    def test_a_paused_stream_ticks_at_the_idle_rate(self, h):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.held(ls.REASON_SECURE_FIELD), 0.01)
        h.clock.advance(0.2)
        assert isinstance(h.source.step(), ls.Wait)
        h.clock.advance(0.8)
        assert isinstance(h.source.step(), ls.Tick)

    def test_a_reason_outside_the_closed_set_is_never_sent(self, h):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.LiveFrame(reason="<b>title</b>"), 0.05)
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_WINDOW_UNAVAILABLE)
        assert ls.held("anything").reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_an_empty_frame_with_no_reason_is_held(self, h):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.LiveFrame(), 0.05)
        assert h.sink.frames == []
        assert h.sink.last_state("chat-1")[1] == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_tick_that_answers_unsupported_ends_the_stream_until_the_next_dispatch(self, h):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.held(ls.REASON_UNSUPPORTED), 0.01)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_UNSUPPORTED)
        h.clock.advance(1.0)
        assert isinstance(h.source.step(), ls.Wait)
        h.clock.advance(1.0)
        h.drive()
        assert isinstance(h.source.step(), ls.Tick)

    def test_a_slow_call_stalls_the_stream_until_a_model_capture_returns_an_image(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick(), elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        assert h.sink.frames == []
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_STALLED)
        h.clock.advance(1.0)
        # A dispatch that returns no image does not clear it.
        h.registry.dispatch_started("chat-1")
        h.registry.target_published("chat-1", APP, BUDGET, had_image=False)
        h.registry.dispatch_ended("chat-1")
        assert isinstance(h.source.step(), ls.Wait)
        h.clock.advance(1.0)
        h.drive()
        # Cleared; the next tick still keeps the duty cap, bounded at what a tick that
        # did not stall can leave: LIVE_SLOW_CALL_SECS / LIVE_TARGET_DUTY after it began.
        assert _wait(h.source.step()) == pytest.approx(ls.LIVE_RECHECK_SECS)
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY - 2.0)
        assert isinstance(h.source.step(), ls.Tick)

    def test_a_held_tick_answers_a_new_watcher_stalled(self, h):
        h.drive("chat-1")
        h.watch("chat-1")
        h.tick()
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.watch("chat-2")
        assert h.sink.last_state("chat-2") == (ls.STATE_ENDED, ls.REASON_STALLED)


class TestNeverRaises:
    def test_a_failing_facts_read_waits(self, h):
        def boom() -> ls.LiveFacts:
            raise OSError("config")

        h.source._facts_reader = boom
        assert _wait(h.source.step()) == ls.LIVE_RECHECK_SECS

    def test_a_failing_sink_does_not_reach_the_caller(self, h):
        class Broken(Sink):
            def state(self, *args) -> None:
                raise RuntimeError("socket")

        h.source._sink = Broken()
        h.drive()
        h.watch()
        assert isinstance(h.source.step(), ls.Tick)

    def test_a_tick_for_an_ended_stream_is_ignored(self, h):
        h.drive()
        h.watch()
        tick = h.tick()
        h.source.set_visible("chat-1", False)
        h.frame(tick)
        assert h.sink.frames == []


class TestHelpers:
    def test_rung_request_keeps_the_walk_and_sets_the_picture(self):
        request = ls.rung_request(BUDGET, ls.LiveRung(800, 40))
        assert (request.max_nodes, request.max_depth, request.text_limit) == (4000, 20, 100)
        assert (request.want_image, request.image_max_px, request.image_quality) == (True, 800, 40)

    def test_the_rungs_step_down_in_size_and_quality(self):
        sizes = [rung.max_px for rung in ls.LIVE_RUNGS]
        qualities = [rung.quality for rung in ls.LIVE_RUNGS]
        assert sizes == sorted(sizes, reverse=True) and len(set(sizes)) == len(sizes)
        assert qualities == sorted(qualities, reverse=True)

    def test_the_walk_fingerprint_follows_what_the_walk_read(self):
        rec = ElementRec(index=0, role="AXTextArea", value="a")
        base = Snapshot(app=APP, elements=(rec,), window_title="Untitled")
        same = Snapshot(app=APP, elements=(rec,), window_title="Untitled")
        typed = Snapshot(app=APP, elements=(ElementRec(index=0, role="AXTextArea", value="ab"),))
        assert ls.walk_fingerprint(base) == ls.walk_fingerprint(same)
        assert ls.walk_fingerprint(base) != ls.walk_fingerprint(typed)

    def test_the_reason_sets_split_the_closed_set(self):
        assert ls.PAUSE_REASONS.isdisjoint(ls.END_REASONS)
        assert ls.LIVE_REASONS == ls.PAUSE_REASONS | ls.END_REASONS

    def test_a_window_that_does_not_answer_pauses_the_stream(self):
        assert ls.REASON_NOT_RESPONDING in ls.PAUSE_REASONS

    def test_the_panel_names_every_reason_the_gateway_may_send(self):
        hook = Path(__file__).resolve().parents[1] / "website/src/hooks/useComputerUseLive.ts"
        source = hook.read_text(encoding="utf-8")
        start = source.index("export const COMPUTER_USE_LIVE_REASONS = [")
        body = source[start : source.index("] as const", start)].split("[", 1)[1]
        named = {line.strip().rstrip(",").strip("'") for line in body.splitlines()} - {""}
        assert named == set(ls.LIVE_REASONS)


class TestSeveralPanels:
    def test_one_panel_closing_keeps_the_stream_for_the_other(self, h):
        h.drive()
        h.source.set_visible("chat-1", True, "tab-a")
        h.source.set_visible("chat-1", True, "tab-b")
        h.frame(h.tick())
        h.acked()
        h.source.set_visible("chat-1", False, "tab-b")
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        assert [event for event, _r in h.sink.audits] == ["start"]
        h.clock.advance(0.2)
        assert isinstance(h.source.step(), ls.Tick)
        h.source.set_visible("chat-1", False, "tab-a")
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_WATCHED)
        assert h.source.idle()

    def test_a_silent_panel_lapses_while_the_other_beats(self, h):
        h.drive()
        h.source.set_visible("chat-1", True, "tab-a")
        h.source.set_visible("chat-1", True, "tab-b")
        for _ in range(3):
            h.clock.advance(ls.LIVE_HEARTBEAT_SECS)
            h.source.set_visible("chat-1", True, "tab-a")
        h.source.set_visible("chat-1", False, "tab-a")
        # tab-b never beat again: nobody watches now.
        assert h.source.idle()

    @pytest.mark.parametrize("arrives", ["returns", "joins"])
    def test_a_panel_that_arrives_gets_the_next_capture_of_an_unchanged_window(self, h, arrives):
        h.drive()
        h.source.set_visible("chat-1", True, "tab-a")
        h.source.set_visible("chat-1", True, "tab-b")
        h.frame(h.tick(), JPEG_A)
        h.acked()
        if arrives == "returns":
            h.source.set_visible("chat-1", False, "tab-b")
            h.clock.advance(0.2)
            h.frame(h.tick(), JPEG_A)
            assert len(h.sink.frames) == 1
            h.source.set_visible("chat-1", True, "tab-b")
        else:
            h.source.set_visible("chat-1", True, "tab-c")
        # The next capture still passes every floor: a held one sends nothing.
        h.clock.advance(0.2)
        h.source.tick_done(h.tick(), ls.held(ls.REASON_SECURE_FIELD), 0.05)
        assert len(h.sink.frames) == 1
        h.clock.advance(1.0)
        h.frame(h.tick(), JPEG_A)
        assert [f.seq for f in h.sink.frames] == [1, 2]
        assert h.sink.frames[-1].jpeg == JPEG_A
        # A beat of a panel that already watches sends nothing again.
        h.acked()
        h.source.set_visible("chat-1", True, "tab-b")
        h.clock.advance(0.2)
        h.frame(h.tick(), JPEG_A)
        assert len(h.sink.frames) == 2

    def test_a_panel_that_joins_is_told_the_current_state(self, h):
        h.drive()
        h.source.set_visible("chat-1", True, "tab-a")
        h.source.tick_done(h.tick(), ls.held(ls.REASON_SECURE_FIELD), 0.05)
        told = len(h.sink.states)
        h.source.set_visible("chat-1", True, "tab-b")
        assert len(h.sink.states) == told + 1
        assert h.sink.states[-1] == ("chat-1", "s1", ls.STATE_PAUSED, ls.REASON_SECURE_FIELD)
        # A heartbeat of a panel that already watches says nothing new.
        h.source.set_visible("chat-1", True, "tab-b")
        assert len(h.sink.states) == told + 1


class TestAHeldTick:
    def test_the_streaming_panel_is_told_stalled_on_its_next_beat(self, h):
        h.drive()
        h.watch()
        h.tick()
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.watch()
        assert h.sink.states[-1] == ("chat-1", "s1", ls.STATE_ENDED, ls.REASON_STALLED)

    def test_a_tick_held_past_the_bound_stalls_even_when_the_call_itself_was_quick(self, h):
        h.drive()
        h.watch()
        tick = h.tick()
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.watch()
        # The hub timed only the call, which started late: the stream still stalled.
        h.frame(tick, elapsed=ls.LIVE_SLOW_CALL_SECS - 0.1)
        assert h.sink.frames == []
        assert [r["reason"] for event, r in h.sink.audits if event == "stop"] == [ls.REASON_STALLED]

    def test_a_tick_that_returns_slow_after_the_panel_closed_still_stalls_the_window(self, h):
        h.drive()
        h.watch()
        tick = h.tick()
        h.source.set_visible("chat-1", False)
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.5)
        h.frame(tick, elapsed=ls.LIVE_SLOW_CALL_SECS + 0.5)
        h.clock.advance(1.0)
        h.registry.dispatch_started("chat-1")
        h.registry.target_published("chat-1", APP, BUDGET, had_image=False)
        h.registry.dispatch_ended("chat-1")
        h.watch()
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_STALLED)


class TestATickThatEnds:
    def test_computer_use_turned_off_under_a_tick_ends_the_stream_until_the_next_dispatch(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.acked()
        h.clock.advance(0.2)
        h.source.tick_done(h.tick(), ls.held(ls.REASON_DISABLED), 0.01)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_DISABLED)
        assert h.sink.audits[-1][1]["reason"] == ls.REASON_DISABLED
        h.clock.advance(1.0)
        assert isinstance(h.source.step(), ls.Wait)
        h.clock.advance(1.0)
        h.drive()
        assert isinstance(h.source.step(), ls.Tick)

    def test_a_backend_that_does_not_stream_starts_no_stream_however_often_it_acts(self, h):
        h.facts.backend_streams = False
        h.drive()
        h.watch()
        for _ in range(3):
            assert isinstance(h.source.step(), ls.Wait)
            h.clock.advance(1.0)
            h.drive()
        assert h.sink.audits == []
        assert h.sink.states == [("chat-1", "", ls.STATE_ENDED, ls.REASON_UNSUPPORTED)]


class TestBounds:
    def test_the_model_images_are_remembered_for_a_bounded_number_of_windows(self, h):
        for n in range(ls.MAX_TRACKED_SESSIONS + 10):
            h.clock.advance(1)
            app = AppRef(name="TextEdit", pid=UNALLOCATABLE_PID, window_id=100 + n)
            h.registry.target_published("chat-1", app, BUDGET, had_image=True)
        assert len(h.registry._model_images) <= ls.MAX_TRACKED_SESSIONS
        assert h.registry.any_model_image()
        newest = AppRef(name="TextEdit", pid=UNALLOCATABLE_PID, window_id=100 + n)
        assert h.registry.model_image_since(newest.window_key, h.clock.now - 0.5)

    def test_a_held_reason_is_forgotten_with_the_session(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick(), elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        assert "chat-1" in h.source._sticky
        for n in range(ls.MAX_TRACKED_SESSIONS):
            h.clock.advance(1)
            h.registry.dispatch_started(f"k{n}")
            h.registry.dispatch_ended(f"k{n}")
        assert h.registry.view("chat-1") is None
        h.source.step()
        assert "chat-1" not in h.source._sticky
