"""The updater's disk check asks for what an update needs and names the disk."""

from __future__ import annotations

from collections import namedtuple
from pathlib import Path

import pytest

from kiro_crew.platform import wheel_engine

_Usage = namedtuple("_Usage", "total used free")
_MIB = 1024 * 1024


def _free(monkeypatch: pytest.MonkeyPatch, mib: int) -> None:
    usage = _Usage(4000 * _MIB, 0, mib * _MIB)
    monkeypatch.setattr(wheel_engine.shutil, "disk_usage", lambda _path: usage)


def test_a_disk_the_build_would_fill_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The build peaks near 1365 MiB; 1300 MiB let pip start and then run out.
    _free(monkeypatch, 1300)
    try:
        wheel_engine._require_free_space(tmp_path)
        said = ""
    except wheel_engine.WheelUpdateError as exc:
        said = str(exc)
    assert str(tmp_path) in said
    assert "1300 MiB free" in said


def test_a_disk_with_the_room_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _free(monkeypatch, 1801)
    wheel_engine._require_free_space(tmp_path)


def test_the_downloaded_wheel_counts_as_room_the_update_has_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free(monkeypatch, 1500)
    wheel_engine._require_free_space(tmp_path, staged=300 * _MIB)
