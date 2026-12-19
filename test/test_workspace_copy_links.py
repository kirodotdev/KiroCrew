"""Junctions and links in a workspace copy. On Linux a real folder stands in for a junction
through ``platform_compat.is_link_or_junction``; ``TestOnWindows`` makes real ones."""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import stat
import sys
import types
import unittest.mock
from pathlib import Path
from typing import Any, Callable

import pytest
from test_workspace_copy_looping_link import (  # noqa: F401 - autouse fixture: quiets the SEL audit
    _create_with_cli,
    _create_with_dashboard,
    _mark_secret_sensitive,
    _mock_sel,
)

from conftest import make_dir_link, requires_symlinks
from kiro_crew import platform_compat, workspace_copy
from kiro_crew.workspace_copy import copy_workspace_tree

_real_is_link_or_junction = platform_compat.is_link_or_junction


def _patch_os(monkeypatch: pytest.MonkeyPatch, **calls: Any) -> None:
    monkeypatch.setattr(workspace_copy, "os", types.SimpleNamespace(**{**vars(os), **calls}))


def _stat(mode: int = 0o120777, **fields: Any) -> types.SimpleNamespace:
    return types.SimpleNamespace(st_atime_ns=0, st_mtime_ns=0, st_mode=mode, **fields)


def _mark_junctions(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    def is_link_or_junction(path: Any) -> bool:
        return os.path.basename(os.fspath(path)) in names or _real_is_link_or_junction(path)

    monkeypatch.setattr(platform_compat, "is_link_or_junction", is_link_or_junction)


def _symlink_recording(calls: list[tuple[str, bool]]) -> Callable[..., None]:
    def symlink(src: Any, dst: Any, target_is_directory: bool = False, **kw: Any) -> None:
        calls.append((os.path.basename(os.fspath(dst)), target_is_directory))
        os.symlink(src, dst, target_is_directory, **kw)  # only workspace_copy's os is patched

    return symlink


def _no_privilege(*_args: Any, **_kwargs: Any) -> None:
    exc = OSError(22, "A required privilege is not held by the client")
    exc.winerror = 1314  # type: ignore[attr-defined]
    raise exc


def _tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


def _after_copytree(monkeypatch: pytest.MonkeyPatch, then: Callable[[], Any]) -> None:
    def copytree(*args: Any, **kwargs: Any) -> None:
        shutil.copytree(*args, **kwargs)
        then()

    patched = types.SimpleNamespace(copytree=copytree, Error=shutil.Error)
    monkeypatch.setattr(workspace_copy, "shutil", patched)  # this module's binding alone


def _link_source(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    (src / "shared" / "docs").mkdir(parents=True)
    (src / "shared" / "docs" / "d.txt").write_text("d", encoding="utf-8")
    (src / "a.txt").write_text("a", encoding="utf-8")
    os.symlink(os.path.join("shared", "docs"), src / "docs", target_is_directory=True)
    os.symlink("a.txt", src / "b-file-link")
    os.symlink("missing", src / "dangling")
    os.symlink(os.path.join("..", "a.txt"), src / "shared" / "up")
    return src


def _staging_source(tmp_path: Path) -> Path:
    src = tmp_path / "workspace-staging"
    for ext in (src / "ext", src / "nested" / "ext"):
        ext.mkdir(parents=True)
        (ext / "from-outside.txt").write_text("o", encoding="utf-8")
    (src / "nested" / "keep.txt").write_text("k", encoding="utf-8")
    (src / "notes.md").write_text("notes\n", encoding="utf-8")
    (src / "secret.txt").write_text("hidden\n", encoding="utf-8")
    return src


class TestJunctions:
    def test_a_junction_is_never_walked_at_any_depth_and_is_named(self, tmp_path, monkeypatch):
        _mark_junctions(monkeypatch, "ext")
        left_out = copy_workspace_tree(_staging_source(tmp_path), tmp_path / "dst", ignore=None)
        assert _tree(tmp_path / "dst") == ["nested", "nested/keep.txt", "notes.md", "secret.txt"]
        assert sorted(left_out) == [("ext", "junction"), ("nested/ext", "junction")]


@requires_symlinks
class TestLinks:
    def test_a_dir_link_stays_a_dir_link_whatever_the_order(self, tmp_path, monkeypatch):
        src, dst, calls = _link_source(tmp_path), tmp_path / "dst", []
        _patch_os(monkeypatch, symlink=_symlink_recording(calls))
        assert copy_workspace_tree(src, dst, ignore=None) == []
        kinds = {"b-file-link": 0, "dangling": 0, "docs": sys.platform == "win32", "up": 0}
        assert sorted(calls) == sorted(kinds.items())  # elsewhere os.symlink ignores the type
        assert (dst / "docs" / "d.txt").read_text(encoding="utf-8") == "d"
        assert (dst / "shared" / "up").read_text(encoding="utf-8") == "a"
        assert os.readlink(dst / "dangling") == "missing"

    @pytest.mark.parametrize("mode", [0o555, 0o055])  # 0o055: another account's folder's mode
    def test_links_under_a_folder_copytree_closed_are_made(self, tmp_path, monkeypatch, mode):
        src, copied, seen = _link_source(tmp_path), tmp_path / "dst", []  # the copy's root
        os.symlink("d.txt", src / "shared" / "docs" / "e")  # beneath it, a folder further down
        _after_copytree(monkeypatch, lambda: (os.chmod(copied, mode), seen.append(os.stat(copied))))
        assert copy_workspace_tree(src, tmp_path / "dst", ignore=None) == []
        after = os.stat(copied)
        os.chmod(copied, stat.S_IRWXU)
        assert (after.st_mode, after.st_mtime_ns) == (seen[0].st_mode, seen[0].st_mtime_ns)
        assert os.readlink(copied / "shared" / "up") == os.path.join("..", "a.txt")
        assert os.readlink(copied / "shared" / "docs" / "e") == "d.txt"

    def test_a_blocking_folder_flag_is_lifted_and_put_back(self, tmp_path, monkeypatch):
        src, calls = _link_source(tmp_path), []
        locked = lambda p, *a, **k: _stat(0o40755, st_flags=stat.UF_IMMUTABLE | 0x1)  # noqa: E731
        chflags = lambda p, f: calls.append((os.path.basename(p), f))  # noqa: E731
        _patch_os(monkeypatch, stat=locked, chflags=chflags, utime=lambda *a, **k: None)
        copy_workspace_tree(src, tmp_path / "dst", ignore=None)
        assert calls.index(("shared", 0x1)) < calls.index(("shared", stat.UF_IMMUTABLE | 0x1))

    def test_a_link_swapped_after_the_walk_touches_nothing_outside(self, tmp_path, monkeypatch):
        src, outside = _link_source(tmp_path), tmp_path / "a.txt"
        outside.write_text("o", encoding="utf-8")
        os.chmod(outside, 0o644)
        os.unlink(src / "b-file-link")
        os.symlink(outside, src / "b-file-link")
        before, linkto = os.stat(outside), os.readlink(src / "b-file-link")

        def swap() -> None:
            os.unlink(src / "b-file-link")
            (src / "b-file-link").write_text("swapped", encoding="utf-8")
            os.chmod(src / "b-file-link", 0o600)

        _after_copytree(monkeypatch, swap)
        copy_workspace_tree(src, tmp_path / "dst", ignore=None)
        assert os.readlink(tmp_path / "dst" / "b-file-link") == linkto
        after = os.stat(outside)
        assert (after.st_mode, after.st_mtime_ns) == (before.st_mode, before.st_mtime_ns)

    @pytest.mark.parametrize("code", [errno.ENOTSUP, errno.EPERM])
    def test_the_walks_lstat_gives_type_xattrs_and_flags(self, tmp_path, monkeypatch, code):
        """Type (the Windows flag), xattrs and flags come from the walk, under copystat's rules."""
        src, made, calls = _link_source(tmp_path), [], []
        attrs = {str(src / "dangling"): stat.FILE_ATTRIBUTE_DIRECTORY}.get
        chflags = unittest.mock.Mock(side_effect=OSError(code, "flags"))
        os_calls = dict(listxattr=lambda p, **k: ["user.tag"], getxattr=lambda p, n, **k: b"v")
        os_calls.update(lstat=lambda p: _stat(st_flags=1, st_file_attributes=attrs(str(p), 0)))
        os_calls.update(symlink=_symlink_recording(calls), chflags=chflags)
        os_calls.update(setxattr=lambda p, n, v, **k: made.append(os.path.basename(p)))
        _patch_os(monkeypatch, supports_follow_symlinks={chflags}, **os_calls)
        with pytest.raises(shutil.Error) if code == errno.EPERM else contextlib.nullcontext():
            copy_workspace_tree(src, tmp_path / "dst", ignore=None)
        assert sorted(made) == ["b-file-link", "dangling", "docs", "up"]
        assert ("dangling", True) in calls and ("docs", False) in calls  # the flag alone decides

    def test_without_the_privilege_links_are_named_and_files_copy(self, tmp_path, monkeypatch):
        src = _link_source(tmp_path)
        _patch_os(monkeypatch, symlink=_no_privilege)
        left_out, dst = copy_workspace_tree(src, tmp_path / "dst", ignore=None), tmp_path / "dst"
        names = ["b-file-link", "dangling", "docs", "shared/up"]
        assert sorted(left_out) == [(n, "link") for n in names]
        assert _tree(dst) == ["a.txt", "shared", "shared/docs", "shared/docs/d.txt"]

    def test_a_link_the_ignore_drops_or_in_a_dropped_folder_is_skipped(self, tmp_path, monkeypatch):
        src, calls = _link_source(tmp_path), []
        _patch_os(monkeypatch, symlink=_symlink_recording(calls))
        ignore = lambda d, names: {n for n in names if n in ("docs", "shared")}  # noqa: E731
        copy_workspace_tree(src, tmp_path / "dst", ignore=ignore)
        assert sorted(name for name, _ in calls) == ["b-file-link", "dangling"]


class TestCreatePaths:
    @requires_symlinks
    @pytest.mark.parametrize("closed", [False, True])  # True: stderr's reader has gone away
    def test_cli_names_what_it_left_out_keeps_files(self, tmp_path, monkeypatch, capsys, closed):
        _mark_secret_sensitive(monkeypatch)
        os.symlink("notes.md", _staging_source(tmp_path) / "a-link")
        _mark_junctions(monkeypatch, "ext")
        _patch_os(monkeypatch, symlink=_no_privilege)
        pipe = types.SimpleNamespace(write=unittest.mock.Mock(side_effect=BrokenPipeError))
        monkeypatch.setattr(sys, "stderr", pipe if closed else sys.stderr)
        ended, dst = _create_with_cli(tmp_path)
        assert ended == "returned; registered=True" and not list(tmp_path.glob(".*staging*"))
        assert _tree(dst) == ["nested", "nested/keep.txt", "notes.md"]
        err = "" if closed else capsys.readouterr().err
        assert closed or "left 'ext' out of the copy (a directory junction)" in err
        assert closed or "left 'a-link' out of the copy" in err and "nothing was copied" not in err

    @pytest.mark.asyncio
    async def test_dashboard_logs_a_junction_it_leaves_out(self, tmp_path, monkeypatch, caplog):
        _mark_secret_sensitive(monkeypatch)
        _staging_source(tmp_path)
        _mark_junctions(monkeypatch, "ext")
        ended, dst = await _create_with_dashboard(tmp_path)
        assert ended == "200; registered=True" and "left 'ext' out of the copy" in caplog.text
        assert _tree(dst) == ["nested", "nested/keep.txt", "notes.md"]


@pytest.mark.skipif(sys.platform != "win32", reason="real junctions and link types are Windows")
class TestOnWindows:
    def test_real_junctions_to_outside_and_to_an_ancestor_are_left_out(self, tmp_path):
        (outside := tmp_path / "outside").mkdir()
        (outside / "big.bin").write_text("x", encoding="utf-8")
        (src := tmp_path / "src").mkdir()
        (src / "a.txt").write_text("a", encoding="utf-8")
        make_dir_link(src / "ext", outside)
        make_dir_link(src / "loop", src)
        try:
            left_out = copy_workspace_tree(src, tmp_path / "dst", ignore=None)
            assert _tree(tmp_path / "dst") == ["a.txt"]
            assert sorted(left_out) == [("ext", "junction"), ("loop", "junction")]
        finally:
            os.rmdir(src / "ext")
            os.rmdir(src / "loop")

    @requires_symlinks
    def test_a_real_directory_link_sorting_first_opens_as_a_folder(self, tmp_path):
        assert not copy_workspace_tree(_link_source(tmp_path), dst := tmp_path / "dst", ignore=None)
        attrs = os.lstat(dst / "docs").st_file_attributes  # type: ignore[attr-defined]
        assert attrs & stat.FILE_ATTRIBUTE_DIRECTORY
        assert os.listdir(dst / "docs") == ["d.txt"]

    @requires_symlinks
    def test_a_file_link_whose_target_is_now_a_folder_stays_a_file_link(self, tmp_path):
        (src := tmp_path / "src").mkdir()
        os.symlink("target", src / "file-link")  # a file link: nothing is at "target" yet
        (src / "target").mkdir()  # then the name became a folder
        (src / "target" / "t.txt").write_text("t", encoding="utf-8")
        before = os.lstat(src / "file-link").st_file_attributes  # type: ignore[attr-defined]
        assert not before & stat.FILE_ATTRIBUTE_DIRECTORY
        assert not copy_workspace_tree(src, dst := tmp_path / "dst", ignore=None)
        attrs = os.lstat(dst / "file-link").st_file_attributes  # type: ignore[attr-defined]
        assert not attrs & stat.FILE_ATTRIBUTE_DIRECTORY
        assert os.readlink(dst / "file-link") == "target"


class TestWindowsLinkType:
    """``os.symlink`` on Windows types a link by its target's current kind; the copy keeps the
    recorded kind (the real API call is pinned by ``TestOnWindows``)."""

    @pytest.mark.parametrize(
        ("is_dir", "folder_now", "native"),
        [(False, True, True), (False, False, False), (True, True, False), (True, False, False)],
    )
    def test_only_a_file_link_to_a_folder_bypasses_os_symlink(
        self, monkeypatch, is_dir, folder_now, native
    ):
        calls: list[str] = []
        monkeypatch.setattr(workspace_copy.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(workspace_copy, "_names_a_folder_now", lambda *_: folder_now)
        monkeypatch.setattr(
            workspace_copy, "_make_file_link_on_windows", lambda *_: calls.append("api")
        )
        _patch_os(monkeypatch, symlink=lambda *_a: calls.append("os"))
        workspace_copy._symlink("target", "link", is_dir)
        assert calls == ["api" if native else "os"]

    def test_off_windows_the_type_goes_to_os_symlink(self, monkeypatch):
        calls: list[tuple[Any, ...]] = []
        monkeypatch.setattr(workspace_copy.platform_compat, "IS_WINDOWS", False)
        _patch_os(monkeypatch, symlink=lambda *a: calls.append(a))
        workspace_copy._symlink("target", "link", False)
        assert calls == [("target", "link", False)]
