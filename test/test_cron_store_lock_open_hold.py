"""``cron_store_lock`` waits inside its timeout for a Windows handle that refuses the open.

On Windows a process holding ``.crons.lock`` without write sharing makes the open
raise ``PermissionError``. The lock retries that open while the hold is seen and
until its own deadline; any other refusal raises at once, as before (GH-52488).
The open and the hold probe are stand-ins, and the store's clock moves only by
its own sleeps, so no test waits on real time.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Iterator

import pytest

from kiro_crew import platform_compat
from kiro_crew.cron_service import store

# The store's clock is the fake below, so these bound no real wait.
_TIMEOUT = 5.0
_SHORT_TIMEOUT = 2.0
_POLL = 0.5


class _Clock:
    """The store module's ``time``: ``monotonic`` moves only by ``sleep``."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _patch(
    monkeypatch: pytest.MonkeyPatch, *, refusals: int, windows: bool, held: bool
) -> tuple[_Clock, list[int]]:
    """Refuse the first *refusals* opens; return the clock and the open-attempt log."""
    clock = _Clock()
    attempts: list[int] = []
    real_open = platform_compat.open_lock_file

    @contextlib.contextmanager
    def refusing_open(path: "str | os.PathLike[str]", **kwargs: bool) -> Iterator[int]:
        attempts.append(1)
        if len(attempts) <= refusals:
            raise PermissionError(13, "Permission denied", os.fspath(path))
        with real_open(path, **kwargs) as fd:
            yield fd

    monkeypatch.setattr(store, "time", clock)
    monkeypatch.setattr(platform_compat, "open_lock_file", refusing_open)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(platform_compat, "file_held_open_elsewhere", lambda _path: held)
    return clock, attempts


def test_a_held_open_is_retried_until_the_hold_clears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, attempts = _patch(monkeypatch, refusals=3, windows=True, held=True)
    with store.cron_store_lock(
        tmp_path,
        timeout=_TIMEOUT,
        poll=_POLL,  # flake-ok: the store clock is the fake _Clock; no real wait
    ):
        pass
    assert len(attempts) == 4
    assert clock.sleeps == [_POLL, _POLL, _POLL]


def test_a_hold_that_outlasts_the_timeout_still_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, _ = _patch(monkeypatch, refusals=1000, windows=True, held=True)
    with pytest.raises(PermissionError):
        with store.cron_store_lock(
            tmp_path,
            timeout=_SHORT_TIMEOUT,
            poll=_POLL,  # flake-ok: the store clock is the fake _Clock; no real wait
        ):
            pass  # pragma: no cover - the open never succeeds
    assert sum(clock.sleeps) == _SHORT_TIMEOUT


@pytest.mark.parametrize("windows, held", [(False, True), (True, False)])
def test_a_refusal_with_no_hold_raises_without_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool, held: bool
) -> None:
    clock, attempts = _patch(monkeypatch, refusals=1000, windows=windows, held=held)
    with pytest.raises(PermissionError):
        with store.cron_store_lock(
            tmp_path,
            timeout=_TIMEOUT,
            poll=_POLL,  # flake-ok: the store clock is the fake _Clock; no real wait
        ):
            pass  # pragma: no cover - the open never succeeds
    assert clock.sleeps == []
    # Windows with no hold seen gets one more open in case the hold just ended.
    assert len(attempts) == (2 if windows else 1)
