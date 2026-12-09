"""``git worktree list`` on a git older than 2.36, which refuses ``-z``.

The real git runs every call, except that ``-z`` on ``worktree list`` is refused and
``git version`` answers ``2.34.1``, as Ubuntu 22.04's git does. The line form is the
real git's own: every git prints the path in it unquoted, as 2.34 does. Below 2.36 the line
listing is read only when it proves itself whole; a worktree path holding line breaks
is refused by name instead of read into a wrong path or a wrong head.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.dashboard.handlers import worktree as wt
from kiro_crew.slack.code_channels.workspace import git_ops
from kiro_crew.testing.wait import default_timeout

_ZEROS = "0" * 40

#: A path whose line breaks make it read as a whole record of its own in the line form.
_FORGING_NAME = f"x\nHEAD {_ZEROS}\ndetached\n\nworktree "

_needs_newline_paths = pytest.mark.skipif(
    sys.platform == "win32", reason="a Windows path cannot hold a line break"
)


# ── the readers, on a real repository under a git 2.34.1 stand-in ──────────


@pytest.fixture
def old_git(tmp_path, monkeypatch):
    """``(root, git)``: a synthetic repository, and ``_run_git`` answering as git 2.34.1."""
    empty_cfg = tmp_path / "gitconfig"
    empty_cfg.write_text("", encoding="utf-8")
    env = dict(os.environ)
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(empty_cfg),
            "GIT_AUTHOR_NAME": "Synthetic",
            "GIT_AUTHOR_EMAIL": "synthetic@example.invalid",
            "GIT_COMMITTER_NAME": "Synthetic",
            "GIT_COMMITTER_EMAIL": "synthetic@example.invalid",
        }
    )
    env.update(git_maintenance_off_entries(env))

    def plain_git(args, cwd, *, stdout_decoder=None, **kw):
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )

    def git_2_34(args, cwd, *, stdout_decoder=None, **kw):
        if args[:2] == ["worktree", "list"] and "-z" in args:
            return subprocess.CompletedProcess(args, 129, "", "error: unknown switch `z'\n")
        if args == ["version"]:
            return subprocess.CompletedProcess(args, 0, "git version 2.34.1\n", "")
        return plain_git(args, cwd)

    monkeypatch.setattr(wt, "_run_git", git_2_34)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text("print('v1')\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "app.py"], ["commit", "-q", "-m", "base"]):
        proc = plain_git(args, str(root))
        assert proc.returncode == 0, proc.stderr
    return os.path.realpath(str(root)), plain_git


def _add_tree(git, root: str, path: str, branch: str) -> None:
    proc = git(["worktree", "add", "-q", "-b", branch, path], root)
    assert proc.returncode == 0, proc.stderr


def _head(git, cwd: str) -> str:
    return git(["rev-parse", "HEAD"], cwd).stdout.strip()


def test_the_dashboard_create_and_its_retry_work(old_git):
    root, _ = old_git
    payload, status = wt._create_worktree_sync(root, "followup/old-git")
    assert status == 200 and payload["reused"] is False, payload
    again, status = wt._create_worktree_sync(root, "followup/old-git")
    assert status == 200 and again["reused"] is True and again["path"] == payload["path"]


def test_branches_heads_and_lock_reasons_are_read(old_git, tmp_path):
    root, git = old_git
    tree = os.path.join(os.path.realpath(str(tmp_path)), "repo-wt-feat")
    _add_tree(git, root, tree, "feat/a")
    assert git(["worktree", "lock", "--reason", "initializing", tree], root).returncode == 0
    assert wt._worktree_branches(root) == {
        wt._norm_path(root): git(["symbolic-ref", "--short", "HEAD"], root).stdout.strip(),
        wt._norm_path(tree): "feat/a",
    }
    assert wt._lock_reason(root, tree) == "initializing"
    assert git_ops.worktree_heads(root) == {
        git_ops._canonical(root): _head(git, root),
        git_ops._canonical(tree): _head(git, tree),
    }


@_needs_newline_paths
def test_a_path_that_forges_a_record_is_refused_naming_git_2_36(old_git, tmp_path):
    root, git = old_git
    forged = os.path.join(os.path.realpath(str(tmp_path)), _FORGING_NAME, "forged")
    _add_tree(git, root, forged, "feat/forged")
    listed = wt._run_git(["worktree", "list", "--porcelain"], root).stdout
    assert "\nworktree /" in listed and f"HEAD {_ZEROS}" in listed  # it does read as a record
    assert wt._worktree_branches(root) is None
    assert wt._lock_reason(root, forged) is None
    assert git_ops.worktree_heads(root) == {}
    payload, status = wt._create_worktree_sync(root, "followup/next")
    assert status == 503
    assert "git 2.34 cannot list" in payload["error"]
    assert "git 2.36 or later" in payload["error"]


@_needs_newline_paths
def test_the_same_path_reads_whole_with_z(old_git, tmp_path, monkeypatch):
    """Positive control: a git that takes ``-z`` reads the forging path as one tree."""
    root, git = old_git
    forged = os.path.join(os.path.realpath(str(tmp_path)), _FORGING_NAME, "forged")
    _add_tree(git, root, forged, "feat/forged")
    if git(["worktree", "list", "--porcelain", "-z"], root).returncode != 0:
        pytest.skip("the git on PATH has no worktree list -z")
    monkeypatch.setattr(wt, "_run_git", git)
    trees = wt._worktree_branches(root)
    assert trees is not None and len(trees) == 2
    assert trees[wt._norm_path(forged)] == "feat/forged"


@_needs_newline_paths
def test_a_tree_added_while_the_line_listing_is_read_refuses_it(old_git, tmp_path, monkeypatch):
    """A tree added after the listing would let the forged record pass the count."""
    root, git = old_git
    base = os.path.realpath(str(tmp_path))
    _add_tree(git, root, os.path.join(base, _FORGING_NAME, "forged"), "feat/forged")
    stand_in = wt._run_git
    late_trees: list[str] = []

    def add_a_tree_once_listed(args, cwd, **kw):
        listed = stand_in(args, cwd, **kw)
        if args == ["worktree", "list", "--porcelain"] and not late_trees:
            late_trees.append(os.path.join(base, "repo-wt-late"))
            _add_tree(git, root, late_trees[0], "feat/late")
        return listed

    monkeypatch.setattr(wt, "_run_git", add_a_tree_once_listed)
    assert wt._worktree_records(root) == wt._WORKTREE_LIST_FAILED


def test_a_registry_that_cannot_be_read_is_a_listing_failure(old_git, monkeypatch):
    root, _ = old_git
    monkeypatch.setattr(wt.worktree_listing, "registered_linked_trees", lambda common_dir: None)
    assert wt._worktree_records(root) == wt._WORKTREE_LIST_FAILED
