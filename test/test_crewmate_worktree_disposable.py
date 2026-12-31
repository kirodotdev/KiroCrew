# SPDX-License-Identifier: Apache-2.0
"""What keeps a Bot worker's own worktree when its close or its Bot's deletion would remove it.

:func:`kiro_crew.crewmate_worktree_disposable.is_provably_disposable` on a worker's
own worktree, made by the per-worker path (:func:`kiro_crew.crewmate_worktree.ensure`
with a worker) on that worker's own branch, asked as the worker's close asks it:
every state a removal would lose keeps it, whatever a config or an index flag hides,
and what outlives the removal lets it go. What its history keeps is covered in
``test_crewmate_worktree_history``, the removals around it in
``test_crewmate_worktree_workers``.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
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

from kiro_crew import crewmate_worktree as cw
from kiro_crew import crewmate_worktree_history as history
from kiro_crew.platform.defaults import DefaultAgentRuntime
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: ``importorskip`` so this module still collects when its subject is absent, as on the
#: production-reverted tree ``prove.py`` builds; it is present on every real checkout.
disposable = pytest.importorskip("kiro_crew.crewmate_worktree_disposable")


class _PerWorker(DefaultAgentRuntime):
    """Each worker gets its own worktree of a repository, at ``src/<repo>``."""

    def worker_worktree_subpath(self, repo: str):
        return ("src", os.path.basename(repo))


@pytest.fixture(name="worker_worktree")
def worker_worktree_fixture(repo, tmp_path, edition_runtime):
    """Makes worker ``w1``'s own worktree of *repo*, called once the repository is set up."""
    edition_runtime(_PerWorker())
    return lambda: cw.ensure("atlas", str(tmp_path / "ws-atlas"), repo, worker="w1")


def _verdict(found) -> tuple[bool, str]:
    """What the worker's close asks before it removes its own worktree *found*."""
    return disposable.is_provably_disposable(
        cw._wt(), cw.repo_root(found.path), found.path, found.branch
    )


def _own_git_folder(path: str) -> str:
    return _git(path, "rev-parse", "--absolute-git-dir")


def _write(path: str, text: str = "unsaved work\n") -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


@pytest.mark.parametrize("mode", ["--no-cone", "--cone"])
def test_a_sparse_checkout_keeps_the_worktree(worker_worktree, mode):
    """A recreated worktree has no sparse patterns, so the worker's own are kept."""
    found = worker_worktree()
    _git(
        found.path, "sparse-checkout", "set", mode, "/README.md" if mode == "--no-cone" else "docs"
    )
    assert _verdict(found) == (False, "it has settings of its own (config.worktree)")


def test_a_setting_of_the_worktrees_own_keeps_it(repo, worker_worktree):
    """A worker's own identity lives in ``config.worktree``, which the removal deletes."""
    found = worker_worktree()
    _git(repo, "config", "extensions.worktreeConfig", "true")
    _git(found.path, "config", "--worktree", "user.email", "worker@example.invalid")
    assert _verdict(found) == (False, "it has settings of its own (config.worktree)")


_CHECKOUT_SPARSE = "its repository's checkout uses sparse checkout, which gets no close cleanup"


def test_sparse_checkout_on_from_the_shared_config_keeps_the_worktree(repo, worker_worktree):
    found = worker_worktree()
    _git(repo, "config", "core.sparseCheckout", "true")
    assert _verdict(found) == (False, _CHECKOUT_SPARSE)


def test_a_checkout_using_sparse_checkout_gets_no_close_cleanup(repo, worker_worktree):
    """Each worktree copies the checkout's patterns, so none is judged clean."""
    _git(repo, "sparse-checkout", "set", "--no-cone", "/README.md")
    found = worker_worktree()
    assert _verdict(found) == (False, _CHECKOUT_SPARSE)


def _worker_with_the_checkouts_own_identity(repo, worker_worktree):
    _git(repo, "config", "extensions.worktreeConfig", "true")
    _git(repo, "config", "--worktree", "user.email", "person@example.invalid")
    found = worker_worktree()
    copied = os.path.join(_own_git_folder(found.path), "config.worktree")
    assert "person@example.invalid" in Path(copied).read_text(encoding="utf-8")
    return found


def test_settings_the_worktree_copied_from_the_checkout_let_it_go(repo, worker_worktree):
    """``git worktree add`` copies the checkout's ``config.worktree``; a recreated one gets it again."""
    found = _worker_with_the_checkouts_own_identity(repo, worker_worktree)
    assert _verdict(found) == (True, "")


def test_a_setting_beside_the_copied_ones_keeps_the_worktree(repo, worker_worktree):
    found = _worker_with_the_checkouts_own_identity(repo, worker_worktree)
    _git(found.path, "config", "--worktree", "user.name", "Worker")
    assert _verdict(found) == (False, "it has settings of its own (config.worktree)")


def test_a_copied_setting_the_worker_changed_keeps_the_worktree(repo, worker_worktree):
    found = _worker_with_the_checkouts_own_identity(repo, worker_worktree)
    _git(found.path, "config", "--worktree", "user.email", "worker@example.invalid")
    assert _verdict(found) == (False, "it has settings of its own (config.worktree)")


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_a_flagged_file_deleted_keeps_the_worktree(worker_worktree, flag):
    """The flag hides the deletion from ``status`` and ``worktree remove`` alike."""
    found = worker_worktree()
    _git(found.path, "update-index", flag, "docs/a.md")
    os.remove(os.path.join(found.path, "docs", "a.md"))
    assert _git(found.path, "status", "--porcelain") == ""  # the flag hides the deletion
    removable, why = _verdict(found)
    assert not removable and "docs/a.md" in why


def _commit_a_submodule(repo: str) -> None:
    """Record a gitlink at ``sub``, as a repository with a submodule has one."""
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
    _git(repo, "commit", "-q", "-m", "submodule")


def test_an_unpopulated_submodule_holds_nothing(repo, worker_worktree):
    _commit_a_submodule(repo)
    found = worker_worktree()
    assert os.path.isdir(os.path.join(found.path, "sub"))  # worktree add leaves it empty
    assert _verdict(found) == (True, "")


def test_a_populated_submodule_keeps_the_worktree_before_any_status_runs(
    repo, worker_worktree, monkeypatch
):
    """``status`` would enter the submodule and run its own configured commands."""
    from kiro_crew.dashboard.handlers import worktree as wt

    _commit_a_submodule(repo)
    found = worker_worktree()
    _write(os.path.join(found.path, "sub", ".git"), "gitdir: elsewhere\n")
    ran: list[list[str]] = []
    real = wt._run_git

    def spy(args, cwd, **kwargs):
        ran.append(list(args))
        return real(args, cwd, **kwargs)

    monkeypatch.setattr(wt, "_run_git", spy)
    assert _verdict(found) == (False, "it holds files in a submodule folder (sub)")
    assert not [args for args in ran if "status" in args]


def test_a_file_written_into_an_empty_submodule_folder_keeps_the_worktree(repo, worker_worktree):
    """``status`` never lists it and ``git worktree remove`` would delete it."""
    _commit_a_submodule(repo)
    found = worker_worktree()
    _write(os.path.join(found.path, "sub", "result.txt"))
    assert _git(found.path, "status", "--porcelain", "--untracked-files=all") == ""
    assert _verdict(found) == (False, "it holds files in a submodule folder (sub)")


def test_a_staged_submodule_commit_keeps_the_worktree(repo, worker_worktree):
    _commit_a_submodule(repo)
    found = worker_worktree()
    _git(found.path, "update-index", "--cacheinfo", f"160000,{'1' * 40},sub")
    assert _verdict(found) == (False, "it holds a staged submodule change (sub)")


def test_a_submodule_path_turned_into_a_file_keeps_the_worktree(repo, worker_worktree):
    _commit_a_submodule(repo)
    found = worker_worktree()
    os.rmdir(os.path.join(found.path, "sub"))
    _write(os.path.join(found.path, "sub"))
    assert not _verdict(found)[0]


def _commit_left_detached(found) -> str:
    """A commit made on a detached HEAD, then the worker's own branch checked out again."""
    _git(found.path, "checkout", "-q", "--detach")
    _commit_in(found.path, "work.txt", "work")
    sha = _git(found.path, "rev-parse", "HEAD")
    _git(found.path, "switch", "-q", found.branch)
    return sha


def test_a_commit_left_on_a_detached_head_keeps_the_worktree(worker_worktree):
    """Only this worktree's own HEAD reflog reaches it, and that goes with the worktree."""
    found = worker_worktree()
    sha = _commit_left_detached(found)
    removable, why = _verdict(found)
    assert not removable
    assert why == f"it holds a commit no shared branch, tag or reflog keeps ({sha[:12]})"


def test_the_history_read_puts_no_commit_name_on_the_command_line(worker_worktree, monkeypatch):
    """A long history stays under the command-line limit (WinError 206 on Windows)."""
    found = worker_worktree()
    sha = _commit_left_detached(found)
    wt = cw._wt()
    real_run_git = wt._run_git
    rev_list_args: list[str] = []

    def run_git(args, cwd, **kwargs):
        if args[:1] == ["rev-list"]:
            rev_list_args.extend(args)
        return real_run_git(args, cwd, **kwargs)

    monkeypatch.setattr(wt, "_run_git", run_git)
    removable, why = _verdict(found)
    assert (removable, sha[:12] in why, sha in rev_list_args) == (False, True, False)


@pytest.mark.parametrize("ref", ["refs/worktree/keep", "refs/bisect/bad"])
def test_a_commit_only_a_per_worktree_ref_keeps_keeps_the_worktree(worker_worktree, ref):
    found = worker_worktree()
    sha = _commit_left_detached(found)
    _git(found.path, "update-ref", ref, sha)
    _git(found.path, "reflog", "expire", "--expire=now", "--all")
    removable, why = _verdict(found)
    assert not removable and sha[:12] in why


def test_a_commit_only_a_per_worktree_refs_reflog_keeps_keeps_the_worktree(worker_worktree):
    """A checkpoint the ref pointed at before it moved back is reached by nothing else."""
    found = worker_worktree()
    head = _git(found.path, "rev-parse", "HEAD")
    sha = _git(found.path, "commit-tree", "-m", "checkpoint", "-p", head, "HEAD^{tree}")
    _git(found.path, "update-ref", "--create-reflog", "refs/worktree/checkpoint", sha)
    _git(found.path, "update-ref", "refs/worktree/checkpoint", head)
    removable, why = _verdict(found)
    assert not removable and sha[:12] in why


def test_a_commit_only_a_reflog_entrys_old_endpoint_names_keeps_the_worktree(worker_worktree):
    """Reflog expired after a detached commit, then a checkout: only that entry's old side names it."""
    found = worker_worktree()
    _git(found.path, "checkout", "-q", "--detach")
    _commit_in(found.path, "work.txt", "work")
    sha = _git(found.path, "rev-parse", "HEAD")
    _git(found.path, "reflog", "expire", "--expire=now", "--all")
    _git(found.path, "switch", "-q", found.branch)
    assert sha not in _git(found.path, "reflog", "show", "--format=%H", "HEAD")
    removable, why = _verdict(found)
    assert not removable and sha[:12] in why


def _commit_kept_only_by_its_files(found) -> str:
    """A commit made on a detached HEAD, the branch back, then every reflog expired."""
    sha = _commit_left_detached(found)
    _git(found.path, "reflog", "expire", "--expire=now", "--all")
    assert _verdict(found) == (True, "")  # nothing names it yet
    return sha


def test_a_commit_only_orig_head_names_keeps_the_worktree(worker_worktree):
    found = worker_worktree()
    sha = _commit_kept_only_by_its_files(found)
    _git(found.path, "update-ref", "ORIG_HEAD", sha)
    removable, why = _verdict(found)
    assert not removable and sha[:12] in why


def test_a_commit_only_fetch_head_names_keeps_the_worktree(repo, worker_worktree):
    found = worker_worktree()
    sha = _commit_kept_only_by_its_files(found)
    fetch_head = Path(_own_git_folder(found.path), "FETCH_HEAD")
    fetch_head.write_text(f"{sha}\t\tbranch 'gone' of {repo}\n", encoding="utf-8")
    removable, why = _verdict(found)
    assert not removable and sha[:12] in why


def _an_option_in_orig_head(folder: Path, _head: str) -> None:
    (folder / "ORIG_HEAD").write_text("--all\n", encoding="utf-8")


def _an_abbreviated_name_in_fetch_head(folder: Path, head: str) -> None:
    (folder / "FETCH_HEAD").write_text(f"{head[:12]}\t\tbranch 'main' of x\n", encoding="utf-8")


def _an_option_in_a_reflog_line(folder: Path, head: str) -> None:
    with open(folder / "logs" / "HEAD", "a", encoding="utf-8") as fh:
        fh.write(f"--not {head} a <a@b> 0 +0000\tcheckout\n")


@pytest.mark.parametrize("pseudo_ref", ["ORIG_HEAD", "REBASE_HEAD", "FETCH_HEAD"])
@pytest.mark.parametrize("value", ["--quiet", "short", "refs/heads/main"])
def test_a_pseudo_ref_without_reflogs_still_requires_a_full_object_name(
    worker_worktree, pseudo_ref, value
):
    found = worker_worktree()
    folder = Path(_own_git_folder(found.path))
    head = _git(found.path, "rev-parse", "HEAD")
    shutil.rmtree(folder / "logs")
    planted = head[:12] if value == "short" else value
    (folder / pseudo_ref).write_text(f"{planted}\n", encoding="utf-8")

    assert history.history_commits(cw._wt(), found.path) is None


def test_pseudo_refs_without_reflogs_keep_valid_and_empty_inputs(worker_worktree):
    found = worker_worktree()
    folder = Path(_own_git_folder(found.path))
    head = _git(found.path, "rev-parse", "HEAD")
    shutil.rmtree(folder / "logs")
    for name in ("ORIG_HEAD", "REBASE_HEAD", "FETCH_HEAD"):
        (folder / name).unlink(missing_ok=True)

    assert history.history_commits(cw._wt(), found.path) == set()
    for name in ("ORIG_HEAD", "REBASE_HEAD", "FETCH_HEAD"):
        (folder / name).write_text("", encoding="utf-8")
    assert history.history_commits(cw._wt(), found.path) == set()
    (folder / "ORIG_HEAD").write_text(f"{head}\n", encoding="utf-8")
    assert history.history_commits(cw._wt(), found.path) == {head}


@pytest.mark.parametrize(
    "plant",
    [_an_option_in_orig_head, _an_abbreviated_name_in_fetch_head, _an_option_in_a_reflog_line],
    ids=lambda plant: plant.__name__[1:],
)
def test_a_history_file_naming_anything_but_a_full_object_name_keeps_the_worktree(
    worker_worktree, plant
):
    """The names go to ``git rev-list`` as arguments, where anything else could read as an option."""
    found = worker_worktree()
    folder = Path(_own_git_folder(found.path))
    head = _git(found.path, "rev-parse", "HEAD")
    (folder / "ORIG_HEAD").write_text(f"{head}\n", encoding="utf-8")
    assert _verdict(found) == (True, "")  # a full name of a commit kept elsewhere
    plant(folder, head)
    assert _verdict(found) == (False, "git could not read its history")


@pytest.mark.parametrize(
    ("answer", "removable"),
    [("--show-ref-format", True), ("files", True), ("reftable", False)],
    ids=["git-before-2.45-echoes-the-option", "files", "reftable"],
)
def test_the_ref_format_answer_decides_whether_history_can_be_read(
    worker_worktree, monkeypatch, answer, removable
):
    """A git that does not know ``--show-ref-format`` prints it back and exits 0."""
    from kiro_crew.dashboard.handlers import worktree as wt

    found = worker_worktree()
    real_run_git = wt._run_git

    def run_git(args, cwd, **kwargs):
        if args == ["rev-parse", "--show-ref-format"]:
            return subprocess.CompletedProcess(args, 0, f"{answer}\n", "")
        return real_run_git(args, cwd, **kwargs)

    monkeypatch.setattr(wt, "_run_git", run_git)
    expected = (True, "") if removable else (False, "git could not read its history")
    assert _verdict(found) == expected


def test_a_commit_a_shared_branch_keeps_lets_the_worktree_go(worker_worktree):
    found = worker_worktree()
    _git(found.path, "switch", "-q", "-c", "kept-elsewhere")
    _commit_in(found.path, "work.txt", "work")
    _git(found.path, "switch", "-q", found.branch)
    assert _verdict(found) == (True, "")


def test_a_git_older_than_2_36_still_proves_a_clean_worktree_disposable(
    worker_worktree, monkeypatch
):
    """Git before 2.36 refuses ``worktree list -z``; the line listing is read instead."""
    found = worker_worktree()
    wt = cw._wt()
    real_git = wt._run_git

    def git_2_34(args, cwd, **kw):
        if args[:2] == ["worktree", "list"] and "-z" in args:
            return subprocess.CompletedProcess(args, 129, "", "error: unknown switch `z'\n")
        if args == ["version"]:
            return subprocess.CompletedProcess(args, 0, "git version 2.34.1\n", "")
        return real_git(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", git_2_34)
    assert _verdict(found) == (True, "")
    _write(os.path.join(found.path, "notes.txt"))
    assert _verdict(found)[0] is False


def _empty_commits_on_a_side_branch(repo: str, count: int) -> list[str]:
    """Empty commits on a shared branch: an operation replaying them changes no file."""
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "side")
    shas = []
    for n in range(count):
        tree = _git(repo, "rev-parse", "HEAD^{tree}")
        parent = shas[-1] if shas else base
        shas.append(_git(repo, "commit-tree", "-m", f"empty {n}", "-p", parent, tree))
    _git(repo, "update-ref", "refs/heads/side", shas[-1])
    return shas


def _paused(path: str, *args: str) -> None:
    """Run a git operation that is expected to stop part way."""
    subprocess.run(
        ["git", *args],
        cwd=path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _an_am_stopped_at_an_empty_patch(repo: str, path: str, tmp: Path) -> None:
    (sha,) = _empty_commits_on_a_side_branch(repo, 1)
    patches = tmp / "patches"
    _git(repo, "format-patch", "--always", "-1", sha, "-o", str(patches))
    _paused(path, "am", "--empty=stop", *sorted(str(p) for p in patches.iterdir()))


def _a_merge_not_yet_committed(repo: str, path: str, _tmp: Path) -> None:
    _empty_commits_on_a_side_branch(repo, 1)
    _paused(path, "merge", "--no-commit", "--no-ff", "side")


def _a_cherry_pick_sequence_stopped(repo: str, path: str, _tmp: Path) -> None:
    first, second = _empty_commits_on_a_side_branch(repo, 2)
    _paused(path, "cherry-pick", first, second)


def _a_revert_stopped_and_its_conflict_put_back(repo: str, path: str, _tmp: Path) -> None:
    # Reverting an empty commit stops with no state, so revert one that conflicts,
    # then put the file back as HEAD has it: status is clean, the revert still paused.
    _git(repo, "switch", "-q", "-c", "side")
    _commit_in(repo, "README.md", "second")
    _commit_in(repo, "README.md", "third")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "-q", "-")
    _paused(path, "revert", "--no-edit", sha)
    _git(path, "checkout", "HEAD", "--", "README.md")


def _a_rebase_stopped_at_a_break(_repo: str, path: str, _tmp: Path) -> None:
    _paused(path, "-c", "sequence.editor=sh -c 'echo break > \"$1\"' -", "rebase", "-i", "HEAD")


def _a_bisect_started(_repo: str, path: str, _tmp: Path) -> None:
    _git(path, "bisect", "start")


@pytest.mark.parametrize(
    "pause",
    [
        _an_am_stopped_at_an_empty_patch,
        _a_merge_not_yet_committed,
        _a_cherry_pick_sequence_stopped,
        _a_revert_stopped_and_its_conflict_put_back,
        _a_rebase_stopped_at_a_break,
        _a_bisect_started,
    ],
    ids=lambda pause: pause.__name__[1:],
)
def test_a_paused_git_operation_keeps_the_worktree(repo, worker_worktree, tmp_path, pause):
    """Its state lives in the worktree's own git folder and shows nowhere in ``status``.

    A paused rebase has also detached HEAD, which keeps the worktree by itself.
    """
    found = worker_worktree()
    pause(repo, found.path, tmp_path)
    assert _git(found.path, "status", "--porcelain", "--untracked-files=all") == ""
    removable, why = _verdict(found)
    assert not removable
    detached = pause is _a_rebase_stopped_at_a_break and why == "its HEAD is detached"
    assert detached or why.startswith("its own git folder holds "), why


def test_an_unknown_file_in_the_worktrees_own_git_folder_keeps_it(worker_worktree):
    """What git may add there later is not known to be safe, so the worktree stays."""
    found = worker_worktree()
    _write(os.path.join(_own_git_folder(found.path), "NEW_STATE"), "state a later git keeps\n")
    assert _verdict(found) == (
        False,
        "its own git folder holds NEW_STATE, not known to be safe to remove",
    )


@pytest.mark.parametrize(
    "lock",
    [
        os.path.join("refs", "worktree", "checkpoint.lock"),
        os.path.join("refs", "bisect", "bad.lock"),
        os.path.join("logs", "refs", "worktree", "checkpoint.lock"),
    ],
)
def test_a_ref_write_git_did_not_finish_keeps_the_worktree(worker_worktree, lock):
    """A killed ``update-ref`` leaves its ``.lock``, which no ref read lists."""
    found = worker_worktree()
    head = _git(found.path, "rev-parse", "HEAD")
    _write(os.path.join(_own_git_folder(found.path), lock), f"{head}\n")
    assert _verdict(found) == (
        False,
        f"its own git folder holds {lock}, a ref write git did not finish",
    )


def test_a_junction_in_the_worktrees_own_git_folder_keeps_it(worker_worktree, monkeypatch):
    """A Windows junction is not an ``os.path.islink``, so the git-folder walk reads it
    with ``is_link_or_junction`` and keeps the worktree rather than following it out."""
    found = worker_worktree()
    planted = os.path.join(_own_git_folder(found.path), "logs-junction")
    os.mkdir(planted)
    real = disposable.is_link_or_junction
    monkeypatch.setattr(
        disposable,
        "is_link_or_junction",
        lambda path: os.path.realpath(path) == os.path.realpath(planted) or real(path),
    )
    assert _verdict(found) == (
        False,
        "its own git folder holds logs-junction, not known to be safe to remove",
    )


def test_what_normal_use_leaves_in_the_worktrees_own_git_folder_lets_it_go(repo, worker_worktree):
    """A commit, checkout and fetch, a sparse checkout set and disabled: all safe."""
    found = worker_worktree()
    _git(found.path, "checkout", "-q", "-b", "side")
    _commit_in(found.path, "README.md", "a change")
    _git(found.path, "fetch", "-q", repo)
    _git(found.path, "sparse-checkout", "set", "--no-cone", "/README.md")
    _git(found.path, "sparse-checkout", "disable")
    _git(found.path, "switch", "-q", found.branch)
    _git(found.path, "branch", "-q", "-D", "side")
    _git(found.path, "reflog", "expire", "--expire=now", "--all")
    removable, why = _verdict(found)
    assert removable, why


@pytest.mark.skipif(os.name == "nt", reason="needs a symlink an unprivileged user can make")
def test_a_link_in_the_worktrees_own_reflogs_keeps_it_and_is_never_read(repo, worker_worktree):
    """A link planted under ``logs/refs/`` with no ref of its own: kept, its target never opened."""
    found = worker_worktree()
    head = _git(found.path, "rev-parse", "HEAD")
    secret = Path(repo).parent / "credentials"
    # Shaped like a reflog entry naming a commit kept elsewhere: read through the link,
    # it would add nothing that keeps the worktree, so the removal would go ahead.
    secret.write_text(f"{head} {head} a <a@b> 0 +0000\tcheckout\n", encoding="utf-8")
    planted = Path(_own_git_folder(found.path), "logs", "refs", "worktree", "planted")
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.symlink_to(secret)
    target = os.stat(secret)
    opened: list[tuple[int, int]] = []
    real_open = os.open

    def watched(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)  # a refused open raises and records nothing
        st = os.fstat(fd)
        opened.append((st.st_dev, st.st_ino))
        return fd

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(os, "open", watched)
        verdict = _verdict(found)
    assert verdict == (False, "git could not read its history")
    assert opened  # the watch saw the gateway's own opens
    assert (target.st_dev, target.st_ino) not in opened


def _passthrough_spawn_keeping_env(argv, mode="standard", *, env=None, **_kw):
    """``_passthrough_spawn``, but git gets the environment the real scrub starts from,
    so it speaks the language that environment names."""
    return list(argv), dict(os.environ if env is None else env), None


#: A ``git`` that words the unreadable-folder warning in German unless the C locale is
#: asked for, as git does when its German messages are installed; most CI hosts lack them.
_GERMAN_GIT = """\
#!{python}
import os, subprocess, sys
done = subprocess.run([{git!r}, *sys.argv[1:]], stderr=subprocess.PIPE)
err = done.stderr
if os.environ.get("LC_ALL") != "C":
    err = err.replace(b"could not open directory", b"konnte Verzeichnis nicht \\xc3\\xb6ffnen")
sys.stderr.buffer.write(err)
sys.exit(done.returncode)
"""


def _git_speaking_german(folder: Path) -> str:
    """A ``git`` on a folder to put first on ``PATH``; the folder is returned."""
    real = shutil.which("git")
    assert real, "the test needs git"
    folder.mkdir()
    script = folder / "git"
    script.write_text(_GERMAN_GIT.format(python=sys.executable, git=real), encoding="utf-8")
    script.chmod(stat.S_IRWXU)
    return str(folder)


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a POSIX permission bit that the user cannot read past",
)
@pytest.mark.parametrize("in_german", [False, True], ids=["english", "german"])
def test_a_folder_git_cannot_read_keeps_the_worktree(
    worker_worktree, monkeypatch, tmp_path, in_german
):
    """``status`` only warns about it, exits 0 and lists nothing inside it, and words
    that warning in the user's language unless it runs in the C locale."""
    from kiro_crew.dashboard.handlers import worktree as wt

    for name in ("LC_ALL", "LC_MESSAGES", "LANGUAGE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    if in_german:
        german = _git_speaking_german(tmp_path / "german-git")
        monkeypatch.setenv("PATH", german + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setattr(wt, "sandboxed_spawn_argv", _passthrough_spawn_keeping_env)
    found = worker_worktree()
    private = os.path.join(found.path, "private")
    _write(os.path.join(private, "notes.txt"))
    os.chmod(private, 0)
    try:
        verdict = _verdict(found)
    finally:
        os.chmod(private, stat.S_IRWXU)
    assert verdict == (False, "it holds a folder git cannot read")
    with open(os.path.join(private, "notes.txt"), encoding="utf-8") as fh:
        assert fh.read() == "unsaved work\n"


def _ignored_by_info_exclude(repo: str, path: str) -> None:
    _write(os.path.join(repo, ".git", "info", "exclude"), "notes.txt\n")
    _write(os.path.join(path, "notes.txt"))


def _ignored_by_a_global_excludes_file(repo: str, path: str) -> None:
    excludes = os.path.join(os.path.dirname(repo), "global-excludes")
    _write(excludes, "notes.txt\n")
    _git(repo, "config", "core.excludesFile", excludes)
    _write(os.path.join(path, "notes.txt"))


def _a_nested_repository(_repo: str, path: str) -> None:
    _init(Path(path) / "nested")


def _a_nested_repository_that_ignores_everything(_repo: str, path: str) -> None:
    nested = Path(path) / "nested"
    _init(nested)
    _write(str(nested / "work.txt"))
    _write(str(nested / ".gitignore"), "*\n")


def _a_file_differing_from_a_tracked_one_only_in_case(repo: str, path: str) -> None:
    # With core.ignoreCase on, status folds A.md onto the tracked a.md and lists nothing.
    _git(repo, "config", "core.ignoreCase", "true")
    _write(os.path.join(path, "docs", "A.md"))


@pytest.mark.parametrize(
    "make_state",
    [
        _ignored_by_info_exclude,
        _ignored_by_a_global_excludes_file,
        _a_nested_repository,
        _a_nested_repository_that_ignores_everything,
        _a_file_differing_from_a_tracked_one_only_in_case,
    ],
)
def test_data_status_shows_keeps_the_worktree(repo, worker_worktree, make_state):
    """Ignored files from any source and a nested repository hold data."""
    found = worker_worktree()
    make_state(repo, found.path)
    removable, why = _verdict(found)
    assert not removable and why.startswith("it holds changed, untracked or ignored files")


def _a_commit_on_a_branch_reset_away(path: str, branch: str) -> None:
    _git(path, "switch", "-q", "-c", "reset-away")
    base = _git(path, "rev-parse", "HEAD")
    _commit_in(path, "work.txt", "work")
    _git(path, "reset", "-q", "--hard", base)
    _git(path, "switch", "-q", branch)


def _a_stash(path: str, _branch: str) -> None:
    _write(os.path.join(path, "docs", "a.md"))
    _git(path, "stash", "-q")


def _a_tag(path: str, _branch: str) -> None:
    _git(path, "tag", "made-here")


def _an_empty_folder(path: str, _branch: str) -> None:
    os.mkdir(os.path.join(path, "empty"))


@pytest.mark.parametrize(
    "make_state", [_a_commit_on_a_branch_reset_away, _a_stash, _a_tag, _an_empty_folder]
)
def test_what_survives_the_removal_lets_the_worktree_go(worker_worktree, make_state):
    """Shared refs and reflogs (a branch's, a stash, a tag) outlive it, and an empty folder holds nothing."""
    found = worker_worktree()
    make_state(found.path, found.branch)
    assert _verdict(found) == (True, "")


@pytest.mark.skipif(os.name == "nt", reason="the chmod below needs a filesystem that keeps the bit")
@pytest.mark.parametrize("bit_kept", [False, True], ids=["bit-not-kept", "bit-kept"])
def test_the_executable_bit_is_checked_only_where_the_filesystem_keeps_it(
    worker_worktree, monkeypatch, bit_kept
):
    """Where it keeps none, every file reads as executable and git set ``core.fileMode=false``.

    Forcing the bit's check on there would list every tracked file as changed and
    keep the worktree for good, so the status read leaves that setting alone. Where
    the bit is kept, a chmod the setting hides still keeps the worktree.
    """
    found = worker_worktree()
    _git(found.path, "config", "core.fileMode", "false")
    for name in _git(found.path, "ls-files", "-z").split("\0"):
        tracked = os.path.join(found.path, name)
        if name and os.path.isfile(tracked):
            os.chmod(tracked, os.stat(tracked).st_mode | stat.S_IXUSR)
    assert _git(found.path, "status", "--porcelain") == ""  # the setting hides the chmod
    monkeypatch.setattr(disposable, "_exec_bit_kept", lambda _folder: bit_kept)
    removable, why = _verdict(found)
    if bit_kept:
        assert not removable and "README.md" in why
    else:
        assert (removable, why) == (True, "")


@pytest.mark.skipif(os.name == "nt", reason="the chmod below needs a filesystem that keeps the bit")
def test_the_executable_bit_is_asked_of_the_checkout_not_of_the_repository(
    worker_worktree, monkeypatch
):
    """The repository on a mount that keeps no bit, the worktree on one that keeps it.

    Git turned ``core.fileMode`` off where the repository is, and the worktree's own
    git folder sits there too; the checkout's filesystem keeps the bit, so a chmod
    made in the worktree is a change that keeps it.
    """
    found = worker_worktree()
    _git(found.path, "config", "core.fileMode", "false")
    tracked = os.path.join(found.path, "README.md")
    os.chmod(tracked, os.stat(tracked).st_mode | stat.S_IXUSR)
    assert _git(found.path, "status", "--porcelain") == ""  # the setting hides the chmod
    checkout = os.path.realpath(found.path)
    monkeypatch.setattr(
        disposable, "_exec_bit_kept", lambda folder: os.path.realpath(folder) == checkout
    )
    removable, why = _verdict(found)
    assert not removable and "README.md" in why


def test_the_executable_bit_probe_leaves_nothing_behind(tmp_path):
    """Asked of the folder's own filesystem, as git asks it at clone; a writable
    folder answers whether the bit takes, and one the probe cannot run in (a
    missing folder) is indeterminate (``None``), which keeps the worktree."""
    assert disposable._exec_bit_kept(str(tmp_path)) is (os.name != "nt")
    assert os.listdir(tmp_path) == []
    assert disposable._exec_bit_kept(str(tmp_path / "missing")) is None


def test_a_link_above_the_bots_folder_is_never_followed(repo, tmp_path, edition_runtime):
    """``<workspace>/worktrees`` replaced by a link: a worker's close removes nothing through it."""
    edition_runtime(_PerWorker())
    ws = tmp_path / "ws-atlas"
    own = cw.ensure("atlas", str(ws), repo, worker="w1")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.replace(ws / "worktrees", elsewhere / "worktrees")
    os.symlink(elsewhere / "worktrees", ws / "worktrees")
    assert cw.remove_worker_worktrees(str(ws), "atlas", "w1") == ([], [])
    assert os.path.isfile(os.path.join(own.path, "README.md"))


def test_a_failed_executable_bit_probe_keeps_the_worktree(worker_worktree, monkeypatch):
    """A probe that cannot run must keep the worktree, never drop the core.fileMode
    override and let an executable-bit change the repository hides with
    core.fileMode=false read as clean and be removed."""

    def _refuse(*args, **kwargs):
        raise OSError("no space left on device")

    found = worker_worktree()
    monkeypatch.setattr(disposable.tempfile, "mkstemp", _refuse)
    assert disposable._exec_bit_kept(found.path) is None  # the probe cannot run
    removable, why = _verdict(found)
    assert not removable and "executable bit" in why


def test_a_symlink_where_a_submodule_folder_belongs_is_never_followed(
    repo, worker_worktree, tmp_path
):
    """A worker that points a submodule's folder at another path must not have it
    followed: it is kept as retained state, so the keep/remove outcome never
    reflects whether the target (which may be a masked path) holds anything."""
    _commit_a_submodule(repo)
    found = worker_worktree()
    sub = os.path.join(found.path, "sub")
    empty_target = tmp_path / "masked-empty"
    empty_target.mkdir()  # an EMPTY target: following the link would judge it removable
    os.rmdir(sub)  # git worktree add leaves the submodule folder empty
    os.symlink(empty_target, sub)
    assert _verdict(found) == (False, "it holds files in a submodule folder (sub)")
