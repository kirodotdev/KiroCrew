"""What ``macos_acl`` does with each answer libSystem can give.

The real ``acl_*`` calls exist only on macOS, where
test_atomic_write_acl_preservation.py drives them through ``chmod +a``. Here
``ctypes.CDLL`` hands the module a stand-in that keeps each file's ACL as a tuple
of entries, so the carry and cleanup rules run on every POSIX host.
"""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import subprocess
from types import SimpleNamespace

import pytest

from kiro_crew import macos_acl, platform_compat
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = [
    pytest.mark.usefixtures("fresh_darwin_libc_handles"),
    pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="descriptor-relative POSIX calls"),
]

_DENY_READ = ("user:nobody deny read",)
#: What a lookup fails with when there is no extended ACL, or the volume keeps none.
_NO_ACL = {errno.ENOENT, errno.ENOTSUP, errno.EOPNOTSUPP}


class _FakeLibSystem:
    """The five ``acl_*`` calls over ACLs held per inode.

    A handle is an int naming one copied ACL. ``fail`` maps a call's name to the
    errno it fails with; ``sets`` records the file's mode and the entries of every
    set, and ``freed`` every handle released.
    """

    def __init__(self, acls: dict[int, tuple[str, ...]]) -> None:
        self.acls = acls
        self.fail: dict[str, int] = {}
        self.handles: dict[int, tuple[str, ...]] = {}
        self.sets: list[tuple[int, tuple[str, ...]]] = []
        self.freed: list[int] = []

    def _new_handle(self, entries: tuple[str, ...]) -> int:
        handle = len(self.handles) + 1
        self.handles[handle] = entries
        return handle

    def acl_get_fd_np(self, fd: int, acl_type: int) -> int | None:
        assert acl_type == macos_acl._ACL_TYPE_EXTENDED
        entries = self.acls.get(os.fstat(fd).st_ino)
        if "acl_get_fd_np" in self.fail or entries is None:
            ctypes.set_errno(self.fail.get("acl_get_fd_np", errno.ENOENT))
            return None
        return self._new_handle(entries)

    def acl_set_fd_np(self, fd: int, handle: int, acl_type: int) -> int:
        assert acl_type == macos_acl._ACL_TYPE_EXTENDED
        if "acl_set_fd_np" in self.fail:
            ctypes.set_errno(self.fail["acl_set_fd_np"])
            return -1
        info = os.fstat(fd)
        self.sets.append((stat.S_IMODE(info.st_mode), self.handles[handle]))
        self.acls[info.st_ino] = self.handles[handle]
        return 0

    def acl_get_entry(self, handle: int, entry_id: int, entry_p: object) -> int:
        assert entry_id == macos_acl._ACL_FIRST_ENTRY
        if "acl_get_entry" in self.fail or not self.handles[handle]:
            ctypes.set_errno(self.fail.get("acl_get_entry", errno.EINVAL))
            return -1
        return 0

    def acl_init(self, count: int) -> int:
        if "acl_init" in self.fail:
            ctypes.set_errno(self.fail["acl_init"])
            return 0
        return self._new_handle(())

    def acl_free(self, handle: int) -> int:
        self.freed.append(handle)
        return 0

    def cdll(self, name: str | None, *, use_errno: bool = False) -> SimpleNamespace:
        assert name is None and use_errno

        def prototyped(call):
            # A bound method refuses the argtypes/restype the module assigns.
            return lambda *args: call(*args)

        calls = ("acl_get_fd_np", "acl_set_fd_np", "acl_get_entry", "acl_init", "acl_free")
        return SimpleNamespace(**{n: prototyped(getattr(self, n)) for n in calls})


@pytest.fixture
def files(tmp_path, monkeypatch):
    """A source carrying ``_DENY_READ`` and a destination with no ACL, open."""
    src, dst = tmp_path / "src.txt", tmp_path / "dst.txt"
    src.write_text("old", encoding="utf-8")
    dst.write_text("new", encoding="utf-8")
    lib = _FakeLibSystem({src.stat().st_ino: _DENY_READ})
    monkeypatch.setattr(ctypes, "CDLL", lib.cdll)
    src_fd, dst_fd = os.open(src, os.O_RDONLY), os.open(dst, os.O_RDONLY)
    try:
        yield lib, src_fd, dst_fd, dst.stat().st_ino
    finally:
        os.close(src_fd)
        os.close(dst_fd)


def test_copy_gives_the_destination_the_source_acl_and_frees_it(files):
    lib, src_fd, dst_fd, dst_ino = files

    macos_acl.copy_extended_acl(src_fd, dst_fd)

    assert lib.acls[dst_ino] == _DENY_READ
    assert lib.freed == [1]


@pytest.mark.parametrize("code", sorted({errno.ENOENT, errno.ENOTSUP, errno.EOPNOTSUPP}))
def test_copy_leaves_the_destination_alone_when_there_is_nothing_to_carry(files, code):
    lib, src_fd, dst_fd, dst_ino = files
    lib.fail["acl_get_fd_np"] = code

    macos_acl.copy_extended_acl(src_fd, dst_fd)

    assert dst_ino not in lib.acls
    assert lib.sets == []


def test_copy_raises_when_the_lookup_fails_for_another_reason(files):
    """A failed lookup is not proof there is no ACL to lose."""
    lib, src_fd, dst_fd, dst_ino = files
    lib.fail["acl_get_fd_np"] = errno.EIO

    with pytest.raises(OSError) as raised:
        macos_acl.copy_extended_acl(src_fd, dst_fd)

    assert raised.value.errno == errno.EIO
    assert dst_ino not in lib.acls


def test_copy_raises_when_the_set_is_refused_and_still_frees_the_handle(files):
    lib, src_fd, dst_fd, dst_ino = files
    lib.fail["acl_set_fd_np"] = errno.EPERM

    with pytest.raises(PermissionError):
        macos_acl.copy_extended_acl(src_fd, dst_fd)

    assert dst_ino not in lib.acls
    assert lib.freed == [1]


@pytest.mark.parametrize(
    "call, code, answer",
    [("", 0, True)]
    + [("acl_get_fd_np", code, False) for code in sorted(_NO_ACL)]
    + [("acl_get_fd_np", errno.EIO, OSError), ("acl_get_entry", errno.ENOMEM, OSError)],
)
def test_has_extended_acl_reads_each_lookup_answer_and_frees_the_handle(files, call, code, answer):
    """A failed lookup is not proof there is no ACL."""
    lib, src_fd, _, _ = files
    if call:
        lib.fail[call] = code
    if answer is OSError:
        with pytest.raises(OSError) as raised:
            macos_acl.has_extended_acl(src_fd)
        assert raised.value.errno == code
    else:
        assert macos_acl.has_extended_acl(src_fd) is answer
    assert sorted(lib.freed) == sorted(lib.handles)


def test_an_emptied_acl_reads_as_none(files):
    lib, _, dst_fd, dst_ino = files
    lib.acls[dst_ino] = ()

    assert macos_acl.has_extended_acl(dst_fd) is False
    assert sorted(lib.freed) == sorted(lib.handles)


def test_clear_gives_the_file_an_empty_acl_and_frees_it(files):
    lib, src_fd, _, _ = files

    macos_acl.clear_extended_acl(src_fd)

    assert lib.sets == [(stat.S_IMODE(os.fstat(src_fd).st_mode), ())]
    assert macos_acl.has_extended_acl(src_fd) is False
    assert sorted(lib.freed) == sorted(lib.handles)


@pytest.mark.parametrize("call", ["acl_init", "acl_set_fd_np"])
def test_clear_raises_when_it_cannot_empty_the_acl(files, call):
    lib, src_fd, _, _ = files
    lib.fail[call] = errno.EPERM

    with pytest.raises(PermissionError):
        macos_acl.clear_extended_acl(src_fd)

    assert lib.acls[os.fstat(src_fd).st_ino] == _DENY_READ
    assert sorted(lib.freed) == sorted(lib.handles)


@pytest.mark.skipif(not platform_compat.IS_MACOS, reason="the real acl_* calls are macOS-only")
def test_on_macos_an_acl_entry_reads_as_present_until_it_is_cleared(tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir(mode=0o700)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        subprocess.run(
            ["/bin/chmod", "+a", "everyone allow add_file", str(folder)],
            check=True,
            capture_output=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert macos_acl.has_extended_acl(fd) is True
        macos_acl.clear_extended_acl(fd)
        assert macos_acl.has_extended_acl(fd) is False
    finally:
        os.close(fd)
    listed = subprocess.run(
        ["/bin/ls", "-led", str(folder)],
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert len(listed.stdout.splitlines()) == 1, listed.stdout


@pytest.fixture
def temp(tmp_path, monkeypatch):
    """A 0644 temp carrying ``_DENY_READ``, and its pinned folder."""
    leaf = tmp_path / "doc.md.tmp"
    leaf.write_text("new", encoding="utf-8")
    leaf.chmod(0o644)
    lib = _FakeLibSystem({leaf.stat().st_ino: _DENY_READ})
    monkeypatch.setattr(ctypes, "CDLL", lib.cdll)
    dir_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        yield lib, leaf, dir_fd
    finally:
        os.close(dir_fd)


def test_unlink_makes_the_temp_owner_only_before_emptying_its_acl(temp):
    """The deny entry may be all that keeps another account out of the content."""
    lib, leaf, dir_fd = temp

    macos_acl.unlink_clearing_acl(leaf.name, dir_fd=dir_fd)

    assert not leaf.exists()
    assert lib.sets == [(OWNER_ONLY_FILE_MODE, ())]
    assert sorted(lib.freed) == sorted(lib.handles)


def test_a_refused_unlink_sets_the_temp_acl_back(temp, monkeypatch):
    lib, leaf, dir_fd = temp
    ino = leaf.stat().st_ino

    def refuse(name, *, dir_fd=None):
        raise PermissionError(errno.EPERM, os.strerror(errno.EPERM), name)

    monkeypatch.setattr(os, "unlink", refuse)
    with pytest.raises(PermissionError):
        macos_acl.unlink_clearing_acl(leaf.name, dir_fd=dir_fd)

    assert leaf.exists()
    assert lib.acls[ino] == _DENY_READ
    assert sorted(lib.freed) == sorted(lib.handles)
