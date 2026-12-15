"""Deleting a cron job while it runs stops that run, as Cancel run does.

The Schedule page offers Delete on a running job, and the row (with its Cancel run
button) is gone once the delete lands. A run the delete leaves going keeps its
child or agent session alive until its timeout and still delivers its result, with
nothing left on screen to stop it. The delete routes therefore end the run through
``CronService.cancel``, the same teardown Cancel run uses.
"""

from __future__ import annotations

import asyncio
import shlex
import sys
import threading
from collections.abc import Callable
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from spawn_test_helpers import kill_leftovers, plain_sleeper_argv

from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_script import _RUNNING_PROCS, run_command_sandboxed
from kiro_crew.dashboard.handlers.cron import api_cron_batch_delete, api_cron_delete
from kiro_crew.platform_compat import pid_exists, pid_is_zombie
from kiro_crew.testing.wait import async_wait_until


def _app(state: Any) -> web.Application:
    app = web.Application()
    state.owner_id = ""
    app["state"] = state
    app.router.add_delete("/api/crons/{job_id}", api_cron_delete)
    app.router.add_delete("/api/crons", api_cron_batch_delete)
    return as_owner(app)


def _state(svc: CronService) -> MagicMock:
    state = MagicMock()
    state.crons = svc
    state.push_refresh = MagicMock()
    return state


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.reset = AsyncMock()
    sessions._sessions = {}
    sessions.tearing_down = MagicMock(return_value=[])
    return sessions


def _service(tmp_path: Any, on_job: Any) -> CronService:
    svc = CronService(base_dir=tmp_path, on_job=on_job)
    svc._sessions = _sessions()
    return svc


async def _add_and_start(svc: CronService, **fields: Any) -> str:
    job = await svc.add_job_async(
        "overnight build", "summarise the overnight build", every_secs=3600, **fields
    )
    assert svc.trigger_run(job.id)
    return job.id


async def _delete(svc: CronService, jid: str, route: str) -> None:
    async with TestClient(TestServer(_app(_state(svc)))) as client:
        if route == "single":
            resp = await client.delete(f"/api/crons/{jid}")
        else:
            resp = await client.delete("/api/crons", json={"ids": [jid]})
        assert resp.status == 200
        assert (await resp.json())["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["single", "batch"])
async def test_deleting_a_running_agent_job_ends_its_run(tmp_path: Any, route: str) -> None:
    started = asyncio.Event()
    delivered: list[str] = []
    release = asyncio.Event()

    async def on_job(job: CronJob) -> None:
        started.set()
        await release.wait()
        delivered.append(job.id)

    svc = _service(tmp_path, on_job)
    try:
        jid = await _add_and_start(svc)
        await async_wait_until(started.is_set, describe=lambda: f"{jid} never started")
        task = svc._claims[jid].task
        assert task is not None
        with patch("kiro_crew.sel.sel"):
            await _delete(svc, jid, route)
        assert svc.get_job(jid) is None
        assert not svc.is_running(jid), "the deleted job's run is still claimed"
        svc._sessions.reset.assert_awaited_with(f"cron:{jid}", ends_conversation=True, scope=ANY)
        # Let go of the hold: a run the delete left going would now deliver.
        release.set()
        await async_wait_until(task.done, describe=lambda: f"the run of {jid} never settled")
        assert delivered == [], "the deleted job's run still delivered its result"
    finally:
        release.set()
        await asyncio.wait_for(svc.stop(), timeout=30)


def _sleeper_command() -> str:
    return shlex.join(plain_sleeper_argv(30))


def _child_outliving_its_shell_command() -> str:
    """The job's shell dies of the SIGTERM; the child it started ignores it and runs on."""
    inner = "trap '' TERM; " + _sleeper_command()
    return f"/bin/sh -c {shlex.quote(inner)}; true"


@pytest.mark.skipif(sys.platform == "win32", reason="command crons run through a POSIX shell")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [_sleeper_command, _child_outliving_its_shell_command],
    ids=["sleeper", "child-outliving-its-shell"],
)
async def test_deleting_a_running_command_job_kills_its_child(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, command: Callable[[], str]
) -> None:
    monkeypatch.chdir(tmp_path)
    results: list[dict] = []
    finished = threading.Event()

    def _run(command: str, job_id: str) -> None:
        try:
            results.append(run_command_sandboxed(command, 30, job_id))
        finally:
            finished.set()

    async def on_job(job: CronJob) -> None:
        await asyncio.to_thread(_run, job.command, job.id)

    svc = _service(tmp_path, on_job)
    pids: list[int] = []
    with (
        patch("kiro_crew.cron_script.wrap_argv", side_effect=lambda argv, **k: (argv, None)),
        patch("kiro_crew.cron_script.cgroup_scope_argv", side_effect=lambda argv: argv),
        patch("kiro_crew.cron_script._resolve_command_shell", return_value="/bin/sh"),
        patch("kiro_crew.sel.sel"),
    ):
        try:
            jid = await _add_and_start(svc, command=command())
            # A spawn that failed fast must fail here, not after the wait's bound.
            await async_wait_until(
                lambda: jid in _RUNNING_PROCS or finished.is_set(),
                describe=lambda: f"running={list(_RUNNING_PROCS)}",
            )
            assert jid in _RUNNING_PROCS, f"the command never registered: {results}"
            pids.append(_RUNNING_PROCS[jid].pid)
            await _delete(svc, jid, "single")
            assert not svc.is_running(jid), "the deleted job's run is still claimed"
            await async_wait_until(
                finished.is_set, describe=lambda: "the deleted job's child is still running"
            )
            assert not pid_exists(pids[0]) or pid_is_zombie(pids[0])
            assert jid not in _RUNNING_PROCS, "the deleted job's child is still registered"
            assert [r["status"] for r in results] == ["cancelled"], results
        finally:
            if not finished.is_set():
                # Only a run the product did not end: a reaped pid may be reused.
                kill_leftovers(pids)
            await async_wait_until(
                lambda: finished.is_set() or not pids,
                describe=lambda: "the command thread never ended",
            )
            await asyncio.wait_for(svc.stop(), timeout=30)
