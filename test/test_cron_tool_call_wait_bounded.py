"""A cron tool call queued behind four wedged ones is answered, and never runs late.

Drives the real ``POST /api/crons/tools`` route on a real ``DashboardState`` and
``CronService``, as ``test_cron_tool_chat_folder`` does. Four ``cron_add`` calls that
file their job in a chat folder take every ``mc-crontools`` worker and wait in
``write_holding_chat_folder`` for the folder-store lock, which another holder keeps
(the stand-in for a folder write stuck behind a saturated default executor). A fifth
call, ``cron_list``, then queues. The tests lower the pool's start wait through the
module's own constant and wait on signals only: the responses, the lock's waiters,
the calls' own entry events, and a barrier that needs every worker free.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew import mcp_cron, mcp_shared, member_memory_auth
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronService
from kiro_crew.dashboard import cron_tools_pool
from kiro_crew.dashboard.handlers import cron, cron_jobs
from kiro_crew.session_surface import set_dashboard_surfaced
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.asyncio

_KEY = "dashboard:alice"
FOLDER = "f00dcafe"
_JOB = {"name": "brief", "message": "Write the brief.", "every": 3600}
_GENERIC_503 = {
    "error": "The cron tool did not finish. Check cron_list before retrying a mutation.",
    "code": "cron_tool_failed",
}
_POOL_LOGGER = "kiro_crew.dashboard.cron_tools_pool"


@pytest.fixture(autouse=True)
def _reset_surface_registry():
    set_dashboard_surfaced(())
    yield
    set_dashboard_surfaced(())


@pytest.fixture
def state(tmp_path, monkeypatch: pytest.MonkeyPatch):
    async def _store(request: web.Request, state: object, operation: str):  # type: ignore[no-untyped-def]
        return "", None

    monkeypatch.setattr(cron, "resolve_lesson_memory_store", _store)
    monkeypatch.setattr(
        member_memory_auth,
        "memory_request_identity",
        lambda request: (request.headers.get("X-Session-Key", ""), True),
    )
    built = _make_state(tmp_path / "log")
    built.crons = CronService(base_dir=config_dir())
    built._folders = [{"id": FOLDER, "name": "folder", "parent_id": ""}]
    return built


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The tool names whose body ran on a worker, in order."""
    names: list[str] = []
    real = mcp_cron._call_tool_locally

    def _counting(name: str, arguments: dict[str, Any]) -> str:
        names.append(name)
        return real(name, arguments)

    monkeypatch.setattr(mcp_cron, "_call_tool_locally", _counting)
    return names


def _app(state) -> web.Application:  # type: ignore[no-untyped-def]
    @web.middleware
    async def _internal(request: web.Request, handler):  # type: ignore[no-untyped-def]
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_internal])
    app["state"] = state
    app.router.add_post("/api/crons/tools", cron.api_cron_tools)
    return app


async def _post(client: TestClient, name: str, arguments: dict[str, Any]) -> tuple[int, dict]:
    resp = await client.post(
        "/api/crons/tools",
        json={"name": name, "arguments": arguments},
        headers={"X-Session-Key": _KEY},
    )
    return resp.status, await resp.json()


async def _every_worker_free() -> None:
    """Return once all workers are free, so every call queued before is done."""
    workers = cron_tools_pool._MAX_CRON_TOOLS_WORKERS
    barrier = threading.Barrier(workers, timeout=default_timeout())
    loop = asyncio.get_running_loop()
    pool = cron_tools_pool.cron_tools_executor()
    parked = [
        loop.run_in_executor(pool, barrier.wait)  # flake-ok: parks every worker to prove all free
        for _ in range(workers)
    ]
    await asyncio.gather(*parked)


async def test_a_call_queued_behind_wedged_workers_is_answered_and_never_runs(
    state, ran, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.WARNING, logger=_POOL_LOGGER)
    workers = cron_tools_pool._MAX_CRON_TOOLS_WORKERS

    # Another holder keeps the folder-store lock the adds' write must enter.
    held = asyncio.Event()
    release = asyncio.Event()

    async def _holder() -> None:
        async with state._folders_lock:
            held.set()
            await release.wait()

    real_hold = state.hold_folders
    asked = 0
    all_asked = asyncio.Event()

    async def hold_folders(section):  # type: ignore[no-untyped-def]
        nonlocal asked
        asked += 1  # one per worker parked in write_holding_chat_folder
        if asked == workers:
            all_asked.set()
        return await real_hold(section)

    state.hold_folders = hold_folders
    rows: list[dict[str, Any]] = []

    class _Recorder:
        def log_tool_invocation(self, **fields: Any) -> None:
            rows.append(fields)

    monkeypatch.setattr(mcp_shared, "sel", _Recorder)

    async with TestClient(TestServer(_app(state))) as client:
        holder = asyncio.create_task(_holder())
        adds: list[asyncio.Task[tuple[int, dict]]] = []
        listing: asyncio.Task[tuple[int, dict]] | None = None
        try:
            await asyncio.wait_for(held.wait(), default_timeout())
            adds = [
                asyncio.create_task(
                    _post(client, "cron_add", {**_JOB, "name": f"j{i}", "chat_folder_id": FOLDER})
                )
                for i in range(workers)
            ]
            await asyncio.wait_for(all_asked.wait(), default_timeout())
            # Every worker is parked now, so the queued call is dropped without waiting.
            monkeypatch.setattr(cron_tools_pool, "_CRON_TOOL_CALL_START_SECS", 0)
            listing = asyncio.create_task(_post(client, "cron_list", {}))
            status, body = await asyncio.wait_for(asyncio.shield(listing), default_timeout())
        finally:
            release.set()
            await asyncio.wait_for(holder, default_timeout())
            add_answers = await asyncio.wait_for(asyncio.gather(*adds), default_timeout())
            if listing is not None:
                await asyncio.wait_for(listing, default_timeout())
            await _every_worker_free()

    # The queued call gets the route's own answer, and the log says it was not
    # run and what holds each worker.
    assert (status, body) == (503, _GENERIC_503)
    stuck = [r.getMessage() for r in caplog.records if r.name == _POOL_LOGGER]
    assert len(stuck) == 1, stuck
    assert "was not run" in stuck[0]
    assert stuck[0].count("mc-crontools_") == workers
    # It never ran after its caller was answered; the four started adds did land.
    assert ran == ["cron_add"] * workers
    # It is recorded once, as the verified caller's failed call of that tool.
    assert [
        (r["tool_name"], r["outcome"], r["session_key"])
        for r in rows
        if r["tool_name"] == "cron_list"
    ] == [("cron_list", "failed", _KEY)]
    assert [answer[0] for answer in add_answers] == [200] * workers
    assert len(CronService(base_dir=config_dir()).list_jobs(include_disabled=True)) == workers


async def _answer(client: TestClient, name: str, arguments: dict[str, Any]) -> tuple[int, dict]:
    return await asyncio.wait_for(_post(client, name, arguments), default_timeout())


async def test_a_healthy_call_is_answered_as_before(state, ran) -> None:
    async with TestClient(TestServer(_app(state))) as client:
        status, body = await _answer(client, "cron_add", {**_JOB, "chat_folder_id": FOLDER})
        assert status == 200, body
        assert body["result"].startswith("Added job: ")
        status, body = await _answer(client, "cron_list", {})
    assert status == 200, body
    assert ran == ["cron_add", "cron_list"]


async def test_a_call_that_raises_still_gets_the_generic_answer(state, monkeypatch, caplog) -> None:
    def _boom(name: str, arguments: dict[str, Any]) -> str:
        raise TimeoutError("store lock")  # what CronStoreBusy subclasses

    caplog.set_level(logging.WARNING, logger=_POOL_LOGGER)
    monkeypatch.setattr(mcp_cron, "_call_tool_locally", _boom)
    async with TestClient(TestServer(_app(state))) as client:
        status, body = await _answer(client, "cron_list", {})
    assert (status, body) == (503, _GENERIC_503)
    # The call's own TimeoutError is not read as the pool's start wait.
    assert [r for r in caplog.records if r.name == _POOL_LOGGER] == []


async def test_a_call_whose_pool_is_refused_a_thread_is_recorded_and_never_runs(
    state, ran, monkeypatch, caplog
) -> None:
    rows: list[dict[str, Any]] = []
    recorder = SimpleNamespace(log_tool_invocation=lambda **fields: rows.append(fields))
    monkeypatch.setattr(mcp_shared, "sel", lambda: recorder)
    monkeypatch.setattr(cron_tools_pool, "_pool", None)
    real_start = threading.Thread.start

    def _refuse_grower(thread: threading.Thread) -> None:
        if thread.name == "mc-crontools_grow":
            raise RuntimeError("can't start new thread")
        real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", _refuse_grower)
    async with TestClient(TestServer(_app(state))) as client:
        assert await _answer(client, "cron_list", {}) == (503, _GENERIC_503)
    assert ran == []
    assert [(r["tool_name"], r["outcome"], r["session_key"]) for r in rows] == [
        ("cron_list", "failed", _KEY)
    ]
    # Not reported as a wait for a worker.
    assert [r for r in caplog.records if r.name == _POOL_LOGGER] == []


async def test_a_started_call_is_answered_when_it_ends(state, monkeypatch) -> None:
    """A started ``cron_remove`` keeps its worker while a call queued behind it is
    dropped, and is answered when it ends, with the runs of the job it removed
    ended."""
    workers = cron_tools_pool._MAX_CRON_TOOLS_WORKERS
    async with TestClient(TestServer(_app(state))) as client:
        status, body = await _answer(client, "cron_add", _JOB)
        assert status == 200, body
        job_id = body["result"].split("Added job: ", 1)[1].split(" ", 1)[0]

        gate = threading.Event()
        loop = asyncio.get_running_loop()
        entered: list[asyncio.Event] = []
        names: list[str] = []
        real = mcp_cron._call_tool_locally

        def _slow(name: str, arguments: dict[str, Any]) -> str:
            names.append(name)
            loop.call_soon_threadsafe(entered[len(names) - 1].set)
            gate.wait(default_timeout())
            return real(name, arguments)

        monkeypatch.setattr(mcp_cron, "_call_tool_locally", _slow)
        ended: list[list[str]] = []

        async def _end(crons, job_ids):  # type: ignore[no-untyped-def]
            ended.append(list(job_ids))

        monkeypatch.setattr(cron_jobs, "end_removed_runs", _end)

        async def _started(name: str, arguments: dict[str, Any]) -> asyncio.Task:
            entered.append(asyncio.Event())
            call = asyncio.create_task(_post(client, name, arguments))
            await asyncio.wait_for(entered[-1].wait(), default_timeout())
            return call

        removing = await _started("cron_remove", {"job_id": job_id})
        listings = [await _started("cron_list", {}) for _ in range(workers - 1)]
        # Every worker is parked, so a fifth call is dropped without waiting.
        monkeypatch.setattr(cron_tools_pool, "_CRON_TOOL_CALL_START_SECS", 0)
        dropped = await _answer(client, "cron_list", {})
        gate.set()
        remove_answer = await asyncio.wait_for(removing, default_timeout())
        list_answers = await asyncio.wait_for(asyncio.gather(*listings), default_timeout())
        await _every_worker_free()

    assert dropped == (503, _GENERIC_503)
    assert remove_answer[0] == 200, remove_answer
    assert [answer[0] for answer in list_answers] == [200] * (workers - 1)
    assert names == ["cron_remove"] + ["cron_list"] * (workers - 1)
    assert [ids for ids in ended if ids] == [[job_id]]
    assert CronService(base_dir=config_dir()).get_job(job_id) is None
