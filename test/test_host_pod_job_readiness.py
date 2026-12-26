"""The host job's start, readiness and status reads: what an ``up`` answers before its job
runs, and what a status read decides about a job it finds.

What is pinned:

* a detached job runs only once its starter wrote its process record;
* a unit systemd still drains holds the name, and a pod whose worktree commit cannot be
  read refuses the start; a rebuild names the commit the serving pod runs;
* a launch refused for certain leaves the state as it was, and a receiver that failed or
  became ready on the last read is answered as it is;
* a phase is aged on the monotonic clock, a deadline's stop is recorded as a timeout, and
  a ``starting`` is judged only with the pod's name held;
* a pod of the name that no longer exists reads as stopped, a restart reports its last
  read, and a ``kirocrew`` that cannot run is not called an old one.

Split from ``test_cloud_host_pod_job.py``, whose fixtures and helpers it uses.
"""

from __future__ import annotations

import json
import os
import signal
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_cloud_host_pod_job import (  # noqa: F401 - the fixtures are used by name
    POD,
    PUBLIC_URL,
    _Commands,
    _systemd_host,
    _time_with_sleep,
    _unit,
    host,
)

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_up as job_up
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")

A, B, C = "a" * 40, "b" * 40, "c" * 40
GITHUB = ["github", "0", "0", "-", PUBLIC_URL, "-", "main", "-"]


def _shift_wall(monkeypatch: pytest.MonkeyPatch, secs: float) -> None:
    """The job's wall clock *secs* ahead of the monotonic one, as after a clock step."""
    clock = _time_with_sleep(time.sleep)
    clock.time = lambda: time.time() + secs
    monkeypatch.setattr(job_mod, "time", clock)


def _age(phase: str, secs: float) -> None:
    """The recorded *phase*, begun *secs* ago on both clocks."""
    job_mod.write_state(POD, phase=phase, commit=A)
    state = job_mod.read_state(POD)
    state["phase_at"] = time.time() - secs
    state["phase_mono"] = time.monotonic() - secs
    job_mod.write_json(os.path.join(job_mod.pod_dir(POD), "state.json"), state)


def _serving(
    host: _Commands, monkeypatch: pytest.MonkeyPatch, head: str, rc: int = 0  # noqa: F811
) -> list:
    """This job's worktree, its pod up and pinned to it, ``HEAD`` read as *head*."""
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    tree = Path(job_mod.ROOT) / "wt" / POD
    tree.mkdir(parents=True)
    git = shutil.which("git") or "git"
    host.on((git, "-C", str(tree), "rev-parse"), (rc, head + "\n", ""))
    pod = {"status": "up", "port": 6123, "health": 200, "pin": "pinned", "checkout": str(tree)}
    host.on((job_mod.kirocrew(), "pod", "status"), (0, json.dumps(pod), ""))
    launched: list = []
    monkeypatch.setattr(job_mod, "launch", lambda *a: launched.append(a))
    monkeypatch.setattr(job_mod, "kept", lambda *_a: [])
    return launched


# ── a detached job and its process record ──


class _Popen:
    """A child that keeps its copy of the gate, as the real one does until it reads it."""

    def __init__(self, argv: list, **kw: Any) -> None:
        self.pid = UNALLOCATABLE_PID
        self.gate = os.dup(kw["pass_fds"][0])


def _launch(monkeypatch, tmp_path: Path, start: str) -> tuple:
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    os.makedirs(job_mod.ROOT)
    monkeypatch.setattr(job_mod, "env", lambda: dict(os.environ))
    children: list = []
    monkeypatch.setattr(
        job_mod.subprocess,
        "Popen",
        lambda *a, **k: children.append(_Popen(*a, **k)) or children[-1],
    )
    monkeypatch.setattr(job_mod, "_proc_start", lambda _pid: (start, "S" if start else ""))
    signalled: list = []
    monkeypatch.setattr(job_mod, "_signal_group", lambda pgid, sig: signalled.append((pgid, sig)))
    try:
        job_mod.launch(job_mod.unit(POD), POD, 60, ["run", POD])
        error = None
    except job_mod.JobError as exc:
        error = exc
    with os.fdopen(children[0].gate, "rb") as fh:
        told = fh.read()
    assert signalled == ([] if error is None else [(UNALLOCATABLE_PID, signal.SIGKILL)])
    return error, told, Path(job_mod._files(job_mod.unit(POD), POD)[0])


def test_a_detached_job_whose_process_cannot_be_read_never_runs(monkeypatch, tmp_path) -> None:
    error, told, record = _launch(monkeypatch, tmp_path, "")
    assert error is not None and error.code == "job_not_started"
    assert told == b"" and not record.exists()


def test_a_detached_job_runs_once_its_record_is_written(monkeypatch, tmp_path) -> None:
    error, told, record = _launch(monkeypatch, tmp_path, "4711")
    assert error is None and told == b"1"
    assert json.loads(record.read_text(encoding="utf-8"))["start"] == "4711"


def test_a_job_told_nothing_through_its_gate_does_not_run(monkeypatch) -> None:
    gate, opened = os.pipe()
    os.close(opened)
    monkeypatch.setenv(job_mod.GATE_ENV, str(gate))
    ran: list = []
    monkeypatch.setattr(job_mod, "dispatch", lambda *a: ran.append(a) or {})
    assert job_mod.main(["status", POD]) == 1 and ran == []


# ── start: what it admits and what it answers ──


def test_a_unit_systemd_still_drains_holds_the_name(host, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    _unit(host, "deactivating", pid="0")
    job_mod.write_state(POD, phase="failed", commit=A, error="job_stopped: x")
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.start([POD, B, *GITHUB])
    assert caught.value.code == "pod_busy"
    assert job_mod.read_state(POD)["error"] == "job_stopped: x"


def test_a_serving_pod_whose_commit_cannot_be_read_refuses_the_start(
    host, monkeypatch  # noqa: F811
) -> None:
    launched = _serving(host, monkeypatch, "", rc=128)
    job_mod.write_state(POD, phase="up", commit=A)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.start([POD, A, *GITHUB])
    assert caught.value.code == "status_failed" and launched == []


def test_a_rebuild_names_the_commit_the_serving_pod_runs(host, monkeypatch) -> None:  # noqa: F811
    """A failed up of B left its phase while A still serves: an up of C replaces A."""
    _serving(host, monkeypatch, A)
    job_mod.write_state(POD, phase="failed", commit=B, error="no_bundle: x")
    answer = job_mod.start([POD, C, *GITHUB])
    assert (answer["outcome"], answer["previous_commit"]) == ("rebuilding", A)


def test_a_launch_refused_for_certain_leaves_the_state_as_it_was(
    host, monkeypatch  # noqa: F811
) -> None:
    _serving(host, monkeypatch, A)
    job_mod.write_state(POD, phase="up", commit=A, pod_up_ran=True)

    def _refused(*_a: Any) -> None:
        raise job_mod.JobError("job_not_started", "systemd-run: unit exists")

    monkeypatch.setattr(job_mod, "launch", _refused)
    with pytest.raises(job_mod.JobError):
        job_mod.start([POD, C, *GITHUB])
    state = job_mod.read_state(POD)
    assert (state["phase"], state["commit"], state["pod_up_ran"]) == ("up", A, True)


def _bundle_start(host: _Commands, monkeypatch, on_sleep) -> list:  # noqa: F811
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    monkeypatch.setattr(job_mod, "kept", lambda *_a: [])
    monkeypatch.setattr(job_mod, "port_free", lambda _p: None)
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: job_mod.kirocrew())
    sleeps: list = []

    def _sleep(_s: float) -> None:
        sleeps.append(_s)
        on_sleep(len(sleeps))

    monkeypatch.setattr(job_mod, "time", _time_with_sleep(_sleep))  # flake-ok: counts waits
    return sleeps


def _bundle_args() -> list:
    return [POD, C, "bundle", "47123", "10", "d" * 64, PUBLIC_URL, "-", "main", "-"]


def test_a_receiver_that_failed_is_not_answered_as_ready(host, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(
        job_mod,
        "launch",
        lambda *a: job_mod.write_state(POD, phase="failed", error="job_stopped: s"),
    )
    _bundle_start(host, monkeypatch, lambda _n: None)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.start(_bundle_args())
    assert caught.value.code == "job_not_started" and "job_stopped" in caught.value.detail


def test_a_receiver_ready_after_the_last_wait_is_answered_ready(
    host, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(job_mod, "launch", lambda *a: None)

    def _listening_late(count: int) -> None:
        if count == 60:
            job_mod.write_state(POD, phase="receiving")

    sleeps = _bundle_start(host, monkeypatch, _listening_late)
    assert job_mod.start(_bundle_args())["phase"] == "receiving"
    assert len(sleeps) == 60


# ── status: what a read decides about a job ──


def test_a_wall_clock_step_does_not_end_a_phase_early(host, monkeypatch) -> None:  # noqa: F811
    job_mod.write_state(POD, phase="provisioning", commit=A)
    _unit(host, "active")
    _shift_wall(monkeypatch, job_mod.PHASE_SECS["provisioning"] + 60)
    assert job_mod.status(POD)["phase"] == "provisioning"
    assert not host.ran("systemctl", "--user", "stop")


def test_a_deadline_the_status_read_enforces_is_recorded_as_a_timeout(host) -> None:  # noqa: F811
    _age("provisioning", job_mod.PHASE_SECS["provisioning"] + 5)
    _unit(host, "active")

    def _stop(_argv: list) -> tuple:
        # The job's own SIGTERM handler writes the stop it got (``run_job``).
        job_mod.write_state(POD, phase="failed", error="job_stopped: a down or the host")
        return 0, "", ""

    host.on(("systemctl", "--user", "stop"), _stop)
    seen = job_mod.status(POD)
    assert seen["phase"] == "failed" and seen["error"].startswith("phase_timed_out:")


def test_a_start_that_holds_the_name_is_not_judged_gone(host) -> None:  # noqa: F811
    _age("starting", job_mod.GRACE_SECS + 30)
    _unit(host, "inactive", result="success", status="0")
    with job_mod.name_lock(POD):
        assert job_mod.status(POD)["phase"] == "starting"
    assert job_mod.read_state(POD)["phase"] == "starting"


def test_a_job_that_started_while_the_name_was_awaited_is_alive(host) -> None:  # noqa: F811
    _age("starting", job_mod.GRACE_SECS + 30)
    reads = iter(["inactive", "active"])

    def _show(_argv: list) -> tuple:
        active = next(reads, "active")
        pid = "4242" if active == "active" else "0"
        return 0, "ActiveState=%s\nMainPID=%s\n" % (active, pid), ""

    host.on(("systemctl", "--user", "show"), _show)
    seen = job_mod.status(POD)
    assert seen["phase"] == "starting" and seen["job_running"] is True
    assert not seen["error"]


def test_a_pod_stopped_by_hand_reads_failed_not_up(host) -> None:  # noqa: F811
    job_mod.write_state(POD, phase="up", commit=A)
    (Path(job_mod.ROOT) / "wt" / POD).mkdir(parents=True)
    gone = {"status": "down", "pin": "absent", "checkout": None}
    host.on(("/home/u/.local/bin/kirocrew", "pod", "status"), (0, json.dumps(gone) + "\n", ""))
    _unit(host, "inactive", result="success", status="0")
    seen = job_mod.status(POD)
    assert seen["phase"] == "failed" and seen["error"].startswith("pod_stopped:")
    assert seen["pod"] == {"status": "down"}


def test_a_restart_reports_the_pod_its_last_read_found(host, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    monkeypatch.setattr(job_mod, "time", _time_with_sleep(lambda _s: None))  # flake-ok: no wait
    tree = Path(job_mod.ROOT) / "wt" / POD
    tree.mkdir(parents=True)
    host.on(
        ("/home/u/.local/bin/kirocrew", "pod", "restart"),
        (0, '{"status": "up", "port": 6123}\n', ""),
    )
    host.on(
        ("/home/u/.local/bin/kirocrew", "pod", "status"),
        (0, json.dumps({"status": "down", "health": 0}) + "\n", ""),
    )
    clock = iter([0.0] + [1e9] * 5)
    job_mod.time.monotonic = lambda: next(clock)
    assert job_mod.restart(POD)["pod"]["status"] == "down"


# ── the installed kirocrew ──


def test_a_kirocrew_that_cannot_run_is_not_called_old(monkeypatch) -> None:
    monkeypatch.delenv(job_mod.job_env.CONFINE_ENV, raising=False)

    def run(argv: list, **_kw: Any) -> Any:
        return SimpleNamespace(returncode=1, stdout="", stderr="Traceback ...\nImportError: x")

    j = SimpleNamespace(
        run=run,
        JobError=job_mod.JobError,
        job_env=job_mod.job_env,
        UP_OPTIONS=job_mod.UP_OPTIONS,
        CONFINED_UP_OPTIONS=job_mod.CONFINED_UP_OPTIONS,
    )
    with pytest.raises(job_mod.JobError) as caught:
        job_up.able(j, "/opt/k", "systemd")
    assert caught.value.code == "cli_failed" and "Traceback" not in caught.value.detail
