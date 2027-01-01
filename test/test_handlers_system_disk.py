"""The system-metrics disk reading covers ``/`` and the data home's filesystem."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Callable
from unittest.mock import patch

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard import handlers_system as hs

_GIB = 1024**3
_ROOT = "/"


def _usage(total_gib: int, free_gib: int) -> object:
    used = total_gib - free_gib
    return shutil._ntuple_diskusage(total_gib * _GIB, used * _GIB, free_gib * _GIB)


def _stat_with_devices(devices: dict[str, int]) -> Callable[..., os.stat_result]:
    """``os.stat`` that reports the device a path is mapped to and is real elsewhere."""
    real_stat = os.stat

    def stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        result = real_stat(path, *args, **kwargs)  # type: ignore[call-overload]
        dev = devices.get(str(path))
        if dev is None:
            return result
        fields = list(result)
        fields[2] = dev
        return os.stat_result(fields)

    return stat


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An existing, resolved data home that ``KIROCREW_HOME`` points at."""
    resolved = tmp_path.resolve()
    monkeypatch.setenv("KIROCREW_HOME", str(resolved))
    return resolved


def _read_disk(
    usages: dict[str, object],
    devices: dict[str, int],
    volume_free: dict[str, int] | None = None,
) -> tuple[tuple[object, object], list[str]]:
    """Run the collector with each path's usage and device pinned.

    Returns the two payload fields and the paths ``shutil.disk_usage`` was asked about.
    """
    asked: list[str] = []

    def disk_usage(path: object) -> object:
        asked.append(str(path))
        value = usages[str(path)]
        if isinstance(value, OSError):
            raise value
        return value

    volume = volume_free or {}
    with (
        patch.object(hs, "_get_static_system_info", return_value={}),
        patch.object(hs, "_local_ip", return_value="127.0.0.1"),
        patch.object(hs.shutil, "disk_usage", side_effect=disk_usage),
        patch.object(hs.os, "stat", side_effect=_stat_with_devices(devices)),
        patch.object(
            platform_compat,
            "macos_volume_available_bytes",
            side_effect=lambda path: volume.get(str(path)),
        ),
    ):
        data = hs._collect_system_metrics()
    return (data.get("disk_total_gb"), data.get("disk_free_gb")), asked


def test_a_fuller_home_disk_is_reported_instead_of_root(home: Path) -> None:
    usages = {_ROOT: _usage(500, 483), str(home): _usage(549, 62)}
    fields, _ = _read_disk(usages, {_ROOT: 1, str(home): 2})
    assert fields == (549.0, 62.0)


def test_a_fuller_root_disk_is_still_reported(home: Path) -> None:
    usages = {_ROOT: _usage(500, 20), str(home): _usage(549, 400)}
    fields, _ = _read_disk(usages, {_ROOT: 1, str(home): 2})
    assert fields == (500.0, 20.0)


def test_one_filesystem_is_measured_once(home: Path) -> None:
    usages = {_ROOT: _usage(500, 483), str(home): _usage(549, 62)}
    fields, asked = _read_disk(usages, {_ROOT: 7, str(home): 7})
    assert fields == (500.0, 483.0)
    assert asked == [_ROOT]


def test_a_missing_data_home_measures_its_nearest_existing_ancestor(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(home / "not-created" / "crew"))
    usages = {_ROOT: _usage(500, 483), str(home): _usage(549, 62)}
    fields, asked = _read_disk(usages, {_ROOT: 1, str(home): 2})
    assert fields == (549.0, 62.0)
    assert asked == [_ROOT, str(home)]


def test_the_macos_volume_clamp_applies_to_each_filesystem(home: Path) -> None:
    usages = {_ROOT: _usage(500, 100), str(home): _usage(549, 62)}
    devices = {_ROOT: 1, str(home): 2}
    assert _read_disk(usages, devices)[0] == (549.0, 62.0)
    # The home volume's purgeable space makes it the emptier one: root is reported.
    clamped, _ = _read_disk(usages, devices, {str(home): 300 * _GIB})
    assert clamped == (500.0, 100.0)
    # A volume reading above the total never reports more free than the total.
    only_root = {_ROOT: _usage(500, 100), str(home): OSError("denied")}
    capped, _ = _read_disk(only_root, devices, {_ROOT: 900 * _GIB})
    assert capped == (500.0, 500.0)


def test_an_unreadable_filesystem_leaves_the_other_one(home: Path) -> None:
    usages = {_ROOT: OSError("denied"), str(home): _usage(549, 62)}
    fields, _ = _read_disk(usages, {_ROOT: 1, str(home): 2})
    assert fields == (549.0, 62.0)


def test_no_readable_filesystem_leaves_the_fields_out(home: Path) -> None:
    usages = {_ROOT: OSError("denied"), str(home): OSError("denied")}
    fields, _ = _read_disk(usages, {_ROOT: 1, str(home): 2})
    assert fields == (None, None)


def test_a_zero_sized_filesystem_is_skipped(home: Path) -> None:
    usages = {_ROOT: _usage(0, 0), str(home): _usage(549, 62)}
    fields, _ = _read_disk(usages, {_ROOT: 1, str(home): 2})
    assert fields == (549.0, 62.0)
