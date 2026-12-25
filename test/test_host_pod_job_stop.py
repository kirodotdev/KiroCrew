"""Stopping a detached host job ends every process of its group, not the job alone.

A real job stand-in leads a session of its own, as ``launch`` starts one, and runs a child
in it that stays after ``SIGTERM``, as a git command still at work when the job ended does.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the host job runs on POSIX")

#: The job: it starts a child that ignores ``SIGTERM``, prints its pid, then waits.
_JOB = """\
import subprocess, sys, time
ready = sys.argv[1]
child = subprocess.Popen(["/bin/sh", "-c", "trap '' TERM; echo ok > " + ready + "; exec sleep 60"])
print(child.pid, flush=True)
time.sleep(60)
"""


def _gone(pid: int) -> bool:
    return job_mod._proc_start(pid)[1] in ("", "Z", "X")


def test_stopping_a_detached_job_ends_the_command_it_left_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    monkeypatch.setattr(job_mod, "STOP_SECS", 1)  # flake-ok: the SIGTERM wait under test
    unit_name, name = job_mod.unit("demo"), "demo"
    ready = tmp_path / "ready"
    job = subprocess.Popen(
        [sys.executable, "-c", _JOB, str(ready)],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        start_new_session=True,
    )
    # Reaped at once when it ends, as the host's init reaps a job whose launcher is gone.
    threading.Thread(target=job.wait, daemon=True).start()
    try:
        assert job.stdout is not None
        child = int(job.stdout.readline())
        wait_until(ready.exists)
        start, _state = job_mod._proc_start(job.pid)
        job_mod.write_json(job_mod._files(unit_name, name)[0], {"pid": job.pid, "start": start})
        job_mod.stop_job(unit_name, name)
        assert _gone(job.pid)
        assert _gone(child), "the job's command still runs after the stop"
    finally:
        try:
            os.killpg(job.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        job.wait(FALLBACK_TIMEOUT_SECS)
