"""The jobs of the start that need no chat: after the start's own passes, once, and in time."""

from __future__ import annotations

import asyncio
import contextlib
import inspect

import pytest
from chat_test_helpers import _make_state
from restore_window_helpers import HeldPasses

from kiro_crew.apps import default_installs
from kiro_crew.dashboard import chat_folders_records
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import tab_restore
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    until_parked,
)

#: The jobs, in the order they start.
_JOBS = [
    "_kick_app_start",
    "_kick_builtin_adoption_staging",
    "_kick_interrupted_update_sweep",
    "_kick_app_backend_backstop",
    "_kick_connections_warm_scavenge",
    "_kick_local_decision_model",
    "_kick_display_verdicts",
    "_kick_kiro_cli_carry_over",
    "_kick_otel_crew_log_subscriber",
]


class _Start:
    """The passes of one start, held until the test ends them, and what they started."""

    def __init__(self, state, monkeypatch) -> None:
        self.state = state
        self.passes = HeldPasses()
        self.jobs: list[str] = []

        async def _merge(_state) -> None:
            await self.passes()

        async def _labels(_state, _cfg) -> None:
            return None

        monkeypatch.setattr(srv, "_converge_channel_transcripts", _merge)
        monkeypatch.setattr(srv, "migrate_existing_crewmates", lambda _cfg: None)
        monkeypatch.setattr(chat_folders_records, "migrate_folder_member_labels", _labels)
        # flake-ok: no job starts on the clock, unless the test says so
        monkeypatch.setattr(tab_restore, "JOBS_HOLD_S", FALLBACK_TIMEOUT_SECS)
        # Each by its name: the contract of the server module reads what a test replaces.
        monkeypatch.setattr(srv, "_kick_app_start", self._noted("_kick_app_start"))
        monkeypatch.setattr(
            srv, "_kick_builtin_adoption_staging", self._noted("_kick_builtin_adoption_staging")
        )
        monkeypatch.setattr(
            srv, "_kick_interrupted_update_sweep", self._noted("_kick_interrupted_update_sweep")
        )
        monkeypatch.setattr(
            srv, "_kick_app_backend_backstop", self._noted("_kick_app_backend_backstop")
        )
        monkeypatch.setattr(
            srv, "_kick_connections_warm_scavenge", self._noted("_kick_connections_warm_scavenge")
        )
        monkeypatch.setattr(
            srv, "_kick_local_decision_model", self._noted("_kick_local_decision_model")
        )
        monkeypatch.setattr(srv, "_kick_display_verdicts", self._noted("_kick_display_verdicts"))
        monkeypatch.setattr(
            srv, "_kick_kiro_cli_carry_over", self._noted("_kick_kiro_cli_carry_over")
        )
        monkeypatch.setattr(
            srv, "_kick_otel_crew_log_subscriber", self._noted("_kick_otel_crew_log_subscriber")
        )

    def _noted(self, name: str):
        def _kick(state) -> None:
            assert state is self.state
            self.jobs.append(name)

        return _kick

    async def begin(self) -> asyncio.Task[None]:
        def _prepare(_state) -> None:
            self.passes.steps.append("memory")
            assert self.jobs == []

        task = asyncio.create_task(srv._run_start_passes(self.state, None, _prepare))
        await await_until(self.passes.began, what="the passes")
        return task


@pytest.fixture
def start(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return _Start(_make_state(tmp_path / "sessions"), monkeypatch)


@pytest.mark.asyncio
async def test_the_jobs_start_once_the_passes_are_over(start):
    task = await start.begin()
    assert start.jobs == []
    start.passes.end()
    await await_until(task, what="the passes")
    assert start.passes.steps == ["passes", "passes over", "memory"]
    assert start.jobs == _JOBS


@pytest.mark.asyncio
async def test_passes_that_take_long_do_not_hold_the_apps(start, monkeypatch):
    monkeypatch.setattr(tab_restore, "JOBS_HOLD_S", 0)

    # The preparation of the memory still follows the Bot pass.
    def _prepare(_state) -> None:
        start.passes.steps.append("memory")

    task = asyncio.create_task(srv._run_start_passes(start.state, None, _prepare))
    await async_wait_until(lambda: bool(start.jobs))
    assert start.passes.steps == ["passes"]
    start.passes.end()
    await await_until(task, what="the passes")
    # And none of them starts a second time.
    assert start.jobs == _JOBS
    assert start.passes.steps == ["passes", "passes over", "memory"]


@pytest.mark.asyncio
async def test_a_start_that_stops_in_the_passes_starts_no_job(start, monkeypatch):
    armed: list[asyncio.TimerHandle] = []
    loop = asyncio.get_running_loop()
    real = loop.call_later

    def _call_later(delay, callback, *args, **kwargs):
        handle = real(delay, callback, *args, **kwargs)
        if callback is srv._start_beside_tabs:
            armed.append(handle)
        return handle

    monkeypatch.setattr(loop, "call_later", _call_later)
    task = await start.begin()
    assert [handle.cancelled() for handle in armed] == [False]
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await await_until(task, what="the passes")
    assert [handle.cancelled() for handle in armed] == [True]
    assert start.jobs == []


@pytest.mark.asyncio
async def test_the_install_pass_is_a_task_at_ready_and_works_with_the_other_jobs(
    start, monkeypatch
):
    """An edition that installs apps of its own looks for this very coroutine once the
    gateway is ready, and waits for it: both fetch one registry into one cache."""
    began: list[str] = []
    monkeypatch.setattr(default_installs, "_allowed_registries", lambda: began.append("pass") or [])
    start.state.begin_slot_list_rebuild()
    task = await start.begin()
    srv._kick_default_app_installs(start.state)
    code = default_installs.reconcile_default_installs.__code__
    [job] = [t for t in asyncio.all_tasks() if getattr(t.get_coro(), "cr_code", None) is code]
    await async_wait_until(lambda: start.state in tab_restore._JOBS)
    await until_parked(tab_restore._JOBS[start.state], describe=lambda: job)
    assert began == []
    start.passes.end()
    await await_until(task, what="the passes")
    await await_until(job, what="the install pass")
    assert began == ["pass"]
    source = inspect.getsource(srv.start_dashboard)
    assert source.index("_kick_default_app_installs(state)") < source.index("state.ready = True")
