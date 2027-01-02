"""``platform_compat.macos_swap_headroom_bytes``: the room swap has left on macOS.

Linux CI has no ``vm.swapusage``, so a fake ``sysctlbyname`` handle answers it and
``os.statvfs`` is faked for the swap volume.
"""

from __future__ import annotations

import ctypes
import os
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import platform_compat as pc
from kiro_crew import platform_compat_swap as swap

GIB = 1024**3


class _FakeSysctl:
    """Answers ``vm.swapusage`` and ``vm.swapfileprefix`` the way XNU does."""

    def __init__(self, avail: int, prefix: bytes = b"/System/Volumes/VM/swapfile", rc: int = 0):
        self.avail, self.prefix, self.rc = avail, prefix, rc

    def sysctlbyname(self, name: bytes, buf: Any, size_ref: Any, _new: Any, _len: int) -> int:
        if self.rc:
            return self.rc
        if name == b"vm.swapusage":
            usage = buf._obj
            usage.xsu_total = 6 * GIB
            usage.xsu_avail = self.avail
            usage.xsu_used = 6 * GIB - self.avail
            return 0
        ctypes.memmove(buf, self.prefix + b"\0", len(self.prefix) + 1)
        return 0


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch):
    seen: list[str] = []

    def _install(avail: int, volume_free: int, **kwargs: Any) -> list[str]:
        monkeypatch.setattr(pc, "IS_MACOS", True)
        monkeypatch.setattr(pc, "_darwin_sysctl_handle", lambda: _FakeSysctl(avail, **kwargs))

        def statvfs(path: str) -> Any:
            seen.append(path)
            return SimpleNamespace(f_bavail=volume_free // 4096, f_frsize=4096)

        monkeypatch.setattr(swap.os, "statvfs", statvfs, raising=False)
        return seen

    return _install


def test_the_room_is_the_swap_files_free_space_plus_the_volumes(mac):
    seen = mac(avail=1 * GIB, volume_free=2 * GIB)
    assert pc.macos_swap_headroom_bytes() == 3 * GIB
    assert seen == ["/System/Volumes/VM"]


def test_the_volume_is_the_one_the_kernel_names(mac):
    seen = mac(avail=0, volume_free=GIB, prefix=b"/Volumes/Swap/vm/swapfile")
    pc.macos_swap_headroom_bytes()
    assert seen == ["/Volumes/Swap/vm"]


def test_a_failed_read_is_unknown(mac):
    mac(avail=0, volume_free=0, rc=1)
    assert pc.macos_swap_headroom_bytes() is None


def test_off_macos_there_is_no_reading(monkeypatch):
    monkeypatch.setattr(pc, "IS_MACOS", False)
    assert pc.macos_swap_headroom_bytes() is None


def test_the_struct_is_the_kernels_size():
    """``struct xsw_usage``: three 64-bit counts, the page size and the encrypted flag."""
    assert ctypes.sizeof(swap._XswUsage) == 32


@pytest.mark.skipif(not pc.IS_MACOS, reason="reads this Mac's own swap")
def test_this_macs_swap_room_is_readable():
    headroom = pc.macos_swap_headroom_bytes()
    assert headroom is not None and headroom > 0
    assert os.path.isdir(swap._swap_dir(pc._darwin_sysctl_handle()))
