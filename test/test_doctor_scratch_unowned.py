"""``kirocrew doctor`` reports the ownerless scratch folders the sweep keeps for good."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from kiro_crew import agent_scratch as sc
from kiro_crew.doctor_checks import scratch as section

_DAY = 86400.0
_MIB = 1048576


@pytest.fixture
def root(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sc, "config_dir", lambda: home)
    return home / "scratch"


def test_only_the_ownerless_folders_the_sweep_keeps_are_counted(root: Path, capsys) -> None:
    owned = sc.allocate_scratch("owned")
    (owned / "big.bin").write_bytes(b"x" * _MIB)
    allocated_name = root / "0123abcd"
    allocated_name.mkdir()
    (allocated_name / "big.bin").write_bytes(b"x" * _MIB)
    hand_made = root / "pr1234"
    (hand_made / "sub").mkdir(parents=True)
    (hand_made / "a.bin").write_bytes(b"x" * _MIB)
    (hand_made / "sub" / "b.bin").write_bytes(b"x" * (_MIB // 2))
    written = time.time() - 3 * _DAY
    for path in (hand_made / "a.bin", hand_made / "sub" / "b.bin", hand_made / "sub", hand_made):
        os.utime(path, (written, written))

    section._doctor_unowned_scratch()

    out = capsys.readouterr().out
    assert f"1 with no owner record in {root}\n" in out
    assert "  size:        1.5 MiB\n" in out
    assert "  last write:  3.0 days ago, the oldest of them\n" in out


def test_nothing_is_printed_without_one(root: Path, tmp_path: Path, monkeypatch, capsys) -> None:
    section._doctor_unowned_scratch()  # no scratch root yet
    sc.allocate_scratch("owned")
    section._doctor_unowned_scratch()
    # Under an override root the sweep keeps every ownerless folder as the
    # operator's own, so none of them is reported.
    relocated = tmp_path / "data-drive" / "scratch"
    (relocated / "report-20241105").mkdir(parents=True)
    monkeypatch.setattr(sc, "scratch_root", lambda: relocated)
    section._doctor_unowned_scratch()

    assert capsys.readouterr().out == ""


def test_the_folders_it_counts_are_the_ones_the_sweep_keeps(root: Path) -> None:
    for name in ("pr1234", "report-20241105", "0123abcd", "runtime-0123abcd"):
        (root / name).mkdir(parents=True)
    counted = [path.name for path in section._kept_unowned(root)]

    sc.sweep_dead_scratch(now=time.time() + sc._UNOWNED_IDLE_SECONDS + sc._UNOWNED_GRACE_SECONDS)

    left = sorted(path.name for path in root.iterdir() if path.name != sc.QUARANTINE_DIRNAME)
    assert counted == left == ["pr1234", "report-20241105"]
