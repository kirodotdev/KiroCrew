"""A shell refusal answered from a cached probe failure does not count toward auto-pause.

A failed POSIX-strict probe is believed for ``_POSIX_STRICT_RETRY_SECS``. A command
cron firing every minute meets that cached failure four times before the re-probe,
so counting each one auto-paused the job at its fifth refusal, before the re-probe
could ever run for it. Each job counts each probe failure once, whichever job probed.
"""

from __future__ import annotations

import errno
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.slack.gateway as gw_mod
from kiro_crew import cron_script


@pytest.fixture
def failing_probe(monkeypatch):
    """A /bin/sh whose probe fails, on a frozen clock the test moves."""
    monkeypatch.setattr(cron_script, "_POSIX_STRICT_CACHE", {})
    monkeypatch.setattr(cron_script, "_BRACE_OFF_SHELLS", {})
    monkeypatch.setattr(cron_script.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(cron_script.os.path, "isfile", lambda p: p == "/bin/sh")
    clock = {"now": 1000.0, "probes": 0, "passes": False}
    monkeypatch.setattr(cron_script, "_now", lambda: clock["now"])

    def _probe(shell: str, brace_off: bool) -> bool:
        clock["probes"] += 1
        return clock["passes"]

    monkeypatch.setattr(cron_script, "_probe_one_form", _probe)
    return clock


def test_only_a_refusal_from_a_failure_the_job_already_counted_is_marked_cached(failing_probe):
    first = cron_script.run_command_sandboxed("echo hi", job_id="a")
    assert first["status"] == "error"
    assert "No usable POSIX shell" in first["output"]
    assert "shell_refusal_cached" not in first
    assert failing_probe["probes"] == 2

    failing_probe["now"] += 60.0
    cached = cron_script.run_command_sandboxed("echo hi", job_id="a")
    assert cached["status"] == "error"
    assert cached["shell_refusal_cached"] is True
    assert failing_probe["probes"] == 2

    failing_probe["now"] += cron_script._POSIX_STRICT_RETRY_SECS
    reprobed = cron_script.run_command_sandboxed("echo hi", job_id="a")
    assert "shell_refusal_cached" not in reprobed
    assert failing_probe["probes"] == 4


def test_a_job_that_only_meets_another_jobs_fresh_failure_counts_each_one(failing_probe):
    """Job a re-probes each time; job b, never probing, still counts every new failure."""
    for _ in range(3):
        assert "shell_refusal_cached" not in cron_script.run_command_sandboxed(
            "echo hi", job_id="a"
        )
        failing_probe["now"] += 1.0
        b = cron_script.run_command_sandboxed("echo hi", job_id="b")
        assert b["status"] == "error"
        assert "shell_refusal_cached" not in b
        failing_probe["now"] += cron_script._POSIX_STRICT_RETRY_SECS
    assert failing_probe["probes"] == 6


def test_two_failing_shells_whose_stamps_drift_charge_a_job_once_per_round(
    monkeypatch, failing_probe
):
    """Another job re-probes one shell while the other's failure is believed: same round for a."""
    monkeypatch.setattr(cron_script.os.path, "isfile", lambda p: p in ("/bin/sh", "/usr/bin/sh"))
    stub = cron_script._probe_one_form

    def _slow_second_shell(shell: str, brace_off: bool) -> bool:
        if shell == "/usr/bin/sh":
            failing_probe["now"] += 5.0
        return stub(shell, brace_off)

    monkeypatch.setattr(cron_script, "_probe_one_form", _slow_second_shell)

    # Round one: both shells fail, /usr/bin/sh's failure is believed 10 s longer.
    assert "shell_refusal_cached" not in cron_script.run_command_sandboxed("echo hi", job_id="a")
    # Job b re-probes /bin/sh alone; /usr/bin/sh's round-one failure is still believed.
    failing_probe["now"] = 1000.0 + cron_script._POSIX_STRICT_RETRY_SECS
    assert "shell_refusal_cached" not in cron_script.run_command_sandboxed("echo hi", job_id="b")
    failing_probe["now"] += 1.0
    drifted = cron_script.run_command_sandboxed("echo hi", job_id="a")
    assert drifted["shell_refusal_cached"] is True
    # Round two ends once /usr/bin/sh is probed again: a new failure for job a.
    failing_probe["now"] += 10.0
    assert "shell_refusal_cached" not in cron_script.run_command_sandboxed("echo hi", job_id="a")
    assert failing_probe["probes"] == 4 + 2 + 2


def test_a_refusal_with_no_candidate_shell_is_not_marked_cached(monkeypatch, failing_probe):
    """No shell to probe leaves no failure to charge once: every refusal counts."""
    monkeypatch.setattr(cron_script.os.path, "isfile", lambda p: False)
    for _ in range(2):
        refused = cron_script.run_command_sandboxed("echo hi", job_id="a")
        assert refused["status"] == "error"
        assert "shell_refusal_cached" not in refused


def _gw(monkeypatch, run):
    from cron_gateway_integration_helpers import _make_gw

    gw = _make_gw()
    gw._alert_cron_failure = AsyncMock()
    gw._deliver_script_result = AsyncMock()
    monkeypatch.setattr(gw_mod, "sel", MagicMock(name="sel"))
    monkeypatch.setattr(gw_mod, "_await_cron_fire_time_gate", AsyncMock(return_value=(None, False)))

    async def _pool(fn, handoff, job, runner, *args, timeout=None):
        return run(job.id)

    monkeypatch.setattr(gw_mod, "run_in_cron_pool", _pool)
    return gw


@pytest.mark.asyncio
async def test_an_every_minute_job_reaches_the_reprobe_unpaused(monkeypatch, failing_probe):
    """One failed probe and four cached refusals leave the job enabled; the re-probe counts."""
    from cron_gateway_integration_helpers import _make_command_job

    gw = _gw(
        monkeypatch, lambda job_id: cron_script.run_command_sandboxed("echo hi", job_id=job_id)
    )
    job = _make_command_job()
    assert job.auto_pause_limit() == 5

    for _ in range(5):
        await gw._cron_run_command(job)
        assert job.last_status == "error"
        failing_probe["now"] += 60.0

    assert job.consecutive_failures == 1
    assert job.enabled and not job.auto_paused
    assert gw._alert_cron_failure.await_count == 5

    # Past the retry interval the next run re-probes, and that run counts.
    await gw._cron_run_command(job)
    assert job.consecutive_failures == 2
    assert job.enabled


@pytest.mark.asyncio
async def test_an_every_minute_job_runs_again_once_the_reprobe_passes(monkeypatch, failing_probe):
    """One failed probe, four cached refusals, then a passing re-probe runs the command."""
    from cron_gateway_integration_helpers import _make_command_job

    ran: list[str] = []

    def _run(job_id: str) -> dict:
        # The command's spawn is stubbed: past a shell that resolves, report a clean run.
        if cron_script._resolve_command_shell() == "/bin/sh":
            ran.append("/bin/sh")
            return {"status": "ok", "output": "hi\n", "exit_code": 0}
        return cron_script.run_command_sandboxed("echo hi", job_id=job_id)

    gw = _gw(monkeypatch, _run)
    job = _make_command_job()

    for _ in range(5):
        await gw._cron_run_command(job)
        failing_probe["now"] += 60.0
    # The scheduler never fires a paused job, so the job must still be enabled here.
    assert job.enabled and not job.auto_paused
    failing_probe["passes"] = True
    await gw._cron_run_command(job)

    assert ran == ["/bin/sh"]
    assert job.last_status == "ok"
    assert job.consecutive_failures == 0
    assert job.enabled and not job.auto_paused
    gw._deliver_script_result.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_probed_refusal_still_counts(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    refusal = {"status": "error", "output": "Error: No usable POSIX shell", "exit_code": -1}
    gw = _gw(monkeypatch, lambda job_id: dict(refusal))
    job = _make_command_job()

    for _ in range(5):
        await gw._cron_run_command(job)

    assert job.consecutive_failures == 5
    assert job.auto_paused and not job.enabled


def test_a_full_disk_is_named_and_the_next_run_tries_again(monkeypatch):
    """A probe that could not start for lack of space says nothing about the shell."""
    monkeypatch.setattr(cron_script, "_POSIX_STRICT_CACHE", {})
    monkeypatch.setattr(cron_script, "_BRACE_OFF_SHELLS", {})
    monkeypatch.setattr(cron_script.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(cron_script.os.path, "isfile", lambda p: p == "/bin/sh")
    clock = {"now": 1200.0, "full": True}
    monkeypatch.setattr(cron_script, "_now", lambda: clock["now"])

    def _launch(argv, *args, **kwargs):
        if clock["full"]:
            raise OSError(errno.ENOSPC, "No space left on device")
        return subprocess.CompletedProcess(argv, 0, "x.{a,a}\n", "")

    monkeypatch.setattr(cron_script, "_run_sandboxed_once_more_after_a_config_save", _launch)

    first = cron_script.run_command_sandboxed("echo hi", job_id="a")
    assert "the disk is full" in first["output"]
    assert "POSIX shell" not in first["output"]
    assert "shell_refusal_cached" not in first

    # A minute job on a disk that stays full counts one failure per interval, not one per run.
    clock["now"] += 60.0
    assert cron_script.run_command_sandboxed("echo hi", job_id="a")["shell_refusal_cached"] is True
    clock["now"] += cron_script._POSIX_STRICT_RETRY_SECS
    again = cron_script.run_command_sandboxed("echo hi", job_id="a")
    assert "shell_refusal_cached" not in again

    clock["now"] += 1.0
    clock["full"] = False
    assert cron_script._resolve_command_shell() == "/bin/sh"
