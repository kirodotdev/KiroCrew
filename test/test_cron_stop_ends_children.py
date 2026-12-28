"""``CronService.stop()`` ends the script and command children of the runs it cuts.

A child has a session of its own, so it went on after the gateway stopped, with the old
gateway's secret, while its run's row said it was interrupted. The children here are real
processes in groups of their own; only the service's callback stands in for the gateway's.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import cron_script_procs as procs
from kiro_crew import platform_compat
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.execution import interruption_note
from kiro_crew.slack.gateway_runtime.cron_dispatch import _run_cancelled_reader
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = [
    pytest.mark.usefixtures("ample_host_free_memory"),
    pytest.mark.skipif(not platform_compat.IS_POSIX, reason="reads POSIX exit signals"),
]

_READY = "print('ready', flush=True)"
_POLITE = f"import time; {_READY}; time.sleep(600)"
_STUBBORN = (
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    f"{_READY}; time.sleep(600)"
)


def _child(job_id: str, code: str) -> subprocess.Popen:
    """A run's registered child, past its first line of output."""
    assert procs._begin_spawn(job_id)
    proc = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, start_new_session=True
    )
    assert not procs._finish_spawn(job_id, proc)
    assert proc.stdout is not None and proc.stdout.readline() == b"ready\n"
    return proc


def _collect(job_id: str, proc: subprocess.Popen) -> None:
    """The runner's end: wait for the child, then take it off the registry."""
    try:
        proc.wait(default_timeout())
    finally:
        if proc.poll() is None:
            procs._kill_proc_group(proc)
            proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
        procs._unregister_proc(job_id, proc)


@pytest.mark.asyncio
async def test_a_stop_ends_a_running_child_and_its_run_reads_interrupted(tmp_path: Path) -> None:
    started: list[subprocess.Popen] = []

    async def on_job(job: CronJob) -> str:
        def run() -> str:
            proc = _child(job.id, _POLITE)
            started.append(proc)
            _collect(job.id, proc)
            return "ended"

        return await asyncio.to_thread(run)

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    job = await svc.add_job_async("loop", "x", every_secs=300, command="loop")
    assert svc.trigger_run(job.id)
    await async_wait_until(lambda: started, describe=lambda: "the child never started")

    await svc.stop()

    assert started[0].poll() == -platform_compat.SIGTERM
    rows, _ = await svc._history.get_job_history(job.id)
    assert [(r["status"], r["error"]) for r in rows] == [
        ("cancelled", interruption_note(dispatched=True))
    ]


@pytest.mark.asyncio
async def test_a_child_that_ignores_the_sigterm_is_killed_within_the_grace() -> None:
    proc = _child("stubborn", _STUBBORN)
    collected = asyncio.create_task(asyncio.to_thread(_collect, "stubborn", proc))

    await asyncio.to_thread(procs.end_children, ["stubborn", "not-running"], 0.2)
    await collected

    assert proc.returncode == -platform_compat.SIGKILL


@pytest.mark.asyncio
async def test_another_job_s_child_is_left_alone() -> None:
    proc = _child("other", _POLITE)
    try:
        await asyncio.to_thread(procs.end_children, ["mine"])
        assert proc.poll() is None
    finally:
        procs._kill_proc_group(proc)
        await asyncio.to_thread(_collect, "other", proc)


@pytest.mark.asyncio
async def test_a_run_still_being_prepared_reads_the_stop_before_its_spawn(tmp_path: Path) -> None:
    readers: list = []

    async def on_job(job: CronJob) -> str:
        readers.append(_run_cancelled_reader())
        await asyncio.get_running_loop().create_future()
        return ""

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    job = await svc.add_job_async("prep", "x", every_secs=300, command="x")
    assert svc.trigger_run(job.id)
    await async_wait_until(lambda: readers, describe=lambda: "the run never started")
    assert readers[0]() is False

    await svc.stop()

    assert readers[0]() is True
