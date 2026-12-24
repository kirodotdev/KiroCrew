"""The branches of :mod:`kiro_crew.crewmate_worktree_leftover` that a real git run seldom takes.

Each answer :func:`clear_half_removed` can give, and each ``.git`` shape
:func:`_git_link_is_dead` reads, on a temp folder with a stand-in for the
worktree module. No git, no network, no clock.
"""

from __future__ import annotations

import logging
import types

import pytest

from kiro_crew import crewmate_worktree_leftover as left
from kiro_crew import pinned_fs
from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers


def _wt(trees):
    def branches(_repo):
        if isinstance(trees, Exception):
            raise trees
        return trees

    return types.SimpleNamespace(_worktree_branches=branches, _norm_path=str)


@pytest.mark.parametrize(
    "content, dead",
    [
        (None, True),
        (b"gitdir: gone/admin\n", True),
        (b"gitdir: here\n", False),
        (b"not a link\n", False),
        (b"", False),
        (b"\xff\xfe", False),
    ],
)
def test_git_link_is_dead_reads_each_dotgit_shape(tmp_path, content, dead):
    (tmp_path / "here").mkdir()
    if content is not None:
        (tmp_path / ".git").write_bytes(content)
    assert left._git_link_is_dead(str(tmp_path)) is dead


def test_a_dotgit_folder_is_not_a_dead_link(tmp_path):
    (tmp_path / ".git").mkdir()
    assert left._git_link_is_dead(str(tmp_path)) is False
    assert left.folder_identity(str(tmp_path)) == leftovers.dir_identity(str(tmp_path))


def test_folder_identity_is_none_for_a_dead_link_or_an_unreadable_folder(tmp_path, monkeypatch):
    assert left.folder_identity(str(tmp_path)) is None
    (tmp_path / "here").mkdir()
    (tmp_path / ".git").write_text("gitdir: here\n")
    calls: list[str] = []

    def unreadable(dest):
        calls.append(dest)
        raise OSError("gone")

    monkeypatch.setattr(leftovers, "dir_identity", unreadable)
    assert left.folder_identity(str(tmp_path)) is None
    assert calls == [str(tmp_path)]


def test_nothing_is_touched_without_an_identity_or_a_registration_list(tmp_path):
    dest = str(tmp_path)
    assert left.clear_half_removed(_wt(set()), "repo", dest, None) is None
    identity = leftovers.dir_identity(dest)
    assert left.clear_half_removed(_wt(None), "repo", dest, identity) is None
    assert left.clear_half_removed(_wt({dest}), "repo", dest, identity) is None
    assert tmp_path.is_dir()


def test_a_registration_that_cannot_be_read_keeps_the_folder(tmp_path, caplog):
    dest = str(tmp_path)
    identity = leftovers.dir_identity(dest)
    with caplog.at_level(logging.WARNING, logger=left.__name__):
        assert left.clear_half_removed(_wt(RuntimeError("git")), "repo", dest, identity) is None
    assert any("registration could not be read" in r.getMessage() for r in caplog.records)
    assert tmp_path.is_dir()


@pytest.mark.parametrize(
    "outcome, expected",
    [("gone", ""), ("foreign", left.FOREIGN), ("held", left.PARTLY_REMOVED)],
)
def test_each_pinned_walk_outcome_maps_to_its_answer(tmp_path, monkeypatch, outcome, expected):
    dest = str(tmp_path)
    identity = leftovers.dir_identity(dest)
    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: True)
    monkeypatch.setattr(leftovers, "remove_leftover", lambda *_a, **_k: outcome)
    assert left.clear_half_removed(_wt(set()), "repo", dest, identity) == expected


def test_a_pinned_walk_that_raises_keeps_the_folder(tmp_path, monkeypatch, caplog):
    dest = str(tmp_path)
    identity = leftovers.dir_identity(dest)

    def boom(*_a, **_k):
        raise OSError("held")

    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: True)
    monkeypatch.setattr(leftovers, "remove_leftover", boom)
    with caplog.at_level(logging.WARNING, logger=left.__name__):
        assert left.clear_half_removed(_wt(set()), "repo", dest, identity) == left.PARTLY_REMOVED
    assert any("could not be removed" in r.getMessage() for r in caplog.records)


def test_rmdir_if_same_answers_for_each_state(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    identity = leftovers.dir_identity(str(empty))
    assert left._rmdir_if_same(str(tmp_path / "missing"), identity) == ""
    other = tmp_path / "other"
    other.mkdir()
    assert left._rmdir_if_same(str(other), identity) == left.FOREIGN
    full = tmp_path / "full"
    full.mkdir()
    (full / "kept.txt").write_text("x")
    assert left._rmdir_if_same(str(full), leftovers.dir_identity(str(full))) == left.PARTLY_REMOVED
    assert left._rmdir_if_same(str(empty), identity) == ""
    assert not empty.exists()


@pytest.mark.parametrize("nested", [False, True])
def test_folder_entries_stops_reading_a_folder_once_past_the_limit(tmp_path, monkeypatch, nested):
    """A folder with more entries than the limit is not read whole before it is refused."""
    import os

    big = tmp_path / "sub" if nested else tmp_path
    big.mkdir(exist_ok=True)
    for n in range(40):
        (big / f"f{n}").write_text("", encoding="utf-8")
    monkeypatch.setattr(leftovers, "SNAPSHOT_MAX_ENTRIES", 5)
    real_scandir = os.scandir
    read = []

    class Counting:
        def __init__(self, path):
            self._it = real_scandir(path)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._it.close()

        def __iter__(self):
            for entry in self._it:
                read.append(entry.name)
                yield entry

    class OsWithCountingScandir(types.ModuleType):
        """``os`` for the snapshot module alone, so nothing else reads through Counting."""

        scandir = Counting

        def __getattr__(self, name):
            return getattr(os, name)

    monkeypatch.setattr(leftovers, "os", OsWithCountingScandir("os"))
    assert left.folder_entries(str(tmp_path)) is None
    assert len(read) <= 7
