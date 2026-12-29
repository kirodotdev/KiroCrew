from __future__ import annotations

import ctypes
import shutil
import subprocess
import sys
from typing import Any, Callable
from unittest.mock import patch

import pytest

from kiro_crew import platform_compat, platform_compat_metrics
from kiro_crew.dashboard import handlers_system as hs
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_GIB = 1024**3

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


_URL, _VALUE, _ERROR, _KEY, _NUMBER_TYPE = 0x10, 0x20, 0x30, 0x40, 7


class _Fn:
    def __init__(self, body: Callable[..., Any]) -> None:
        self.body = body

    def __call__(self, *args: Any) -> Any:
        return self.body(*args)


class _FakeCoreFoundation:
    def __init__(
        self,
        found: bool = True,
        value: int | None = _VALUE,
        error: int | None = None,
        type_id: int = _NUMBER_TYPE,
        number: int = 126 * _GIB,
        number_read: bool = True,
        url: int | None = _URL,
    ) -> None:
        self.released: list[int] = []

        def _copy(url: int, key: Any, value_out: Any, error_out: Any) -> bool:
            value_out._obj.value = value
            error_out._obj.value = error
            return found

        def _number(ref: Any, kind: int, out: Any) -> bool:
            out._obj.value = number
            return number_read

        self.CFURLCreateFromFileSystemRepresentation = _Fn(lambda *a: url)
        self.CFURLCopyResourcePropertyForKey = _Fn(_copy)
        self.CFGetTypeID = _Fn(lambda ref: type_id)
        self.CFNumberGetTypeID = _Fn(lambda: _NUMBER_TYPE)
        self.CFNumberGetValue = _Fn(_number)
        self.CFRelease = _Fn(lambda ref: self.released.append(int(getattr(ref, "value", ref))))


def _read_with(monkeypatch: pytest.MonkeyPatch, fake: _FakeCoreFoundation) -> int | None:
    monkeypatch.setattr(platform_compat_metrics.sys, "platform", "darwin")
    monkeypatch.setattr(platform_compat_metrics.ctypes, "CDLL", lambda path: fake)
    monkeypatch.setattr(
        ctypes.c_void_p, "in_dll", classmethod(lambda cls, lib, name: cls(_KEY)), raising=False
    )
    return platform_compat_metrics.macos_volume_available_bytes("/")


def test_volume_available_reads_the_number_and_releases_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeCoreFoundation()
    assert _read_with(monkeypatch, fake) == 126 * _GIB
    assert sorted(fake.released) == [_URL, _VALUE]


@pytest.mark.parametrize(
    "fake_args,released",
    [
        ({"found": False, "error": _ERROR}, [_URL, _VALUE, _ERROR]),
        ({"found": False, "value": None, "error": _ERROR}, [_URL, _ERROR]),
        ({"value": None}, [_URL]),
        ({"type_id": _NUMBER_TYPE + 1}, [_URL, _VALUE]),
        ({"number_read": False}, [_URL, _VALUE]),
        ({"number": -1}, [_URL, _VALUE]),
        ({"url": None}, []),
    ],
)
def test_volume_available_is_none_on_a_failed_read_and_releases_what_it_got(
    monkeypatch: pytest.MonkeyPatch, fake_args: dict[str, Any], released: list[int]
) -> None:
    fake = _FakeCoreFoundation(**fake_args)
    assert _read_with(monkeypatch, fake) is None
    assert sorted(fake.released) == released


def test_volume_available_is_none_when_the_key_is_null(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeCoreFoundation()
    monkeypatch.setattr(platform_compat_metrics.sys, "platform", "darwin")
    monkeypatch.setattr(platform_compat_metrics.ctypes, "CDLL", lambda path: fake)
    monkeypatch.setattr(
        ctypes.c_void_p, "in_dll", classmethod(lambda cls, lib, name: cls(None)), raising=False
    )
    assert platform_compat_metrics.macos_volume_available_bytes("/") is None
    assert fake.released == []


def test_volume_available_is_none_when_the_key_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _missing(cls: type, lib: Any, name: str) -> None:
        raise ValueError(name)

    fake = _FakeCoreFoundation()
    monkeypatch.setattr(platform_compat_metrics.sys, "platform", "darwin")
    monkeypatch.setattr(platform_compat_metrics.ctypes, "CDLL", lambda path: fake)
    monkeypatch.setattr(ctypes.c_void_p, "in_dll", classmethod(_missing), raising=False)
    assert platform_compat_metrics.macos_volume_available_bytes("/") is None
    assert fake.released == []


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_volume_available_is_none_off_macos(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(platform_compat_metrics.sys, "platform", platform)
    assert platform_compat_metrics.macos_volume_available_bytes("/") is None


def test_volume_available_is_none_without_core_foundation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _missing(path: str) -> None:
        raise OSError(path)

    monkeypatch.setattr(platform_compat_metrics.sys, "platform", "darwin")
    monkeypatch.setattr(platform_compat_metrics.ctypes, "CDLL", _missing)
    assert platform_compat_metrics.macos_volume_available_bytes("/") is None


def _is_a_virtual_machine() -> bool:
    asked = ["/usr/sbin/sysctl", "-n", "kern.hv_vmm_present"]
    done = subprocess.run(asked, capture_output=True, check=True, timeout=FALLBACK_TIMEOUT_SECS)
    return done.stdout.strip() == b"1"


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the real macOS volume")
def test_volume_available_reads_the_real_volume(tmp_path) -> None:  # type: ignore[no-untyped-def]
    assert platform_compat_metrics.macos_volume_available_bytes(str(tmp_path / "gone")) is None
    reading = platform_compat_metrics.macos_volume_available_bytes(str(tmp_path))
    if reading == 0:
        assert _is_a_virtual_machine(), "0 bytes available on a real disk"
        return  # macOS has no such number for a virtual machine's disk
    assert reading is not None and reading >= shutil.disk_usage(tmp_path).free // 2


def _disk_fields(volume_free: int | None) -> tuple[object, object]:
    usage = shutil._ntuple_diskusage(460 * _GIB, 448 * _GIB, 12 * _GIB)
    with (
        patch.object(hs, "_get_static_system_info", return_value={}),
        patch.object(hs, "_local_ip", return_value="127.0.0.1"),
        patch.object(hs.shutil, "disk_usage", return_value=usage),
        patch.object(platform_compat, "macos_volume_available_bytes", return_value=volume_free),
    ):
        data = hs._collect_system_metrics()
    return data["disk_total_gb"], data["disk_free_gb"]


def test_system_disk_free_counts_macos_purgeable_space() -> None:
    assert _disk_fields(126 * _GIB) == (460.0, 126.0)


@pytest.mark.parametrize("volume_free", [None, 0, 5 * _GIB])
def test_system_disk_free_keeps_disk_usage_without_a_larger_volume_reading(
    volume_free: int | None,
) -> None:
    assert _disk_fields(volume_free) == (460.0, 12.0)


def test_system_disk_free_never_exceeds_the_total() -> None:
    assert _disk_fields(900 * _GIB) == (460.0, 460.0)
