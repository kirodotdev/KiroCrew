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


def _patch_shutil(monkeypatch: pytest.MonkeyPatch, **calls: Any) -> None:
    monkeypatch.setattr(
        workspace_copy, "shutil", types.SimpleNamespace(**{**vars(shutil), **calls})
    )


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

    def test_past_the_named_entries_the_rest_are_counted(self, tmp_path, monkeypatch):
        src, names = tmp_path / "src", [f"j{n}" for n in range(workspace_copy._LEFT_OUT_NAMED + 3)]
        for name in names:
            (src / name).mkdir(parents=True)
        _mark_junctions(monkeypatch, *names)
        left_out = copy_workspace_tree(src, tmp_path / "dst", ignore=None)
        assert left_out[-1] == ("3", "more") and len(left_out) == len(names) - 2
        assert workspace_copy.left_out_line(*left_out[-1]).startswith("left 3 more entries out")


class TestFileErrors:  # ordinary files only, so no link privilege is needed
    def test_past_the_named_file_errors_the_rest_are_counted(self, tmp_path, monkeypatch):
        src = tmp_path / "src"
        src.mkdir()
        for n in range(workspace_copy._LEFT_OUT_NAMED + 5):
            (src / f"f{n}.txt").write_text("f", encoding="utf-8")

        def copy_file_range(*_args: Any, **_kwargs: Any) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(workspace_copy, "_copy_file_2", None)  # the handle path, as off Windows
        _patch_os(monkeypatch, copy_file_range=copy_file_range)
        with pytest.raises(shutil.Error) as raised:
            copy_workspace_tree(src, tmp_path / "dst", ignore=None)
        errors = raised.value.args[0]
        assert len(errors) == workspace_copy._LEFT_OUT_NAMED + 1 and "5 more" in errors[-1][2]

    def test_a_volume_that_makes_new_files_read_only_still_gets_their_bytes(
        self, tmp_path, monkeypatch
    ):
        """A mount that forces new files read-only (CIFS ``file_mode=0444``) refuses a second
        open for writing; the bytes go through the handle that made the file."""
        src, dst = tmp_path / "src", tmp_path / "dst"
        (src / "docs").mkdir(parents=True)
        (src / "docs" / "a.txt").write_bytes(b"a\r\nb")
        made: set[str] = set()

        def refused(name: str) -> PermissionError:
            return PermissionError(errno.EACCES, "Permission denied", name)

        def open_(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            if os.fspath(path) in made and flags & (os.O_WRONLY | os.O_RDWR):
                raise refused(os.fspath(path))
            fd = os.open(path, flags, *args, **kwargs)
            if flags & os.O_CREAT:
                made.add(os.fspath(path))
            return fd

        def copy2(source: Any, target: Any, **kwargs: Any) -> Any:
            if os.fspath(target) in made:  # copy2 opens the made file again, for writing
                raise refused(os.fspath(target))
            return shutil.copy2(source, target, **kwargs)

        monkeypatch.setattr(workspace_copy, "_copy_file_2", None)  # the handle path, as off Windows
        _patch_os(monkeypatch, open=open_)
        _patch_shutil(monkeypatch, copy2=copy2)
        assert copy_workspace_tree(src, dst, ignore=None) == []
        assert (dst / "docs" / "a.txt").read_bytes() == b"a\r\nb"

    @pytest.mark.parametrize(
        ("range_error", "sendfile_error", "used"),
        [
            (None, None, ["copy_file_range"]),
            (errno.EXDEV, None, ["copy_file_range", "sendfile"]),
            (errno.ENOSYS, errno.EINVAL, ["copy_file_range", "sendfile", "copyfileobj"]),
            (errno.EPERM, errno.EPERM, ["copy_file_range", "sendfile", "copyfileobj"]),  # seccomp
            (errno.ENOSPC, None, ["copy_file_range"]),  # a full volume raises; nothing else runs
        ],
    )
    def test_the_bytes_go_through_the_kernels_copy_first(
        self, tmp_path, monkeypatch, range_error, sendfile_error, used
    ):
        """``copy_file_range`` (a volume may share extents), then ``sendfile``, then a
        buffered copy, each giving way before its first byte on any error but ``ENOSPC``."""
        src, dst = tmp_path / "src", tmp_path / "dst"
        src.mkdir()
        (src / "a.bin").write_bytes(b"x" * 70_000)
        calls: list[str] = []

        def kernel(name: str, error: int | None) -> Callable[..., int]:
            def call(*args: Any) -> int:
                calls.append(name)
                if error is not None:
                    raise OSError(error, os.strerror(error))
                out_fd, in_fd = (args[1], args[0]) if name == "copy_file_range" else args[:2]
                data = os.read(in_fd, 4096)
                return os.write(out_fd, data) if data else 0

            return call

        def copyfileobj(*args: Any, **kwargs: Any) -> None:
            calls.append("copyfileobj")
            shutil.copyfileobj(*args, **kwargs)

        monkeypatch.setattr(workspace_copy, "_copy_file_2", None)  # the handle path, as off Windows
        monkeypatch.setattr(workspace_copy, "_SENDFILE_TO_A_FILE", True)  # as on Linux
        _patch_os(
            monkeypatch,
            copy_file_range=kernel("copy_file_range", range_error),
            sendfile=kernel("sendfile", sendfile_error),
        )
        _patch_shutil(monkeypatch, copyfileobj=copyfileobj)
        if range_error == errno.ENOSPC:
            with pytest.raises(shutil.Error) as raised:
                copy_workspace_tree(src, dst, ignore=None)
            assert [os.path.basename(t) for _, t, _ in raised.value.args[0]] == ["a.bin"]
            assert f"[Errno {errno.ENOSPC}]" in raised.value.args[0][0][2]  # whatever the language
        else:
            assert copy_workspace_tree(src, dst, ignore=None) == []
            assert (dst / "a.bin").read_bytes() == b"x" * 70_000
        assert list(dict.fromkeys(calls)) == used

    def test_off_linux_sendfile_is_not_tried(self, tmp_path, monkeypatch):
        """macOS's ``sendfile`` wants a socket and an int offset: off Linux the copy goes from
        ``copy_file_range`` (where there is one) straight to a buffered copy."""
        src, dst = tmp_path / "src", tmp_path / "dst"
        src.mkdir()
        (src / "a.bin").write_bytes(b"y" * 5_000)
        calls: list[str] = []

        def refuse(name: str) -> Callable[..., int]:
            def call(*_args: Any) -> int:
                calls.append(name)
                raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))

            return call

        monkeypatch.setattr(workspace_copy, "_copy_file_2", None)  # the handle path, as off Windows
        monkeypatch.setattr(workspace_copy, "_SENDFILE_TO_A_FILE", False)  # macOS and the rest
        _patch_os(
            monkeypatch, copy_file_range=refuse("copy_file_range"), sendfile=refuse("sendfile")
        )
        assert copy_workspace_tree(src, dst, ignore=None) == []
        assert calls == ["copy_file_range"]
        assert (dst / "a.bin").read_bytes() == b"y" * 5_000

    @pytest.mark.parametrize("native", ["copies", "denies"])
    def test_where_copy2_copies_natively_so_does_the_copy(self, tmp_path, monkeypatch, native):
        """Windows: ``CopyFile2`` keeps named streams (``Zone.Identifier``); told to fail on an
        existing name. On access denied with nothing made, the handle write copies instead."""
        src, dst = tmp_path / "src", tmp_path / "dst"
        src.mkdir()
        (src / "a.txt").write_bytes(b"a")
        calls: list[tuple[str, str, int]] = []

        def copy_file_2(source: str, target: str, flags: int) -> None:
            calls.append((os.path.basename(source), os.path.basename(target), flags))
            if native == "denies":
                exc = OSError(errno.EACCES, "Access is denied")
                exc.winerror = 5  # type: ignore[attr-defined]
                raise exc
            shutil.copyfile(source, target)

        monkeypatch.setattr(workspace_copy, "_copy_file_2", copy_file_2)
        monkeypatch.setattr(workspace_copy, "_COPY_FILE_FLAGS", 0x9)
        assert copy_workspace_tree(src, dst, ignore=None) == []
        assert calls == [("a.txt", "a.txt", 0x9)] and (dst / "a.txt").read_bytes() == b"a"

    @pytest.mark.parametrize("fails", ["made", "listed"])
    def test_past_the_named_folder_errors_the_rest_are_counted(self, tmp_path, monkeypatch, fails):
        src, dst = tmp_path / "src", tmp_path / "dst"
        folders = [src / f"d{n}" for n in range(workspace_copy._LEFT_OUT_NAMED + 4)]
        for folder in folders:
            folder.mkdir(parents=True)
        held: list[int] = []

        def full(name: Any, *args: Any, **kwargs: Any) -> None:
            if os.path.normpath(name) != os.fspath(dst):  # the root comes as "dst/."
                raise OSError(errno.ENOSPC, "No space left on device")
            os.makedirs(name, *args, **kwargs)

        def counted(*args: Any, **kwargs: Any) -> Any:
            try:
                return shutil.copytree(*args, **kwargs)
            except shutil.Error as exc:
                held.append(len(exc.args[0]))  # what copytree's own list held, past the cap
                raise

        def unlistable(path: Any) -> Any:
            if os.path.dirname(os.fspath(path)) == os.fspath(src):
                raise PermissionError(errno.EACCES, "Permission denied", os.fspath(path))
            return os.scandir(path)

        _patch_os(
            monkeypatch, **({"makedirs": full} if fails == "made" else {"scandir": unlistable})
        )
        _patch_shutil(monkeypatch, copytree=counted)  # the folders sit at the top: one level
        with pytest.raises(shutil.Error) as raised:
            copy_workspace_tree(src, dst, ignore=None)
        errors = raised.value.args[0]
        assert len(errors) == workspace_copy._LEFT_OUT_NAMED + 1 and "4 more" in errors[-1][2]
        assert max(held, default=0) == 0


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

    def test_links_under_a_folder_the_source_closes_are_made(self, tmp_path):
        src, dst = _link_source(tmp_path), tmp_path / "dst"
        os.symlink("d.txt", src / "shared" / "docs" / "e")
        for folder in (src / "shared" / "docs", src / "shared"):
            os.chmod(folder, 0o555)
        try:
            assert copy_workspace_tree(src, dst, ignore=None) == []
            assert stat.S_IMODE(os.stat(dst / "shared").st_mode) == 0o555
            assert os.readlink(dst / "shared" / "up") == os.path.join("..", "a.txt")
            assert os.readlink(dst / "shared" / "docs" / "e") == "d.txt"
        finally:
            for root in (src, dst):
                for folder in (root / "shared", root / "shared" / "docs"):
                    if folder.exists():
                        os.chmod(folder, stat.S_IRWXU)

    def test_each_folders_mode_and_flags_come_after_its_links(self, tmp_path, monkeypatch):
        src, dst, missing = _link_source(tmp_path), tmp_path / "dst", []
        real = shutil.copystat

        def copystat(source: Any, target: Any, **kwargs: Any) -> None:
            if os.path.isdir(source) and not os.path.islink(source):
                for entry in os.scandir(source):
                    if entry.is_symlink() and not os.path.lexists(os.path.join(target, entry.name)):
                        missing.append(entry.name)
            real(source, target, **kwargs)

        monkeypatch.setattr(shutil, "copystat", copystat)  # what copytree calls per folder
        assert copy_workspace_tree(src, dst, ignore=None) == []
        assert missing == []

    def test_an_existing_destination_is_refused_as_copytree_refuses_it(self, tmp_path):
        (tmp_path / "dst").mkdir()
        with pytest.raises(FileExistsError):
            copy_workspace_tree(_link_source(tmp_path), tmp_path / "dst", ignore=None)

    def test_a_folder_already_in_the_copy_is_refused_not_merged(self, tmp_path):
        """Two source folders one name in the copy (``Build``, ``build`` on a case-blind volume)."""
        src, dst = _link_source(tmp_path), tmp_path / "dst"
        (src / "z").mkdir()
        (src / "z" / "f.txt").write_text("z", encoding="utf-8")

        def ignore(directory: str, names: list[str]) -> set[str]:
            if os.path.basename(directory) == "z":  # its own call runs before its folder is made
                (dst / "z").mkdir()
            return set()

        with pytest.raises(shutil.Error) as raised:
            copy_workspace_tree(src, dst, ignore=ignore)
        assert any(target == os.path.join(dst, "z") for _, target, _ in raised.value.args[0])
        assert not (dst / "z" / "f.txt").exists()

    def test_a_file_whose_name_a_link_holds_is_refused_not_written_through(
        self, tmp_path, monkeypatch
    ):
        """A file and a link one name in the copy (``A``, ``a`` on a case-blind volume)."""
        src, dst, outside = _link_source(tmp_path), tmp_path / "dst", tmp_path / "outside.txt"
        outside.write_text("kept", encoding="utf-8")
        real = workspace_copy._make_link

        def make_link(path: str, target: str) -> None:
            real(path, target)
            if os.path.basename(target) == "b-file-link":  # the link that takes a.txt's name
                os.symlink(outside, os.path.join(os.path.dirname(target), "a.txt"))

        monkeypatch.setattr(workspace_copy, "_make_link", make_link)
        with pytest.raises(shutil.Error) as raised:
            copy_workspace_tree(src, dst, ignore=None)
        assert any(target == os.path.join(dst, "a.txt") for _, target, _ in raised.value.args[0])
        assert outside.read_text(encoding="utf-8") == "kept"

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

    def test_a_copy_into_a_new_folder_inside_the_source_does_not_copy_itself(self, tmp_path):
        src = _link_source(tmp_path)
        assert copy_workspace_tree(src, src / "new" / "copy", ignore=None) == []
        assert not (src / "new" / "copy" / "new").exists()
        assert os.readlink(src / "new" / "copy" / "shared" / "up") == os.path.join("..", "a.txt")

    def test_past_the_named_errors_the_rest_are_counted(self, tmp_path, monkeypatch):
        src = tmp_path / "src"
        src.mkdir()
        for n in range(workspace_copy._LEFT_OUT_NAMED + 3):
            os.symlink("missing", src / f"l{n}")

        def symlink(*_args: Any, **_kwargs: Any) -> None:
            raise OSError(errno.EIO, "I/O error")

        _patch_os(monkeypatch, symlink=symlink)
        with pytest.raises(shutil.Error) as raised:
            copy_workspace_tree(src, tmp_path / "dst", ignore=None)
        errors = raised.value.args[0]
        assert len(errors) == workspace_copy._LEFT_OUT_NAMED + 1 and "3 more" in errors[-1][2]

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
    def test_copytrees_own_errors_and_the_links_are_both_raised(self, tmp_path, monkeypatch):
        src = _link_source(tmp_path)
        os.mkfifo(src / "pipe")  # copytree refuses a named pipe

        def symlink(*_args: Any, **_kwargs: Any) -> None:
            raise OSError(errno.EIO, "I/O error")

        _patch_os(monkeypatch, symlink=symlink)
        with pytest.raises(shutil.Error) as raised:
            copy_workspace_tree(src, tmp_path / "dst", ignore=None)
        failed = sorted(os.path.basename(path) for path, _, _ in raised.value.args[0])
        assert failed == ["b-file-link", "dangling", "docs", "pipe", "up"]

    def test_the_native_copy_refuses_a_name_a_dangling_link_holds(self, tmp_path, monkeypatch):
        """A file whose name a dangling link already holds (``a`` beside ``A`` on a case-blind
        volume) fails, as any name the copy holds does; ``CopyFile2`` is never called."""
        (tmp_path / "a.txt").write_bytes(b"a")
        target = tmp_path / "copy.txt"
        os.symlink(tmp_path / "new.txt", target)  # dangling: nothing is at new.txt
        calls: list[str] = []

        def copy_file_2(source: str, target: str, flags: int) -> None:
            calls.append(target)
            shutil.copyfile(source, target)  # follows the link, as the native copy does

        monkeypatch.setattr(workspace_copy, "_copy_file_2", copy_file_2)
        with pytest.raises(FileExistsError):
            workspace_copy._copy_new(os.fspath(tmp_path / "a.txt"), os.fspath(target))
        assert calls == [] and not (tmp_path / "new.txt").exists()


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
