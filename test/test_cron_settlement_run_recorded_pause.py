"""A scheduled reap or cancel of a run that counted its own failure, at the limit it
started with: the stored limit decides the pause, as the result merge does."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.cron import _AUTO_PAUSE_THRESHOLD, CronJob, CronSchedule, CronService, _RunClaim

_OCCURRENCE_AT = 1_767_333_600.0
_RAISED = _AUTO_PAUSE_THRESHOLD * 2
# Who saves the limit during the run, and whether this service's tick then reloads the store
# (after a save of its list put the run's failure in it, or not), unlisting the run's object.
_WRITERS = ["this service", "other process", "other process, tick", "save, other process, tick"]


def _service(tmp_path: Path) -> tuple[CronService, CronJob]:
    service = CronService(base_dir=tmp_path)
    job = CronJob(
        id="ab12cd34",
        name="hourly report",
        message="go",
        schedule=CronSchedule(kind="cron", cron_expr="5 * * * *"),
        timezone="UTC",
        last_run_ts=_OCCURRENCE_AT - 3600,
        consecutive_failures=_AUTO_PAUSE_THRESHOLD - 1,
    )
    service._jobs = [job]
    service._save()
    return service, job


def _stored(tmp_path: Path) -> CronJob:
    job = CronService(base_dir=tmp_path).get_job("ab12cd34")
    assert job is not None
    return job


async def _end_scheduled_run(service: CronService, job: CronJob, terminal: str) -> None:
    started = job.auto_paused_at_start is not None  # a run stamps it as it starts
    claim = _RunClaim(
        trigger="scheduled",
        claimed_at=_OCCURRENCE_AT,
        started_monotonic=1.0 if started else None,
        outcome_reset=started,
        job=job if started else None,
        task=MagicMock(done=MagicMock(return_value=False)),
    )
    service._claims[job.id] = claim
    service._history.append = AsyncMock()  # type: ignore[method-assign]
    with patch("kiro_crew.cron.cron_script.kill_running_process", return_value=False):
        if terminal == "cancel":
            assert await service.cancel(job.id) is True
        else:
            await service._force_reap(job.id, elapsed=1900, claim=claim)


def _save_limit(tmp_path: Path, service: CronService, writer: str, limit: int) -> None:
    """Save ``limit`` as ``writer`` (one of ``_WRITERS``) does."""
    if writer.startswith("save"):
        service._save()  # another job's result saves the list, this run's failure with it
    other = service if writer == "this service" else CronService(base_dir=tmp_path)
    assert other.update_job("ab12cd34", auto_pause_after_failures=limit)
    if writer.endswith("tick"):
        service._tick_scan_locked()


def _pause_audits(sel: MagicMock) -> list[str]:
    calls = sel.return_value.log_tool_invocation.call_args_list
    return [c.kwargs["outcome"] for c in calls if c.kwargs.get("tool_kind") == "cron_auto_pause"]


def _assert_saved(tmp_path: Path, service: CronService, *, running: bool, why: str) -> CronJob:
    """The job as stored, and as the service that ran it lists it, without a reload."""
    stored = _stored(tmp_path)
    assert (stored.enabled, stored.auto_paused) == (running, not running), why
    listed = service.get_job("ab12cd34")
    assert listed is not None and (listed.enabled, listed.auto_paused) == (running, not running)
    return stored


@pytest.mark.asyncio
@pytest.mark.parametrize("writer", _WRITERS)
@pytest.mark.parametrize("terminal", ["reap", "cancel"])
@pytest.mark.parametrize("stored_limit", [0, _RAISED])
async def test_a_limit_raised_during_the_run_keeps_the_job_running(
    tmp_path: Path, terminal: str, stored_limit: int, writer: str
) -> None:
    service, job = _service(tmp_path)
    job.auto_paused_at_start = False  # stamped when the scheduled run started
    with patch("kiro_crew.sel.sel") as sel:
        # The run counts its failure on its own object, which reaches the start limit and pauses.
        job.record_failure()
        assert (job.consecutive_failures, job.auto_paused) == (_AUTO_PAUSE_THRESHOLD, True)
        # Meanwhile the person raises the limit (or turns auto-pause off).
        _save_limit(tmp_path, service, writer, stored_limit)
        # The run then ends on a scheduled reap or cancel, not on its result merge.
        await _end_scheduled_run(service, job, terminal)

    why = f"the job was saved auto-paused although its stored limit is {stored_limit}"
    stored = _assert_saved(tmp_path, service, running=True, why=why)
    assert stored.consecutive_failures == _AUTO_PAUSE_THRESHOLD
    assert stored.auto_pause_after_failures == stored_limit
    assert _pause_audits(sel) == ["auto_paused", "auto_pause_cleared"]


@pytest.mark.asyncio
@pytest.mark.parametrize("writer", _WRITERS)
@pytest.mark.parametrize("terminal", ["reap", "cancel"])
@pytest.mark.parametrize("auth_expiry", [False, True])
async def test_a_limit_lowered_during_the_run_pauses_the_job(
    tmp_path: Path, terminal: str, writer: str, auth_expiry: bool
) -> None:
    service, job = _service(tmp_path)
    lowered = _AUTO_PAUSE_THRESHOLD - 2
    job.consecutive_failures = lowered - 1
    service._save()
    job.auto_paused_at_start = False
    with patch("kiro_crew.sel.sel") as sel:
        # It reaches the lowered limit, not the one the run started with.
        job.record_failure(auth_expiry=auth_expiry)
        assert (job.consecutive_failures, job.auto_paused) == (lowered, False)
        _save_limit(tmp_path, service, writer, lowered)
        await _end_scheduled_run(service, job, terminal)

    why = "the job reached its stored limit and was left on its schedule"
    if auth_expiry:
        why = "an expired sign-in paused the job at its stored limit"
    stored = _assert_saved(tmp_path, service, running=auth_expiry, why=why)
    assert stored.consecutive_failures == lowered
    assert _pause_audits(sel) == ([] if auth_expiry else ["auto_paused"])


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["reap", "cancel"])
async def test_a_resume_a_reload_brings_during_the_run_stands(
    tmp_path: Path, terminal: str
) -> None:
    service, job = _service(tmp_path)
    job.auto_paused_at_start = False
    with patch("kiro_crew.sel.sel"):
        job.record_failure()  # the run pauses itself, and a save shows the person the pause
        service._save()
        assert CronService(base_dir=tmp_path).enable_job("ab12cd34", True)  # they resume it
        service._tick_scan_locked()
        await _end_scheduled_run(service, job, terminal)

    why = "the run's end auto-paused a job the person resumed during the run"
    stored = _assert_saved(tmp_path, service, running=True, why=why)
    assert stored.consecutive_failures == (1 if terminal == "reap" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["reap", "cancel"])
async def test_an_unstarted_run_ignores_the_last_failure(tmp_path: Path, terminal: str) -> None:
    service, job = _service(tmp_path)
    job.consecutive_failures = _AUTO_PAUSE_THRESHOLD - 3
    with patch("kiro_crew.sel.sel") as sel:
        job.record_failure()  # the last run's: the listed job keeps its runtime-only flag
        _save_limit(tmp_path, service, "this service", job.consecutive_failures)
        await _end_scheduled_run(service, job, terminal)  # ended before its run started

    why = "a run ended before it started paused the job for the last run's failure"
    _assert_saved(tmp_path, service, running=True, why=why)
    assert _pause_audits(sel) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["reap", "cancel"])
async def test_a_held_record_lifts_the_pause_a_reload_brings_back(
    tmp_path: Path, terminal: str
) -> None:
    """A save put the run's pause in the store and the terminal write failed, so the record
    is held: the reload before its retry brings the pause back, and the stored limit lifts it."""
    service, job = _service(tmp_path)
    job.auto_paused_at_start = False
    with patch("kiro_crew.sel.sel"):
        job.record_failure()
        service._save()  # another job's result saves the list, this run's pause with it
        _save_limit(tmp_path, service, "other process", _RAISED)
        with patch.object(service, "_save", side_effect=OSError("terminal write failed")):
            await _end_scheduled_run(service, job, terminal)
        assert set(service._held_run_records) == {job.id}
        CronService(base_dir=tmp_path).add_job(name="unrelated", message="m", every_secs=3600)
        service._tick_scan_locked()

    assert service._held_run_records == {}
    why = f"the held record saved the job auto-paused although its stored limit is {_RAISED}"
    stored = _assert_saved(tmp_path, service, running=True, why=why)
    assert stored.consecutive_failures == _AUTO_PAUSE_THRESHOLD


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["reap", "cancel"])
async def test_a_limit_raised_before_the_terminal_write_keeps_the_job_running(
    tmp_path: Path, terminal: str
) -> None:
    """A limit raised between the record's hold and the terminal write decides that write."""
    service, job = _service(tmp_path)
    job.auto_paused_at_start = False
    real_merge = service._merge_terminal_state_locked

    def raised_before_the_merge(*args: object, **kwargs: object) -> str | None:
        _save_limit(tmp_path, service, "this service", _RAISED)
        return real_merge(*args, **kwargs)

    service._merge_terminal_state_locked = raised_before_the_merge  # type: ignore[method-assign]
    with patch("kiro_crew.sel.sel"):
        job.record_failure()
        await _end_scheduled_run(service, job, terminal)

    assert service._held_run_records == {}
    why = f"the terminal write saved the job auto-paused although its stored limit is {_RAISED}"
    _assert_saved(tmp_path, service, running=True, why=why)
