"""The reasons a time-limit stop writes, as the Schedule page reads them.

The Schedule page shows "Timeout", not "Failed", for a run stopped at the job's
time limit (``timeout_secs``), while ``last_status`` stays ``error``. It
recognises the stop by the opening of the reason, a pattern it reads from
``website/src/lib/backendPhrases.json`` (backend prose the UI matches), so a
reworded reason must fail here rather than turn the badge back into "Failed".
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from slack_gateway_cron_exec_coverage_helpers import _blind_sel, _cron_cb, _job, _make_orchestrator
from test_cron_flags_by_job_kind import _agent_job, _one_second_allowances

from kiro_crew.cron import CronJob, CronService
from kiro_crew.testing.wait import finished


def _pattern() -> re.Pattern[str]:
    phrases = json.loads(
        (Path(__file__).resolve().parents[1] / "website/src/lib/backendPhrases.json").read_text(
            encoding="utf-8"
        )
    )
    assert "cronTimedOutPattern" in phrases, "backendPhrases.json has no cronTimedOutPattern"
    return re.compile(phrases["cronTimedOutPattern"])


def test_a_run_past_its_own_deadline_reads_as_a_time_out(tmp_path: Path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = _agent_job(timeout_secs=1)  # flake-ok: the deadline is the value under test

    async def never_finishes(_job: CronJob) -> None:
        await asyncio.Event().wait()

    svc._on_job = never_finishes
    with _one_second_allowances():
        asyncio.run(finished(svc._execute_with_timeout(job), "the job's own deadline"))

    assert job.last_status == "error"
    assert _pattern().match(job.last_error or ""), job.last_error


@pytest.mark.asyncio
async def test_a_reaped_run_reads_as_a_time_out(tmp_path: Path) -> None:
    svc = CronService(base_dir=tmp_path)
    running = svc.add_job(name="hanger", message="m", every_secs=60)
    claim = svc._claim_run(running.id, "scheduled")

    await svc._force_reap(running.id, 5.0, 1, claim=claim)

    reaped = CronService(base_dir=tmp_path).get_job(running.id)
    assert reaped is not None and reaped.last_status == "error"
    assert _pattern().match(reaped.last_error or ""), reaped.last_error


@pytest.mark.asyncio
async def test_a_command_at_its_own_limit_reads_as_a_time_out() -> None:
    job = _job(command="sleep 60", timeout=7)  # flake-ok: the limit is the value under test
    stopped = {"status": "error", "output": "Error: x", "exit_code": -1, "timed_out": True}
    async with _cron_cb(_make_orchestrator(), sel_obj=_blind_sel(), command_result=stopped) as cb:
        await cb(job)

    assert job.last_status == "error"
    assert job.last_error == "Timed out after 7s" and _pattern().match(job.last_error)


def test_an_ordinary_failure_does_not_read_as_a_time_out() -> None:
    assert not _pattern().match("command failed (exit_code=1)")
    assert not _pattern().match("Script exited with code 1.\nstderr: Timed out after 5s")
