"""A ``git worktree add`` killed partway is never treated as a real worktree.

A SIGKILL between git's ``initializing`` lock and its lifting leaves the lock, the claimed branch,
a half tree and ``index.lock`` (read by nothing here), no receipt: the route answers 409
``worktree_unfinished``, a Slack bind settles on it, nothing is removed. Real git throughout."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from pathlib import Path

import pytest
from path_identity import same_path
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.handlers import worktree as wt
from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers
from kiro_crew.slack.code_channels.workspace import git_ops
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

BRANCH, ORIGIN = "feat/x", "refs/remotes/origin/HEAD"
CHANNEL_BRANCH = "slack/fix-the-widget-c0ffee12"
TEAM, CHANNEL = "T0TEAM", "C0CHANNEL"
FILES = ("a.txt", "b.txt", "c.txt")


def _passthrough_spawn(argv, mode="standard", **kw):
    return list(argv), dict(os.environ), None


@pytest.fixture(autouse=True)
def _no_sandbox(_floor_monkeypatch):
    for module in (wt, git_ops):
        _floor_monkeypatch.setattr(module, "sandboxed_spawn_argv", _passthrough_spawn)
        _floor_monkeypatch.setattr(
            module, "config_hook_disable_args_sandboxed", lambda *_a, **_kw: []
        )


def _git(cwd: str, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_fixture_git_env(),
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout


@pytest.fixture
def root(tmp_path) -> str:
    """A repository on ``main`` with one commit of a few files, by its real path."""
    repo = tmp_path / "proj"
    repo.mkdir()
    _git(str(repo), "init", "-q", "-b", "main")
    _git(str(repo), "config", "gc.auto", "0")
    for name in FILES:
        (repo / name).write_bytes(f"{name}\n".encode())
    _git(str(repo), "add", ".")
    _git(str(repo), "commit", "-q", "-m", "init")
    return os.path.realpath(repo)


def _claimed_tree(root: str, branch: str, *, checkout: bool, base: str = "HEAD") -> str:
    """``branch`` claimed at ``base`` as the route claims it, registered at the route's folder."""
    dest = git_ops.channel_destination(root, branch)
    _git(root, "update-ref", f"refs/heads/{branch}", base, "")
    _git(root, "worktree", "add", *([] if checkout else ["--no-checkout"]), dest, branch)
    return dest


def _killed_add(
    root: str, branch: str, reason: str | None = wt._GIT_ADD_LOCK_REASON, base: str = "HEAD"
) -> str:
    """What a killed add of ``branch`` leaves; ``reason`` ``""`` is a lock with none, None none."""
    dest = _claimed_tree(root, branch, checkout=False, base=base)
    if reason is not None:
        _git(root, "worktree", "lock", *(["--reason", reason] if reason else []), dest)
    Path(dest, FILES[0]).write_bytes(_git(root, "cat-file", "blob", f"HEAD:{FILES[0]}"))
    return dest


def _state(root: str, dest: str, branch: str) -> tuple[list[str], str, str]:
    """What a refusal leaves as it was: the tree's files, git's worktree records and the tip."""
    files = sorted(str(p.relative_to(dest)) for p in Path(dest).rglob("*") if not p.is_dir())
    listing = _git(root, "worktree", "list", "--porcelain").decode()
    return files, listing, _git(root, "rev-parse", f"refs/heads/{branch}").decode()


def _unfinished(root: str, dest: str, branch: str, base: str = "HEAD", safe: bool = False) -> dict:
    """The refusal: ``base``'s ref transaction first, or, ``safe``, git's ``branch -d`` last."""
    tip = _git(root, "rev-parse", f"refs/heads/{branch}").decode().strip()
    git, at = f"git -C {shlex.quote(root)}", _git(root, "rev-parse", base).decode().strip()
    steps = [f"`{git} worktree {v} {shlex.quote(dest)}`" for v in ("unlock", "remove --force")]
    edits = f"'verify %s %s\\ndelete %s %s\\n' {base} {at} refs/heads/{branch} {tip}"
    note = (
        f" The first deletes the branch only while {base} is at the commit read here, so after"
        " any move, even forward, it deletes nothing (trying again prints it anew), as it does"
        " outside a POSIX shell (no printf, or Windows PowerShell 5.1's CRLF line ends)."
    )
    drop = f"`printf {edits} | {git} update-ref --stdin`"
    steps, note = ([*steps, f"`{git} branch -d {branch}`"], "") if safe else ([drop, *steps], note)
    return {
        "error": (
            f"The worktree for {branch} at {dest} is left over from a `git worktree add` that "
            f"did not finish. If nothing in it is yours, run {steps[0]}, {steps[1]} and "
            f"{steps[2]} in that order, stopping at any that fails, then try again.{note}"
        ),
        "code": "worktree_unfinished",
    }


def _paste(command: str) -> int:
    """The exit status a POSIX shell gives ``command``, its quoting and one ``|`` included."""
    words, fed = shlex.split(command), None
    if words[0] == "printf":  # its ``%s`` and ``\n``, so a host without printf runs it too
        cut = words.index("|")
        fed = (words[1].replace("\\n", "\n") % tuple(words[2:cut])).encode()
        words = words[cut + 1 :]
    return subprocess.run(
        words, input=fed, env=_fixture_git_env(), capture_output=True, timeout=FALLBACK_TIMEOUT_SECS
    ).returncode


def test_every_retry_over_an_add_killed_partway_is_refused_as_unfinished(root):
    dest = _killed_add(root, BRANCH)
    before = _state(root, dest, BRANCH)
    for _attempt in range(2):
        assert wt._create_worktree_sync(root, BRANCH) == (_unfinished(root, dest, BRANCH), 409)
    assert _state(root, dest, BRANCH) == before


@pytest.mark.parametrize("base", ["HEAD", ORIGIN], ids=["head", "origin"])
def test_the_refusals_three_commands_clear_the_leftover_for_the_next_create(root, base):
    """Pasted in order they clear it for a create, also from an ``origin/HEAD`` HEAD lacks."""
    if base != "HEAD":
        tree = _git(root, "rev-parse", "HEAD^{tree}").decode().strip()
        ahead = _git(root, "commit-tree", tree, "-p", "HEAD", "-m", "fetched").decode().strip()
        _git(root, "update-ref", "refs/remotes/origin/main", ahead)
        _git(root, "symbolic-ref", ORIGIN, "refs/remotes/origin/main")
    dest = _killed_add(root, BRANCH, base=base)
    payload, status = wt._create_worktree_sync(root, BRANCH)
    assert (payload, status) == (_unfinished(root, dest, BRANCH, base=base), 409)
    commands = re.findall(r"`((?:printf|git -C) [^`]+)`", payload["error"])
    assert [_paste(command) for command in commands] == [0, 0, 0]
    made = {"ok": True, "path": dest, "branch": BRANCH, "base": base, "reused": False}
    assert wt._create_worktree_sync(root, BRANCH) == (made, 200)
    assert sorted(os.listdir(dest)) == sorted([".git", *FILES])


def test_a_branch_holding_commits_of_its_own_gets_gits_safe_delete(root):
    """Where the base lacks the tip (a channel's kept commits), git refuses the ``branch -d``."""
    dest = _killed_add(root, BRANCH)
    tree = _git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    own = _git(root, "commit-tree", tree, "-p", "HEAD", "-m", "own").decode().strip()
    _git(root, "update-ref", f"refs/heads/{BRANCH}", own)
    payload, status = wt._create_worktree_sync(root, BRANCH)
    assert (payload, status) == (_unfinished(root, dest, BRANCH, safe=True), 409)
    commands = re.findall(r"`((?:printf|git -C) [^`]+)`", payload["error"])
    assert [_paste(command) != 0 for command in commands] == [False, False, True]
    assert _git(root, "rev-parse", f"refs/heads/{BRANCH}").decode().strip() == own


@pytest.mark.parametrize("move", ["forward", "off", "locked"])
def test_a_base_moved_since_the_refusal_keeps_the_branch_for_a_new_refusal(root, move):
    """``origin/HEAD`` moved on, moved off a tip HEAD lacks (a forced fetch), or locked by a fetch
    moving it: the first command deletes nothing, and the tree is refused anew for where it is."""
    tree = _git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    ahead = _git(root, "commit-tree", tree, "-p", "HEAD", "-m", "fetched").decode().strip()
    _git(root, "update-ref", "refs/remotes/origin/main", ahead)
    _git(root, "symbolic-ref", ORIGIN, "refs/remotes/origin/main")
    dest = _killed_add(root, BRANCH, base=ORIGIN)
    payload, status = wt._create_worktree_sync(root, BRANCH)
    assert (payload, status) == (_unfinished(root, dest, BRANCH, base=ORIGIN), 409)
    parent = ["-p", ahead] if move == "forward" else []
    moved = _git(root, "commit-tree", tree, *parent, "-m", move).decode().strip()
    if move == "locked":
        Path(root, ".git", "refs", "remotes", "origin", "main.lock").write_bytes(b"")
    else:
        _git(root, "update-ref", "refs/remotes/origin/main", moved)
    assert _paste(re.findall(r"`(printf [^`]+)`", payload["error"])[0]) != 0
    assert _git(root, "rev-parse", f"refs/heads/{BRANCH}").decode().strip() == ahead
    again = _unfinished(root, dest, BRANCH, base=ORIGIN, safe=move == "off")
    assert wt._create_worktree_sync(root, BRANCH) == (again, 409)


def test_a_stale_receipt_beside_gits_add_lock_leaves_the_tree_unfinished(root, monkeypatch):
    """The receipt gate runs first; one that vouches for nothing (past its age) is dropped."""
    monkeypatch.setattr(leftovers, "birth_time", lambda info, **kw: float(info.st_ino))
    dest = _killed_add(root, BRANCH)
    tip = _git(root, "rev-parse", f"refs/heads/{BRANCH}").decode().strip()
    aged = time.time() - leftovers.RECEIPT_MAX_AGE_S - 60
    made = leftovers.dir_identity(dest)
    assert made is not None
    leftovers.write_receipt(root, BRANCH, dest, made, now=aged, branch_tip=tip)
    assert leftovers.has_receipt(root, dest)
    before = _state(root, dest, BRANCH)
    assert wt._create_worktree_sync(root, BRANCH) == (_unfinished(root, dest, BRANCH), 409)
    assert _state(root, dest, BRANCH) == before
    assert not leftovers.has_receipt(root, dest)


def test_a_receipt_that_vouches_for_the_locked_tree_still_reclaims_it_first(root, monkeypatch):
    """A timed-out add's refused delete leaves this lock and a receipt: the reclaim runs first."""
    monkeypatch.setattr(leftovers, "birth_time", lambda info, **kw: float(info.st_ino))
    dest = _killed_add(root, BRANCH)
    tip = _git(root, "rev-parse", f"refs/heads/{BRANCH}").decode().strip()
    made = leftovers.dir_identity(dest)
    assert made is not None
    leftovers.write_receipt(root, BRANCH, dest, made, now=time.time(), branch_tip=tip)
    kept = {"error": f"Branch already exists: {BRANCH}"}
    assert wt._create_worktree_sync(root, BRANCH) == (kept, 409)
    assert not os.path.lexists(dest)
    out = _git(root, "worktree", "list", "--porcelain").decode().split("\n")
    listed = [x.removeprefix("worktree ") for x in out if x.startswith("worktree ")]
    assert not any(same_path(p, dest) for p in listed)
    assert not leftovers.has_receipt(root, dest)


@pytest.mark.parametrize("reason", ["kept by hand", "", None], ids=["other", "no-reason", "none"])
def test_a_half_checked_out_tree_without_gits_add_lock_is_judged_in_use(root, reason):
    dest = _killed_add(root, BRANCH, reason)
    before = _state(root, dest, BRANCH)
    payload, status = wt._create_worktree_sync(root, BRANCH)
    assert (status, payload["code"]) == (409, "worktree_in_use")
    assert "(it has uncommitted changes)" in payload["error"]
    assert _state(root, dest, BRANCH) == before


def test_a_finished_tree_someone_locked_is_still_reused(root):
    dest = _claimed_tree(root, BRANCH, checkout=True)
    _git(root, "worktree", "lock", "--reason", "kept by hand", dest)
    reused = {"ok": True, "path": dest, "branch": BRANCH, "base": "", "reused": True}
    assert wt._create_worktree_sync(root, BRANCH) == (reused, 200)


def test_a_finished_tree_holding_a_sessions_work_is_still_in_use(root):
    dest = _claimed_tree(root, BRANCH, checkout=True)
    Path(dest, FILES[0]).write_bytes(b"a session's edit\n")
    payload, status = wt._create_worktree_sync(root, BRANCH)
    assert (status, payload["code"]) == (409, "worktree_in_use")


def test_an_unfinished_tree_another_branch_holds_is_someone_elses(root):
    dest = _killed_add(root, "fix/x")  # the same derived folder as feat/x
    before = _state(root, dest, "fix/x")
    taken = {"error": f"Directory already exists: {dest}"}
    assert wt._create_worktree_sync(root, BRANCH) == (taken, 409)
    assert _state(root, dest, "fix/x") == before


def test_a_bind_over_an_add_killed_partway_is_refused_and_never_adopted(root):
    dest = _killed_add(root, CHANNEL_BRANCH)
    before = _state(root, dest, CHANNEL_BRANCH)
    made = git_ops.create_or_adopt_worktree(root, CHANNEL_BRANCH)
    assert isinstance(made, git_ops.WorktreeRefused)
    assert made == _unfinished(root, dest, CHANNEL_BRANCH)["error"][:300]
    assert _state(root, dest, CHANNEL_BRANCH) == before


@pytest.mark.parametrize(("reason", "found"), [(wt._GIT_ADD_LOCK_REASON, False), ("kept", True)])
def test_the_channel_tree_lookup_passes_over_only_gits_add_lock(root, reason, found):
    dest = _killed_add(root, CHANNEL_BRANCH, reason)
    expected = wt._norm_path(dest) if found else None
    assert git_ops._registered_path_for(root, CHANNEL_BRANCH) == expected


def test_a_finished_channel_tree_with_uncommitted_work_is_still_adopted(root):
    dest = _claimed_tree(root, CHANNEL_BRANCH, checkout=True)
    Path(dest, FILES[0]).write_bytes(b"a session's edit\n")
    made = git_ops.create_or_adopt_worktree(root, CHANNEL_BRANCH)
    assert isinstance(made, git_ops.CreatedWorktree)
    assert (wt._norm_path(made.path), made.adopted) == (wt._norm_path(dest), True)


def test_a_confirmed_channel_tree_an_add_killed_partway_left_is_refused(root):
    """The confirmation reads only the registration; the adoption gives the route's refusal."""
    branch = git_ops.channel_branch("Fix the widget", TEAM, CHANNEL)
    dest = _killed_add(root, branch)
    assert git_ops.is_channel_worktree(root, dest, branch, TEAM, CHANNEL)
    before = _state(root, dest, branch)
    made = git_ops.adopt_confirmed_worktree(root, dest, branch)
    assert isinstance(made, git_ops.WorktreeRefused)
    assert made == _unfinished(root, dest, branch)["error"][:300]
    assert _state(root, dest, branch) == before


def test_a_confirmed_channel_tree_whose_lock_cannot_be_read_is_not_adopted(root, monkeypatch):
    """Without git's listing nothing shows the add: git's failure is a plain, retried reason."""
    branch = git_ops.channel_branch("Fix the widget", TEAM, CHANNEL)
    dest = _killed_add(root, branch)
    assert git_ops.is_channel_worktree(root, dest, branch, TEAM, CHANNEL)
    monkeypatch.setattr(wt, "_worktree_records", lambda _root: wt._WORKTREE_LIST_FAILED)
    made = git_ops.adopt_confirmed_worktree(root, dest, branch)
    assert (made, type(made)) == (wt._WORKTREE_LIST_FAILED, str)


def test_the_channel_tree_lookup_passes_over_a_tree_whose_lock_cannot_be_read(root, monkeypatch):
    _killed_add(root, CHANNEL_BRANCH, "kept")
    listed, reads = wt._worktree_records, []

    def listing(top):  # the lookup's listing, then the lock's, which fails
        reads.append(top)
        return listed(top) if len(reads) == 1 else wt._WORKTREE_LIST_FAILED

    monkeypatch.setattr(wt, "_worktree_records", listing)
    assert git_ops._registered_path_for(root, CHANNEL_BRANCH) is None
    assert len(reads) == 2


@pytest.mark.parametrize("reason", ["kept", wt._WORKTREE_LIST_FAILED], ids=["kept", "failure-text"])
def test_a_finished_confirmed_channel_tree_someone_locked_is_still_adopted(root, reason):
    branch = git_ops.channel_branch("Fix the widget", TEAM, CHANNEL)
    dest = _claimed_tree(root, branch, checkout=True)
    _git(root, "worktree", "lock", "--reason", reason, dest)
    made = git_ops.adopt_confirmed_worktree(root, dest, branch)
    assert isinstance(made, git_ops.CreatedWorktree)
    assert (made.path, made.adopted) == (dest, True)
