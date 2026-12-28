"""A brief Windows hold on ``crons.json`` makes a cron write wait or answer busy (GH-58955).

On Windows a backup, sync or scan program holding the store makes the read in
``_sync`` raise ``PermissionError``, or the publishing rename raise it once
``atomic_write``'s short retry is spent. The read is retried while the hold is
seen, for up to the store lock's timeout, and a hold that outlasts it answers the
retryable :class:`CronStoreBusy`, never the move-aside advice of
:class:`CronStoreUnreadable`. A refusal with no hold behind it, and every refusal
on POSIX, keeps today's answer. Most tests use stand-ins for the read, the rename
and the hold probe, with the Windows branch switched on for the cron store and
``atomic_write`` only; the Windows-only tests hold the store with a real handle
and the real probe. The clock moves only by its own sleeps, so no test waits on
real time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
from typing import Any, Iterator

import pytest
import test_secrets_usage as secrets_usage_test
from test_secrets_usage import home  # noqa: F401 -- the vault home fixture, by name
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


def test_a_reader_after_a_long_hold_refuses_as_held_not_from_the_cache(tmp_path: Path) -> None:
    from kiro_crew.dashboard.handlers.cron_shared import _cron_unreadable_response

    service = _service(tmp_path)
    with _hold(windows=True, held=True), read_sharing_violation(match=_STORE, times=10**6):
        asyncio.run(service.list_jobs_async(include_disabled=True))
        with pytest.raises(CronStoreUnreadable) as held:
            service.raise_if_store_unreadable()

    assert isinstance(held.value, CronStoreBusy)
    assert isinstance(held.value, CronStoreUnreadable)
    assert "retry" in str(held.value) and "aside" not in str(held.value)
    # The Schedule list's refusal: a 409 that says to retry, not a 500 from an uncaught
    # busy error and not the answer of a store that needs repair.
    answer = _cron_unreadable_response(held.value)
    assert answer.status == 409
    body = json.loads(answer.text or "")
    assert (body["code"], body["retryable"]) == ("cron_store_busy", True)
    damaged = json.loads(_cron_unreadable_response(CronStoreUnreadable("bad")).text or "")
    assert (damaged["code"], damaged["retryable"]) == ("cron_store_unreadable", False)
    asyncio.run(service.list_jobs_async(include_disabled=True))
    service.raise_if_store_unreadable()


def test_a_reader_can_bound_its_whole_wait_for_a_held_store(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with _hold(windows=True, held=True) as clock, read_sharing_violation(match=_STORE, times=10**6):
        asyncio.run(service.list_jobs_async(include_disabled=True, wait_secs=2.0))
        assert sum(clock.sleeps) == pytest.approx(2.0, abs=_FILE_LOCK_POLL_SECS)
        with pytest.raises(CronStoreBusy):
            service.raise_if_store_unreadable()


def test_a_bounded_reader_shares_one_wait_between_the_lock_and_the_hold(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with _hold(windows=True, held=True) as clock, read_sharing_violation(match=_STORE, times=10**6):
        real_lock = service._file_lock

        @contextlib.contextmanager
        def slow_lock(*, timeout: float) -> Iterator[None]:
            assert timeout == 2.0
            cron.time.sleep(1.5)
            with real_lock():
                yield

        service._file_lock = slow_lock  # type: ignore[method-assign]
        asyncio.run(service.list_jobs_async(include_disabled=True, wait_secs=2.0))
    assert sum(clock.sleeps) == pytest.approx(2.0, abs=_FILE_LOCK_POLL_SECS)


def test_readers_refuse_the_cache_while_a_held_read_is_still_waiting(tmp_path: Path) -> None:
    service = _service(tmp_path)
    seen: list[bool] = []
    with _hold(windows=True, held=True), read_sharing_violation(match=_STORE, times=3):
        stand_in = store_sync.platform_compat
        real_probe = stand_in.file_held_open_elsewhere

        def probe(path: Path) -> bool:
            seen.append(service._read_held)
            return real_probe(path)

        stand_in.file_held_open_elsewhere = probe
        escaped = _add_second(service)

    assert escaped is None, repr(escaped)
    assert seen == [False, True, True]
    assert service._read_held is False


def test_a_store_removed_while_the_read_waits_is_gone_not_unreadable(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with _hold(windows=True, held=True), read_sharing_violation(match=_STORE, times=1):
        stand_in = store_sync.platform_compat

        def probe_then_remove(path: Path) -> bool:
            # The holder lets go and moves the store away before the read is retried.
            Path(path).unlink()
            return True

        stand_in.file_held_open_elsewhere = probe_then_remove
        escaped = _add_second(service)

    assert escaped is None, repr(escaped)
    assert service._load_failed is False
    assert _names_on_disk(tmp_path) == ["second"]


def test_a_hold_that_spans_the_start_up_load_answers_busy_not_move_aside(tmp_path: Path) -> None:
    _service(tmp_path)
    with _hold(windows=True, held=True), read_sharing_violation(match=_STORE, times=10**6):
        service = CronService(base_dir=tmp_path)
        asyncio.run(service.list_jobs_async(include_disabled=True))
        with pytest.raises(CronStoreUnreadable) as held:
            service.raise_if_store_unreadable()

    assert isinstance(held.value, CronStoreBusy), repr(held.value)
    assert "aside" not in str(held.value)


def test_a_load_after_the_hold_ends_clears_the_held_refusal(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with _hold(windows=True, held=True), read_sharing_violation(match=_STORE, times=10**6):
        asyncio.run(service.list_jobs_async(include_disabled=True))
    service._load()  # start() reloads the store this way

    service.raise_if_store_unreadable()


def test_a_job_note_is_not_settled_from_the_cache_after_a_long_hold(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard import inbox_settle

    service = _service(tmp_path)
    with _hold(windows=True, held=True), read_sharing_violation(match=_STORE, times=10**6):
        asyncio.run(service.list_jobs_async(include_disabled=True))
    # A job another process may have added since the cache's last good read.
    note = {"job_id": "added-elsewhere", inbox_settle.JOB_WAITS_FIELD: inbox_settle.JOB_WAITS_RUN}

    assert inbox_settle._job_went_on(SimpleNamespace(crons=service), note) is False
    # A cached job's own fields are no better: another process may have paused it.
    [seed] = service.list_jobs(True)
    resume = {"job_id": seed.id, inbox_settle.JOB_WAITS_FIELD: inbox_settle.JOB_WAITS_RESUME}
    assert inbox_settle._job_went_on(SimpleNamespace(crons=service), resume) is False


def test_a_resume_note_is_not_settled_from_a_cached_job_while_the_store_is_latched(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard import inbox_settle

    service = _service(tmp_path)
    [seed] = service.list_jobs(True)
    with _hold(windows=False, held=False), read_sharing_violation(match=_STORE, times=10**6):
        service._sync()
    assert service._load_failed is True
    resume = {"job_id": seed.id, inbox_settle.JOB_WAITS_FIELD: inbox_settle.JOB_WAITS_RESUME}

    assert inbox_settle._job_went_on(SimpleNamespace(crons=service), resume) is False


def test_the_held_refusal_lasts_until_the_reload_puts_its_jobs_in_place(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with _hold(windows=True, held=True), read_sharing_violation(match=_STORE, times=10**6):
        asyncio.run(service.list_jobs_async(include_disabled=True))
    CronService(base_dir=tmp_path).add_job(name="elsewhere", message="hello", every_secs=3600)
    seen_before_install: list[bool] = []
    real_apply = service._apply_held_run_records_to

    def apply_then_install(jobs: Any) -> None:
        seen_before_install.append(service._read_held)
        real_apply(jobs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(service, "_apply_held_run_records_to", apply_then_install)
        asyncio.run(service.list_jobs_async(include_disabled=True))

    assert seen_before_install == [True]
    service.raise_if_store_unreadable()
    assert sorted(job.name for job in service.list_jobs(True)) == ["elsewhere", "seed"]


def test_a_store_removed_after_a_long_hold_is_not_written_back_from_the_cache(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    [seed] = service.list_jobs(True)
    with _hold(windows=True, held=True), read_sharing_violation(match=_STORE, times=10**6):
        asyncio.run(service.list_jobs_async(include_disabled=True))
    service._path.unlink()

    assert service.update_job(seed.id, name="renamed") is None
    assert not service._path.exists()


@pytest.mark.asyncio
async def test_the_secrets_scan_during_a_long_hold_marks_cron_jobs_incomplete(
    tmp_path: Path, home: Path  # noqa: F811 -- the imported fixture
) -> None:
    # An incomplete cron_job scan is what keeps the Secrets pane from offering to
    # delete an item a schedule saved since the cache may still use.
    service = _service(tmp_path / "crew")
    with _hold(windows=True, held=True), read_sharing_violation(match=_STORE, times=10**6):
        status, data = await secrets_usage_test._get(
            secrets_usage_test._app(service), home, secrets_usage_test._config()
        )

    assert status == 200
    assert "cron_job" in data["incomplete"]


@contextlib.contextmanager
def _real_windows_hold(path: Path) -> Iterator[Any]:
    """Hold *path* as a backup or scan program does: a real handle that shares nothing."""
    import _winapi

    handle = _winapi.CreateFile(
        str(path), _winapi.GENERIC_READ, 0, _winapi.NULL, _winapi.OPEN_EXISTING, 0, _winapi.NULL
    )
    try:
        yield handle
    finally:
        _winapi.CloseHandle(handle)


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="share modes are Windows-only")
def test_a_real_windows_hold_that_outlasts_the_wait_is_busy_not_move_aside(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    clock = ManualClock()
    with pytest.MonkeyPatch.context() as mp, _real_windows_hold(service._path):
        clock.install(mp, cron)
        escaped = _add_second(service)

    assert isinstance(escaped, CronStoreBusy), repr(escaped)
    assert "aside" not in str(escaped)
    assert service._load_failed is False
    assert sum(clock.sleeps) == pytest.approx(_FILE_LOCK_TIMEOUT_SECS, abs=_FILE_LOCK_POLL_SECS)
    assert _names_on_disk(tmp_path) == ["seed"]


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="share modes are Windows-only")
def test_a_real_windows_hold_that_ends_lets_the_write_land(tmp_path: Path) -> None:
    import _winapi

    service = _service(tmp_path)
    clock = ManualClock()
    real_probe = platform_compat.file_held_open_elsewhere
    answers: list[bool] = []
    handle = _winapi.CreateFile(
        str(service._path),
        _winapi.GENERIC_READ,
        0,
        _winapi.NULL,
        _winapi.OPEN_EXISTING,
        0,
        _winapi.NULL,
    )
    held = [True]

    def let_go() -> None:
        if held:
            held.clear()
            _winapi.CloseHandle(handle)

    def probe_then_let_go(path: Any) -> bool:
        # The real probe answers; the holder lets go once it has seen the hold twice.
        if Path(path) != service._path:
            return real_probe(path)
        answers.append(real_probe(path))
        if len(answers) == 2:
            let_go()
        return answers[-1]

    try:
        with pytest.MonkeyPatch.context() as mp:
            clock.install(mp, cron)
            mp.setattr(platform_compat, "file_held_open_elsewhere", probe_then_let_go)
            escaped = _add_second(service)
    finally:
        let_go()

    assert escaped is None, repr(escaped)
    assert answers == [True, True]
    assert clock.sleeps == (_FILE_LOCK_POLL_SECS,) * 2
    assert _names_on_disk(tmp_path) == ["second", "seed"]


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="share modes are Windows-only")
def test_a_real_windows_hold_that_refuses_the_rename_is_busy(tmp_path: Path) -> None:
    from kiro_crew import atomic_write

    service = _service(tmp_path)
    # A reader that shares reads and writes but not delete: the read works, the rename does not.
    held = open(service._path, "rb")  # noqa: SIM115 - closed in the finally below
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
            escaped = _add_second(service)
    finally:
        held.close()

    assert isinstance(escaped, CronStoreBusy), repr(escaped)
    assert isinstance(escaped.__cause__, PermissionError)
    assert _names_on_disk(tmp_path) == ["seed"]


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
