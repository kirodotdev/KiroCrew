"""The Windows pinned-directory containment check, driven through stand-ins.

``PinnedDirectory`` deletes and descends on Windows only after the kernel's final path
of the opened entry proves it sits in the pinned directory. These tests drive the three
helpers behind that with stand-ins for ``kernel32`` and ``msvcrt``, so they run on every
host, including the ones coverage is measured on; the real Windows behaviour is
exercised in ``test_trash_pinned_sibling_removal.py``.
"""

from __future__ import annotations

import errno
import os
import types
from pathlib import Path
from typing import Any

import pytest
from platform_compat_coverage_helpers import _Fn

from conftest import requires_symlinks
from kiro_crew import platform_compat as pc
from kiro_crew import platform_compat_links as pcl


def _kernel32(monkeypatch: pytest.MonkeyPatch, **entry_points: Any) -> None:
    """Make ``ctypes.WinDLL("kernel32")`` answer with *entry_points*."""
    namespace = types.SimpleNamespace(**entry_points)
    monkeypatch.setattr(pcl.ctypes, "WinDLL", lambda name, **_kw: namespace, raising=False)
    # Through the facade: ``msvcrt`` is bound by more than one owner module.
    monkeypatch.setattr(
        pc, "msvcrt", types.SimpleNamespace(get_osfhandle=lambda fd: fd), raising=False
    )


def _final_path_returning(path: str) -> _Fn:
    def impl(_handle: Any, buffer: Any, _size: Any, _flags: Any) -> int:
        if not path:
            return 0
        buffer.value = path
        return len(path)

    return _Fn(impl)


class TestFinalPath:
    @pytest.mark.parametrize(
        ("kernel", "expected"),
        [
            ("\\\\?\\C:\\store\\trash", "C:\\store\\trash"),
            ("\\\\?\\UNC\\host\\share\\trash", "\\\\host\\share\\trash"),
            ("\\Device\\HarddiskVolume3\\store", "\\Device\\HarddiskVolume3\\store"),
            ("", None),
        ],
    )
    def test_the_prefix_is_stripped_and_a_failure_reads_as_none(
        self, monkeypatch: pytest.MonkeyPatch, kernel: str, expected: str | None
    ) -> None:
        _kernel32(monkeypatch, GetFinalPathNameByHandleW=_final_path_returning(kernel))
        assert pcl._win_final_path(3) == expected


class TestCheckWithin:
    def _finals(self, monkeypatch: pytest.MonkeyPatch, table: dict[tuple[int, int], str]) -> None:
        monkeypatch.setattr(pcl, "_win_final_path", lambda fd, flags=0: table.get((fd, flags)))

    def test_a_direct_child_passes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._finals(monkeypatch, {(1, 0): r"C:\t", (2, 0): r"C:\t\a"})
        pcl._win_check_within(1, 2, "a")

    def test_an_entry_reached_through_a_redirect_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._finals(monkeypatch, {(1, 0): r"C:\t", (2, 0): r"C:\outside\a"})
        with pytest.raises(OSError) as raised:
            pcl._win_check_within(1, 2, "a")
        assert raised.value.errno == errno.EXDEV

    def test_case_is_not_folded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._finals(monkeypatch, {(1, 0): r"C:\Trash", (2, 0): r"C:\trash\a"})
        with pytest.raises(OSError):
            pcl._win_check_within(1, 2, "a")

    def test_the_nt_name_is_used_where_there_is_no_dos_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._finals(monkeypatch, {(1, 2): r"\Device\V\t", (2, 2): r"\Device\V\t\a"})
        pcl._win_check_within(1, 2, "a")

    def test_an_unreadable_pair_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._finals(monkeypatch, {})
        with pytest.raises(OSError):
            pcl._win_check_within(1, 2, "a")


class TestUnlinkWithin:
    @pytest.fixture
    def entry(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[int]:
        """Open a real file as the 'entry handle' and record every disposition call."""
        target = tmp_path / "entry"
        target.write_text("x")
        monkeypatch.setattr(
            pcl, "_win_open_without_following", lambda path, access: os.open(target, os.O_RDONLY)
        )
        monkeypatch.setattr(pcl, "_win_check_within", lambda directory_fd, fd, path: None)
        monkeypatch.setattr(pcl, "win_fd_is_link", lambda fd: False)
        monkeypatch.setattr(pcl.ctypes, "get_last_error", lambda: 5, raising=False)
        monkeypatch.setattr(
            pcl.ctypes, "WinError", lambda code: OSError(code, "refused"), raising=False
        )
        calls: list[int] = []

        def disposition(_handle: Any, info_class: int, *_rest: Any) -> int:
            calls.append(info_class)
            return 1

        _kernel32(monkeypatch, SetFileInformationByHandle=_Fn(disposition))
        return calls

    def _unlink_with_attributes(
        self, monkeypatch: pytest.MonkeyPatch, value: int, *, directory: bool = False
    ) -> None:
        """Call the helper while the entry handle reports *value* as its attributes.

        Scoped to the call: a patched ``os.fstat`` left in place would also answer for
        pytest's own teardown of ``tmp_path``.
        """
        with monkeypatch.context() as patched:
            patched.setattr(
                pcl.os, "fstat", lambda fd: types.SimpleNamespace(st_file_attributes=value)
            )
            pcl._win_unlink_within(1, "a", directory=directory)

    def test_a_file_is_deleted_through_its_handle(self, entry: list[int]) -> None:
        pcl._win_unlink_within(1, "a")
        assert entry == [4], "FileDispositionInfo, issued once"

    def test_a_real_directory_is_not_unlinked(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(IsADirectoryError):
            self._unlink_with_attributes(monkeypatch, 0x10)
        assert entry == []

    def test_rmdir_refuses_a_link(self, entry: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pcl, "win_fd_is_link", lambda fd: True)
        with pytest.raises(NotADirectoryError):
            self._unlink_with_attributes(monkeypatch, 0x10 | 0x400, directory=True)
        assert entry == []

    def test_rmdir_takes_a_non_link_reparse_directory(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._unlink_with_attributes(monkeypatch, 0x10 | 0x400, directory=True)
        assert entry == [4]

    def test_a_refused_disposition_raises(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _kernel32(monkeypatch, SetFileInformationByHandle=_Fn(lambda *_args: 0))
        with pytest.raises(OSError):
            pcl._win_unlink_within(1, "a")

    @pytest.mark.parametrize(("value", "directory"), [(0x01, False), (0x21, False), (0x11, True)])
    def test_a_read_only_entry_is_cleared_through_its_handle_before_the_delete(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch, value: int, directory: bool
    ) -> None:
        self._unlink_with_attributes(monkeypatch, value, directory=directory)
        assert entry == [0, 4], "FileBasicInfo clears the bit, then FileDispositionInfo"

    @pytest.mark.parametrize(("value", "cleared"), [(0x01, 0x80), (0x21, 0x20)])
    def test_the_clear_writes_the_other_bits_or_normal(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch, value: int, cleared: int
    ) -> None:
        written: list[int] = []

        def recording(_handle: Any, info_class: int, info: Any, _size: Any) -> int:
            if info_class == 0:
                written.append(info._obj.FileAttributes)
            return 1

        _kernel32(monkeypatch, SetFileInformationByHandle=_Fn(recording))
        self._unlink_with_attributes(monkeypatch, value)
        assert written == [cleared]

    def test_a_read_only_file_link_is_cleared_and_deleted_through_its_own_handle(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        written: list[int] = []
        handles: list[Any] = []
        asked: list[int] = []

        def recording(handle: Any, info_class: int, info: Any, _size: Any) -> int:
            entry.append(info_class)
            handles.append(handle.value)
            if info_class == 0:
                written.append(info._obj.FileAttributes)
            return 1

        def is_link(fd: int) -> bool:
            asked.append(fd)
            return True

        monkeypatch.setattr(pcl, "win_fd_is_link", is_link)
        _kernel32(monkeypatch, SetFileInformationByHandle=_Fn(recording))
        self._unlink_with_attributes(monkeypatch, 0x01 | 0x400)
        assert asked
        assert entry == [0, 4]
        assert len(set(handles)) == 1
        assert written == [0x400]

    def test_the_entry_is_opened_with_write_attributes(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        accesses: list[int] = []

        def opening(path: str, access: int) -> int:
            accesses.append(access)
            return os.open(tmp_path / "entry", os.O_RDONLY)

        monkeypatch.setattr(pcl, "_win_open_without_following", opening)
        pcl._win_unlink_within(1, "a")
        assert len(accesses) == 1
        assert accesses[0] & pcl._WIN_FILE_WRITE_ATTRIBUTES
        assert accesses[0] & pcl._WIN_DELETE

    def test_an_entry_refusing_write_attributes_is_deleted_without_a_clear(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        accesses: list[int] = []

        def access_denied(path: str, access: int) -> int:
            accesses.append(access)
            if access & pcl._WIN_FILE_WRITE_ATTRIBUTES:
                refused = PermissionError(errno.EACCES, "refused", path)
                refused.winerror = 5  # type: ignore[attr-defined]
                raise refused
            return os.open(tmp_path / "entry", os.O_RDONLY)

        monkeypatch.setattr(pcl, "_win_open_without_following", access_denied)
        self._unlink_with_attributes(monkeypatch, 0x21)
        assert accesses == [
            pcl._WIN_FILE_READ_ATTRIBUTES | pcl._WIN_FILE_WRITE_ATTRIBUTES | pcl._WIN_DELETE,
            pcl._WIN_FILE_READ_ATTRIBUTES | pcl._WIN_DELETE,
        ]
        assert entry == [4]

        entry.clear()
        _kernel32(monkeypatch, SetFileInformationByHandle=_Fn(lambda _h, c, *_r: entry.append(c)))
        with pytest.raises(OSError):
            self._unlink_with_attributes(monkeypatch, 0x21)
        assert entry == [4], "no FileBasicInfo call on a handle without write-attributes"

    def test_a_sharing_violation_is_raised_from_the_one_open(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        accesses: list[int] = []
        held = PermissionError(errno.EACCES, "held open", "a")
        held.winerror = 32  # type: ignore[attr-defined]

        def sharing_violation(path: str, access: int) -> int:
            accesses.append(access)
            raise held

        monkeypatch.setattr(pcl, "_win_open_without_following", sharing_violation)
        with pytest.raises(PermissionError) as raised:
            pcl._win_unlink_within(1, "a")
        assert raised.value is held
        assert len(accesses) == 1
        assert entry == []

    def test_a_refused_clear_still_tries_the_delete(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[int] = []

        def refusing_clear(_handle: Any, info_class: int, *_rest: Any) -> int:
            calls.append(info_class)
            return 0 if info_class == 0 else 1

        _kernel32(monkeypatch, SetFileInformationByHandle=_Fn(refusing_clear))
        self._unlink_with_attributes(monkeypatch, 0x31, directory=True)
        assert calls == [0, 4]

    def test_a_refused_clear_and_delete_restores_nothing(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[int] = []

        def refusing(_handle: Any, info_class: int, *_rest: Any) -> int:
            calls.append(info_class)
            return 0

        _kernel32(monkeypatch, SetFileInformationByHandle=_Fn(refusing))
        with pytest.raises(OSError):
            self._unlink_with_attributes(monkeypatch, 0x21)
        assert calls == [0, 4]

    def test_a_refused_delete_sets_the_read_only_bit_again(
        self, entry: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple[int, int | None]] = []

        def refusing_delete(_handle: Any, info_class: int, info: Any, _size: Any) -> int:
            attrs = info._obj.FileAttributes if info_class == 0 else None
            calls.append((info_class, attrs))
            return 0 if info_class == 4 else 1

        _kernel32(monkeypatch, SetFileInformationByHandle=_Fn(refusing_delete))
        with pytest.raises(OSError):
            self._unlink_with_attributes(monkeypatch, 0x21)
        assert calls == [(0, 0x20), (4, None), (0, 0x21)]


class TestCreateFile:
    """``PinnedDirectory.create_file`` on its Windows route, over a real folder."""

    @pytest.fixture
    def folder(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> pcl.PinnedDirectory:
        class _WindowsOs:
            name = "nt"

            def __getattr__(self, attribute: str) -> Any:
                return getattr(os, attribute)

        # Through the facade: both names are bound by more than one owner module.
        monkeypatch.setattr(pc, "os", _WindowsOs())
        monkeypatch.setattr(pc, "IS_POSIX", False)
        return pcl.PinnedDirectory(-1, str(tmp_path))

    def test_a_file_in_the_pinned_directory_is_handed_over(
        self, folder: pcl.PinnedDirectory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(pcl, "_win_check_within", lambda directory_fd, fd, path: None)
        fd = folder.create_file("a.txt")
        os.write(fd, b"x")
        os.close(fd)
        assert (tmp_path / "a.txt").read_bytes() == b"x"
        with pytest.raises(FileExistsError):
            folder.create_file("a.txt")

    def test_a_file_that_landed_elsewhere_is_removed_and_refused(
        self, folder: pcl.PinnedDirectory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened: list[int] = []
        removed: list[tuple[Any, ...]] = []

        def outside(directory_fd: int, fd: int, path: str) -> None:
            opened.append(fd)
            raise OSError(errno.EXDEV, "outside", path)

        monkeypatch.setattr(pcl, "_win_check_within", outside)
        monkeypatch.setattr(pcl, "_windows_file_identity", lambda fd: (1, b"id"))
        monkeypatch.setattr(
            pcl,
            "unlink_path_if_identity",
            lambda path, identity, *, directory: removed.append((path, identity, directory)),
        )
        with pytest.raises(OSError) as raised:
            folder.create_file("a.txt")
        assert raised.value.errno == errno.EXDEV
        assert removed == [(str(tmp_path / "a.txt"), (1, b"id"), False)]
        with pytest.raises(OSError):
            os.fstat(opened[0])


@requires_symlinks
@pytest.mark.skipif(
    pc.IS_WINDOWS,
    reason="3.12's own resolve() returns this loop unrefused on CI's windows-2025 runner image",
)
def test_a_symlink_loop_refuses_on_every_interpreter_and_a_missing_leaf_still_resolves(
    tmp_path: Path,
) -> None:
    """3.13+ returns a loop from non-strict ``resolve()``; the helper refuses it as 3.12 did."""
    (tmp_path / "a").symlink_to("b")
    (tmp_path / "b").symlink_to("a")
    with pytest.raises(RuntimeError, match="Symlink loop from"):
        pc.resolve_refusing_loops(tmp_path / "a" / "child")
    missing = tmp_path / "not-yet" / "app.json"
    assert pc.resolve_refusing_loops(missing) == missing.resolve()
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert pc.resolve_refusing_loops(tmp_path / "link") == (tmp_path / "real").resolve()
    windows_loop = OSError(errno.EINVAL, "loop")
    windows_loop.winerror = 1921  # type: ignore[attr-defined]
    assert pc.is_symlink_loop_error(OSError(errno.ELOOP, "loop"))
    assert pc.is_symlink_loop_error(windows_loop)
    assert not pc.is_symlink_loop_error(OSError(errno.ENOENT, "missing"))


def test_a_refused_probe_raises_where_an_absent_path_answers_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From 3.14 ``Path.exists()`` reads any ``OSError`` as absent; this keeps 3.12's split."""
    (tmp_path / "spec.json").write_text("{}", encoding="utf-8")
    assert pc.stat_unless_absent(tmp_path / "spec.json") is not None
    assert pc.stat_unless_absent(tmp_path / "missing") is None
    assert pc.stat_unless_absent(tmp_path / "spec.json" / "child") is None
    assert pc.stat_unless_absent(str(tmp_path / "bad\0name")) is None
    real_stat = os.stat
    not_ready = OSError(errno.EINVAL, "The device is not ready")
    not_ready.winerror = 21  # type: ignore[attr-defined]
    faults = {
        "refused": PermissionError(errno.EPERM, "Operation not permitted"),
        "stale": OSError(errno.ESTALE, "Stale file handle"),
        "not-ready": not_ready,
    }

    def probe(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if isinstance(path, (str, os.PathLike)) and Path(path).name in faults:
            raise faults[Path(path).name]
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", probe)
    with pytest.raises(PermissionError):
        pc.stat_unless_absent(tmp_path / "refused")
    with pytest.raises(OSError, match="Stale file handle"):
        pc.stat_unless_absent(tmp_path / "stale", follow_symlinks=False)
    assert pc.stat_unless_absent(tmp_path / "not-ready") is None
