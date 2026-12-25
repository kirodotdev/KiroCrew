"""The Computer Use live hub (``dashboard/computer_use_live_hub.py``): thread, facts, sinks, audit.

A tick runs through the service under the key the session's dispatch named, a frame
leaves as one binary message through the host-owner sender with the shared header, a
state change leaves as a ``computer_use_live`` event, and the audit names the stream and
never the app. The facts come from the keystone and the live config, at most once a
recheck, and the macOS capture consent waits for a model image. The thread is named,
starts on the first watcher, stops once nobody watches, and lets the backend release
what it built as it ends. The chat turn's end (``chat_runner._end_turn_tail``) ends the
turn the driving registry holds open, from the same frame that folds the browser card.
The frame's wire shape is the one codec every live view shares, and the suite's floor
replaces the shared hub and the shared driving registry around every test.

The step tests run :meth:`ComputerUseLiveHub.run_step` on the test's own thread with a
fake clock and an injected wait; only the thread tests start the real thread, and they
wait on its exit with a bound.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from contextvars import Context
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from chat_regenerate_cov80_helpers import state_fixture  # noqa: F401
from chat_runner_coverage_helpers import _complete
from chat_runner_coverage_helpers import _drive as _run_turn
from chat_runner_coverage_helpers import _runner_state

from kiro_crew import live_frames
from kiro_crew.browser_harness import screencast as browser_screencast
from kiro_crew.computer_use import desktop_agent
from kiro_crew.computer_use import live_source as ls
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.types import AppRef, SnapshotRequest
from kiro_crew.config.sections import ComputerUseLiveConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import computer_use_live_hub as hub_mod
from kiro_crew.live_frames import decode_frame
from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

JPEG = b"\xff\xd8\xff\xe0" + b"j" * 40
APP = AppRef(name="TextEdit", pid=UNALLOCATABLE_PID, bundle_id="com.apple.TextEdit", window_id=7)
BUDGET = SnapshotRequest(max_nodes=500, want_image=False)
#: The bound on each join of the hub's thread.
SIGNAL_TIMEOUT_S = 10.0


class Clock:
    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now


class StreamingBackend:
    """A backend as the hub reads it: its own ``live_frame``, so it streams."""

    def __init__(self, *, needs_consent: bool = False) -> None:
        self.live_capture_needs_consent = needs_consent

    def live_frame(self, app: AppRef, req: SnapshotRequest) -> Any:
        raise AssertionError("the hub asks the service for a frame, never the backend")

    def live_streams_here(self) -> bool:
        return True


class Service:
    """``ComputerUseService`` as the hub uses it: ``backend`` and ``live_frame``."""

    def __init__(self, *, needs_consent: bool = False, raises: bool = False) -> None:
        self.backend: Any = StreamingBackend(needs_consent=needs_consent)
        self.calls: list[dict[str, Any]] = []
        self.raises = raises

    def live_frame(self, app: AppRef, req: SnapshotRequest, **kw: Any) -> ls.LiveFrame:
        self.calls.append({"app": app, "req": req, **kw})
        if self.raises:
            raise RuntimeError("native fault")
        return ls.LiveFrame(jpeg=JPEG, width=640, height=400, fingerprint="f1")


class Wire:
    """The two host-owner senders, recording what each was handed on the loop."""

    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.arrived = asyncio.Event()

    async def publish(self, msg_type: str, data: dict[str, Any]) -> int:
        self.events.append((msg_type, data))
        self.arrived.set()
        return 1

    async def send_frame(self, payload: bytes) -> int:
        self.frames.append(payload)
        self.arrived.set()
        return 1

    async def settle(self, until: Any) -> None:
        async def wait() -> None:
            while not until():
                self.arrived.clear()
                await self.arrived.wait()

        await finished(wait(), "the sink to record the awaited state")


class Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kw: Any) -> None:
        self.rows.append(kw)


@pytest.fixture
def facts_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_mod, "computer_use_on", lambda: True)
    monkeypatch.setattr(
        hub_mod, "live_setting", lambda: ComputerUseLiveConfig(enabled=True, max_fps=5)
    )


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> Audit:
    rows = Audit()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: rows)
    return rows


def _hub(service: Service, clock: Clock | None = None, waits: list | None = None):
    clock = clock or Clock()
    registry = ls.DrivingRegistry(clock=clock)
    registry.set_key_fold(lambda key: key.removeprefix("dashboard:"))
    ids = iter(f"s{n}" for n in range(1, 100))
    hub = hub_mod.ComputerUseLiveHub(
        registry=registry,
        service=lambda: service,
        clock=clock,
        new_stream_id=lambda: next(ids),
        wait=(waits.append if waits is not None else lambda _s: None),
    )
    return hub, registry, clock


def _drive(registry: ls.DrivingRegistry, key: str = "dashboard:chat-1") -> None:
    registry.dispatch_started(key, agent="agent-a", scope_app="")
    registry.target_published(key, APP, BUDGET, had_image=True)
    registry.dispatch_ended(key)


async def _bound(wire: Wire, hub: hub_mod.ComputerUseLiveHub) -> None:
    hub.bind(wire.publish, wire.send_frame)
    hub._remember_loop()


class TestATick:
    @pytest.mark.asyncio
    async def test_a_sub_agents_frame_names_its_run_and_its_follow_ups_names_that_one(
        self, facts_on, audit
    ) -> None:
        """Both runs have one session, so the key says nothing of which one it is."""
        wire = Wire()
        hub, registry, clock = _hub(Service())
        await _bound(wire, hub)
        for run in ("d1", "f1"):
            registry.turn_began("subagent:d1")
            registry.dispatch_started("subagent:d1", run=run)
            registry.target_published("subagent:d1", APP, BUDGET, had_image=True)
            registry.dispatch_ended("subagent:d1")
            clock.now += 1
            hub.source.set_visible("subagent:d1", True, run, run)
            assert hub.run_step(threading.Event())
        await wire.settle(lambda: len(wire.frames) == 2)
        headers = [decode_frame(frame)[0] for frame in wire.frames]
        assert [(h["session_key"], h["run"]) for h in headers] == [
            ("subagent:d1", "d1"),
            ("subagent:d1", "f1"),
        ]
        assert headers[0]["stream"] != headers[1]["stream"]

    @pytest.mark.asyncio
    async def test_a_frame_leaves_through_the_host_owner_sender_with_the_shared_header(
        self, facts_on, audit
    ) -> None:
        service, wire = Service(), Wire()
        hub, registry, _clock = _hub(service)
        await _bound(wire, hub)
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        assert hub.run_step(threading.Event())
        await wire.settle(lambda: wire.frames)
        header, jpeg = decode_frame(wire.frames[0])
        assert header == {
            "type": "computer_use_live_frame",
            "session_key": "chat-1",
            "stream": "s1",
            "seq": 1,
            "w": 640,
            "h": 400,
            "app": "TextEdit",
        }
        assert jpeg == JPEG
        # The service is asked under the key the dispatch named, at the first rung.
        (call,) = service.calls
        assert (call["session_key"], call["agent"], call["app"]) == (
            "dashboard:chat-1",
            "agent-a",
            APP,
        )
        assert call["req"] == ls.rung_request(BUDGET, ls.LIVE_RUNGS[0])

    @pytest.mark.asyncio
    async def test_the_header_app_is_bounded_to_the_relays_charset(self, facts_on, audit) -> None:
        service, wire = Service(), Wire()
        hub, registry, _clock = _hub(service)
        await _bound(wire, hub)
        odd = AppRef(name="Notes\n<b>bold</b>", pid=UNALLOCATABLE_PID, window_id=9)
        registry.dispatch_started("chat-1")
        registry.target_published("chat-1", odd, BUDGET, had_image=True)
        registry.dispatch_ended("chat-1")
        hub.source.set_visible("chat-1", True)
        hub.run_step(threading.Event())
        await wire.settle(lambda: wire.frames)
        assert decode_frame(wire.frames[0])[0]["app"] == ""

    @pytest.mark.asyncio
    async def test_the_state_event_goes_through_the_host_owner_publisher(
        self, facts_on, audit
    ) -> None:
        service, wire = Service(), Wire()
        hub, registry, _clock = _hub(service)
        await _bound(wire, hub)
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        hub.run_step(threading.Event())
        await wire.settle(lambda: wire.events)
        assert wire.events[0] == (
            "computer_use_live",
            {"session_key": "chat-1", "stream": "s1", "state": "live", "reason": ""},
        )

    @pytest.mark.asyncio
    async def test_a_capture_that_raises_pauses_the_stream_and_sends_no_frame(
        self, facts_on, audit
    ) -> None:
        service, wire = Service(raises=True), Wire()
        hub, registry, _clock = _hub(service)
        await _bound(wire, hub)
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        assert hub.run_step(threading.Event())
        await wire.settle(lambda: len(wire.events) >= 2)
        assert wire.events[-1][1]["state"] == "paused"
        assert wire.events[-1][1]["reason"] == ls.REASON_WINDOW_UNAVAILABLE
        assert wire.frames == []

    def test_an_unbound_hub_sends_nothing_and_does_not_raise(self, facts_on, audit) -> None:
        hub, registry, _clock = _hub(Service())
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        assert hub.run_step(threading.Event())

    def test_a_set_stop_ends_the_loop_before_any_step(self, facts_on) -> None:
        service = Service()
        hub, registry, _clock = _hub(service)
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        stop = threading.Event()
        stop.set()
        assert hub.run_step(stop) is False
        assert service.calls == []


class TestManyStreams:
    @pytest.mark.asyncio
    async def test_two_watched_sessions_take_turns_on_the_one_thread(self, facts_on, audit) -> None:
        service, wire = Service(), Wire()
        hub, registry, clock = _hub(service)
        await _bound(wire, hub)
        for key in ("chat-1", "chat-2"):
            _drive(registry, f"dashboard:{key}")
            hub.source.set_visible(key, True)
        assert hub.run_step(threading.Event())
        clock.now += 1.0
        assert hub.run_step(threading.Event())
        # One capture per step, each under the key its own dispatch named.
        assert [call["session_key"] for call in service.calls] == [
            "dashboard:chat-1",
            "dashboard:chat-2",
        ]
        await wire.settle(lambda: len(wire.frames) >= 2)
        headers = [decode_frame(frame)[0] for frame in wire.frames]
        assert [(h["session_key"], h["stream"]) for h in headers] == [
            ("chat-1", "s1"),
            ("chat-2", "s2"),
        ]


class TestAHeldTick:
    @pytest.mark.asyncio
    async def test_the_other_chat_waits_until_its_own_next_tick_and_then_reads_live(
        self, facts_on, audit
    ) -> None:
        service, wire = Service(), Wire()
        armed: list[tuple[float, Any]] = []
        clock = Clock()
        registry = ls.DrivingRegistry(clock=clock)
        ids = iter(f"s{n}" for n in range(1, 100))
        hub = hub_mod.ComputerUseLiveHub(
            registry=registry,
            service=lambda: service,
            clock=clock,
            new_stream_id=lambda: next(ids),
            wait=lambda _s: None,
            later=lambda delay, call: armed.append((delay, call)),
        )
        await _bound(wire, hub)
        for key in ("chat-1", "chat-2"):
            _drive(registry, key)
            hub.source.set_visible(key, True)
        assert hub.run_step(threading.Event())
        clock.now += 1.0
        assert hub.run_step(threading.Event())
        # Every tick it hands out, the hub asks again just past the bound.
        assert [delay for delay, _call in armed] == [hub_mod.HELD_CHECK_SECS] * 2
        assert hub_mod.HELD_CHECK_SECS > ls.LIVE_SLOW_CALL_SECS
        clock.now += 10.0
        _drive(registry, "chat-1")
        _drive(registry, "chat-2")

        captured: list[str] = []

        def held_capture(app: AppRef, req: SnapshotRequest, **kw: Any) -> ls.LiveFrame:
            captured.append(kw["session_key"])
            if len(captured) == 1:
                # chat-1's window does not answer: the armed check runs while it holds
                # the thread.
                clock.now += ls.LIVE_SLOW_CALL_SECS + 0.2
                armed[-1][1]()
            return ls.LiveFrame(jpeg=JPEG + b"2", width=640, height=400, fingerprint="f2")

        service.live_frame = held_capture  # type: ignore[method-assign]
        assert hub.run_step(threading.Event())

        def states(key: str) -> list[tuple[str, str]]:
            return [
                (data["state"], data["reason"])
                for _t, data in wire.events
                if data["session_key"] == key
            ]

        await wire.settle(lambda: ("ended", ls.REASON_STALLED) in states("chat-1"))
        assert states("chat-2")[-1] == ("paused", ls.REASON_ANOTHER_WINDOW)
        # chat-1's tick returned, but chat-2's picture has not changed: it still waits.
        sent = len(wire.frames)
        assert hub.run_step(threading.Event())
        assert captured == ["chat-1"]
        assert states("chat-2")[-1] == ("paused", ls.REASON_ANOTHER_WINDOW)
        # Its own next tick, once the shared gap ends, brings a frame and live again.
        clock.now += ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY
        assert hub.run_step(threading.Event())
        assert captured == ["chat-1", "chat-2"]
        await wire.settle(lambda: len(wire.frames) > sent)
        assert states("chat-2")[-2:] == [("paused", ls.REASON_ANOTHER_WINDOW), ("live", "")]
        assert states("chat-1")[-1] == ("ended", ls.REASON_STALLED)

    @pytest.mark.asyncio
    async def test_a_capture_that_returns_at_its_deadline_still_tells_the_other_chat(
        self, facts_on, audit
    ) -> None:
        service, wire = Service(), Wire()
        armed: list[tuple[float, Any]] = []
        clock = Clock()
        registry = ls.DrivingRegistry(clock=clock)
        ids = iter(f"s{n}" for n in range(1, 100))
        hub = hub_mod.ComputerUseLiveHub(
            registry=registry,
            service=lambda: service,
            clock=clock,
            new_stream_id=lambda: next(ids),
            wait=lambda _s: None,
            later=lambda delay, call: armed.append((delay, call)),
        )
        await _bound(wire, hub)
        for key in ("chat-1", "chat-2"):
            _drive(registry, key)
            hub.source.set_visible(key, True)
        assert hub.run_step(threading.Event())
        clock.now += 1.0
        assert hub.run_step(threading.Event())
        clock.now += 10.0
        _drive(registry, "chat-1")
        _drive(registry, "chat-2")

        def deadline_capture(app: AppRef, req: SnapshotRequest, **kw: Any) -> ls.LiveFrame:
            # The Linux tick's own deadline is the bound: it returns just past it, before
            # the check the hub armed at HELD_CHECK_SECS runs.
            clock.now += ls.LIVE_SLOW_CALL_SECS + 0.003
            return ls.held(ls.REASON_WINDOW_UNAVAILABLE)

        service.live_frame = deadline_capture  # type: ignore[method-assign]
        assert hub.run_step(threading.Event())

        def states(key: str) -> list[tuple[str, str]]:
            return [
                (data["state"], data["reason"])
                for _t, data in wire.events
                if data["session_key"] == key
            ]

        await wire.settle(lambda: ("ended", ls.REASON_STALLED) in states("chat-1"))
        await wire.settle(lambda: states("chat-2")[-1] == ("paused", ls.REASON_ANOTHER_WINDOW))
        # The armed check runs after the return and finds no tick out.
        told = len(wire.events)
        armed[-1][1]()
        assert len(wire.events) == told

    @pytest.mark.asyncio
    async def test_a_tick_that_yields_to_a_model_call_tells_its_chat_it_waits(
        self, facts_on, audit
    ) -> None:
        service, wire = Service(), Wire()
        hub, registry, clock = _hub(service)
        await _bound(wire, hub)
        _drive(registry, "dashboard:chat-1")
        hub.source.set_visible("chat-1", True)
        service.live_frame = lambda *_a, **_kw: ls.LiveFrame(yielded=True)  # type: ignore[method-assign]
        assert hub.run_step(threading.Event())

        def states() -> list[tuple[str, str]]:
            return [(data["state"], data["reason"]) for _t, data in wire.events]

        await wire.settle(lambda: states()[-1:] == [("paused", ls.REASON_ANOTHER_WINDOW)])
        assert states() == [("live", ""), ("paused", ls.REASON_ANOTHER_WINDOW)]
        assert wire.frames == []

    @pytest.mark.asyncio
    async def test_the_check_runs_on_the_event_loop_off_the_stream_thread(self, facts_on) -> None:
        hub, _registry, _clock = _hub(Service())
        hub._remember_loop()
        ran: list[int] = []
        done = asyncio.Event()
        loop = asyncio.get_running_loop()

        def check() -> None:
            ran.append(threading.get_ident())
            loop.call_soon(done.set)

        await asyncio.to_thread(hub._call_later, 0.0, check)
        await finished(done.wait(), "the held check to run on the loop")
        assert ran == [threading.get_ident()]

    def test_with_no_loop_known_nothing_is_armed(self, facts_on) -> None:
        hub, _registry, _clock = _hub(Service())
        hub._call_later(0.0, lambda: pytest.fail("ran with no loop"))


class TestTheAudit:
    @pytest.mark.asyncio
    async def test_one_record_at_start_and_one_at_stop_never_naming_the_app(
        self, facts_on, audit
    ) -> None:
        service, wire = Service(), Wire()
        hub, registry, clock = _hub(service)
        await _bound(wire, hub)
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        hub.run_step(threading.Event())
        clock.now += 3
        hub.source.set_visible("chat-1", False)
        ops = [row["operation"] for row in audit.rows]
        assert ops == ["computer_use_live_start", "computer_use_live_stop"]
        start, stop = audit.rows
        assert start["resources"] == "stream=s1"
        assert stop["resources"] == "duration_s=3.0 frames=1 reason=not_watched stream=s1"
        for row in audit.rows:
            assert (row["outcome"], row["source"]) == ("ok", "dashboard")
            assert "TextEdit" not in repr(row) and "chat-1" not in repr(row)

    def test_a_failing_audit_never_reaches_the_caller(
        self, facts_on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken() -> Any:
            raise RuntimeError("sel")

        monkeypatch.setattr("kiro_crew.sel.sel", broken)
        hub, registry, _clock = _hub(Service())
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        assert hub.run_step(threading.Event())


class TestTheFacts:
    def test_the_facts_read_the_keystone_and_the_setting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(hub_mod, "computer_use_on", lambda: False)
        monkeypatch.setattr(
            hub_mod, "live_setting", lambda: ComputerUseLiveConfig(enabled=True, max_fps=2)
        )
        hub, _registry, _clock = _hub(Service())
        facts = hub.current_facts()
        assert facts == ls.LiveFacts(
            computer_use_enabled=False,
            live_enabled=True,
            max_fps=2,
            consent_ready=True,
            backend_streams=True,
        )

    def test_the_facts_are_read_at_most_once_a_recheck(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reads: list[int] = []
        monkeypatch.setattr(hub_mod, "computer_use_on", lambda: reads.append(1) or True)
        monkeypatch.setattr(hub_mod, "live_setting", lambda: ComputerUseLiveConfig())
        hub, _registry, clock = _hub(Service())
        assert hub.cached_facts() is None
        hub.current_facts()
        hub.current_facts()
        assert hub.cached_facts() is not None and len(reads) == 1
        clock.now += ls.LIVE_RECHECK_SECS
        assert hub.cached_facts() is None
        hub.current_facts()
        assert len(reads) == 2

    @pytest.mark.parametrize("reason", ["disabled", "not_allowed"])
    def test_a_tick_that_found_computer_use_off_is_newer_than_the_facts(
        self, facts_on, audit, reason: str
    ) -> None:
        # A post after that tick is judged on what is true then, not on the cached "on".
        service = Service()
        hub, registry, _clock = _hub(service)
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        assert hub.run_step(threading.Event())
        assert hub.cached_facts() is not None
        service.live_frame = lambda *_a, **_k: ls.held(reason)  # type: ignore[method-assign]
        _clock.now += 0.5
        hub.source.ack("chat-1", "s1", 1)
        assert hub.run_step(threading.Event())
        assert hub.cached_facts() is None

    def test_a_read_that_began_before_such_a_tick_is_read_again(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hub, _registry, _clock = _hub(Service())
        on = [True, False]

        def enabled() -> bool:
            now = on.pop(0)
            if now:
                hub._facts_are_older()  # the tick returns while this read is under way
            return now

        monkeypatch.setattr(hub_mod, "computer_use_on", enabled)
        monkeypatch.setattr(
            hub_mod, "live_setting", lambda: ComputerUseLiveConfig(enabled=True, max_fps=5)
        )
        assert hub.current_facts().computer_use_enabled is False
        assert on == []

    def test_two_reads_never_overlap(self, facts_on, monkeypatch: pytest.MonkeyPatch) -> None:
        # The later one waits and takes what the earlier one read.
        hub, _registry, _clock = _hub(Service())
        reads: list[bool] = []

        def enabled() -> bool:
            reads.append(hub._facts_reading.locked())
            return True

        monkeypatch.setattr(hub_mod, "computer_use_on", enabled)
        hub._facts_reading.acquire()
        reader = threading.Thread(target=hub.current_facts)
        reader.start()
        assert reads == []
        hub._facts = hub_mod.LiveFacts(True, True, 5, True, True)
        hub._facts_at = _clock()
        hub._facts_reading.release()
        reader.join(SIGNAL_TIMEOUT_S)
        assert not reader.is_alive() and reads == []

    def test_what_keeps_frames_back_is_asked_under_the_calls_own_key(self, facts_on) -> None:
        service = Service()
        asked: list[dict[str, Any]] = []

        def live_block(**kw: Any) -> str:
            asked.append({**kw, "attested": desktop_agent.call_attested(kw["session_key"])})
            return ls.REASON_OBSERVATION_WITHHELD

        service.live_block = live_block  # type: ignore[attr-defined]
        hub, registry, _clock = _hub(service)
        _drive(registry)
        view = registry.view("chat-1")
        assert view is not None
        assert hub._blocked(view) == ls.REASON_OBSERVATION_WITHHELD
        assert asked == [
            {
                "session_key": "dashboard:chat-1",
                "agent": "agent-a",
                "scope_app": "",
                "attested": True,
            }
        ]
        hub.source.set_visible("chat-1", True)
        hub.run_step(threading.Event())
        assert service.calls == []
        # A call whose key no transport attested is judged as it was then.
        registry.dispatch_started("dashboard:chat-1", attested=False)
        view = registry.view("chat-1")
        assert view is not None
        hub._blocked(view)
        assert asked[-1]["attested"] is False
        assert desktop_agent.call_attested("dashboard:chat-1") is True
        del service.live_block  # a service that cannot be asked says nothing
        assert hub._blocked(view) == ""

    @pytest.mark.parametrize("attested", [True, False])
    def test_each_frame_is_judged_under_the_attestation_of_the_last_call(
        self, facts_on, audit, attested: bool
    ) -> None:
        service = Service()
        seen: list[bool] = []

        def live_frame(*_a: Any, session_key: str, **_kw: Any) -> ls.LiveFrame:
            seen.append(desktop_agent.call_attested(session_key))
            return ls.held(ls.REASON_BLANK)

        service.live_frame = live_frame  # type: ignore[method-assign]
        hub, registry, _clock = _hub(service)
        _drive(registry)
        registry.dispatch_started("dashboard:chat-1", attested=attested)
        registry.dispatch_ended("dashboard:chat-1")
        hub.source.set_visible("chat-1", True)
        assert hub.run_step(threading.Event())
        assert seen == [attested]

    @pytest.mark.parametrize("on", [True, False])
    def test_the_policy_is_read_only_while_computer_use_is_off(
        self, on: bool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(hub_mod, "computer_use_on", lambda: on)
        monkeypatch.setattr("kiro_crew.computer_use.enable_state.locked_by_policy", lambda: True)
        hub, _registry, _clock = _hub(Service())
        assert hub.current_facts().computer_use_locked is (not on)

    def test_the_setting_comes_from_the_live_config_snapshot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.config import live as live_config

        live = ComputerUseLiveConfig(enabled=True, max_fps=1)
        snap = SimpleNamespace(computer_use=SimpleNamespace(live=live))
        monkeypatch.setattr(live_config, "snapshot", lambda: snap)
        assert hub_mod.live_setting() is live

    @pytest.mark.parametrize(
        "snapshot",
        [
            lambda: None,
            lambda: SimpleNamespace(computer_use=SimpleNamespace(live={"enabled": True})),
            lambda: 1 / 0,
        ],
    )
    def test_an_unreadable_setting_reads_as_off(
        self, monkeypatch: pytest.MonkeyPatch, snapshot
    ) -> None:
        from kiro_crew.config import live as live_config

        monkeypatch.setattr(live_config, "snapshot", snapshot)
        assert hub_mod.live_setting() == ComputerUseLiveConfig()
        assert hub_mod.live_setting().enabled is False

    def test_an_unreadable_enable_state_reads_as_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kiro_crew.computer_use import enable_state

        def broken() -> bool:
            raise OSError("keystone")

        monkeypatch.setattr(enable_state, "is_enabled", broken)
        assert hub_mod.computer_use_on() is False

    def test_the_enable_state_is_the_keystones(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        assert hub_mod.computer_use_on() is False
        (tmp_path / "computer_use.json").write_text('{"enabled": true}', encoding="utf-8")
        assert hub_mod.computer_use_on() is True


class TestStreaming:
    @pytest.mark.parametrize(
        "backend",
        [FakeComputerUseBackend(), SimpleNamespace(), None],
        ids=["inherits_the_seam", "no_live_frame", "none"],
    )
    def test_a_backend_without_a_live_frame_of_its_own_does_not_stream(
        self, facts_on, backend
    ) -> None:
        service = Service()
        service.backend = backend
        hub, _registry, _clock = _hub(service)
        assert hub.current_facts().backend_streams is False

    def test_a_backend_with_its_own_live_frame_streams(self, facts_on) -> None:
        hub, _registry, _clock = _hub(Service())
        assert hub.current_facts().backend_streams is True

    def test_a_backend_that_cannot_be_read_does_not_stream(self, facts_on) -> None:
        class Broken:
            @property
            def backend(self) -> Any:
                raise RuntimeError("no driver")

        hub = hub_mod.ComputerUseLiveHub(registry=ls.DrivingRegistry(), service=Broken)
        assert hub.current_facts().backend_streams is False

    @pytest.mark.asyncio
    async def test_a_backend_that_does_not_stream_tells_the_panel_once_and_audits_nothing(
        self, facts_on, audit
    ) -> None:
        service, wire = Service(), Wire()
        service.backend = FakeComputerUseBackend()
        hub, registry, clock = _hub(service)
        await _bound(wire, hub)
        hub.source.set_visible("chat-1", True)
        for _ in range(3):
            _drive(registry)
            assert hub.run_step(threading.Event())
            clock.now += ls.LIVE_RECHECK_SECS
        await wire.settle(lambda: wire.events)
        assert wire.events == [
            (
                "computer_use_live",
                {"session_key": "chat-1", "stream": "", "state": "ended", "reason": "unsupported"},
            )
        ]
        assert service.calls == [] and audit.rows == []

    @pytest.mark.parametrize(
        "env",
        [{"WAYLAND_DISPLAY": "wayland-0"}, {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":97"}],
        ids=["wa", "wx"],
    )
    @pytest.mark.asyncio
    async def test_a_wayland_route_opens_no_stream_and_writes_no_start_or_stop(
        self, facts_on, audit, env: dict[str, str]
    ) -> None:
        service, wire = Service(), Wire()
        service.backend = LinuxBackend(env=env)
        hub, registry, clock = _hub(service)
        await _bound(wire, hub)
        hub.source.set_visible("chat-1", True)
        for _ in range(3):
            _drive(registry)
            assert hub.run_step(threading.Event())
            clock.now += ls.LIVE_RECHECK_SECS
        await wire.settle(lambda: wire.events)
        assert wire.events == [
            (
                "computer_use_live",
                {"session_key": "chat-1", "stream": "", "state": "ended", "reason": "unsupported"},
            )
        ]
        assert service.calls == [] and audit.rows == []

    @pytest.mark.asyncio
    async def test_an_x_route_still_streams(self, facts_on, audit) -> None:
        service, wire = Service(), Wire()
        service.backend = LinuxBackend(env={"DISPLAY": ":97"})
        hub, registry, _clock = _hub(service)
        assert hub.current_facts().backend_streams is True
        await _bound(wire, hub)
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        hub.run_step(threading.Event())
        assert [row["operation"] for row in audit.rows] == ["computer_use_live_start"]
        assert len(service.calls) == 1

    @pytest.mark.parametrize("answer", [False, RuntimeError("no session")], ids=["no", "raises"])
    def test_a_backend_that_says_it_does_not_stream_here_does_not_stream(
        self, facts_on, answer: Any
    ) -> None:
        class NotHere(StreamingBackend):
            def live_streams_here(self) -> bool:
                if isinstance(answer, Exception):
                    raise answer
                return answer

        service = Service()
        service.backend = NotHere()
        hub, _registry, _clock = _hub(service)
        assert hub.current_facts().backend_streams is False


class TestConsent:
    def test_no_backend_that_ships_asks_for_consent_yet(self) -> None:
        assert ComputerUseBackend.live_capture_needs_consent is False
        assert FakeComputerUseBackend.live_capture_needs_consent is False

    def test_a_backend_that_needs_consent_waits_for_a_model_image(self, facts_on) -> None:
        hub, registry, clock = _hub(Service(needs_consent=True))
        assert hub.current_facts().consent_ready is False
        registry.dispatch_started("chat-1")
        registry.target_published("chat-1", APP, BUDGET, had_image=False)
        clock.now += ls.LIVE_RECHECK_SECS
        assert hub.current_facts().consent_ready is False
        registry.target_published("chat-1", APP, BUDGET, had_image=True)
        clock.now += ls.LIVE_RECHECK_SECS
        assert hub.current_facts().consent_ready is True

    def test_a_backend_that_cannot_be_read_is_not_ready(self, facts_on) -> None:
        class Broken:
            @property
            def backend(self) -> Any:
                raise RuntimeError("no driver")

        hub = hub_mod.ComputerUseLiveHub(registry=ls.DrivingRegistry(), service=Broken)
        assert hub.current_facts().consent_ready is False

    def test_a_backend_without_the_attribute_is_not_ready(self, facts_on) -> None:
        service = Service()
        service.backend = SimpleNamespace()
        hub, _registry, _clock = _hub(service)
        assert hub.current_facts().consent_ready is False


class TestTheThread:
    @pytest.mark.asyncio
    async def test_the_first_watcher_starts_the_named_thread_and_it_stops_once_unwatched(
        self, facts_on, audit
    ) -> None:
        # A frozen clock: a watch never times out, so only the test's own posts can
        # make the thread idle and clear its handle between two reads.
        clock = Clock()
        hub = hub_mod.ComputerUseLiveHub(
            registry=ls.DrivingRegistry(clock=clock), service=Service, clock=clock
        )
        hub.set_visible("chat-1", True)
        thread = hub._thread
        assert thread is not None and thread.is_alive()
        assert (thread.name, thread.daemon) == (hub_mod.THREAD_NAME, True)
        # A second watcher, or a heartbeat, reuses the running thread.
        hub.set_visible("chat-2", True)
        assert hub._thread is thread
        hub.set_visible("chat-1", False)
        hub.set_visible("chat-2", False)
        await asyncio.to_thread(thread.join, SIGNAL_TIMEOUT_S)
        assert not thread.is_alive()
        assert hub._thread is None
        # The next watcher starts a new one.
        hub.set_visible("chat-1", True)
        second = hub._thread
        assert second is not None and second is not thread
        hub.close()
        await asyncio.to_thread(second.join, SIGNAL_TIMEOUT_S)
        assert not second.is_alive()

    @pytest.mark.asyncio
    async def test_close_ends_the_stream_and_the_thread(self, facts_on, audit) -> None:
        clock = Clock()
        registry = ls.DrivingRegistry(clock=clock)
        hub = hub_mod.ComputerUseLiveHub(registry=registry, service=Service, clock=clock)
        _drive(registry, "chat-1")
        registry.dispatch_started("chat-1")
        hub.set_visible("chat-1", True)
        thread = hub._thread
        assert thread is not None
        hub.close()
        await asyncio.to_thread(thread.join, SIGNAL_TIMEOUT_S)
        assert not thread.is_alive()
        # Whether or not the thread started a stream before close, none runs now.
        ops = [row["operation"] for row in audit.rows]
        assert ops.count("computer_use_live_start") == ops.count("computer_use_live_stop")

    def test_a_step_that_was_reading_its_facts_when_close_ran_ends_what_it_started(
        self, facts_on, audit, monkeypatch
    ) -> None:
        hub, registry, _clock = _hub(Service())
        _drive(registry)
        hub.source.set_visible("chat-1", True)
        setting = hub_mod.live_setting

        def read_while_closing() -> ComputerUseLiveConfig:
            hub.close()
            return setting()

        # The step reads its facts after its stop check and before it takes the
        # source's lock; close() runs there.
        monkeypatch.setattr(hub_mod, "live_setting", read_while_closing)
        assert hub.run_step(hub._stop) is False
        ops = [row["operation"] for row in audit.rows]
        assert ops == ["computer_use_live_start", "computer_use_live_stop"]

    def test_an_ending_thread_lets_the_backend_release_it_on_that_thread(
        self, facts_on, monkeypatch
    ) -> None:
        released: list[str] = []
        service = Service()
        service.backend = SimpleNamespace(
            live_capture_needs_consent=False,
            live_thread_done=lambda: released.append(threading.current_thread().name),
        )
        hub, _registry, _clock = _hub(service)
        # Nothing is watched, so the thread's first step ends it and clears its handle:
        # that step waits until the test has read the handle.
        handle_read = threading.Event()
        first_step = hub.run_step

        def step_after_the_read(stop: threading.Event) -> bool:
            handle_read.wait(SIGNAL_TIMEOUT_S)
            return first_step(stop)

        monkeypatch.setattr(hub, "run_step", step_after_the_read)
        hub._ensure_thread()
        thread = hub._thread
        handle_read.set()
        try:
            assert thread is not None
            thread.join(SIGNAL_TIMEOUT_S)
            assert not thread.is_alive()
            # The idle exit cleared the handle on its way out.
            assert hub._thread is None
            assert released == [hub_mod.THREAD_NAME]
        finally:
            hub.close()

    def test_a_thread_that_failed_still_releases_and_a_failed_release_stays_inside(
        self, facts_on, monkeypatch
    ) -> None:
        calls: list[str] = []

        def release() -> None:
            calls.append("release")
            raise OSError("apartment gone")

        def step(stop: threading.Event) -> bool:
            raise RuntimeError("tick")

        service = Service()
        service.backend = SimpleNamespace(
            live_capture_needs_consent=False, live_thread_done=release
        )
        hub, _registry, _clock = _hub(service)
        monkeypatch.setattr(hub, "run_step", step)
        hub._run(threading.Event())
        assert calls == ["release"]

    def test_each_tab_watches_under_its_own_client_id(self, facts_on) -> None:
        hub, _registry, _clock = _hub(Service())
        monkey_thread: list[bool] = []
        hub._ensure_thread = lambda: monkey_thread.append(True)  # type: ignore[method-assign]
        hub.set_visible("chat-1", True, "tab-a")
        hub.set_visible("chat-1", True, "tab-b")
        hub.set_visible("chat-1", False, "tab-a")
        assert not hub.source.idle()
        hub.set_visible("chat-1", False, "tab-b")
        assert hub.source.idle()
        assert monkey_thread == [True, True]

    def test_a_watcher_keeps_the_thread_it_raced(self, facts_on) -> None:
        hub, _registry, _clock = _hub(Service())
        hub.source.set_visible("chat-1", True)
        assert hub._release_thread() is False
        hub.source.set_visible("chat-1", False)
        assert hub._release_thread() is True

    def test_a_waiting_step_waits_on_the_source(self, facts_on) -> None:
        waits: list[float] = []
        hub, _registry, _clock = _hub(Service(), waits=waits)
        hub.source.set_visible("chat-1", True)
        assert hub.run_step(threading.Event()) is True
        assert waits == [ls.LIVE_RECHECK_SECS]

    def test_an_idle_step_ends_the_loop(self, facts_on) -> None:
        waits: list[float] = []
        hub, _registry, _clock = _hub(Service(), waits=waits)
        assert hub.run_step(threading.Event()) is False
        assert waits == []


def test_the_shared_hub_is_one_instance() -> None:
    assert hub_mod.get_computer_use_live_hub() is hub_mod.get_computer_use_live_hub()


# ── the chat turn's end ──


@pytest.fixture(name="shared_registry")
def shared_registry_fixture(monkeypatch: pytest.MonkeyPatch) -> ls.DrivingRegistry:
    from kiro_crew.dashboard.state import _normalize_slot_key

    fresh = ls.DrivingRegistry()
    fresh.set_key_fold(_normalize_slot_key)
    monkeypatch.setattr(ls, "_shared_driving", fresh)
    return fresh


def _turn_exit(*, depth: int, monitor_wake: bool, reached_provider: bool):
    turn_exit = chat_runner._TurnExit()
    turn_exit.depth = depth
    turn_exit.monitor_wake = monitor_wake
    turn_exit.reached_provider = reached_provider
    return turn_exit


class TestTheChatTurnsEnd:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "depth,monitor_wake,reached_provider,ends",
        [
            pytest.param(0, False, True, True, id="top_level_turn"),
            pytest.param(1, False, True, True, id="prompts_get_reentry"),
            pytest.param(1, True, True, True, id="monitor_wake_that_reached_the_provider"),
            pytest.param(1, True, False, False, id="monitor_wake_its_gates_refused"),
        ],
    )
    async def test_the_frame_that_ends_the_turn_ends_the_streams_turn(
        self, state, shared_registry, depth, monitor_wake, reached_provider, ends
    ) -> None:
        slot = state.get_or_create_slot("s1")
        turn = shared_registry.dispatch_started(slot.key)
        turn_exit = _turn_exit(
            depth=depth, monitor_wake=monitor_wake, reached_provider=reached_provider
        )
        turn_exit.live_turn = ls.TurnRecord(slot.key, turn)
        with patch.object(chat_runner, "_hand_off_queue", new=AsyncMock()):
            await chat_runner._end_turn_tail(state, slot, turn_exit)
        assert shared_registry.view(slot.key).turn_open is (not ends)

    @pytest.mark.asyncio
    async def test_a_wake_queued_while_the_runner_still_reads_its_own_events_goes_on(
        self, tmp_path, shared_registry
    ) -> None:
        """Through the real runner. The engine's wake starts, and reaches a window, before
        the runner has read the last text of its own turn."""
        state, client = _runner_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        wake = SimpleNamespace()

        async def stream(*_a: Any, **_k: Any):
            ls.prompt_began("dashboard:s1")
            _drive(shared_registry, slot.key)
            # The reader task has a context of its own.
            Context().run(ls.wake_began, "dashboard:s1", wake)
            _drive(shared_registry, slot.key)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="All done.")
            yield _complete()

        client.stream = stream
        await _run_turn(state, slot)
        view = shared_registry.view(slot.key)
        assert view.turn_open and view.turn == wake.live_turn

    @pytest.mark.asyncio
    @pytest.mark.parametrize("wake", [False, True], ids=["prompt", "wake"])
    async def test_the_runners_end_ends_its_own_turn(self, tmp_path, shared_registry, wake) -> None:
        state, client = _runner_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        frame = SimpleNamespace()
        if wake:
            Context().run(ls.wake_began, "dashboard:s1", frame)

        async def stream(*_a: Any, **_k: Any):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Before it starts.")
            if wake:
                ls.own_turn("dashboard:s1", frame)
            else:
                ls.prompt_began("dashboard:s1")
            # A helper of this task prompts a session of its own.
            ls.prompt_began("dashboard:another")
            _drive(shared_registry, slot.key)
            yield _complete()

        client.stream = stream
        await _run_turn(state, slot)
        assert not shared_registry.view(slot.key).turn_open

    @pytest.mark.asyncio
    async def test_the_end_of_a_chat_linked_to_a_channel_ends_the_channels_turn(
        self, tmp_path, shared_registry
    ) -> None:
        """Its prompt and its calls carry the channel's key, not the slot's."""
        state, client = _runner_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        slot.linked_session_key = channel = "slack:1700000000.000100"

        async def stream(*_a: Any, **_k: Any):
            ls.prompt_began(channel)
            _drive(shared_registry, channel)
            yield _complete()

        client.stream = stream
        await _run_turn(state, slot)
        assert not shared_registry.view(channel).turn_open

    @pytest.mark.asyncio
    async def test_a_runner_that_started_no_turn_ends_none(self, tmp_path, shared_registry) -> None:
        state, client = _runner_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        _drive(shared_registry, slot.key)

        async def stream(*_a: Any, **_k: Any):
            yield _complete()

        client.stream = stream
        await _run_turn(state, slot)
        assert shared_registry.view(slot.key).turn_open

    @pytest.mark.asyncio
    async def test_a_failing_registry_never_fails_the_hand_off(self, state, monkeypatch) -> None:
        class Broken(ls.DrivingRegistry):
            def turn_ended(self, session_key: str, **_: Any) -> None:
                raise RuntimeError("registry")

        monkeypatch.setattr(ls, "_shared_driving", Broken())
        slot = state.get_or_create_slot("s1")
        hand_off = AsyncMock()
        with patch.object(chat_runner, "_hand_off_queue", new=hand_off):
            turn_exit = _turn_exit(depth=0, monitor_wake=False, reached_provider=True)
            turn_exit.live_turn = ls.TurnRecord(slot.key, 1)
            await chat_runner._end_turn_tail(state, slot, turn_exit)
        hand_off.assert_awaited()


# ── the shared wire shape ──


def test_the_browser_relay_reexports_the_one_codec() -> None:
    assert browser_screencast.encode_frame is live_frames.encode_frame
    assert browser_screencast.decode_frame is live_frames.decode_frame
    assert "encode_frame" in browser_screencast.__all__
    assert "decode_frame" in browser_screencast.__all__


def test_a_view_header_keeps_the_common_fields_first_then_its_own() -> None:
    header = live_frames.frame_header("other_view", "chat-1", "s9", 3, 640, 400, app="Notes")
    assert list(header) == ["type", "session_key", "stream", "seq", "w", "h", "app"]
    blob = live_frames.encode_frame(header, b"\xff\xd8jpeg")
    decoded, jpeg = live_frames.decode_frame(blob)
    assert decoded == {
        "type": "other_view",
        "session_key": "chat-1",
        "stream": "s9",
        "seq": 3,
        "w": 640,
        "h": 400,
        "app": "Notes",
    }
    assert jpeg == b"\xff\xd8jpeg"


def test_the_browser_header_is_built_from_the_common_fields() -> None:
    header = browser_screencast.frame_header("chat-1", 7, 1280, 768, [[1, 2, 3, 4]], "s1")
    assert header == live_frames.frame_header(
        "browser_frame", "chat-1", "s1", 7, 1280, 768, mask=[[1, 2, 3, 4]]
    )
    assert list(header)[-1] == "mask"


def test_a_header_one_byte_over_the_cap_is_refused() -> None:
    blob = (live_frames.MAX_HEADER_BYTES + 1).to_bytes(4, "big") + b"{" * 8
    with pytest.raises(ValueError):
        live_frames.decode_frame(blob)


# ── the test floor ──
#
# The shared hub and the shared driving registry live for the process, so the suite's
# floor (``_fresh_computer_use_driver_runtime`` in
# ``test/conftest_resets_computer_use.py``) replaces both around every test. These drive
# that guard directly.


def _live_state_guard() -> Any:
    from conftest_resets_computer_use import _fresh_computer_use_driver_runtime

    return _fresh_computer_use_driver_runtime()


def _run_out(guard: Any) -> None:
    for _ in guard:
        pass


def test_the_floor_closes_and_drops_the_shared_hub_before_and_after_a_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    earlier = hub_mod.get_computer_use_live_hub()
    closed: list[str] = []
    monkeypatch.setattr(earlier, "close", lambda: closed.append("earlier"))
    guard = _live_state_guard()
    next(guard)
    assert closed == ["earlier"]
    assert hub_mod._hub is None
    during = hub_mod.get_computer_use_live_hub()
    assert during is not earlier
    monkeypatch.setattr(during, "close", lambda: closed.append("during"))
    _run_out(guard)
    assert closed == ["earlier", "during"]
    assert hub_mod._hub is None


def test_the_floor_gives_every_test_an_empty_driving_registry() -> None:
    earlier = ls.driving()
    earlier.set_key_fold(str.upper)
    earlier.target_published("chat-1", APP, BUDGET, had_image=True)
    guard = _live_state_guard()
    next(guard)
    during = ls.driving()
    assert during is not earlier
    assert during.any_model_image() is False
    assert during.view("chat-1") is None
    during.dispatch_started("chat-1")
    assert during.view("chat-1").session_key == "chat-1"
    _run_out(guard)
    assert ls.driving() is not during
    assert ls.driving().view("chat-1") is None


def test_the_floor_never_imports_the_live_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    # A None entry makes an import in this window raise instead of building a second
    # module, and monkeypatch puts the real modules back at teardown.
    monkeypatch.setitem(sys.modules, "kiro_crew.dashboard.computer_use_live_hub", None)
    monkeypatch.setitem(sys.modules, "kiro_crew.computer_use.live_source", None)
    _run_out(_live_state_guard())
    assert sys.modules["kiro_crew.dashboard.computer_use_live_hub"] is None
    assert sys.modules["kiro_crew.computer_use.live_source"] is None
