"""``host_local.is_link_or_junction`` and ``host_local.open_file_no_reparse``.

Ported from Kiro Crew's ``test_platform_compat_coverage_filesystem.py`` and
``test_app_backend_sdk_by_reference.py`` cases for these two names, plus the
subtleties no host test pins here: a Windows junction is a link, a probe that raises
is not one, and the open refuses a link at the final name in the open itself.
"""

from __future__ import annotations

import errno
import os
import stat
import sys
import types
from pathlib import Path

import pytest
from kirocrew_client.host_local import files, is_link_or_junction, open_file_no_reparse

from .host_local_modules import own_view

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX open flags")


class TestIsLinkOrJunction:
    def test_a_symlink_is_a_link_and_a_real_folder_is_not(self, tmp_path: Path) -> None:
        target = tmp_path / "target"
        target.mkdir()
        link = tmp_path / "link"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:  # Windows without Developer Mode or the privilege
            pytest.skip(f"this account cannot create a symlink: {exc}")
        assert is_link_or_junction(link) is True
        assert is_link_or_junction(target) is False
        assert is_link_or_junction(tmp_path / "missing") is False

    def test_it_uses_the_stdlib_junction_probe_when_present(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        seen: list[object] = []
        monkeypatch.setattr(files, "_ISJUNCTION", lambda p: seen.append(p) or True)
        assert is_link_or_junction(tmp_path) is True
        assert seen == [tmp_path]

    def test_a_junction_probe_that_raises_reads_as_no_link(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        def boom(_p: object) -> bool:
            raise OSError("unreadable")

        monkeypatch.setattr(files, "_ISJUNCTION", boom)
        assert is_link_or_junction(tmp_path) is False

    @pytest.mark.parametrize(
        ("attrs", "tag", "expected"),
        [
            (0x400, 0xA0000003, True),  # a reparse point tagged as a mount point: a junction
            (0x400, 0x9000001A, False),  # a reparse point with another tag (cloud files)
            (0x10, 0xA0000003, False),  # no reparse attribute at all
        ],
    )
    def test_the_fallback_reads_a_junction_from_the_reparse_attribute_and_tag(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        attrs: int,
        tag: int,
        expected: bool,
    ) -> None:
        """Python 3.10 and 3.11 have no ``os.path.isjunction``; the fallback reads the
        ``lstat`` of the name itself."""
        monkeypatch.setattr(files, "_ISJUNCTION", None)
        calls: list[dict[str, object]] = []

        def fake_stat(path: object, *, follow_symlinks: bool = True) -> object:
            calls.append({"follow_symlinks": follow_symlinks})
            return types.SimpleNamespace(st_file_attributes=attrs, st_reparse_tag=tag)

        monkeypatch.setattr(own_view(monkeypatch, files, "os"), "stat", fake_stat)
        assert is_link_or_junction(tmp_path) is expected
        assert calls == [{"follow_symlinks": False}]

    def test_the_fallback_reads_an_unreadable_name_as_no_link(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(files, "_ISJUNCTION", None)
        assert is_link_or_junction(tmp_path / "missing") is False


@posix_only
class TestOpenFileNoReparse:
    def test_a_regular_file_opens_and_reads(self, tmp_path: Path) -> None:
        path = tmp_path / "HEAD"
        path.write_bytes(b"ref: refs/heads/main\n")
        fd = open_file_no_reparse(path)
        try:
            assert os.read(fd, 100) == b"ref: refs/heads/main\n"
        finally:
            os.close(fd)

    def test_a_link_at_the_final_name_is_refused_with_eloop(self, tmp_path: Path) -> None:
        target = tmp_path / "secret"
        target.write_text("x")
        link = tmp_path / "HEAD"
        link.symlink_to(target)
        with pytest.raises(OSError) as raised:
            open_file_no_reparse(link)
        assert raised.value.errno == errno.ELOOP

    def test_a_linked_parent_is_followed_only_the_leaf_is_settled(self, tmp_path: Path) -> None:
        real = tmp_path / "real"
        real.mkdir()
        (real / "f").write_text("y")
        (tmp_path / "via").symlink_to(real, target_is_directory=True)
        fd = open_file_no_reparse(tmp_path / "via" / "f")
        os.close(fd)

    def test_nonblocking_opens_a_fifo_without_waiting_for_a_writer(self, tmp_path: Path) -> None:
        fifo = tmp_path / "fifo"
        os.mkfifo(fifo)
        fd = open_file_no_reparse(fifo, nonblocking=True)
        try:
            assert stat.S_ISFIFO(os.fstat(fd).st_mode)
        finally:
            os.close(fd)

    def test_a_directory_opens_and_its_read_raises_eisdir(self, tmp_path: Path) -> None:
        """POSIX reports a directory from the read; the caller refuses it with ``fstat``."""
        fd = open_file_no_reparse(tmp_path)
        try:
            assert stat.S_ISDIR(os.fstat(fd).st_mode)
            with pytest.raises(IsADirectoryError):
                os.read(fd, 1)
        finally:
            os.close(fd)

    def test_the_flags_are_read_only_no_follow(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        seen: list[int] = []
        monkeypatch.setattr(
            own_view(monkeypatch, files, "os"), "open", lambda p, flags: seen.append(flags) or 3
        )
        open_file_no_reparse(tmp_path / "x")
        open_file_no_reparse(tmp_path / "x", nonblocking=True)
        assert seen == [os.O_RDONLY | os.O_NOFOLLOW, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK]


def test_windows_takes_the_no_follow_open_and_refuses_a_reparse_point(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On Windows ``os.open`` would follow a reparse point; the open goes through
    ``CreateFileW`` with ``FILE_FLAG_OPEN_REPARSE_POINT`` and the opened object's own
    attributes decide."""
    path = tmp_path / "f"
    path.write_text("z")
    real_fd = os.open(path, os.O_RDONLY)
    try:
        closed: list[int] = []
        files_os = own_view(monkeypatch, files, "os")
        monkeypatch.setattr(files, "IS_POSIX", False)
        monkeypatch.setattr(files, "_win_open_without_following", lambda p: real_fd)
        monkeypatch.setattr(
            files_os, "fstat", lambda fd: types.SimpleNamespace(st_file_attributes=0x400)
        )
        monkeypatch.setattr(files_os, "close", lambda fd: closed.append(fd))
        with pytest.raises(OSError) as raised:
            open_file_no_reparse(path)
        assert raised.value.errno == errno.ELOOP
        assert closed == [real_fd]
        monkeypatch.setattr(
            files_os, "fstat", lambda fd: types.SimpleNamespace(st_file_attributes=0x10)
        )
        with pytest.raises(IsADirectoryError):
            open_file_no_reparse(path)
    finally:
        os.close(real_fd)  # the spy recorded the module's closes; the descriptor is the test's
