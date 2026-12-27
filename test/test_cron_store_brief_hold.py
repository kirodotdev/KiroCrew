"""A brief Windows hold on ``crons.json`` makes a cron write wait or answer busy (GH-58955).

On Windows a backup, sync or scan program holding the store makes the read in
``_sync`` raise ``PermissionError``, or the publishing rename raise it once
``atomic_write``'s short retry is spent. The read is retried while the hold is
seen, for up to the store lock's timeout, and a hold that outlasts it answers the
retryable :class:`CronStoreBusy`, never the move-aside advice of
:class:`CronStoreUnreadable`. A refusal with no hold behind it, and every refusal
on POSIX, keeps today's answer. The read, the rename and the hold probe are
stand-ins, the Windows branch is switched on for the cron store and
``atomic_write`` only, and the clock moves only by its own sleeps, so no test
waits on real time.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path
from typing import Any, Iterator

import pytest
from windows_sim import atomic_write_retries_as_on_windows, read_sharing_violation

from kiro_crew import cron, platform_compat
from kiro_crew.cron import CronService, CronStoreBusy, CronStoreUnreadable
from kiro_crew.cron_service.service import store_sync
from kiro_crew.cron_service.store import _FILE_LOCK_POLL_SECS, _FILE_LOCK_TIMEOUT_SECS
from kiro_crew.testing.clock import ManualClock

_STORE = "crons.json"


class _PlatformCompat:
    """The cron store's ``platform_compat``: *windows* and *held* chosen, the rest real.

    *held* is the probe's answer, or the answers it gives in turn.
    """

    def __init__(self, *, windows: bool, held: bool | list[bool]) -> None:
        self.IS_WINDOWS = windows
        self._held = held

    def file_held_open_elsewhere(self, _path: Path) -> bool:
        if isinstance(self._held, list):
            return self._held.pop(0)
        return self._held

    def __getattr__(self, name: str) -> Any:
        return getattr(platform_compat, name)


def _service(tmp_path: Path) -> CronService:
    service = CronService(base_dir=tmp_path)
    service.add_job(name="seed", message="hello", every_secs=3600)
    return service


@contextlib.contextmanager
def _hold(*, windows: bool, held: bool | list[bool]) -> Iterator[ManualClock]:
    """The cron store as on Windows (or not), a hold seen (or not), on a manual clock."""
    clock = ManualClock()
    with pytest.MonkeyPatch.context() as mp:
        clock.install(mp, cron)
        stand_in = _PlatformCompat(windows=windows, held=held)
        mp.setattr(store_sync, "platform_compat", stand_in, raising=False)
        yield clock


def _names_on_disk(tmp_path: Path) -> list[str]:
    return sorted(job.name for job in CronService(base_dir=tmp_path).list_jobs(True))


def _add_second(service: CronService) -> Exception | None:
    """Add a job; return the error that escaped, or None when it was saved."""
    try:
        service.add_job(name="second", message="hello", every_secs=3600)
    except Exception as exc:  # noqa: BLE001 -- which error escapes is what is under test
        return exc
    return None


def test_a_read_held_for_a_moment_waits_and_the_write_lands(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with _hold(windows=True, held=True) as clock, read_sharing_violation(match=_STORE, times=3):
        escaped = _add_second(service)

    assert escaped is None
    assert clock.sleeps == (_FILE_LOCK_POLL_SECS,) * 3
    assert service._load_failed is False
    assert _names_on_disk(tmp_path) == ["second", "seed"]


def test_a_read_hold_that_outlasts_the_lock_wait_is_busy_not_unreadable(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with _hold(windows=True, held=True) as clock, read_sharing_violation(match=_STORE, times=10**6):
        escaped = _add_second(service)

    assert isinstance(escaped, CronStoreBusy), repr(escaped)
    assert "aside" not in str(escaped)
    assert service._load_failed is False
    assert sum(clock.sleeps) == pytest.approx(_FILE_LOCK_TIMEOUT_SECS, abs=_FILE_LOCK_POLL_SECS)
    assert _names_on_disk(tmp_path) == ["seed"]


def test_a_new_hold_on_the_read_after_a_hold_ends_keeps_waiting(tmp_path: Path) -> None:
    service = _service(tmp_path)
    probe = [False, True, True]
    with _hold(windows=True, held=probe) as clock, read_sharing_violation(match=_STORE, times=3):
        escaped = _add_second(service)

    assert escaped is None, repr(escaped)
    assert probe == []
    assert clock.sleeps == (_FILE_LOCK_POLL_SECS,) * 2
    assert _names_on_disk(tmp_path) == ["second", "seed"]


@pytest.mark.parametrize("windows, held", [(False, True), (True, False)])
def test_a_read_refusal_with_no_hold_still_refuses_as_unreadable(
    tmp_path: Path, windows: bool, held: bool
) -> None:
    service = _service(tmp_path)
    with (
        _hold(windows=windows, held=held) as clock,
        read_sharing_violation(match=_STORE, times=10**6),
    ):
        escaped = _add_second(service)

    assert isinstance(escaped, CronStoreUnreadable), repr(escaped)

    assert clock.sleeps == ()
    assert service._load_failed is True


def test_a_held_read_on_the_event_loop_is_not_slept_over(tmp_path: Path) -> None:
    service = _service(tmp_path)

    async def sync_on_the_loop() -> None:
        service._sync()

    with _hold(windows=True, held=True) as clock, read_sharing_violation(match=_STORE, times=10**6):
        asyncio.run(sync_on_the_loop())

    assert clock.sleeps == ()
    assert service._load_failed is True


@contextlib.contextmanager
def _refuse_publish(
    store: Path, *, names_the_store: bool = True, winerror: int | None = None
) -> Iterator[None]:
    """Make every rename onto *store* fail as a held destination does on Windows.

    os.replace names both ends, the temp file and then the store; a refusal that
    does not name the store stands in for one from another step of the save.
    *winerror* is set by hand, since only Windows' OSError takes it as an argument.
    """
    real_replace = os.replace

    def replace(src: Any, dst: Any, **kwargs: Any) -> None:
        if Path(dst) == store:
            target = str(dst) if names_the_store else None
            refusal = PermissionError(13, "Access is denied", str(src), None, target)
            refusal.winerror = winerror  # type: ignore[attr-defined]
            raise refusal
        real_replace(src, dst, **kwargs)

    with pytest.MonkeyPatch.context() as mp, atomic_write_retries_as_on_windows():
        mp.setattr(os, "replace", replace)
        yield


def test_a_held_destination_on_publish_is_busy(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with _hold(windows=True, held=True), _refuse_publish(service._path):
        escaped = _add_second(service)

    assert isinstance(escaped, CronStoreBusy), repr(escaped)
    assert isinstance(escaped.__cause__, PermissionError)
    assert _names_on_disk(tmp_path) == ["seed"]


def test_a_sharing_violation_on_publish_is_busy_after_the_holder_lets_go(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with _hold(windows=True, held=False), _refuse_publish(service._path, winerror=32):
        escaped = _add_second(service)

    assert isinstance(escaped, CronStoreBusy), repr(escaped)
    assert _names_on_disk(tmp_path) == ["seed"]


@pytest.mark.parametrize(
    "windows, held, names_the_store",
    [(False, True, True), (True, False, True), (True, True, False)],
)
def test_a_publish_refusal_with_no_hold_on_the_store_still_raises_permission_error(
    tmp_path: Path, windows: bool, held: bool, names_the_store: bool
) -> None:
    service = _service(tmp_path)
    with (
        _hold(windows=windows, held=held),
        _refuse_publish(service._path, names_the_store=names_the_store),
    ):
        escaped = _add_second(service)

    assert isinstance(escaped, PermissionError), repr(escaped)
