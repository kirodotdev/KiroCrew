"""``CronService.stop()`` ends the script and command children of the runs it cuts.

A child has a session of its own, so it went on after the gateway stopped, with the old
gateway's secret, while its run's row said it was interrupted. One test here runs a real
process group; the others read what the stop asks for off doubles.
"""

from __future__ import annotations

import asyncio
import functools
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import cron_script
from kiro_crew import cron_script_procs as procs
from kiro_crew import platform_compat
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.execution import interruption_note
from kiro_crew.slack.gateway_runtime.cron_dispatch import _run_cancelled_reader
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

#: A shell that ends on SIGTERM, and a worker in its group that ignores it and keeps no pipe.
_SHELL_WITH_A_STUBBORN_WORKER = "(trap '' TERM; echo ready; exec sleep 600 >/dev/null 2>&1) & wait"


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="reads a POSIX process group")
@pytest.mark.asyncio
async def test_a_stop_ends_a_running_group_and_its_run_reads_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cron_script, "end_children", functools.partial(procs.end_children, grace=0.2)
    )
    started: list[subprocess.Popen] = []

    async def on_job(job: CronJob) -> str:
        def run() -> str:
            assert procs._begin_spawn(job.id)
            proc = subprocess.Popen(
                ["/bin/sh", "-c", _SHELL_WITH_A_STUBBORN_WORKER],
                stdout=subprocess.PIPE,
                start_new_session=True,
            )
            procs._finish_spawn(job.id, proc)
            assert proc.stdout is not None
            with proc.stdout:
                try:
                    proc.stdout.readline()
                    started.append(proc)
                    proc.wait(default_timeout())
                finally:
                    procs._unregister_proc(job.id, proc)
            return "ended"

        return await asyncio.to_thread(run)

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    job = await svc.add_job_async("loop", "x", every_secs=300, command="loop")
    assert svc.trigger_run(job.id)
    await async_wait_until(lambda: started, describe=lambda: "the child never started")
    group = started[0].pid
    try:
        await svc.stop()

        await async_wait_until(
            lambda: not platform_compat.pgroup_exists(group),
            describe=lambda: "the worker outlived the stop",
        )
    finally:
        if platform_compat.pgroup_exists(group):
            procs._kill_proc_group(started[0], pgid=group)
    rows, _ = await svc._history.get_job_history(job.id)
    assert [(r["status"], r["error"]) for r in rows] == [
        ("cancelled", interruption_note(dispatched=True))
    ]


def test_a_stop_ends_its_own_children_and_the_ones_a_cancel_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancelled child's claim is gone before its SIGKILL comes; another job's is left alone."""
    children = {
        job_id: SimpleNamespace(pid=None, returncode=None)
        for job_id in ("mine", "cancelled", "other")
    }
    asked: list[str] = []
    killed: list[object] = []
    monkeypatch.setattr(cron_script, "_RUNNING_PROCS", children)
    monkeypatch.setattr(cron_script, "_CANCELLED_PROC_JOBS", {"cancelled"})
    monkeypatch.setattr(cron_script, "_resolve_safe_pgid", lambda proc: None)
    monkeypatch.setattr(cron_script, "kill_running_process", asked.append)
    monkeypatch.setattr(cron_script, "_kill_proc_group", killed.append)

    procs.end_children(["mine", "not-running"], grace=0)

    assert sorted(asked) == ["cancelled", "mine"]
    assert killed == [children["mine"], children["cancelled"]]


@pytest.mark.asyncio
async def test_a_run_asked_for_during_the_stop_is_refused_until_the_next_start(
    tmp_path: Path,
) -> None:
    during: list[bool] = []
    entered = asyncio.Event()

    async def on_job(job: CronJob) -> str:
        entered.set()
        try:
            await asyncio.get_running_loop().create_future()
        finally:
            during.append(svc.trigger_run(late.id))
            during.append(await svc.run_job(late.id))
        return ""

    svc = CronService(base_dir=tmp_path, on_job=on_job)
    job = await svc.add_job_async("first", "x", every_secs=300, command="x")
    late = await svc.add_job_async("late", "x", every_secs=300, command="x")
    assert svc.trigger_run(job.id)
    await asyncio.wait_for(entered.wait(), default_timeout())

    await svc.stop()

    assert during == [False, False]
    await svc.start()
    try:
        assert svc.trigger_run(late.id)
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_held_record_is_saved_before_the_stop_waits_for_a_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = threading.Event()
    in_time: list[bool] = []
    monkeypatch.setattr(
        cron_script, "end_children", lambda _ids: in_time.append(saved.wait(default_timeout()))
    )
    svc = CronService(base_dir=tmp_path)
    svc._pending_removals.add("done")
    monkeypatch.setattr(svc, "_flush_held_run_records", saved.set)

    await svc.stop()

    assert in_time == [True]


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
