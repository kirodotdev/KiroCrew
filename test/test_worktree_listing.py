"""The parsers of ``dashboard/handlers/worktree_listing.py``, on literal listings.

Read through ``worktree.worktree_listing``, the name the readers call them by.

A line listing (git older than 2.36, which has no ``-z``) is read only when every
record has git's exact shape and there is one record per tree git registers.
"""

from __future__ import annotations

import os
import sys

import pytest

from kiro_crew.dashboard.handlers import worktree as wt

_ZEROS = "0" * 40
_SHA = "a" * 40


@pytest.mark.parametrize(
    "text, version",
    [
        pytest.param("git version 2.34.1\n", (2, 34), id="ubuntu_22_04"),
        pytest.param("git version 2.39.3 (Apple Git-146)\n", (2, 39), id="apple"),
        pytest.param("git version 2.45.1.windows.1\n", (2, 45), id="windows"),
        pytest.param("", None, id="empty_is_unknown"),
        pytest.param("fatal: not a git command\n", None, id="not_a_version"),
    ],
)
def test_git_version(text, version):
    assert wt.worktree_listing.git_version(text) == version


def test_nul_records_split_at_the_empty_field():
    out = "\0".join(
        ["branch refs/heads/stray", "worktree /r", "HEAD a", "branch refs/heads/main", ""]
        + ["worktree /r-wt", "HEAD b", "detached", "locked initializing", "", ""]
    )
    assert wt.worktree_listing.records_from_nul(out) == [
        ["worktree /r", "HEAD a", "branch refs/heads/main"],
        ["worktree /r-wt", "HEAD b", "detached", "locked initializing"],
    ]


_WHOLE = (
    f"worktree /r\nHEAD {_SHA}\nbranch refs/heads/main\n\n"
    f"worktree /r-wt\nHEAD {_SHA}\ndetached\nlocked initializing\nprunable gone\n\n"
    "worktree /bare.git\nbare\n\n"
)


def test_a_whole_line_listing_is_read():
    assert wt.worktree_listing.records_from_lines(_WHOLE, registered=2) == [
        ["worktree /r", f"HEAD {_SHA}", "branch refs/heads/main"],
        ["worktree /r-wt", f"HEAD {_SHA}", "detached", "locked initializing", "prunable gone"],
        ["worktree /bare.git", "bare"],
    ]


def test_a_tree_whose_head_git_cannot_resolve_is_read():
    """Git prints such a tree's HEAD line with neither a branch nor a detached line."""
    out = (
        f"worktree /r\nHEAD {_SHA}\nbranch refs/heads/main\n\n"
        f"worktree /r-wt\nHEAD {_ZEROS}\nlocked\n\n"
    )
    assert wt.worktree_listing.records_from_lines(out, registered=1) == [
        ["worktree /r", f"HEAD {_SHA}", "branch refs/heads/main"],
        ["worktree /r-wt", f"HEAD {_ZEROS}", "locked"],
    ]


@pytest.mark.parametrize(
    "out, registered",
    [
        pytest.param(_WHOLE, 1, id="one_record_more_than_git_registers"),
        pytest.param(_WHOLE, 3, id="one_record_fewer_than_git_registers"),
        pytest.param(f"worktree /a\nb\nHEAD {_SHA}\ndetached\n\n", 0, id="a_path_fragment_line"),
        pytest.param(
            f"worktree /a\nHEAD {_ZEROS}\nHEAD {_SHA}\ndetached\n\n", 0, id="a_repeated_head"
        ),
        pytest.param(
            f"worktree /a\ndetached\nHEAD {_SHA}\nbranch refs/heads/x\n\n", 0, id="reordered"
        ),
        pytest.param(f"worktree /a\n\nHEAD {_SHA}\ndetached\n\n", 0, id="a_record_with_no_head"),
        pytest.param(f"worktree a\nHEAD {_SHA}\ndetached\n\n", 0, id="a_relative_path"),
        pytest.param(f'worktree "/a\\nb"\nHEAD {_SHA}\ndetached\n\n', 0, id="a_quoted_path"),
        pytest.param("worktree /a\nHEAD nothex\ndetached\n\n", 0, id="a_head_that_is_no_id"),
        pytest.param(
            f"worktree /a\nHEAD {_SHA}\ndetached\nlocked one\ntwo\n\n", 0, id="a_split_lock_reason"
        ),
        pytest.param(
            f"worktree /a\nHEAD {_ZEROS}\n\nworktree /a/b\nHEAD {_SHA}\ndetached\n\n",
            0,
            id="a_path_that_makes_a_record_of_a_bare_head_line",
        ),
    ],
)
def test_a_line_listing_that_is_not_whole_is_refused(out, registered):
    assert wt.worktree_listing.records_from_lines(out, registered=registered) is None


def test_registered_trees_are_the_entries_with_a_non_empty_gitdir_file(tmp_path):
    assert wt.worktree_listing.registered_linked_trees(str(tmp_path)) == 0
    for name, gitdir in (("one", "/x/.git\n"), ("two", "/y/.git\n"), ("empty", ""), ("none", None)):
        (tmp_path / "worktrees" / name).mkdir(parents=True)
        if gitdir is not None:
            (tmp_path / "worktrees" / name / "gitdir").write_text(gitdir, encoding="utf-8")
    (tmp_path / "worktrees" / "folder" / "gitdir").mkdir(parents=True)
    (tmp_path / "worktrees" / "folder" / "gitdir" / "x").write_text("x", encoding="utf-8")
    assert wt.worktree_listing.registered_linked_trees(str(tmp_path)) == 2


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a file its own user cannot read",
)
def test_a_gitdir_file_git_cannot_read_is_not_counted(tmp_path):
    gitdir = tmp_path / "worktrees" / "unreadable" / "gitdir"
    gitdir.parent.mkdir(parents=True)
    gitdir.write_text("/x/.git\n", encoding="utf-8")
    gitdir.chmod(0)
    try:
        assert wt.worktree_listing.registered_linked_trees(str(tmp_path)) == 0
    finally:
        gitdir.chmod(0o600)
