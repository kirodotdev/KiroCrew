"""A shown-in-chat cron run that ends without a result still writes its tab.

A persistent agent cron gets its ``cron-<id>`` tab at run start, and delivery
writes the run's prompt and result rows into it and into the ``cron:<id>``
transcript. A run its deadline ends (the reaper) or whose turn raises never
reaches delivery, so without its own writer the tab and the transcript a
follow-up turn replays show nothing for that run.

Driven through the gateway's real cron callback (``_init_cron``), a real
``CronService`` claim, run task, ``_force_reap`` and ``cancel``, and a real
``DashboardState`` whose ``ConversationLog`` sits on ``tmp_path``. Only the
agent turn (``stream_and_collect``) and the session processes are faked.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from cron_gateway_integration_helpers import _make_gw_for_llm
from cron_reaper_helpers import _kill_seam, _mock_sessions

from kiro_crew import execution_context, runtime_death
from kiro_crew.acp.client import AcpProcessDied
from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.dashboard import cron_run_ending
from kiro_crew.slack import gateway as gw_mod
from kiro_crew.testing.wait import async_wait_until, await_until

JOB_ID = "tabjob"
SLOT = f"cron-{JOB_ID}"
KEY = f"cron:{JOB_ID}"
REAP_REASON = "Reaped after 1860s (exceeded 1800s deadline)"

# The kill path refuses every real signal (``cron_reaper_helpers._kill_seam``).
_kill_seam = _kill_seam


def _rows(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [
        (str(r.get("role")), str(r.get("content") or ""))
        for r in rows
        if r.get("role") in ("user", "assistant")
    ]


class _Harness:
    """One gateway, its real cron service, and a turn whose ending each test picks."""

    def __init__(self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self.home = tmp_path
        self.state = _make_state(tmp_path)
        self.started = asyncio.Event()
        self.killed = asyncio.Event()
        self.handled = asyncio.Event()
        self.ending = "result"
        # "killed" only: the reset returns at once, so the reaper's cancel and
        # the turn's failure handler land in whichever order the loop gives.
        self.race = False
        self.turns = 0
        self.second_turn = asyncio.Event()
        self.on_job: Any = None

        gw = _make_gw_for_llm()
        gw._no_crons = True
        gw.dashboard_state = self.state
        gw.subagent_mgr = None
        gw.sessions.get_or_create = AsyncMock(return_value=(MagicMock(cwd=""), True, False))
        gw.sessions.is_busy = MagicMock(return_value=False)
        gw._deliver_cron_to_channel = AsyncMock(return_value=False)
        gw._deliver_failure_alert = AsyncMock(return_value=(False, True, False))
        real_failure = gw._cron_single_failure

        async def _single_failure(*args: Any, **kwargs: Any) -> None:
            try:
                await real_failure(*args, **kwargs)
            finally:
                self.handled.set()

        gw._cron_single_failure = _single_failure
        self.gw = gw

        def _create(on_job: Any = None, **_kw: Any) -> CronService:
            self.on_job = on_job
            return CronService(base_dir=self.home / "cron", on_job=on_job)

        monkeypatch.setattr(
            gw_mod, "CronService", SimpleNamespace(create=AsyncMock(side_effect=_create))
        )
        monkeypatch.setattr(gw_mod, "sel", MagicMock(name="sel"))
        monkeypatch.setattr(
            gw_mod, "_await_cron_fire_time_gate", AsyncMock(return_value=(None, False))
        )
        monkeypatch.setattr(gw_mod, "publish_turn_identity", AsyncMock())
        monkeypatch.setattr(gw_mod, "persist_token_record_async", AsyncMock())
        monkeypatch.setattr(gw_mod, "_subagent_work_pending", AsyncMock(return_value=False))
        monkeypatch.setattr(
            gw_mod, "run_in_embed_pool", AsyncMock(return_value=("full prompt", None))
        )
        monkeypatch.setattr(gw_mod, "stream_and_collect", self._stream)
        monkeypatch.setattr(execution_context, "bind_session_execution", MagicMock())
        monkeypatch.setattr(gw_mod.live, "snapshot", lambda: None)
        monkeypatch.setattr("kiro_crew.mcp_cron._vet_cron_capability_governance", lambda *_a: None)
        runtime_death._reset_for_tests()

    async def _stream(self, _client: Any, _msg: str, **kw: Any) -> str:
        self.turns += 1
        if self.turns > 1:
            # A later run of the job: its turn starts and stays put.
            self.second_turn.set()
            await asyncio.Event().wait()
        self.started.set()
        if self.ending == "result":
            kw["on_complete"](SimpleNamespace(stop_reason="end_turn"))
            return "Checked the backups: all three are fresh."
        if self.ending == "error":
            raise RuntimeError("backend refused the prompt")
        # Wait for the teardown's session reset. "killed" then dies as the shared
        # runtime does when its provider is shut down under a prompt; "hang"
        # stays put until the teardown cancels the run's task.
        await self.killed.wait()
        if self.ending == "hang":
            await asyncio.Event().wait()
        raise AcpProcessDied("Runtime process died during prompt: killed (provider shutdown)")

    async def _reset(self, _key: str, **_kw: Any) -> bool:
        self.killed.set()
        if self.ending == "killed" and not self.race:
            # The turn's failure handler runs while the teardown still holds
            # the run, as it does when the reset's kill makes the prompt raise.
            await await_until(self.handled, what="the killed turn's failure handler")
        return True

    async def service(self) -> CronService:
        """The cron service ``_init_cron`` built and wired its alerts on.

        The dashboard is attached after ``_init_cron``, as the gateway boots them.
        """
        self.gw.dashboard_state = None
        await self.gw._init_cron()
        self.gw.dashboard_state = self.state
        svc = self.gw.cron_svc
        assert isinstance(svc, CronService) and self.on_job is not None
        svc._sessions = _mock_sessions()
        svc._sessions.reset = AsyncMock(side_effect=self._reset)
        return svc

    def job(self, **overrides: Any) -> CronJob:
        fields: dict[str, Any] = {
            "id": JOB_ID,
            "name": "backup check",
            "message": "Check the backups.",
            "schedule": CronSchedule(kind="every", every_secs=3600),
            # No schedule jitter, so the run starts its turn at once.
            "strict_schedule": True,
        }
        fields.update(overrides)
        return CronJob(**fields)

    async def run(
        self,
        svc: CronService,
        job: CronJob,
        teardown: str = "",
        *,
        reload: bool = False,
        second_run: bool = False,
    ) -> None:
        svc._jobs = [job]
        svc._save()
        claim = svc._claim_run(job.id, "scheduled")
        task = asyncio.create_task(svc._run_job_isolated(job, claim))
        claim.task = task
        if teardown == "reap":
            await await_until(self.started, what="the run's turn")
            if reload:
                # A store reload mid-run swaps the registry's job for a fresh copy.
                svc._jobs = [dataclasses.replace(job)]
            if second_run:
                await self._reap_with_a_second_run_before_the_alert(svc, job, claim)
            else:
                await svc._force_reap(job.id, 1860, 1800, claim=claim)
        elif teardown == "cancel":
            await await_until(self.started, what="the run's turn")
            await svc.cancel(job.id)
        with contextlib.suppress(asyncio.CancelledError):
            await await_until(task, what="the run task")
        for alert in list(svc._timeout_alerts):
            await await_until(alert, what="the timeout alert")
        for write in list(cron_run_ending._RUN_ENDING_WRITES):
            await await_until(write, what="the run-ending write")

    async def _reap_with_a_second_run_before_the_alert(
        self, svc: CronService, job: CronJob, claim: Any
    ) -> None:
        """Reap, and start the job's next run while the reaper files its history row.

        The reaper alerts after that row, so the next run has reset the job's
        runtime-only fields by the time the alert is started.
        """
        filing, release = asyncio.Event(), asyncio.Event()
        real_append = svc._history.append

        async def _held_append(record: Any) -> None:
            if record.status == "timeout":
                filing.set()
                await await_until(release, what="the test's release of the reaper")
            await real_append(record)

        svc._history.append = _held_append  # type: ignore[method-assign]
        reap = asyncio.create_task(svc._force_reap(job.id, 1860, 1800, claim=claim))
        await await_until(filing, what="the reaper's history row")
        second = svc._claim_run(job.id, "manual")
        second.task = asyncio.create_task(svc._run_job_isolated(job, second))
        await await_until(self.second_turn, what="the second run's turn")
        release.set()
        await await_until(reap, what="the reap")
        await svc.cancel(job.id)
        with contextlib.suppress(asyncio.CancelledError):
            await await_until(second.task, what="the cancelled second run")

    def tab(self) -> list[tuple[str, str]]:
        slot = self.state.get_slot(SLOT)
        assert slot is not None, "the run's tab was never minted"
        return _rows(list(slot.messages))

    def _durable(self) -> list[tuple[str, str]]:
        return _rows(self.state.conversation_log.read_messages(KEY))

    async def transcript(self) -> list[tuple[str, str]]:
        """The ``cron:<id>`` rows, once the tab's off-loop durable copy has landed."""
        slot = self.state.get_slot(SLOT)
        owed = len(_rows(list(slot.messages))) if slot is not None else 0
        await async_wait_until(
            lambda: len(self._durable()) >= owed,
            off_loop=True,
            describe=lambda: f"cron:{JOB_ID} holds {self._durable()}, the tab {owed} rows",
        )
        return self._durable()


@pytest.fixture
def harness(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, _kill_seam: None) -> _Harness:
    h = _Harness(tmp_path, monkeypatch)
    yield h
    runtime_death._reset_for_tests()


def _assert_ending_pair(rows: list[tuple[str, str]], reason: str, where: str) -> None:
    assert [role for role, _ in rows] == ["user", "assistant"], f"{where}: {rows}"
    assert rows[0][1].startswith("# Cron Run: backup check"), f"{where}: {rows}"
    assert rows[0][1].endswith("Check the backups."), f"{where}: {rows}"
    assert rows[1][1].startswith("# Cron Job Result: backup check"), f"{where}: {rows}"
    assert "The run ended without a result: " in rows[1][1], f"{where}: {rows}"
    assert reason in rows[1][1], f"{where}: {rows}"


@pytest.mark.asyncio
async def test_a_reaped_run_whose_turn_raises_writes_one_pair_naming_the_reap(
    harness: _Harness,
) -> None:
    harness.ending = "killed"
    svc = await harness.service()

    await harness.run(svc, harness.job(), teardown="reap")

    assert harness.handled.is_set(), "the killed turn never reached its failure handler"
    for where, rows in (("tab", harness.tab()), ("transcript", await harness.transcript())):
        _assert_ending_pair(rows, "ran past its time limit and was stopped", where)
        assert "killed (provider shutdown)" in rows[1][1], f"{where}: {rows}"


@pytest.mark.asyncio
async def test_a_reaped_run_whose_reset_does_not_wait_writes_one_pair(
    harness: _Harness,
) -> None:
    harness.ending = "killed"
    harness.race = True
    svc = await harness.service()

    await harness.run(svc, harness.job(), teardown="reap")

    for where, rows in (("tab", harness.tab()), ("transcript", await harness.transcript())):
        _assert_ending_pair(rows, "", where)


@pytest.mark.asyncio
async def test_a_reaped_run_after_a_store_reload_writes_one_pair(harness: _Harness) -> None:
    harness.ending = "killed"
    svc = await harness.service()

    await harness.run(svc, harness.job(), teardown="reap", reload=True)

    for where, rows in (("tab", harness.tab()), ("transcript", await harness.transcript())):
        _assert_ending_pair(rows, "ran past its time limit and was stopped", where)


@pytest.mark.asyncio
async def test_a_reaped_run_that_recorded_its_result_writes_no_ending_after_a_reload(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _stuck_delivery(*_a: Any, **_kw: Any) -> None:
        harness.started.set()
        await asyncio.Event().wait()

    # The turn returns its result, then delivery hangs until the reaper ends it.
    monkeypatch.setattr("kiro_crew.dashboard.mate_thread_wakes.note_cron_result", _stuck_delivery)
    svc = await harness.service()

    await harness.run(svc, harness.job(), teardown="reap", reload=True)

    assert not any("without a result" in text for _, text in harness.tab())


@pytest.mark.asyncio
async def test_a_second_run_started_before_the_reapers_alert_does_not_change_its_row(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reaped run recorded its result; the next run resets that mark before the alert."""

    async def _stuck_delivery(*_a: Any, **_kw: Any) -> None:
        harness.started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("kiro_crew.dashboard.mate_thread_wakes.note_cron_result", _stuck_delivery)
    svc = await harness.service()
    job = harness.job()

    await harness.run(svc, job, teardown="reap", second_run=True)

    assert harness.second_turn.is_set() and not job.result_produced
    assert not any("without a result" in text for _, text in harness.tab())


@pytest.mark.asyncio
async def test_a_reaped_run_the_reaper_reports_writes_the_reap_reason(harness: _Harness) -> None:
    harness.ending = "hang"
    svc = await harness.service()

    await harness.run(svc, harness.job(), teardown="reap")

    assert not harness.handled.is_set(), "a cancelled turn reached its failure handler"
    _assert_ending_pair(harness.tab(), REAP_REASON, "tab")
    _assert_ending_pair(await harness.transcript(), REAP_REASON, "transcript")


@pytest.mark.asyncio
async def test_a_raised_turn_writes_its_prompt_and_the_error(harness: _Harness) -> None:
    harness.ending = "error"
    svc = await harness.service()

    await harness.run(svc, harness.job())

    _assert_ending_pair(harness.tab(), "backend refused the prompt", "tab")
    _assert_ending_pair(await harness.transcript(), "backend refused the prompt", "transcript")


@pytest.mark.asyncio
async def test_a_silent_jobs_reaped_run_still_writes_the_pair(harness: _Harness) -> None:
    harness.ending = "hang"
    svc = await harness.service()

    await harness.run(svc, harness.job(silent=True), teardown="reap")

    _assert_ending_pair(harness.tab(), REAP_REASON, "tab")
    _assert_ending_pair(await harness.transcript(), REAP_REASON, "transcript")


@pytest.mark.asyncio
async def test_a_run_with_a_result_writes_one_pair(harness: _Harness) -> None:
    svc = await harness.service()

    await harness.run(svc, harness.job())

    for where, rows in (("tab", harness.tab()), ("transcript", await harness.transcript())):
        assert [role for role, _ in rows] == ["user", "assistant"], f"{where}: {rows}"
        assert rows[1][1].startswith("# Cron Job Result: backup check"), f"{where}: {rows}"
        assert "all three are fresh" in rows[1][1], f"{where}: {rows}"
        assert "without a result" not in rows[1][1], f"{where}: {rows}"


@pytest.mark.asyncio
async def test_a_run_whose_delivery_fails_after_its_result_writes_no_ending(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.mate_thread_wakes.note_cron_result",
        AsyncMock(side_effect=RuntimeError("delivery broke")),
    )
    svc = await harness.service()

    await harness.run(svc, harness.job())

    assert harness.handled.is_set(), "the delivery failure never reached the failure handler"
    assert not any("without a result" in text for _, text in harness.tab())


@pytest.mark.asyncio
async def test_a_cancelled_run_writes_nothing(harness: _Harness) -> None:
    harness.ending = "killed"
    svc = await harness.service()

    await harness.run(svc, harness.job(), teardown="cancel")

    assert harness.handled.is_set(), "the killed turn never reached its failure handler"
    assert harness.tab() == []
    assert await harness.transcript() == []


@pytest.mark.asyncio
async def test_a_cancelled_run_sends_no_failure_alert(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cancel's kill makes the turn raise, but the user stopped it: nothing alerts or counts."""
    harness.ending = "killed"
    svc = await harness.service()
    job = harness.job()
    bells = MagicMock(wraps=harness.state.notify)
    monkeypatch.setattr(harness.state, "notify", bells)

    await harness.run(svc, job, teardown="cancel")

    assert harness.handled.is_set(), "the killed turn never reached its failure handler"
    harness.gw._deliver_failure_alert.assert_not_awaited()
    assert not [c for c in bells.call_args_list if "Job failed" in str(c)], bells.call_args_list
    assert job.consecutive_failures == 0


@pytest.mark.asyncio
async def test_a_hidden_jobs_failed_run_writes_nothing(harness: _Harness) -> None:
    harness.ending = "error"
    svc = await harness.service()

    await harness.run(svc, harness.job(hide_in_chat=True))

    assert harness.state.get_slot(SLOT) is None
    assert await harness.transcript() == []
