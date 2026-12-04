"""The SEL chain lock's flock and its registry record are one step.

A loop-side critical audit that finds the flock held and ``_CHAIN_HOLDS`` empty
refuses, reading the holder as another process. That reading is sound only if no
thread of THIS process can hold the flock without its record being visible, so
every acquire takes the flock while it holds ``_CHAIN_HOLDS_MUTEX``, the mutex
every registry reader takes. These tests pin that on both acquire paths by
reading the mutex at the moment the sidecar's lock is tried, and pin the release
side: the record goes with the flock even when the unlock raises.
"""

from __future__ import annotations

import os

import pytest
from sel_helpers import _make_event, reset_singleton  # noqa: F401 -- autouse fixture

from kiro_crew import platform_compat
from kiro_crew import sel as kiro_crew_sel
from kiro_crew.sel import SecurityEventLog


def _spy_sidecar_tries(monkeypatch, log: SecurityEventLog, name: str) -> list[bool]:
    """Record, for each try of *name* on *log*'s sidecar, whether the registry mutex was held."""
    sidecar = log._chain_lock_path()
    real = getattr(platform_compat, name)
    seen: list[bool] = []

    def _spy(fd: int, *, exclusive: bool = False) -> bool:
        st = os.fstat(fd)
        side = sidecar.stat()
        if (st.st_dev, st.st_ino) == (side.st_dev, side.st_ino):
            seen.append(kiro_crew_sel._CHAIN_HOLDS_MUTEX.locked())
        return real(fd, exclusive=exclusive)

    monkeypatch.setattr(platform_compat, name, _spy)
    return seen


def test_an_off_loop_append_takes_the_flock_under_the_registry_mutex(tmp_path, monkeypatch):
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    seen = _spy_sidecar_tries(monkeypatch, log, "try_acquire_lock_or_raise")

    log.log(_make_event(event_id="off-loop"))

    assert seen, "the off-loop append never tried the sidecar's lock"
    assert all(seen), "the off-loop append took the flock outside the registry mutex"
    assert "off-loop" in log._path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_loop_side_critical_audit_takes_the_flock_under_the_registry_mutex(
    tmp_path, monkeypatch
):
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    seen = _spy_sidecar_tries(monkeypatch, log, "try_acquire_lock")

    log.log(_make_event(event_id="on-loop"), critical=True)

    assert seen == [True], "the loop-side audit took the flock outside the registry mutex"
    assert "on-loop" in log._path.read_text(encoding="utf-8")


def test_a_release_that_raises_still_drops_the_record(tmp_path):
    # A record left on a closed descriptor number is joined by the next writer,
    # which, as the last one out, closes that number again whoever holds it by then.
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    key = str(log._chain_lock_path())

    def _raising_release(_fd: int) -> None:
        raise ImportError("release failed")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(platform_compat, "release_lock", _raising_release)
        with pytest.raises(ImportError):
            with log._chain_lock():
                pass

    with kiro_crew_sel._CHAIN_HOLDS_MUTEX:
        assert key not in kiro_crew_sel._CHAIN_HOLDS, "the released hold kept its record"
    read_end, write_end = os.pipe()
    try:
        log.log(_make_event(event_id="after-failed-release"))
        os.fstat(read_end)
        os.fstat(write_end)
    finally:
        os.close(read_end)
        os.close(write_end)
    assert "after-failed-release" in log._path.read_text(encoding="utf-8")
