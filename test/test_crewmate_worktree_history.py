# SPDX-License-Identifier: Apache-2.0
"""What a Bot worker's own worktree's history keeps, when its close or its Bot's deletion would remove it.

The commit check of :func:`kiro_crew.crewmate_worktree_disposable.is_provably_disposable`
and the ``AUTO_MERGE`` rule of :mod:`kiro_crew.crewmate_worktree_history`, asked of a
worker's own worktree as ``test_crewmate_worktree_disposable`` asks the rest: a
commit, tag, tree or blob only the worktree's own history names keeps it, what a
finished rebase leaves lets it go, and no read of that history fetches from a
partial clone's remote.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from crewmate_worktree_helpers import (  # noqa: F401 - fixtures
    _commit_in,
    _git,
    _init,
    edition_runtime_fixture,
    git_here_fixture,
    repo_fixture,
)
from test_crewmate_worktree_disposable import (  # noqa: F401 - fixtures
    _commit_kept_only_by_its_files,
    _own_git_folder,
    _passthrough_spawn_keeping_env,
    _verdict,
    _write,
    worker_worktree_fixture,
)

from conftest import make_dir_link, requires_symlinks
from kiro_crew import crewmate_worktree_history as history
from kiro_crew.dashboard.handlers import worktree as wt
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def test_a_commit_only_rebase_head_names_keeps_the_worktree(worker_worktree):
    """A rebase that stopped and went on leaves ``REBASE_HEAD``, read as ``ORIG_HEAD`` is."""
    found = worker_worktree()
    sha = _commit_kept_only_by_its_files(found)
    _git(found.path, "update-ref", "REBASE_HEAD", sha)
    removable, why = _verdict(found)
    assert not removable and sha[:12] in why


_KNOWN_TO_KEEP = "it holds a tag, tree or blob no shared branch, tag or reflog is known to keep "


def _an_object_only_a_planted_name_holds(found, kind: str) -> str:
    """A tag of ``HEAD`` whose ref is deleted, a tree staged and dropped again, or a
    blob in that tree: nothing but the name planted next holds it."""
    if kind == "tag":
        _git(found.path, "tag", "-a", "-m", "notes kept nowhere else", "dropped")
        tag = _git(found.path, "rev-parse", "refs/tags/dropped")
        _git(found.path, "update-ref", "-d", "refs/tags/dropped")
        return tag
    _write(os.path.join(found.path, "README.md"), "dropped work\n")
    _git(found.path, "add", "README.md")
    tree = _git(found.path, "write-tree")
    _git(found.path, "reset", "-q", "--hard")
    return tree if kind == "tree" else _git(found.path, "rev-parse", f"{tree}:README.md")


@pytest.mark.parametrize("kind", ["tag", "tree", "blob"])
@pytest.mark.parametrize("name", ["REBASE_HEAD", "ORIG_HEAD", "refs/worktree/kept"])
def test_a_tag_tree_or_blob_only_its_own_history_names_keeps_the_worktree(
    worker_worktree, name, kind
):
    """A tag of a commit a branch holds counts too: the commit stays, the tag would go."""
    found = worker_worktree()
    planted = _an_object_only_a_planted_name_holds(found, kind)
    _git(found.path, "update-ref", name, planted)
    assert _git(found.path, "status", "--porcelain") == ""
    assert _verdict(found) == (
        False,
        _KNOWN_TO_KEEP + f"({planted[:12]})",
    )


def test_a_tag_fetched_by_name_keeps_the_worktree_though_a_branch_holds_its_commit(
    repo, worker_worktree, tmp_path
):
    """``git fetch <url> refs/tags/<name>`` stores no ref: only ``FETCH_HEAD`` names the tag."""
    found = worker_worktree()
    upstream = str(tmp_path / "upstream")
    _git(repo, "tag", "-a", "-m", "notes kept nowhere else", "v1")
    tag = _git(repo, "rev-parse", "refs/tags/v1")
    _git(repo, "clone", "-q", "--bare", repo, upstream)
    _git(repo, "tag", "-d", "v1")
    _git(found.path, "fetch", "-q", "--no-tags", upstream, "refs/tags/v1")
    assert _git(found.path, "rev-parse", "FETCH_HEAD") == tag
    assert _git(repo, "for-each-ref", "--points-at", tag) == ""
    assert _verdict(found) == (
        False,
        _KNOWN_TO_KEEP + f"({tag[:12]})",
    )


@pytest.mark.parametrize("kind", ["tag", "tree", "blob"])
def test_a_tag_tree_or_blob_a_shared_tag_holds_lets_the_worktree_go(worker_worktree, kind):
    """A tag that stays holds each through tags and trees alone, so nothing is lost."""
    found = worker_worktree()
    _write(os.path.join(found.path, "README.md"), "work a tag keeps\n")
    _git(found.path, "add", "README.md")
    tree = _git(found.path, "write-tree")
    _git(found.path, "reset", "-q", "--hard")
    _git(found.path, "tag", "-a", "-m", "kept", "kept", tree)
    planted = {
        "tag": _git(found.path, "rev-parse", "refs/tags/kept"),
        "tree": tree,
        "blob": _git(found.path, "rev-parse", f"{tree}:README.md"),
    }[kind]
    _git(found.path, "update-ref", "refs/worktree/kept", planted)
    assert _verdict(found) == (True, "")


def test_a_tree_only_a_shared_commit_holds_still_keeps_the_worktree(worker_worktree):
    """Finding it there would read every shared tree, so the check does not look."""
    found = worker_worktree()
    tree = _git(found.path, "rev-parse", "HEAD^{tree}")
    _git(found.path, "update-ref", "refs/worktree/kept", tree)
    assert _verdict(found) == (False, _KNOWN_TO_KEEP + f"({tree[:12]})")


def _local_objects(path: str) -> set[str]:
    """Every object the repository of *path* holds itself; listing them fetches nothing."""
    return set(_git(path, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").split())


def _a_commit_only_the_remote_holds(
    repo: str, tmp_path: Path, left_out: str
) -> tuple[str, set[str]]:
    """Makes *repo* a partial clone, filtered by *left_out*, of a remote holding a commit
    *repo* never fetched: that commit's name, and the objects of it the filter leaves out."""
    upstream = tmp_path / "upstream"
    _git(repo, "clone", "-q", "--bare", repo, str(upstream))
    _git(str(upstream), "config", "uploadpack.allowFilter", "true")
    _git(str(upstream), "config", "uploadpack.allowAnySHA1InWant", "true")
    elsewhere = str(tmp_path / "elsewhere")
    _git(str(tmp_path), "clone", "-q", upstream.as_uri(), elsewhere)
    _git(elsewhere, "config", "user.email", "t@example.com")
    _git(elsewhere, "config", "user.name", "t")
    _commit_in(elsewhere, "lost.md", "work only the remote holds")
    lost = _git(elsewhere, "rev-parse", "HEAD")
    left_out_objects = {_git(elsewhere, "rev-parse", "HEAD:lost.md")}
    if left_out == "tree:0":
        left_out_objects.add(_git(elsewhere, "rev-parse", "HEAD^{tree}"))
    _git(elsewhere, "push", "-q", "origin", "HEAD:refs/hidden/lost")
    for key, value in (
        ("remote.origin.url", upstream.as_uri()),
        ("remote.origin.promisor", "true"),
        ("remote.origin.partialclonefilter", left_out),
        ("extensions.partialClone", "origin"),
    ):
        _git(repo, "config", key, value)
    return lost, left_out_objects


@pytest.mark.parametrize("left_out", ["blob:none", "tree:0"])
def test_a_lost_commit_in_a_partial_clone_keeps_the_worktree_with_nothing_fetched(
    repo, worker_worktree, tmp_path, left_out
):
    """A commit fetched without its files, or without its trees too, is found with
    no read of them: the remote that still has them is never asked for one."""
    found = worker_worktree()
    lost, never_fetched = _a_commit_only_the_remote_holds(repo, tmp_path, left_out)
    _git(found.path, "fetch", "-q", "origin", lost)
    assert _git(found.path, "rev-parse", "FETCH_HEAD") == lost
    assert not never_fetched & _local_objects(repo)
    assert _verdict(found) == (
        False,
        f"it holds a commit no shared branch, tag or reflog keeps ({lost[:12]})",
    )
    assert not never_fetched & _local_objects(repo)


def test_a_commit_fetch_head_names_that_the_clone_lacks_is_never_fetched(
    repo, worker_worktree, tmp_path, monkeypatch
):
    """``FETCH_HEAD`` can name a commit a partial clone does not hold, such as one fetched
    by name from a remote that is not its promisor and pruned since, while the promisor
    remote still has it: reading that name must not fetch it back. git gets the
    environment each read gives it, as from the real sandboxed spawn."""
    found = worker_worktree()
    lost, _left_out = _a_commit_only_the_remote_holds(repo, tmp_path, "blob:none")
    fetch_head = Path(_own_git_folder(found.path), "FETCH_HEAD")
    fetch_head.write_text(f"{lost}\t\tbranch 'main' of x\n", encoding="utf-8")
    assert lost not in _local_objects(repo)
    monkeypatch.setattr(wt, "sandboxed_spawn_argv", _passthrough_spawn_keeping_env)
    assert _verdict(found) == (False, "git could not read its history")
    assert lost not in _local_objects(repo)


def test_a_shared_tag_gone_between_the_walks_fetches_nothing_for_the_second(
    repo, worker_worktree, tmp_path, monkeypatch
):
    """A tag that holds a commit while the first walk runs and is deleted before the
    second leaves the second that commit to walk, whose tree a ``tree:0`` clone left
    out: the read fails and keeps the worktree, and the remote is never asked for it."""
    found = worker_worktree()
    lost, never_fetched = _a_commit_only_the_remote_holds(repo, tmp_path, "tree:0")
    _git(found.path, "fetch", "-q", "origin", lost)
    _git(repo, "tag", "held", lost)
    assert not never_fetched & _local_objects(repo)
    monkeypatch.setattr(wt, "sandboxed_spawn_argv", _passthrough_spawn_keeping_env)
    real = wt._run_git

    def tag_deleted_after_the_first_walk(args, cwd, **kwargs):
        done = real(args, cwd, **kwargs)
        if args[:1] == ["rev-list"] and "--objects" not in args:
            _git(repo, "tag", "-d", "held")
        return done

    monkeypatch.setattr(wt, "_run_git", tag_deleted_after_the_first_walk)
    assert _verdict(found) == (False, "git could not read its history")
    assert not never_fetched & _local_objects(repo)


def test_both_history_walks_run_where_no_fetch_can_start(worker_worktree, monkeypatch):
    """A partial clone's git fetches a left-out object a read needs from its remote:
    ``GIT_NO_LAZY_FETCH`` stops that on git 2.44 and later, no allowed protocol before."""
    found = worker_worktree()
    walks: list[dict[str, str]] = []
    real = wt._run_git

    def spy(args, cwd, **kwargs):
        if args[:1] == ["rev-list"]:
            walks.append(dict(kwargs.get("env") or {}))
        return real(args, cwd, **kwargs)

    monkeypatch.setattr(wt, "_run_git", spy)
    assert _verdict(found) == (True, "")
    assert [(env.get("GIT_NO_LAZY_FETCH"), env.get("GIT_ALLOW_PROTOCOL")) for env in walks] == [
        ("1", ""),
        ("1", ""),
    ]


@pytest.mark.parametrize(
    ("name", "target"), [("AUTO_MERGE", "HEAD^{tree}"), ("REBASE_HEAD", "HEAD")]
)
def test_what_a_finished_rebase_leaves_in_the_worktrees_own_git_folder_lets_it_go(
    worker_worktree, name, target
):
    """A finished rebase, cherry-pick or ``pull --rebase`` leaves ``AUTO_MERGE`` naming
    ``HEAD``'s tree (the next commit removes it); one that stopped and went on leaves
    ``REBASE_HEAD`` for good."""
    found = worker_worktree()
    _git(found.path, "update-ref", name, _git(found.path, "rev-parse", target))
    assert os.path.isfile(os.path.join(_own_git_folder(found.path), name))
    assert _verdict(found) == (True, "")


def _a_commit_only_it_names(found, _scratch: Path) -> None:
    _git(found.path, "update-ref", "AUTO_MERGE", _commit_kept_only_by_its_files(found))


def _a_stash_popped_then_discarded(found, _scratch: Path) -> None:
    """``stash pop`` records the tree it merged in; with those changes discarded and
    the stash dropped, that tree is the only record of them."""
    _write(os.path.join(found.path, "README.md"), "stashed work\n")
    _git(found.path, "stash", "-q")
    _git(found.path, "stash", "pop", "-q")
    _git(found.path, "checkout", "-q", "--", ".")
    if not os.path.isfile(os.path.join(_own_git_folder(found.path), "AUTO_MERGE")):
        pytest.skip("this git leaves no AUTO_MERGE after a stash pop")
    assert _git(found.path, "show", "AUTO_MERGE:README.md") == "stashed work"


def _a_link_to_a_file_naming_heads_tree(found, scratch: Path) -> None:
    target = scratch / "heads-tree"
    target.write_text(_git(found.path, "rev-parse", "HEAD^{tree}") + "\n", encoding="utf-8")
    Path(_own_git_folder(found.path), "AUTO_MERGE").symlink_to(target)


def _bytes_git_never_writes(found, _scratch: Path) -> None:
    Path(_own_git_folder(found.path), "AUTO_MERGE").write_bytes(b"\xff\xfe\n")


class _PlainGit:
    """Git with no sandbox, which the worktree fixtures cannot give on Windows."""

    @staticmethod
    def _run_git(args, cwd, **_kwargs):
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )


@pytest.mark.parametrize("planted", ["logs", "logs/refs/kept"])
def test_a_junction_on_the_way_to_the_reflogs_is_never_walked(tmp_path, planted):
    """``is_symlink()`` is False for a Windows junction, so the walk went through one and
    read the reflog-shaped file behind it; a link at ``logs/`` or below it keeps the
    worktree. ``make_dir_link`` plants a junction on Windows and a symlink elsewhere."""
    repo = _init(tmp_path / "repo")
    head = _git(repo, "rev-parse", "HEAD")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "HEAD").write_text(f"{head} {head} a <a@b> 0 +0000\tcheckout\n", encoding="utf-8")
    link = Path(_git(repo, "rev-parse", "--absolute-git-dir"), planted)
    if link.exists():
        shutil.rmtree(link)
    make_dir_link(link, elsewhere)
    assert history.history_commits(_PlainGit(), repo) is None


@pytest.mark.parametrize(
    ("plant", "answer"), [pytest.param("link", False, marks=requires_symlinks), ("file", True)]
)
def test_an_auto_merge_link_is_never_read_on_any_platform(tmp_path, plant, answer):
    """No repository fixture (it skips on Windows), so a link is refused there too.

    The link's target names ``HEAD``'s tree, as the copied file does, so only a link
    left unread answers ``False``.
    """
    tree = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    folder = tmp_path / "own-git-folder"
    folder.mkdir()
    names_heads_tree = tmp_path / "names-heads-tree"
    names_heads_tree.write_text(f"{tree}\n", encoding="utf-8")
    if plant == "link":
        (folder / "AUTO_MERGE").symlink_to(names_heads_tree)
    else:
        shutil.copyfile(names_heads_tree, folder / "AUTO_MERGE")

    class _HeadsTree:
        @staticmethod
        def _run_git(args, cwd, **_kwargs):
            return subprocess.CompletedProcess(args, 0, stdout=f"{tree}\n", stderr="")

    found = history.auto_merge_names_heads_tree(_HeadsTree(), str(tmp_path), str(folder))
    assert found is answer


@pytest.mark.parametrize(
    "plant",
    [
        _a_commit_only_it_names,
        _a_stash_popped_then_discarded,
        pytest.param(_a_link_to_a_file_naming_heads_tree, marks=requires_symlinks),
        _bytes_git_never_writes,
    ],
)
def test_an_auto_merge_naming_anything_but_heads_tree_keeps_the_worktree(
    worker_worktree, tmp_path, plant
):
    found = worker_worktree()
    plant(found, tmp_path)
    assert _git(found.path, "status", "--porcelain") == ""
    assert _verdict(found) == (
        False,
        "its own git folder holds AUTO_MERGE, not known to be safe to remove",
    )
