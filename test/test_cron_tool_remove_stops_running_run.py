"""Removing a running job through the cron tools ends its run, as the Schedule page does.

``cron_remove`` and ``cron_remove_all`` run on ``POST /api/crons/tools`` against their
own ``CronService`` over the gateway's store, which holds none of the gateway's runs.
A run the removal leaves going keeps its agent turn until its timeout and still
delivers a result for a deleted job, with no row left to cancel it. The tool
reports the ids it removed, and the route ends each one's run through the
gateway's own ``CronService.cancel``, as the Schedule page's delete routes do.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew import mcp_cron, member_memory_auth
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronJob, CronService, CronStoreBusy
from kiro_crew.dashboard.handlers import cron
from kiro_crew.testing.wait import async_wait_until

OWNER = "dashboard:chat-7"
#: A one-shot time no test run reaches, so the job never comes due on its own.
_FAR_FUTURE_TS = 4_102_444_800.0
OTHER_OWNER = "dashboard:chat-9"


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.reset = AsyncMock()
    sessions._sessions = {}
    sessions.tearing_down = MagicMock(return_value=[])
    return sessions


async def _assert_no_history(svc: CronService, job_id: str) -> None:
    """The removal deleted the job's run history; ending its run writes none back."""
    history = svc.get_history()
    assert history.enabled, "history is off, so this check would prove nothing"
    rows, total = await history.get_job_history(job_id)
    assert total == 0, f"a run row came back for the removed job: {rows}"
    index, _ = await history.get_all_history(limit=100)
    assert [row for row in index if row.get("job_id") == job_id] == []


@pytest.fixture
def identity(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _store(request: web.Request, state: object, operation: str):  # type: ignore[no-untyped-def]
        return "", None

    monkeypatch.setattr(cron, "resolve_lesson_memory_store", _store)
    monkeypatch.setattr(
        member_memory_auth,
        "memory_request_identity",
        lambda request: (request.headers.get("X-Session-Key", ""), True),
    )


async def _tool(state: Any, name: str, arguments: dict[str, Any]) -> str:
    @web.middleware
    async def _internal(request: web.Request, handler):  # type: ignore[no-untyped-def]
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_internal])
    app["state"] = state
    app.router.add_post("/api/crons/tools", cron.api_cron_tools)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/crons/tools",
            json={"name": name, "arguments": arguments},
            headers={"X-Session-Key": OWNER},
        )
        assert resp.status == 200, await resp.text()
        return str((await resp.json())["result"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool, expected", [("cron_remove", "Removed job:"), ("cron_remove_all", "Removed 1 job(s).")]
)
async def test_removing_a_running_job_through_the_tools_ends_its_run(
    tmp_path: Any, identity: None, tool: str, expected: str
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    delivered: list[str] = []

    async def on_job(job: CronJob) -> None:
        started.set()
        await release.wait()
        delivered.append(job.id)

    state = _make_state(tmp_path)
    svc = CronService(base_dir=config_dir(), on_job=on_job)
    svc._sessions = _sessions()
    state.crons = svc
    try:
        job = await svc.add_job_async(
            "overnight build", "summarise the overnight build", every_secs=3600, session_key=OWNER
        )
        assert svc.trigger_run(job.id)
        await async_wait_until(started.is_set, describe=lambda: f"{job.id} never started")
        task = svc._claims[job.id].task
        assert task is not None
        arguments = {"job_id": job.id} if tool == "cron_remove" else {}
        result = await _tool(state, tool, arguments)
        assert result.startswith(expected), result
        assert not svc.is_running(job.id), "the removed job's run is still claimed"
        # Let go of the hold: a run the removal left going would now deliver.
        release.set()
        await async_wait_until(task.done, describe=lambda: f"the run of {job.id} never settled")
        assert delivered == [], "the removed job's run still delivered its result"
        await _assert_no_history(svc, job.id)
    finally:
        release.set()
        await asyncio.wait_for(svc.stop(), timeout=30)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["cron_remove", "cron_remove_all"])
async def test_removing_another_job_leaves_a_running_run_going(
    tmp_path: Any, identity: None, tool: str
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    delivered: list[str] = []

    async def on_job(job: CronJob) -> None:
        started.set()
        await release.wait()
        delivered.append(job.id)

    state = _make_state(tmp_path)
    svc = CronService(base_dir=config_dir(), on_job=on_job)
    svc._sessions = _sessions()
    state.crons = svc
    try:
        # Another session's running job: cron_remove_all removes only the caller's.
        running = await svc.add_job_async(
            "overnight build",
            "summarise the overnight build",
            every_secs=3600,
            session_key=OTHER_OWNER,
        )
        other = await svc.add_job_async(
            "weekly digest", "write the weekly digest", every_secs=3600, session_key=OWNER
        )
        assert svc.trigger_run(running.id)
        await async_wait_until(started.is_set, describe=lambda: f"{running.id} never started")
        task = svc._claims[running.id].task
        assert task is not None
        arguments = {"job_id": other.id} if tool == "cron_remove" else {}
        result = await _tool(state, tool, arguments)
        assert result.startswith("Removed"), result
        stored = {job.id for job in await svc.list_jobs_async(True)}
        assert stored == {running.id}, stored
        assert svc.is_running(running.id), "removing another job ended this job's run"
        release.set()
        await async_wait_until(task.done, describe=lambda: f"the run of {running.id} never settled")
        assert delivered == [running.id]
    finally:
        release.set()
        await asyncio.wait_for(svc.stop(), timeout=30)


@pytest.mark.asyncio
async def test_a_job_started_while_remove_all_runs_has_its_run_ended(
    tmp_path: Any, identity: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    delivered: list[str] = []

    async def on_job(job: CronJob) -> None:
        started.set()
        await release.wait()
        delivered.append(job.id)

    state = _make_state(tmp_path)
    svc = CronService(base_dir=config_dir(), on_job=on_job)
    svc._sessions = _sessions()
    state.crons = svc
    loop = asyncio.get_running_loop()
    late: list[tuple[CronJob, asyncio.Task[Any]]] = []

    async def add_and_start() -> tuple[CronJob, asyncio.Task[Any]]:
        job = await svc.add_job_async(
            "overnight build", "summarise the overnight build", every_secs=3600, session_key=OWNER
        )
        assert svc.trigger_run(job.id)
        await async_wait_until(started.is_set, describe=lambda: f"{job.id} never started")
        task = svc._claims[job.id].task
        assert task is not None
        return job, task

    real_call = mcp_cron._call_tool_locally

    def call_after_a_job_starts(name: str, arguments: dict[str, Any]) -> str:
        # The route has already refreshed its view of the store; the job lands
        # and starts after that, just before the tool reads the store itself.
        late.append(asyncio.run_coroutine_threadsafe(add_and_start(), loop).result(timeout=30))
        return str(real_call(name, arguments))

    monkeypatch.setattr(mcp_cron, "_call_tool_locally", call_after_a_job_starts)
    try:
        result = await _tool(state, "cron_remove_all", {})
        assert result.startswith("Removed 1 job(s)."), result
        job, task = late[0]
        assert not svc.is_running(job.id), "the removed job's run is still claimed"
        release.set()
        await async_wait_until(task.done, describe=lambda: f"the run of {job.id} never settled")
        assert delivered == [], "the removed job's run still delivered its result"
        await _assert_no_history(svc, job.id)
    finally:
        release.set()
        await asyncio.wait_for(svc.stop(), timeout=30)


@pytest.mark.asyncio
async def test_a_removed_job_whose_store_is_busy_records_no_history(
    tmp_path: Any, identity: None
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    delivered: list[str] = []

    async def on_job(job: CronJob) -> None:
        started.set()
        await release.wait()
        delivered.append(job.id)

    state = _make_state(tmp_path)
    svc = CronService(base_dir=config_dir(), on_job=on_job)
    svc._sessions = _sessions()
    state.crons = svc
    try:
        job = await svc.add_job_async(
            "overnight build", "summarise the overnight build", every_secs=3600, session_key=OWNER
        )
        assert svc.trigger_run(job.id)
        await async_wait_until(started.is_set, describe=lambda: f"{job.id} never started")
        task = svc._claims[job.id].task
        assert task is not None
        # The gateway's service cannot lock the store, so its view is never
        # re-read; the tool removes through its own service all the same.
        with patch.object(svc, "_file_lock", side_effect=CronStoreBusy("cron store busy")):
            result = await _tool(state, "cron_remove", {"job_id": job.id})
            assert result.startswith("Removed job:"), result
            cached = [j for j in svc._jobs if j.id == job.id]
            assert all(not j.enabled for j in cached), "the removed job is still cached enabled"
            assert not svc.is_running(job.id), "the removed job's run is still claimed"
        release.set()
        await async_wait_until(task.done, describe=lambda: f"the run of {job.id} never settled")
        assert delivered == [], "the removed job's run still delivered its result"
        await _assert_no_history(svc, job.id)
    finally:
        release.set()
        await asyncio.wait_for(svc.stop(), timeout=30)


@pytest.mark.asyncio
async def test_a_removed_one_shot_is_not_left_in_a_busy_tick_to_start_again(
    tmp_path: Any, identity: None
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def on_job(job: CronJob) -> None:
        started.set()
        await release.wait()

    state = _make_state(tmp_path)
    svc = CronService(base_dir=config_dir(), on_job=on_job)
    svc._sessions = _sessions()
    state.crons = svc
    try:
        job = await svc.add_job_async(
            "one reminder", "remind me once", at_ts=_FAR_FUTURE_TS, session_key=OWNER
        )
        assert svc.trigger_run(job.id)
        await async_wait_until(started.is_set, describe=lambda: f"{job.id} never started")
        with patch.object(svc, "_file_lock", side_effect=CronStoreBusy("cron store busy")):
            result = await _tool(state, "cron_remove", {"job_id": job.id})
            assert result.startswith("Removed job:"), result
            assert not svc.is_running(job.id), "the removed job's run is still claimed"
            # A tick that cannot lock the store scans the cached jobs instead;
            # the removed one-shot must not be enabled there, or it would run again.
            snapshot = await asyncio.to_thread(svc._tick_scan_locked)
        live = [j for j in snapshot if j.id == job.id and j.enabled]
        assert live == [], "a busy tick could still start the removed job"
        await _assert_no_history(svc, job.id)
    finally:
        release.set()
        await asyncio.wait_for(svc.stop(), timeout=30)
