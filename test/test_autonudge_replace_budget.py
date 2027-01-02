"""An AutoNudge save waits out a Windows handle for two seconds, then refuses.

A save renames up to three files: the quarantine sidecar, the row digest record and
the store. On Windows each rename raises ``PermissionError`` while another handle is
open on either path. The hold here is timed on a manual clock, so no test sleeps.
This pins the wiring only, not real OS behaviour.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from windows_sim import atomic_write_retries_as_on_windows

from kiro_crew import atomic_write as aw
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.testing.clock import ManualClock

RENAMED_FILES = [
    "autonudge.quarantine.json",
    "autonudge-row-digests.json",
    "autonudge.json",
]


def _hold(monkeypatch: pytest.MonkeyPatch, clock: ManualClock, name: str, seconds: float) -> None:
    """Refuse every rename onto *name* until *clock* reads *seconds*."""
    real_replace = os.replace

    def _replace(src, dst, **kwargs):
        if Path(dst).name == name and clock.monotonic() < seconds:
            raise PermissionError(f"[WinError 32] simulated sharing violation replacing {dst}")
        return real_replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", _replace)


def _service_with_original_store(tmp_path: Path) -> tuple[AutoNudgeService, bytes]:
    svc = AutoNudgeService(base_dir=tmp_path)
    svc._write_state({"version": 1, "loops": [{"id": "old"}]})
    svc._store.quarantined = [{"id": "held"}]
    return svc, (tmp_path / "autonudge.json").read_bytes()


@pytest.mark.parametrize("name", RENAMED_FILES)
def test_a_save_lands_after_a_hold_the_default_retry_gives_up_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    svc, original = _service_with_original_store(tmp_path)
    clock = ManualClock(monotonic_start=0.0)
    clock.install(monkeypatch, aw)
    _hold(monkeypatch, clock, name, 1.25)

    with atomic_write_retries_as_on_windows():
        svc._write_state({"version": 1, "loops": [{"id": "new"}]})

    assert 1.25 <= clock.monotonic() < 2.0
    committed = (tmp_path / "autonudge.json").read_bytes()
    assert committed != original
    assert b'"new"' in committed
    assert list(tmp_path.rglob("*.tmp")) == []


@pytest.mark.parametrize("name", RENAMED_FILES)
def test_a_hold_that_never_ends_refuses_the_save_after_two_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    svc, original = _service_with_original_store(tmp_path)
    clock = ManualClock(monotonic_start=0.0)
    clock.install(monkeypatch, aw)
    _hold(monkeypatch, clock, name, float("inf"))

    with atomic_write_retries_as_on_windows():
        with pytest.raises(PermissionError):
            svc._write_state({"version": 1, "loops": [{"id": "new"}]})

    assert clock.monotonic() == pytest.approx(2.0)
    assert (tmp_path / "autonudge.json").read_bytes() == original
    assert list(tmp_path.rglob("*.tmp")) == []
