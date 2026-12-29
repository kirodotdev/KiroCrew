"""A failed worktree create whose tree the cleanup could not delete must not
block every retry with 409 "Directory already exists".

On Windows a file in the new tree held open without delete sharing (a scanner,
the search indexer) makes ``rmtree_force`` leave the folder. The branch and the
registration are gone, so nothing proved the folder was this route's own and the
next create for the same branch refused it as someone else's directory.

The proof is a receipt in a crew-home leaf every sandbox seals read-only, never a
file in the tree (repository content) nor an ordinary data-home file (writable
from inside the agent sandbox). It names the directory this request's ``mkdir``
made, by the identity read at that moment.

Nothing here runs git: ``_run_git`` is a canned stand-in. The held file is real:
on Windows a file in the tree is kept open (CPython opens without delete
sharing), elsewhere a subdirectory is made unreadable, which the pinned walk
refuses to scan. A filesystem with no directory birth time writes no receipt, so
the tests pin one from the inode through the ``birth_time`` seam; one test
covers the filesystem without, and one reads the real one. ``KIROCREW_HOME`` is the per-test home conftest
pins. Style follows ``test_dashboard_worktree_coverage.py``.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers import worktree as wt
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LEFTOVERS = "kiro_crew.dashboard.handlers.worktree_leftovers"


class _Leftovers:
    """``worktree_leftovers`` resolved at use, so the module's absence (the fix
    reverted under prove.py) fails the tests that need it rather than collection."""

    def __getattr__(self, name):
        return getattr(importlib.import_module(_LEFTOVERS), name)


lo = _Leftovers()

BRANCH = "feat/x"
FILE_STAMP_NS = 1_700_000_000_125_000_000


def _proc(args, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(list(args), returncode, stdout, stderr)


def _dangling_dir_link(tmp_path: Path, link: str) -> None:
    """A link at ``link`` whose target is gone: made to a directory, then that
    directory is removed, since a junction cannot be created to nothing. (A
    junction holds no handle on its target, so the ``rmdir`` goes through.)
    ``make_dir_link`` is a symlink, or on Windows a junction, which needs no
    privilege, so the Windows lane runs the link tests instead of skipping."""
    gone = tmp_path / "nowhere"
    gone.mkdir()
    make_dir_link(Path(link), gone)
    gone.rmdir()


class _Holder:
    """Keeps ``<dest>/hold`` undeletable the way the platform refuses a delete.

    On Windows a file in it is held open without delete sharing. On POSIX the
    directory is made read-only (listable, not writable), so its entry cannot be
    unlinked while everything in it can still be read: the stand-in keeps the
    tree readable, as the Windows hold does, so the receipt's snapshot sees it.
    """

    def __init__(self, dest: str) -> None:
        self.dir = os.path.join(dest, "hold")
        self.handle: object | None = None
        self.mtime_ns = FILE_STAMP_NS

    def hold(self) -> None:
        if not platform_compat.IS_WINDOWS and os.geteuid() == 0:
            pytest.skip("root ignores directory modes, so nothing here can be held")
        os.makedirs(self.dir, exist_ok=True)
        with open(os.path.join(self.dir, "keep.txt"), "w", encoding="utf-8") as fh:
            fh.write("held\n")
        os.utime(os.path.join(self.dir, "keep.txt"), ns=(self.mtime_ns, self.mtime_ns))
        if platform_compat.IS_WINDOWS:
            self.handle = open(os.path.join(self.dir, "keep.txt"), encoding="utf-8")
        else:
            os.chmod(self.dir, stat.S_IRUSR | stat.S_IXUSR)

    def release(self) -> None:
        if self.handle is not None:
            self.handle.close()  # type: ignore[attr-defined]
            self.handle = None
        elif os.path.isdir(self.dir):
            os.chmod(self.dir, stat.S_IRWXU)


@pytest.fixture
def env(monkeypatch, tmp_path):
    """The seams ``_create_worktree_sync`` and the REAL ``_cleanup_partial`` use.

    ``add`` is what ``git worktree add`` answers; the default is the failure that
    starts the bug. ``worktree remove`` answers 0 and drops the path from the
    canned listing (``registered``) but removes no files, which is what sends the
    cleanup to the real delete. ``held`` makes the checkout leave an undeletable
    entry behind. The branch ref never resolves, as after the cleanup deleted it.
    """
    root = tmp_path / "proj"
    root.mkdir()
    state = SimpleNamespace(
        root=str(root),
        dest=str(tmp_path / "proj-wt-x"),
        registered={},
        add=(1, "", "fatal: injected checkout failure\n"),
        held=False,
    )
    state.holder = _Holder(state.dest)
    monkeypatch.setattr(wt, "_checkout_filter", lambda r: "")
    monkeypatch.setattr(wt, "_worktree_branches", lambda r: state.registered)
    monkeypatch.setattr(wt, "_resolve_base_ref", lambda r: "HEAD")
    monkeypatch.setattr(
        wt, "_resolve_commit", lambda r, ref: "" if ref.startswith("refs/heads/") else "c0ffee"
    )
    monkeypatch.setattr(wt, "_claim_branch", lambda r, b, s: True)
    monkeypatch.setattr(f"{_LEFTOVERS}.birth_time", lambda info, **kw: float(info.st_ino))

    def fake_run(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            with open(os.path.join(args[2], "a.txt"), "w", encoding="utf-8") as fh:
                fh.write("written before the failure\n")
            os.utime(os.path.join(args[2], "a.txt"), ns=(FILE_STAMP_NS, FILE_STAMP_NS))
            if state.held:
                state.holder.hold()
            return _proc(args, *state.add)
        if args[:2] == ["worktree", "remove"]:
            state.registered.pop(wt._norm_path(args[-1]), None)
        return _proc(args)

    monkeypatch.setattr(wt, "_run_git", fake_run)
    yield state
    state.holder.release()


def _receipt(env):
    return lo.receipt_path(env.root, env.dest)


def _edit_receipt(env, **changes) -> None:
    data = json.loads(_receipt(env).read_text(encoding="utf-8"))
    data.update(changes)
    _receipt(env).write_text(json.dumps(data), encoding="utf-8")


def _leftover(env, branch: str = BRANCH, *, held: bool = True) -> None:
    """What a failed create left behind: an entry it could not delete, and the receipt."""
    os.mkdir(env.dest)
    made = lo.dir_identity(env.dest)
    with open(os.path.join(env.dest, "a.txt"), "w", encoding="utf-8") as fh:
        fh.write("held open\n")
    os.utime(os.path.join(env.dest, "a.txt"), ns=(FILE_STAMP_NS, FILE_STAMP_NS))
    if held:
        env.holder.hold()
    lo.write_receipt(env.root, branch, env.dest, made, now=time.time())


def _taken(env):
    return ({"error": f"Directory already exists: {env.dest}"}, 409)


def _passes_once_then(land):
    """A stand-in for ``tree_differs`` whose FIRST call (the route's comparison)
    answers "unchanged" and then lets ``land`` write into the tree; every later
    call (the removal's own reading, on the platform that removes by name) is the
    real one. On POSIX the pinned walk's scan catches the landing by itself."""
    real = lo.tree_differs

    def differs(dest, rows):
        differs.calls += 1
        if differs.calls == 1:
            land()
            return False
        return real(dest, rows)

    differs.calls = 0
    return differs


class TestCleanupRecordsTheLeftover:
    @pytest.mark.parametrize(
        ("kinds", "stamps", "coarse"),
        [
            (["d", "u"], [0, 0], False),
            (["f", "d", "u"], [0, 1, 1], True),
            (["l", "o"], [0, 0], True),
            (["f", "l"], [0, 1], False),
        ],
    )
    def test_coarse_stamps_count_only_non_directory_rows(self, kinds, stamps, coarse):
        rows = [[str(i), kind, 0, stamp, i] for i, (kind, stamp) in enumerate(zip(kinds, stamps))]
        assert lo._stamps_are_coarse(rows) is coarse

    @pytest.mark.parametrize("stamp_ns", [1_700_000_000_000_000_000, 1_700_000_001_000_000_000])
    def test_whole_second_file_stamps_leave_the_plain_conflict(self, env, caplog, stamp_ns):
        env.held = True
        env.holder.mtime_ns = stamp_ns
        with caplog.at_level("INFO"):
            payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        assert not _receipt(env).exists()
        assert "whole-second" in caplog.text
        env.holder.release()
        held = Path(env.holder.dir) / "keep.txt"
        held.write_text("edit\n", encoding="utf-8")
        os.utime(held, ns=(stamp_ns, stamp_ns))
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert held.read_text(encoding="utf-8") == "edit\n"

    def test_one_subsecond_file_stamp_still_allows_a_receipt(self, env):
        _leftover(env, held=False)
        lo.drop_receipt(env.root, env.dest)
        coarse = Path(env.dest) / "coarse.txt"
        coarse.write_text("coarse\n", encoding="utf-8")
        stamp_ns = 1_700_000_000_000_000_000
        os.utime(coarse, ns=(stamp_ns, stamp_ns))
        lo.write_receipt(env.root, BRANCH, env.dest, lo.dir_identity(env.dest), now=time.time())
        rows = lo.recorded_rows(env.root, env.dest)
        assert rows["a.txt"][3] == FILE_STAMP_NS
        assert rows["coarse.txt"][3] == stamp_ns

    @pytest.mark.parametrize("nested", [False, True])
    def test_directory_only_trees_still_get_receipts(self, env, nested):
        os.mkdir(env.dest)
        if nested:
            child = Path(env.dest) / "child"
            child.mkdir()
            stamp_ns = 1_700_000_000_000_000_000
            os.utime(child, ns=(stamp_ns, stamp_ns))
        lo.write_receipt(env.root, BRANCH, env.dest, lo.dir_identity(env.dest), now=time.time())
        rows = lo.recorded_rows(env.root, env.dest)
        assert rows is not None
        assert set(rows) == ({"child"} if nested else set())
        assert not lo.tree_differs(env.dest, rows)

    def test_a_tree_the_delete_refused_gets_a_receipt_with_its_mkdir_identity(self, env):
        env.held = True
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        data = json.loads(_receipt(env).read_text(encoding="utf-8"))
        info = os.lstat(env.dest)
        assert data["branch"] == BRANCH
        assert data["root"] == wt._norm_path(env.root)
        assert data["dest"] == wt._norm_path(env.dest)
        assert (data["st_dev"], data["st_ino"]) == (info.st_dev, info.st_ino)
        assert data["st_birthtime"] == float(info.st_ino)
        # The cleanup removed what it could (`a.txt`) and wrote nothing of its own.
        assert set(os.listdir(env.dest)) <= {"a.txt", "hold"}, "the tree was written into"

    def test_the_receipt_lives_in_a_leaf_every_sandbox_seals_read_only(self, env):
        """The crew home is writable from inside the agent sandbox, so the receipt
        directory is a direct crew-home child the launcher binds read-only,
        pre-creates (so the seal has a target) and refuses to follow a link at,
        and the file-tool floor fences writes to it where no OS sandbox runs."""
        from kiro_crew import sandbox, sandbox_precreate, security
        from kiro_crew.config.paths import config_dir

        leaf = _receipt(env).parent
        assert leaf.parent == config_dir()
        assert leaf.name in sandbox._CREW_READONLY_LEAVES
        assert leaf.name in sandbox_precreate._CREW_PRECREATE_READONLY_DIR_LEAVES
        assert leaf.name in sandbox_precreate._CREW_NOFOLLOW_READONLY_DIR_LEAVES
        assert security.sensitive_write_path_refusal(str(_receipt(env)))

    def test_a_cleanup_without_the_mkdir_identity_writes_no_receipt(self, env):
        os.mkdir(env.dest)
        env.holder.hold()
        wt._cleanup_partial(env.root, env.dest, BRANCH, claimed=False, created=True)
        assert not _receipt(env).exists()

    def test_a_directory_replaced_before_the_record_is_not_recorded(self, env, caplog):
        """The identity comes from the request's own `mkdir`, so a directory swapped
        in after the refused delete is not the one the receipt would name."""
        os.mkdir(env.dest)
        made = lo.dir_identity(env.dest)
        os.rename(env.dest, env.dest + "-moved")
        os.mkdir(env.dest)
        with open(os.path.join(env.dest, "theirs.txt"), "w", encoding="utf-8") as fh:
            fh.write("someone else's\n")
        with caplog.at_level("WARNING"):
            lo.write_receipt(env.root, BRANCH, env.dest, made, now=time.time())
        assert not _receipt(env).exists()
        assert any("not the one this request made" in r.getMessage() for r in caplog.records)

    def test_the_cleanup_leaves_a_directory_swapped_in_since_its_mkdir_alone(self, env, caplog):
        """The cleanup's delete runs against the directory the request's own `mkdir`
        made, by identity, never against whatever the name resolves to by the time
        the checkout has failed: a directory moved to the path in between is
        someone else's, and is neither emptied nor recorded."""
        real_add = env.add

        def swap_then_fail(args, cwd, **kw):
            if args[:2] == ["worktree", "add"]:
                os.rename(env.dest, env.dest + "-moved")
                os.mkdir(env.dest)
                with open(os.path.join(env.dest, "theirs.txt"), "w", encoding="utf-8") as fh:
                    fh.write("someone else's\n")
                return _proc(args, *real_add)
            return _proc(args)

        wt._run_git = swap_then_fail  # the fixture's monkeypatch restores it
        with caplog.at_level("WARNING"):
            payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        assert os.path.isfile(os.path.join(env.dest, "theirs.txt"))
        assert os.path.isdir(env.dest + "-moved")
        assert not _receipt(env).exists()
        assert "not the one this request made" in caplog.text

    def test_a_tree_this_request_did_not_make_gets_no_receipt(self, env):
        os.mkdir(env.dest)
        env.holder.hold()
        wt._cleanup_partial(env.root, env.dest, BRANCH, claimed=False, created=False)
        assert not _receipt(env).exists()
        assert os.path.isdir(env.dest)

    def test_a_refused_receipt_write_is_logged_not_raised(self, env, monkeypatch, caplog):
        os.mkdir(env.dest)
        env.holder.hold()

        def refuse(path, content, **kwargs):
            raise PermissionError(13, "denied", os.fspath(path))

        monkeypatch.setattr(f"{_LEFTOVERS}.atomic_write", refuse)
        with caplog.at_level("WARNING"):
            wt._cleanup_partial(
                env.root,
                env.dest,
                BRANCH,
                claimed=False,
                created=True,
                made=lo.dir_identity(env.dest),
            )
        assert not _receipt(env).exists()
        assert any("could not record" in r.getMessage() for r in caplog.records)

    def test_the_real_birth_time_is_read_through_platform_compat(self, tmp_path):
        """Linux reads it through ``statx``; Windows and macOS from ``stat``. A
        filesystem that records none answers None, which is the no-receipt case."""
        info = os.lstat(tmp_path)
        born = platform_compat.birth_time(info, path=str(tmp_path))
        if born is None:
            pytest.skip("this filesystem records no birth time")
        fd = platform_compat.pin_directory(str(tmp_path))  # the handle remove_leftover fstats
        try:
            assert platform_compat.birth_time(os.fstat(fd), dir_fd=fd) == born
        finally:
            os.close(fd)
        assert born <= info.st_mtime + 1

    def test_a_filesystem_without_a_birth_time_writes_no_receipt(self, env, monkeypatch):
        """Without a birth time a reused inode number could pass for the recorded
        directory, so such a filesystem has no identity to record and keeps the
        plain 409 rather than guess."""
        monkeypatch.setattr(f"{_LEFTOVERS}.birth_time", lambda info, **kw: None)
        env.held = True
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        assert not _receipt(env).exists()
        env.holder.release()
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)

    def test_a_link_at_the_destination_gets_no_receipt(self, env, tmp_path):
        real = tmp_path / "elsewhere"
        real.mkdir()
        make_dir_link(Path(env.dest), real)
        assert lo.dir_identity(env.dest) is None
        wt._cleanup_partial(
            env.root, env.dest, BRANCH, claimed=False, created=True, made=lo.dir_identity(str(real))
        )
        assert not _receipt(env).exists()
        # The link is refused, not followed: its target, whose identity matched,
        # is still there.
        assert os.path.isdir(real)


class TestRetryAfterAHeldFile:
    def test_the_real_birth_time_carries_the_whole_flow(self, env, monkeypatch):
        """The seam the other tests pin is left real here: the receipt carries the
        birth time `statx` (or `st_birthtime`) reports, and the retry matches it."""
        monkeypatch.setattr(f"{_LEFTOVERS}.birth_time", platform_compat.birth_time)
        if platform_compat.birth_time(os.lstat(env.root), path=env.root) is None:
            pytest.skip("this filesystem reports no birth time")
        env.held = True
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        data = json.loads(_receipt(env).read_text(encoding="utf-8"))
        fd = platform_compat.pin_directory(env.dest)
        try:
            assert data["st_birthtime"] == platform_compat.birth_time(os.fstat(fd), dir_fd=fd)
        finally:
            os.close(fd)
        env.holder.release()
        env.held = False
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        assert not os.path.lexists(env.dest)
        assert not _receipt(env).exists()

    def test_a_registration_that_survived_the_failed_create_does_not_hide_the_leftover(
        self, env, monkeypatch
    ):
        """A `worktree add` that times out after registering leaves the registration
        with the held tree (the deregistration waits for the folder to go). The
        retry must not read that registration as a reusable worktree: the receipt
        is consulted first, the tree reclaimed, the registration dropped."""
        env.held = True
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        env.registered[wt._norm_path(env.dest)] = BRANCH
        env.holder.release()
        env.held = False
        calls: list[list[str]] = []
        real_run = wt._run_git

        def record(args, cwd, **kw):
            calls.append(list(args))
            return real_run(args, cwd, **kw)

        monkeypatch.setattr(wt, "_run_git", record)
        monkeypatch.setattr(wt, "_worktree_in_use", lambda *a: pytest.fail("reuse path taken"))
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload  # git's own answer to the (canned) add, not a 409
        assert "code" not in payload
        # The registration was dropped BEFORE the new add, not only by the cleanup after it.
        first_remove = calls.index(["worktree", "remove", env.dest])
        first_add = next(i for i, c in enumerate(calls) if c[:2] == ["worktree", "add"])
        assert first_remove < first_add
        assert not _receipt(env).exists()

    def test_a_registration_that_survived_still_names_a_held_leftover(self, env, monkeypatch):
        env.held = True
        wt._create_worktree_sync(env.root, BRANCH)
        env.registered[wt._norm_path(env.dest)] = BRANCH
        monkeypatch.setattr(wt, "_worktree_in_use", lambda *a: pytest.fail("reuse path taken"))
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover")
        assert _receipt(env).exists()

    def test_a_registered_worktree_the_receipt_does_not_match_is_judged_as_a_worktree(
        self, env, monkeypatch
    ):
        """A stale receipt beside a real registered worktree (the user deleted the
        leftover and added a worktree at the path by hand) is dropped, and the
        tree gets the ordinary reuse judgement."""
        _leftover(env, held=False)
        _edit_receipt(env, st_ino=os.lstat(env.dest).st_ino + 1)
        env.registered[wt._norm_path(env.dest)] = BRANCH
        monkeypatch.setattr(wt, "_worktree_in_use", lambda *a: "")
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["reused"]) == (200, True)
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))
        assert not _receipt(env).exists()

    def test_a_kept_branch_leftover_is_reclaimed_while_its_tip_is_the_recorded_one(
        self, env, monkeypatch
    ):
        """The Slack channel's branch is kept (`claimed=False`), so its ref resolves
        after the cleanup too; the receipt records that tip, and the retry reclaims
        while the ref still names it, instead of handing the half-built tree out."""
        monkeypatch.setattr(wt, "_resolve_commit", lambda r, ref: "feedbeef")
        env.held = True
        os.mkdir(env.dest)
        made = lo.dir_identity(env.dest)
        with open(os.path.join(env.dest, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
        env.holder.hold()
        wt._cleanup_partial(env.root, env.dest, BRANCH, claimed=False, created=True, made=made)
        data = json.loads(_receipt(env).read_text(encoding="utf-8"))
        assert data["branch_tip"] == "feedbeef"
        env.registered[wt._norm_path(env.dest)] = BRANCH
        monkeypatch.setattr(wt, "_worktree_in_use", lambda *a: pytest.fail("reuse path taken"))
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover")
        env.holder.release()
        env.held = False
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload  # the canned add; the leftover went first
        assert not _receipt(env).exists()

    def test_a_kept_branch_leftover_with_a_new_commit_is_judged_for_reuse(self, env, monkeypatch):
        monkeypatch.setattr(wt, "_resolve_commit", lambda r, ref: "feedbeef")
        os.mkdir(env.dest)
        made = lo.dir_identity(env.dest)
        with open(os.path.join(env.dest, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
        env.holder.hold()
        wt._cleanup_partial(env.root, env.dest, BRANCH, claimed=False, created=True, made=made)
        env.holder.release()
        env.registered[wt._norm_path(env.dest)] = BRANCH
        monkeypatch.setattr(wt, "_resolve_commit", lambda r, ref: "0ddba11")  # a commit since
        monkeypatch.setattr(wt, "_worktree_in_use", lambda *a: "it has uncommitted changes")
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 409 and payload.get("code") not in ("worktree_leftover", None)
        # Nothing of the tree was removed by the retry: the held entry is as the
        # cleanup left it (the cleanup's own refused removal took `a.txt`).
        assert os.path.isfile(os.path.join(env.holder.dir, "keep.txt"))

    def test_a_registered_leftover_whose_branch_exists_again_is_not_reclaimed(
        self, env, monkeypatch
    ):
        """The cleanup deleted the branch, so a ref that resolves again means a
        commit was made in the tree (or by hand): the tree is someone's work and
        gets the ordinary reuse judgement; nothing is deleted."""
        _leftover(env, held=False)
        env.registered[wt._norm_path(env.dest)] = BRANCH
        monkeypatch.setattr(wt, "_resolve_commit", lambda r, ref: "c0ffee")
        monkeypatch.setattr(wt, "_worktree_in_use", lambda *a: "it has uncommitted changes")
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 409 and payload.get("code") != "worktree_leftover"
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))
        assert _receipt(env).exists()

    def test_a_registered_leftover_written_into_since_the_receipt_is_not_reclaimed(
        self, env, monkeypatch
    ):
        """A half-built tree someone wrote into is neither removed nor judged as a
        worktree to reuse: its own terminal code, so the Slack bind settles."""
        _leftover(env, held=False)
        env.registered[wt._norm_path(env.dest)] = BRANCH
        with open(os.path.join(env.dest, "edited.txt"), "w", encoding="utf-8") as fh:
            fh.write("a session's work\n")
        monkeypatch.setattr(wt, "_worktree_in_use", lambda *a: pytest.fail("reuse path taken"))
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover_touched")
        assert os.path.isfile(os.path.join(env.dest, "edited.txt"))

    def test_the_snapshot_tells_the_failed_creates_tree_from_a_changed_one(self, env):
        """Rows are compared with rows the same filesystem wrote, never with the
        gateway's clock. A held entry stays readable, so it has rows; releasing
        it changes nothing the snapshot sees."""
        _leftover(env, held=True)
        assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is False
        env.holder.release()
        assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is False
        os.unlink(os.path.join(env.dest, "a.txt"))  # a missing row is not a change
        assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is False
        with open(os.path.join(env.dest, "later.txt"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
        assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is True

    def test_a_directory_the_snapshot_could_not_list_is_a_change_once_it_can_be(self, env):
        """Its subtree was never recorded, and an edit in place there moves no stamp
        the snapshot holds, so nothing under it can be vouched for."""
        if platform_compat.IS_WINDOWS or os.geteuid() == 0:
            pytest.skip("needs a directory the owner cannot list")
        _leftover(env, held=False)
        hidden = os.path.join(env.dest, "hidden")
        os.mkdir(hidden)
        with open(os.path.join(hidden, "deep.txt"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
        os.chmod(hidden, 0)
        try:
            lo.drop_receipt(env.root, env.dest)
            lo.write_receipt(env.root, BRANCH, env.dest, lo.dir_identity(env.dest), now=time.time())
            rows = {r[0]: r for r in json.loads(_receipt(env).read_text("utf-8"))["entries"]}
            assert rows["hidden"][1] == "u"
            assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is False
        finally:
            os.chmod(hidden, stat.S_IRWXU)
        assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is True

    def test_a_file_saved_between_the_comparison_and_the_removal_stops_it(self, env, monkeypatch):
        """The removal's own scan is checked against the receipt too, so the moment
        between the comparison and the scan is not a moment to lose a file in."""
        _leftover(env, held=False)

        def a_file_lands():
            with open(os.path.join(env.dest, "late.txt"), "w", encoding="utf-8") as fh:
                fh.write("saved just now\n")

        monkeypatch.setattr(f"{_LEFTOVERS}.tree_differs", _passes_once_then(a_file_lands))
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover_touched")
        assert os.path.isfile(os.path.join(env.dest, "late.txt"))
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))

    def test_a_recorded_file_replaced_in_the_window_stops_the_removal(self, env, monkeypatch):
        """An editor's save is a temp file renamed over the name: the path is
        recorded, the inode is new. The removal's scan compares inodes."""
        _leftover(env, held=False)

        def a_save_lands():
            tmp = os.path.join(env.dest, "a.txt.tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write("edited and saved\n")
            os.replace(tmp, os.path.join(env.dest, "a.txt"))

        monkeypatch.setattr(f"{_LEFTOVERS}.tree_differs", _passes_once_then(a_save_lands))
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover_touched")
        with open(os.path.join(env.dest, "a.txt"), encoding="utf-8") as fh:
            assert fh.read() == "edited and saved\n"

    def test_an_in_place_edit_during_pinned_removal_stops_the_retry(
        self, env, monkeypatch, manual_clock
    ):
        from kiro_crew import pinned_fs

        if not pinned_fs.supports_pinned_tree_walk():
            pytest.skip("requires a descriptor-pinned tree walk")
        manual_clock.install(monkeypatch, importlib.import_module(_LEFTOVERS))
        _leftover(env, held=False)
        dest = Path(env.dest)
        for name in ("b.txt", "c.txt"):
            (dest / name).write_text("recorded\n", encoding="utf-8")
        lo.write_receipt(env.root, BRANCH, env.dest, lo.dir_identity(env.dest), now=lo.time.time())
        receipt = _receipt(env).read_bytes()
        env.add = (0, "", "")
        edited = dest / "b.txt"
        inode = edited.stat().st_ino
        real_remove = pinned_fs.remove_tree_pinned
        real_unlink = pinned_fs.unlink_verified
        outcomes = []
        unlinked = []

        def remove(path, *, approve, **kwargs):
            def approve_in_order(fd, tree):
                reason = approve(fd, tree)
                ordered = sorted(tree.files.items())
                tree.files.clear()
                tree.files.update(ordered)
                return reason

            result = real_remove(path, approve=approve_in_order, **kwargs)
            outcomes.append(result.reason)
            return result

        def unlink_then_edit(fd, name, expect):
            result = real_unlink(fd, name, expect)
            unlinked.append(name)
            if name == "a.txt":
                edited.write_text("saved in place after approval\n", encoding="utf-8")
                assert edited.stat().st_ino == inode
            return result

        monkeypatch.setattr(pinned_fs, "remove_tree_pinned", remove)
        monkeypatch.setattr(pinned_fs, "unlink_verified", unlink_then_edit)
        for _ in range(2):
            payload, status = wt._create_worktree_sync(env.root, BRANCH)
            assert (status, payload["code"]) == (409, "worktree_leftover_touched")
            assert edited.read_text(encoding="utf-8") == "saved in place after approval\n"
            assert (dest / "c.txt").read_text(encoding="utf-8") == "recorded\n"
            assert _receipt(env).read_bytes() == receipt
        assert outcomes == ["touched"]
        assert unlinked == ["a.txt"]
        assert not (dest / "a.txt").exists()

    def test_a_receipt_that_cannot_be_read_at_the_removal_keeps_it(self, env, monkeypatch):
        _leftover(env, held=False)

        def refuse(root, dest):
            raise PermissionError(13, "sharing violation", dest)

        monkeypatch.setattr(f"{_LEFTOVERS}.recorded_rows", refuse)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover")
        assert _receipt(env).is_file()
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))

    def test_the_removal_without_a_pinned_walk_lists_once_more_before_it_removes(
        self, env, monkeypatch
    ):
        from kiro_crew import pinned_fs

        monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
        _leftover(env, held=False)

        def a_file_lands():
            with open(os.path.join(env.dest, "late.txt"), "w", encoding="utf-8") as fh:
                fh.write("saved just now\n")

        differs = _passes_once_then(a_file_lands)
        monkeypatch.setattr(f"{_LEFTOVERS}.tree_differs", differs)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover_touched")
        assert differs.calls == 2  # the caller's comparison, then the removal's own reading
        assert os.path.isfile(os.path.join(env.dest, "late.txt"))

    @pytest.mark.parametrize("edit_during_unlink", [False, True])
    def test_a_non_pinned_removal_keeps_an_edit_after_the_comparison(
        self, env, monkeypatch, manual_clock, edit_during_unlink
    ):
        from kiro_crew import pinned_fs

        manual_clock.install(monkeypatch, importlib.import_module(_LEFTOVERS))
        monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
        _leftover(env, held=False)
        edited = Path(env.dest) / "a.txt"
        first = Path(env.dest) / "nested" / "first.txt"
        first.parent.mkdir()
        first.write_text("remove first\n", encoding="utf-8")
        lo.write_receipt(env.root, BRANCH, env.dest, lo.dir_identity(env.dest), now=lo.time.time())
        receipt = _receipt(env).read_bytes()
        real_differs = lo.tree_differs
        real_remove = lo.remove_leftover
        real_unlink = os.unlink
        comparisons = []
        outcomes = []

        def edit():
            edited.write_text("saved after the removal comparison\n", encoding="utf-8")

        def unlink(path, *args, **kwargs):
            result = real_unlink(path, *args, **kwargs)
            if edit_during_unlink and os.fspath(path) == str(first):
                edit()
            return result

        def compare_then_edit(dest, rows):
            differs = real_differs(dest, rows)
            comparisons.append(differs)
            if len(comparisons) == 2 and not edit_during_unlink:
                edit()
            return differs

        def remove(*args, **kwargs):
            outcome = real_remove(*args, **kwargs)
            outcomes.append(outcome)
            return outcome

        monkeypatch.setattr(f"{_LEFTOVERS}.tree_differs", compare_then_edit)
        monkeypatch.setattr(f"{_LEFTOVERS}.remove_leftover", remove)
        monkeypatch.setattr(os, "unlink", unlink)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 409, payload
        assert payload["code"] == "worktree_leftover_touched"
        assert outcomes == ["touched"]
        assert comparisons == [False, False]
        assert edited.read_text(encoding="utf-8") == "saved after the removal comparison\n"
        assert _receipt(env).read_bytes() == receipt

    @pytest.mark.parametrize("held", [False, True])
    def test_a_non_pinned_recorded_removal_reports_gone_or_held(
        self, env, monkeypatch, manual_clock, held
    ):
        from kiro_crew import pinned_fs

        manual_clock.install(monkeypatch, importlib.import_module(_LEFTOVERS))
        monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
        _leftover(env, held=False)
        nested = Path(env.dest) / "nested" / "child"
        nested.mkdir(parents=True)
        (nested / "b.txt").write_text("recorded\n", encoding="utf-8")
        identity = lo.dir_identity(env.dest)
        lo.write_receipt(env.root, BRANCH, env.dest, identity, now=lo.time.time())
        real_unlink = os.unlink

        def unlink(path, *args, **kwargs):
            if held and os.fspath(path) == os.path.join(env.dest, "a.txt"):
                raise PermissionError(13, "sharing violation", path)
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(os, "unlink", unlink)
        assert lo.remove_leftover(
            env.dest, identity, recorded=lo.recorded_rows(env.root, env.dest)
        ) == ("held" if held else "gone")
        assert os.path.exists(env.dest) is held
        assert not nested.exists()
        if held:
            assert (Path(env.dest) / "a.txt").read_text(encoding="utf-8") == "held open\n"

    def test_a_windows_retry_is_not_touched_by_direntry_inode_zero(self, env, monkeypatch):
        """Windows ``DirEntry.stat`` reports ``st_ino`` 0 while ``os.lstat`` reports
        the file ID, so a snapshot taken through ``DirEntry`` never matches the
        by-name removal's ``lstat`` and every retry would answer touched."""
        from kiro_crew import pinned_fs

        real_scandir = os.scandir

        class _ZeroInodeEntry:
            def __init__(self, entry):
                self._entry = entry

            def __getattr__(self, name):
                return getattr(self._entry, name)

            def stat(self, *, follow_symlinks=True):
                fields = list(self._entry.stat(follow_symlinks=follow_symlinks))
                fields[stat.ST_INO] = 0
                return os.stat_result(fields)

        class _Scan:
            def __init__(self, path):
                self._it = real_scandir(path)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self._it.close()

            def __iter__(self):
                return (_ZeroInodeEntry(entry) for entry in self._it)

        class _Os:
            scandir = staticmethod(_Scan)

            def __getattr__(self, name):
                return getattr(os, name)

        os.mkdir(env.dest)
        made = lo.dir_identity(env.dest)
        with open(os.path.join(env.dest, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("held open\n")
        env.holder.hold()
        monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
        monkeypatch.setattr(f"{_LEFTOVERS}.os", _Os())
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        lo.write_receipt(env.root, BRANCH, env.dest, made, now=time.time())
        assert _receipt(env).is_file()
        env.holder.release()
        outcomes = []
        real_remove = lo.remove_leftover

        def remove(*args, **kwargs):
            outcome = real_remove(*args, **kwargs)
            outcomes.append(outcome)
            return outcome

        monkeypatch.setattr(f"{_LEFTOVERS}.remove_leftover", remove)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert payload.get("code") != "worktree_leftover_touched", payload
        assert outcomes[0] == "gone"  # the reclaim; the failed retry's own cleanup follows
        assert "touched" not in outcomes
        assert status == 400, payload  # the retried checkout's own injected failure
        assert not os.path.exists(env.dest)

    @pytest.mark.parametrize("edit_on_retry", [False, True])
    def test_the_non_pinned_walk_rechecks_a_readonly_file_before_retry(
        self, env, monkeypatch, edit_on_retry
    ):
        _leftover(env, held=False)
        target = Path(env.dest) / "a.txt"
        os.chmod(target, stat.S_IREAD)
        rows = {row[0]: row for row in lo.snapshot_tree(env.dest)}
        real_unlink = os.unlink
        attempts = []

        def unlink(path):
            attempts.append(path)
            if len(attempts) == 1:
                if edit_on_retry:
                    os.chmod(target, stat.S_IREAD | stat.S_IWRITE)
                    target.write_text("saved while the delete was refused\n", encoding="utf-8")
                raise PermissionError(13, "read-only file", path)
            return real_unlink(path)

        with monkeypatch.context() as patch:
            patch.setattr(platform_compat, "IS_WINDOWS", True)
            patch.setattr(os, "unlink", unlink)
            assert lo._remove_recorded_by_name(env.dest, rows) == (
                "touched" if edit_on_retry else "gone"
            )
        assert len(attempts) == (1 if edit_on_retry else 2)
        if edit_on_retry:
            assert target.read_text(encoding="utf-8") == "saved while the delete was refused\n"
        else:
            assert not target.exists()

    def test_the_non_pinned_walk_removes_a_directory_link_without_its_target(self, env, tmp_path):
        _leftover(env, held=False)
        target = tmp_path / "outside"
        target.mkdir()
        (target / "keep.txt").write_text("keep\n", encoding="utf-8")
        link = Path(env.dest) / "link"
        make_dir_link(link, target)
        rows = {row[0]: row for row in lo.snapshot_tree(env.dest)}
        assert lo._remove_recorded_by_name(env.dest, rows) == "gone"
        assert not os.path.lexists(link)
        assert (target / "keep.txt").read_text(encoding="utf-8") == "keep\n"

    @pytest.mark.parametrize("missing", [False, True])
    def test_the_non_pinned_walk_treats_an_unreadable_entry_as_touched(
        self, env, monkeypatch, missing
    ):
        _leftover(env, held=False)
        rows = {row[0]: row for row in lo.snapshot_tree(env.dest)}
        target = os.path.join(env.dest, "a.txt")
        real_lstat = os.lstat
        # On Windows the walk's own snapshot reads each entry with os.lstat first;
        # only the per-entry recheck that follows it meets the fake.
        passes = [1 if platform_compat.IS_WINDOWS else 0]

        def lstat(path, *args, **kwargs):
            if os.fspath(path) == target and passes[0]:
                passes[0] -= 1
            elif os.fspath(path) == target:
                if missing:
                    os.unlink(target)
                    raise FileNotFoundError(2, "gone", path)
                raise PermissionError(13, "unreadable", path)
            return real_lstat(path, *args, **kwargs)

        monkeypatch.setattr(os, "lstat", lstat)
        assert lo._remove_recorded_by_name(env.dest, rows) == ("gone" if missing else "touched")
        assert os.path.exists(target) is not missing

    def test_the_add_runs_under_the_c_locale(self, env, monkeypatch):
        """The lock git writes for itself is translated with the adding process's
        locale; `_deregister_missing` lifts it by its English word, so the add
        runs where that is the word."""
        seen: list[dict | None] = []
        real_run = wt._run_git

        def record(args, cwd, **kw):
            if args[:2] == ["worktree", "add"]:
                seen.append(kw.get("env"))
            return real_run(args, cwd)

        monkeypatch.setattr(wt, "_run_git", record)
        wt._create_worktree_sync(env.root, BRANCH)
        assert seen and seen[0] is not None
        assert (seen[0]["LC_ALL"], seen[0]["LANGUAGE"]) == ("C", "C")

    def test_a_rename_or_an_edit_in_the_tree_is_a_change(self, env):
        _leftover(env, held=False)
        os.rename(os.path.join(env.dest, "a.txt"), os.path.join(env.dest, "b.txt"))
        assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is True
        os.rename(os.path.join(env.dest, "b.txt"), os.path.join(env.dest, "a.txt"))
        assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is False
        with open(os.path.join(env.dest, "a.txt"), "a", encoding="utf-8") as fh:
            fh.write("more\n")
        assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is True

    def test_an_old_file_moved_into_the_root_is_a_change(self, env, tmp_path):
        """A rename keeps a file's stamp; only its path is new, and the path is
        what the snapshot is keyed by."""
        _leftover(env, held=False)
        old = tmp_path / "old.txt"
        old.write_text("x", encoding="utf-8")
        then = time.time() - 3600
        os.utime(old, (then, then))
        os.rename(old, os.path.join(env.dest, "old.txt"))
        assert lo.tree_differs(env.dest, lo.recorded_rows(env.root, env.dest)) is True

    def test_a_receipt_without_a_snapshot_refuses_the_removal(self, env):
        _leftover(env, held=False)
        data = json.loads(_receipt(env).read_text(encoding="utf-8"))
        del data["entries"]
        _receipt(env).write_text(json.dumps(data), encoding="utf-8")
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover_touched")
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))

    def test_a_tree_too_large_to_snapshot_writes_no_receipt(self, env, monkeypatch):
        monkeypatch.setattr(f"{_LEFTOVERS}.SNAPSHOT_MAX_ENTRIES", 0)
        env.held = True
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        assert not _receipt(env).exists()

    def test_a_registration_git_refuses_to_drop_is_a_coded_refusal(self, env, monkeypatch):
        """Reclaimed, but the registration stayed (git refused): the create does not
        go on to an add git would answer "missing but locked worktree" with."""
        _leftover(env, held=False)
        env.registered[wt._norm_path(env.dest)] = BRANCH
        monkeypatch.setattr(wt, "_deregister_missing", lambda root, dest: False)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover")
        assert "git worktree remove --force --force" in payload["error"]
        assert not os.path.lexists(env.dest)

    def test_the_handle_closed_before_the_retry_does_not_block_it(self, env):
        """Acceptance 1: the retry repeats git's own error, never 409."""
        env.held = True
        first, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, first
        assert _receipt(env).is_file(), "the leftover was not recorded"

        env.holder.release()
        env.held = False
        second, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, second
        assert second == first
        assert not os.path.exists(env.dest)
        assert not _receipt(env).exists(), "the receipt outlived the reclaim"

    def test_a_recovered_leftover_lets_the_create_succeed(self, env):
        _leftover(env, held=False)
        env.add = (0, "", "")
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 200, payload
        assert payload["reused"] is False
        assert os.listdir(env.dest) == ["a.txt"], "the recreated tree carries old files"
        assert not _receipt(env).exists()

    def test_a_leftover_still_held_at_the_retry_names_itself(self, env):
        """Acceptance 2: a coded answer that names the folder as a leftover."""
        _leftover(env)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 409
        assert payload["code"] == "worktree_leftover"
        assert env.dest in payload["error"]
        assert "failed" in payload["error"]
        assert os.path.isdir(os.path.join(env.dest, "hold"))
        assert _receipt(env).is_file()

    def test_a_second_refused_retry_still_names_the_leftover(self, env):
        """The receipt lives outside the tree, so whatever a refused delete removes
        the third request still recognises the tree, and what it removed (on
        Windows the by-name walk takes what it can) is no change in the snapshot's
        eyes: a missing row is nothing to protect."""
        _leftover(env)
        for _ in range(2):
            payload, status = wt._create_worktree_sync(env.root, BRANCH)
            assert (status, payload["code"]) == (409, "worktree_leftover")
        env.holder.release()
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        assert not os.path.exists(env.dest)

    def test_an_unregistered_leftover_written_into_since_is_not_removed(self, env):
        """A file saved into the leftover after the failed create is somebody's:
        the tree stays, the answer is a 409 with its own terminal code (a retry
        never clears it), and the receipt stays with it."""
        _leftover(env, held=False)
        with open(os.path.join(env.dest, "saved.txt"), "w", encoding="utf-8") as fh:
            fh.write("kept\n")
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover_touched")
        assert "written into it since" in payload["error"]
        assert os.path.isfile(os.path.join(env.dest, "saved.txt"))
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))
        assert _receipt(env).is_file()

    def test_a_refused_retry_that_removed_part_of_the_tree_does_not_read_as_a_change(
        self, env, monkeypatch
    ):
        """What the route's own refused removal took is a missing row, not a change,
        so the next retry still answers the retryable code (the Windows by-name
        walk takes what it can before it is refused; forced here)."""
        _leftover(env, held=False)
        with open(os.path.join(env.dest, "b.txt"), "w", encoding="utf-8") as fh:
            fh.write("also written before the failure\n")
        lo.drop_receipt(env.root, env.dest)
        lo.write_receipt(env.root, BRANCH, env.dest, lo.dir_identity(env.dest), now=time.time())

        real_remove = lo.remove_leftover

        def remove_one_then_refuse(dest, identity, **kw):
            os.unlink(os.path.join(dest, "b.txt"))
            return "held"

        monkeypatch.setattr(f"{_LEFTOVERS}.remove_leftover", remove_one_then_refuse)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover")
        assert not os.path.exists(os.path.join(env.dest, "b.txt"))
        monkeypatch.setattr(f"{_LEFTOVERS}.remove_leftover", real_remove)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload  # recovered: the leftover went and the add ran
        assert not os.path.lexists(env.dest)

    def test_the_removal_refuses_a_directory_that_is_not_the_recorded_one(self, env):
        """`_remove_leftover` asks the directory it opened, not the name."""
        _leftover(env, held=False)
        identity = lo.dir_identity(env.dest)
        assert identity is not None
        other = (identity[0], identity[1] + 1, identity[2])
        assert lo.remove_leftover(env.dest, other) == "foreign"
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))
        assert lo.remove_leftover(env.dest, identity) == "gone"
        assert not os.path.exists(env.dest)

    def test_a_tree_replaced_before_the_removal_is_neither_removed_nor_named(
        self, env, monkeypatch
    ):
        _leftover(env, held=False)
        swapped = env.dest + "-swapped"
        os.mkdir(swapped)
        with open(os.path.join(swapped, "theirs.txt"), "w", encoding="utf-8") as fh:
            fh.write("someone else's\n")
        real_identity = lo.dir_identity

        def swap_after_the_check(dest):
            identity = real_identity(dest)
            if os.path.isdir(swapped):
                os.rename(env.dest, env.dest + "-moved")
                os.rename(swapped, env.dest)
            return identity

        monkeypatch.setattr(f"{_LEFTOVERS}.dir_identity", swap_after_the_check)
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert sorted(os.listdir(env.dest)) == ["theirs.txt"]

    @pytest.mark.parametrize("recorded", [False, True])
    def test_the_removal_without_a_pinned_walk_pins_the_root_then_empties_by_name(
        self, env, monkeypatch, recorded
    ):
        """The Windows order of operations, run here: the root is pinned (no link),
        its identity checked on the descriptor, its entries removed by name under
        the held root, and `rmdir` takes the emptied directory last."""
        from kiro_crew import pinned_fs

        monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
        _leftover(env, held=False)
        identity = lo.dir_identity(env.dest)
        rows = lo.recorded_rows(env.root, env.dest) if recorded else None
        order: list[tuple[str, bool]] = []
        real_walk = lo._remove_recorded_by_name
        real_pin, real_rmtree, real_rmdir = (
            platform_compat.pin_directory,
            platform_compat.rmtree_force,
            os.rmdir,
        )

        def pin(path, **kw):
            order.append(("pin", kw.get("links_only")))
            return real_pin(path, **kw)

        def rmtree(path, **kw):
            order.append(("rmtree", os.fspath(path) == env.dest))
            return real_rmtree(path, **kw)

        def rmdir(path, *a, **kw):
            order.append(("rmdir", os.fspath(path) == env.dest))
            return real_rmdir(path, *a, **kw)

        def walk(path, rows):
            order.append(("recorded", os.fspath(path) == env.dest))
            return real_walk(path, rows)

        monkeypatch.setattr(platform_compat, "pin_directory", pin)
        monkeypatch.setattr(platform_compat, "rmtree_force", rmtree)
        monkeypatch.setattr(f"{_LEFTOVERS}._remove_recorded_by_name", walk)
        monkeypatch.setattr(os, "rmdir", rmdir)
        assert lo.remove_leftover(env.dest, identity, recorded=rows) == "gone"
        removal = "recorded" if recorded else "rmtree"
        assert order.index(("pin", True)) < order.index((removal, True))
        assert ("rmtree" if recorded else "recorded", True) not in order
        assert order[-1] == ("rmdir", True)
        assert not os.path.lexists(env.dest)

    def test_the_removal_without_a_pinned_walk_refuses_another_directory(self, env, monkeypatch):
        from kiro_crew import pinned_fs

        monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
        _leftover(env, held=False)
        os.rename(env.dest, env.dest + "-moved")
        os.mkdir(env.dest)
        with open(os.path.join(env.dest, "theirs.txt"), "w", encoding="utf-8") as fh:
            fh.write("someone else's\n")
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert os.path.isfile(os.path.join(env.dest, "theirs.txt"))

    def test_a_folder_removed_during_the_reclaim_counts_as_gone(self, env):
        _leftover(env, held=False)
        identity = lo.dir_identity(env.dest)
        assert identity is not None
        shutil.rmtree(env.dest)
        assert lo.remove_leftover(env.dest, identity) == "gone"

    def test_a_folder_deleted_by_hand_leaves_no_receipt_behind(self, env):
        """The leftover message says the user may delete the folder. The receipt
        must go with it, or a later directory handed the same inode number would
        inherit its authority."""
        _leftover(env, held=False)
        shutil.rmtree(env.dest)
        env.add = (0, "", "")
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 200, payload
        assert not _receipt(env).exists()


class TestOnlyARecordedLeftoverIsRemoved:
    """Acceptance 3: no receipt, a receipt for another directory, a receipt for
    another branch, or a registration to another branch keeps the plain 409 and
    the directory."""

    def test_an_unrecorded_directory_is_never_removed(self, env):
        os.mkdir(env.dest)
        with open(os.path.join(env.dest, "precious.txt"), "w", encoding="utf-8") as fh:
            fh.write("do not delete\n")
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert os.path.isfile(os.path.join(env.dest, "precious.txt"))

    def test_a_clone_committing_a_marker_file_is_never_removed(self, env):
        """Repository content proves nothing: a tree carrying any file this route
        might look for is still someone else's without a receipt."""
        os.mkdir(env.dest)
        with open(os.path.join(env.dest, ".kirocrew-failed-create"), "w", encoding="utf-8") as fh:
            fh.write(BRANCH + "\n")
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert os.path.isfile(os.path.join(env.dest, ".kirocrew-failed-create"))

    def test_a_receipt_the_agent_writes_is_refused_by_the_tool_gate(self, env, monkeypatch):
        """The write surface a sandboxed agent has: the file-edit tool, whose gate
        fences the leaf; a shell's open() is refused by the OS seal the governance
        mask test pins. A receipt the gateway did not write is not written at all."""
        from kiro_crew import security

        forged = str(_receipt(env))
        assert security.sensitive_write_path_refusal(forged)

    def test_a_receipt_for_another_branch_is_kept_for_that_branch(self, env):
        """`feat/x` and `fix/x` derive one destination. The `fix/x` request answers
        the plain 409 and leaves the `feat/x` receipt, so `feat/x` still recovers."""
        _leftover(env)
        assert wt._create_worktree_sync(env.root, "fix/x") == _taken(env)
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))
        assert _receipt(env).is_file(), "another branch's request destroyed the receipt"
        env.holder.release()
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert status == 400, payload
        assert not os.path.exists(env.dest)

    def test_a_create_for_another_branch_at_a_freed_path_clears_the_receipt(self, env):
        """The receipt is about the directory at the path, so whichever create
        finds the path free ends it."""
        _leftover(env, held=False)
        shutil.rmtree(env.dest)
        env.add = (0, "", "")
        payload, status = wt._create_worktree_sync(env.root, "fix/x")
        assert status == 200, payload
        assert not _receipt(env).exists()

    def test_a_directory_replaced_since_the_receipt_is_not_removed(self, env):
        """The receipt names the inode the failed create made; a clone placed at
        the path afterwards is another directory."""
        _leftover(env, held=False)
        os.rename(env.dest, env.dest + "-old")
        os.mkdir(env.dest)
        with open(os.path.join(env.dest, "theirs.txt"), "w", encoding="utf-8") as fh:
            fh.write("someone else's clone\n")
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert os.path.isfile(os.path.join(env.dest, "theirs.txt"))
        assert not _receipt(env).exists(), "a receipt for a replaced directory was kept"

    def test_a_receipt_older_than_the_cap_does_not_match(self, env):
        _leftover(env, held=False)
        data = json.loads(_receipt(env).read_text(encoding="utf-8"))
        _edit_receipt(env, written_at=data["written_at"] - lo.RECEIPT_MAX_AGE_S - 1)
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))
        assert not _receipt(env).exists()

    def test_a_receipt_whose_birth_time_differs_does_not_match(self, env):
        _leftover(env, held=False)
        data = json.loads(_receipt(env).read_text(encoding="utf-8"))
        _edit_receipt(env, st_birthtime=data["st_birthtime"] + 1)
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))

    def test_a_recorded_tree_registered_to_another_branch_is_not_removed(self, env):
        _leftover(env, held=False)
        env.registered = {wt._norm_path(env.dest): "fix/x"}
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))

    def test_a_link_at_the_destination_is_not_a_leftover(self, env, tmp_path):
        real = tmp_path / "real-leftover"
        real.mkdir()
        with open(real / "a.txt", "w", encoding="utf-8") as fh:
            fh.write("held\n")
        make_dir_link(Path(env.dest), real)
        # A receipt FOR THE DESTINATION naming the target's identity: following the
        # link would make it "ours" and delete the target. The route never records
        # one like it, so it is staged by hand.
        lo.write_receipt(env.root, BRANCH, str(real), lo.dir_identity(str(real)), now=time.time())
        os.replace(lo.receipt_path(env.root, str(real)), _receipt(env))
        _edit_receipt(env, dest=wt._norm_path(env.dest))
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert os.path.isfile(real / "a.txt")
        assert not _receipt(env).exists()

    def test_a_dangling_link_at_the_destination_drops_a_stale_receipt(self, env, tmp_path):
        _leftover(env, held=False)
        shutil.rmtree(env.dest)
        _dangling_dir_link(tmp_path, env.dest)
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert not _receipt(env).exists()

    def test_a_malformed_receipt_does_not_match(self, env):
        _leftover(env, held=False)
        _receipt(env).write_text("not json", encoding="utf-8")
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))
        assert not _receipt(env).exists()

    def test_a_root_the_walk_left_under_its_staging_name_is_held_not_gone(self, env, monkeypatch):
        """An emptied root that could not go and could not come back sits beside the
        repository under a staging name: the path is free, but reporting a clean
        removal would drop the receipt over a tree that is still there."""
        from kiro_crew import pinned_fs

        if not pinned_fs.supports_pinned_tree_walk():
            pytest.skip("the staged removal is the POSIX walk's")
        _leftover(env, held=False)
        staged = SimpleNamespace(removed=False, reason=None, staged_name=".proj-wt-x.removing-0")
        monkeypatch.setattr(pinned_fs, "remove_tree_pinned", lambda *a, **kw: staged)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover")
        assert _receipt(env).exists()

    def test_writing_a_receipt_sweeps_the_aged_ones(self, env):
        receipts = _receipt(env).parent
        receipts.mkdir(parents=True, exist_ok=True)
        old = receipts / ("0" * 64 + ".json")
        old.write_text("{}", encoding="utf-8")
        then = time.time() - lo.RECEIPT_MAX_AGE_S - 60
        os.utime(old, (then, then))
        fresh = receipts / ("1" * 64 + ".json")
        fresh.write_text("{}", encoding="utf-8")
        _leftover(env, held=False)
        assert _receipt(env).exists()
        assert fresh.exists()
        assert not old.exists()


class TestAnUnreadableDestinationKeepsTheReceipt:
    """ "Could not look" is not "not ours": a transient refusal to lstat the path
    must not drop the only proof the retry has."""

    def test_the_retry_is_answered_as_held_and_the_receipt_stays(self, env, monkeypatch):
        _leftover(env, held=False)

        def refuse(dest):
            raise PermissionError(13, "sharing violation", dest)

        monkeypatch.setattr(f"{_LEFTOVERS}.dir_identity", refuse)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover")
        assert _receipt(env).is_file()
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))

    def test_a_receipt_that_cannot_be_read_stays_and_the_retry_is_held(self, env, monkeypatch):
        """A sharing or permission refusal on the receipt file is not evidence
        against it: the one proof the retry has must not go on a transient error."""
        _leftover(env, held=False)
        real_read_text = Path.read_text

        def refuse(self, *args, **kwargs):
            if self.parent.name == lo.RECEIPTS_DIR:
                raise PermissionError(13, "sharing violation", str(self))
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", refuse)
        payload, status = wt._create_worktree_sync(env.root, BRANCH)
        assert (status, payload["code"]) == (409, "worktree_leftover")
        assert _receipt(env).is_file()
        assert os.path.isfile(os.path.join(env.dest, "a.txt"))

    def test_a_directory_that_cannot_be_looked_at_is_still_recorded(self, env, monkeypatch):
        """The refusal that held the delete can hold the look too. The receipt names
        the identity the request's own `mkdir` read, and every delete it authorizes
        re-reads the live directory against it, so writing it reaches nothing it
        does not name, while not writing it brings the permanent 409 back."""
        os.mkdir(env.dest)
        made = lo.dir_identity(env.dest)
        real_pin = platform_compat.pin_directory

        def refuse(path, **kwargs):
            if os.fspath(path) == env.dest:
                raise PermissionError(13, "denied", os.fspath(path))
            return real_pin(path, **kwargs)

        monkeypatch.setattr(platform_compat, "pin_directory", refuse)
        lo.write_receipt(env.root, BRANCH, env.dest, made, now=time.time())
        data = json.loads(_receipt(env).read_text(encoding="utf-8"))
        assert (data["st_dev"], data["st_ino"], data["st_birthtime"]) == made

    def test_a_directory_that_cannot_be_looked_at_with_no_receipt_is_taken(self, env, monkeypatch):
        """With nothing recorded there is nothing to reclaim: the directory is not
        opened, and the answer never calls someone else's folder a leftover."""
        os.mkdir(env.dest)

        def refuse(dest):
            raise PermissionError(13, "denied", dest)

        monkeypatch.setattr(f"{_LEFTOVERS}.dir_identity", refuse)
        assert wt._create_worktree_sync(env.root, BRANCH) == _taken(env)


class TestTheSlackChannelRetriesALeftover:
    def test_worktree_leftover_is_a_passing_failure_not_a_refusal(self, monkeypatch):
        from kiro_crew.slack.code_channels.workspace import git_ops

        monkeypatch.setattr(wt, "_resolve_base_ref", lambda root: "main")
        monkeypatch.setattr(
            wt,
            "_create_worktree_sync",
            lambda root, branch: ({"error": "left over", "code": "worktree_leftover"}, 409),
        )
        monkeypatch.setattr(git_ops, "_registered_path_for", lambda root, branch: "")
        monkeypatch.setattr(git_ops, "_checkout_kept_branch", lambda root, branch: "")
        monkeypatch.setattr(
            git_ops, "resolve_commit", lambda root, ref: "" if ref.startswith("refs/") else "abc"
        )
        made = git_ops.create_or_adopt_worktree("/repo", "slack/x")
        assert made == "left over"
        assert not isinstance(made, git_ops.WorktreeRefused)

    def test_a_held_leftover_is_not_adopted_through_its_surviving_registration(self, monkeypatch):
        """A registration that survived the failed create would otherwise be found
        by the adoption fallback and hand the channel the half-built tree."""
        from kiro_crew.slack.code_channels.workspace import git_ops

        monkeypatch.setattr(wt, "_resolve_base_ref", lambda root: "main")
        monkeypatch.setattr(
            wt,
            "_create_worktree_sync",
            lambda root, branch: ({"error": "left over", "code": "worktree_leftover"}, 409),
        )
        monkeypatch.setattr(git_ops, "_registered_path_for", lambda root, branch: "/repo-wt-x")
        monkeypatch.setattr(
            git_ops, "_checkout_kept_branch", lambda root, branch: pytest.fail("checked out")
        )
        monkeypatch.setattr(git_ops, "resolve_commit", lambda root, ref: "abc")
        made = git_ops.create_or_adopt_worktree("/repo", "slack/x")
        assert made == "left over"
        assert not isinstance(made, git_ops.WorktreeRefused)

    def test_a_written_into_leftover_is_a_refusal_and_never_adopted(self, monkeypatch):
        from kiro_crew.slack.code_channels.workspace import git_ops

        monkeypatch.setattr(wt, "_resolve_base_ref", lambda root: "main")
        monkeypatch.setattr(
            wt,
            "_create_worktree_sync",
            lambda root, branch: (
                {"error": "written into", "code": "worktree_leftover_touched"},
                409,
            ),
        )
        monkeypatch.setattr(git_ops, "_registered_path_for", lambda root, branch: "/repo-wt-x")
        monkeypatch.setattr(
            git_ops, "_checkout_kept_branch", lambda root, branch: pytest.fail("checked out")
        )
        monkeypatch.setattr(git_ops, "resolve_commit", lambda root, ref: "abc")
        made = git_ops.create_or_adopt_worktree("/repo", "slack/x")
        assert isinstance(made, git_ops.WorktreeRefused)
        assert str(made) == "written into"

    def test_a_kept_branch_checkout_clears_the_receipt_for_a_freed_path(self, env, monkeypatch):
        """The Slack bind's own mkdir at the derived path means the recorded
        directory is gone; the receipt must not outlive it there either."""
        from kiro_crew.slack.code_channels.workspace import git_ops

        _leftover(env, held=False)
        shutil.rmtree(env.dest)
        monkeypatch.setattr(git_ops, "resolve_commit", lambda root, ref: "abc")
        monkeypatch.setattr(git_ops, "checkout_filter", lambda root: "")
        monkeypatch.setattr(wt, "_worktree_branches", lambda root: {})
        monkeypatch.setattr(git_ops, "channel_destination", lambda root, branch: env.dest)
        monkeypatch.setattr(git_ops, "run_git", lambda args, cwd, **kw: _proc(args))
        assert git_ops._checkout_kept_branch(env.root, BRANCH) == env.dest
        assert not _receipt(env).exists()

    def test_the_slack_bind_takes_the_routes_repository_lock(self):
        """A create can delete a recorded leftover, so the Slack bind must not run
        one beside a dashboard create for the same repository."""
        import inspect

        from kiro_crew.slack.code_channels.workspace import git_ops, service

        assert git_ops.repo_lock is wt._repo_lock
        src = inspect.getsource(service)
        assert "async with git_ops.repo_lock(root):" in src


class TestDeregisteringAKilledAddsRegistration:
    """`git worktree add` locks its registration with the reason `initializing`
    while it builds the tree and clears the lock only on completion, so an add
    killed by the timeout leaves a locked registration that `worktree remove`
    refuses even once the folder is gone. Real git, unsandboxed through the
    passthrough spawn the route's other git tests use."""

    @pytest.fixture
    def real_git(self, monkeypatch, tmp_path):
        if shutil.which("git") is None:
            pytest.skip("no git on this host")
        monkeypatch.setattr(
            wt, "sandboxed_spawn_argv", lambda argv, *a, **kw: (list(argv), {}, None)
        )
        root = tmp_path / "repo"
        root.mkdir()
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid"}
        env["GIT_COMMITTER_NAME"], env["GIT_COMMITTER_EMAIL"] = "t", "t@example.invalid"

        def git(*args, cwd=root):
            return subprocess.run(
                ["git", *args],
                cwd=cwd,
                env=env,
                check=True,
                capture_output=True,
                timeout=FALLBACK_TIMEOUT_SECS,
            )

        git("init", "-q", "-b", "main")
        git("commit", "-q", "--allow-empty", "-m", "init")
        git("branch", BRANCH)
        dest = tmp_path / "repo-wt-x"
        git("worktree", "add", "-q", str(dest), BRANCH)
        return SimpleNamespace(root=str(root), dest=str(dest), git=git)

    def test_the_initializing_lock_is_lifted_and_the_registration_dropped(self, real_git):
        real_git.git("worktree", "lock", "--reason", "initializing", real_git.dest)
        shutil.rmtree(real_git.dest)
        assert wt._lock_reason(real_git.root, real_git.dest) == "initializing"
        assert wt._deregister_missing(real_git.root, real_git.dest) is True
        assert wt._norm_path(real_git.dest) not in wt._worktree_branches(real_git.root)

    def test_a_lock_someone_set_on_purpose_stays(self, real_git):
        real_git.git("worktree", "lock", "--reason", "on a USB drive", real_git.dest)
        shutil.rmtree(real_git.dest)
        assert wt._deregister_missing(real_git.root, real_git.dest) is False
        listing = wt._worktree_branches(real_git.root)
        assert listing[wt._norm_path(real_git.dest)] == BRANCH
        assert wt._lock_reason(real_git.root, real_git.dest) == "on a USB drive"

    def test_a_folder_still_there_is_never_deregistered(self, real_git):
        assert wt._deregister_missing(real_git.root, real_git.dest) is False
        assert wt._norm_path(real_git.dest) in wt._worktree_branches(real_git.root)
