# SPDX-License-Identifier: Apache-2.0
"""An edition can give each Bot worker its own worktree, set it up, and tidy up after it.

``AgentRuntime.worker_worktree_subpath(repo)`` names where each worker's own
worktree goes, below ``worktrees/<slug>/workers/<worker>/``; ``prepare_worktree``
runs after each ``git worktree add`` the gateway makes and ``release_worktree``
after each ``git worktree remove``. A worker's own worktrees go when its session
is closed or its Bot is deleted, and only the ones that hold nothing a removal
would lose. What a close does while other work runs in the worker's folder is
covered in ``test_crewmate_worktree_close``, the shared per-Bot layout in
``test_crewmate_worktree``.
"""

from __future__ import annotations

import asyncio
import functools
import gc
import logging
import os
import shutil
import stat
import subprocess
from types import SimpleNamespace

import pytest
from crewmate_worktree_helpers import (  # noqa: F401 - fixtures
    _commit_in,
    _git,
    _init,
    _Slot,
    edition_runtime_fixture,
    git_here_fixture,
    repo_fixture,
)
from path_identity import lists_worktree
from test_crewmate_worktree import _scope_env

from kiro_crew import crewmate_worktree as cw
from kiro_crew.platform.defaults import DefaultAgentRuntime
from kiro_crew.testing.links import make_dir_link

#: Ceiling that only turns a hang into a named failure; every wait here is on a signal.
_HANG_SECS = 60.0


class _PerWorker(DefaultAgentRuntime):
    """A build that needs ``<workspace root>/src/<package>``, the root holding a marker file."""

    def __init__(self, subpath=None, fail_prepare: bool = False) -> None:
        self.subpath = subpath
        self.fail_prepare = fail_prepare
        self.prepared: list[tuple[str, str]] = []
        self.released: list[tuple[str, str]] = []

    def worker_worktree_subpath(self, repo: str):
        return self.subpath if self.subpath is not None else ("src", os.path.basename(repo))

    def prepare_worktree(self, repo: str, path: str) -> None:
        if self.fail_prepare:
            raise RuntimeError("no build workspace")
        self.prepared.append((repo, path))
        if cw.WORKERS_DIR in path.split(os.sep):
            root = os.path.dirname(os.path.dirname(path))
            with open(os.path.join(root, "packageInfo"), "w", encoding="utf-8") as fh:
                fh.write("workspace\n")

    def release_worktree(self, repo: str, path: str) -> None:
        self.released.append((repo, path))
        root = os.path.dirname(os.path.dirname(path))
        if cw.WORKERS_DIR in path.split(os.sep) and not os.listdir(os.path.dirname(path)):
            os.remove(os.path.join(root, "packageInfo"))


def test_each_worker_gets_its_own_worktree_and_branch_at_the_editions_layout(
    repo, tmp_path, edition_runtime
):
    runtime = _PerWorker()
    edition_runtime(runtime)
    ws = str(tmp_path / "ws-atlas")
    real = os.path.realpath(repo)

    first = cw.ensure("atlas", ws, os.path.join(repo, "docs"), worker="w1")
    second = cw.ensure("atlas", ws, repo, worker="w2")

    root = os.path.join(os.path.realpath(ws), "worktrees", "atlas", "workers")
    assert first.path == os.path.join(root, "w1", "src", "tasklog")
    assert first.branch == "crew/atlas/w1/tasklog"
    assert first.cwd == os.path.join(first.path, "docs")
    assert second.path == os.path.join(root, "w2", "src", "tasklog")
    assert second.branch == "crew/atlas/w2/tasklog"
    assert _git(first.path, "branch", "--show-current") == "crew/atlas/w1/tasklog"
    assert runtime.prepared == [(real, first.path), (real, second.path)]
    # Reused as the worker left it: no second add, so no second prepare.
    assert cw.ensure("atlas", ws, repo, worker="w1").path == first.path
    assert len(runtime.prepared) == 2
    # A caller that is no worker still gets the Bot's shared worktree.
    shared = cw.ensure("atlas", ws, repo)
    assert shared.path == cw.path_for(ws, "atlas", repo) and shared.branch == "crew/atlas/tasklog"
    # Both layouts map back to the checkout for the repository's AWS profile binding.
    assert cw.source_path(first.cwd) == os.path.join(real, "docs")
    assert cw.source_path(shared.path) == real


def test_the_public_build_keeps_one_shared_worktree_and_hooks_that_do_nothing(repo):
    runtime = DefaultAgentRuntime()
    assert runtime.worker_worktree_subpath(repo) is None
    assert runtime.prepare_worktree(repo, "/x") is None
    assert runtime.release_worktree(repo, "/x") is None


def test_a_workers_turn_moves_into_its_own_worktree(repo, tmp_path, monkeypatch, edition_runtime):
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(scope, "_worker_crewmate", lambda _c, _e: "Atlas")
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _k: None))
    slot = _Slot(project=repo, key="w1", _dirty=False)

    out = asyncio.run(scope.scope_worker_turn(state, slot, config, None, f"edit {repo}/docs"))

    expected = os.path.join(cw.worker_path_for(ws, "atlas", "w1", ("src", "tasklog")), "docs")
    assert out == expected and slot.project == expected
    assert _git(expected, "branch", "--show-current") == "crew/atlas/w1/tasklog"


def test_a_worker_settled_in_its_worktree_starts_later_turns_without_git(
    repo, tmp_path, monkeypatch
):
    """A lookup's answer stands until the folder, the workspace or the message gives a reason to look."""
    from kiro_crew.config import loader
    from kiro_crew.dashboard.handlers import worktree as wt

    other = _init(tmp_path / "shared" / "other")
    ws = str(tmp_path / "ws-atlas")
    scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(scope, "_worker_crewmate", lambda _c, _e: "Atlas")
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.setattr(wt, "_GIT_TIMEOUT", 30)  # a stalled git is named before the test's limit
    ran: list[list[str]] = []
    real_run_git = wt._run_git

    def counting_run_git(args, cwd, **kw):
        ran.append(args)
        return real_run_git(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", counting_run_git)
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _k: None))
    slot = _Slot(project=repo, key="w1", _dirty=False)

    def turn(message: str) -> int:
        ran.clear()
        asyncio.run(scope.scope_worker_turn(state, slot, config, None, message))
        return len(ran)

    home, away = cw.path_for(ws, "atlas", repo), cw.path_for(ws, "atlas", other)
    assert turn("start") and slot.project == home  # moves in
    assert turn("carry on")  # the turn after a move finds it in place
    assert turn("carry on") == 0
    plain = tmp_path / "plain"
    plain.mkdir()
    outside, can_discover = os.path.realpath(plain), cw._git_can_discover
    # Outside every checkout, also where a host keeps the temporary folder inside one.
    monkeypatch.setattr(cw, "_git_can_discover", lambda p: p != outside and can_discover(p))
    # Quoted, so a temporary folder with a space in its path is read whole.
    assert turn(f'read "{plain}/new.txt"') == 0
    assert slot.project == home

    with monkeypatch.context() as patched:  # a picked project: no path of the message is read
        patched.setattr(scope, "_settled_place", lambda *_a: pytest.fail("read the message"))
        slot._project_picked = True
        assert turn(f'read "{plain}/new.txt"') == 0 and slot.project == home
    slot._project_picked = False
    assert turn("carry on") and turn("carry on") == 0

    looked = turn(f'edit "{home}/docs"')  # a path in a checkout: this answer is not kept
    assert looked and slot.project == home
    assert sum("-z" in args for args in ran) == 2  # it lists for the worktree and for its lock
    assert turn("carry on") == looked and turn("carry on") == 0  # keeping one calls no git
    assert turn(f'edit "{repo}/docs"') and slot.project == home
    with monkeypatch.context() as patched:  # git cannot say whether the worktree was prepared
        patched.setattr(wt, "_lock_reason", lambda _repo, _dest, unread=None: unread)
        assert turn("carry on") and turn("carry on") and slot.project == home
        moved = scope.resolve_worker_project(config, "Atlas", repo, "", "w1", repo)
        assert moved.cwd == home and not moved.prepared  # after a close's move too
    assert turn("carry on") and turn("carry on") == 0
    link = tmp_path / "ws-link"
    make_dir_link(link, tmp_path / "ws-atlas")
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: str(link))
    assert turn("carry on") == 0  # the same workspace, reached through a link
    link.unlink()
    (tmp_path / "ws-b").mkdir()
    make_dir_link(link, tmp_path / "ws-b")
    assert turn("carry on")  # the link leads to another workspace
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: ws)
    assert turn("carry on") and turn("carry on") == 0

    assert turn(f'edit "{other}/README.md"') and slot.project == away
    assert turn("carry on") and turn("carry on") == 0
    shutil.rmtree(away)
    assert turn(f'edit "{other}/README.md"')  # made again where it was
    assert slot.project == away and os.path.isfile(os.path.join(away, "README.md"))
    assert turn("carry on") and turn("carry on") == 0
    os.unlink(os.path.join(away, ".git"))
    _init(tmp_path / os.path.relpath(away, tmp_path))  # a repository in the worktree's place
    assert turn("carry on") and slot.project == cw.path_for(ws, "atlas", away)

    nested = tmp_path / os.path.relpath(home, tmp_path) / "docs"
    slot.project = str(nested)
    assert turn("carry on") and turn("carry on") == 0
    shutil.rmtree(nested)
    assert turn("carry on") and turn("carry on")  # its folder is gone: each turn looks
    nested.mkdir()
    assert turn("carry on") and turn("carry on") == 0
    (nested / ".git").mkdir()  # half-made: git steps over it, so no answer is kept
    assert turn("carry on") and turn("carry on") and slot.project == str(nested)
    _init(nested)  # finished in place, in the folder the worker runs in
    assert turn("carry on") and slot.project == cw.path_for(ws, "atlas", str(nested))

    places = getattr(state, scope._SETTLED)
    gone = _Slot(project=home, key="w2", _dirty=False)
    asyncio.run(scope.scope_worker_turn(state, gone, config, None, "carry on"))
    assert list(places) == [gone]
    del gone  # its slot goes, however it left the slot map, and the answer with it
    gc.collect()
    assert not places


@pytest.mark.parametrize(
    "answer", [(), ("..",), ("a/b",), ("a", "b", "c", "d"), "src", ("src", 3), ["x y"]]
)
def test_an_answer_that_is_not_a_layout_keeps_the_shared_worktree(
    repo, tmp_path, edition_runtime, answer, caplog
):
    edition_runtime(_PerWorker(subpath=answer))
    ws = str(tmp_path / "ws-atlas")
    with caplog.at_level(logging.WARNING, logger=cw.logger.name):
        found = cw.ensure("atlas", ws, repo, worker="w1")
    assert found.path == cw.path_for(ws, "atlas", repo)
    assert "is not a layout" in caplog.text


def test_an_edition_that_cannot_answer_keeps_the_shared_worktree(repo, tmp_path, edition_runtime):
    class _Raises(DefaultAgentRuntime):
        def worker_worktree_subpath(self, repo: str):
            raise RuntimeError("boom")

    class _Older:  # written before these methods existed
        def works_in_place(self, repo: str) -> bool:
            return False

    for slug, runtime in (("atlas", _Raises()), ("briar", _Older())):
        edition_runtime(runtime)
        ws = str(tmp_path / f"ws-{slug}")
        assert cw.ensure(slug, ws, repo, worker="w1").path == cw.path_for(ws, slug, repo)


def test_a_failed_prepare_undoes_the_add_and_a_later_turn_tries_again(
    repo, tmp_path, edition_runtime
):
    runtime = _PerWorker(fail_prepare=True)
    edition_runtime(runtime)
    ws = str(tmp_path / "ws-atlas")
    dest = cw.worker_path_for(ws, "atlas", "w1", ("src", "tasklog"))

    with pytest.raises(cw.WorktreeRefused, match="could not prepare"):
        cw.ensure("atlas", ws, repo, worker="w1")
    assert not os.path.exists(dest)
    assert _git(repo, "branch", "--list", "crew/*") == ""
    assert not lists_worktree(_git(repo, "worktree", "list", "--porcelain"), dest)

    runtime.fail_prepare = False
    assert cw.ensure("atlas", ws, repo, worker="w1").path == dest
    assert runtime.prepared == [(os.path.realpath(repo), dest)]


def test_a_workers_close_removes_only_its_own_clean_worktrees(repo, tmp_path, edition_runtime):
    runtime = _PerWorker()
    edition_runtime(runtime)
    ws = str(tmp_path / "ws-atlas")
    other = _init(tmp_path / "shared" / "other")
    clean = cw.ensure("atlas", ws, repo, worker="w1")
    dirty = cw.ensure("atlas", ws, other, worker="w1")
    with open(os.path.join(dirty.path, "README.md"), "a", encoding="utf-8") as fh:
        fh.write("unsaved\n")
    sibling = cw.ensure("atlas", ws, repo, worker="w2")
    shared = cw.ensure("atlas", ws, repo)

    removed, kept = cw.remove_worker_worktrees(ws, "atlas", "w1")

    assert removed == [clean.path] and kept == [dirty.path]
    assert runtime.released == [(os.path.realpath(repo), clean.path)]
    assert not os.path.exists(clean.path)
    # The worker's folder stays only for the dirty worktree it still holds.
    assert os.path.exists(os.path.join(dirty.path, "README.md"))
    for path in (sibling.path, shared.path):
        assert os.path.isdir(path)
    assert _git(repo, "branch", "--list", "crew/atlas/w1/tasklog")  # branches stay

    os.remove(os.path.join(dirty.path, "README.md"))
    _git(dirty.path, "checkout", "--", "README.md")
    assert cw.remove_worker_worktrees(ws, "atlas", "w1") == ([dirty.path], [])
    assert not os.path.exists(os.path.dirname(os.path.dirname(dirty.path)))
    assert cw.remove_worker_worktrees(ws, "atlas", "nobody") == ([], [])


def _remove_workers_worktrees(ws: str, bot_deletion: bool) -> tuple[list[str], list[str]]:
    """Worker ``w1``'s worktrees removed by its close, or by deleting the Bot with no worker open."""
    if bot_deletion:
        return cw.remove_crewmate_worktrees(ws, "atlas", ())
    return cw.remove_worker_worktrees(ws, "atlas", "w1")


@pytest.mark.parametrize("bot_deletion", [False, True])
def test_removal_keeps_a_detached_worktree_whose_commit_is_on_no_branch(
    repo, tmp_path, edition_runtime, bot_deletion
):
    """``worktree remove`` drops the worktree's HEAD reflog, the commit's last reference."""
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    _git(found.path, "checkout", "-q", "--detach")
    _commit_in(found.path, "orphan.txt", "a commit on no branch")
    orphan = _git(found.path, "rev-parse", "HEAD")
    assert _git(repo, "branch", "--contains", orphan) == ""
    assert _remove_workers_worktrees(ws, bot_deletion) == ([], [found.path])
    assert _git(found.path, "rev-parse", "HEAD") == orphan


@pytest.mark.parametrize("worker", ["", "w1"])
def test_bot_deletion_removes_a_clean_worktree_on_any_branch(
    repo, tmp_path, edition_runtime, worker
):
    """The Bot is gone, so no later worktree depends on the branch; the branch stays."""
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker=worker)
    _git(found.path, "switch", "-q", "-c", "someone-elses")
    assert cw.remove_crewmate_worktrees(ws, "atlas", ()) == ([found.path], [])
    assert _git(repo, "branch", "--list", "someone-elses")


def test_removal_keeps_a_locked_worktree(repo, tmp_path, edition_runtime):
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    _git(repo, "worktree", "lock", found.path)
    assert cw.remove_worker_worktrees(ws, "atlas", "w1") == ([], [found.path])
    _git(repo, "worktree", "unlock", found.path)
    assert cw.remove_worker_worktrees(ws, "atlas", "w1") == ([found.path], [])


@pytest.mark.parametrize("failure", ["exit", "timeout"])
@pytest.mark.parametrize("command", ["worktree", "status", "ls-files"])
def test_removal_keeps_a_worktree_when_a_git_read_fails(
    repo, tmp_path, monkeypatch, edition_runtime, command, failure
):
    """A check git could not answer proves nothing, so the clean worktree stays."""
    from kiro_crew.dashboard.handlers import worktree as wt

    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    real_run_git = wt._run_git
    hits: list[str] = []

    def failing(args, cwd, **kw):
        if command in args and ("list" in args or command != "worktree"):
            hits.append(command)
            if failure == "timeout":
                raise subprocess.TimeoutExpired(["git", *args], 1)
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: broken")
        return real_run_git(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", failing)
    assert cw.remove_worker_worktrees(ws, "atlas", "w1") == ([], [found.path])
    assert hits  # the failing read was the one asked
    assert os.path.exists(os.path.join(found.path, "README.md"))
    monkeypatch.setattr(wt, "_run_git", real_run_git)
    assert cw.remove_worker_worktrees(ws, "atlas", "w1") == ([found.path], [])


@pytest.mark.parametrize("bot_deletion", [False, True])
def test_removal_keeps_a_tracked_edit_core_ignore_stat_hides(
    repo, tmp_path, edition_runtime, bot_deletion
):
    """``core.ignoreStat=true`` hides the edit from ``worktree remove``'s own check too."""
    edition_runtime(_PerWorker())
    _git(repo, "config", "core.ignoreStat", "true")
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    tracked = os.path.join(found.path, "docs", "a.md")
    with open(tracked, "w", encoding="utf-8") as fh:
        fh.write("unsaved work\n")
    assert _git(found.path, "status", "--porcelain") == ""  # the config hides the edit
    assert _remove_workers_worktrees(ws, bot_deletion) == ([], [found.path])
    with open(tracked, encoding="utf-8") as fh:
        assert fh.read() == "unsaved work\n"


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps no executable bit")
@pytest.mark.parametrize("bot_deletion", [False, True])
def test_removal_keeps_an_executable_bit_core_file_mode_hides(
    repo, tmp_path, edition_runtime, bot_deletion
):
    """``core.fileMode=false`` hides a chmod from ``worktree remove``'s own check too."""
    edition_runtime(_PerWorker())
    _git(repo, "config", "core.fileMode", "false")
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    tracked = os.path.join(found.path, "docs", "a.md")
    os.chmod(tracked, os.stat(tracked).st_mode | stat.S_IXUSR)
    assert _git(found.path, "status", "--porcelain") == ""  # the config hides the chmod
    assert _remove_workers_worktrees(ws, bot_deletion) == ([], [found.path])
    assert os.stat(tracked).st_mode & stat.S_IXUSR


@pytest.mark.parametrize("bot_deletion", [False, True])
def test_removal_keeps_an_untracked_file_a_status_config_hides(
    repo, tmp_path, edition_runtime, bot_deletion
):
    """``status.showUntrackedFiles=no`` hides the file from ``worktree remove``'s own check too."""
    edition_runtime(_PerWorker())
    _git(repo, "config", "status.showUntrackedFiles", "no")
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    draft = os.path.join(found.path, "docs", "draft.md")
    with open(draft, "w", encoding="utf-8") as fh:
        fh.write("unsaved work\n")
    assert _git(found.path, "status", "--porcelain") == ""  # the config hides the file
    assert _remove_workers_worktrees(ws, bot_deletion) == ([], [found.path])
    with open(draft, encoding="utf-8") as fh:
        assert fh.read() == "unsaved work\n"


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
@pytest.mark.parametrize("bot_deletion", [False, True])
def test_removal_keeps_a_worktree_holding_an_edit_hidden_by_an_index_flag(
    repo, tmp_path, edition_runtime, flag, bot_deletion
):
    """``git status`` and ``worktree remove`` both skip a flagged file's edit."""
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    tracked = os.path.join(found.path, "docs", "a.md")
    _git(found.path, "update-index", flag, "docs/a.md")
    with open(tracked, "w", encoding="utf-8") as fh:
        fh.write("unsaved work\n")
    assert _git(found.path, "status", "--porcelain") == ""  # the flag hides the edit
    assert _remove_workers_worktrees(ws, bot_deletion) == ([], [found.path])
    with open(tracked, encoding="utf-8") as fh:
        assert fh.read() == "unsaved work\n"


def test_a_failed_prepare_leaves_no_checkout_where_a_tree_walk_cannot_pin(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """Windows: the folder holds a checkout, so git removes it before the folder rollback."""
    from kiro_crew import pinned_fs

    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    runtime = _PerWorker(fail_prepare=True)
    edition_runtime(runtime)
    ws = str(tmp_path / "ws-atlas")
    dest = cw.worker_path_for(ws, "atlas", "w1", ("src", "tasklog"))

    with pytest.raises(cw.WorktreeRefused, match="could not prepare"):
        cw.ensure("atlas", ws, repo, worker="w1")
    assert not os.path.exists(dest)
    assert _git(repo, "branch", "--list", "crew/*") == ""
    assert not lists_worktree(_git(repo, "worktree", "list", "--porcelain"), dest)

    runtime.fail_prepare = False
    assert cw.ensure("atlas", ws, repo, worker="w1").path == dest
    assert runtime.prepared == [(os.path.realpath(repo), dest)]


class _HalfPrepared(_PerWorker):
    """A prepare that sets up the build workspace beside the worktree, then fails."""

    def prepare_worktree(self, repo: str, path: str) -> None:
        super().prepare_worktree(repo, path)
        raise RuntimeError("the build workspace is half set up")


@pytest.mark.parametrize("remover", ["git", "folder rollback"])
def test_a_failed_prepare_releases_what_it_set_up_once_the_worktree_is_gone(
    repo, tmp_path, monkeypatch, edition_runtime, remover
):
    """Git removes the half-prepared worktree, or the folder rollback does when git cannot.

    Either way the folder is gone, so ``release_worktree`` runs as after any removal
    and the state the failed prepare left outside the folder goes too.
    """
    from kiro_crew.dashboard.handlers import worktree as wt

    if remover == "folder rollback":
        real_run_git = wt._run_git

        def no_forced_removal(args, cwd, **kw):
            if args[:3] == ["worktree", "remove", "--force"]:
                return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: refused")
            return real_run_git(args, cwd, **kw)

        monkeypatch.setattr(wt, "_run_git", no_forced_removal)
    runtime = _HalfPrepared()
    edition_runtime(runtime)
    ws = str(tmp_path / "ws-atlas")
    dest = cw.worker_path_for(ws, "atlas", "w1", ("src", "tasklog"))
    marker = os.path.join(os.path.dirname(os.path.dirname(dest)), "packageInfo")

    with pytest.raises(cw.WorktreeRefused, match="could not prepare"):
        cw.ensure("atlas", ws, repo, worker="w1")

    assert not os.path.exists(dest)
    assert runtime.released == [(os.path.realpath(repo), dest)]
    assert not os.path.exists(marker)


def test_a_workers_close_keeps_a_worktree_it_moved_to_another_branch(
    repo, tmp_path, edition_runtime
):
    """A worktree made again starts on the worker's own branch, so this one is kept."""
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    own = cw.ensure("atlas", ws, repo, worker="w1")
    _git(own.path, "switch", "-q", "-c", "crew/atlas/w1/feature")
    _commit_in(own.path, "feature.txt", "feature work")

    removed, kept = cw.remove_worker_worktrees(ws, "atlas", "w1")

    assert removed == [] and kept == [own.path]
    assert os.path.exists(os.path.join(own.path, "feature.txt"))
    # Back on its own branch, the same worktree is removed as usual.
    _git(own.path, "switch", "-q", own.branch)
    assert cw.remove_worker_worktrees(ws, "atlas", "w1")[0] == [own.path]


def test_removing_the_bot_removes_its_workers_worktrees_too(repo, tmp_path, edition_runtime):
    runtime = _PerWorker()
    edition_runtime(runtime)
    ws = str(tmp_path / "ws-atlas")
    own = cw.ensure("atlas", ws, repo, worker="w1")
    shared = cw.ensure("atlas", ws, repo)

    removed, kept = cw.remove_crewmate_worktrees(ws, "atlas", ())

    assert sorted(removed) == sorted([own.path, shared.path]) and kept == []
    assert not os.path.exists(os.path.join(os.path.realpath(ws), "worktrees", "atlas"))
    assert len(runtime.released) == 2


@pytest.mark.parametrize("live", [("w1", "a stranger"), None], ids=["w1-open", "no-slot-map"])
def test_removing_the_bot_keeps_the_worktrees_a_worker_may_still_run_in(
    repo, tmp_path, edition_runtime, live
):
    """A clean worktree is no proof that nothing runs in it: an open worker keeps its own.

    With no slot map to ask (the CLI), no worker's own worktree is removed. The
    Bot's shared worktree and a worker whose session is closed go as before.
    """
    runtime = _PerWorker()
    edition_runtime(runtime)
    ws = str(tmp_path / "ws-atlas")
    open_one = cw.ensure("atlas", ws, repo, worker="w1")
    closed_one = cw.ensure("atlas", ws, repo, worker="w2")
    shared = cw.ensure("atlas", ws, repo)

    removed, kept = cw.remove_crewmate_worktrees(ws, "atlas", live)

    gone = [shared.path] if live is None else [closed_one.path, shared.path]
    assert sorted(removed) == sorted(gone)
    assert sorted(kept) == sorted({open_one.path, closed_one.path} - set(gone))
    assert os.path.exists(os.path.join(open_one.path, "README.md"))
    assert sorted(path for _repo, path in runtime.released) == sorted(gone)


@pytest.mark.asyncio
async def test_deleting_a_bot_names_the_open_workers_and_the_cli_names_none(monkeypatch):
    """The gateway's teardown reads its slot map just before the removal; the CLI has none."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers import agents as agents_mod

    named: list[object] = []
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda _slug: False)
    monkeypatch.setattr(
        cw,
        "remove_for_member",
        lambda _name, _cfg, live, keep_shared=(): named.append(live) or ([], []),
    )
    state = SimpleNamespace(_slots={"w1": object()}, _worker_starts={"w3": set()})

    leftovers = agents_mod._remove_member_leftovers
    await leftovers("Atlas", KiroCrewConfig(), "", None, "dashboard", state=state)
    await leftovers("Atlas", KiroCrewConfig(), "", None, "cli")

    assert named == [frozenset({"w1", "w3"}), None]


def test_worker_folders_never_follow_a_link(repo, tmp_path, edition_runtime):
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    own = cw.ensure("atlas", ws, repo, worker="w1")
    outside = _init(tmp_path / "outside" / "victim")
    os.symlink(os.path.dirname(outside), os.path.join(os.path.dirname(own.path), "link"))

    removed, kept = cw.remove_worker_worktrees(ws, "atlas", "w1")

    assert removed == [own.path] and kept == []
    assert os.path.isdir(os.path.join(outside, ".git"))


def test_a_path_at_another_layout_is_not_mapped_to_the_checkout(repo, tmp_path, edition_runtime):
    runtime = _PerWorker()
    edition_runtime(runtime)
    ws = str(tmp_path / "ws-atlas")
    own = cw.ensure("atlas", ws, repo, worker="w1")
    runtime.subpath = ("pkg", "tasklog")  # the layout the edition gives now
    assert cw.source_path(own.path) == own.path


# A worker's worktree cleanup uses facts recorded at create time (its folder, slug,
# workspace and branch prefix), never by resolving its Bot name through the current
# config. When the Bot has left the config, those facts still remove an unneeded
# worktree while preserving one that contains the worker's saved project. The scope's
# close path is covered in test_crewmate_worktree_close; these pin the recorded-facts
# keying.


class _MetaLog:
    """A conversation-log stand-in: metadata keyed by transcript key, as the real log keeps it.

    Carries the unconditional ``update_metadata`` the recorded-facts writer uses and
    the guarded ``update_metadata_if`` the project move uses, each kept per key.
    """

    def __init__(self) -> None:
        self.meta: dict[str, dict] = {}

    def update_metadata(self, key, fields) -> None:
        self.meta.setdefault(key, {}).update(fields)

    def update_metadata_if(self, key, fields, guard, *, require_existing=False) -> bool:
        if require_existing and key not in self.meta:
            return False  # the real log refuses a deleted transcript rather than recreate it
        current = self.meta.setdefault(key, {})
        if not guard(dict(current)):
            return False
        current.update(fields)
        return True

    def get_metadata(self, key) -> dict:
        return dict(self.meta.get(key, {}))


def _close_reads(monkeypatch, config, name: str) -> None:
    """Patch what ``_release_worker`` reads: the loaded config, the execution record, the Bot name.

    *name* is what the member id resolves to in the current config: ``""`` stands for
    a Bot that has left it (a crew delete, or a reload that dropped the row).
    """
    from kiro_crew import execution_context
    from kiro_crew.config import loader
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: config))
    monkeypatch.setattr(execution_context, "read_session_execution", lambda _k, **_kw: None)
    monkeypatch.setattr(scope, "_worker_crewmate", lambda _c, _e: name)


def test_a_worker_turn_records_its_worktree_facts(repo, tmp_path, monkeypatch, edition_runtime):
    """A worker's turn records the create-time facts its close keys removal on (lifecycle row 1)."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    _scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(scope, "_worker_crewmate", lambda _c, _e: "Atlas")
    log = _MetaLog()
    state = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda _k: None), conversation_log=log
    )
    slot = _Slot(project=repo, key="w1", _dirty=False)

    asyncio.run(scope.scope_worker_turn(state, slot, config, None, f"edit {repo}/docs"))

    assert scope._recorded_worktree(log, scope._history_key(slot)) == {
        "slug": "atlas",
        "workspace": ws,
        "folder": cw.worker_folder_for("Atlas", config, "w1"),
        "prefix": cw.BRANCH_PREFIX,
    }


def _worker_in_its_worktree(repo, tmp_path, monkeypatch):
    """A worker of Atlas whose turn moved it into its own worktree; ``(log, slot, worktree, config)``.

    The session's saved project is the worktree folder the turn moved the slot to.
    """
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    ws = str(tmp_path / "ws-atlas")
    _scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(scope, "_worker_crewmate", lambda _c, _e: "Atlas")
    log = _MetaLog()
    state = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda _k: None), conversation_log=log
    )
    slot = _Slot(project=repo, key="w1", _dirty=False)
    asyncio.run(scope.scope_worker_turn(state, slot, config, None, f"edit {repo}/docs"))
    worktree = cw.worker_path_for(ws, "atlas", "w1", ("src", "tasklog"))
    assert os.path.isdir(worktree) and slot.project != repo
    log.update_metadata(scope._history_key(slot), {"project": slot.project})
    return log, slot, worktree, config


def test_a_worker_closing_after_its_bot_vanished_moves_its_project_and_removes_the_worktree(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """A deleted Bot's worker close moves the saved project to the checkout, then removes."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    log, slot, worktree, config = _worker_in_its_worktree(repo, tmp_path, monkeypatch)
    saved = slot.project
    checkout = cw.source_path(saved)
    history_key = scope._history_key(slot)
    _close_reads(monkeypatch, config, name="")

    result = scope._release_worker(log, "w1", "dashboard:w1", history_key, saved)

    assert result == (saved, checkout)
    meta = log.get_metadata(history_key)
    assert meta["project"] == checkout and os.path.isdir(checkout)
    assert meta[scope._MOVED_FROM_REPO] == os.path.realpath(repo)
    assert not os.path.exists(worktree)


def test_a_worker_closing_after_its_bot_vanished_keeps_a_worktree_holding_work(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """A deleted Bot's dirty worker worktree stays, and the saved project still names it."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    log, slot, worktree, config = _worker_in_its_worktree(repo, tmp_path, monkeypatch)
    saved = slot.project
    edited = os.path.join(saved, "a.md")  # an uncommitted edit the removal would lose
    with open(edited, "a", encoding="utf-8") as fh:
        fh.write("work the worker has not committed\n")
    history_key = scope._history_key(slot)
    _close_reads(monkeypatch, config, name="")

    result = scope._release_worker(log, "w1", "dashboard:w1", history_key, saved)

    assert result == (cw.source_path(saved), saved)  # handed back to a reopened slot
    meta = log.get_metadata(history_key)
    assert meta["project"] == saved and not meta.get(scope._MOVED_FROM_REPO)
    assert os.path.isdir(worktree)
    assert "not committed" in open(edited, encoding="utf-8").read()


def test_recorded_facts_survive_a_reload_and_remove_an_unneeded_worktree(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """A vanished Bot's recorded worktree is removed when the saved project is elsewhere."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    _scope, config = _scope_env(monkeypatch, ws)
    worktree = cw.ensure("atlas", ws, repo, worker="w1").path
    log = _MetaLog()
    scope._record_worktree_facts(log, "dashboard:w1", config, "Atlas", "w1")
    recorded = scope._recorded_worktree(log, "dashboard:w1")
    assert recorded is not None

    reloaded = SimpleNamespace(
        agents={}, agent=SimpleNamespace(member_branch_prefix=cw.BRANCH_PREFIX)
    )
    _close_reads(monkeypatch, reloaded, name="")

    assert scope._recorded_worktree(log, "dashboard:w1") == recorded
    assert os.path.isdir(worktree)
    assert scope._release_worker(log, "w1", "dashboard:w1", "dashboard:w1", repo) is None
    assert not os.path.exists(worktree)


def test_closing_one_worker_keeps_a_second_workers_worktree(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """Folders are per-worker; closing one removes only its own worktree (lifecycle row 10)."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    _scope, config = _scope_env(monkeypatch, ws)
    first = cw.ensure("atlas", ws, repo, worker="w1").path
    second = cw.ensure("atlas", ws, repo, worker="w2").path
    log = _MetaLog()
    scope._record_worktree_facts(log, "dashboard:w1", config, "Atlas", "w1")
    scope._record_worktree_facts(log, "dashboard:w2", config, "Atlas", "w2")
    _close_reads(monkeypatch, config, name="")

    assert scope._release_worker(log, "w1", "dashboard:w1", "dashboard:w1", repo) is None

    assert not os.path.exists(first)
    assert os.path.isdir(second)  # the second worker's worktree is untouched


def test_a_recorded_close_never_asks_the_name_to_config_resolver(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """With facts recorded, the close removes through them and never reaches ``remove_for_worker``.

    That resolver keys on name->config->slug, which needs the Bot in the config; the
    recorded path removes the worktree without it, so it must not fall through to it.
    """
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    _scope, config = _scope_env(monkeypatch, ws)
    worktree = cw.ensure("atlas", ws, repo, worker="w1").path
    log = _MetaLog()
    scope._record_worktree_facts(log, "dashboard:w1", config, "Atlas", "w1")
    _close_reads(monkeypatch, config, name="Atlas")  # the Bot is still present
    config_path: list = []
    monkeypatch.setattr(cw, "remove_for_worker", lambda *a: config_path.append(a) or ([], []))

    assert scope._release_worker(log, "w1", "dashboard:w1", "dashboard:w1", "") is None

    assert config_path == []  # the name->config resolver is never asked
    assert not os.path.exists(worktree)  # removed through the recorded facts


def test_a_rebound_bots_worker_close_removes_the_recorded_worktree(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """A Bot moved to another workspace still has its old worktree removed (lifecycle row 9).

    The worker ran in workspace A; the owner rebinds the Bot to B, then the worker
    closes with the Bot still in the config. Both the own-folder check and the
    removal key on the recorded A folder, not the empty B folder the reloaded config
    now maps the worker to, so the A worktree is removed and the saved project is
    moved to the checkout rather than stranded.
    """
    from kiro_crew.config import loader
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws_a = str(tmp_path / "ws-a")
    ws_b = str(tmp_path / "ws-b")
    _scope, config = _scope_env(monkeypatch, ws_a)
    current_ws = [ws_a]
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: current_ws[0])
    own_tree = cw.ensure("atlas", ws_a, os.path.join(repo, "docs"), worker="w1")
    log = _MetaLog()
    log.update_metadata("dashboard:w1", {"project": own_tree.cwd})
    scope._record_worktree_facts(log, "dashboard:w1", config, "Atlas", "w1")

    current_ws[0] = ws_b  # the owner rebinds Atlas to another workspace
    _close_reads(monkeypatch, config, name="Atlas")  # the Bot is still in the config

    assert scope._worker_has_own_folder("w1", "dashboard:w1", log, "dashboard:w1")
    result = scope._release_worker(log, "w1", "dashboard:w1", "dashboard:w1", own_tree.cwd)
    assert result is not None  # the saved project was moved to the checkout from the A folder
    assert not os.path.exists(own_tree.path)  # the recorded-workspace worktree is removed


def test_a_rebind_resume_keeps_the_worktree_so_discovery_finds_the_repo(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """A resume after a rebind keeps the worker's worktree, so discovery still finds its
    repo from the saved path (lifecycle row 13).

    The worker runs in workspace A, the Bot is rebound to B, and the worker resumes
    without naming a repository path. Creating the B worktree is refused because the
    worker's branch is checked out in A, so the worker stays in A. Its worktree and
    saved path survive the turn, so repository discovery finds the repo rather than
    dropping the session to the default directory, and the recorded facts stay on A.
    """
    from kiro_crew.config import loader
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws_a = str(tmp_path / "ws-a")
    ws_b = str(tmp_path / "ws-b")
    _scope, config = _scope_env(monkeypatch, ws_a)
    current_ws = [ws_a]
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: current_ws[0])
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: config))
    monkeypatch.setattr(scope, "_worker_crewmate", lambda _c, _e: "Atlas")
    log = _MetaLog()
    slot = _Slot(key="w1", project=repo, _dirty=False)
    state = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda _k: None),
        conversation_log=log,
        _slots={"w1": slot},
        _worker_starts={},
    )

    out_a = asyncio.run(scope.scope_worker_turn(state, slot, config, None, f"edit {repo}/docs"))
    worktree_a = cw.worker_path_for(ws_a, "atlas", "w1", ("src", "tasklog"))
    folder_a = cw.worker_folder_for("Atlas", config, "w1")  # current_ws still ws-a
    assert out_a == slot.project and os.path.isdir(worktree_a)
    assert scope._recorded_worktree(log, scope._history_key(slot))["folder"] == folder_a

    current_ws[0] = ws_b  # the owner rebinds Atlas, then the worker resumes
    asyncio.run(scope.scope_worker_turn(state, slot, config, None, "carry on"))

    assert os.path.isdir(worktree_a)  # the A worktree is not deleted under the resume
    assert cw.repo_root(slot.project) is not None  # the saved path still names the repo
    # No move happened (B refused), so the facts stay on A, not overwritten to B.
    assert scope._recorded_worktree(log, scope._history_key(slot))["folder"] == folder_a


def test_a_rebind_close_that_keeps_a_dirty_worktree_resumes_in_it_not_the_checkout(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """A dirty worktree kept across a rebind close resumes in it, not the person's checkout.

    The worker runs in workspace A and holds work its branch alone has, the owner
    rebinds the Bot to B, then the worker is closed and resumed. The close keeps the
    dirty A worktree, so the resume must land back in it. Moving the saved project to
    the checkout before keeping the worktree strands the rebind resume in the person's
    checkout, because the worker's branch cannot be rebuilt in B, losing its work (the
    dirty variant of lifecycle row 13).
    """
    from kiro_crew.config import loader
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws_a = str(tmp_path / "ws-a")
    ws_b = str(tmp_path / "ws-b")
    _scope, config = _scope_env(monkeypatch, ws_a)
    current_ws = [ws_a]
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: current_ws[0])
    _close_reads(monkeypatch, config, name="Atlas")  # the Bot stays in the config
    log = _MetaLog()
    slot = _Slot(key="w1", project=repo, _dirty=False)
    state = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda _k: None),
        conversation_log=log,
        _slots={"w1": slot},
        _worker_starts={},
    )

    moved_in = asyncio.run(scope.scope_worker_turn(state, slot, config, None, f"edit {repo}/docs"))
    worktree_a = cw.worker_path_for(ws_a, "atlas", "w1", ("src", "tasklog"))
    assert moved_in == slot.project and os.path.isdir(worktree_a)
    edited = os.path.join(moved_in, "a.md")  # an uncommitted edit the removal would lose
    with open(edited, "a", encoding="utf-8") as fh:
        fh.write("work the worker has not committed\n")
    hk = scope._history_key(slot)
    log.update_metadata(hk, {"project": slot.project})  # the session's saved project

    current_ws[0] = ws_b  # the owner rebinds Atlas, then the worker is closed
    move = scope._release_worker(log, "w1", hk, hk, slot.project)
    assert os.path.isdir(worktree_a)  # the dirty A worktree is kept
    assert move is not None and move[1] == moved_in  # handed back to a reopened slot

    slot.project = log.get_metadata(hk)["project"]  # the slot reopens on the saved project
    asyncio.run(scope.scope_worker_turn(state, slot, config, None, "carry on"))

    assert slot.project == moved_in  # back in its own worktree, not the person's checkout
    assert "not committed" in open(edited, encoding="utf-8").read()  # its edit is reachable


def test_a_resume_during_a_rebind_close_that_keeps_a_dirty_worktree_is_handed_back_to_it(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """A slot reopened while the close had the checkout path saved goes back to the worktree.

    The close writes the checkout path before it removes, then keeps the dirty
    worktree and restores the saved project. A resume that read the checkout path
    in between already holds it, so the cleanup's handover must move that slot too.
    """
    from kiro_crew.config import loader
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws_a = str(tmp_path / "ws-a")
    _scope, config = _scope_env(monkeypatch, ws_a)
    current_ws = [ws_a]
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: current_ws[0])
    _close_reads(monkeypatch, config, name="Atlas")
    log = _MetaLog()
    slot = _Slot(key="w1", project=repo, _dirty=False)
    state = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda _k: None),
        conversation_log=log,
        _slots={"w1": slot},
        _worker_starts={},
    )
    moved_in = asyncio.run(scope.scope_worker_turn(state, slot, config, None, f"edit {repo}/docs"))
    with open(os.path.join(moved_in, "a.md"), "a", encoding="utf-8") as fh:
        fh.write("work the worker has not committed\n")
    hk = scope._history_key(slot)
    log.update_metadata(hk, {"project": slot.project})
    del state._slots["w1"]  # closed

    reopened = SimpleNamespace(key="w1", project="", _dirty=False)
    find_kept = scope._kept_worktree_holding

    def resume_reads_the_checkout(saved: str, own: str | None) -> str | None:
        reopened.project = log.get_metadata(hk)["project"]  # hydration copies the checkout path
        state._slots["w1"] = reopened
        return find_kept(saved, own)

    monkeypatch.setattr(scope, "_kept_worktree_holding", resume_reads_the_checkout)
    current_ws[0] = str(tmp_path / "ws-b")  # the owner rebinds Atlas
    release = functools.partial(scope._release_worker, log, "w1", hk, hk, moved_in)

    async def close() -> None:
        place = scope._join_queue(state, "w1")
        await scope._clean_up(state, "w1", place, lambda: True, release)

    asyncio.run(close())

    assert reopened.project == moved_in  # in its worktree, not the person's checkout
    assert log.get_metadata(hk)["project"] == moved_in


def test_a_rebind_close_that_keeps_a_worktree_missing_its_project_folder_resumes_in_it(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """The worker deleted its project folder inside the worktree; the kept worktree still holds it.

    The deletion is the work the removal would lose, so the close keeps the worktree,
    and the saved project goes back to that worktree's root rather than staying on
    the person's checkout, where the rebind resume could not rebuild the branch.
    """
    from kiro_crew.config import loader
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws_a = str(tmp_path / "ws-a")
    ws_b = str(tmp_path / "ws-b")
    _scope, config = _scope_env(monkeypatch, ws_a)
    current_ws = [ws_a]
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: current_ws[0])
    _close_reads(monkeypatch, config, name="Atlas")
    log = _MetaLog()
    slot = _Slot(key="w1", project=repo, _dirty=False)
    state = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda _k: None),
        conversation_log=log,
        _slots={"w1": slot},
        _worker_starts={},
    )

    moved_in = asyncio.run(scope.scope_worker_turn(state, slot, config, None, f"edit {repo}/docs"))
    worktree_a = cw.worker_path_for(ws_a, "atlas", "w1", ("src", "tasklog"))
    assert moved_in == os.path.join(worktree_a, "docs")
    hk = scope._history_key(slot)
    log.update_metadata(hk, {"project": slot.project})
    shutil.rmtree(moved_in)  # the worker deletes its project folder: uncommitted work

    current_ws[0] = ws_b
    move = scope._release_worker(log, "w1", hk, hk, slot.project)
    assert os.path.isdir(worktree_a)  # kept: the deletion is work the removal would lose
    assert move is not None and move[1] == worktree_a

    assert log.get_metadata(hk)["project"] == worktree_a  # not the person's checkout
    assert not log.get_metadata(hk)[scope._MOVED_FROM_REPO]


def test_bot_deletion_keeps_the_worktree_of_a_worker_whose_close_cleanup_is_queued():
    """A close's cleanup holds its place on the worker's key before it hands the project over."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    async def queued() -> frozenset[str]:
        state = SimpleNamespace(_slots={}, _worker_starts={})
        place = scope._join_queue(state, "w1")  # reserved at the close, slot already gone
        try:
            return scope.live_worker_keys(state)
        finally:
            scope._give_up_place(state, "w1", place)

    assert asyncio.run(queued()) == frozenset({"w1"})


@pytest.mark.skipif(os.name == "nt", reason="needs a symlink an unprivileged user can make")
def test_the_removal_walk_unlinks_a_link_and_never_walks_into_one(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """A link in the worker folder is unlinked, its target untouched; a file there stays.

    So is a folder swapped for a link after the walk saw it as a folder and before it
    descends into it: the walk checks again at the descent and never lists the
    link's target, so an empty folder there is not removed.
    """
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    own = cw.ensure("atlas", ws, repo, worker="w1")
    base = os.path.dirname(os.path.dirname(own.path))
    outside = tmp_path / "outside"
    (outside / "empty").mkdir(parents=True)
    link, swap, note = (os.path.join(base, n) for n in ("link", "swap", "note.txt"))
    os.symlink(str(outside), link)
    os.mkdir(swap)
    with open(note, "w", encoding="utf-8") as fh:
        fh.write("someone's notes\n")
    check, swapped = cw.is_link_or_junction, []

    def swap_after_check(path) -> bool:
        answer = check(path)
        if os.fspath(path) == swap and not swapped:
            swapped.append(path)
            os.rmdir(swap)
            os.symlink(str(outside), swap)
        return answer

    monkeypatch.setattr(cw, "is_link_or_junction", swap_after_check)

    removed, kept = cw.remove_worker_worktrees(ws, "atlas", "w1")

    assert swapped and removed == [own.path] and kept == []
    assert os.path.isdir(outside / "empty")  # neither link's target was walked
    assert not os.path.lexists(link) and not os.path.lexists(swap)
    assert os.path.isfile(note)


@pytest.mark.parametrize("where", ["the worker folder", "a nested layout folder"])
def test_worker_removal_refuses_a_junction_not_only_a_symlink(
    repo, tmp_path, monkeypatch, edition_runtime, where
):
    """The removal walk rejects a Windows junction, which os.path.islink misses (lifecycle row 12).

    os.path.islink returns False for a directory junction, so the removal walk consults
    is_link_or_junction at every traversed component. A real folder is flagged as a
    junction here (POSIX cannot make one); the removal must keep the worktree rather
    than traverse the swapped-in folder and reach outside the worker-owned tree.
    """
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    own = cw.ensure("atlas", ws, repo, worker="w1")
    flagged = (
        os.path.dirname(os.path.dirname(own.path))  # the worker folder (the entry check)
        if where == "the worker folder"
        else os.path.dirname(own.path)  # a nested layout folder (the recursive walk)
    )
    real = os.path.realpath(flagged)
    monkeypatch.setattr(
        cw, "is_link_or_junction", lambda p: os.path.realpath(p) == real, raising=False
    )

    removed, kept = cw.remove_worker_worktrees(ws, "atlas", "w1")

    assert removed == []  # the junction was not traversed
    assert os.path.isdir(own.path)  # the worktree beyond it is kept


# ── a worktree whose prepare did not finish is never handed to a worker ──


def _place(ws: str, repo: str, worker: str) -> str:
    """Where ``ensure`` puts *worker*'s worktree of *repo*, or the Bot's shared one."""
    if worker:
        return cw.worker_path_for(ws, "atlas", worker, ("src", os.path.basename(repo)))
    return cw.path_for(ws, "atlas", repo)


@pytest.mark.parametrize("worker", ["", "w1"], ids=["shared", "per-worker"])
def test_a_failed_prepare_whose_folder_survives_is_refused_not_reused(
    repo, tmp_path, monkeypatch, edition_runtime, worker
):
    """Windows: neither git nor the folder rollback can remove the half-prepared tree.

    Its registration survives with the folder, so the next turn's lookup must refuse
    it instead of reusing a tree the edition never prepared.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt

    real_run_git = wt._run_git

    def no_forced_removal(args, cwd, **kw):
        if args[:3] == ["worktree", "remove", "--force"]:
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: file in use")
        return real_run_git(args, cwd, **kw)

    def pinned_walk_refused(*_a, **_kw):
        raise OSError("no pinned tree walk on this platform")

    monkeypatch.setattr(wt, "_run_git", no_forced_removal)
    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    monkeypatch.setattr(pinned_fs, "remove_tree_pinned", pinned_walk_refused)
    runtime = _PerWorker(fail_prepare=True)
    edition_runtime(runtime)
    ws = str(tmp_path / "ws-atlas")
    dest = _place(ws, repo, worker)

    with pytest.raises(cw.WorktreeRefused, match="could not prepare"):
        cw.ensure("atlas", ws, repo, worker=worker)
    assert os.path.isfile(os.path.join(dest, "README.md"))  # the folder survived

    runtime.fail_prepare = False
    with pytest.raises(cw.WorktreeRefused, match="never prepared"):
        cw.ensure("atlas", ws, repo, worker=worker)
    assert runtime.prepared == []


class _StoppedDuringPrepare(_PerWorker):
    """The gateway process stops while the edition prepares the new worktree."""

    def prepare_worktree(self, repo: str, path: str) -> None:
        raise KeyboardInterrupt  # not an Exception: nothing in the gateway unwinds it


def _assert_made_again_after_a_restart(repo: str, ws: str, worker: str, edition_runtime) -> None:
    """The restarted gateway's lookup removes the locked tree and prepares a new one."""
    dest = _place(ws, repo, worker)
    assert "locked" in _git(repo, "worktree", "list", "--porcelain")
    runtime = _PerWorker()
    edition_runtime(runtime)
    assert cw.ensure("atlas", ws, repo, worker=worker).path == dest
    assert runtime.prepared == [(os.path.realpath(repo), dest)]
    assert "locked" not in _git(repo, "worktree", "list", "--porcelain")
    assert cw.ensure("atlas", ws, repo, worker=worker).path == dest
    assert len(runtime.prepared) == 1


@pytest.mark.parametrize("worker", ["", "w1"], ids=["shared", "per-worker"])
def test_a_gateway_stopped_during_prepare_leaves_a_worktree_the_next_lookup_makes_again(
    repo, tmp_path, edition_runtime, worker
):
    edition_runtime(_StoppedDuringPrepare())
    ws = str(tmp_path / "ws-atlas")

    with pytest.raises(KeyboardInterrupt):
        cw.ensure("atlas", ws, repo, worker=worker)
    assert os.path.isfile(os.path.join(_place(ws, repo, worker), "README.md"))
    _assert_made_again_after_a_restart(repo, ws, worker, edition_runtime)


@pytest.mark.parametrize("git_version", ["", "2.32.7"], ids=["this-git", "git-2.32"])
@pytest.mark.parametrize("worker", ["", "w1"], ids=["shared", "per-worker"])
def test_a_gateway_stopped_right_after_the_add_leaves_a_worktree_the_next_lookup_makes_again(
    repo, tmp_path, monkeypatch, edition_runtime, worker, git_version
):
    """The add itself writes the unprepared lock, so no stop leaves the tree unmarked.

    A git older than 2.33 takes no ``--reason`` on the add; its own ``added with
    --lock`` reason is the mark there.
    """
    from kiro_crew.dashboard.handlers import worktree as wt

    real_run_git = wt._run_git

    def stopped_after_add(args, cwd, **kw):
        if git_version and (answer := _git_version_answer(args, git_version)):
            return answer
        proc = real_run_git(args, cwd, **kw)
        if args[:2] == ["worktree", "add"] and proc.returncode == 0:
            raise KeyboardInterrupt  # not an Exception: nothing in the gateway unwinds it
        return proc

    edition_runtime(_PerWorker())
    monkeypatch.setattr(wt, "_run_git", stopped_after_add)
    ws = str(tmp_path / "ws-atlas")

    with pytest.raises(KeyboardInterrupt):
        cw.ensure("atlas", ws, repo, worker=worker)
    monkeypatch.setattr(wt, "_run_git", real_run_git)
    assert os.path.isfile(os.path.join(_place(ws, repo, worker), "README.md"))
    _assert_made_again_after_a_restart(repo, ws, worker, edition_runtime)


def test_an_unprepared_worktree_deleted_by_hand_is_made_and_prepared_again(
    repo, tmp_path, edition_runtime
):
    """Deleting the refused folder is the way out: the stale, locked registration goes too."""
    edition_runtime(_StoppedDuringPrepare())
    ws = str(tmp_path / "ws-atlas")
    dest = _place(ws, repo, "w1")
    with pytest.raises(KeyboardInterrupt):
        cw.ensure("atlas", ws, repo, worker="w1")
    shutil.rmtree(dest)

    runtime = _PerWorker()
    edition_runtime(runtime)
    assert cw.ensure("atlas", ws, repo, worker="w1").path == dest
    assert runtime.prepared == [(os.path.realpath(repo), dest)]
    assert "locked" not in _git(repo, "worktree", "list", "--porcelain")


def test_a_prepared_worktree_is_left_unlocked(repo, tmp_path, edition_runtime):
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    assert "locked" not in _git(repo, "worktree", "list", "--porcelain")
    assert cw.ensure("atlas", ws, repo, worker="w1").path == found.path


def _failing_git(monkeypatch, fails):
    """Answer the git call *fails* picks (its args, returning a result or raising) in its stead."""
    from kiro_crew.dashboard.handlers import worktree as wt

    real_run_git = wt._run_git

    def run_git(args, cwd, **kw):
        failed = fails(args)
        return real_run_git(args, cwd, **kw) if failed is None else failed

    monkeypatch.setattr(wt, "_run_git", run_git)


def _git_version_answer(args, version: str) -> subprocess.CompletedProcess | None:
    """``git version`` answered as *version*; every other call runs as it is."""
    if args != ["version"]:
        return None
    return subprocess.CompletedProcess(["git", *args], 0, f"git version {version}\n", "")


def _refused(args) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: refused")


class _DefaultsOnly(DefaultAgentRuntime):
    """An edition runtime that keeps the Default's ``prepare_worktree``."""


@pytest.mark.parametrize("runtime", [DefaultAgentRuntime, _DefaultsOnly])
def test_the_public_build_adds_a_worktree_with_no_prepare_lock(
    repo, tmp_path, monkeypatch, edition_runtime, runtime
):
    """The Default's ``prepare_worktree`` does nothing, so no git lock or unlock runs around it."""
    edition_runtime(runtime())
    ws = str(tmp_path / "ws-atlas")
    locks: list[list[str]] = []

    def record_locks(args):
        if args[:2] in (["worktree", "lock"], ["worktree", "unlock"]):
            locks.append(list(args))
        return None

    _failing_git(monkeypatch, record_locks)
    found = cw.ensure("atlas", ws, repo)
    assert found.path == cw.path_for(ws, "atlas", repo)
    assert locks == []
    assert "locked" not in _git(repo, "worktree", "list", "--porcelain")


def test_a_failed_listing_after_prepare_still_unlocks_the_worktree(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """The unlock does not hang on reading the lock back, which a failed listing hides."""
    listing_fails = [False]

    class _ListingFailsAfterPrepare(_PerWorker):
        def prepare_worktree(self, repo: str, path: str) -> None:
            super().prepare_worktree(repo, path)
            listing_fails[0] = True

    def failed_listing(args):
        if args[:2] == ["worktree", "list"] and listing_fails[0]:
            listing_fails[0] = False
            return _refused(args)
        return None

    runtime = _ListingFailsAfterPrepare()
    edition_runtime(runtime)
    _failing_git(monkeypatch, failed_listing)
    ws = str(tmp_path / "ws-atlas")

    found = cw.ensure("atlas", ws, repo, worker="w1")
    listing_fails[0] = False
    assert "locked" not in _git(repo, "worktree", "list", "--porcelain")
    assert cw.ensure("atlas", ws, repo, worker="w1").path == found.path
    assert len(runtime.prepared) == 1


@pytest.mark.parametrize("failure", ["exit", "timeout"])
def test_an_unlock_that_fails_undoes_the_add_and_the_next_lookup_makes_it(
    repo, tmp_path, monkeypatch, edition_runtime, failure
):
    """A tree is never handed to a worker still marked unprepared after its prepare."""
    pending = [True]
    command = "unlock"

    def fails_once(args):
        if args[:2] != ["worktree", command] or not pending:
            return None
        pending.clear()
        if failure == "timeout":
            raise subprocess.TimeoutExpired(["git", *args], 30)
        return _refused(args)

    runtime = _PerWorker()
    edition_runtime(runtime)
    _failing_git(monkeypatch, fails_once)
    ws = str(tmp_path / "ws-atlas")
    dest = _place(ws, repo, "w1")

    with pytest.raises(cw.WorktreeRefused):
        cw.ensure("atlas", ws, repo, worker="w1")
    assert not os.path.exists(dest)
    assert not lists_worktree(_git(repo, "worktree", "list", "--porcelain"), dest)

    assert cw.ensure("atlas", ws, repo, worker="w1").path == dest
    assert "locked" not in _git(repo, "worktree", "list", "--porcelain")


@pytest.mark.parametrize("git_version", ["", "2.32.7"], ids=["this-git", "git-2.32"])
@pytest.mark.parametrize("bot_deletion", [False, True], ids=["close", "bot-deletion"])
def test_removal_removes_a_worktree_whose_prepare_never_finished(
    repo, tmp_path, monkeypatch, edition_runtime, bot_deletion, git_version
):
    """Its lock is the gateway's own and no worker ever had it, so nothing keeps it."""
    edition_runtime(_StoppedDuringPrepare())
    ws = str(tmp_path / "ws-atlas")
    dest = _place(ws, repo, "w1")
    with monkeypatch.context() as patch:
        if git_version:
            _failing_git(patch, lambda args: _git_version_answer(args, git_version))
        with pytest.raises(KeyboardInterrupt):
            cw.ensure("atlas", ws, repo, worker="w1")

    assert _remove_workers_worktrees(ws, bot_deletion) == ([dest], [])
    assert not lists_worktree(_git(repo, "worktree", "list", "--porcelain"), dest)


def _unprepared_with_work(repo: str, tmp_path, edition_runtime) -> tuple[str, str, str]:
    """A worktree whose prepare never finished, with a file a turn wrote in it (a picked project)."""
    edition_runtime(_StoppedDuringPrepare())
    ws = str(tmp_path / "ws-atlas")
    dest = _place(ws, repo, "w1")
    with pytest.raises(KeyboardInterrupt):
        cw.ensure("atlas", ws, repo, worker="w1")
    work = os.path.join(dest, "work.txt")
    with open(work, "w", encoding="utf-8") as fh:
        fh.write("a picked turn's work\n")
    return ws, dest, work


@pytest.mark.parametrize("bot_deletion", [False, True], ids=["close", "bot-deletion"])
def test_removal_keeps_an_unprepared_worktree_holding_work(
    repo, tmp_path, edition_runtime, bot_deletion
):
    """A picked project can lead a turn into it, so the lock alone proves nothing is lost."""
    ws, dest, work = _unprepared_with_work(repo, tmp_path, edition_runtime)

    assert _remove_workers_worktrees(ws, bot_deletion) == ([], [dest])
    assert os.path.isfile(work)
    assert "kiro-crew: prepare_worktree" in _git(repo, "worktree", "list", "--porcelain")


def test_a_lookup_refuses_an_unprepared_worktree_holding_work_and_keeps_it(
    repo, tmp_path, edition_runtime
):
    ws, dest, work = _unprepared_with_work(repo, tmp_path, edition_runtime)
    edition_runtime(_PerWorker())

    with pytest.raises(cw.WorktreeRefused, match="never prepared and is kept"):
        cw.ensure("atlas", ws, repo, worker="w1")
    assert os.path.isfile(work)


def test_a_rebuild_makes_an_unprepared_worktree_again_before_a_turn_runs_in_it(
    repo, tmp_path, edition_runtime
):
    """A picked project in a tree whose prepare never finished: the rebuild remakes it."""
    edition_runtime(_StoppedDuringPrepare())
    ws = str(tmp_path / "ws-atlas")
    dest = _place(ws, repo, "w1")
    with pytest.raises(KeyboardInterrupt):
        cw.ensure("atlas", ws, repo, worker="w1")
    runtime = _PerWorker()
    edition_runtime(runtime)

    rebuilt = cw.rebuild_worker_worktree("atlas", ws, repo, os.path.join(dest, "docs"), "w1")

    assert rebuilt is not None and rebuilt.path == dest
    assert runtime.prepared == [(os.path.realpath(repo), dest)]
    assert "locked" not in _git(repo, "worktree", "list", "--porcelain")


# ── a kept worktree keeps the layout around it ──


def _layout_beside(worktree: str, tmp_path) -> tuple[str, str]:
    """A dependency link and an empty build folder the edition laid out beside *worktree*."""
    root = os.path.dirname(os.path.dirname(worktree))  # the worker folder
    deps = tmp_path / "deps"
    deps.mkdir(exist_ok=True)
    link = os.path.join(root, "env")
    os.symlink(str(deps), link)
    build = os.path.join(os.path.dirname(worktree), "build")
    os.mkdir(build)
    return link, build


@pytest.mark.skipif(os.name == "nt", reason="needs a symlink an unprivileged user can make")
@pytest.mark.parametrize("bot_deletion", [False, True], ids=["close", "bot-deletion"])
def test_a_removal_that_keeps_a_worktree_keeps_the_layout_beside_it(
    repo, tmp_path, edition_runtime, bot_deletion
):
    """The kept worktree is used again (a reopen, a later close), so its layout stays."""
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    with open(os.path.join(found.path, "README.md"), "a", encoding="utf-8") as fh:
        fh.write("unsaved\n")
    link, build = _layout_beside(found.path, tmp_path)

    assert _remove_workers_worktrees(ws, bot_deletion) == ([], [found.path])

    assert os.path.islink(link) and os.path.isdir(build)


@pytest.mark.skipif(os.name == "nt", reason="needs a symlink an unprivileged user can make")
@pytest.mark.parametrize("live", [("w1", "w2"), None], ids=["dashboard-live", "cli-unknown"])
def test_bot_deletion_leaves_the_folder_of_a_worker_that_may_run_untouched(
    repo, tmp_path, edition_runtime, live
):
    """A worker that may still run keeps its links and empty folders, with or without a worktree.

    ``w2`` has no worktree yet, only its layout. ``w3`` is a link where a worker
    folder goes: only a worker known closed has it unlinked.
    """
    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo, worker="w1")
    link, build = _layout_beside(found.path, tmp_path)
    workers = os.path.dirname(cw._worker_dir(ws, "atlas", "w1"))
    os.mkdir(os.path.join(workers, "w2"))
    bare_link = os.path.join(workers, "w2", "env")
    os.symlink(str(tmp_path / "deps"), bare_link)
    folder_link = os.path.join(workers, "w3")
    os.symlink(str(tmp_path / "deps"), folder_link)

    removed, kept = cw.remove_crewmate_worktrees(ws, "atlas", live)

    assert removed == [] and kept == [found.path]
    assert os.path.islink(link) and os.path.isdir(build) and os.path.islink(bare_link)
    assert os.path.islink(folder_link) is (live is None)
    assert os.path.isdir(tmp_path / "deps")
