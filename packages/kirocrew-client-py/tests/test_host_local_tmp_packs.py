"""The orphaned temp-pack reaper (``host_local.reap_stale_tmp_packs``), ported from
Kiro Crew's ``test/test_git_tmp_packs.py`` without its call-site cases.

A fetch killed by a subprocess timeout leaves its in-progress
``tmp_pack_*`` behind, and at the status refresher's pace that can fill a
disk. The contract under test here is the safety
side of the janitor: it reclaims what is provably dead (mtime past the
threshold), never touches what could be in flight, never raises, and resolves
the object store across the three real checkout layouts (plain, bare, linked
worktree).
"""

from __future__ import annotations

import os
import stat
import sys
import time
import types
from pathlib import Path
from typing import Any

import pytest
from kirocrew_client.host_local import git as git_tmp_packs
from kirocrew_client.host_local.git import TMP_PACK_MAX_AGE_S, reap_stale_tmp_packs

_OLD = 10 * TMP_PACK_MAX_AGE_S  # comfortably past any threshold under test


def _plant(
    pack_dir: Path, name: str, *, age_s: float = 0.0, size: int = 8, read_only: bool = False
) -> Path:
    pack_dir.mkdir(parents=True, exist_ok=True)
    target = pack_dir / name
    target.write_bytes(b"\0" * size)
    os.utime(target, (time.time() - age_s, time.time() - age_s))
    if read_only:
        # What Git for Windows does to the temp pack it writes.
        os.chmod(target, stat.S_IREAD)
    return target


def _windows_unlink(path: str) -> None:
    """``os.unlink`` as Windows behaves: a read-only file is refused."""
    if not os.stat(path).st_mode & stat.S_IWRITE:
        raise PermissionError(13, "Access is denied", path)
    os.unlink(path)


def _plain_clone(tmp_path: Path) -> tuple[Path, Path]:
    clone = tmp_path / "clone"
    pack_dir = clone / ".git" / "objects" / "pack"
    pack_dir.mkdir(parents=True)
    return clone, pack_dir


class _FakeEntry:
    """A stand-in for ``os.DirEntry`` so failure injection cannot hit the
    immutable built-in type: the reaper must treat a stat that raises the same
    way it treats a file that vanished mid-scan."""

    def __init__(self, path: Path) -> None:
        self.path = str(path)
        self.name = path.name

    def is_file(self, *, follow_symlinks: bool = False) -> bool:
        return True

    def stat(self, *, follow_symlinks: bool = False) -> os.stat_result:
        if self.name == "tmp_pack_bad":
            raise FileNotFoundError(self.path)
        return os.stat(self.path)


class TestReapStaleTmpPacks:
    def test_reaps_only_stale_tmp_packs(self, tmp_path: Path) -> None:
        clone, pack_dir = _plain_clone(tmp_path)
        old = _plant(pack_dir, "tmp_pack_abc123", age_s=_OLD, read_only=True)
        fresh = _plant(pack_dir, "tmp_pack_def456", read_only=True)
        keeper = _plant(pack_dir, "pack-0123abcd.pack", read_only=True)
        reaped = reap_stale_tmp_packs(clone)
        assert reaped == [str(old)]
        assert not old.exists()
        assert fresh.exists(), "a possibly in-flight pack must survive"
        assert keeper.exists(), "finished packs are not the janitor's business"

    def test_read_only_stale_pack_is_reaped_where_unlink_refuses_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clone, pack_dir = _plain_clone(tmp_path)
        old = _plant(pack_dir, "tmp_pack_readonly", age_s=_OLD, read_only=True)
        fresh = _plant(pack_dir, "tmp_pack_inflight", read_only=True)
        keeper = _plant(pack_dir, "pack-0123abcd.pack", read_only=True)
        stub_os = types.SimpleNamespace(
            scandir=os.scandir, unlink=_windows_unlink, chmod=os.chmod, path=os.path
        )
        monkeypatch.setattr(git_tmp_packs, "os", stub_os)
        monkeypatch.setattr(git_tmp_packs, "IS_WINDOWS", True)  # the refusal Windows makes
        assert reap_stale_tmp_packs(clone) == [str(old)]
        assert not old.exists()
        assert fresh.exists(), "a possibly in-flight pack must survive"
        assert keeper.exists(), "finished packs are not the janitor's business"

    def test_held_open_pack_is_left_in_place_without_raising(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clone, pack_dir = _plain_clone(tmp_path)
        held = _plant(pack_dir, "tmp_pack_held", age_s=_OLD, read_only=True)
        attempts: list[str] = []

        def _held_unlink(path: str) -> None:
            attempts.append(path)
            raise PermissionError(13, "The process cannot access the file", path)

        stub_os = types.SimpleNamespace(
            scandir=os.scandir, unlink=_held_unlink, chmod=os.chmod, path=os.path
        )
        monkeypatch.setattr(git_tmp_packs, "os", stub_os)
        monkeypatch.setattr(git_tmp_packs, "IS_WINDOWS", True)  # a held-open file on Windows
        assert reap_stale_tmp_packs(clone) == []
        assert held.exists()
        assert attempts == [str(held), str(held)], "one retry after clearing read-only, no more"

    def test_custom_threshold_shrinks_the_backlog_window(self, tmp_path: Path) -> None:
        clone, pack_dir = _plain_clone(tmp_path)
        _plant(pack_dir, "tmp_pack_abc123", age_s=120.0)
        assert reap_stale_tmp_packs(clone) == []
        assert reap_stale_tmp_packs(clone, max_age_s=60.0) != []

    def test_directory_named_like_a_tmp_pack_is_skipped(self, tmp_path: Path) -> None:
        clone, pack_dir = _plain_clone(tmp_path)
        decoy = pack_dir / "tmp_pack_dir"
        decoy.mkdir()
        os.utime(decoy, (time.time() - _OLD, time.time() - _OLD))
        assert reap_stale_tmp_packs(clone) == []
        assert decoy.is_dir()

    def test_missing_clone_and_empty_dir_never_raise(self, tmp_path: Path) -> None:
        assert reap_stale_tmp_packs(tmp_path / "no-such-clone") == []
        assert reap_stale_tmp_packs(tmp_path) == []

    def test_bare_layout_is_covered(self, tmp_path: Path) -> None:
        bare = tmp_path / "repo.git"
        pack_dir = bare / "objects" / "pack"
        old = _plant(pack_dir, "tmp_pack_bare", age_s=_OLD)
        (bare / "refs").mkdir()
        (bare / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (bare / "config").write_text("[core]\n\tbare = true\n", encoding="utf-8")
        assert reap_stale_tmp_packs(bare) == [str(old)]

    def test_folder_without_bare_metadata_is_not_swept(self, tmp_path: Path) -> None:
        # No ``.git`` and no HEAD/config/refs: this is just a folder of files.
        folder = tmp_path / "data"
        kept = _plant(folder / "objects" / "pack", "tmp_pack_userfile", age_s=_OLD)
        assert reap_stale_tmp_packs(folder) == []
        assert kept.exists()

    def test_checkout_project_objects_pack_is_never_swept(self, tmp_path: Path) -> None:
        # A checkout whose tree has its own top-level ``objects/pack``: only
        # ``.git/objects/pack`` is git's, the tree's files are project data.
        clone, pack_dir = _plain_clone(tmp_path)
        git_old = _plant(pack_dir, "tmp_pack_git", age_s=_OLD)
        project = _plant(clone / "objects" / "pack", "tmp_pack_project", age_s=_OLD)
        (clone / "refs").mkdir()
        (clone / "HEAD").write_text("x\n", encoding="utf-8")
        (clone / "config").write_text("x\n", encoding="utf-8")
        assert reap_stale_tmp_packs(clone) == [str(git_old)]
        assert project.exists(), "a working-tree file must never be reaped"

    def test_gitfile_worktree_reaps_from_the_common_object_store(self, tmp_path: Path) -> None:
        # A linked worktree: `.git` is a FILE naming a per-worktree gitdir,
        # whose `commondir` points back at the shared object store -- where
        # its fetches write their temp packs.
        main_pack = tmp_path / "main" / ".git" / "objects" / "pack"
        wt_gitdir = tmp_path / "main" / ".git" / "worktrees" / "wt"
        wt = tmp_path / "wt"
        wt.mkdir()
        (wt / ".git").write_text(f"gitdir: {wt_gitdir}\n", encoding="utf-8")
        wt_gitdir.mkdir(parents=True)
        (wt_gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        old = _plant(main_pack, "tmp_pack_from_worktree", age_s=_OLD)
        assert reap_stale_tmp_packs(wt) == [str(old)]
        assert not old.exists()

    def test_relative_gitfile_target_resolves_against_the_clone(self, tmp_path: Path) -> None:
        clone = tmp_path / "clone"
        gitdir = clone / "real-gitdir"
        pack_dir = gitdir / "objects" / "pack"
        clone.mkdir(parents=True)
        (clone / ".git").write_text("gitdir: ./real-gitdir\n", encoding="utf-8")
        old = _plant(pack_dir, "tmp_pack_rel", age_s=_OLD)
        assert reap_stale_tmp_packs(clone) == [str(old)]

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows drops a trailing space")
    def test_a_gitdir_name_ending_in_a_space_keeps_its_space(self, tmp_path: Path) -> None:
        # Git trims only the line terminator, so the gitdir is "real-gitdir ", and the
        # unspaced sibling's object store is another repository's, never touched.
        clone = tmp_path / "clone"
        clone.mkdir()
        (clone / ".git").write_text("gitdir: real-gitdir \n", encoding="utf-8")
        own = _plant(clone / "real-gitdir " / "objects" / "pack", "tmp_pack_own", age_s=_OLD)
        other = _plant(clone / "real-gitdir" / "objects" / "pack", "tmp_pack_other", age_s=_OLD)
        assert reap_stale_tmp_packs(clone) == [str(own)]
        assert other.exists()

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows drops a trailing space")
    def test_a_commondir_ending_in_a_space_keeps_its_space(self, tmp_path: Path) -> None:
        wt_gitdir = tmp_path / "main" / ".git" / "worktrees" / "wt"
        wt = tmp_path / "wt"
        wt.mkdir()
        (wt / ".git").write_text(f"gitdir: {wt_gitdir}\r\n", encoding="utf-8")
        wt_gitdir.mkdir(parents=True)
        (wt_gitdir / "commondir").write_text(f"{tmp_path / 'common '}\n", encoding="utf-8")
        own = _plant(tmp_path / "common " / "objects" / "pack", "tmp_pack_own", age_s=_OLD)
        other = _plant(tmp_path / "common" / "objects" / "pack", "tmp_pack_other", age_s=_OLD)
        assert reap_stale_tmp_packs(wt) == [str(own)]
        assert other.exists()

    def test_a_gitfile_without_gits_exact_prefix_names_no_gitdir(self, tmp_path: Path) -> None:
        # Git refuses "gitdir:<path>" with no space as an invalid gitfile.
        clone = tmp_path / "clone"
        _plant(clone / "real-gitdir" / "objects" / "pack", "tmp_pack_x", age_s=_OLD)
        (clone / ".git").write_text("gitdir:real-gitdir\n", encoding="utf-8")
        assert reap_stale_tmp_packs(clone) == []

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX names are bytes")
    def test_a_gitdir_name_that_is_not_utf8_is_read_as_its_bytes(self, tmp_path: Path) -> None:
        clone = tmp_path / "clone"
        clone.mkdir()
        raw = b"git\xffdir"
        (clone / ".git").write_bytes(b"gitdir: " + raw + b"\n")
        own = _plant(clone / os.fsdecode(raw) / "objects" / "pack", "tmp_pack_own", age_s=_OLD)
        other = _plant(clone / "git\ufffddir" / "objects" / "pack", "tmp_pack_other", age_s=_OLD)
        assert reap_stale_tmp_packs(clone) == [str(own)]
        assert other.exists()

    def test_a_refused_unlink_on_posix_leaves_the_files_mode(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # On POSIX the refusal is the directory's permission; a chmod of the file would
        # only change its mode and still not remove it.
        clone, pack_dir = _plain_clone(tmp_path)
        stale = _plant(pack_dir, "tmp_pack_kept", age_s=_OLD)
        mode = stale.stat().st_mode
        monkeypatch.setattr(git_tmp_packs, "IS_WINDOWS", False)

        def refused(path: str) -> None:
            raise PermissionError(13, "Permission denied", path)

        stub_os = types.SimpleNamespace(
            scandir=os.scandir, unlink=refused, chmod=lambda *a: pytest.fail("chmod"), path=os.path
        )
        monkeypatch.setattr(git_tmp_packs, "os", stub_os)
        assert reap_stale_tmp_packs(clone) == []
        assert stale.stat().st_mode == mode

    def test_an_empty_gitfile_pointer_names_no_gitdir(self, tmp_path: Path) -> None:
        # A half-written `.git` file: git refuses it, so the checkout's own files (here a
        # project folder that happens to be called objects/pack) are never reaped.
        clone = tmp_path / "clone"
        project = _plant(clone / "objects" / "pack", "tmp_pack_project", age_s=_OLD)
        (clone / ".git").write_text("gitdir: \n", encoding="utf-8")
        assert reap_stale_tmp_packs(clone) == []
        assert project.exists()

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
    def test_dotdot_after_a_linked_folder_is_the_link_targets_parent(self, tmp_path: Path) -> None:
        # "link/../g" is <link target's parent>/g on the file system; collapsing the text
        # would name clone/g, another repository's store.
        clone = tmp_path / "clone"
        deep = tmp_path / "elsewhere" / "deep"
        deep.mkdir(parents=True)
        clone.mkdir()
        (clone / "link").symlink_to(deep, target_is_directory=True)
        (clone / ".git").write_text("gitdir: link/../g\n", encoding="utf-8")
        own = _plant(tmp_path / "elsewhere" / "g" / "objects" / "pack", "tmp_pack_own", age_s=_OLD)
        other = _plant(clone / "g" / "objects" / "pack", "tmp_pack_other", age_s=_OLD)
        assert reap_stale_tmp_packs(clone) == [os.path.realpath(own)]
        assert other.exists()

    def test_a_pointer_through_a_missing_folder_names_no_store(self, tmp_path: Path) -> None:
        # "missing/../g" cannot be followed; resolving it as text would name clone/g.
        clone = tmp_path / "clone"
        other = _plant(clone / "g" / "objects" / "pack", "tmp_pack_other", age_s=_OLD)
        (clone / ".git").write_text("gitdir: missing/../g\n", encoding="utf-8")
        assert reap_stale_tmp_packs(clone) == []
        assert other.exists()

    def test_a_nul_byte_in_a_gitfile_raises_today(self, tmp_path: Path) -> None:
        # Pins today's behaviour, shared with core's reaper: the pointer is not skipped,
        # the open of its commondir raises. Deferred to the core-sharing follow-up
        # (kirodotdev/KiroCrew#54945), which flips this to "names no gitdir".
        clone = tmp_path / "clone"
        clone.mkdir()
        (clone / ".git").write_bytes(b"gitdir: a\0b\n")
        with pytest.raises(ValueError, match="null byte"):
            reap_stale_tmp_packs(clone)

    def test_entry_whose_stat_raises_is_skipped_not_fatal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clone, pack_dir = _plain_clone(tmp_path)
        good = _plant(pack_dir, "tmp_pack_good", age_s=_OLD)
        bad = _plant(pack_dir, "tmp_pack_bad", age_s=_OLD)
        fake_entries: list[Any] = [_FakeEntry(bad), _FakeEntry(good)]
        # Patch the module's view of os, not the global module: the suite's
        # tmp-dir cleanup rmtree's THROUGH os.scandir, so a leaked global patch
        # would break teardown itself.
        stub_os = types.SimpleNamespace(
            scandir=lambda target: iter(fake_entries),
            unlink=os.unlink,
            path=os.path,
        )
        monkeypatch.setattr(git_tmp_packs, "os", stub_os)
        assert reap_stale_tmp_packs(clone) == [str(good)]
        assert good.exists() is False
        assert bad.exists(), "the poisoned entry must not take the sweep down"

    def test_scandir_failure_is_swallowed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clone, _pack_dir = _plain_clone(tmp_path)

        def boom(target: object) -> Any:
            raise OSError("permission denied")

        stub_os = types.SimpleNamespace(scandir=boom, unlink=os.unlink, path=os.path)
        monkeypatch.setattr(git_tmp_packs, "os", stub_os)
        assert reap_stale_tmp_packs(clone) == []

    def test_injection_now_pins_the_clock(self, tmp_path: Path) -> None:
        clone, pack_dir = _plain_clone(tmp_path)
        target = _plant(pack_dir, "tmp_pack_frozen")
        # A file planted "now" is stale from the vantage of a far-future clock,
        # and a zero threshold reaps everything -- both via the same entry
        # point, so tests never sleep to make a file old.
        assert reap_stale_tmp_packs(clone, max_age_s=0.0, now=time.time() + 1.0) == [str(target)]


def test_threshold_is_twice_the_largest_bounded_calling_fetch() -> None:
    # The safety argument for reaping is "no fetch of ours can still own this
    # file", and it only holds for BOUNDED callers: the largest fetch ceiling a
    # caller of this helper is expected to set is 300s, so the threshold must
    # stay above that bound. (A fetch with no timeout gets a weaker claim: the
    # threshold vouches for a 10-minute-inert transfer.) Pin the ratio
    # so a future bigger bound forces a conscious revisit rather than a
    # silent race.
    assert TMP_PACK_MAX_AGE_S >= 2.0 * 300.0
