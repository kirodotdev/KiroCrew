# SPDX-License-Identifier: Apache-2.0
"""A Bot's worktree that ``git worktree remove`` left half removed.

git can drop the registration and stop before the folder is gone. The removal
then clears what git left, or keeps the folder and says why.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess

import pytest
from crewmate_worktree_helpers import (  # noqa: F401 - fixtures
    _half_removing_git,
    git_here_fixture,
    repo_fixture,
)
from test_crewmate_worktree import _kept_lines

from kiro_crew import crewmate_worktree as cw


@pytest.mark.parametrize(
    ("leftover", "keep_dotgit"),
    [("gone", False), ("gone", True), ("held", False), ("foreign", False)],
)
def test_removal_clears_what_a_half_completed_git_removal_left(
    repo, tmp_path, monkeypatch, caplog, leftover, keep_dotgit
):
    """git dropped the registration but not the folder: it goes, or is kept with why.

    Where the platform has no pinned tree walk (Windows) only an empty folder is
    removed, so a folder git left files in is kept and reported partly removed.
    """
    from kiro_crew import crewmate_worktree_leftover as left
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt
    from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers

    walk = pinned_fs.supports_pinned_tree_walk()
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    real = wt._run_git
    monkeypatch.setattr(wt, "_run_git", _half_removing_git(real, keep_dotgit=keep_dotgit))
    if leftover != "gone":
        monkeypatch.setattr(leftovers, "remove_leftover", lambda *_a, **_k: leftover)
    with caplog.at_level(logging.WARNING, logger=cw.__name__):
        removed, kept = cw.remove_crewmate_worktrees(ws, "atlas")
    if leftover != "gone" or not walk:
        # Without the walk the checked-out files keep the folder, and the identity
        # still matches, so the reason is the plain partly-removed one.
        foreign = leftover == "foreign" and walk
        why = left.FOREIGN if foreign else left.PARTLY_REMOVED
        assert os.path.isdir(found.path)
        assert (removed, kept) == ([], [found.path])
        assert any(f"kept: {why}: " in line for line in _kept_lines(caplog))
        return
    assert (removed, kept) == ([found.path], [])
    assert not os.path.lexists(found.path)
    monkeypatch.setattr(wt, "_run_git", real)
    assert cw.ensure("atlas", ws, repo).path == found.path  # the re-made Bot is not refused


def test_removal_keeps_a_worktree_git_refused_before_deleting_anything(
    repo, tmp_path, monkeypatch, caplog
):
    """A failed ``worktree remove`` that left the registration and ``.git`` is kept as on main."""
    from kiro_crew.dashboard.handlers import worktree as wt

    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    before = sorted(os.listdir(found.path))
    refused = subprocess.CompletedProcess([], 255, "", "fatal: refused")
    real = wt._run_git

    def run_git(args, cwd, **kw):
        # Only the removal is refused; the disposability checks before it run for real.
        return refused if args[:2] == ["worktree", "remove"] else real(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", run_git)
    with caplog.at_level(logging.WARNING, logger=cw.__name__):
        assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])
    assert sorted(os.listdir(found.path)) == before
    assert any(line.endswith(f"kept: {wt._git_error(refused)}") for line in _kept_lines(caplog))


@pytest.mark.parametrize("emptied", [False, True])
def test_removal_without_a_pinned_walk_only_rmdirs_what_git_left(
    repo, tmp_path, monkeypatch, caplog, emptied
):
    """Where no tree walk can be pinned (Windows), only an emptied folder goes."""
    from kiro_crew import crewmate_worktree_leftover as left
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt

    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    half = _half_removing_git(wt._run_git)

    def run_git(args, cwd, **kw):
        proc = half(args, cwd, **kw)
        if emptied and args[:2] == ["worktree", "remove"]:
            for entry in os.scandir(args[-1]):
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.unlink(entry.path)
        return proc

    monkeypatch.setattr(wt, "_run_git", run_git)
    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    with caplog.at_level(logging.WARNING, logger=cw.__name__):
        removed, kept = cw.remove_crewmate_worktrees(ws, "atlas")
    if emptied:
        assert (removed, kept) == ([found.path], [])
        assert not os.path.lexists(found.path)
        return
    assert (removed, kept) == ([], [found.path])
    assert os.listdir(found.path)  # nothing below the folder was walked or deleted
    assert any(f"kept: {left.PARTLY_REMOVED}: " in line for line in _kept_lines(caplog))
