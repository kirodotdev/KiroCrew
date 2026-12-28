"""Regression tests for the 'Run now' cron handler (api_cron_run).

Starting an immediate run must not overwrite the reference to an
already-running task: doing so orphans the prior task (it cannot be
tracked/cancelled/joined) and allows overlapping duplicate runs. The handler
must reject with 409 when a run is already in flight.
"""

from __future__ import annotations

import asyncio
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import platform_compat
from kiro_crew.cron import CronJob, CronSchedule, CronService, _RunClaim
from kiro_crew.dashboard.handlers.cron import api_cron_run
from kiro_crew.shared_crew import admission_gate, identity, internal_caller
from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, ActorContext, Principal, Transport
from kiro_crew.testing.wait import async_wait_until

#: The budget a run is admitted under: the caller's. This app publishes no actor, so
#: the caller is the Unknown one.
_CALLER = Principal.unknown().id


def _make_job(job_id: str = "j1", name: str = "etl job") -> CronJob:
    return CronJob(
        id=job_id,
        name=name,
        message="do something",
        schedule=CronSchedule(kind="every", every_secs=300),
        created_ts=time.time(),
    )


def _make_app(state) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/crons/{job_id}/run", api_cron_run)
    return app


def _make_state(job: CronJob | None, *, is_running: bool = False):
    state = MagicMock()
    state.crons = MagicMock()
    # The handler resolves the job through the freshness-guaranteed async form so
    # a job written by another process (CLI / MCP `cron add`) is visible
    # immediately. `list_jobs` is left mocked as an EMPTY cache on purpose: if the
    # handler ever regresses to the cache-only lookup, every test here goes red
    # rather than silently passing against a stale snapshot.
    state.crons.list_jobs.return_value = []
    state.crons.get_job_async = AsyncMock(return_value=job)
    state.crons.get_history.return_value.get_job_history = AsyncMock(return_value=([], 0))
    state.crons.is_running.return_value = is_running
    state.crons.run_job = AsyncMock(return_value=True)
    # The route claims through the shared CronService.trigger_run; run the real
    # one against these mocked primitives so the guard, claim and attach pinned
    # below are the shipped section, not a stub of it.
    state.crons.trigger_run = partial(CronService.trigger_run, state.crons)
    state.push_refresh = MagicMock()
    return state


class TestApiCronRun:
    @pytest.mark.asyncio
    async def test_run_idle_job_starts(self) -> None:
        state = _make_state(_make_job("j1"))
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/crons/j1/run")
            assert resp.status == 200
            data = await resp.json()
        assert data["ok"] is True
        # A run was started and its task handed to the claim run_job took.
        state.crons.run_job.assert_called_once_with("j1", expected_owner=None, initiator=_CALLER)
        state.crons.attach_run_task.assert_called_once()
        assert state.crons.attach_run_task.call_args.args[0] == "j1"

    @pytest.mark.asyncio
    async def test_run_unknown_job_404(self) -> None:
        state = _make_state(None)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/crons/ghost/run")
            assert resp.status == 404
        state.crons.run_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_while_executing_409(self) -> None:
        state = _make_state(_make_job("j1"), is_running=True)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/crons/j1/run")
            assert resp.status == 409
            data = await resp.json()
        assert "already running" in data["error"]
        state.crons.run_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_does_not_clobber_existing_task(self) -> None:
        state = _make_state(_make_job("j1"), is_running=True)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/crons/j1/run")
            assert resp.status == 409
        # The already-running claim's task handle must be left untouched: no
        # new run was claimed and no task was attached over the prior one.
        state.crons.run_job.assert_not_awaited()
        state.crons.attach_run_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_finds_job_absent_from_the_cache_only_snapshot(self) -> None:
        """A job created by another process must be runnable immediately.

        The cache-only `list_jobs()` sees another process's write only on the timer
        tick, so it would 404 for up to _TIMER_POLL_SECS; the handler uses a fresh lookup.
        """
        state = _make_state(_make_job("just-created"))
        # Explicitly model the stale gateway: the cache does not contain it yet.
        state.crons.list_jobs.return_value = []
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/crons/just-created/run")
            assert resp.status == 200
        state.crons.get_job_async.assert_awaited_once_with("just-created")
        state.crons.run_job.assert_called_once_with(
            "just-created", expected_owner=None, initiator=_CALLER
        )

    @pytest.mark.asyncio
    async def test_concurrent_runs_still_yield_one_200_and_one_409(self) -> None:
        """The added await must not weaken the check-and-set guard.

        Resolving the job is asynchronous, so two concurrent requests can
        both suspend at the lookup and reach the guard. Only one may still start a run,
        because the guard and run_job's claim are not separated by an await.
        """
        gate = asyncio.Event()

        async def _blocked_run(_job_id: str) -> bool:
            await gate.wait()
            return True

        state = _make_state(_make_job("j1"))

        def _claiming_run_job(job_id: str, *, expected_owner: str | None, initiator: str):
            # The real run_job claims the job synchronously while the call is
            # evaluated, so the next guard read answers "running".
            state.crons.is_running.return_value = True
            return _blocked_run(job_id)

        state.crons.run_job = MagicMock(side_effect=_claiming_run_job)
        try:
            async with TestClient(TestServer(_make_app(state))) as client:
                first, second = await asyncio.gather(
                    client.post("/api/crons/j1/run"),
                    client.post("/api/crons/j1/run"),
                )
                assert sorted([first.status, second.status]) == [200, 409]
        finally:
            gate.set()
        # Exactly one run was started despite both requests passing the lookup.
        state.crons.run_job.assert_called_once_with("j1", expected_owner=None, initiator=_CALLER)

    @pytest.mark.asyncio
    async def test_an_agents_run_is_admitted_under_the_person_whose_turn_asked(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An agent's ``cron_trigger`` arrives on the internal transport: its run is the
        person's whose proven calling session asked, not one internal budget all share."""
        admission = SimpleNamespace(
            enabled=True, budget_for_session={"dashboard:alice-tab": "p_alice"}.get
        )
        monkeypatch.setattr(admission_gate, "_SERVICE", admission)
        monkeypatch.setattr(
            internal_caller,
            "_verify_token",
            lambda token: {"tok-alice": "dashboard:alice-tab"}.get(token, ""),
        )

        @web.middleware
        async def _internal(request: web.Request, handler):
            request["internal_auth"] = True
            request[ACTOR_REQUEST_KEY] = ActorContext(
                principal=Principal.system("internal"),
                request_id="r",
                transport=Transport.INTERNAL,
            )
            return await handler(request)

        state = _make_state(_make_job("j1"))
        app = _make_app(state)
        app.middlewares.append(_internal)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/crons/j1/run", headers={"X-Session-Token": "tok-alice"})
            assert resp.status == 200
        state.crons.run_job.assert_called_once_with("j1", expected_owner=None, initiator="p_alice")

    @pytest.mark.asyncio
    async def test_an_apps_run_stays_on_automation(self) -> None:
        """An app's own token starts no person's work: its run has no initiator, so it is
        charged as the app SDK's run of the same job is."""

        @web.middleware
        async def _app_token(request: web.Request, handler):
            request["app"] = "demo"
            request[ACTOR_REQUEST_KEY] = ActorContext(
                principal=identity.app_principal("demo"),
                request_id="r",
                transport=Transport.HTTP,
            )
            return await handler(request)

        job = _make_job("j1")
        job.created_by = "app:demo"
        state = _make_state(job)
        # The route lets an app run only a job it owns, read from the cache.
        state.crons.get_job.return_value = job
        app = _make_app(state)
        app.middlewares.append(_app_token)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/crons/j1/run")
            assert resp.status == 200
        state.crons.run_job.assert_called_once_with("j1", expected_owner=None, initiator="")


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    """Poll the loop until *predicate* holds; the handler starts its run as a
    background task, so the test has to let that task get through its
    off-loop store read before inspecting the service."""
    await async_wait_until(predicate, timeout=timeout)


class TestApiCronRunStaleFinishedTask:
    """A tracked task that has already finished is not a run in flight.

    A task that ends without reaching ``_run_job_isolated``'s ``finally`` leaves its
    claim stored; trusting the claim would answer 409 until the reaper sweep. Runs
    against a REAL ``CronService`` so the guard's self-heal is not mocked away.
    """

    @staticmethod
    def _service(tmp_path: Path) -> tuple[CronService, CronJob]:
        svc = CronService(base_dir=tmp_path)
        job = _make_job("j1")
        svc._jobs = [job]
        svc._save()
        return svc, job

    @staticmethod
    def _state(svc: CronService) -> MagicMock:
        state = MagicMock()
        state.crons = svc
        state.push_refresh = MagicMock()
        return state

    @pytest.mark.asyncio
    async def test_finished_task_left_in_the_maps_does_not_refuse_a_manual_run(
        self, tmp_path: Path
    ) -> None:
        svc, job = self._service(tmp_path)

        async def _died_before_cleanup() -> None:
            raise RuntimeError("run ended without reaching its finally")

        # The state a run leaves behind when its task ends ahead of the
        # try/finally: its claim still stored, holding the finished task and
        # the start stamps.
        stale = asyncio.get_running_loop().create_task(_died_before_cleanup())
        await asyncio.gather(stale, return_exceptions=True)
        assert stale.done()
        svc._claims[job.id] = _RunClaim(
            trigger="scheduled",
            claimed_at=time.time() - 60,
            started_monotonic=platform_compat.awake_now() - 60,
            task=stale,
        )
        assert svc.is_running(job.id)

        state = self._state(svc)
        with patch.object(svc, "_run_job_isolated", new=AsyncMock(return_value=None)) as run:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/crons/j1/run")
                body = await resp.json()
                assert resp.status == 200, (
                    "a finished task left on the job's claim must not refuse a manual run: "
                    f"got {resp.status} {body}"
                )
                # The handler returns before run_job has read the store off-loop;
                # let the real run_job get through its own claim.
                await _wait_until(lambda: run.await_count == 1)
                await _wait_until(lambda: job.id not in svc._claims)

        assert run.await_args is not None
        assert run.await_args.args[0].id == job.id
        # Every trace of the dead run is gone, and the new run released its own.
        assert job.id not in svc._claims

    @pytest.mark.asyncio
    async def test_live_task_still_refuses_a_manual_run(self, tmp_path: Path) -> None:
        """The self-heal must be keyed on ``done()``: a run that is genuinely
        in flight keeps the 409 and keeps its task handle untouched."""
        svc, job = self._service(tmp_path)
        gate = asyncio.Event()

        async def _still_running() -> None:
            await gate.wait()

        live = asyncio.get_running_loop().create_task(_still_running())
        svc._claim_run(job.id, "scheduled").task = live

        state = self._state(svc)
        try:
            with patch.object(svc, "_run_job_isolated", new=AsyncMock(return_value=None)) as run:
                async with TestClient(TestServer(_make_app(state))) as client:
                    resp = await client.post("/api/crons/j1/run")
                    assert resp.status == 409
                    body = await resp.json()
            assert body["error"] == "job is already running"
            assert svc._claims[job.id].task is live
            assert job.id in svc._claims
            assert not live.done()
            run.assert_not_awaited()
        finally:
            gate.set()
            await live
