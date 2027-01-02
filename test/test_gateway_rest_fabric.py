"""The interpreter-lock probe rests while the gateway has nothing to do, and work ends the rest.

The probe is driven through its real ``_run`` in a world with one clock: its look, its rest,
the loop's heartbeat and the gateway's own work all pass that clock's time, so a test reads
at which moment the probe looked. The real thread and the real event have their own tests at
the end of that part, and the places that tell the probe about work come last.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import sys
import threading
import time as real_time
import types
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest
from dashboard_state_ws_helpers import (  # noqa: F401 -- fixtures are requested by name
    state_fixture,
    sync_event_loop,
)
from test_channel_prompt_busy import FakeSessions

from kiro_crew import agent_budget
from kiro_crew import gateway_rest_fabric as rest
from kiro_crew import perf_sampler, platform_compat
from kiro_crew.channel import ChannelManager, run_channel_agent
from kiro_crew.diag import threads as dt
from kiro_crew.diag.recorder import HEARTBEAT_SECS
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished, wait_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The pause between two looks at the probe's full rate: the look's own sleep.
FULL = dt.PROBE_SLEEP_SECONDS
#: The pause between two looks of a resting probe: twice a second.
RESTING = 0.5


class _World:
    """One clock for a probe, the loop that beats for it and the gateway it belongs to."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.began = self.now
        #: When each look began, in seconds since the world did.
        self.looks: list[float] = []
        #: When each stall was recorded, and the silence it reports.
        self.stalls: list[tuple[float, float]] = []
        #: What a look's own sleep, and a rest that runs out, take longer than asked.
        self.look_late = self.rest_late = 0.0
        self.state = types.SimpleNamespace(_ws_clients=[], _sse_queues=[], channel_manager=None)
        self.budget = types.SimpleNamespace(busy=False)
        self._due: list[tuple[float, int, Callable[[], object]]] = []
        self._order = itertools.count()
        self._loop_free_at = self._lock_free_at = 0.0
        self.probe = dt._Probe()

    @property
    def elapsed(self) -> float:
        return self.now - self.began

    def at(self, elapsed: float, happen: Callable[[], object]) -> None:
        heapq.heappush(self._due, (self.began + elapsed, next(self._order), happen))

    def block_loop(self, elapsed: float, secs: float) -> None:
        self.at(elapsed, lambda: setattr(self, "_loop_free_at", self.now + secs))

    def hold_lock(self, elapsed: float, secs: float) -> None:
        """One call keeps the interpreter lock, on the loop's thread or on another: no thread
        runs until it returns, and then the probe's, if it waits for the lock, before the loop."""
        self.at(elapsed, lambda: setattr(self, "_lock_free_at", self.now + secs))

    def pass_time(self, secs: float, woken: Callable[[], bool] = lambda: False) -> None:
        """Pass *secs*, letting what is due happen on the way; *woken* ends it early."""
        end = self.now + secs
        while self._due and self._due[0][0] <= end and not woken():
            when, _order, happen = heapq.heappop(self._due)
            self.now = max(self.now, when)
            happen()
        self.now = max(self.now if woken() else end, self._lock_free_at)

    def _look(self, secs: float) -> None:
        self.looks.append(round(self.elapsed, 6))
        self.pass_time(secs + self.look_late)

    def _beat(self) -> None:
        free_at = max(self._loop_free_at, self._lock_free_at)
        if self.now >= free_at:
            self.probe.beat()
            self.at(self.elapsed + HEARTBEAT_SECS, self._beat)
        else:  # the loop is blocked: this beat is due the moment it is free
            self.at(free_at - self.began, self._beat)

    def _stalled(self, kind: str, payload: dict[str, Any]) -> None:
        assert kind == "loop_stall"
        self.stalls.append((round(self.elapsed, 6), payload["drift_ms"]))

    def run(self, secs: float) -> _World:
        """Run the probe's own loop for *secs* of this world."""
        self.probe._emit_event = self._stalled
        self.probe._beat_at = self.now
        self.at(HEARTBEAT_SECS, self._beat)
        self.at(secs, self.probe._stop.set)
        self.probe._run()
        return self

    def pauses(self, start: float, end: float) -> list[float]:
        """The time from each look to the next, for the looks begun from *start* to *end*."""
        seen = [look for look in self.looks if start <= look <= end]
        assert len(seen) > 2, self.looks
        return [round(b - a, 4) for a, b in zip(seen, seen[1:])]


class _Bell(threading.Event):
    """The gateway's work event on a world's clock: waiting for it passes that clock's time."""

    def __init__(self, world: _World) -> None:
        super().__init__()
        self._world = world

    def wait(self, timeout: float | None = None) -> bool:
        assert timeout is not None and timeout > 0, "a rest always has an end"
        self._world.pass_time(timeout + self._world.rest_late, self.is_set)
        return self.is_set()


@pytest.fixture
def make_world(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _World]:
    """Build a world and put its clock in place of the last one's."""

    def make(*, started: bool = True) -> _World:
        world = _World()
        # Each module's own binding, never ``time`` itself: a patch of that would reach every
        # thread of the worker (testing-conventions.md, "Never rebind a stdlib clock").
        clock = {"sleep": world._look, "perf_counter": lambda: world.now, "time": lambda: world.now}
        for module in (dt, rest):
            fake = types.SimpleNamespace(**{**vars(real_time), **clock})
            monkeypatch.setattr(module, "time", fake)
        compat = {**vars(platform_compat), "awake_now": lambda: world.now}
        monkeypatch.setattr(dt, "platform_compat", types.SimpleNamespace(**compat))
        monkeypatch.setattr(rest, "platform_compat", types.SimpleNamespace(**compat))
        monkeypatch.setattr(rest, "_gateway", None)
        if started:
            rest.watch(world.state)  # type: ignore[arg-type]
            rest._gateway.budget = world.budget  # type: ignore[union-attr, assignment]
            rest._gateway.work = _Bell(world)  # type: ignore[union-attr]
        return world

    return make


# ── how often the probe looks ────────────────────────────────────────────────


def test_with_nothing_to_do_the_probe_looks_twice_a_second(make_world) -> None:
    world = make_world().run(30.0)
    assert len(world.looks) == 60
    assert set(world.pauses(0.0, 30.0)) == {RESTING}


def _turn(world: _World) -> None:
    world.budget.busy = True
    rest.wake_probe()


def _page(world: _World) -> None:
    world.state._ws_clients.append(object())
    rest.client_arrived()


WORK = {"a turn": _turn, "a page": _page, "a reader": lambda _world: rest.asked(3600.0)}


@pytest.mark.parametrize("begin", WORK.values(), ids=WORK)
def test_while_there_is_work_the_probe_looks_fifty_times_a_second(make_world, begin) -> None:
    world = make_world()
    begin(world)
    world.run(30.0)
    assert set(world.pauses(0.0, 30.0)) == {FULL}


def test_at_either_rate_the_probe_asks_for_work_twice_a_second(make_world) -> None:
    """A question before each of fifty looks would cost a fifth of the looks themselves."""
    asked: list[float] = []

    class _Budget:
        @property
        def busy(self) -> bool:
            asked.append(world.elapsed)
            return world.elapsed < 10.0

    world = make_world()
    rest._gateway.budget = _Budget()  # type: ignore[union-attr, assignment]
    world.run(20.0)
    assert {round(b - a, 4) for a, b in zip(asked, asked[1:])} == {RESTING}


@pytest.mark.parametrize("begin", WORK.values(), ids=WORK)
def test_work_ends_a_rest_the_moment_it_begins(make_world, begin) -> None:
    """Begun at 10.2 s, in the middle of the rest between the looks at 9.98 and 10.48 s."""
    world = make_world()
    world.at(10.2, lambda: begin(world))
    world.run(20.0)
    assert 9.98 in world.looks and 10.2 in world.looks
    assert set(world.pauses(0.0, 9.99)) == {RESTING}
    assert set(world.pauses(10.2, 20.0)) == {FULL}


def test_work_that_begins_while_the_probe_asks_is_not_rested_over(make_world) -> None:
    """A claim comes from another thread, so it can fall between the question and the rest."""

    class _Budget:
        held = False

        @property
        def busy(self) -> bool:
            answer, self.held = self.held, True
            if not answer:  # taken the moment after the probe has read that there is none
                rest.wake_probe()
            return answer

    world = make_world()
    rest._gateway.budget = _Budget()  # type: ignore[union-attr, assignment]
    world.run(2.0)
    assert world.looks[0] == 0.0 and set(world.pauses(0.0, 2.0)) == {FULL}


def _stream(world: _World) -> None:
    world.state._sse_queues.append(object())


def _member(world: _World) -> None:
    channel = types.SimpleNamespace(members={"a1": types.SimpleNamespace(state="working")})
    world.state.channel_manager = types.SimpleNamespace(_channels={"c1": channel})


@pytest.mark.parametrize("begin", [_stream, _member], ids=["an event stream", "a member's turn"])
def test_work_that_tells_nobody_is_seen_by_the_next_look(make_world, begin) -> None:
    world = make_world()
    world.at(10.2, lambda: begin(world))
    world.run(20.0)
    assert set(world.pauses(0.0, 10.48)) == {RESTING}
    assert set(world.pauses(10.48, 20.0)) == {FULL}


def test_the_probe_rests_again_within_half_a_second_of_the_last_work(make_world) -> None:
    world = make_world()
    _turn(world)
    _page(world)
    world.at(5.0, lambda: setattr(world.budget, "busy", False))  # the page is still there
    world.at(10.2, world.state._ws_clients.clear)
    world.run(20.0)
    assert set(world.pauses(0.0, 10.19)) == {FULL}
    assert set(world.pauses(10.7, 20.0)) == {RESTING}


def test_a_reader_is_work_for_as_long_as_it_asked(make_world) -> None:
    """The longest of several asks counts, whatever their order."""
    world = make_world()
    world.at(10.2, lambda: rest.asked(20.0))
    world.at(11.2, lambda: rest.asked(1.0))
    world.run(50.0)
    assert set(world.pauses(10.2, 30.19)) == {FULL}
    assert set(world.pauses(30.7, 50.0)) == {RESTING}


def test_a_gateway_that_is_still_starting_has_its_probe_at_the_full_rate(make_world) -> None:
    world = make_world(started=False)
    world.at(5.0, lambda: rest.wake_probe() or rest.client_arrived() or rest.asked(1.0))
    world.run(10.0)
    assert set(world.pauses(0.0, 10.0)) == {FULL}


# ── what a look reads ────────────────────────────────────────────────────────


def test_a_rest_that_runs_over_is_no_wait_for_the_interpreter_lock(make_world) -> None:
    """A timer may end a rest 15 ms late; only the look's own sleep is a reading."""
    world = make_world()
    world.rest_late = 0.015
    world.run(5.0)
    assert max(value for _at, value in world.probe._readings) < 0.001


def test_a_look_at_rest_reads_what_its_own_sleep_waited_too_long(make_world) -> None:
    world = make_world()
    world.look_late = 0.007
    world.run(5.0)
    assert {round(value, 3) for _at, value in world.probe._readings} == {7.0}


def test_the_recorder_reads_sixty_looks_from_thirty_seconds_of_rest(make_world) -> None:
    world = make_world()
    world.probe._window_from = world.now
    world.look_late = 0.006
    stats = world.run(30.0).probe.window()
    assert stats["samples"] in (59, 60)  # the look the window ends in may be the 60th
    assert stats["p50_ms"] == stats["max_ms"] == 6.0
    assert stats["frac_over_5ms"] == 1.0
    assert stats["window_truncated"] is False


def _waits(world: _World, begin: float, end: float, ms: float) -> None:
    """From *begin* to *end* each look waits *ms* for the lock, as beside a busy thread."""
    world.at(begin, lambda: setattr(world, "look_late", ms / 1000.0))
    world.at(end, lambda: setattr(world, "look_late", 0.0))


def _busy_turn(world: _World) -> None:
    world.at(10.0, lambda: _turn(world))
    _waits(world, 11.0, 12.2, 6.0)
    world.at(13.0, lambda: setattr(world.budget, "busy", False))


def _calls_that_keep_the_lock(world: _World) -> None:
    for call in range(40):
        world.hold_lock(10.0 + 0.051 * call, 0.05)


HALF_MINUTES = {
    "a turn with a busy second in it": _busy_turn,
    "two seconds of calls that keep the lock": _calls_that_keep_the_lock,
    "three seconds beside a busy thread": lambda world: _waits(world, 10.0, 13.0, 6.0),
    "one call that keeps the lock for two seconds": lambda world: world.hold_lock(10.1, 2.0),
}


@pytest.mark.parametrize("happen", HALF_MINUTES.values(), ids=HALF_MINUTES)
def test_a_half_minute_reads_the_same_with_the_probe_at_rest_for_most_of_it(
    make_world, happen
) -> None:
    """A second counts as a second, whether the probe looked fifty times in it or twice."""
    rows = []
    for begin in (_page, lambda _world: None):
        world = make_world()
        world.probe._window_from = world.now
        begin(world)
        happen(world)
        rows.append(world.run(30.0).probe.window())
    full, rested = rows
    assert rested["samples"] < 250 and full["samples"] > 1300
    a_look_at_rest = 1 / 60
    for figure, near in (("p50_ms", 0.01), ("p95_ms", 0.01), ("frac_over_5ms", a_look_at_rest)):
        assert rested[figure] == pytest.approx(full[figure], abs=near), (figure, full, rested)
    # A rest reads a wait from the rest's end on, a look from its own sleep's.
    assert full["max_ms"] - 500.0 <= rested["max_ms"] <= full["max_ms"] + 20.0


def test_a_look_that_work_brings_forward_counts_as_one(make_world) -> None:
    """A recording of two seconds begins with one. The rest it ended lies before them."""
    world = make_world()
    _waits(world, 10.2, 10.21, 6.0)
    world.at(10.2, lambda: rest.asked(2.0))
    world.run(12.2)
    stats = world.probe.recent(2.0)
    assert stats["samples"] > 90 and stats["max_ms"] == 6.0
    assert stats["frac_over_5ms"] < 0.02


# ── a loop that stands still ─────────────────────────────────────────────────


@pytest.mark.parametrize("stand", [_World.block_loop, _World.hold_lock], ids=["free", "held"])
@pytest.mark.parametrize("secs", [0.7, 0.8, 0.9, 1.0, 1.2, 1.5, 3.0])
def test_a_standing_loop_is_recorded_at_rest_as_at_the_full_rate(
    make_world, secs: float, stand: Callable[[_World, float, float], None]
) -> None:
    """For a block that begins at any point between two beats and between two looks.

    The full rate records a silence of a second at the first look past it. A rest ends with
    that second, so it is never the later of the two by more than one look, and never records
    a shorter silence. A call that keeps the interpreter lock holds the probe's thread too:
    either rate records it as the call returns.
    """
    for begin in (2.0 + 0.01 * step for step in range(50)):
        stalls, longest = [], []
        for work in (_page, lambda _world: None):
            world = make_world()
            work(world)
            stand(world, begin, secs)
            stalls.append(world.run(begin + secs + 1.0).stalls)
            longest.append(max(ms for _at, ms in world.probe._readings))
        at_work, at_rest = stalls
        assert len(at_rest) <= 1
        assert all(drift >= 999.9 for _when, drift in at_rest)
        assert longest[0] - 500.0 <= longest[1] <= longest[0] + 20.0, (begin, longest)
        for when, _drift in at_work:
            assert at_rest and at_rest[0][0] <= when + FULL + 1e-6, (begin, at_work, at_rest)


def test_a_call_that_takes_the_lock_as_work_begins_is_recorded_and_read(make_world) -> None:
    world = make_world()
    world.hold_lock(10.2, 2.0)
    world.at(10.2, lambda: _page(world))
    world.run(13.0)
    assert [round(drift / 1000.0, 1) for _when, drift in world.stalls] == [2.2]
    assert max(ms for _at, ms in world.probe._readings) > 1500.0


def test_a_loop_blocked_for_two_seconds_is_recorded_once_and_again_the_next_time(
    make_world,
) -> None:
    world = make_world()
    world.block_loop(5.1, 2.0)
    world.block_loop(10.1, 2.0)
    world.run(15.0)
    assert [round(drift / 1000.0, 1) for _when, drift in world.stalls] == [1.0, 1.0]
    assert world.stalls[0][0] < 7.1 and world.stalls[1][0] < 12.1  # while it stood still


def test_a_stall_question_that_fails_ends_no_probe(make_world) -> None:
    world = make_world()
    world.probe._check_stall = MagicMock(side_effect=OSError("no space left"))
    assert len(world.run(10.0).looks) == 20


# ── the real thread and the real event ───────────────────────────────────────


class _Told(threading.Event):
    """The real event, telling when the probe's thread begins to wait on it."""

    def __init__(self) -> None:
        super().__init__()
        self.waited_on = threading.Event()

    def wait(self, timeout: float | None = None) -> bool:
        self.waited_on.set()
        return super().wait(timeout)


@pytest.fixture
def resting(monkeypatch: pytest.MonkeyPatch):
    """A real probe in a rest that would outlast the test."""
    monkeypatch.setattr(rest, "PROBE_REST_SECS", 3600.0)  # flake-ok: always ended by the test
    monkeypatch.setattr(rest, "_gateway", None)
    state = types.SimpleNamespace(_ws_clients=[], _sse_queues=[], channel_manager=None)
    rest.watch(state)  # type: ignore[arg-type]
    told = rest._gateway.work = _Told()  # type: ignore[union-attr]
    probe = dt._Probe()
    probe.start(stall_after=7200.0)
    try:
        assert told.waited_on.wait(default_timeout()), "the probe never rested"
        assert not probe._readings
        yield probe
    finally:
        probe._stop.set()
        told.set()
        probe.stop()


def test_asking_wakes_the_probes_thread(resting) -> None:
    rest.asked(3600.0)
    wait_until(lambda: len(resting._readings) >= 3)


def test_a_probe_that_is_stopped_does_not_finish_its_rest(resting) -> None:
    thread = resting._thread
    resting.stop()
    thread.join(default_timeout())
    assert not thread.is_alive()


# ── who tells the probe ──────────────────────────────────────────────────────


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> rest._Gateway:
    """A started gateway with nothing to do, its clock standing at 1000 s."""
    frozen = {**vars(platform_compat), "awake_now": lambda: 1000.0}
    monkeypatch.setattr(rest, "platform_compat", types.SimpleNamespace(**frozen))
    monkeypatch.setattr(rest, "_gateway", None)
    state = types.SimpleNamespace(_ws_clients=[], _sse_queues=[], channel_manager=None)
    rest.watch(state)  # type: ignore[arg-type]
    gateway = rest._gateway
    assert gateway is not None and not gateway.has_work() and not gateway.work.is_set()
    return gateway


@pytest.mark.asyncio
async def test_a_turn_is_work_from_its_claim_to_its_release(gateway) -> None:
    budget, person = agent_budget.AGENT_BUDGET, agent_budget.PRIORITY_PERSON
    await finished(budget.reserve("dashboard:chat-1", 10**6, priority=person), "a full budget")
    assert gateway.work.is_set() and gateway.has_work()
    # A person's turn past the limit runs as well, and uses nothing of the budget.
    await finished(budget.acquire("dashboard:chat-2", priority=person), "the claim past it")
    budget.release("dashboard:chat-1")
    assert budget.in_use == 0 and gateway.has_work()
    budget.release("dashboard:chat-2")
    assert not gateway.has_work()


@pytest.mark.asyncio
async def test_a_channel_members_turn_is_work_though_it_holds_no_claim(gateway, tmp_path) -> None:
    """A member listens for life, so it gives its claim back (``mark_lifecycle_lease``)."""
    manager = ChannelManager(channels_dir=str(tmp_path / "channels"), max_channels=2)
    gateway.state.channel_manager = manager
    quiet, channel = manager.create("quiet"), manager.create("review")
    assert quiet is not None and channel is not None
    for room in (quiet, channel):  # the one that works is the first of neither list
        assert room.add_agent(role="qa", agent_name="qa") is not None
    member = channel.add_agent(role="dev", agent_name="dev")
    assert member is not None
    during: list[bool] = []

    async def stream(_message: str) -> Any:
        during.append(gateway.has_work())
        yield types.SimpleNamespace(kind=EVENT_TEXT_CHUNK, text="done")
        yield types.SimpleNamespace(kind=EVENT_COMPLETE)

    sessions = FakeSessions([types.SimpleNamespace(stream=stream)])
    life = asyncio.create_task(run_channel_agent(member, channel, sessions))
    try:
        await async_wait_until(lambda: member.state == "listening")
        assert not gateway.has_work()
        await channel.post("human", "go", mention=member.id)
        await async_wait_until(lambda: bool(during) and member.state == "listening")
        assert during == [True] and not gateway.has_work()
    finally:
        life.cancel()
        await asyncio.wait({life}, timeout=default_timeout())
        assert life.done()


def test_a_connected_page_is_work_until_it_leaves(state, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(rest, "_gateway", None)
    rest.watch(state)
    gateway = rest._gateway
    assert gateway is not None and not gateway.has_work()
    page = MagicMock(closed=False)
    state.register_ws(page)
    assert gateway.work.is_set() and gateway.has_work()
    state.unregister_ws(page)
    assert not gateway.has_work()


def test_the_diagnosis_page_asks_for_the_window_it_shows(gateway) -> None:
    dt.ledger_now()
    assert gateway.work.is_set() and gateway.asked_until == 1030.0


def test_a_recording_has_the_full_rate_from_its_first_moment_to_its_last(
    gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(perf_sampler.DEBUG_ENV_VAR, "1")
    caller = threading.get_ident()
    during: list[tuple[float, float, bool]] = []

    def sleep(secs: float) -> None:
        if threading.get_ident() != caller:
            real_time.sleep(secs)
            return
        during.append((secs, gateway.asked_until, gateway.work.is_set()))

    clock = types.SimpleNamespace(**{**vars(real_time), "sleep": sleep})
    monkeypatch.setattr(dt, "time", clock)
    assert "refused" not in dt.sample(5.0, 50)
    assert during == [(5.0, 1005.0, True)]


def test_a_refused_recording_asks_for_nothing(gateway, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(perf_sampler.DEBUG_ENV_VAR, "1")
    assert dt._sample_lock.acquire(blocking=False)
    try:
        assert "refused" in dt.sample(5.0, 50)
    finally:
        dt._sample_lock.release()
    assert gateway.asked_until == 0.0 and not gateway.work.is_set()


@pytest.mark.asyncio
async def test_a_started_dashboard_hands_its_state_over(tmp_path, monkeypatch) -> None:
    import test_dashboard_server_startup_coverage as harness

    monkeypatch.setattr(rest, "_gateway", None)
    runner, state, _spies = await finished(
        harness._start_dashboard(tmp_path, monkeypatch), "the dashboard start"
    )
    try:
        assert rest._gateway is not None and rest._gateway.state is state
        assert rest._gateway.budget is agent_budget.AGENT_BUDGET
    finally:
        await runner.cleanup()
        await harness._cancel_stray_tasks()
        harness._release_process_handles(state)


# ── off, as main ─────────────────────────────────────────────────────────────


def test_off_the_probe_never_rests_and_loads_none_of_this(
    make_world, runtime_fabric_off, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = make_world()
    monkeypatch.setitem(sys.modules, rest.__name__, None)  # an import of it would raise
    world.run(10.0)
    assert set(world.pauses(0.0, 10.0)) == {FULL}
    dt.ledger_now()
    world.probe.stop()
