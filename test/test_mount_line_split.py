"""Mount and cgroup table lines read the way the kernel writes them.

The kernel ends a ``/proc/mounts``, ``mountinfo`` or ``/proc/<pid>/cgroup`` line only
at LF and separates mount table fields with one space. In a mount path it writes a
space, tab, newline or backslash as a backslash and three octal digits, and every other
byte, a CR, a no-break space or a byte that is not UTF-8 included, as it is. The task
store's ``_linux_mount_type`` and the memory probe's ``_cgroup_memory_roots`` must find
the right mount for every such name. Every table here is synthetic.
"""

from __future__ import annotations

import os
import sys
from io import BytesIO, StringIO
from pathlib import Path, PurePosixPath
from typing import IO, Any

import pytest

import kiro_crew.subagent as subagent
from kiro_crew.taskq import store as store_mod

#: The four bytes the kernel octal-escapes in a mount path.
_ESCAPED = {b"\\": b"\\134", b" ": b"\\040", b"\t": b"\\011", b"\n": b"\\012"}

#: Each kind of name a mount path can hold, as the raw bytes of one path component.
NAMES = {
    "space": b"a b",
    "tab": b"a\tb",
    "backslash": b"a\\b",
    "newline": b"a\nb",
    "several escapes": b"a b\t\\c d",
    "carriage return": b"a\rb",
    "no-break space": "a\u00a0b".encode(),
    "line separator": "a\u2028b".encode(),
    "not UTF-8": b"a\xffb",
}


def kernel_field(raw: bytes) -> bytes:
    """*raw* as the kernel writes it in a mount table path field."""
    return b"".join(_ESCAPED.get(raw[i : i + 1], raw[i : i + 1]) for i in range(len(raw)))


def test_kernel_field_escapes_only_the_four_bytes() -> None:
    assert kernel_field(b"a b\t\\c\nd\re") == b"a\\040b\\011\\134c\\012d\re"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="names a Linux mount table")
class TestTaskStoreMountType:
    @staticmethod
    def _mount_type(monkeypatch: pytest.MonkeyPatch, table: bytes, path: Path) -> str | None:
        fake = path.parent / "mounts"
        fake.write_bytes(table)
        real_path = store_mod.Path
        monkeypatch.setattr(
            store_mod,
            "Path",
            lambda *parts: fake if parts == ("/proc/mounts",) else real_path(*parts),
        )
        return store_mod._linux_mount_type(path)

    @pytest.mark.parametrize("kind", sorted(NAMES))
    def test_a_mount_point_of_each_kind_of_name_is_matched(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
    ) -> None:
        share = tmp_path / os.fsdecode(b"share " + NAMES[kind])
        share.mkdir()
        point = kernel_field(os.fsencode(os.path.realpath(share)))
        table = b"/dev/root / ext4 rw 0 0\nserver:/x " + point + b" nfs4 rw 0 0\n"
        assert self._mount_type(monkeypatch, table, share / "tasks.db") == "nfs4"

    def test_a_sibling_whose_name_only_shares_a_prefix_is_not_matched(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        (tmp_path / "a b").mkdir()
        (tmp_path / "a").mkdir()
        point = kernel_field(os.fsencode(os.path.realpath(tmp_path / "a")))
        table = b"/dev/root / ext4 rw 0 0\nserver:/x " + point + b" nfs4 rw 0 0\n"
        assert self._mount_type(monkeypatch, table, tmp_path / "a b" / "tasks.db") == "ext4"

    def test_the_last_of_two_mounts_at_one_point_still_wins(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        share = tmp_path / "a\tb"
        share.mkdir()
        point = kernel_field(os.fsencode(os.path.realpath(share)))
        table = (
            b"/dev/root / ext4 rw 0 0\n"
            b"/dev/sdb " + point + b" ext4 rw 0 0\n"
            b"server:/x " + point + b" nfs4 rw 0 0\n"
        )
        assert self._mount_type(monkeypatch, table, share / "tasks.db") == "nfs4"


@pytest.fixture
def proc_files(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """Path -> raw bytes for the memory probe's ``open``; every other path is absent."""
    files: dict[str, bytes] = {}

    def read(path: object, mode: str = "r", **_kwargs: object) -> IO[Any]:
        value = files.get(str(path))
        if value is None:
            raise FileNotFoundError(path)
        return BytesIO(value) if "b" in mode else StringIO(value.decode())

    monkeypatch.setattr(subagent, "open", read, raising=False)
    return files


_FALLBACK = [
    (PurePosixPath("/sys/fs/cgroup"), PurePosixPath("/sys/fs/cgroup"), True),
    (PurePosixPath("/sys/fs/cgroup/memory"), PurePosixPath("/sys/fs/cgroup/memory"), False),
]


def _skip_a_name_this_filesystem_encoding_cannot_hold(raw: bytes) -> None:
    # Windows decodes file names as strict UTF-8, and reads no /proc table at all.
    try:
        os.fsdecode(raw)
    except UnicodeDecodeError:
        pytest.skip("this platform's file system encoding cannot hold that name")


class TestCgroupMemoryRoots:
    @pytest.mark.parametrize("kind", sorted(NAMES))
    def test_a_v2_mount_point_of_each_kind_of_name_is_read(
        self, proc_files: dict[str, bytes], kind: str
    ) -> None:
        _skip_a_name_this_filesystem_encoding_cannot_hold(NAMES[kind])
        mount = b"/sys/fs/" + NAMES[kind]
        proc_files["/proc/self/cgroup"] = b"0::/user.slice/job\n"
        proc_files["/proc/self/mountinfo"] = (
            b"22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/root rw\n"
            b"31 22 0:28 / " + kernel_field(mount) + b" rw,nosuid shared:9 - cgroup2 cgroup2 rw\n"
        )
        boundary = PurePosixPath(os.fsdecode(mount))
        assert subagent._cgroup_memory_roots() == [(boundary / "user.slice/job", boundary, True)]

    @pytest.mark.parametrize("kind", sorted(NAMES))
    def test_a_v2_group_path_of_each_kind_of_name_is_read(
        self, proc_files: dict[str, bytes], kind: str
    ) -> None:
        if b"\n" in NAMES[kind]:
            pytest.skip("a newline ends a /proc/<pid>/cgroup line, which the kernel writes raw")
        _skip_a_name_this_filesystem_encoding_cannot_hold(NAMES[kind])
        proc_files["/proc/self/cgroup"] = b"0::/user.slice/" + NAMES[kind] + b"\n"
        proc_files["/proc/self/mountinfo"] = (
            b"31 22 0:28 / /sys/fs/cgroup rw - cgroup2 cgroup2 rw\n"
        )
        boundary = PurePosixPath("/sys/fs/cgroup")
        leaf = boundary / "user.slice" / os.fsdecode(NAMES[kind])
        assert subagent._cgroup_memory_roots() == [(leaf, boundary, True)]

    def test_a_bind_mount_root_holding_escapes_is_decoded(
        self, proc_files: dict[str, bytes]
    ) -> None:
        proc_files["/proc/self/cgroup"] = b"0::/a b/c\td\n"
        proc_files["/proc/self/mountinfo"] = (
            b"31 22 0:28 /a\\040b /sys/fs/cgroup rw shared:3 unbindable - cgroup2 cgroup2 rw\n"
        )
        boundary = PurePosixPath("/sys/fs/cgroup")
        assert subagent._cgroup_memory_roots() == [(boundary / "c\td", boundary, True)]

    def test_a_v1_memory_hierarchy_under_an_escaped_point_is_read(
        self, proc_files: dict[str, bytes]
    ) -> None:
        proc_files["/proc/self/cgroup"] = b"7:cpu,cpuacct:/x\n4:memory:/job\n0::/\n"
        proc_files["/proc/self/mountinfo"] = (
            b"40 30 0:35 / /sys/fs/cgroup/cpu,cpuacct rw - cgroup cgroup rw,cpu,cpuacct\n"
            b"41 30 0:36 / /sys/fs/cg\\040v1/memory rw shared:7 - cgroup cgroup rw,memory\n"
        )
        boundary = PurePosixPath("/sys/fs/cg v1/memory")
        assert subagent._cgroup_memory_roots() == [(boundary / "job", boundary, False)]

    def test_a_host_mount_named_in_bytes_that_are_not_utf8_leaves_the_rest_readable(
        self, proc_files: dict[str, bytes]
    ) -> None:
        proc_files["/proc/self/cgroup"] = b"0::/job\n"
        proc_files["/proc/self/mountinfo"] = (
            b"25 22 8:2 / /mnt/\xff\xfe rw - ext4 /dev/sdb rw\n"
            b"31 22 0:28 / /sys/fs/cgroup rw - cgroup2 cgroup2 rw\n"
        )
        boundary = PurePosixPath("/sys/fs/cgroup")
        assert subagent._cgroup_memory_roots() == [(boundary / "job", boundary, True)]

    def test_unreadable_tables_keep_the_root_only_probe(self, proc_files: dict[str, bytes]) -> None:
        assert subagent._cgroup_memory_roots() == _FALLBACK
