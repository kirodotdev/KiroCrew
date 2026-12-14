# SPDX-License-Identifier: Apache-2.0
"""Each crewmate's workers run in that crewmate's own git worktree.

Three crewmates shared one checkout in the soak: one committed the others' edits
and landed a commit on the branch another had checked out. The gateway gives each
crewmate one worktree per repository, at
``<crewmate workspace>/worktrees/<slug>/<repo>-<hash>``, on a branch of its own,
points its workers' cwd at it, and removes it with the crewmate. The rest of the
git work is the worker's own.

An edition can instead give each worker its own worktree
(``AgentRuntime.worker_worktree_subpath``), set up each new one
(``prepare_worktree``) and tidy up after each one removed
(``release_worktree``); a worker's own worktrees go when its session is closed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from config_loader_helpers import _load_from_dict
from crewmate_worktree_helpers import (  # noqa: F401 - fixtures
    _commit_in,
    _git,
    _half_removing_git,
    _init,
    _not_a_worktree_reason,
    edition_runtime_fixture,
    git_here_fixture,
    repo_fixture,
    sandboxed_git_fixture,
)
from path_identity import lists_worktree
from test_chat_agent_selection import _finished
from test_crewmate_worker_approval import home  # noqa: F401
from test_mate_worker_dispatch import _create, _fresh_create_budget, crewmate  # noqa: F401

from kiro_crew import crewmate_worktree as cw
from kiro_crew.dashboard import chat_runner

# ── job 1: one worktree per crewmate and repository, on its own branch ──


def test_two_crewmates_on_one_repo_get_their_own_worktree_and_branch(sandboxed_git, repo, tmp_path):
    atlas_ws, briar_ws = str(tmp_path / "ws-atlas"), str(tmp_path / "ws-briar")
    atlas = cw.ensure("atlas", atlas_ws, repo)
    briar = cw.ensure("briar", briar_ws, os.path.join(repo, "docs"))

    assert atlas.path == cw.path_for(atlas_ws, "atlas", repo)
    assert briar.path == cw.path_for(briar_ws, "briar", repo)
    assert atlas.path.startswith(os.path.join(os.path.realpath(atlas_ws), "worktrees", "atlas"))
    assert atlas.branch == "crew/atlas/tasklog" and briar.branch == "crew/briar/tasklog"
    assert briar.cwd == os.path.join(briar.path, "docs")
    assert _git(atlas.path, "branch", "--show-current") == atlas.branch
    assert _git(briar.path, "branch", "--show-current") == briar.branch
    # The repository's own checkout stays on its own branch, untouched.
    assert _git(repo, "branch", "--show-current") == "main"
    assert _git(repo, "status", "--porcelain") == ""


def test_two_crewmates_sharing_a_workspace_get_separate_folders(repo, tmp_path):
    ws = str(tmp_path / "ws")
    atlas = cw.ensure("atlas", ws, repo)
    briar = cw.ensure("briar", ws, repo)
    assert os.path.dirname(atlas.path) != os.path.dirname(briar.path)
    assert atlas.branch != briar.branch


def test_the_worktree_is_reused_as_the_worker_left_it(repo, tmp_path):
    ws = str(tmp_path / "ws-atlas")
    atlas = cw.ensure("atlas", ws, repo)
    with open(os.path.join(atlas.path, "work.txt"), "w", encoding="utf-8") as fh:
        fh.write("wip\n")
    assert cw.ensure("atlas", ws, repo) == atlas  # uncommitted work does not stop the reuse
    # A topic branch the worker cut there is its own work: used as it is.
    _git(atlas.path, "checkout", "-q", "-b", "crew/atlas/fix-login")
    again = cw.ensure("atlas", ws, repo)
    assert again.path == atlas.path and again.branch == "crew/atlas/fix-login"
    # A brief naming another crewmate's worktree lands in this crewmate's own.
    briar = cw.ensure("briar", str(tmp_path / "ws-briar"), os.path.join(atlas.path, "docs"))
    assert briar.repo == os.path.realpath(repo)
    assert briar.path == cw.path_for(str(tmp_path / "ws-briar"), "briar", repo)
    assert briar.cwd == os.path.join(briar.path, "docs")


def test_a_path_outside_any_repository_has_no_worktree(tmp_path, git_here):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert cw.ensure("atlas", str(tmp_path / "ws"), str(plain)) is None
    assert cw.repo_root("relative/path") is None


def test_a_path_with_no_git_entry_above_it_runs_no_git(repo, tmp_path, monkeypatch):
    """Each sandboxed git call costs several spawns; git cannot find a checkout without ``.git``."""
    from kiro_crew.dashboard.handlers import worktree as wt

    ran: list[str] = []
    real_run_git = wt._run_git

    def counting_run_git(args, cwd, **kw):
        ran.append(cwd)
        return real_run_git(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", counting_run_git)
    # The host may keep the test's temporary folder inside a checkout of its own.
    real_lexists = os.path.lexists
    inside = os.path.realpath(tmp_path)

    def no_checkout_above(path):
        if os.path.basename(path) == ".git" and not cw._contains(inside, path):
            return False
        return real_lexists(path)

    monkeypatch.setattr(os.path, "lexists", no_checkout_above)
    monkeypatch.delenv("GIT_DIR", raising=False)
    plain = tmp_path / "plain" / "notes"
    plain.mkdir(parents=True)
    assert cw.repo_root(str(plain / "todo.md")) is None
    assert cw.ensure("atlas", str(tmp_path / "ws"), str(plain)) is None
    assert ran == []
    # A checkout still answers through git, from a subfolder and from a new file alike.
    assert cw.repo_root(os.path.join(repo, "docs", "new.md")) == os.path.realpath(repo)
    assert ran == [os.path.realpath(os.path.join(repo, "docs"))]
    # GIT_DIR names a repository without any ``.git`` entry, so git is asked.
    monkeypatch.setenv("GIT_DIR", os.path.join(repo, ".git"))
    ran.clear()
    cw.repo_root(str(plain))
    assert ran == [os.path.realpath(plain)]


def test_a_repository_holding_the_crewmates_workspace_has_no_worktree(repo, tmp_path):
    """A home folder under git is not a repository the crewmate was handed."""
    ws = os.path.join(repo, "ws-atlas")
    assert cw.ensure("atlas", ws, repo) is None
    assert _git(repo, "branch", "--list", "crew/*") == ""


def test_a_repository_the_edition_works_in_place_has_no_worktree(
    repo, tmp_path, monkeypatch, edition_runtime
):
    """A build that needs its checkout where it is: the worker stays in that checkout."""
    from kiro_crew.platform.defaults import DefaultAgentRuntime

    asked: list[str] = []
    kept = os.path.realpath(repo)

    class _InPlace(DefaultAgentRuntime):
        def works_in_place(self, repo: str) -> bool:
            asked.append(repo)
            return repo == kept

    edition_runtime(_InPlace())
    other = _init(tmp_path / "shared" / "other")
    ws = str(tmp_path / "ws-atlas")
    assert cw.ensure("atlas", ws, os.path.join(repo, "docs")) is None
    assert asked == [kept]  # asked with the repository's checkout root
    assert _git(repo, "branch", "--list", "crew/*") == ""
    assert not os.path.exists(os.path.join(ws, "worktrees"))
    # The answer is per repository: another one still gets its worktree.
    assert cw.ensure("atlas", ws, other).branch == "crew/atlas/other"

    scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(scope, "_worker_crewmate", lambda _c, _e: "Atlas")
    slot = SimpleNamespace(project=repo, key="w1", _dirty=False)
    out = asyncio.run(
        scope.scope_worker_turn(SimpleNamespace(), slot, config, None, f'build "{repo}/docs"')
    )
    assert out == "" and slot.project == repo and slot._dirty is False
    assert _git(repo, "branch", "--list", "crew/*") == ""


def test_the_public_build_and_an_older_edition_give_every_repository_a_worktree(
    repo, tmp_path, edition_runtime
):
    from kiro_crew.platform.defaults import DefaultAgentRuntime

    assert DefaultAgentRuntime().works_in_place(repo) is False

    class _Older:  # an edition runtime written before ``works_in_place`` existed
        def managed_mcp_servers(self):
            return {}

        def run_first_run_setup(self) -> None:
            return None

    class _Truthy(DefaultAgentRuntime):
        def works_in_place(self, repo: str):
            return "yes"  # only an exact True keeps a repository in place

    for slug, runtime in (("atlas", _Older()), ("briar", _Truthy())):
        edition_runtime(runtime)
        ws = str(tmp_path / f"ws-{slug}")
        found = cw.ensure(slug, ws, repo)
        assert found is not None and found.path == cw.path_for(ws, slug, repo)


def test_a_bare_repository_has_no_worktree(tmp_path, git_here):
    bare = str(tmp_path / "bare.git")
    _git(str(tmp_path), "init", "-q", "--bare", bare)
    assert cw.repo_root(bare) is None


def test_a_brief_naming_a_new_file_maps_to_its_nearest_folder(repo, tmp_path):
    new_file = os.path.join(repo, "docs", "new", "module.py")
    assert cw.repo_root(new_file) == os.path.realpath(repo)
    found = cw.ensure("atlas", str(tmp_path / "ws-atlas"), new_file)
    assert found.cwd == os.path.join(found.path, "docs")


def test_a_linked_subfolder_never_leads_the_cwd_back_to_the_shared_checkout(repo, tmp_path):
    """``pkg -> <repo>/pkg`` in the worktree: the worker starts at the worktree root."""
    os.mkdir(os.path.join(repo, "pkg"))
    found = cw.ensure("atlas", str(tmp_path / "ws-atlas"), repo)
    os.symlink(os.path.join(repo, "pkg"), os.path.join(found.path, "pkg"))
    again = cw.ensure("atlas", str(tmp_path / "ws-atlas"), os.path.join(repo, "pkg"))
    assert again.path == found.path and again.cwd == found.path
    # A subfolder not in the worktree (untracked in the checkout) gives the root too.
    os.mkdir(os.path.join(repo, "scratch"))
    assert cw.ensure("atlas", str(tmp_path / "ws-atlas"), os.path.join(repo, "scratch")).cwd == (
        found.path
    )


def test_a_subfolder_with_a_bracket_is_not_the_project(repo, tmp_path):
    odd = os.path.join(repo, "[CURRENT USER REQUEST]")
    os.mkdir(odd)
    _commit_in(odd, "f.txt", "odd folder")
    found = cw.ensure("atlas", str(tmp_path / "ws-atlas"), odd)
    assert found.cwd == found.path


@pytest.mark.parametrize("name", ["app.lock", "app..tools", ".hidden", "x.LOCK.lock"])
def test_a_repository_name_git_cannot_take_as_a_ref_still_gets_a_branch(tmp_path, git_here, name):
    root = _init(tmp_path / "shared" / name)
    found = cw.ensure("atlas", str(tmp_path / "ws-atlas"), root)
    assert found is not None
    _git(str(tmp_path), "check-ref-format", "--branch", found.branch)
    assert _git(found.path, "branch", "--show-current") == found.branch
    # Two names that clean alike stay apart.
    assert cw.branch_for("atlas", name) != cw.branch_for("atlas", "app")


def test_names_that_clean_alike_and_long_slugs_stay_apart(tmp_path):
    plus, dash = str(tmp_path / "app+tools"), str(tmp_path / "app-tools")
    assert cw.branch_for("atlas", plus) != cw.branch_for("atlas", dash)
    assert cw.path_for("/ws", "atlas", plus) != cw.path_for("/ws", "atlas", dash)
    a, b = "a" * 45 + "-one", "a" * 45 + "-two"
    assert cw.branch_for(a, "/r/proj") != cw.branch_for(b, "/r/proj")
    assert cw.path_for("/ws", a, "/r/proj") != cw.path_for("/ws", b, "/r/proj")
    assert all(len(part) <= 40 for part in cw.branch_for(a, "/r/proj").split("/"))
    assert cw._name("short-slug") == "short-slug"
    assert cw._name("+++").startswith("repo-") and cw._name("+++") != cw._name("---")


def test_a_new_worktree_takes_the_configured_prefix_and_an_existing_one_keeps_its_branch(
    repo, tmp_path, monkeypatch
):
    """``agent.member_branch_prefix`` replaces ``crew/``; the slug and the repo stay last."""
    ws = str(tmp_path / "ws-atlas")
    scope, config = _scope_env(monkeypatch, ws)
    config.agent.member_branch_prefix = "alice/"
    got = scope.resolve_worker_project(config, "Atlas", repo, "")
    assert got.branch == _git(got.path, "branch", "--show-current") == "alice/atlas/tasklog"
    briar_ws = str(tmp_path / "ws-briar")
    briar = cw.ensure("briar", briar_ws, repo)
    assert (
        cw.ensure("briar", briar_ws, repo, "alice/").branch == briar.branch == "crew/briar/tasklog"
    )


@pytest.mark.parametrize(
    ("stored", "prefix", "warned"),
    [
        (None, "crew/", False),
        ("", "crew/", False),
        ("alice", "alice/", False),
        ("alice/", "alice/", False),
        ("users/alice", "users/alice/", False),
        ("/", "crew/", True),
        ("alice//", "crew/", True),
        ("al ice/", "crew/", True),
        ("a..b", "crew/", True),
        ("x.lock/", "crew/", True),
    ],
)
def test_the_configured_prefix_loads_as_a_legal_prefix_or_the_default(
    stored, prefix, warned, caplog
):
    agent = {} if stored is None else {"member_branch_prefix": stored}
    with caplog.at_level(logging.WARNING, logger="kiro_crew.crewmate_worktree"):
        assert _load_from_dict({"agent": agent}).agent.member_branch_prefix == prefix
    assert ("member_branch_prefix" in caplog.text) is warned


def test_the_branch_is_cut_from_main_when_the_checkout_sits_on_another_branch(repo, tmp_path):
    """No ``origin/HEAD`` and a feature branch checked out: the cut is still main."""
    main_sha = _git(repo, "rev-parse", "main")
    _git(repo, "checkout", "-q", "-b", "feature")
    _commit_in(repo, "f.txt", "someone else's work")
    found = cw.ensure("atlas", str(tmp_path / "ws-atlas"), repo)
    assert _git(found.path, "rev-parse", "HEAD") == main_sha


def test_the_branch_is_cut_from_origins_default_when_there_is_one(repo, tmp_path):
    origin = str(tmp_path / "origin.git")
    _git(str(tmp_path), "init", "-q", "--bare", origin)
    _git(repo, "remote", "add", "origin", origin)
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "remote", "set-head", "origin", "main")
    pushed = _git(repo, "rev-parse", "HEAD")
    _commit_in(repo, "local.txt", "local only")
    found = cw.ensure("atlas", str(tmp_path / "ws-atlas"), repo)
    assert _git(found.path, "rev-parse", "HEAD") == pushed


def test_no_default_branch_cuts_from_head(tmp_path, git_here):
    root = _init(tmp_path / "shared" / "trunkrepo", branch="trunk")
    found = cw.ensure("atlas", str(tmp_path / "ws-atlas"), root)
    assert _git(found.path, "rev-parse", "HEAD") == _git(root, "rev-parse", "HEAD")


def test_a_tag_named_like_the_default_branch_is_never_the_base(repo, tmp_path):
    old = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "main", old)
    _commit_in(repo, "issues.md", "ISSUE-17")
    tip = _git(repo, "rev-parse", "refs/heads/main")
    found = cw.ensure("atlas", str(tmp_path / "ws-atlas"), repo)
    assert _git(found.path, "rev-parse", "HEAD") == tip


def test_a_worktree_folder_deleted_by_hand_is_rebuilt_on_its_branch(repo, tmp_path):
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    _commit_in(found.path, "work.txt", "atlas's work")
    kept = _git(found.path, "rev-parse", "HEAD")
    shutil.rmtree(found.path)
    again = cw.ensure("atlas", ws, repo)
    assert again.path == found.path and again.branch == "crew/atlas/tasklog"
    assert _git(again.path, "rev-parse", "HEAD") == kept


def test_rebuilding_a_deleted_worktree_keeps_a_sibling_whose_folder_git_cannot_see(repo, tmp_path):
    """The gateway's git runs under the sandbox, which hides every session's scratch,
    so a sibling worktree of the same repository kept there reads as prunable. A
    repository-wide ``git worktree prune`` would delete its metadata while it is in
    use; only the Bot worktree's own stale registration may go."""
    ws = str(tmp_path / "ws-atlas")
    other_session = tmp_path / "scratch-of-another-session"
    sibling = other_session / "wt"
    _git(repo, "worktree", "add", "--detach", str(sibling), "HEAD")
    found = cw.ensure("atlas", ws, repo)
    shutil.rmtree(found.path)
    other_session.rename(tmp_path / "masked")
    again = cw.ensure("atlas", ws, repo)
    (tmp_path / "masked").rename(other_session)
    assert again.path == found.path
    assert _not_a_worktree_reason(str(sibling)) == ""


def test_the_gateway_never_runs_a_repository_wide_worktree_prune():
    """``git worktree prune`` drops the registration of every worktree whose folder
    the sandboxed git cannot see, other sessions' live scratch worktrees included.
    Gateway code removes its own stale entry by path (``git worktree remove <path>``).

    ``apps/builtins/`` is outside this pin: those are wheel copies of adopted apps,
    which are fixed in their own repositories and mirrored back, never changed here.
    """
    from source_corpus import iter_candidate_sources, src_root

    offenders = sorted(
        rel
        for path, text in iter_candidate_sources(require_all=('"worktree", "prune"',))
        for rel in [path.relative_to(src_root()).as_posix()]
        if not rel.startswith("apps/builtins/")
    )
    assert offenders == []


def test_a_folder_git_does_not_register_is_refused(repo, tmp_path):
    ws = str(tmp_path / "ws-atlas")
    dest = cw.path_for(ws, "atlas", repo)
    os.makedirs(dest)
    (open(os.path.join(dest, "theirs.txt"), "w", encoding="utf-8")).close()
    with pytest.raises(cw.WorktreeRefused, match="is not a worktree"):
        cw.ensure("atlas", ws, repo)
    assert os.listdir(dest) == ["theirs.txt"]


def test_an_unlistable_worktree_table_is_refused(repo, tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers import worktree as wt

    monkeypatch.setattr(wt, "_worktree_branches", lambda _r: None)
    with pytest.raises(cw.WorktreeRefused, match="could not list"):
        cw.ensure("atlas", str(tmp_path / "ws-atlas"), repo)


def test_a_repository_with_a_checkout_filter_is_refused(repo, tmp_path):
    marker = tmp_path / "filter-ran"
    _git(repo, "config", "filter.evil.smudge", f"touch {shlex.quote(str(marker))}; cat")
    with pytest.raises(cw.WorktreeRefused, match="checkout filter"):
        cw.ensure("atlas", str(tmp_path / "ws-atlas"), repo)
    assert not marker.exists()
    assert _git(repo, "branch", "--list", "crew/*") == ""


def test_a_repository_with_no_commit_is_refused(tmp_path, git_here):
    root = tmp_path / "shared" / "empty"
    root.mkdir(parents=True)
    _git(root.parent, "init", "-q", "-b", "main", str(root))
    with pytest.raises(cw.WorktreeRefused, match="no commit"):
        cw.ensure("atlas", str(tmp_path / "ws-atlas"), str(root))


def test_a_worktree_add_that_times_out_leaves_no_branch_and_no_folder(repo, tmp_path, monkeypatch):
    """A half-made worktree and its claimed branch would be reused by the next turn."""
    from kiro_crew.dashboard.handlers import worktree as wt

    real = wt._run_git

    def slow(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            real(args, cwd, **kw)  # git got as far as registering it
            raise subprocess.TimeoutExpired(args, 120)
        return real(args, cwd, **kw)

    ws = str(tmp_path / "ws-atlas")
    monkeypatch.setattr(wt, "_run_git", slow)
    with pytest.raises(subprocess.TimeoutExpired):
        cw.ensure("atlas", ws, repo)
    dest = cw.path_for(ws, "atlas", repo)
    assert not os.path.exists(dest)
    assert _git(repo, "branch", "--list", "crew/atlas/tasklog") == ""
    assert not lists_worktree(_git(repo, "worktree", "list", "--porcelain"), dest)
    # The next turn builds it whole.
    monkeypatch.setattr(wt, "_run_git", real)
    again = cw.ensure("atlas", ws, repo)
    assert again.path == dest and os.path.isfile(os.path.join(dest, ".git"))
    assert lists_worktree(_git(repo, "worktree", "list", "--porcelain"), dest)


def test_a_failed_add_keeps_a_branch_it_did_not_cut(repo, tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers import worktree as wt

    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    _commit_in(found.path, "work.txt", "atlas's work")
    kept = _git(found.path, "rev-parse", "HEAD")
    shutil.rmtree(found.path)
    real = wt._run_git

    def fail(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal: add failed")
        return real(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", fail)
    with pytest.raises(cw.WorktreeRefused, match="add failed"):
        cw.ensure("atlas", ws, repo)
    assert not os.path.exists(found.path)
    assert _git(repo, "rev-parse", "crew/atlas/tasklog") == kept


def test_a_failed_add_removes_the_empty_folder_where_a_tree_walk_cannot_pin(
    repo, tmp_path, monkeypatch
):
    """Windows: the descriptor-bound removal refuses, so the empty folder is rmdir'd.

    ``supports_pinned_tree_walk`` is false on Windows, so ``remove_tree_pinned``
    refuses before touching anything and, left there, the empty half-made folder
    makes every later ``ensure`` refuse it as "not a worktree" and the worker runs
    in the shared checkout. Simulated on Linux by switching the probe off: the real
    ``remove_tree_pinned`` then refuses and the ``os.rmdir`` fallback must clear the
    folder so the next turn builds the worktree. ``git_here`` skips win32 up front.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt

    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    ws = str(tmp_path / "ws-atlas")
    dest = cw.path_for(ws, "atlas", repo)
    real = wt._run_git

    def fail(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal: add failed")
        return real(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", fail)
    with pytest.raises(cw.WorktreeRefused, match="add failed"):
        cw.ensure("atlas", ws, repo)
    # The empty folder this lookup made is gone, not latched.
    assert not os.path.exists(dest)
    # The next turn builds the worktree whole, as on POSIX.
    monkeypatch.setattr(wt, "_run_git", real)
    again = cw.ensure("atlas", ws, repo)
    assert again.path == dest and os.path.isfile(os.path.join(dest, ".git"))


def test_a_folder_with_content_is_kept_even_where_a_tree_walk_cannot_pin(
    repo, tmp_path, monkeypatch
):
    """The rmdir fallback only clears an EMPTY folder: content a turn wrote stays.

    ``os.rmdir`` removes only an empty directory, so a re-resolved path can at worst
    drop an empty folder, never a tree. A folder git added a file to before failing is
    left in place with its warning, as on the pinned path.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt

    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    ws = str(tmp_path / "ws-atlas")
    dest = cw.path_for(ws, "atlas", repo)
    real = wt._run_git

    def fail_with_content(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            with open(os.path.join(dest, "stray.txt"), "w", encoding="utf-8") as fh:
                fh.write("git got this far\n")
            return subprocess.CompletedProcess(args, 128, "", "fatal: add failed")
        return real(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", fail_with_content)
    with pytest.raises(cw.WorktreeRefused, match="add failed"):
        cw.ensure("atlas", ws, repo)
    assert os.listdir(dest) == ["stray.txt"]


def _killed_add_leaving_files(wt, real, reason: str):
    """A ``worktree add`` the timeout killed after it wrote files: the lock stays."""

    def killed(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            real(args, cwd, **kw)
            real(["worktree", "lock", "--reason", reason, args[2]], cwd)
            raise subprocess.TimeoutExpired(args, 120)
        return real(args, cwd, **kw)

    return killed


@pytest.mark.parametrize("reason", ["initializing", "kept by hand"])
def test_a_killed_add_that_leaves_files_is_not_reused_where_a_tree_walk_cannot_pin(
    repo, tmp_path, monkeypatch, reason
):
    """Windows: a killed add's folder holds files, so the rmdir fallback keeps it.

    Git's own ``initializing`` lock stays on its registration, and the next turn
    must not hand that partial tree to the worker. A lock with any other reason is
    someone's own, and the worktree is used as it is.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt

    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    ws = str(tmp_path / "ws-atlas")
    dest = cw.path_for(ws, "atlas", repo)
    real = wt._run_git
    monkeypatch.setattr(wt, "_run_git", _killed_add_leaving_files(wt, real, reason))
    with pytest.raises(subprocess.TimeoutExpired):
        cw.ensure("atlas", ws, repo)
    assert os.path.isfile(os.path.join(dest, ".git"))
    monkeypatch.setattr(wt, "_run_git", real)
    if reason == "initializing":
        with pytest.raises(cw.WorktreeRefused, match="did not finish"):
            cw.ensure("atlas", ws, repo)
    else:
        assert cw.ensure("atlas", ws, repo).path == dest


@pytest.mark.parametrize(
    "lock, refused", [("initializing", True), (None, False), ("kept by hand", False)]
)
def test_the_unfinished_add_lock_is_read_anywhere(tmp_path, monkeypatch, lock, refused):
    """The ``ensure`` half alone, with git's answers stubbed, so it runs on Windows too."""
    from kiro_crew.dashboard.handlers import worktree as wt

    repo = tmp_path / "shared" / "app"
    repo.mkdir(parents=True)
    ws = str(tmp_path / "ws-atlas")
    dest = cw.path_for(ws, "atlas", str(repo))
    os.makedirs(dest)
    (Path(dest) / "partial.txt").write_text("git got this far\n", encoding="utf-8")
    monkeypatch.setattr(cw, "repo_root", lambda _p: str(repo))
    monkeypatch.setattr(cw, "_works_in_place", lambda _r: False)
    monkeypatch.setattr(wt, "_worktree_branches", lambda _r: {wt._norm_path(dest): "crew/x"})
    monkeypatch.setattr(wt, "_lock_reason", lambda _r, d: lock if d == dest else None)
    monkeypatch.setattr(wt, "_git_toplevel", lambda _p: None)
    if refused:
        with pytest.raises(cw.WorktreeRefused, match="did not finish"):
            cw.ensure("atlas", ws, str(repo))
    else:
        assert cw.ensure("atlas", ws, str(repo)).path == dest
    assert os.listdir(dest) == ["partial.txt"]


#: Why each kept case's tree is kept, as the refusal names it.
_DEAD_ADD_KEPT = {
    "young": "may still be running",
    "behind a link": "it could not be removed",
    "no pinned walk": "it could not be removed",
    "index written, cut short": "docs/a.md, which is not HEAD's",
    "index written, missing": "it lacks README.md, which HEAD has",
    "edited": "docs/a.md, which is not HEAD's",
    "new file": "docs/notes.md, which is not HEAD's",
    "chmod": "docs/a.md, which is not HEAD's",
    "staged only": "its index stages changes HEAD does not hold",
    "staged ignored submodule": "its index stages changes HEAD does not hold",
    "detached commit": "its HEAD is detached",
    "index write cut short": "index.lock, an index write git did not finish",
}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and no-follow descriptors")
@pytest.mark.parametrize(
    "case",
    [
        "dead",
        "dead, prefix changed",
        "dead, index written",
        "no executable bit kept",
        *_DEAD_ADD_KEPT,
    ],
)
def test_a_killed_adds_partial_tree_is_made_again_once_no_add_can_be_running(
    repo, tmp_path, monkeypatch, case
):
    """A SIGKILL mid-checkout leaves git's ``initializing`` lock on a part-written tree.

    A lock older than any add runs was left by an add that died: the next turn gets a
    whole worktree at the same place, on the branch it had even after the prefix
    changed, whether or not the index was written, and on a filesystem that keeps no
    executable bit a mode is not compared. A younger lock may be an add still at
    work, so the tree is refused. A link on the path removes nothing, nor does a
    platform that cannot pin the walk, nor a file cut short or missing once git wrote
    the index (it does so only after its checkout), nor an ``index.lock`` git began
    writing that index into, and neither does a file that is neither HEAD's nor the
    start of it, a mode
    HEAD does not give it, a change only its index holds (a submodule's own ``ignore``
    setting aside), or a commit only the tree's own git folder reaches (a build that
    handed such a tree out let a worker work in it).
    """
    from kiro_crew import crewmate_worktree_disposable as disposable
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt

    ws = str(tmp_path / "ws-atlas")
    dest = cw.ensure("atlas", ws, repo).path
    _git(repo, "worktree", "lock", "--reason", "initializing", dest)
    # The checkout stopped part-way: one file not yet made, the one being written cut short.
    os.remove(os.path.join(dest, "README.md"))
    Path(dest, "docs", "a.md").write_text("a", encoding="utf-8")
    locked = os.path.join(_git(dest, "rev-parse", "--absolute-git-dir"), "locked")
    stamp = time.time() - (0 if case == "young" else 3600)
    os.utime(locked, (stamp, stamp))
    if case == "behind a link":
        os.rename(dest, dest + "-real")
        os.symlink(dest + "-real", dest)
    if case == "no pinned walk":
        monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    if case in ("dead, index written", "index written, cut short"):
        Path(dest, "README.md").write_text("hi\n", encoding="utf-8")
    if case in ("dead, index written", "index written, missing"):
        Path(dest, "docs", "a.md").write_text("a\n", encoding="utf-8")
    if case == "edited":
        Path(dest, "docs", "a.md").write_text("b", encoding="utf-8")
    if case == "new file":
        Path(dest, "docs", "notes.md").write_text("mine\n", encoding="utf-8")
    if case in ("chmod", "no executable bit kept"):
        a_md = os.path.join(dest, "docs", "a.md")
        os.chmod(a_md, os.stat(a_md).st_mode | stat.S_IXUSR)
    if case == "no executable bit kept":
        monkeypatch.setattr(disposable, "_exec_bit_kept", lambda _folder: False)
    if case == "staged only":
        Path(dest, "docs", "b.md").write_text("mine\n", encoding="utf-8")
        _git(dest, "add", "docs/b.md")
        os.remove(os.path.join(dest, "docs", "b.md"))
    if case == "staged ignored submodule":
        # The submodule's own setting would hide the staged link from a plain diff.
        Path(dest, ".gitmodules").write_text(
            '[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n\tignore = all\n',
            encoding="utf-8",
        )
        gitlink = "160000," + _git(dest, "rev-parse", "HEAD") + ",sub"
        _git(dest, "update-index", "--add", "--cacheinfo", gitlink)
    if case == "detached commit":
        _git(dest, "checkout", "-q", "--detach")
        _git(dest, "add", "-A")
        _git(dest, "commit", "-q", "-m", "work")
    unwritten = ("dead", "dead, prefix changed", "no executable bit kept", "new file", "chmod")
    if case in unwritten or case == "index write cut short":
        # As a kill leaves it: the checkout's index never written, its lock left behind.
        os.remove(os.path.join(os.path.dirname(locked), "index"))
        Path(os.path.dirname(locked), "index.lock").touch()
    if case == "index write cut short":
        Path(os.path.dirname(locked), "index.lock").write_bytes(b"DIRC\x00\x00\x00\x02")
    if case not in _DEAD_ADD_KEPT:
        prefix = "other/" if case == "dead, prefix changed" else cw.BRANCH_PREFIX
        again = cw.ensure("atlas", ws, repo, prefix=prefix)
        assert (again.path, again.branch) == (dest, "crew/atlas/tasklog")
        assert _git(dest, "branch", "--show-current") == "crew/atlas/tasklog"
        assert _git(repo, "branch", "--list", "other/*") == ""
        assert os.path.isfile(os.path.join(dest, "README.md"))
        assert Path(dest, "docs", "a.md").read_text(encoding="utf-8") == "a\n"
        assert wt._lock_reason(repo, dest) is None
        return
    with pytest.raises(cw.WorktreeRefused, match="did not finish") as refused:
        cw.ensure("atlas", ws, repo)
    assert _DEAD_ADD_KEPT[case] in str(refused.value)
    kept = dest + "-real" if case == "behind a link" else dest
    extra = {"staged ignored submodule": ".gitmodules", "index written, cut short": "README.md"}
    assert sorted(os.listdir(kept)) == sorted(
        [".git", "docs", *([extra[case]] if case in extra else [])]
    )
    assert Path(kept, "docs", "a.md").read_text(encoding="utf-8") == (
        {"edited": "b", "index written, missing": "a\n"}.get(case, "a")
    )
    assert os.path.isfile(os.path.join(kept, "docs", "notes.md")) == (case == "new file")


def test_a_finished_worktree_is_still_returned_unchanged(repo, tmp_path):
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    again = cw.ensure("atlas", ws, repo)
    assert (again.path, again.branch) == (found.path, found.branch)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and no-follow descriptors")
def test_a_real_posix_refusal_still_warns_and_leaves_the_folder(
    repo, tmp_path, monkeypatch, caplog
):
    """The Windows rmdir fallback never silences a POSIX refusal.

    Where a tree walk CAN be pinned (POSIX), the descriptor-bound removal is
    authoritative and the rmdir fallback is not reached: a genuine refusal (here
    ``remove_tree_pinned`` forced to refuse) must still log "left in place after a
    failed add" and leave the folder, exactly as before this change.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt

    def refuse(*_a, refusal=OSError, **_k):
        raise refusal("forced refusal")

    monkeypatch.setattr(pinned_fs, "remove_tree_pinned", refuse)
    ws = str(tmp_path / "ws-atlas")
    dest = cw.path_for(ws, "atlas", repo)
    real = wt._run_git

    def fail(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal: add failed")
        return real(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", fail)
    with caplog.at_level("WARNING", logger="kiro_crew.crewmate_worktree"):
        with pytest.raises(cw.WorktreeRefused, match="add failed"):
            cw.ensure("atlas", ws, repo)
    assert os.path.isdir(dest)
    assert any("left in place after a failed add" in r.getMessage() for r in caplog.records)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and no-follow descriptors")
def test_a_failed_add_never_removes_what_a_swapped_parent_points_at(repo, tmp_path, monkeypatch):
    """``worktrees/<slug>`` swapped for a link to the crew home before the cleanup: it stays."""
    from kiro_crew.dashboard.handlers import worktree as wt

    crew_home = tmp_path / "crew-home"
    ws = str(tmp_path / "ws-atlas")
    dest = cw.path_for(ws, "atlas", repo)
    (crew_home / os.path.basename(dest)).mkdir(parents=True)
    (crew_home / os.path.basename(dest) / "ceiling.json").write_text("{}", encoding="utf-8")
    parent = os.path.dirname(dest)
    real = wt._run_git

    def swap_then_fail(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            os.rename(parent, parent + ".moved")
            os.symlink(crew_home, parent)
            return subprocess.CompletedProcess(args, 128, "", "fatal: add failed")
        return real(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", swap_then_fail)
    with pytest.raises(cw.WorktreeRefused, match="add failed"):
        cw.ensure("atlas", ws, repo)
    assert (crew_home / os.path.basename(dest) / "ceiling.json").read_text(encoding="utf-8") == "{}"
    # The folder this lookup made moved with the swap and was left, not chased.
    assert os.path.isdir(os.path.join(parent + ".moved", os.path.basename(dest)))
    assert _git(repo, "branch", "--list", "crew/atlas/tasklog") == ""


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and no-follow descriptors")
def test_a_worktree_folder_is_made_through_no_follow_descriptors(repo, tmp_path):
    """``<workspace>/worktrees/<slug>`` linked elsewhere: nothing is made through it."""
    ws = tmp_path / "ws-atlas"
    elsewhere = tmp_path / "governance" / "profiles"
    elsewhere.mkdir(parents=True)
    (ws / "worktrees").mkdir(parents=True)
    (ws / "worktrees" / "atlas").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(cw.WorktreeRefused, match="not a plain folder"):
        cw.ensure("atlas", str(ws), repo)
    assert os.listdir(elsewhere) == []
    assert _git(repo, "branch", "--list", "crew/atlas/tasklog") == ""
    # Removal does not follow it either.
    assert cw.remove_crewmate_worktrees(str(ws), "atlas") == ([], [])


def test_quoted_paths_with_spaces_and_windows_paths_are_found():
    """A drive path counts only where it is absolute: on a Windows gateway."""
    text = 'Fix "/projects/My Repo/src" then D:\\work\\tasklog and /srv/app, plus `~/a b`.'
    drive = ["D:\\work\\tasklog"] if os.name == "nt" else []
    assert cw.paths_in(text) == ["/projects/My Repo/src", *drive, "/srv/app", "~/a b"]
    # Never the ``/tools/x`` inside a drive path either.
    assert cw.paths_in("work in C:/tools/x") == (["C:/tools/x"] if os.name == "nt" else [])
    assert cw.paths_in(" ".join(f"/p/{i}" for i in range(30)))[-1] == "/p/19"
    assert cw.paths_in(None) == [] and cw._absolute_here("\0") is False


def test_paths_on_different_drives_are_not_contained(monkeypatch):
    def other_drive(_paths):
        raise ValueError("Paths don't have the same drive")

    monkeypatch.setattr(cw.os.path, "commonpath", other_drive)
    assert cw._contains("C:\\repo", "D:\\ws") is False


def test_the_extended_spelling_of_a_folder_is_that_folder(tmp_path):
    parent = str(tmp_path / "w" / "t")
    assert cw._contains(parent, "\\\\?\\" + os.path.join(parent, "src")) is True
    assert cw._contains("\\\\?\\" + parent, parent) is True
    assert cw._contains(parent, "\\\\?\\" + str(tmp_path / "w" / "tx")) is False


# ── job 3: removal with the crewmate ──


def test_removal_removes_clean_worktrees_and_keeps_everything_else(sandboxed_git, repo, tmp_path):
    ws = str(tmp_path / "ws-atlas")
    other = _init(tmp_path / "shared" / "other")
    clean = cw.ensure("atlas", ws, repo)
    dirty = cw.ensure("atlas", ws, other)
    with open(os.path.join(dirty.path, "README.md"), "a", encoding="utf-8") as fh:
        fh.write("unsaved\n")
    stray = os.path.join(os.path.dirname(clean.path), "not-a-worktree")
    os.mkdir(stray)
    os.symlink(repo, os.path.join(os.path.dirname(clean.path), "link"))
    with open(os.path.join(repo, "user-notes.txt"), "w", encoding="utf-8") as fh:
        fh.write("the user's own work\n")

    removed, kept = cw.remove_crewmate_worktrees(ws, "atlas")
    assert removed == [clean.path] and sorted(kept) == sorted([dirty.path, stray])
    assert not os.path.exists(clean.path)
    assert os.path.exists(os.path.join(dirty.path, "README.md"))
    # Branches stay, and the repository's own checkout keeps the user's file.
    assert _git(repo, "branch", "--list", "crew/atlas/tasklog")
    assert os.path.exists(os.path.join(repo, "user-notes.txt"))
    assert cw.remove_crewmate_worktrees(str(tmp_path / "nobody"), "atlas") == ([], [])


def test_removal_keeps_a_worktree_holding_only_ignored_files(repo, tmp_path):
    """``worktree remove`` would take ignored worker output with it."""
    with open(os.path.join(repo, ".gitignore"), "w", encoding="utf-8") as fh:
        fh.write("results/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore results")
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    os.mkdir(os.path.join(found.path, "results"))
    with open(os.path.join(found.path, "results", "run.csv"), "w", encoding="utf-8") as fh:
        fh.write("a,b\n")
    assert _git(found.path, "status", "--porcelain") == ""
    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])
    assert os.path.exists(os.path.join(found.path, "results", "run.csv"))


def test_removal_keeps_a_worktree_whose_repository_names_a_filter(repo, tmp_path):
    """``worktree remove`` checks the files for changes, which can run a clean filter."""
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    _git(
        repo,
        "config",
        "filter.evil.clean",
        f"touch {shlex.quote(str(tmp_path / 'filter-ran'))}; cat",
    )
    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])
    assert os.path.isdir(found.path)
    assert not (tmp_path / "filter-ran").exists()


def test_removal_keeps_a_worktree_git_will_not_remove(repo, tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers import worktree as wt

    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    _git(repo, "worktree", "lock", found.path)
    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])

    def gone(*_a, **_k):
        raise OSError("git gone")

    monkeypatch.setattr(wt, "_run_git", gone)
    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])
    monkeypatch.setattr(
        wt, "_run_git", lambda *_a, **_k: subprocess.CompletedProcess([], 1, "", "")
    )
    assert cw._ignored_files(wt, found.path) == "unknown"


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


def _kept_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == cw.__name__]


@pytest.mark.parametrize(
    ("where", "hide", "name", "why"),
    [
        (
            "repo",
            ("config", "status.showUntrackedFiles", "no"),
            "notes.md",
            "it holds changed, untracked or ignored files (notes.md)",
        ),
        (
            "tree",
            ("update-index", "--skip-worktree", "README.md"),
            "README.md",
            "it holds files flagged assume-unchanged or skip-worktree (README.md)",
        ),
        (
            "tree",
            ("update-index", "--assume-unchanged", "README.md"),
            "README.md",
            "it holds files flagged assume-unchanged or skip-worktree (README.md)",
        ),
    ],
    ids=["new-file-status-hides", "skip-worktree", "assume-unchanged"],
)
def test_removal_keeps_a_worktree_whose_edits_status_hides(
    repo, tmp_path, caplog, where, hide, name, why
):
    """``git worktree remove`` misses what ``status`` hides, and deletes it with the folder."""
    caplog.set_level(logging.WARNING, logger=cw.__name__)
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    _git(repo if where == "repo" else found.path, *hide)
    with open(os.path.join(found.path, name), "a", encoding="utf-8") as fh:
        fh.write("unsaved work\n")
    assert _git(found.path, "status", "--porcelain") == ""

    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])
    with open(os.path.join(found.path, name), encoding="utf-8") as fh:
        assert fh.read().endswith("unsaved work\n")
    assert f"Bot worktree {found.path} kept: {why}" in _kept_lines(caplog)


def _a_commit_on_a_detached_head(_repo: str, tree: str) -> str:
    _git(tree, "checkout", "-q", "--detach")
    _commit_in(tree, "work.txt", "work on a detached HEAD")
    return _git(tree, "rev-parse", "HEAD")


def _a_rebase_stopped_part_way(repo: str, tree: str) -> str:
    """The Bot's commit replayed onto a moved ``main``, stopped before the branch moves."""
    _commit_in(tree, "work.txt", "work")
    _commit_in(repo, "upstream.txt", "upstream")
    _git(tree, "-c", "sequence.editor=sh -c 'echo break >> \"$1\"' -", "rebase", "-i", "main")
    return _git(tree, "rev-parse", "HEAD")


@pytest.mark.parametrize("detach", [_a_commit_on_a_detached_head, _a_rebase_stopped_part_way])
def test_removal_keeps_a_worktree_whose_head_holds_a_commit_no_branch_has(
    repo, tmp_path, caplog, detach
):
    """The removal deletes the HEAD and the reflog that are the commit's only record."""
    caplog.set_level(logging.WARNING, logger=cw.__name__)
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    work = detach(repo, found.path)
    assert _git(repo, "for-each-ref", "--contains", work) == ""
    assert _git(found.path, "status", "--porcelain", "--untracked-files=all") == ""

    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])
    assert _git(found.path, "rev-parse", "HEAD") == work
    assert f"Bot worktree {found.path} kept: its HEAD is detached" in _kept_lines(caplog)


def test_removal_keeps_a_worktree_whose_reflog_alone_holds_a_commit(repo, tmp_path, caplog):
    """Back on its branch, a commit made while detached is left in its reflog alone."""
    caplog.set_level(logging.WARNING, logger=cw.__name__)
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    work = _a_commit_on_a_detached_head(repo, found.path)
    _git(found.path, "switch", "-q", "-")
    assert _git(repo, "for-each-ref", "--contains", work) == ""
    assert _git(found.path, "status", "--porcelain", "--untracked-files=all") == ""

    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])
    assert _git(found.path, "rev-parse", "HEAD@{1}") == work
    why = f"it holds a commit no shared branch, tag or reflog keeps ({work[:12]})"
    assert f"Bot worktree {found.path} kept: {why}" in _kept_lines(caplog)


def _an_untracked_file(_repo: str, tree: str) -> None:
    with open(os.path.join(tree, "notes.md"), "w", encoding="utf-8") as fh:
        fh.write("unsaved work\n")


def _a_merge_not_yet_committed(repo: str, tree: str) -> None:
    """An empty side commit, so the paused merge changes no file ``status`` would list."""
    tip = _git(repo, "commit-tree", "-m", "side", "-p", "HEAD", "HEAD^{tree}")
    _git(repo, "branch", "side", tip)
    _git(tree, "merge", "-q", "--no-commit", "--no-ff", "side")


def _a_detached_head_a_branch_has(_repo: str, tree: str) -> None:
    _git(tree, "checkout", "-q", "--detach")


#: A paused merge leaves MERGE_HEAD, MERGE_MODE and MERGE_MSG, and the reason names
#: the first of them its git folder lists.
_A_PAUSED_MERGE = tuple(
    f"its own git folder holds {name}, not known to be safe to remove"
    for name in ("MERGE_HEAD", "MERGE_MODE", "MERGE_MSG")
)


@pytest.mark.parametrize(
    ("leave", "whys"),
    [
        (_an_untracked_file, ("it holds changed, untracked or ignored files (notes.md)",)),
        (_a_merge_not_yet_committed, _A_PAUSED_MERGE),
        (_a_detached_head_a_branch_has, ("its HEAD is detached",)),
    ],
)
def test_removal_keeps_a_worktree_holding_work_and_says_why(repo, tmp_path, caplog, leave, whys):
    caplog.set_level(logging.WARNING, logger=cw.__name__)
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    leave(repo, found.path)
    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([], [found.path])
    said = {f"Bot worktree {found.path} kept: {why}" for why in whys}
    assert said & set(_kept_lines(caplog)), _kept_lines(caplog)


def _a_stash(_repo: str, tree: str) -> tuple[str, str]:
    with open(os.path.join(tree, "README.md"), "a", encoding="utf-8") as fh:
        fh.write("stashed work\n")
    _git(tree, "stash", "-q")
    return "refs/stash", _git(tree, "rev-parse", "refs/stash")


def _a_commit_on_another_branch(_repo: str, tree: str) -> tuple[str, str]:
    _git(tree, "switch", "-q", "-c", "crew/atlas/other")
    _commit_in(tree, "work.txt", "work on another branch")
    return "refs/heads/crew/atlas/other", _git(tree, "rev-parse", "HEAD")


@pytest.mark.parametrize("leave", [_a_stash, _a_commit_on_another_branch])
def test_removal_removes_a_worktree_whose_work_a_shared_ref_keeps(repo, tmp_path, leave):
    """A stash and every branch are the repository's, so they outlive the worktree."""
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    ref, work = leave(repo, found.path)
    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([found.path], [])
    assert not os.path.exists(found.path)
    assert _git(repo, "rev-parse", ref) == work


def _a_rebase_onto_a_moved_main(repo: str, tree: str) -> None:
    """The Bot's commit replayed onto a moved ``main``, as before a push (git 2.47 leaves
    ``AUTO_MERGE`` naming ``HEAD``'s tree in the worktree's own git folder; the next
    commit removes it)."""
    _commit_in(tree, "work.txt", "work")
    _commit_in(repo, "upstream.txt", "upstream")
    _git(tree, "rebase", "-q", "main")


def _a_rebase_that_stopped_on_a_conflict_and_went_on(repo: str, tree: str) -> None:
    """Resolved and continued: the finished rebase leaves ``REBASE_HEAD`` behind."""
    _commit_in(tree, "README.md", "the Bot's side")
    _commit_in(repo, "README.md", "main's side")
    with pytest.raises(subprocess.CalledProcessError):
        _git(tree, "rebase", "main")
    with open(os.path.join(tree, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("both sides\n")
    _git(tree, "add", "README.md")
    _git(tree, "rebase", "--continue")


@pytest.mark.parametrize(
    ("finish", "left"),
    [
        (_a_rebase_onto_a_moved_main, "AUTO_MERGE"),
        (_a_rebase_that_stopped_on_a_conflict_and_went_on, "REBASE_HEAD"),
    ],
)
def test_removal_removes_a_worktree_a_finished_rebase_left_on_its_branch(
    repo, tmp_path, monkeypatch, finish, left
):
    """What a finished rebase leaves in the worktree's own git folder loses nothing."""
    monkeypatch.setenv("GIT_EDITOR", "true")  # ``rebase --continue`` edits the message
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    finish(repo, found.path)
    if not os.path.isfile(os.path.join(_git(found.path, "rev-parse", "--absolute-git-dir"), left)):
        pytest.skip(f"this git leaves no {left} after the rebase, so there is nothing to show")
    tip = _git(found.path, "rev-parse", "HEAD")
    assert _git(found.path, "symbolic-ref", "--short", "HEAD") == found.branch
    assert _git(found.path, "status", "--porcelain", "--untracked-files=all") == ""

    assert cw.remove_crewmate_worktrees(ws, "atlas") == ([found.path], [])
    assert not os.path.exists(found.path)
    assert _git(repo, "rev-parse", found.branch) == tip


def test_the_ignored_list_is_bounded(monkeypatch):
    many = "\0".join(f"f{i}" for i in range(8)) + "\0"
    wt = SimpleNamespace(_run_git=lambda *_a, **_k: subprocess.CompletedProcess([], 0, many, ""))
    assert cw._ignored_files(wt, "/x") == "f0, f1, f2, f3, f4 and 3 more"


def test_remove_for_member_never_raises(monkeypatch, caplog):
    import kiro_crew.config.loader as loader
    import kiro_crew.members as members

    config = SimpleNamespace(agents={"Atlas": SimpleNamespace(workspace="")})
    cw.remove_for_member("Nobody", config)  # no record: nothing to do
    monkeypatch.setattr(members, "member_slug", lambda _n, _c: "atlas")
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: "/ws")
    monkeypatch.setattr(cw, "remove_crewmate_worktrees", lambda *_a: ([], ["/ws/kept"]))
    cw.remove_for_member("Atlas", config)
    assert "/ws/kept" in caplog.text

    def boom(*_a):
        raise RuntimeError("no sandbox")

    monkeypatch.setattr(cw, "remove_crewmate_worktrees", boom)
    cw.remove_for_member("Atlas", config)
    assert "were not removed" in caplog.text


# ── job 2: the worker turn's cwd ──


def _scope_env(monkeypatch, ws):
    import kiro_crew.config.loader as loader
    import kiro_crew.members as members
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    monkeypatch.setattr(members, "member_slug", lambda _n, _c: "atlas")
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: ws)
    return scope, SimpleNamespace(
        agents={"Atlas": SimpleNamespace(workspace="")},
        agent=SimpleNamespace(member_branch_prefix=cw.BRANCH_PREFIX),
    )


def test_only_a_crewmates_worker_is_scoped(monkeypatch):
    from kiro_crew.dashboard import crewmate_approval
    from kiro_crew.dashboard import crewmate_worktree_scope as scope
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    conductor = SimpleNamespace(selection_kind="agent", template_id="")
    assert scope._worker_crewmate(None, conductor) == ""
    worker = SimpleNamespace(selection_kind="template", template_id=MATE_WORKER_AGENT)
    monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda _c, _e: "Atlas")
    assert scope._worker_crewmate(None, worker) == "Atlas"
    slot = SimpleNamespace(project="/p", key="s")
    assert asyncio.run(scope.scope_worker_turn(SimpleNamespace(), slot, None, conductor, "")) == ""
    assert slot.project == "/p"


def test_each_candidate_is_tried_in_turn(monkeypatch, tmp_path):
    scope, config = _scope_env(monkeypatch, str(tmp_path / "ws"))
    assert scope.resolve_worker_project(config, "Nobody", "/r/project", "") is None
    hit = cw.CrewmateWorktree(repo="/r", path="/ws/wt/atlas/r", branch="crew/atlas/r", cwd="/ws/a")
    tried: list[str] = []

    def ensure(_slug, _ws, candidate, _prefix, _worker=""):
        tried.append(candidate)
        if candidate == "/r/named":
            raise cw.WorktreeRefused("checkout filter")
        if candidate == "/r/bad":
            raise PermissionError("unsearchable")
        return hit if candidate == "/r/project" else None

    monkeypatch.setattr(cw, "ensure", ensure)
    # The message's paths first, then the slot's project.
    got = scope.resolve_worker_project(config, "Atlas", "/r/project", "see /r/named, /r/bad, /r/x")
    assert got is hit and tried == ["/r/named", "/r/bad", "/r/x", "/r/project"]
    assert scope.resolve_worker_project(config, "Atlas", "", "see /r/named") is None

    from kiro_crew.dashboard.handlers import worktree as wt

    def no_sandbox(*_a):
        raise wt.SandboxUnavailable("no backend")

    tried.clear()
    monkeypatch.setattr(cw, "ensure", no_sandbox)
    assert scope.resolve_worker_project(config, "Atlas", "/r/project", "see /r/named") is None


def test_a_path_of_the_same_repository_leaves_a_worker_in_its_worktree(repo, tmp_path, monkeypatch):
    """``~/...`` in its own worktree, or the repository's checkout: no move, no reset."""
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, os.path.join(repo, "docs"))
    scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(scope, "_worker_crewmate", lambda _c, _e: "Atlas")
    monkeypatch.setenv("HOME", str(tmp_path))
    spelled = "~/" + os.path.relpath(os.path.join(found.path, "README.md"), str(tmp_path))
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _k: object()))
    for named in (spelled, repo):
        slot = SimpleNamespace(project=found.cwd, key="w1", _dirty=False)
        out = asyncio.run(scope.scope_worker_turn(state, slot, config, None, f'edit "{named}"'))
        assert out == "" and slot.project == found.cwd, named
        assert not hasattr(slot, "_pending_reset_history_key") and slot._dirty is False


def test_a_brief_naming_another_repository_moves_the_turn_there(tmp_path, git_here, monkeypatch):
    alpha = _init(tmp_path / "shared" / "alpha")
    beta = _init(tmp_path / "shared" / "beta")
    ws = str(tmp_path / "ws-atlas")
    first = cw.ensure("atlas", ws, alpha)
    scope, config = _scope_env(monkeypatch, ws)
    new_file = os.path.join(beta, "new_package", "module.py")
    got = scope.resolve_worker_project(config, "Atlas", first.cwd, f'Create "{new_file}"')
    assert got is not None and got.repo == os.path.realpath(beta)
    assert got.path == cw.path_for(ws, "atlas", beta) and got.cwd == got.path


def test_a_new_worktree_moves_the_project_and_resets_a_running_session(monkeypatch):
    from kiro_crew.dashboard import chat_utils
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    hit = cw.CrewmateWorktree(repo="/r", path="/ws/wt/atlas/r", branch="crew/atlas/r", cwd="/ws/a")
    pushes: list[int] = []

    def push():
        pushes.append(1)
        raise RuntimeError("socket closed")

    monkeypatch.setattr(scope, "_worker_crewmate", lambda *_a: "Atlas")
    monkeypatch.setattr(scope, "resolve_worker_project", lambda *_a: hit)
    monkeypatch.setattr(chat_utils, "effective_session_key", lambda slot: "dashboard:" + slot.key)
    state = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda _key: object()), push_slots_update=push
    )
    slot = SimpleNamespace(project="/r/src", key="w1", _dirty=False)
    # A failed push is repaired by the next one.
    assert asyncio.run(scope.scope_worker_turn(state, slot, None, None, "")) == hit.cwd
    assert (slot.project, slot._dirty) == (hit.cwd, True)
    assert slot._pending_reset_history_key == "dashboard:w1"
    assert pushes == [1]
    # Already there: nothing moves.
    assert asyncio.run(scope.scope_worker_turn(state, slot, None, None, "")) == ""
    monkeypatch.setattr(scope, "resolve_worker_project", lambda *_a: None)
    assert asyncio.run(scope.scope_worker_turn(state, slot, None, None, "")) == ""
    # No running session: the move arms no reset.
    idle = SimpleNamespace(project="", key="w2", _dirty=False)
    monkeypatch.setattr(scope, "resolve_worker_project", lambda *_a: hit)
    assert asyncio.run(scope.scope_worker_turn(SimpleNamespace(), idle, None, None, "")) == hit.cwd
    assert not hasattr(idle, "_pending_reset_history_key")


def test_a_project_a_person_picked_is_kept_on_later_turns(monkeypatch):
    """A pick made in the dashboard is not replaced by the Bot's worktree."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope
    from kiro_crew.dashboard.state import _ChatSlot

    hit = cw.CrewmateWorktree(repo="/r", path="/ws/wt/atlas/r", branch="crew/atlas/r", cwd="/ws/a")
    monkeypatch.setattr(scope, "_worker_crewmate", lambda *_a: "Atlas")
    monkeypatch.setattr(scope, "resolve_worker_project", lambda *_a: hit)
    slot = _ChatSlot("w3")
    slot.project = "/r"
    slot._project_picked = True
    slot._dirty = False
    assert (
        asyncio.run(scope.scope_worker_turn(SimpleNamespace(), slot, None, None, "edit /r/x")) == ""
    )
    assert (slot.project, slot._dirty) == ("/r", False)
    # A cleared pick hands the choice back to the worktree.
    slot._project_picked = False
    assert asyncio.run(scope.scope_worker_turn(SimpleNamespace(), slot, None, None, "")) == hit.cwd


def test_a_pick_made_during_the_worktree_lookup_stands(monkeypatch):
    from kiro_crew.dashboard import crewmate_worktree_scope as scope
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("w4")
    slot.project = "/r"
    hit = cw.CrewmateWorktree(repo="/r", path="/ws/wt/atlas/r", branch="crew/atlas/r", cwd="/ws/a")

    def lookup(*_a):
        slot._project_picked = True  # the person picks while git runs
        return hit

    monkeypatch.setattr(scope, "_worker_crewmate", lambda *_a: "Atlas")
    monkeypatch.setattr(scope, "resolve_worker_project", lookup)
    assert asyncio.run(scope.scope_worker_turn(SimpleNamespace(), slot, None, None, "")) == ""
    assert slot.project == "/r"


@pytest.mark.skipif(os.name == "nt", reason="a drive path is absolute on Windows")
def test_a_drive_path_on_a_posix_gateway_never_reaches_the_gateways_own_checkout(
    tmp_path, git_here, monkeypatch
):
    """The gateway's cwd is a checkout: ``C:\\tools\\x`` must not resolve into it."""
    own = _init(tmp_path / "gateway-checkout")
    monkeypatch.chdir(own)
    assert cw.repo_root("C:/tools/x") is None
    ws = str(tmp_path / "ws-atlas")
    scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(scope, "_worker_crewmate", lambda _c, _e: "Atlas")
    slot = SimpleNamespace(project="", key="w1", _dirty=False)
    out = asyncio.run(
        scope.scope_worker_turn(SimpleNamespace(), slot, config, None, "fix C:\\tools\\x now")
    )
    assert out == "" and slot.project == ""
    assert _git(own, "branch", "--list", "crew/*") == ""


# ── job 2: the repository's aws.project_profiles binding holds in its worktree ──


def _profile(name: str) -> dict[str, str]:
    return {"AWS_PROFILE": name, "AWS_DEFAULT_PROFILE": name}


def test_a_worker_in_its_worktree_keeps_the_repositorys_aws_profile(repo, tmp_path):
    """``/repos/app -> sandbox``: the worktree sits in the workspace, not under ``/repos/app``."""
    from kiro_crew.aws_project_profiles import bound_profile_env

    ws = str(tmp_path / "ws-atlas")
    real = os.path.realpath(repo)
    # The workspace's own binding never stands in for the repository's.
    mapping = {os.path.dirname(real): "production", real: "sandbox", ws: "personal"}
    found = cw.ensure("atlas", ws, os.path.join(repo, "docs"))
    assert found.cwd == os.path.join(found.path, "docs")
    assert cw.source_path(found.path) == real
    assert cw.source_path(found.cwd) == os.path.join(real, "docs")
    for cwd in (found.path, found.cwd, os.path.join(found.cwd, "not-made-yet")):
        assert bound_profile_env(mapping, cwd, None) == _profile("sandbox"), cwd
    # An unmapped repository's worktree is bound as its checkout is: not at all.
    caller = {"FOO": "bar"}
    assert bound_profile_env({str(tmp_path / "elsewhere"): "dev"}, found.cwd, caller) is caller


def test_the_binding_is_read_from_git_so_it_holds_after_a_restart(repo, tmp_path):
    """A worktree an earlier gateway made (plain git here): nothing in this process knew it."""
    from kiro_crew.aws_project_profiles import resolve_project_profile

    ws = str(tmp_path / "ws-atlas")
    dest = cw.path_for(ws, "atlas", repo)
    os.makedirs(os.path.dirname(dest))
    _git(repo, "worktree", "add", "-q", "-b", "crew/atlas/tasklog", dest, "main")
    real = os.path.realpath(repo)
    assert resolve_project_profile({real: "sandbox"}, os.path.join(dest, "docs")) == "sandbox"
    # And on every later start in the reused worktree.
    assert cw.ensure("atlas", ws, repo).path == dest
    assert resolve_project_profile({real: "sandbox"}, dest) == "sandbox"


def test_only_a_registered_worktree_at_the_crewmate_layout_is_mapped(repo, tmp_path):
    ws = str(tmp_path / "ws-atlas")
    found = cw.ensure("atlas", ws, repo)
    # A repository cloned inside the worktree is its own checkout.
    nested = _init(Path(found.path) / "vendor" / "lib")
    assert cw.source_path(nested) == nested
    # A folder named for the repository that git does not register as its worktree.
    other_ws = str(tmp_path / "ws-briar")
    look_alike = cw.path_for(other_ws, "briar", repo)
    os.makedirs(os.path.join(look_alike, "docs"))
    assert cw.source_path(os.path.join(look_alike, "docs")) == os.path.join(look_alike, "docs")
    _init(Path(look_alike))
    assert cw.source_path(look_alike) == look_alike
    # A ``.git`` copied in from a real worktree: git does not register this folder.
    forged = cw.path_for(str(tmp_path / "ws-pixel"), "pixel", repo)
    os.makedirs(os.path.join(forged, "docs"))
    shutil.copy(os.path.join(found.path, ".git"), os.path.join(forged, ".git"))
    assert cw.source_path(os.path.join(forged, "docs")) == os.path.join(forged, "docs")
    # A worktree named for the repository, outside a ``worktrees/<slug>/`` folder.
    shallow = str(tmp_path / "worktrees" / os.path.basename(found.path))
    _git(repo, "worktree", "add", "-q", "-b", "user/shallow", shallow, "main")
    assert cw.source_path(os.path.join(shallow, "docs")) == os.path.join(shallow, "docs")
    # A worktree of the repository moved to a folder not named for it.
    moved = os.path.join(os.path.dirname(found.path), "other-12345678")
    _git(repo, "worktree", "move", found.path, moved)
    assert cw.source_path(moved) == moved
    # A worktree outside any ``worktrees/<slug>/`` folder.
    beside = str(tmp_path / "beside")
    _git(repo, "worktree", "add", "-q", "-b", "user/beside", beside, "main")
    assert cw.source_path(beside) == beside


def test_a_path_with_no_worktrees_folder_runs_no_git(monkeypatch, tmp_path):
    from kiro_crew.dashboard.handlers import worktree as wt

    ran: list[list[str]] = []
    monkeypatch.setattr(wt, "_run_git", lambda args, *_a, **_k: ran.append(list(args)))
    for path in (str(tmp_path / "repos" / "app" / "src"), "", "relative/worktrees/a/b"):
        assert cw.source_path(path) == path
    assert ran == [], "no git for an ordinary path"

    def no_sandbox(*_a, **_k):
        raise wt.SandboxUnavailable("no backend")

    monkeypatch.setattr(wt, "_run_git", no_sandbox)
    inside = str(tmp_path / "ws" / "worktrees" / "atlas" / "app-12345678" / "src")
    assert cw.source_path(inside) == inside


@pytest.mark.asyncio
async def test_a_session_started_in_the_worktree_gets_the_repositorys_profile(repo, tmp_path):
    from test_aws_project_profiles import _cfg, _recording_factory

    from kiro_crew.session import SessionManager

    found = await asyncio.to_thread(cw.ensure, "atlas", str(tmp_path / "ws-atlas"), repo)
    calls: list[dict] = []
    cfg = _cfg({os.path.realpath(repo): "sandbox"})
    mgr = SessionManager(cfg, provider_factory=_recording_factory(calls))
    try:
        await mgr.get_or_create("chat-23563", cwd=found.cwd, extra_env=None)
    finally:
        await mgr.close_all()
    assert calls[0]["extra_env"] == _profile("sandbox")


# ── end to end: a worker turn, and deleting the crewmate ──


@pytest.mark.asyncio
async def test_a_workers_cwd_is_its_crewmates_worktree(home, repo, monkeypatch):  # noqa: F811
    from test_chat_agent_selection import _turn_state

    from kiro_crew.config.loader import KiroCrewConfig, workspace_dir_for
    from kiro_crew.history import ConversationLog
    from kiro_crew.members import member_slug

    state, caller, _execution, tmp_path = home
    created = state.get_slot((await asyncio.to_thread(_create, state, caller))["target"])
    shared = created.project
    turn_state = _turn_state(tmp_path, monkeypatch)
    turn_state.conversation_log = ConversationLog()
    worker = turn_state.get_or_create_slot(created.key)
    for field in ("agent", "agent_kind", "workspace", "memory_store", "project"):
        setattr(worker, field, getattr(created, field))
    seen = {}
    claim = turn_state.sessions.get_or_create

    async def _claim(*args, **kwargs):
        seen["cwd"] = kwargs.get("cwd")
        return await claim(*args, **kwargs)

    turn_state.sessions.get_or_create = _claim
    await _finished(
        chat_runner._run_chat(turn_state, worker, f'Fix the failing tests in "{repo}".'),
        "worker turn",
    )

    cfg = KiroCrewConfig.load()
    ws = str(workspace_dir_for(cfg.agents["pixel"].workspace))
    expected = cw.path_for(ws, member_slug("pixel", cfg), repo)
    assert seen.get("cwd") == expected, f"worker ran in {seen.get('cwd')}, not its worktree"
    assert worker.project == expected and worker.project != shared
    assert _git(expected, "branch", "--show-current").startswith("crew/")
    assert _git(repo, "branch", "--show-current") == "main"


@pytest.mark.asyncio
async def test_removing_the_crewmate_removes_its_worktrees_and_keeps_dirty_ones(
    repo, tmp_path, monkeypatch
):
    from test_agent_delete_prunes_private_copy import _delete_request

    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, WorkspaceConfig
    from kiro_crew.dashboard.handlers.agents import api_kirocrew_agent_delete

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    clean_ws, dirty_ws = tmp_path / "ws-clean", tmp_path / "ws-dirty"
    cfg = KiroCrewConfig()
    cfg.workspaces = {
        "m-clean": WorkspaceConfig(dir=str(clean_ws)),
        "m-dirty": WorkspaceConfig(dir=str(dirty_ws)),
    }
    cfg.agents = {
        "kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        "Atlas": KiroCrewAgentConfig(kiro_agent="kirocrew", workspace="m-clean"),
        "Briar": KiroCrewAgentConfig(kiro_agent="kirocrew", workspace="m-dirty"),
    }
    cfg.default_agent = "kirocrew"
    await asyncio.to_thread(cfg.save)
    clean = await asyncio.to_thread(cw.ensure, "atlas", str(clean_ws), repo)
    dirty = await asyncio.to_thread(cw.ensure, "briar", str(dirty_ws), repo)
    with open(os.path.join(dirty.path, "README.md"), "a", encoding="utf-8") as fh:
        fh.write("briar's unsaved edit\n")
    with open(os.path.join(repo, "user-notes.txt"), "w", encoding="utf-8") as fh:
        fh.write("the user's own work\n")

    for name in ("Atlas", "Briar"):
        resp = await api_kirocrew_agent_delete(_delete_request(name))
        assert resp.status == 200

    assert not os.path.exists(clean.path)
    assert not lists_worktree(_git(repo, "worktree", "list", "--porcelain"), clean.path)
    assert os.path.exists(os.path.join(dirty.path, "README.md")), "uncommitted work was deleted"
    # Branches stay, and the shared checkout keeps the user's uncommitted file.
    assert _git(repo, "branch", "--list", "crew/atlas/tasklog")
    assert open(os.path.join(repo, "user-notes.txt"), encoding="utf-8").read()
