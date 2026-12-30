"""The live stream's rules (``computer_use/live_source.py``), on a fake clock and a recording sink.

Every start and stop condition, the pause reasons, the duty cap, the frame-rate ceiling
(across streams too), the idle step-down, the early tick at a dispatch's end within both,
the skip while a dispatch runs and the turn it keeps, one frame in flight, the late-ack
step-down, the unchanged-frame skip and the panel that arrives to it, the slow call that
stalls a stream until a model capture returns an image, ``busy`` past the stream cap, and
several streams taking turns under the one duty budget, each with its own rate, pause,
rung, ack and skip, and one that joins two others and ticks within the shared gap.
Nothing here starts a thread or sleeps: the clock is a value the test moves.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.computer_use import live_source as ls
from kiro_crew.computer_use.types import AppRef, ElementRec, Snapshot, SnapshotRequest
from kiro_crew.testing.ids import UNALLOCATABLE_PID

JPEG_A = b"\xff\xd8\xff" + b"a" * 32
JPEG_B = b"\xff\xd8\xff" + b"b" * 32
JPEG_C = b"\xff\xd8\xff" + b"c" * 32
KEPT = [ls.REASON_OBSERVATION_WITHHELD, ls.REASON_CONSENT_PENDING, ls.REASON_NO_SCREEN_RECORDING]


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
    computer_use_locked: bool = False

    def __call__(self) -> ls.LiveFacts:
        return ls.LiveFacts(
            computer_use_enabled=self.computer_use_enabled,
            live_enabled=self.live_enabled,
            max_fps=self.max_fps,
            consent_ready=self.consent_ready,
            backend_streams=self.backend_streams,
            computer_use_locked=self.computer_use_locked,
        )


APP = AppRef(name="TextEdit", pid=UNALLOCATABLE_PID, bundle_id="com.apple.TextEdit", window_id=7)
OTHER = replace(APP, window_id=8)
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
            blocked=self._blocked,
        )
        #: What keeps the session's frames back, and the sessions that was asked for.
        self.block = ""
        self.asked: list[str] = []

    def _blocked(self, view: ls.DrivingView) -> str:
        self.asked.append(view.session_key)
        return self.block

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

    def test_the_end_of_a_run_drops_its_panels_and_leaves_the_others(self, h):
        h.drive()
        h.source.set_visible("chat-1", True, "tab-1", "r1")
        h.source.set_visible("chat-1", True, "tab-2", "r2")
        h.frame(h.tick())
        h.source.run_over("chat-1", "r1")
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        assert not h.source.idle()
        h.source.run_over("chat-1", "r2")
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_WATCHED)
        assert h.source.idle()
        # A session nobody watched, and the end told twice, change nothing.
        h.source.run_over("chat-1", "r2")
        h.source.run_over("never", "r2")
        assert h.source.idle()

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

    def test_a_second_session_streams_beside_the_first(self, h):
        h.drive("chat-1")
        h.watch("chat-1")
        h.drive("chat-2")
        h.watch("chat-2")
        tick = h.tick()
        assert tick.session_key == "chat-1"
        assert h.sink.last_state("chat-2") == (ls.STATE_LIVE, "")
        assert [r["stream"] for event, r in h.sink.audits if event == "start"] == ["s1", "s2"]

    def test_a_session_past_the_cap_is_told_busy_once(self, h):
        keys = [f"chat-{n}" for n in range(1, ls.MAX_LIVE_STREAMS + 2)]
        for key in keys:
            h.drive(key)
            h.watch(key)
        h.tick()
        last = keys[-1]
        assert h.sink.last_state(last) == (ls.STATE_ENDED, ls.REASON_BUSY)
        assert all(h.sink.last_state(key) == (ls.STATE_LIVE, "") for key in keys[:-1])
        # Told once, not on every step.
        h.source.step()
        assert sum(1 for s in h.sink.states if s[0] == last) == 1

    def test_the_session_past_the_cap_starts_once_a_stream_stops(self, h):
        keys = [f"chat-{n}" for n in range(1, ls.MAX_LIVE_STREAMS + 2)]
        for key in keys:
            h.drive(key)
            h.watch(key)
        h.frame(h.tick())
        h.source.set_visible("chat-1", False)
        # Its first tick keeps the rate the last tick of the gateway set.
        assert _wait(h.source.step()) == pytest.approx(0.2)
        assert h.sink.last_state(keys[-1]) == (ls.STATE_LIVE, "")
        assert len(h.source._streams) == ls.MAX_LIVE_STREAMS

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

    @pytest.mark.parametrize(("max_fps", "elapsed", "wait"), [(1, 0.1, 0.15), (5, 0.3, 0.95)])
    def test_a_new_stream_keeps_the_duty_gap_from_the_last_tick(self, h, max_fps, elapsed, wait):
        h.facts.max_fps = max_fps
        h.drive()
        h.watch()
        h.frame(h.tick(), elapsed=elapsed)
        h.source.set_visible("chat-1", False)
        h.clock.advance(0.25)
        h.watch()
        assert _wait(h.source.step()) == pytest.approx(wait)
        h.clock.advance(wait)
        # Its own frame-rate ceiling counts from this first tick on.
        tick = h.tick()
        assert tick.stream == "s2"
        h.frame(tick, JPEG_B, elapsed=0.01)
        h.acked()
        assert _wait(h.source.step()) == pytest.approx(1 / max_fps)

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

    def test_a_yielded_tick_sends_nothing_and_says_the_picture_waits(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.acked()
        h.clock.advance(1.0)
        h.source.tick_done(h.tick(), ls.LiveFrame(yielded=True), 0.001)
        assert len(h.sink.frames) == 1
        # Another chat's model call holds the connection: the card stops saying live.
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        assert ls.TICK_YIELDED not in ls.LIVE_REASONS
        # A second yield keeps the wait; the next frame ends it.
        h.clock.advance(1.0)
        h.source.tick_done(h.tick(), ls.LiveFrame(yielded=True), 0.001)
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        h.clock.advance(1.0)
        h.frame(h.tick(), JPEG_B)
        assert len(h.sink.frames) == 2
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        assert h.sink.states.count(("chat-1", "s1", ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)) == 1

    def test_a_yield_while_its_own_chat_calls_says_nothing(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.acked()
        h.clock.advance(1.0)
        tick = h.tick()
        # Its own chat's call started after the tick went out: that call holds the
        # connection, not another chat's.
        h.registry.dispatch_started("chat-1")
        h.source.tick_done(tick, ls.LiveFrame(yielded=True), 0.001)
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        assert all(s[3] != ls.REASON_ANOTHER_WINDOW for s in h.sink.states)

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

    @pytest.mark.parametrize("ended", ["told", "never told", "in flight"])
    def test_a_new_turn_starts_with_no_window_however_the_last_one_ended(self, h, ended):
        first = h.registry.dispatch_started("chat-1")
        h.registry.target_published("chat-1", APP, BUDGET, had_image=True, turn=first)
        if ended != "in flight":
            h.registry.dispatch_ended("chat-1")
        if ended == "told":
            h.registry.turn_ended("chat-1")
        # What the last turn reached can still be read once it is over.
        assert h.registry.view("chat-1").target == APP
        h.registry.turn_began("chat-1")
        # A first call that reaches no window (a list of apps, a refusal) shows none.
        second = h.registry.dispatch_started("chat-1")
        assert h.registry.view("chat-1").target is None
        assert not h.registry.view("chat-1").driving(h.clock.now)
        # Nor does a slow walk of the last turn that returns now; its image still counts.
        h.registry.target_published("chat-1", OTHER, BUDGET, had_image=True, turn=first)
        assert h.registry.view("chat-1").target is None
        assert h.registry.model_image_since(OTHER.window_key, h.clock.now - 1)
        h.registry.target_published("chat-1", APP, BUDGET, had_image=False, turn=second)
        assert h.registry.view("chat-1").driving(h.clock.now)

    def test_the_start_of_a_turn_never_raises_into_the_prompt(self, h, monkeypatch):
        monkeypatch.setattr(ls, "_shared_driving", None)
        frame = SimpleNamespace()
        ls.prompt_began("chat-1")
        ls.prompt_began(None)
        ls.wake_began("chat-1", frame)
        ls.own_turn("chat-1", frame)
        assert vars(frame) == {}

    def test_a_session_let_go_and_kept_again_never_repeats_a_turn(self, h):
        """A call that waited meanwhile must not read as one of the turn that came since."""
        waits = h.registry.turn_of("chat-1")
        for n in range(ls.MAX_TRACKED_SESSIONS):
            h.registry.turn_of(f"other-{n}")
        assert h.registry.view("chat-1") is None
        h.registry.turn_began("chat-1")
        h.registry.dispatch_started("chat-1", turn=waits)
        h.registry.target_published("chat-1", APP, BUDGET, had_image=True, turn=waits)
        assert h.registry.view("chat-1").target is None

    def test_a_new_turn_that_reached_no_window_never_captures_the_last_ones(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.source.step()
        h.registry.turn_began("chat-1")
        h.registry.dispatch_started("chat-1")
        h.registry.dispatch_ended("chat-1")
        for _ in range(3):
            h.clock.advance(1)
            h.watch()
            assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_DRIVING)

    @pytest.mark.parametrize("over", ["ended", "the next one began"])
    def test_a_capture_of_a_turn_that_is_over_is_dropped(self, h, over):
        h.drive()
        h.watch()
        late = h.tick()
        if over == "ended":
            h.registry.turn_ended("chat-1")
        else:
            h.registry.turn_began("chat-1")
        h.frame(late)
        assert h.sink.frames == []
        # The new turn reaches the same window, and its own capture shows.
        h.drive()
        h.clock.advance(1)
        tick = h.tick()
        h.frame(tick)
        assert [out.stream for out in h.sink.frames] == [tick.stream]
        # A stream of its own: the last one's unanswered frame holds nothing up.
        assert (tick.stream != late.stream) is (over != "ended")

    def test_a_tick_takes_no_window_of_a_turn_that_starts_during_the_step(self, h):
        """The gateway's threads feed the registry while the step runs."""
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.clock.advance(ls.LIVE_ACK_TIMEOUT_SECS + 1)
        h.watch()
        in_turn = h.registry.in_turn

        def then_the_next_turn(session: str, turn: int) -> bool:
            answer = in_turn(session, turn)
            h.registry.in_turn = in_turn
            h.registry.turn_began("chat-1")
            h.drive()
            h.registry.target_published("chat-1", OTHER, BUDGET, had_image=True)
            return answer

        h.registry.in_turn = then_the_next_turn
        assert isinstance(h.source.step(), ls.Wait)
        assert h.tick().app == OTHER

    def test_a_call_that_never_returned_holds_up_no_later_turn(self, h):
        h.watch()
        stuck = h.registry.dispatch_started("chat-1")
        h.registry.turn_began("chat-1")
        h.drive()
        assert h.tick().app == APP
        # It returns at last, while a call of this turn runs: that one still counts.
        h.registry.dispatch_started("chat-1")
        h.registry.dispatch_ended("chat-1", turn=stuck)
        assert h.registry.view("chat-1").in_flight == 1

    def test_a_new_turn_is_not_told_what_kept_the_last_ones_frames_back(self, h):
        """Until it acts itself, and nobody may have seen the last one end."""
        h.block = ls.REASON_NO_DESKTOP_SESSION
        h.watch()
        h.registry.dispatch_started("chat-1")
        h.registry.dispatch_ended("chat-1")
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NO_DESKTOP_SESSION)
        late = h.registry.turn_of("chat-1")
        h.registry.turn_began("chat-1")
        h.clock.advance(ls.LIVE_RECHECK_SECS)
        h.watch()
        # Nor does a call of the last turn that comes late speak for this one.
        h.registry.dispatch_started("chat-1", withheld=True, turn=late)
        h.registry.dispatch_ended("chat-1")
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_DRIVING)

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

    @pytest.mark.parametrize("next_turn", [True, False])
    def test_a_stall_holds_its_own_window_alone(self, h, next_turn):
        h.drive()
        h.watch()
        slow = h.tick()
        if next_turn:
            h.registry.turn_began("chat-1")
        h.drive(app=OTHER)
        h.frame(slow, elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        tick = h.tick()
        assert tick.app is OTHER
        h.frame(tick)
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        h.acked()
        h.drive(app=OTHER)
        h.frame(h.tick(), elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        # Back on the first slow window with no image of it yet: its own stall still holds.
        h.registry.dispatch_started("chat-1")
        h.registry.target_published("chat-1", APP, BUDGET, had_image=False)
        h.registry.dispatch_ended("chat-1")
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_STALLED)

    def test_a_new_turn_is_not_told_the_last_ones_stall(self, h):
        h.drive()
        h.watch()
        slow = h.tick()
        h.registry.turn_began("chat-1")
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.source.held_check()
        h.watch()
        h.frame(slow, elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_DRIVING)
        assert ls.REASON_STALLED not in [state[-1] for state in h.sink.states]

    def test_a_late_leave_of_the_run_before_keeps_the_watch_of_its_follow_up(self, h):
        h.drive()
        h.source.set_visible("chat-1", True, "tab-1", "f1")
        h.source.set_visible("chat-1", False, "tab-1", "d1")
        assert not h.source.idle() and isinstance(h.source.step(), ls.Tick)
        h.source.set_visible("chat-1", False, "tab-1", "f1")
        assert h.source.idle()

    def test_a_call_that_comes_back_to_the_slow_window_during_the_step_waits_too(self, h):
        """The gateway's threads feed the registry between the step's check and its tick."""
        h.drive()
        h.watch()
        h.frame(h.tick(), elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        h.drive(app=OTHER)
        h.watch()
        h.frame(h.tick())
        h.acked()
        h.clock.advance(1)
        in_turn = h.registry.in_turn

        def then_the_slow_window(session: str, turn: int) -> bool:
            h.registry.in_turn = in_turn
            answer = in_turn(session, turn)
            h.registry.target_published("chat-1", APP, BUDGET, had_image=False)
            return answer

        h.registry.in_turn = then_the_slow_window
        assert isinstance(h.source.step(), ls.Wait)
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_STALLED)

    def test_a_held_tick_answers_only_its_own_chat_stalled(self, h):
        h.drive("chat-1")
        h.watch("chat-1")
        h.tick()
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
        # Another chat's new watcher: the slow window is not its own.
        h.watch("chat-2")
        assert ("chat-2", "", ls.STATE_ENDED, ls.REASON_STALLED) not in h.sink.states
        h.source.set_visible("chat-1", True, "tab-b")
        assert h.sink.states[-1] == ("chat-1", "s1", ls.STATE_ENDED, ls.REASON_STALLED)


def _jpeg(n: int) -> bytes:
    return b"\xff\xd8\xff" + str(n).encode() * 8


class TestManyStreams:
    @staticmethod
    def _stream(h: Harness, *keys: str) -> None:
        for key in keys:
            h.drive(key)
            h.watch(key)

    def test_the_cap_leaves_a_dispatch_worker_for_a_model_call(self):
        from kiro_crew.computer_use import capture_bound, dispatch_pool

        assert ls.MAX_LIVE_STREAMS == dispatch_pool.MAX_DISPATCH_WORKERS - 1
        assert capture_bound.MAX_CAPTURE_WORKERS == dispatch_pool.MAX_DISPATCH_WORKERS

    def test_two_sessions_take_turns_each_on_its_own_stream(self, h):
        self._stream(h, "chat-1", "chat-2")
        first = h.tick()
        h.frame(first, JPEG_A)
        h.acked()
        h.clock.advance(0.2)
        second = h.tick()
        h.frame(second, JPEG_B)
        h.acked()
        assert (first.session_key, first.stream) == ("chat-1", "s1")
        assert (second.session_key, second.stream) == ("chat-2", "s2")
        assert [(f.session_key, f.stream) for f in h.sink.frames] == [
            ("chat-1", "s1"),
            ("chat-2", "s2"),
        ]
        h.clock.advance(0.2)
        assert h.tick().session_key == "chat-1"

    def test_the_streams_share_one_duty_budget_in_turn(self, h):
        keys = [f"chat-{n}" for n in range(1, ls.MAX_LIVE_STREAMS + 1)]
        self._stream(h, *keys)
        counts = dict.fromkeys(keys, 0)
        ticks: list[tuple[float, float]] = []
        refresh = h.clock.now
        end = h.clock.now + 60
        for n in range(10_000):
            if h.clock.now >= end:
                break
            if h.clock.now >= refresh:
                # Keep every session driving and watched; only the share is measured.
                self._stream(h, *keys)
                refresh += 5
            step = h.source.step()
            if isinstance(step, ls.Wait):
                assert step.seconds > 0
                h.clock.advance(step.seconds)
                continue
            started, elapsed = h.clock.now, 0.1
            h.clock.advance(elapsed)
            h.frame(step, _jpeg(n), elapsed=elapsed, fp=f"f{n}")
            h.acked()
            ticks.append((started, elapsed))
            counts[step.session_key] += 1
            assert max(counts.values()) - min(counts.values()) <= 1, counts
        # Every tick began at least elapsed / duty after the one before, whichever stream.
        for (start, elapsed), (after, _e) in zip(ticks, ticks[1:]):
            assert after - start >= elapsed / ls.LIVE_TARGET_DUTY - 1e-9
        held = sum(elapsed for _s, elapsed in ticks[:-1])
        assert held / (ticks[-1][0] - ticks[0][0]) <= ls.LIVE_TARGET_DUTY + 1e-9
        # And the budget is spent: about 0.4 s a tick, shared, for 60 s.
        assert len(ticks) >= 140

    #: One tick's walk and capture in the joiner tests, and the duty gap it leaves.
    TICK = 0.04
    GAP = TICK / ls.LIVE_TARGET_DUTY

    def _play(self, h: Harness, until: float) -> list[tuple[float, str]]:
        """Run the hub's loop to *until*; each tick's start and session, every frame new."""
        ticks: list[tuple[float, str]] = []
        while h.clock.now < until - 1e-9:
            step = h.source.step()
            if isinstance(step, ls.Wait):
                h.clock.now = min(h.clock.now + step.seconds, until)
                continue
            ticks.append((h.clock.now, step.session_key))
            h.clock.advance(self.TICK)
            mark = f"{h.clock.now:.4f}"
            h.frame(step, b"\xff\xd8\xff" + mark.encode(), elapsed=self.TICK, fp=mark)
            h.acked()
        return ticks

    def _two_staggered(self, h: Harness) -> list[tuple[float, str]]:
        """Two streams at 2 fps, the second 250 ms after the first, for three seconds."""
        h.facts.max_fps = 2
        t0 = h.clock.now
        self._stream(h, "chat-1")
        ticks = self._play(h, t0 + 0.25)
        self._stream(h, "chat-2")
        ticks += self._play(h, t0 + 3)
        # In turn, and always one of them inside the interval a stream's own ceiling leaves.
        turns = [key for _at, key in ticks[-4:]]
        assert turns in (["chat-1", "chat-2"] * 2, ["chat-2", "chat-1"] * 2)
        assert max(b[0] - a[0] for a, b in zip(ticks[-4:], ticks[-3:])) < 0.5
        return ticks

    @pytest.mark.parametrize("offset", [0.0, 0.1, 0.2])
    def test_a_stream_that_joins_two_staggered_ones_ticks_within_the_duty_gap(self, h, offset):
        ticks = self._two_staggered(h)
        ticks += self._play(h, h.clock.now + offset)
        joined = h.clock.now
        self._stream(h, "chat-3")
        ticks += self._play(h, joined + 5)
        first = next((at for at, key in ticks if key == "chat-3"), None)
        assert first is not None, "the third stream never ticked"
        # The bound: the gap the last tick leaves, whatever the other two do.
        assert first - joined <= self.GAP + 1e-9
        # Every tick keeps the shared gap, so the budget is the same for three as for two.
        starts = [at for at, _key in ticks]
        assert min(b - a for a, b in zip(starts, starts[1:])) >= self.GAP - 1e-9
        # And each stream, the joiner included, keeps its own ceiling and its share.
        for key in ("chat-1", "chat-2", "chat-3"):
            own = [at for at, mine in ticks if mine == key and at >= first]
            assert min(b - a for a, b in zip(own, own[1:])) >= 0.5 - 1e-9
            assert len(own) >= 9, (key, own)

    def test_a_joiner_whose_call_runs_when_its_first_turn_comes_keeps_the_turn(self, h):
        self._two_staggered(h)
        h.registry.dispatch_started("chat-3")
        h.registry.target_published("chat-3", APP, BUDGET, had_image=True)
        h.watch("chat-3")
        started = h.clock.now
        # The slot at 0.25 s belongs to the stream that has never ticked.
        ticks = self._play(h, started + 0.6)
        h.registry.dispatch_ended("chat-3")
        assert ticks == []
        at, key = self._play(h, started + 0.7)[0]
        assert (at, key) == (pytest.approx(started + 0.6), "chat-3")

    def test_a_stream_that_waited_past_the_cap_ticks_within_the_gap_of_its_start(self, h):
        self._two_staggered(h)
        self._stream(h, "chat-3", "chat-4")
        self._play(h, h.clock.now + 1)
        assert h.sink.last_state("chat-4") == (ls.STATE_ENDED, ls.REASON_BUSY)
        h.source.set_visible("chat-3", False)
        started = h.clock.now
        ticks = self._play(h, started + 2)
        assert next(at for at, key in ticks if key == "chat-4") - started <= self.GAP + 1e-9

    def test_a_dispatch_holds_only_its_own_sessions_ticks(self, h):
        self._stream(h, "chat-1", "chat-2")
        h.registry.dispatch_started("chat-1")
        seen = []
        for n in range(20):
            step = h.source.step()
            if isinstance(step, ls.Wait):
                h.clock.advance(step.seconds)
                continue
            seen.append(step.session_key)
            h.frame(step, _jpeg(n), fp=f"f{n}")
            h.acked()
        assert seen and set(seen) == {"chat-2"}
        h.registry.dispatch_ended("chat-1")
        h.clock.advance(1.0)
        assert h.tick().session_key == "chat-1"

    def test_a_stream_whose_calls_run_when_the_slot_opens_still_gets_its_turns(self, h):
        # Two chats each call a tool once a second: chat-1 from 0.02 to 0.45 s, chat-2
        # from 0.25 to 0.90 s. A tick takes 0.2 s, so the next one may start 0.8 s later:
        # at the end of chat-1's call, while chat-2's call runs. Unless chat-2 keeps its
        # turn, chat-1 takes every tick and chat-2 none (the Linux two-chat row).
        self._stream(h, "chat-1", "chat-2")
        t0 = h.clock.now
        calls = {"chat-1": (0.02, 0.45), "chat-2": (0.25, 0.90)}
        edges = sorted(
            (t0 + second + at, key, began)
            for second in range(31)
            for key, (start, end) in calls.items()
            for at, began in ((start, True), (end, False))
        )
        counts = {"chat-1": 0, "chat-2": 0}
        n = 0
        while h.clock.now < t0 + 30:
            while edges and edges[0][0] <= h.clock.now:
                _at, key, began = edges.pop(0)
                if began:
                    h.registry.dispatch_started(key)
                else:
                    h.registry.dispatch_ended(key)
            for key in counts:
                h.watch(key)
            step = h.source.step()
            if isinstance(step, ls.Wait):
                # The hub thread wakes at the wait's end or at the next dispatch edge.
                h.clock.now = min(h.clock.now + step.seconds, edges[0][0])
                continue
            assert h.registry.view(step.session_key).in_flight == 0
            n += 1
            h.clock.advance(0.2)
            h.frame(step, _jpeg(n), elapsed=0.2, fp=f"f{n}")
            h.acked()
            counts[step.session_key] += 1
        assert sum(counts.values()) >= 30
        assert min(counts.values()) >= 0.4 * sum(counts.values()), counts

    def test_a_kept_turn_waits_for_a_dispatch_at_most_a_second(self, h):
        self._stream(h, "chat-1", "chat-2")
        # chat-1's call never ends, and chat-1 has the older turn.
        h.registry.dispatch_started("chat-1")
        starts: list[float] = []
        for _ in range(200):
            if len(starts) == 4:
                break
            step = h.source.step()
            if isinstance(step, ls.Wait):
                h.clock.advance(step.seconds)
                continue
            assert step.session_key == "chat-2"
            starts.append(h.clock.now)
            h.frame(step, _jpeg(len(starts)), fp=f"f{len(starts)}")
            h.acked()
        # Each tick waits the duty gap of the last (0.05 s / 0.25) and the kept turn.
        gaps = [after - before for before, after in zip(starts, starts[1:])]
        assert gaps == pytest.approx([0.2 + ls.LIVE_TURN_HOLD_SECS] * 3)

    def test_the_oldest_turn_of_the_streams_a_dispatch_holds_is_kept(self, h):
        keys = ("chat-1", "chat-2", "chat-3")
        self._stream(h, *keys)
        order: "list[str]" = []
        while len(order) < 3:
            step = h.source.step()
            if isinstance(step, ls.Wait):
                h.clock.advance(step.seconds)
                continue
            order.append(step.session_key)
            h.frame(step, _jpeg(len(order)), fp=f"f{len(order)}")
            h.acked()
        assert order == list(keys)
        # chat-1 ticked longest ago and chat-3 last; both now run a call, chat-2 none.
        h.registry.dispatch_started("chat-1")
        h.registry.dispatch_started("chat-3")
        h.clock.advance(1.0)
        assert _wait(h.source.step()) == pytest.approx(ls.LIVE_TURN_HOLD_SECS)
        h.registry.dispatch_ended("chat-1")
        assert h.tick().session_key == "chat-1"

    def test_no_second_tick_starts_before_the_first_is_done(self, h):
        self._stream(h, "chat-1", "chat-2")
        first = h.tick()
        h.clock.advance(0.5)
        # chat-2 is due by both limits, but chat-1's tick is still out.
        assert isinstance(h.source.step(), ls.Wait)
        h.frame(first, elapsed=0.5)
        # Out for 0.5 s: the duty cap leaves 2 s from its start.
        h.clock.advance(1.5)
        assert h.tick().session_key == "chat-2"

    def test_a_pause_holds_only_its_own_stream(self, h):
        self._stream(h, "chat-1", "chat-2")
        h.source.tick_done(h.tick(), ls.held(ls.REASON_SECURE_FIELD), 0.05)
        h.clock.advance(0.2)
        tick = h.tick()
        assert tick.session_key == "chat-2"
        h.frame(tick)
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_SECURE_FIELD)
        assert h.sink.last_state("chat-2") == (ls.STATE_LIVE, "")
        assert [f.session_key for f in h.sink.frames] == ["chat-2"]

    def test_a_late_ack_steps_down_only_its_own_stream(self, h):
        self._stream(h, "chat-1", "chat-2")
        h.frame(h.tick())
        h.clock.advance(0.2)
        # A frame in flight on chat-1 leaves chat-2 its turn.
        tick = h.tick()
        assert tick.session_key == "chat-2"
        h.frame(tick, JPEG_B)
        out = h.sink.frames[-1]
        assert h.source.ack("chat-1", out.stream, out.seq) is False
        h.acked()
        h.clock.advance(ls.LIVE_ACK_TIMEOUT_SECS)
        first = h.tick()
        h.frame(first, JPEG_C, fp="f2")
        h.acked()
        h.clock.advance(0.2)
        second = h.tick()
        rungs = {t.session_key: t.request.image_max_px for t in (first, second)}
        assert rungs == {"chat-1": ls.LIVE_RUNGS[1].max_px, "chat-2": ls.LIVE_RUNGS[0].max_px}

    def test_each_stream_skips_only_its_own_unchanged_frame(self, h):
        self._stream(h, "chat-1", "chat-2")
        h.frame(h.tick(), JPEG_A)
        h.acked()
        h.clock.advance(0.2)
        # The same bytes as chat-1's frame are new to chat-2's stream.
        h.frame(h.tick(), JPEG_A)
        h.acked()
        h.source.set_visible("chat-2", True, client="tab-2")
        h.clock.advance(0.2)
        h.frame(h.tick(), JPEG_A)
        h.clock.advance(0.2)
        # Unchanged too, but a panel joined chat-2 and holds no frame of it.
        h.frame(h.tick(), JPEG_A)
        assert [f.session_key for f in h.sink.frames] == ["chat-1", "chat-2", "chat-2"]

    def test_closing_one_panel_ends_only_its_stream(self, h):
        self._stream(h, "chat-1", "chat-2")
        h.frame(h.tick())
        h.acked()
        h.source.set_visible("chat-1", False)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_WATCHED)
        assert h.sink.last_state("chat-2") == (ls.STATE_LIVE, "")
        assert [(e, r["stream"]) for e, r in h.sink.audits] == [
            ("start", "s1"),
            ("start", "s2"),
            ("stop", "s1"),
        ]
        h.clock.advance(0.2)
        assert h.tick().session_key == "chat-2"
        assert not h.source.idle()

    def test_close_ends_every_stream_and_frees_the_tick_it_handed_out(self, h):
        self._stream(h, "chat-1", "chat-2")
        h.tick()
        h.source.close()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_WATCHED)
        assert h.sink.last_state("chat-2") == (ls.STATE_ENDED, ls.REASON_NOT_WATCHED)
        assert sorted(r["stream"] for e, r in h.sink.audits if e == "stop") == ["s1", "s2"]
        # The tick close() found out is never done; it holds no stream that starts after.
        h.clock.advance(1.0)
        assert h.tick().stream == "s3"

    def test_a_stalled_window_holds_the_thread_and_ends_only_its_stream(self, h):
        self._stream(h, "chat-1", "chat-2")
        tick = h.tick()
        slow = ls.LIVE_SLOW_CALL_SECS + 0.5
        h.clock.advance(slow)
        # chat-2's beat while chat-1's window holds the one thread: its own window is
        # not the slow one, so it is told its picture waits for that one.
        told = len(h.sink.states)
        h.watch("chat-2")
        assert ("chat-2", "s2", ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW) in h.sink.states[told:]
        assert isinstance(h.source.step(), ls.Wait)
        h.frame(tick, elapsed=slow)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_STALLED)
        assert h.sink.last_state("chat-2") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY - slow)
        tick = h.tick()
        assert (tick.session_key, tick.stream) == ("chat-2", "s2")
        h.frame(tick)
        assert h.sink.last_state("chat-2") == (ls.STATE_LIVE, "")
        assert [f.session_key for f in h.sink.frames] == ["chat-2"]
        assert all(s[0] != "chat-2" or s[3] != ls.REASON_STALLED for s in h.sink.states)

    def test_a_tick_one_stream_holds_pauses_the_others_until_their_own_next_tick(self, h):
        self._stream(h, "chat-1", "chat-2")
        h.frame(h.tick())
        h.clock.advance(0.2)
        h.frame(h.tick())
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        assert h.sink.last_state("chat-2") == (ls.STATE_LIVE, "")
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        held = h.tick()
        assert held.session_key == "chat-1"
        # Inside the bound a beat says nothing new.
        told = len(h.sink.states)
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS - 0.1)
        h.watch("chat-2")
        assert h.sink.states[told:] == []
        h.clock.advance(0.2)
        # chat-2's panel beats while chat-1's tick is held: its picture waits for that
        # window, so it says paused; chat-1's own panel is told its tick is held.
        h.watch("chat-2")
        assert h.sink.states[-2:] == [
            ("chat-1", held.stream, ls.STATE_ENDED, ls.REASON_STALLED),
            ("chat-2", "s2", ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW),
        ]
        # A panel that joins chat-2 meanwhile hears the same.
        h.source.set_visible("chat-2", True, "tab-b")
        assert h.sink.states[-1] == ("chat-2", "s2", ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        # chat-1's tick returns, but chat-2's picture does not change before its own next
        # tick, which the shared gap holds: it still waits.
        told = len(h.sink.states)
        h.frame(held, elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        assert h.sink.states[told:] == []
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_STALLED)
        assert h.sink.last_state("chat-2") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        h.drive("chat-2")
        h.clock.advance(1.0)
        assert isinstance(h.source.step(), ls.Wait)
        h.watch("chat-2")
        mine = lambda: [s for s in h.sink.states[told:] if s[0] == "chat-2"]  # noqa: E731
        assert mine() == []
        # Its own next tick brings its next frame, and live again with it, on its stream.
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY - 1.0 - 1.6 + 0.01)
        tick = h.tick()
        assert (tick.session_key, tick.stream) == ("chat-2", "s2")
        h.frame(tick, JPEG_B)
        assert mine() == [("chat-2", "s2", ls.STATE_LIVE, "")]
        assert (h.sink.frames[-1].session_key, h.sink.frames[-1].jpeg) == ("chat-2", JPEG_B)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_STALLED)

    def test_a_stream_paused_for_its_own_window_gets_that_reason_back(self, h):
        self._stream(h, "chat-1", "chat-2")
        h.frame(h.tick())
        h.clock.advance(0.2)
        h.source.tick_done(h.tick(), ls.held(ls.REASON_SECURE_FIELD), 0.05)
        assert h.sink.last_state("chat-2") == (ls.STATE_PAUSED, ls.REASON_SECURE_FIELD)
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        held = h.tick()
        assert held.session_key == "chat-1"
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.source.held_check()
        assert h.sink.last_state("chat-2") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        h.frame(held)
        assert h.sink.last_state("chat-2") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        # Its own next tick finds the field still on screen.
        h.drive("chat-2")
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        tick = h.tick()
        assert tick.session_key == "chat-2"
        h.source.tick_done(tick, ls.held(ls.REASON_SECURE_FIELD), 0.05)
        assert h.sink.last_state("chat-2") == (ls.STATE_PAUSED, ls.REASON_SECURE_FIELD)

    def test_a_yielded_tick_leaves_the_other_streams_turn(self, h):
        self._stream(h, "chat-1", "chat-2")
        h.source.tick_done(h.tick(), ls.LiveFrame(yielded=True), 0.01)
        h.clock.advance(0.2)
        assert h.tick().session_key == "chat-2"
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        assert h.sink.last_state("chat-2") == (ls.STATE_LIVE, "")

    def test_a_tick_that_returns_past_the_bound_before_the_check_tells_the_others(self, h):
        # The Linux tick ends at its deadline, the slow-call bound, so it can return
        # before the hub's held check runs: the check then finds no tick out.
        self._stream(h, "chat-1", "chat-2", "chat-3")
        h.frame(h.tick())
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        held = h.tick()
        assert held.session_key == "chat-2"
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.003)
        told = len(h.sink.states)
        h.source.tick_done(
            held, ls.held(ls.REASON_WINDOW_UNAVAILABLE), ls.LIVE_SLOW_CALL_SECS + 0.003
        )
        assert sorted(h.sink.states[told:]) == [
            ("chat-1", "s1", ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW),
            ("chat-2", "s2", ls.STATE_ENDED, ls.REASON_STALLED),
            ("chat-3", "s3", ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW),
        ]
        h.clock.advance(0.1)
        h.source.held_check()
        assert len(h.sink.states) == told + 3
        # Each reads live again on its own next tick that returns a frame, after the gap.
        h.drive("chat-1")
        h.drive("chat-3")
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        tick = h.tick()
        assert tick.session_key == "chat-3"
        h.frame(tick, JPEG_B)
        assert h.sink.last_state("chat-3") == (ls.STATE_LIVE, "")
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)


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
        waits = ls.LIVE_REASONS - (ls.PAUSE_REASONS | ls.END_REASONS)
        assert waits == {ls.REASON_ANOTHER_WINDOW}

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


class TestASwitchTurnedOnAgain:
    """The route lets a visible post through only while both switches are on."""

    @pytest.mark.parametrize(
        ("fact", "reason"),
        [("computer_use_enabled", ls.REASON_DISABLED), ("live_enabled", ls.REASON_LIVE_OFF)],
    )
    def test_a_panel_that_joins_while_the_agent_is_idle_is_not_told_it_is_off(
        self, h, fact, reason
    ):
        h.drive()
        h.source.set_visible("chat-1", True, "tab-a")
        h.tick()
        setattr(h.facts, fact, False)
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, reason)
        h.registry.turn_ended("chat-1")
        setattr(h.facts, fact, True)
        told = len(h.sink.states)
        # tab-a still counts as watching, so the session's last state is kept.
        h.source.set_visible("chat-1", True, "tab-b")
        h.source.step()
        assert h.sink.states[told:] == []

    def test_a_policy_over_the_switch_is_told_as_one_and_forgotten_the_same_way(self, h):
        h.drive()
        h.watch()
        h.tick()
        h.facts.computer_use_enabled, h.facts.computer_use_locked = False, True
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_ALLOWED)
        h.registry.turn_ended("chat-1")
        h.facts.computer_use_enabled, h.facts.computer_use_locked = True, False
        told = len(h.sink.states)
        h.source.set_visible("chat-1", True, "tab-b")
        h.source.step()
        assert h.sink.states[told:] == []

    @pytest.mark.parametrize("off", ["disabled", "not_allowed"])
    def test_a_tick_that_found_computer_use_off_does_not_hold_the_stream_once_it_is_on(
        self, h, off
    ):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.held(off), 0.01)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, off)
        assert isinstance(h.source.step(), ls.Wait)
        # The next post passed on a newer read than that tick, also right after it.
        h.watch()
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")

    @pytest.mark.parametrize("leaves", [False, True], ids=["stays", "leaves"])
    def test_a_withheld_screenshot_line_ends_by_itself_once_the_agent_is_idle(self, h, leaves):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.held(ls.REASON_OBSERVATION_WITHHELD), 0.01)
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_OBSERVATION_WITHHELD)
        if leaves:
            h.source.set_visible("chat-1", False)
            assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_WATCHED)
            told = len(h.sink.states)
            h.registry.turn_ended("chat-1")
            h.watch()
            h.source.step()
            assert h.sink.states[told:] == []
            return
        h.clock.advance(ls.LIVE_IDLE_STOP_SECS + 0.1)
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_DRIVING)


class TestAHeldTick:
    def test_the_streaming_panel_is_told_stalled_on_its_next_beat(self, h):
        h.drive()
        h.watch()
        h.tick()
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.watch()
        assert h.sink.states[-1] == ("chat-1", "s1", ls.STATE_ENDED, ls.REASON_STALLED)

    def test_the_held_check_tells_every_watching_panel_without_waiting_for_a_beat(self, h):
        for key in ("chat-1", "chat-2", "chat-3"):
            h.drive(key)
            h.watch(key)
        h.frame(h.tick())
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        held = h.tick()
        assert held.session_key == "chat-2"
        told = len(h.sink.states)
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS)
        h.source.held_check()
        assert h.sink.states[told:] == []
        h.clock.advance(0.1)
        h.source.held_check()
        h.source.held_check()
        assert sorted(h.sink.states[told:]) == [
            ("chat-1", "s1", ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW),
            ("chat-2", "s2", ls.STATE_ENDED, ls.REASON_STALLED),
            ("chat-3", "s3", ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW),
        ]
        h.frame(held, elapsed=0.05)
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        assert h.sink.last_state("chat-3") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        assert h.sink.last_state("chat-2") == (ls.STATE_ENDED, ls.REASON_STALLED)
        # With no tick out, the check says nothing.
        told = len(h.sink.states)
        h.source.held_check()
        assert h.sink.states[told:] == []
        # Each waiting stream reads live again on its own next tick, one at a time.
        h.drive("chat-1")
        h.drive("chat-3")
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        tick = h.tick()
        assert tick.session_key == "chat-3"
        h.frame(tick)
        assert h.sink.last_state("chat-3") == (ls.STATE_LIVE, "")
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        h.clock.advance(1.0)
        assert h.tick().session_key == "chat-1"

    def test_a_frame_that_names_the_wait_reason_reads_as_the_window_unavailable(self, h):
        h.drive()
        h.watch()
        h.source.tick_done(h.tick(), ls.held(ls.REASON_ANOTHER_WINDOW), 0.05)
        assert h.sink.last_state("chat-1") == (ls.STATE_PAUSED, ls.REASON_WINDOW_UNAVAILABLE)

    @pytest.mark.parametrize(
        ("outcome", "told"),
        [
            ("unchanged", (ls.STATE_LIVE, "")),
            ("held", (ls.STATE_PAUSED, ls.REASON_SECURE_FIELD)),
            ("slow", (ls.STATE_ENDED, ls.REASON_STALLED)),
        ],
    )
    def test_a_waiting_streams_own_tick_ends_the_wait_with_no_new_frame(self, h, outcome, told):
        for key in ("chat-1", "chat-2"):
            h.drive(key)
            h.watch(key)
        h.frame(h.tick())
        h.acked()
        h.clock.advance(0.2)
        h.frame(h.tick())
        h.acked()
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        held = h.tick()
        assert held.session_key == "chat-1"
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.source.held_check()
        h.frame(held, elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        assert h.sink.last_state("chat-2") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        h.drive("chat-2")
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        tick = h.tick()
        assert tick.session_key == "chat-2"
        sent = len(h.sink.frames)
        if outcome == "unchanged":
            h.frame(tick, JPEG_A)
        elif outcome == "held":
            h.source.tick_done(tick, ls.held(ls.REASON_SECURE_FIELD), 0.05)
        else:
            h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
            h.frame(tick, JPEG_B, elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        # No frame came, and the card still leaves the wait: never stuck in it.
        assert len(h.sink.frames) == sent
        assert h.sink.last_state("chat-2") == told
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_STALLED)

    def test_a_waiting_streams_own_tick_that_yields_keeps_the_wait_until_a_frame(self, h):
        for key in ("chat-1", "chat-2"):
            h.drive(key)
            h.watch(key)
        h.frame(h.tick())
        h.acked()
        h.clock.advance(0.2)
        h.frame(h.tick())
        h.acked()
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        held = h.tick()
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.source.held_check()
        h.frame(held, elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        h.drive("chat-2")
        h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        tick = h.tick()
        assert tick.session_key == "chat-2"
        h.source.tick_done(tick, ls.LiveFrame(yielded=True), 0.01)
        # No frame came: the picture is the one from before the wait, so it still waits.
        assert h.sink.last_state("chat-2") == (ls.STATE_PAUSED, ls.REASON_ANOTHER_WINDOW)
        h.clock.advance(1.0)
        h.frame(h.tick(), JPEG_B)
        assert h.sink.last_state("chat-2") == (ls.STATE_LIVE, "")
        assert h.sink.frames[-1].jpeg == JPEG_B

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


class TestWhatKeepsFramesBackWithNoStream:
    """No desktop session, or screenshots withheld: told between calls, with no capture."""

    def _refused(self, h, session_key: str = "chat-1") -> None:
        """One call that was refused before it reached a window."""
        h.registry.dispatch_started(session_key)
        h.registry.dispatch_ended(session_key)

    def test_a_refused_first_call_is_told_at_once_and_captures_nothing(self, h):
        h.block = ls.REASON_NO_DESKTOP_SESSION
        h.facts.backend_streams = False
        h.watch()
        h.source.step()
        assert h.sink.states == [], "nothing is known before the session acts"
        self._refused(h)
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.states == [("chat-1", "", ls.STATE_ENDED, ls.REASON_NO_DESKTOP_SESSION)]
        assert (h.sink.audits, h.sink.frames) == ([], [])

    @pytest.mark.parametrize("reason", KEPT)
    def test_withheld_screenshots_start_no_stream_and_wait_for_no_consent(self, h, reason):
        h.block = reason
        h.facts.consent_ready = False
        h.drive()
        h.watch()
        for _ in range(3):
            assert isinstance(h.source.step(), ls.Wait)
            h.clock.advance(ls.LIVE_IDLE_STOP_SECS)
        # Still said long after the last call: the turn goes on, and so does the reason.
        assert h.sink.states == [("chat-1", "", ls.STATE_ENDED, reason)]
        assert h.sink.audits == []

    def test_a_running_stream_ends_with_it(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick())
        h.acked()
        h.block = ls.REASON_OBSERVATION_WITHHELD
        h.clock.advance(ls.LIVE_RECHECK_SECS)
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_OBSERVATION_WITHHELD)
        assert h.sink.audits[-1][1]["reason"] == ls.REASON_OBSERVATION_WITHHELD

    @pytest.mark.parametrize("reason", KEPT)
    @pytest.mark.parametrize("acts", [True, False], ids=["acting", "idle"])
    def test_once_over_the_stream_starts_or_the_card_hears_it_is_idle(self, h, acts, reason):
        h.block = reason
        h.drive()
        h.watch()
        h.source.step()
        h.clock.advance(ls.LIVE_IDLE_STOP_SECS + 1)
        h.block = ""
        if acts:
            h.drive()
            assert isinstance(h.source.step(), ls.Tick)
            assert h.sink.last_state("chat-1") == (ls.STATE_LIVE, "")
        else:
            h.source.step()
            assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_DRIVING)

    def test_it_is_asked_as_the_session_acts_and_again_each_recheck(self, h):
        h.watch()
        h.source.step()
        assert h.asked == []
        for act in (h.registry.dispatch_started, h.registry.dispatch_ended):
            h.clock.advance(0.1)
            act("chat-1")
            h.source.step()
            h.source.step()
        assert h.asked == ["chat-1"] * 2
        h.clock.advance(ls.LIVE_RECHECK_SECS)
        h.source.step()
        assert h.asked == ["chat-1"] * 3

    @pytest.mark.parametrize(
        ("switch", "reason"),
        [("computer_use_enabled", ls.REASON_DISABLED), ("live_enabled", ls.REASON_LIVE_OFF)],
    )
    def test_nothing_is_looked_for_while_a_switch_is_off(self, h, switch, reason):
        h.block = ls.REASON_NO_DESKTOP_SESSION
        h.watch()
        h.registry.dispatch_started("chat-1")
        h.registry.dispatch_ended("chat-1")
        h.source.step()
        asked = list(h.asked)
        setattr(h.facts, switch, False)
        for _ in range(3):
            h.clock.advance(ls.LIVE_RECHECK_SECS)
            h.source.step()
            assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, reason)
        assert h.asked == asked
        # On again, it is asked at once.
        setattr(h.facts, switch, True)
        h.source.step()
        assert len(h.asked) == len(asked) + 1
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NO_DESKTOP_SESSION)
        # Also when it was off for less than one recheck.
        setattr(h.facts, switch, False)
        h.source.step()
        setattr(h.facts, switch, True)
        h.source.step()
        assert len(h.asked) == len(asked) + 2

    def test_no_desktop_counts_only_once_no_call_runs(self, h):
        # The call may be what starts the private desktop.
        h.block = ls.REASON_NO_DESKTOP_SESSION
        h.watch()
        h.registry.dispatch_started("chat-1")
        h.source.step()
        assert h.sink.states == []
        h.clock.advance(0.1)
        h.registry.dispatch_ended("chat-1")
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NO_DESKTOP_SESSION)
        # Known before a call, it stands while that call runs.
        h.clock.advance(ls.LIVE_RECHECK_SECS)
        h.registry.dispatch_started("chat-1")
        h.source.step()
        assert len(h.sink.states) == 1

    def test_a_withheld_call_leaves_no_window_to_stream(self, h):
        h.drive()
        h.watch()
        h.block = ls.REASON_OBSERVATION_WITHHELD
        h.registry.dispatch_started("chat-1", withheld=True)
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.states == [("chat-1", "", ls.STATE_ENDED, ls.REASON_OBSERVATION_WITHHELD)]
        h.registry.dispatch_ended("chat-1")
        # Allowed again, the earlier window does not stream before a call reaches one.
        h.block = ""
        h.clock.advance(ls.LIVE_RECHECK_SECS)
        assert isinstance(h.source.step(), ls.Wait)
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_DRIVING)
        assert h.sink.audits == []
        h.drive()
        assert isinstance(h.source.step(), ls.Tick)

    @pytest.mark.parametrize("reason", KEPT)
    @pytest.mark.parametrize("leaves", ["says-so", "goes-silent"])
    def test_a_card_that_leaves_takes_the_reason_back(self, h, leaves, reason):
        # The page keeps the state it was told; it may come back once this is over.
        h.block = reason
        h.drive()
        h.watch()
        h.source.step()
        if leaves == "says-so":
            h.source.set_visible("chat-1", False)
        else:
            h.clock.advance(ls.LIVE_WATCH_TIMEOUT_SECS + 1)
            h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_NOT_WATCHED)
        h.block = ""
        told = len(h.sink.states)
        h.clock.advance(ls.LIVE_IDLE_STOP_SECS + 1)
        h.watch()
        h.source.step()
        assert h.sink.states[told:] == []

    def test_a_card_that_comes_back_hears_it_again(self, h):
        h.block = ls.REASON_OBSERVATION_WITHHELD
        h.drive()
        h.watch()
        h.source.step()
        h.source.set_visible("chat-1", False)
        h.watch()
        h.source.step()
        told = [(state, reason) for _k, _s, state, reason in h.sink.states]
        withheld = (ls.STATE_ENDED, ls.REASON_OBSERVATION_WITHHELD)
        assert told == [withheld, (ls.STATE_ENDED, ls.REASON_NOT_WATCHED), withheld]

    def test_a_switch_that_is_off_and_a_backend_that_cannot_stream_come_first(self, h):
        h.block = ls.REASON_OBSERVATION_WITHHELD
        h.facts.backend_streams = False
        h.drive()
        h.watch()
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_UNSUPPORTED)
        h.facts.live_enabled = False
        h.source.step()
        assert h.sink.last_state("chat-1") == (ls.STATE_ENDED, ls.REASON_LIVE_OFF)

    def test_a_reason_of_another_kind_says_nothing(self, h):
        h.block = ls.REASON_BUSY
        h.watch()
        self._refused(h)
        h.source.step()
        assert h.asked == ["chat-1"]
        assert h.sink.states == []

    def test_a_turn_that_ended_is_not_asked_about(self, h):
        h.block = ls.REASON_OBSERVATION_WITHHELD
        h.watch()
        self._refused(h)
        h.registry.turn_ended("chat-1")
        h.source.step()
        assert h.asked == []
        assert h.sink.states == []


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

    def test_the_stalls_are_remembered_for_a_bounded_number_of_windows(self, h, monkeypatch):
        monkeypatch.setattr(ls, "MAX_TRACKED_SESSIONS", 2)
        h.watch()
        for n in range(4):
            h.drive(app=replace(APP, window_id=100 + n))
            h.frame(h.tick(), elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
            h.clock.advance(ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY)
        kept = [replace(APP, window_id=100 + n).window_key for n in (2, 3)]
        assert [window for _session, window in h.source._stalls] == kept

    def test_a_held_reason_is_forgotten_with_the_session(self, h):
        h.drive()
        h.watch()
        h.frame(h.tick(), elapsed=ls.LIVE_SLOW_CALL_SECS + 0.1)
        assert h.source._stalls
        for n in range(ls.MAX_TRACKED_SESSIONS):
            h.clock.advance(1)
            h.registry.dispatch_started(f"k{n}")
            h.registry.dispatch_ended(f"k{n}")
        assert h.registry.view("chat-1") is None
        h.source.step()
        assert not h.source._stalls
