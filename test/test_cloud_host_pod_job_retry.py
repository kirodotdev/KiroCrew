"""The host job's start of a pod that serves and where it finds ``kirocrew``: a retry of
the serving commit, and a host with no pod driver.

Split from ``test_cloud_host_pod_job.py``, whose fixtures and helpers it uses.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_cloud_host_pod_job import (  # noqa: F401 - the fixtures are used by name
    POD,
    PUBLIC_URL,
    _Commands,
    _record_job,
    _systemd_host,
    host,
)

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.clock import ManualClock

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")

# ── an up that retries, a host's kirocrew ──


def _serving_pod(host: _Commands, monkeypatch: pytest.MonkeyPatch, head: str) -> list:  # noqa: F811
    """This job's worktree on *head*, its pod up and pinned to it; returns the launches."""
    tree = Path(job_mod.ROOT) / "wt" / POD
    tree.mkdir(parents=True)
    git = shutil.which("git") or "git"
    host.on((git, "-C", str(tree), "rev-parse"), (0, head + "\n", ""))
    pod = {"status": "up", "port": 6123, "health": 200, "pin": "pinned", "checkout": str(tree)}
    host.on((job_mod.kirocrew(), "pod", "status"), (0, json.dumps(pod), ""))
    launched: list = []
    monkeypatch.setattr(job_mod, "launch", lambda *a: launched.append(a))
    monkeypatch.setattr(job_mod, "kept", lambda _c: [])
    return launched


def test_a_retry_of_the_serving_commit_after_a_failed_up_leaves_its_pod(
    host, monkeypatch  # noqa: F811
) -> None:
    """A failed up of B leaves its phase while A still serves: an up of A leaves A running."""
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    serving = "a" * 40
    launched = _serving_pod(host, monkeypatch, serving)
    job_mod.write_state(POD, phase="failed", commit="b" * 40, error="no_bundle: x")
    answer = job_mod.start([POD, serving, "github", "0", "0", "-", PUBLIC_URL, "-", "main", "-"])
    assert answer["outcome"] == "already_running" and launched == []
    assert not host.ran(job_mod.kirocrew(), "pod", "down")
    state = job_mod.read_state(POD)
    assert (state["phase"], state["commit"], state["error"]) == ("up", serving, "")


def test_an_unreadable_pod_status_refuses_the_start(host, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    serving = "a" * 40
    launched = _serving_pod(host, monkeypatch, serving)
    host.on((job_mod.kirocrew(), "pod", "status"), (1, "", "pod status: timed out"))
    job_mod.write_state(POD, phase="up", commit=serving)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.start([POD, serving, "github", "0", "0", "-", PUBLIC_URL, "-", "main", "-"])
    assert caught.value.code == "status_failed" and launched == []


def test_a_worktree_on_another_commit_is_not_already_running(
    host, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    launched = _serving_pod(host, monkeypatch, "a" * 40)
    job_mod.write_state(POD, phase="up", commit="a" * 40)
    answer = job_mod.start([POD, "c" * 40, "github", "0", "0", "-", PUBLIC_URL, "-", "main", "-"])
    assert answer["outcome"] == "rebuilding" and len(launched) == 1


def test_a_rebuilds_stop_runs_inside_the_fetching_phase(host, monkeypatch) -> None:  # noqa: F811
    """A status poll during the old pod's stop judges it by the fetching budget."""
    (Path(job_mod.ROOT) / "wt" / POD).mkdir(parents=True)
    job_mod.write_state(POD, phase="starting", commit="a" * 40)
    _record_job(monkeypatch, [])
    seen: list = []
    monkeypatch.setattr(
        job_mod, "stop_own", lambda *_a, **_k: seen.append(job_mod.read_state(POD)["phase"])
    )
    job_mod.run_job([POD, "a" * 40, "github", "0", "0", "-", PUBLIC_URL, "-", "main", "-"])
    assert seen == ["fetching"]


def test_claimed_bases_are_checked_once_each(monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(job_mod, "mode_present", lambda _g, _r, c: calls.append(c) or True)
    commits = [f"{i:040x}" for i in range(1, 9)]
    assert job_mod.claimed_missing(",".join(commits)) == ([], [])
    assert sorted(calls) == commits


def test_kirocrew_is_found_where_the_remote_mint_looks(tmp_path, monkeypatch) -> None:
    from kiro_crew.instances.token_mint import REMOTE_BIN_CANDIDATES

    assert [p.replace("~/", "$HOME/", 1) for p in job_mod.KIROCREW_CANDIDATES] == list(
        REMOTE_BIN_CANDIDATES
    )
    launcher = tmp_path / ".kirocrew-app" / ".venv" / "bin" / "kirocrew"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert job_mod.kirocrew() == str(launcher)


def test_a_host_without_a_pod_driver_refuses_before_a_job_starts(
    host, monkeypatch  # noqa: F811
) -> None:
    """No ``kirocrew`` and no Python to bootstrap one: nothing could stop what a job made."""
    launched: list = []
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: "")
    monkeypatch.setattr(job_mod, "bootstrap_python", lambda: "")
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    monkeypatch.setattr(job_mod, "launch", lambda *a: launched.append(a))
    monkeypatch.setattr(job_mod, "kept", lambda _c: [])
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.start([POD, "a" * 40, "github", "0", "0", "-", PUBLIC_URL, "-", "main", "-"])
    assert caught.value.code == "driver_unsupported" and launched == []
    assert job_mod.read_state(POD) == {}


# ── a first bootstrap that failed, and a folder that is not the attached one ──


def test_a_first_bootstrap_that_failed_can_be_retried_and_downed(
    host, monkeypatch  # noqa: F811
) -> None:
    """No ``pod up`` ran (no ``driver_bin``): nothing to stop, so up and down go on."""
    tree = Path(job_mod.ROOT) / "wt" / POD
    tree.mkdir(parents=True)
    job_mod.write_state(
        POD, phase="failed", commit="a" * 40, error="bootstrap_failed: x", pod_up_ran=False
    )

    def _none() -> str:
        raise job_mod.JobError("not_installed", "kirocrew is not installed for this user")

    monkeypatch.setattr(job_mod, "kirocrew", _none)
    assert job_mod.stopping_bin(POD) == ""
    assert job_mod.already_running(POD, "a" * 40) == {}
    job_mod.down(POD)
    assert not tree.exists()
    # Once a driver was recorded, a missing one still refuses: a pod may run.
    job_mod.write_state(POD, driver_bin=str(tree / "gone" / "kirocrew"))
    with pytest.raises(job_mod.JobError):
        job_mod.stopping_bin(POD)
    # A retry's later phases keep the record's word: still nothing to stop.
    job_mod.write_state(POD, driver_bin="", phase="fetching", error="", pod_up_ran=False)
    assert job_mod.stopping_bin(POD) == ""
    # A record without the field (an older job's), or one past its first pod up, refuses.
    for ran in (None, True):
        state = job_mod.read_state(POD)
        state.pop("pod_up_ran", None)
        if ran is not None:
            state["pod_up_ran"] = ran
        job_mod.write_json(str(Path(job_mod.pod_dir(POD)) / "state.json"), state)
        with pytest.raises(job_mod.JobError):
            job_mod.stopping_bin(POD)


def test_a_down_of_a_name_whose_start_never_came_needs_no_driver(
    tmp_path, monkeypatch  # noqa: F811
) -> None:
    """The gateway keeps the name of an up whose answer it lost; the start may not have run."""
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: "")
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    # A read of the pod came first: its answer job leaves a folder of the name behind.
    left = Path(job_mod.pod_dir(POD))
    left.mkdir(parents=True)
    (left / "answer.log").write_text("read\n", encoding="utf-8")
    assert job_mod.down(POD) == {"outcome": job_mod.NOTHING_FOUND, "error": ""}
    assert not left.exists()
    # A pod may run, so the refusal stays: a worktree is there, or its place cannot be looked at.
    trees = tmp_path / "hostroot" / "wt"
    (trees / POD).mkdir(parents=True)
    with pytest.raises(job_mod.JobError) as there:
        job_mod.down(POD)
    (trees / POD).rmdir()
    trees.rmdir()
    trees.write_text("no folder", encoding="utf-8")
    with pytest.raises(job_mod.JobError) as unknown:
        job_mod.down(POD)
    trees.unlink()
    # The pod's own pin is there: it may run although its folders are gone.
    # It is where ``PodConfig.load`` puts it, which reads no ``KIROCREW_HOME`` for it.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    pin = Path(job_mod.pin_file(POD))
    assert pin == PodConfig.load().env_file(POD)
    pin.parent.mkdir(parents=True, exist_ok=True)
    pin.write_text("PORT=1\n", encoding="utf-8")
    with pytest.raises(job_mod.JobError) as pinned:
        job_mod.down(POD)
    assert there.value.code == unknown.value.code == pinned.value.code == "not_installed"


def test_start_marks_a_new_name_and_pod_up_clears_it(host, monkeypatch) -> None:  # noqa: F811
    from kiro_crew.cloud import host_pod_job_up as job_up

    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    monkeypatch.setattr(job_mod, "launch", lambda *a: None)
    monkeypatch.setattr(job_mod, "kept", lambda _c: [])
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: "/k")
    job_mod.start([POD, "a" * 40, "github", "0", "0", "-", PUBLIC_URL, "-", "main", "-"])
    assert job_mod.read_state(POD)["pod_up_ran"] is False
    monkeypatch.setattr(
        job_mod, "choose_driver", lambda: {"driver": "installed", "reason": "r", "bin": "/k"}
    )
    seen: list = []

    def _run(argv: list, **_k: object) -> object:
        seen.append(job_mod.read_state(POD)["pod_up_ran"])
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(job_mod, "run", _run)
    job_up.up_pod(job_mod, POD, "/tree", time.monotonic() + 60)
    assert seen == [True]


def test_a_driver_that_is_there_is_never_run_for_a_pod_that_never_started(
    host, monkeypatch  # noqa: F811
) -> None:
    job_mod.write_state(POD, phase="failed", error="bootstrap_failed: x", pod_up_ran=False)
    monkeypatch.setattr(job_mod, "pod_bin", lambda _n: pytest.fail("the driver was read"))
    assert job_mod.stopping_bin(POD) == ""


def _no_kirocrew() -> str:
    raise job_mod.JobError("not_installed", "kirocrew is not installed for this user")


def test_a_rebuild_whose_bootstrap_fails_after_the_stop_needs_no_driver_to_down(
    host, monkeypatch, tmp_path  # noqa: F811
) -> None:
    """The old pod reported stopped and the venv holding its driver went with the failed
    install: nothing runs, so a ``down`` goes on without one."""
    tree = Path(job_mod.ROOT) / "wt" / POD
    tree.mkdir(parents=True)
    venv = tmp_path / "venv"
    chosen = venv / "bin" / "kirocrew"
    chosen.parent.mkdir(parents=True)
    chosen.write_text("#!/bin/sh\n", encoding="utf-8")
    chosen.chmod(0o755)
    job_mod.write_state(POD, phase="up", driver_bin=str(chosen), pod_up_ran=True)
    _record_job(monkeypatch, [])
    host.on((str(chosen), "pod", "down"), (0, json.dumps({"outcome": "stopped"}), ""))

    def _failed_install(*_a: object, **_k: object) -> str:
        shutil.rmtree(venv)
        raise job_mod.JobError("bootstrap_failed", "pip install failed")

    monkeypatch.setattr(job_mod, "up_pod", _failed_install)
    with pytest.raises(job_mod.JobError):
        job_mod.run_job([POD, "a" * 40, "github", "0", "0", "-", PUBLIC_URL, "-", "main", "-"])
    assert job_mod.read_state(POD)["pod_up_ran"] is False
    monkeypatch.setattr(job_mod, "kirocrew", _no_kirocrew)
    job_mod.down(POD)
    assert not tree.exists()


def test_the_logs_of_a_first_up_that_failed_are_the_jobs_own(
    host, monkeypatch  # noqa: F811
) -> None:
    """No ``pod up`` ran and no driver is here: the job's log is read, no driver asked."""
    job_mod.write_state(POD, phase="failed", error="bootstrap_failed: x", pod_up_ran=False)
    monkeypatch.setattr(job_mod, "kirocrew", _no_kirocrew)
    host.on(("journalctl",), (0, "pip install failed\n", ""))
    assert job_mod.logs(POD, 50) == {"pod_log": "", "job_log": "pip install failed\n"}


def _launch_fails(*_a: object) -> None:
    raise job_mod.JobError("job_not_started", "kchp-x: no more processes")


def _launch_never_listens(*_a: object) -> None:
    return None


def _launch_finds_the_port_taken(*_a: object) -> None:
    job_mod.write_state(POD, phase="failed", error="port_busy: x")


@pytest.mark.parametrize(
    ("launch", "code"),
    [
        (_launch_fails, "job_not_started"),
        (_launch_never_listens, "job_not_started"),
        (_launch_finds_the_port_taken, "port_busy"),
    ],
)
def test_a_first_start_that_fails_leaves_no_record_of_the_name(
    host, monkeypatch, launch, code  # noqa: F811
) -> None:
    """The gateway gives the name back after a first start fails: a record left in ``pods/``
    would make the owner's clean refuse ``pods_left``. A rebuild keeps its pod's record."""
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    monkeypatch.setattr(job_mod, "kept", lambda _c: [])
    monkeypatch.setattr(job_mod, "port_free", lambda _p: None)
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: "/k")
    ManualClock().install(monkeypatch, job_mod)
    monkeypatch.setattr(job_mod, "launch", launch)
    args = [POD, "a" * 40, "bundle", "47123", "10", "b" * 64, PUBLIC_URL, "-", "main", "-"]
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.start(args)
    assert caught.value.code == code and not Path(job_mod.pod_dir(POD)).exists()
    (Path(job_mod.ROOT) / "wt" / POD).mkdir(parents=True)
    with pytest.raises(job_mod.JobError):
        job_mod.start(args)
    assert job_mod.read_state(POD)["phase"] in ("starting", "failed")


def test_a_file_the_host_cannot_open_fails_the_verb_with_an_answer(
    host, capsys  # noqa: F811
) -> None:
    """No answer reads to the gateway as a host it cannot reach, which skips every later pod
    of a detach."""
    (Path(job_mod.ROOT) / (job_mod.LOCK_LEAF % POD)).mkdir(parents=True)
    assert job_mod.main(["down", POD]) == 1
    line = capsys.readouterr().out.strip().splitlines()[-1]
    answer = json.loads(line[len(job_mod.MARK) :])
    assert answer["ok"] is False and answer["code"] == "host_failed"


def test_a_downs_worktree_removal_runs_within_the_downs_own_seconds(
    host, monkeypatch  # noqa: F811
) -> None:
    job_mod.write_state(POD, phase="up")
    (Path(job_mod.ROOT) / "wt" / POD).mkdir(parents=True)
    host.on((job_mod.pod_bin(POD), "pod", "down"), (0, json.dumps({"outcome": "stopped"}), ""))
    seen: list = []

    def _run(argv: list, **kw: object) -> object:
        if "worktree" in argv:
            seen.append(kw.get("timeout", 600))
        return host(argv, **kw)

    monkeypatch.setattr(job_mod, "run", _run)
    job_mod.down(POD)
    assert seen and all(float(t) <= job_mod.DOWN_SECS for t in seen)  # type: ignore[arg-type]
