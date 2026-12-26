"""The after-ready jobs nobody waits for: when they start, in what order, and that they all do.

The queue reads no clock: every wait is a ``sleep`` the test hands it and ends by hand, so
a case names the moment it is about instead of living through it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_dashboard_server_coverage as api_harness
import test_dashboard_server_startup_coverage as harness

from kiro_crew.dashboard import quiet_queue as qq
from kiro_crew.dashboard import server as srv
from kiro_crew.testing.wait import async_wait_until, await_until


class _State:
    """The part of a dashboard state the queue reads."""

    def __init__(self, *, ready: bool = False, pages: int = 0) -> None:
        self.ready = ready
        self.pages = pages
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def dashboard_user_ws_count(self) -> int:
        return self.pages


class _Waits:
    """``asyncio.sleep`` for the queue: a wait ends when the test calls :meth:`over`."""

    def __init__(self) -> None:
        self.pending: dict[float, asyncio.Event] = {}

    async def __call__(self, seconds: float) -> None:
        await self.pending.setdefault(seconds, asyncio.Event()).wait()

    async def over(self, seconds: float) -> None:
        await async_wait_until(
            lambda: seconds in self.pending, describe=lambda: f"no {seconds} s wait began"
        )
        self.pending[seconds].set()


class _Jobs:
    """Jobs that record their start and end when the test says so."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.ends: dict[str, asyncio.Event] = {}

    def job(self, name: str, *, fails: bool = False) -> Callable[[], Awaitable[None]]:
        self.ends[name] = asyncio.Event()

        async def run() -> None:
            self.started.append(name)
            await self.ends[name].wait()
            if fails:
                raise RuntimeError(name)

        return run

    async def began(self, *names: str) -> None:
        await async_wait_until(
            lambda: self.started == list(names),
            describe=lambda: f"started {self.started}, wanted {list(names)}",
        )


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> _Waits:
    waits = _Waits()
    real = qq.QuietQueue.run
    monkeypatch.setattr(qq.QuietQueue, "run", lambda self: real(self, waits))
    return waits


def _submit(state: _State, jobs: _Jobs, *names: str) -> None:
    for name in names:
        qq.run_when_quiet(state, name, jobs.job(name))  # type: ignore[arg-type]


async def _finish(state: _State, jobs: _Jobs) -> None:
    for end in jobs.ends.values():
        end.set()
    while state._background_tasks:
        await await_until(
            asyncio.gather(*list(state._background_tasks), return_exceptions=True),
            what="the queue and its jobs",
        )


@pytest.mark.asyncio
async def test_the_jobs_run_one_at_a_time_in_order_once_the_page_is_quiet(waits: _Waits) -> None:
    state, jobs = _State(), _Jobs()
    _submit(state, jobs, *reversed(qq.ORDER))
    qq.start(state)  # type: ignore[arg-type]
    await async_wait_until(lambda: qq.NO_CLIENT_SECS in waits.pending)
    assert jobs.started == []
    qq.note_client(state)  # type: ignore[arg-type]
    await async_wait_until(lambda: qq.AFTER_CLIENT_SECS in waits.pending)
    assert jobs.started == []

    await waits.over(qq.AFTER_CLIENT_SECS)
    for i, name in enumerate(qq.ORDER, start=1):
        await jobs.began(*qq.ORDER[:i])
        jobs.ends[name].set()
    await waits.over(qq.ALL_STARTED_SECS)
    await _finish(state, jobs)


@pytest.mark.asyncio
async def test_a_page_that_is_open_at_ready_counts_from_ready(waits: _Waits) -> None:
    state, jobs = _State(pages=1), _Jobs()
    _submit(state, jobs, qq.SEARCH_WARM_UP)
    qq.start(state)  # type: ignore[arg-type]
    await waits.over(qq.AFTER_CLIENT_SECS)
    await jobs.began(qq.SEARCH_WARM_UP)
    await waits.over(qq.ALL_STARTED_SECS)
    await _finish(state, jobs)


@pytest.mark.asyncio
async def test_with_no_page_they_start_after_the_longer_wait(waits: _Waits) -> None:
    state, jobs = _State(), _Jobs()
    _submit(state, jobs, qq.OWNER_ONLY_SWEEP)
    qq.start(state)  # type: ignore[arg-type]
    await waits.over(qq.NO_CLIENT_SECS)
    await jobs.began(qq.OWNER_ONLY_SWEEP)
    assert qq.AFTER_CLIENT_SECS not in waits.pending
    await waits.over(qq.ALL_STARTED_SECS)
    await _finish(state, jobs)


@pytest.mark.asyncio
@pytest.mark.parametrize("quiet", [False, True], ids=["never quiet", "a job that hangs"])
async def test_at_the_cap_every_job_has_started(waits: _Waits, quiet: bool) -> None:
    """The mode sweep protects files, so nothing may keep it from a start."""
    state, jobs = _State(), _Jobs()
    _submit(state, jobs, *qq.ORDER)
    qq.start(state)  # type: ignore[arg-type]
    if quiet:
        await waits.over(qq.NO_CLIENT_SECS)
        await jobs.began(qq.ORDER[0])
    await waits.over(qq.ALL_STARTED_SECS)
    await jobs.began(*qq.ORDER)
    # From here on a job starts when it is asked for.
    late = _Jobs()
    _submit(state, late, qq.MEMBER_LOGS)
    await late.began(qq.MEMBER_LOGS)
    late.ends[qq.MEMBER_LOGS].set()
    await _finish(state, jobs)


@pytest.mark.asyncio
async def test_a_job_that_arrives_later_takes_its_turn(waits: _Waits) -> None:
    """The member reconcile is asked for after ready, when auto-nudge exists."""
    state, jobs = _State(), _Jobs()
    _submit(state, jobs, qq.SEARCH_WARM_UP, qq.OWNER_ONLY_SWEEP)
    qq.start(state)  # type: ignore[arg-type]
    await waits.over(qq.NO_CLIENT_SECS)
    await jobs.began(qq.SEARCH_WARM_UP)
    _submit(state, jobs, qq.MEMBER_LOGS)
    jobs.ends[qq.SEARCH_WARM_UP].set()
    await jobs.began(qq.SEARCH_WARM_UP, qq.MEMBER_LOGS)
    jobs.ends[qq.MEMBER_LOGS].set()
    await jobs.began(qq.SEARCH_WARM_UP, qq.MEMBER_LOGS, qq.OWNER_ONLY_SWEEP)
    jobs.ends[qq.OWNER_ONLY_SWEEP].set()
    # An idle queue still takes one.
    _submit(state, jobs, qq.BROWSER_WARM_UP)
    await jobs.began(qq.SEARCH_WARM_UP, qq.MEMBER_LOGS, qq.OWNER_ONLY_SWEEP, qq.BROWSER_WARM_UP)
    await waits.over(qq.ALL_STARTED_SECS)
    await _finish(state, jobs)


@pytest.mark.asyncio
async def test_a_job_that_fails_or_is_cancelled_does_not_stop_the_next(waits: _Waits) -> None:
    state, jobs = _State(), _Jobs()
    failing = qq.run_when_quiet(
        state, qq.SEARCH_WARM_UP, jobs.job(qq.SEARCH_WARM_UP, fails=True)  # type: ignore[arg-type]
    )
    cancelled = qq.run_when_quiet(
        state, qq.MEMBER_LOGS, jobs.job(qq.MEMBER_LOGS)  # type: ignore[arg-type]
    )
    _submit(state, jobs, qq.KNOWLEDGE_SWEEP)
    qq.start(state)  # type: ignore[arg-type]
    await waits.over(qq.NO_CLIENT_SECS)
    await jobs.began(qq.SEARCH_WARM_UP)
    cancelled.cancel()
    jobs.ends[qq.SEARCH_WARM_UP].set()
    await jobs.began(qq.SEARCH_WARM_UP, qq.KNOWLEDGE_SWEEP)
    with pytest.raises(RuntimeError, match=qq.SEARCH_WARM_UP):
        await await_until(failing, what="the failing job")
    await waits.over(qq.ALL_STARTED_SECS)
    await _finish(state, jobs)


@pytest.mark.asyncio
async def test_a_stop_starts_nothing_more(waits: _Waits) -> None:
    state, jobs = _State(), _Jobs()
    _submit(state, jobs, qq.SEARCH_WARM_UP)
    qq.start(state)  # type: ignore[arg-type]
    await async_wait_until(lambda: qq.ALL_STARTED_SECS in waits.pending)
    tasks = list(state._background_tasks)
    for task in tasks:
        task.cancel()
    await await_until(asyncio.gather(*tasks, return_exceptions=True), what="the cancelled queue")
    assert jobs.started == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ready", [True, None], ids=["a running gateway", "a stand-in"])
async def test_without_a_starting_gateway_a_job_runs_at_once(ready: bool | None) -> None:
    jobs = _Jobs()
    state: Any = _State(ready=True) if ready else SimpleNamespace(_background_tasks=set())
    task = qq.run_when_quiet(state, qq.OWNER_ONLY_SWEEP, jobs.job(qq.OWNER_ONLY_SWEEP))
    assert state._background_tasks == {task}
    await jobs.began(qq.OWNER_ONLY_SWEEP)
    qq.note_client(state)
    await _finish(state, jobs)


def _held(state: Any) -> set[str]:
    return {turn.name for turn in qq._QUEUES[state]._held}


@pytest.fixture
def swept(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The data homes the owner-only mode sweep walked."""
    roots: list[Path] = []
    monkeypatch.setattr(srv, "tighten_data_home", lambda root, **_kw: roots.append(root))
    return roots


@pytest.mark.asyncio
async def test_a_dashboard_start_holds_its_housekeeping_and_then_runs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: _Waits, swept: list[Path]
) -> None:
    async with harness._dashboard(tmp_path, monkeypatch) as (_runner, state, _spies):
        assert _held(state) >= {qq.SEARCH_WARM_UP, qq.KNOWLEDGE_SWEEP, qq.OWNER_ONLY_SWEEP}
        assert swept == []
        await waits.over(qq.ALL_STARTED_SECS)
        await async_wait_until(lambda: len(swept) == 1, describe=lambda: "no mode sweep")
        assert _held(state) == set()


@pytest.mark.asyncio
async def test_an_api_only_start_holds_its_housekeeping_and_then_runs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: _Waits, swept: list[Path]
) -> None:
    runner, state = await api_harness._start_api(tmp_path, monkeypatch)
    try:
        assert _held(state) >= {qq.SEARCH_WARM_UP, qq.OWNER_ONLY_SWEEP}
        assert swept == []
        await waits.over(qq.ALL_STARTED_SECS)
        await async_wait_until(lambda: len(swept) == 1, describe=lambda: "no mode sweep")
    finally:
        await runner.cleanup()
        await harness._cancel_stray_tasks()
