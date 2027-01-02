"""While nobody uses the gateway, its five short polls look together, once in 5 seconds.

The real loops run on a clock of the test's own, so an hour of rest takes no time, and each
look is replaced by a note of its instant. Whatever a person could notice stays as soon as it
is at work, or comes one tick later at most.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _hot_reload_helpers import write_config
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from config_live_helpers import cfg_file_fixture  # noqa: F401 -- requested by name
from virtual_loop_helpers import VirtualLoop, run_in_virtual_time

import kiro_crew
from kiro_crew import (
    cron,
    gateway_rest_fabric,
    history_index_worker,
    history_vectors_fill,
    poll_clock_fabric,
    shutdown_event,
)
from kiro_crew.agent_budget import AGENT_BUDGET
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_yolo, server
from kiro_crew.dashboard.state_parts.dashboard_services import _new_dashboard_persistence
from kiro_crew.mcp_gateway import manager, manager_http_regrant, manager_stopped_fabric
from kiro_crew.metrics.http_metrics import make_route_latency_middleware
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The five loops, and how long each waits between two looks in a gateway at work.
PACE = {
    "config": 2.0,
    "yolo": 2.0,
    "flush": 5.0,
    "index": 5.0,
    "daemon": 5.0,
}
#: When a test's gateway starts them: between two ticks.
STARTED = 0.75
HOUR = 3600.0
#: The ticks of the first hour.
TICKS = [5.0 * n for n in range(1, 721)]


def _rested_state() -> MagicMock:
    """A dashboard nobody uses."""
    return MagicMock(_ws_clients=[], _sse_queues=[], channel_manager=None, _background_tasks=set())


async def _until(loop: VirtualLoop, when: float) -> None:
    await asyncio.sleep(when - loop.now)


class _Gateway:
    """One gateway's five loops, and when each of them looked."""

    def __init__(self, loop: VirtualLoop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.loop = loop
        self.looks: dict[str, list[float]] = {name: [] for name in PACE}
        self.pings: list[float] = []
        self.state = _rested_state()
        self.watch = live.ConfigWatch()
        self.flush: asyncio.Task[None] | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._tmp_path = tmp_path
        self._monkeypatch = monkeypatch

    def _looks(self, name: str, answer: Any = None) -> Callable[..., Any]:
        def look(*_args: Any, **_kwargs: Any) -> Any:
            if self.loop.now > STARTED:  # the index's supervisor looks once as it starts, too
                self.looks[name].append(self.loop.now)
            return answer

        return look

    async def start(self) -> None:
        patch = self._monkeypatch.setattr
        patch(self.watch, "_cycle", AsyncMock(side_effect=self._looks("config")))
        await self.watch.start(KiroCrewConfig())

        patch(chat_yolo, "sweep", self._looks("yolo"))
        self._spawn(chat_yolo.watch())

        owner = SimpleNamespace(
            _FLUSH_INTERVAL=5, _slots={}, _flush_dirty_slots=self._looks("flush")
        )
        self.flush = self._spawn(_new_dashboard_persistence()._flush_loop(owner))

        supervisor = MagicMock(gave_up=False)
        supervisor.poll.side_effect = self._looks("index", 5.0)
        patch(history_index_worker, "SessionIndexWorkerSupervisor", lambda _dir: supervisor)
        # Its fill keeps its own pace, a minute at the least: here it never comes again.
        fill = SimpleNamespace(step=lambda: 1e6, close=lambda: None)
        patch(history_vectors_fill, "VectorFill", lambda _log: fill)
        server._kick_session_search_index(self.state)

        patch(manager_stopped_fabric, "process_is_stopped", self._looks("daemon", False))
        self._spawn(self._ping_the_daemon())

    async def _ping_the_daemon(self) -> None:
        daemon = manager.GatewayManager(manager.GatewaySpec(socket_path=self._tmp_path / "gw"))
        while True:
            await manager_http_regrant.wait_between_pings(daemon, 30.0)
            self.pings.append(self.loop.now)

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.append(task)
        return task

    async def stop(self) -> None:
        await self.watch.stop()
        tasks = [*self._tasks, *self.state._background_tasks]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


_Script = Callable[[_Gateway], Awaitable[None]]


@pytest.fixture
def run(tmp_path, cfg_file, monkeypatch) -> Callable[..., _Gateway]:
    """``run(script)`` starts a gateway and its loops, lets ``await script(gateway)`` pass and
    stops them. *begin* happens before they start; *watched* is whether the clock knows it."""

    def _run(
        script: _Script,
        *,
        begin: Callable[[_Gateway], object] = lambda _gateway: None,
        watched: bool = True,
    ) -> _Gateway:
        async def main(loop: VirtualLoop) -> _Gateway:
            await _until(loop, STARTED)
            gateway = _Gateway(loop, tmp_path, monkeypatch)
            if watched:
                poll_clock_fabric.watch(gateway.state)
            begin(gateway)
            await gateway.start()
            try:
                await script(gateway)
            finally:
                await gateway.stop()
            return gateway

        return run_in_virtual_time(main)

    return _run


async def _an_hour(gateway: _Gateway) -> None:
    await _until(gateway.loop, HOUR + 2.5)


def _at_pace(secs: float, end: float = HOUR + 2.5) -> list[float]:
    """The looks of a loop that started with the gateway and waits *secs* between two."""
    return [STARTED + n * secs for n in range(1, int((end - STARTED) / secs) + 1)]


# ── at rest ──────────────────────────────────────────────────────────────────


def test_at_rest_the_five_loops_wake_the_gateway_once_in_five_seconds(run) -> None:
    gateway = run(_an_hour)
    assert gateway.loop.wakes == [STARTED, *TICKS, HOUR + 2.5]
    assert gateway.looks == dict.fromkeys(PACE, TICKS)
    assert gateway.pings == [30.0 * n for n in range(1, 121)]  # no later than at work


# ── at work ──────────────────────────────────────────────────────────────────


def _page(gateway: _Gateway) -> None:
    gateway.state._ws_clients.append(object())


def _event_stream(gateway: _Gateway) -> None:
    gateway.state._sse_queues.append(object())


def _turn(_gateway: _Gateway) -> None:
    AGENT_BUDGET.take_now("dashboard:turn")


def _member(gateway: _Gateway) -> None:
    channel = SimpleNamespace(members={"a1": SimpleNamespace(state="working")})
    gateway.state.channel_manager = SimpleNamespace(_channels={"c1": channel})


@pytest.mark.parametrize("begin", [_page, _event_stream, _turn, _member])
def test_at_work_each_loop_keeps_its_own_pace(run, begin) -> None:
    gateway = run(_an_hour, begin=begin)
    assert gateway.looks == {name: _at_pace(secs) for name, secs in PACE.items()}


def test_off_each_loop_keeps_mains_pace_and_loads_nothing_of_this(
    run, runtime_fabric_off, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, poll_clock_fabric.__name__, None)  # an import would raise

    async def an_hour_with_a_request(gateway: _Gateway) -> None:
        await _request(gateway)
        await _an_hour(gateway)

    gateway = run(an_hour_with_a_request, watched=False)
    expected = {name: _at_pace(secs) for name, secs in PACE.items()}
    assert gateway.looks == {**expected, "daemon": []}  # only the fabric watches it meanwhile
    assert gateway.pings == _at_pace(30.0)


# ── what ends the rest ───────────────────────────────────────────────────────


async def _request(_gateway: _Gateway) -> None:
    """A page that opens, a command of the CLI, a webhook: through the real middleware."""

    async def answer(_request: web.Request) -> web.StreamResponse:
        await asyncio.sleep(0.5)  # the rest is over as the request comes, not once it is answered
        return web.Response()

    writer = MagicMock(output_size=0)
    request = make_mocked_request("GET", "/", app=web.Application(), writer=writer)
    await make_route_latency_middleware()(request, answer)


async def _claim(_gateway: _Gateway) -> None:
    """A turn: a person's, a message from Slack, a job, a watch that is due."""
    AGENT_BUDGET.take_now("dashboard:turn")


async def _own_write(gateway: _Gateway) -> None:
    gateway.watch.notify_written()


@pytest.mark.parametrize("happen", [_request, _claim])
def test_the_configuration_is_looked_at_the_moment_the_rest_ends(run, happen) -> None:
    async def script(gateway: _Gateway) -> None:
        await _until(gateway.loop, HOUR + 1.25)
        await happen(gateway)
        await _until(gateway.loop, HOUR + 9.0)

    looks = run(script).looks["config"]
    assert [at - HOUR for at in looks if at > HOUR] == [1.25, 3.25, 5.25, 7.25]


def test_a_write_of_the_gateways_own_is_read_at_once_and_ends_no_rest(run) -> None:
    async def script(gateway: _Gateway) -> None:
        await _until(gateway.loop, HOUR + 1.25)
        await _own_write(gateway)
        await _until(gateway.loop, HOUR + 12.0)

    looks = run(script).looks["config"]
    assert [at - HOUR for at in looks if at > HOUR] == [1.25, 5.0, 10.0]


def test_through_rest_and_work_no_pause_is_longer_than_a_tick(run) -> None:
    """A page that is open for 50 s, requests 4 s apart for the next minute, then nobody."""

    async def script(gateway: _Gateway) -> None:
        await _until(gateway.loop, 601.25)
        await _request(gateway)
        _page(gateway)
        await _until(gateway.loop, 651.5)
        gateway.state._ws_clients.clear()
        for n in range(15):
            await _until(gateway.loop, 651.5 + 4.0 * n)
            await _request(gateway)
        await _until(gateway.loop, 1000.5)

    looks = run(script).looks
    for name, secs in PACE.items():
        pauses = [(b - a, a) for a, b in zip(looks[name], looks[name][1:])]
        assert max(pauses)[0] <= 5.0, name
        in_use = [pause for pause, since in pauses if 606.0 < since < 707.0]
        assert set(in_use) == {secs}, name
        assert looks[name][-50:] == [5.0 * n for n in range(151, 201)], name


# ── what a person could notice ───────────────────────────────────────────────


def test_a_configuration_file_edited_at_rest_is_applied_at_the_next_tick(cfg_file) -> None:
    applied: list[tuple[float, str]] = []

    async def main(loop: VirtualLoop) -> None:
        poll_clock_fabric.watch(_rested_state())
        watch = live.ConfigWatch()
        watch.subscribe(
            "agent.model",
            callback=lambda change: applied.append((loop.now, change.new.agent.model)),
        )
        await watch.start()
        await _until(loop, HOUR + 1.25)
        write_config(cfg_file, {"agent": {"model": "model-b"}})
        await _until(loop, HOUR + 7.0)
        await watch.stop()

    run_in_virtual_time(main)
    assert applied == [(HOUR + 5.0, "model-b")]


def test_a_configuration_file_nobody_can_read_is_reported_at_the_pace_of_work(
    cfg_file, monkeypatch
) -> None:
    """Sixteen looks that cannot read it report it, and only then the loop is back on the clock."""
    told: list[tuple[float, tuple[str, ...]]] = []
    read_text = Path.read_text

    def unreadable(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == cfg_file:
            raise PermissionError(13, "Permission denied", str(path))
        return read_text(path, *args, **kwargs)

    async def main(loop: VirtualLoop) -> list[float]:
        poll_clock_fabric.watch(_rested_state())
        watch = live.ConfigWatch()
        watch.tear_reporter = lambda tear, _booted_torn: tear and told.append((loop.now, tear))
        await watch.start()
        await _until(loop, HOUR + 1.25)
        write_config(cfg_file, {"agent": {"model": "model-b"}})
        monkeypatch.setattr(Path, "read_text", unreadable)
        await _until(loop, HOUR + 51.0)
        await watch.stop()
        return loop.wakes

    wakes = run_in_virtual_time(main)
    assert told == [(HOUR + 5.0 + 15 * 2.0, (f"{cfg_file} could not be read.",))]
    assert [at - HOUR for at in wakes if at > HOUR + 35.0] == [40.0, 45.0, 50.0, 51.0]


def test_a_chat_with_a_grant_is_swept_at_the_pace_of_work(run, monkeypatch) -> None:
    def grant(_gateway: _Gateway) -> None:
        monkeypatch.setitem(chat_yolo._store.grants, "dashboard:a", object())

    looks = run(_an_hour, begin=grant).looks
    assert looks["yolo"] == _at_pace(2.0)
    assert looks["config"] == TICKS


def test_a_stopped_daemon_is_found_at_rest_as_early_as_at_work(tmp_path, monkeypatch) -> None:
    async def main(loop: VirtualLoop) -> tuple[float, str]:
        poll_clock_fabric.watch(_rested_state())
        monkeypatch.setattr(
            manager_stopped_fabric, "process_is_stopped", lambda _pid: loop.now > HOUR
        )
        daemon = manager.GatewayManager(manager.GatewaySpec(socket_path=tmp_path / "gw"))
        monkeypatch.setattr(daemon, "_ping_payload", AsyncMock(return_value=None))
        while not (dead := await manager_http_regrant.wait_between_pings(daemon, 30.0)):
            pass
        return loop.now, dead

    found, why = run_in_virtual_time(main)
    assert found == HOUR + 4 * 5.0 and "stopped" in why


@pytest.mark.parametrize("rest_begins", [4.85, 4.9, 9.9])
def test_a_daemon_paused_for_less_than_15_s_is_kept_though_the_rest_begins(
    rest_begins: float, tmp_path, monkeypatch
) -> None:
    """Four readings that say stopped are 15 s, also where the first ones are off the clock."""

    async def main(loop: VirtualLoop) -> list[str]:
        state = _rested_state()
        state._ws_clients.append(object())
        poll_clock_fabric.watch(state)
        monkeypatch.setattr(
            manager_stopped_fabric,
            "process_is_stopped",
            lambda _pid: HOUR + 4.8 < loop.now < HOUR + 18.8,
        )
        daemon = manager.GatewayManager(manager.GatewaySpec(socket_path=tmp_path / "gw"))
        monkeypatch.setattr(daemon, "_ping_payload", AsyncMock(return_value=None))
        loop.call_at(HOUR + rest_begins, state._ws_clients.clear)
        await _until(loop, 4.875)
        found = []
        while loop.now < HOUR + 60.0:
            found.append(await manager_http_regrant.wait_between_pings(daemon, 30.0))
        return found

    assert set(run_in_virtual_time(main)) == {""}


def test_a_scheduled_job_runs_on_time_after_an_hour_of_rest(tmp_path, monkeypatch) -> None:
    runs: list[float] = []
    began = time.time()
    allowed = SimpleNamespace(admitted=True, reason="")
    monkeypatch.setattr(cron, "admission_check", lambda *_args, **_kwargs: allowed)

    async def main(loop: VirtualLoop) -> None:
        async def on_job(_job: cron.CronJob) -> None:
            runs.append(loop.now)

        clock = {"time": lambda: began + loop.now, "monotonic": lambda: loop.now}
        monkeypatch.setattr(cron, "time", SimpleNamespace(**{**vars(time), **clock}))
        poll_clock_fabric.watch(_rested_state())
        scheduler = cron.CronService(base_dir=tmp_path, on_job=on_job)
        await scheduler.start()
        await scheduler.add_job_async("remind", "m", at_ts=began + HOUR + 1.25)
        await _until(loop, HOUR + 60.0)
        await scheduler.stop()

    run_in_virtual_time(main)
    assert runs == [pytest.approx(HOUR + 1.25, abs=0.01)]


# ── a host that slept, a stop, a start ───────────────────────────────────────


def test_a_host_that_slept_costs_each_loop_one_look(run) -> None:
    """Where the loop's clock runs on through a sleep (Windows), every pause is over at once."""

    async def script(gateway: _Gateway) -> None:
        await _until(gateway.loop, HOUR + 1.25)
        gateway.loop.now += HOUR
        await _until(gateway.loop, 2 * HOUR + 12.0)

    for name, looks in run(script).looks.items():
        assert [at - 2 * HOUR for at in looks if at > HOUR] == [1.25, 5.0, 10.0], name


def test_a_stop_in_the_middle_of_a_pause_ends_every_loop_at_once(run) -> None:
    async def script(gateway: _Gateway) -> None:
        await _until(gateway.loop, HOUR + 1.25)
        shutdown_event.set()
        try:
            await gateway.flush  # of its own accord; the others are cancelled
            await gateway.stop()
        finally:
            shutdown_event.clear()
        assert gateway.loop.now == HOUR + 1.25

    run(script)


@pytest.mark.asyncio
async def test_a_started_dashboard_hands_its_state_over(tmp_path, monkeypatch) -> None:
    import test_dashboard_server_startup_coverage as harness

    runner, state, _spies = await finished(
        harness._start_dashboard(tmp_path, monkeypatch), "the dashboard start"
    )
    try:
        gateway, rest = poll_clock_fabric._gateway, gateway_rest_fabric._gateway
        assert gateway is not None and gateway.loop is asyncio.get_running_loop()
        assert rest is not None and rest.state is state and rest.budget is AGENT_BUDGET
    finally:
        await runner.cleanup()
        await harness._cancel_stray_tasks()
        harness._release_process_handles(state)


# ── the clock ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "now, secs, waits",
    [
        (10.0, 5.0, 5.0),
        (10.0, 2.0, 5.0),  # a loop that looks more often than the clock ticks
        (12.5, 5.0, 2.5),
        (12.5, 2.0, 2.5),
        (14.5, 2.0, 0.5),
        (12.5, 30.0, 27.5),  # the last tick within its own pause
        (9.984375, 5.0, 5.015625),  # a timer that fired early has had its tick
        (10.25, 5.0, 4.75),  # one that fired late is back on the ticks
        (10.0, 0.0, 0.0),
        (10.0, 0.015625, 0.015625),  # what a pause that is over still asks for
    ],
)
def test_a_pause_at_rest_ends_on_a_tick(now: float, secs: float, waits: float) -> None:
    async def main(loop: VirtualLoop) -> float:
        poll_clock_fabric.watch(_rested_state())
        loop.now = now
        return poll_clock_fabric.next_look(secs)

    assert run_in_virtual_time(main) == waits


def test_only_the_five_loops_wait_for_the_clock() -> None:
    """A watch, a loop that is due, a developer-mode app and a terminal keep their own timers.

    So do the loop heartbeat and the adaptive controller: a reading of the host's memory counts
    once a full 5 s have passed since the last one, and two ticks can lie closer together.
    """
    package = Path(kiro_crew.__file__).parent
    waiting = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if "next_look(" in path.read_text(encoding="utf-8")
    }
    assert waiting == {
        "poll_clock_fabric.py",
        "config/live.py",
        "dashboard/chat_yolo.py",
        "dashboard/dashboard_persistence.py",
        "dashboard/server_runtime/maintenance.py",
        "mcp_gateway/manager_stopped_fabric.py",
    }
