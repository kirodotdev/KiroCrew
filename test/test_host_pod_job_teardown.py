"""What a host pod's ``down`` and a failed ``up`` leave behind: nothing, or the name kept.

``host_pod_job.run`` is replaced by a recorder, as in ``test_cloud_host_pod_job``; only the
files under ``tmp_path`` are real. Pinned here:

* every step of a ``down`` has what is left of its own seconds, and a ``down`` that leaves
  the worktree, the pod's ref or its folder answers ``down_failed`` and keeps the name;
* a ``down`` stops the pod's answer jobs before it removes their folder, and no read
  launches one while it does;
* a job is stopped and read by the runner that launched it, whatever the override says now;
* a ``pod up`` that the job ended (its timeout, a stop) has the pod it started stopped.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from host_pod_git_helpers import git as _git
from path_identity import lists_worktree
from test_cloud_host_pod_job import _job_worktree

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_stop as job_stop

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")

POD = "fix-login"
URL = "https://github.com/kirodotdev/KiroCrew.git"


class _Commands:
    """``host_pod_job.run``: answers by the longest argv prefix (a git call by its words
    after ``-C <repo>``), and records each argv and its timeout."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], float]] = []
        self.rules: dict[tuple[str, ...], tuple[int, str, str]] = {}

    def __call__(self, argv: list, *, timeout: float = 600, **_k: Any) -> Any:
        argv = [str(a) for a in argv]
        self.calls.append((argv, timeout))
        key = _key(argv)
        found = [p for p in self.rules if key[: len(p)] == p]
        answer = self.rules[max(found, key=len)] if found else (0, "", "")
        return subprocess.CompletedProcess(argv, *answer)

    def ran(self, *prefix: str) -> list:
        return [(a, t) for a, t in self.calls if _key(a)[: len(prefix)] == prefix]


def _key(argv: list) -> tuple:
    """*argv*, a git call (``<git> -C <repo> ...``) as ``("git", ...)`` its words after ``-C``."""
    if len(argv) > 2 and argv[1] == "-C" and Path(argv[0]).name == "git":
        return ("git", *argv[3:])
    return tuple(argv)


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Commands:
    commands = _Commands()
    monkeypatch.setenv(job_mod.BACKEND_ENV, "systemd")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    monkeypatch.setattr(job_mod, "run", commands)
    monkeypatch.setattr(job_mod, "kirocrew", lambda: "/home/u/.local/bin/kirocrew")
    commands.rules[("systemctl", "--user", "is-active")] = (3, "inactive\n", "")
    stopped = json.dumps({"outcome": "stopped"})
    commands.rules[("/home/u/.local/bin/kirocrew", "pod", "down")] = (0, stopped, "")
    return commands


def _pod_with_tree_and_repo() -> Path:
    job_mod.write_state(POD, phase="up")
    tree = _job_worktree(Path(job_mod.ROOT) / "wt" / POD)
    (tree / "file").write_text("x", encoding="utf-8")
    return tree


def test_each_step_of_a_down_has_only_the_seconds_left(host) -> None:
    _pod_with_tree_and_repo()
    assert job_mod.down(POD)["outcome"] == "stopped"
    for verb in (("worktree", "remove"), ("update-ref", "-d")):
        ((argv, timeout),) = host.ran("git", *verb)
        assert timeout <= job_mod.DOWN_SECS, argv


@pytest.mark.parametrize(
    ("answer", "refused"),
    [
        ("fatal: 'x' is not a working tree", False),
        ("error: failed to delete '.git/worktrees/x': Permission denied", True),
    ],
)
def test_a_down_asks_git_to_drop_its_own_worktree_alone(host, answer, refused) -> None:
    """A clone that never held the tree is done; any other refusal keeps the name. The
    removal is forced twice, so a registration still locked goes too."""
    tree = _pod_with_tree_and_repo()
    host.rules[("git", "worktree", "remove")] = (128, "", answer)
    if not refused:
        assert job_mod.down(POD)["outcome"] == "stopped"
        ((argv, _),) = host.ran("git", "worktree", "remove")
        assert argv[3:] == ["worktree", "remove", "--force", "--force", str(tree)]
        return
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.down(POD)
    assert caught.value.code == "down_failed"
    assert job_mod.read_state(POD)["phase"] == "up"


def test_a_down_forgets_a_locked_registration_and_leaves_a_folder_not_its_own(
    tmp_path, monkeypatch
) -> None:
    """A ``worktree add`` killed by its timeout leaves its registration locked: the down
    drops it with real git, and no other one; a folder still at a registered path stays."""
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    repo = tmp_path.resolve() / "clone"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "a")
    trees = {each: repo.parent / "wt" / each for each in ("killed", "other", "foreign")}
    for tree in trees.values():
        _git(repo, "worktree", "add", "-q", "--detach", str(tree))
    for each in ("killed", "foreign"):
        (repo / ".git" / "worktrees" / each / "locked").write_text("initializing", encoding="utf-8")
        shutil.rmtree(trees[each])
    trees["foreign"].mkdir()  # a folder at that path that git does not recognise
    git = shutil.which("git") or "git"
    for each in ("killed", "foreign"):
        job_stop._forget_worktree(job_mod, git, str(repo), str(trees[each]), time.monotonic() + 60)
    listed = _git(repo, "worktree", "list", "--porcelain")
    assert not lists_worktree(listed, trees["killed"])
    assert lists_worktree(listed, trees["other"]) and lists_worktree(listed, trees["foreign"])
    assert trees["foreign"].is_dir() and (trees["other"] / "a.txt").is_file()


def test_a_down_that_could_not_delete_the_pods_ref_keeps_the_name(host) -> None:
    _pod_with_tree_and_repo()
    host.rules[("git", "update-ref", "-d")] = (1, "", "cannot lock ref")
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.down(POD)
    assert caught.value.code == "down_failed"
    assert job_mod.read_state(POD)["phase"] == "up"


def test_a_down_whose_worktree_is_still_there_keeps_the_name(host, monkeypatch) -> None:
    tree = _pod_with_tree_and_repo()
    real = job_stop.subprocess.run
    monkeypatch.setattr(job_stop.subprocess, "run", lambda *_a, **_k: None)  # rm removed nothing
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.down(POD)
    assert caught.value.code == "down_failed"
    # Nothing half removed stays at the worktree's place, where no verb could tell it is ours.
    left = Path(job_mod.pod_dir(POD)) / job_mod.LEAVING_LEAF
    assert not tree.exists() and left.is_dir() and job_mod.read_state(POD)["phase"] == "up"
    monkeypatch.setattr(job_stop.subprocess, "run", real)
    assert job_mod.down(POD)["outcome"] == "stopped"
    assert not Path(job_mod.pod_dir(POD)).exists()


def test_a_down_stops_the_answer_jobs_before_it_removes_their_folder(host) -> None:
    job_mod.write_state(POD, phase="up")
    job_mod.write_json(job_mod._marker(POD, "status", "48123"), {"phase": "listening"})
    job_mod.write_json(
        job_mod._files(job_mod.answer_unit(POD, "48124"), POD)[0], {"runner": "systemd"}
    )
    running = {job_mod.answer_unit(POD, p) for p in ("48123", "48124")}
    for each in running:
        host.rules[("systemctl", "--user", "is-active", each)] = (0, "active\n", "")
    job_mod.down(POD)
    for each in running:
        assert host.ran("systemctl", "--user", "stop", each)
    assert not Path(job_mod.pod_dir(POD)).exists()


def test_no_read_launches_its_job_while_a_down_holds_the_pods_answers(host, monkeypatch) -> None:
    launched: list = []
    monkeypatch.setattr(job_mod, "GRACE_SECS", 2)  # flake-ok: the wait under test must end
    monkeypatch.setattr(job_mod, "launch", lambda *a: launched.append(a))
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    with job_mod.answers_lock(POD, time.monotonic() + 60, "down"):
        with pytest.raises(job_mod.JobError) as caught:
            job_mod.answer(POD, "48123", "b" * 64, "status")
    assert caught.value.code == "handout_failed" and launched == []


def test_a_job_is_stopped_by_the_runner_that_launched_it(host, monkeypatch) -> None:
    grouped: list = []
    monkeypatch.setattr(job_stop, "stop_group", lambda _j, unit, *_a: grouped.append(unit))
    detached = job_mod.unit(POD)
    job_mod.write_json(job_mod._files(detached, POD)[0], {"runner": "detached", "pid": 4})
    job_mod.stop_job(detached, POD, if_active=True)
    assert grouped == [detached] and not host.ran("systemctl", "--user", "stop")
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    unit = job_mod.token_unit(POD)
    job_mod.write_json(job_mod._files(unit, POD)[0], {"runner": "systemd"})
    host.rules[("systemctl", "--user", "is-active", unit)] = (0, "active\n", "")
    job_mod.stop_job(unit, POD, if_active=True)
    assert host.ran("systemctl", "--user", "stop", unit) and grouped == [detached]


@pytest.mark.parametrize("code", ["timed_out", "job_stopped"])
def test_a_pod_up_the_job_ended_has_its_pod_stopped(host, monkeypatch, code) -> None:
    tree = Path(job_mod.ROOT) / "wt" / POD
    monkeypatch.setattr(job_mod, "receive", lambda *_a: "")
    monkeypatch.setattr(job_mod, "fetch", lambda *_a: "repo")
    monkeypatch.setattr(job_mod, "checkout", lambda *_a: str(tree))

    def _up(*_a: Any, **_k: Any) -> str:
        job_mod.write_state(POD, pod_up_ran=True)
        raise job_mod.JobError(code, "pod up was ended")

    monkeypatch.setattr(job_mod, "up_pod", _up)
    with pytest.raises(job_mod.JobError):
        job_mod.run_job([POD, "a" * 40, "github", "0", "0", "-", URL, "-", "main", "-"])
    (argv, _t), *_ = host.ran("/home/u/.local/bin/kirocrew", "pod", "down")
    assert argv[3] == POD and "--expect-checkout" in argv
    assert job_mod.read_state(POD)["phase"] == "failed"


def test_a_down_that_could_not_move_the_worktree_keeps_the_name(host, monkeypatch) -> None:
    tree = _pod_with_tree_and_repo()
    real = job_stop.os.replace

    def _replace(src: Any, dst: Any) -> None:
        if str(src) == str(tree):
            raise PermissionError(13, "Permission denied")
        real(src, dst)

    monkeypatch.setattr(job_stop.os, "replace", _replace)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.down(POD)
    assert caught.value.code == "down_failed" and "Permission denied" in str(caught.value)
    assert tree.is_dir() and job_mod.read_state(POD)["phase"] == "up"


@pytest.mark.parametrize("how", ["no rm", "rm runs out of time"])
def test_a_folder_is_removed_or_the_down_fails(tmp_path, monkeypatch, how) -> None:
    """A host without ``/bin/rm`` removes the tree itself; an ``rm`` past the down's seconds
    leaves it, and that is a failed down."""
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "file").write_text("x", encoding="utf-8")
    if how == "no rm":
        monkeypatch.setattr(job_stop.os, "access", lambda *_a: False)
        job_stop.remove(job_mod, str(tree), time.monotonic() + 60)
        assert not tree.exists()
        return

    def _slow(argv: list, **_k: Any) -> Any:
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(job_stop.os, "access", lambda *_a: True)
    monkeypatch.setattr(job_stop.subprocess, "run", _slow)
    with pytest.raises(job_mod.JobError) as caught:
        job_stop.remove(job_mod, str(tree), time.monotonic() + 60)
    assert caught.value.code == "down_failed" and tree.is_dir()


@pytest.mark.parametrize("driver", ["", "/h/kirocrew"])
def test_a_roll_back_never_replaces_the_jobs_own_failure(monkeypatch, driver) -> None:
    stopped: list = []

    def _refused(bin_: str, *_a: Any) -> dict:
        stopped.append(bin_)
        raise job_mod.JobError("down_failed", "pod down was refused")

    monkeypatch.setattr(job_mod, "stopping_bin", lambda _name: driver)
    monkeypatch.setattr(job_mod, "stop_own", _refused)
    job_stop.roll_back(job_mod, POD)
    assert stopped == ([driver] if driver else [])
