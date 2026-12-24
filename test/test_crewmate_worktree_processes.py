# SPDX-License-Identifier: Apache-2.0
"""Bot worktree lookups from several processes at once (``crewmate_worktree.ensure``).

Each lookup runs in its own Python process, as a second gateway, a harness or the
CLI would. A child that reaches the branch claim holds there until every child has
reached it too, or until every other child is seen waiting on a held file lock.
Without a lock shared across processes they all reach the claim and every one but
the winner is refused. With the lock, the first child holds it through the claim,
the rest report that they wait for it, and then find its worktree. Neither release
depends on time: the bound only turns a missing signal into a failure.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from crewmate_worktree_helpers import _git, git_here_fixture, repo_fixture  # noqa: F401 - fixtures

from kiro_crew import crewmate_worktree as cw
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

PROCESSES = 3

_CHILD = """
import contextlib, json, os, sys, time
from pathlib import Path

from kiro_crew import crewmate_worktree as cw
from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers import worktree as wt

repo, workspace, ready, start, held, waiting, out, count, bound = sys.argv[1:]
me, others = str(os.getpid()), int(count) - 1
# Plain git, as the git_here fixture gives the parent; the sandbox is not under test.
wt.sandboxed_spawn_argv = lambda argv, mode="standard", **kw: (list(argv), {}, None)
claim, real_lock = wt._claim_branch, platform_compat.file_lock


def claim_together(*args, **kwargs):
    Path(held, me).touch()
    deadline = time.monotonic() + float(bound)
    while len(os.listdir(held)) < int(count) and len(os.listdir(waiting)) < others:
        if time.monotonic() > deadline:
            raise RuntimeError("no sibling reached the claim or waited on the lock")
        time.sleep(0.02)
    return claim(*args, **kwargs)


@contextlib.contextmanager
def lock_seen_waiting(fd, **kwargs):
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(real_lock(fd, wait=False))
        except BlockingIOError:
            Path(waiting, me).touch()
            stack.enter_context(real_lock(fd, **kwargs))
        yield


wt._claim_branch = claim_together
platform_compat.file_lock = lock_seen_waiting
Path(ready, me).touch()
while not os.path.exists(start):
    time.sleep(0.01)
try:
    found = cw.ensure("same", workspace, repo)
    result = {"ok": True, "path": found.path if found else None}
except cw.WorktreeRefused as exc:
    result = {"ok": False, "err": str(exc)}
Path(out).write_text(json.dumps(result), encoding="utf-8")
"""


def test_concurrent_lookups_from_several_processes_all_get_the_one_worktree(repo, tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ready, held, waiting = tmp_path / "ready", tmp_path / "held", tmp_path / "waiting"
    for folder in (ready, held, waiting):
        folder.mkdir()
    start = tmp_path / "start"
    env = {**os.environ, "KIROCREW_HOME": str(tmp_path / "home")}
    outs = [tmp_path / f"out-{i}.json" for i in range(PROCESSES)]
    argv = [repo, str(workspace), str(ready), str(start), str(held), str(waiting)]
    bound = str(FALLBACK_TIMEOUT_SECS / 2)
    children: list[subprocess.Popen] = []
    try:
        for out in outs:
            children.append(
                subprocess.Popen(
                    [sys.executable, "-c", _CHILD, *argv, str(out), str(PROCESSES), bound],
                    env=env,
                    cwd=tmp_path,
                )
            )
        wait_until(lambda: len(os.listdir(ready)) == PROCESSES)
        start.touch()
        codes = [child.wait(timeout=FALLBACK_TIMEOUT_SECS) for child in children]
    finally:
        start.touch()
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    assert codes == [0] * PROCESSES
    results = [json.loads(out.read_text(encoding="utf-8")) for out in outs]
    assert [r["ok"] for r in results] == [True] * PROCESSES, results
    assert len({r["path"] for r in results}) == 1
    listed = _git(repo, "worktree", "list", "--porcelain").count("worktree ")
    assert listed == 2  # the checkout and the one Bot worktree


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_link_at_the_lock_folder_is_refused_and_its_target_keeps_its_mode(tmp_path, monkeypatch):
    home, shared = tmp_path / "home", tmp_path / "shared"
    home.mkdir()
    shared.mkdir(mode=0o775)
    shared.chmod(0o775)
    (home / cw._PROCESS_LOCKS_DIR).symlink_to(shared, target_is_directory=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    with pytest.raises(cw.WorktreeRefused, match="lookup lock"):
        with cw._process_lock(str(tmp_path / "dest")):
            pass
    assert shared.stat().st_mode & 0o777 == 0o775
    assert os.listdir(shared) == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_link_at_the_lock_file_is_refused(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    dest = str(tmp_path / "dest")
    with cw._process_lock(dest):
        pass
    (lock,) = (home / cw._PROCESS_LOCKS_DIR).iterdir()
    target = tmp_path / "elsewhere"
    target.write_text("keep\n", encoding="utf-8")
    lock.unlink()
    lock.symlink_to(target)
    with pytest.raises(cw.WorktreeRefused, match="lookup lock"):
        with cw._process_lock(dest):
            pass
    assert target.read_text(encoding="utf-8") == "keep\n"


def test_the_lock_file_opens_through_the_windows_link_refusing_open(tmp_path, monkeypatch):
    """Windows has no ``O_NOFOLLOW``: the open must take the reparse-point check there."""
    from kiro_crew import platform_compat_links as links

    opened: list[str] = []

    def no_reparse(path, *, directory, links_only):
        opened.append(os.fspath(path))
        return os.open(path, os.O_RDWR | os.O_CREAT, 0o600)

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(links, "IS_POSIX", False)
    monkeypatch.setattr(links, "win_open_no_reparse", no_reparse)
    with cw._process_lock(str(tmp_path / "dest")):
        pass
    assert len(opened) == 1 and opened[0].endswith(".lock")
