"""Stopping a detached host job ends every process of its group, not the job alone.

A real job stand-in leads a session of its own, as ``launch`` starts one, and runs a child
in it that stays after ``SIGTERM``, as a git command still at work when the job ended does.
A job whose leader is gone has what it left ended only while it carries the job's mark, and
a stop that cannot see the job, or that leaves it running, is never read as done.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_stop as job_stop
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the host job runs on POSIX")

#: The job: it starts a child that ignores ``SIGTERM``, prints its pid, then waits.
_JOB = """\
import subprocess, sys, time
ready = sys.argv[1]
child = subprocess.Popen(["/bin/sh", "-c", "trap '' TERM; echo ok > \\"$1\\"; exec sleep 60", "sh", ready])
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
    ready = tmp_path / "a folder" / "ready"  # a path with a space stays one argument
    ready.parent.mkdir()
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


#: A leader that starts, with the job's mark (or none), a child that ignores ``SIGTERM``.
_LEADER = '%s sh -c \'trap "" TERM; echo $$ > "$1"; exec sleep 60\' sh "$0" & wait'


def _left_group(tmp_path: Path, mark: str) -> tuple:
    """``(leader, child pid)``: a group whose leader was killed, its child left in it."""
    pid_file = tmp_path / "a folder" / "child.pid"
    pid_file.parent.mkdir(exist_ok=True)
    prefix = "%s=%s" % (job_stop.MARK_ENV, mark) if mark else ""
    leader = subprocess.Popen(
        ["/bin/sh", "-c", _LEADER % prefix, str(pid_file)], start_new_session=True
    )
    wait_until(lambda: pid_file.exists() and pid_file.read_text(encoding="ascii").strip())
    child = int(pid_file.read_text(encoding="ascii").strip())
    os.killpg(leader.pid, 0)  # the group is there
    leader.kill()
    leader.wait(FALLBACK_TIMEOUT_SECS)
    return leader, child


def _record(leader: subprocess.Popen, mark: str) -> tuple:
    unit_name, name = job_mod.unit("demo"), "demo"
    record = {"runner": "detached", "pid": leader.pid, "start": "gone", "mark": mark}
    job_mod.write_json(job_mod._files(unit_name, name)[0], record)
    return unit_name, name


@pytest.fixture()
def detached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    monkeypatch.setattr(job_mod, "STOP_SECS", 1)  # flake-ok: the SIGTERM wait under test


def test_a_stop_ends_what_a_killed_job_left_in_its_group(detached, tmp_path) -> None:
    leader, child = _left_group(tmp_path, "m" * 32)
    try:
        job_mod.stop_job(*_record(leader, "m" * 32), if_active=True)
        assert _gone(child), "a command the killed job started still runs"
    finally:
        try:
            os.killpg(leader.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def test_a_stop_never_signals_a_group_without_the_jobs_mark(detached, tmp_path) -> None:
    leader, child = _left_group(tmp_path, "")
    try:
        job_mod.stop_job(*_record(leader, "m" * 32), if_active=True)
        assert not _gone(child), "a group the job's id went to was signalled"
    finally:
        os.killpg(leader.pid, signal.SIGKILL)


def test_a_job_still_there_after_sigkill_is_no_stop(detached, monkeypatch) -> None:
    (pid,) = unallocatable_pids(1)
    monkeypatch.setattr(job_mod, "_detached_pid", lambda *_a: pid)
    monkeypatch.setattr(job_mod, "_signal_group", lambda *_a: True)  # it never goes
    monkeypatch.setattr(job_stop, "members", lambda _j, _pgid: [pid])
    monkeypatch.setattr(job_mod, "STOP_SECS", 0)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.stop_job(job_mod.unit("demo"), "demo", if_active=True)
    assert caught.value.code == "down_failed"


def test_a_job_whose_process_cannot_be_read_is_not_taken_for_stopped(detached, monkeypatch) -> None:
    unit_name = job_mod.unit("demo")
    (pid,) = unallocatable_pids(1)
    job_mod.write_json(job_mod._files(unit_name, "demo")[0], {"pid": pid, "start": "Mon"})
    monkeypatch.setattr(job_mod.os.path, "isdir", lambda p: p != "/proc/self")
    monkeypatch.setattr(job_mod.os, "access", lambda p, mode: p == job_mod._PS_PATHS[0])

    def _ps(argv: list, **_k: object) -> object:
        raise subprocess.TimeoutExpired(argv, 10)

    monkeypatch.setattr(job_mod.subprocess, "run", _ps)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod._detached_pid(unit_name, "demo")
    assert caught.value.code == "status_failed"


def test_a_record_with_no_start_time_never_names_a_running_job(detached) -> None:
    """The pid alone may be another program's by now (on a host without ``/proc``)."""
    unit_name = job_mod.unit("demo")
    job_mod.write_json(job_mod._files(unit_name, "demo")[0], {"pid": os.getpid(), "start": ""})
    with pytest.raises(job_mod.JobError) as caught:
        job_mod._detached_pid(unit_name, "demo")
    assert caught.value.code == "status_failed"


def test_a_job_whose_start_cannot_be_read_is_not_started(detached, monkeypatch) -> None:
    (pid,) = unallocatable_pids(1)
    killed: list = []
    monkeypatch.setattr(job_mod, "env", lambda: {})
    monkeypatch.setattr(job_mod.subprocess, "Popen", lambda *_a, **_k: SimpleNamespace(pid=pid))
    monkeypatch.setattr(job_mod, "_proc_start", lambda _pid: None)
    monkeypatch.setattr(job_mod, "_signal_group", lambda pgid, sig: killed.append(pgid) or True)
    unit_name = job_mod.unit("demo")
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.launch(unit_name, "demo", 60, ["status", "demo"])
    assert caught.value.code == "job_not_started" and killed == [pid]
    assert not os.path.exists(job_mod._files(unit_name, "demo")[0])


_LIST_OWN_GROUP = """
import os, sys
from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_stop as job_stop

real = os.path.isdir
os.path.isdir = lambda path: False if path == "/proc/self" else real(path)
print(job_stop.members(job_mod, os.getpgrp()), os.getpid())
"""


def test_a_listing_by_ps_does_not_count_its_own_ps() -> None:
    """macOS has no ``/proc``: a ``ps`` in the job's group would be a member that is always
    there, and every job would end by killing its own group."""
    done = subprocess.run(
        [sys.executable, "-c", _LIST_OWN_GROUP],
        capture_output=True,
        text=True,
        encoding="utf-8",
        start_new_session=True,
        env={**os.environ, "PYTHONPATH": str(Path(job_mod.__file__).parents[2])},
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr
    members, me = done.stdout.strip().rsplit(" ", 1)
    assert members == f"[{me}]"
