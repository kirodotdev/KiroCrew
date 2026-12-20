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
from pathlib import Path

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


@pytest.mark.parametrize("planted", ["", "while git removes", "after the record", "parent moved"])
def test_a_bot_made_again_clears_the_folder_git_left_once_nothing_holds_it(
    repo, tmp_path, monkeypatch, planted
):
    """Without a pinned walk (Windows) the folder git left files in is recorded, and
    the Bot made again under that name gets its worktree there; a file saved after
    the removal was checked, a link planted after the record, or a link left where
    its moved parent was, keeps the folder and stays."""
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt
    from kiro_crew.testing.links import make_dir_link

    # A filesystem with no directory birth time writes no receipt; pin one from the inode.
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.worktree_leftovers.birth_time",
        lambda info, **_kw: float(info.st_ino),
    )
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "mine.txt").write_text("mine\n", encoding="utf-8")
    real = wt._run_git
    half = _half_removing_git(real)

    def run_git(args, cwd, **kw):
        if planted == "while git removes" and args[:2] == ["worktree", "remove"]:
            (Path(args[-1]) / "recovery.txt").write_text("unsaved\n", encoding="utf-8")
        return half(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", run_git)
    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])
    assert os.listdir(found.path)  # git left the checked-out files: the folder stays
    monkeypatch.setattr(wt, "_run_git", real)
    if planted == "after the record":
        make_dir_link(Path(found.path) / "link", outside)
        with pytest.raises(cw.WorktreeRefused, match="is not a worktree of"):
            cw.ensure("atlas", ws, repo)
        assert os.path.lexists(os.path.join(found.path, "link"))
    elif planted == "parent moved":
        old_parent = Path(found.path).parent
        moved_parent = tmp_path / "moved"
        old_parent.rename(moved_parent)  # rename-ok: a stand-in for another process moving it
        make_dir_link(old_parent, moved_parent)
        moved = moved_parent / Path(found.path).name
        entries = sorted(os.listdir(moved))
        with pytest.raises(cw.WorktreeRefused, match="is not a worktree of"):
            cw.ensure("atlas", ws, repo)
        assert moved.is_dir() and sorted(os.listdir(moved)) == entries
    elif planted == "while git removes":
        with pytest.raises(cw.WorktreeRefused, match="is not a worktree of"):
            cw.ensure("atlas", ws, repo)
        recovery = Path(found.path) / "recovery.txt"
        assert recovery.read_text(encoding="utf-8") == "unsaved\n"
    else:
        try:
            again = cw.ensure("atlas", ws, repo)
        except cw.WorktreeRefused as refused:
            pytest.fail(f"the Bot made again was refused its worktree: {refused}")
        assert again.path == found.path
        assert os.path.isfile(os.path.join(again.path, ".git"))
    assert (outside / "mine.txt").read_text(encoding="utf-8") == "mine\n"
