"""How a refresh job's file reads (``page_refresh._file_state``), and a changed-script
denial whose save fails (``CronService.report_changed_script_async``)."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from kiro_crew.dashboard import page_refresh

_SRC = "def refresh(ctx):\n    ctx.crew_log_append('ci', {'ok': True})\n"


@pytest.fixture
def approved(monkeypatch, tmp_path) -> tuple[str, Any]:
    """An applied script file under a throwaway data home: ``(spec, path)``."""
    from kiro_crew.config import paths

    home = tmp_path / "home"
    monkeypatch.setattr(paths, "config_dir", lambda: home)
    path = page_refresh.script_path("ada-bot", _SRC)
    path.parent.mkdir(parents=True)
    path.write_text(_SRC)
    return page_refresh.script_spec("ada-bot", _SRC), path


def test_an_untouched_file_is_intact(approved) -> None:
    spec, _path = approved
    assert page_refresh._file_state(spec)[0] == "intact"


@pytest.mark.skipif(os.name == "nt", reason="POSIX links")
def test_a_link_at_the_name_is_changed_even_to_the_approved_bytes(approved) -> None:
    spec, path = approved
    copy = path.parent / "elsewhere.py"
    copy.write_text(_SRC)  # the very bytes the name hashes
    path.unlink()
    path.symlink_to(copy)
    assert page_refresh._file_state(spec)[0] == "changed"


def test_a_file_over_the_cap_is_changed_not_missing(approved) -> None:
    from kiro_crew.artifact_store.dashboard_refresh import MAX_SCRIPT_BYTES

    spec, path = approved
    path.write_text(_SRC + "#" * MAX_SCRIPT_BYTES)
    assert page_refresh._file_state(spec)[0] == "changed"


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX modes, not root")
def test_a_folder_it_cannot_search_reads_as_missing_without_raising(approved) -> None:
    spec, path = approved
    path.parent.chmod(0)
    try:
        assert page_refresh._file_state(spec) == ("missing", None)
    finally:
        path.parent.chmod(0o700)


def _failing_save(svc: Any, monkeypatch, *, after: int) -> None:
    """``svc._save`` writes *after* times, then raises as a full disk would."""
    real, calls = svc._save, [0]

    def save() -> None:
        calls[0] += 1
        if calls[0] > after:
            raise OSError("No space left on device")
        real()

    monkeypatch.setattr(svc, "_save", save)


def test_a_denial_whose_save_fails_leaves_the_job_as_it_was(monkeypatch, tmp_path) -> None:
    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    svc._load()
    job = svc.add_job(name="a", message="m", every_secs=600)
    told: list[str] = []

    async def alert(j: Any, _reason: str) -> None:
        told.append(j.id)

    svc.set_changed_script_alert(alert)
    was = (job.last_status, job.last_error, job.fire_time_denied)
    _failing_save(svc, monkeypatch, after=0)
    with pytest.raises(OSError):
        asyncio.run(svc.report_changed_script_async([job.id], "Error: changed"))
    (live,) = svc._jobs
    assert (live.last_status, live.last_error, live.fire_time_denied) == was
    assert told == []


def test_a_kept_hash_whose_save_fails_is_not_kept_in_memory(monkeypatch, tmp_path) -> None:
    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    svc._load()
    job = svc.add_job(name="a", message="m", every_secs=600)

    async def alert(j: Any, _reason: str) -> None:
        j.last_failure_hash = "h"

    svc.set_changed_script_alert(alert)
    _failing_save(svc, monkeypatch, after=1)  # the denial lands; the hash's save fails

    async def report() -> None:
        await svc.report_changed_script_async([job.id], "Error: changed")
        await asyncio.gather(*svc._timeout_alerts, return_exceptions=True)

    asyncio.run(report())
    (live,) = svc._jobs
    assert live.last_error == "Error: changed" and live.last_failure_hash != "h"


_NEW = "def refresh(ctx):\n    ctx.crew_log_append('ci', {'ok': False})\n"


@pytest.mark.parametrize("new_type", ["ci", "tickets"], ids=["new-script", "other-type"])
def test_a_page_that_drops_a_changed_script_tells_it_before_removing_it(
    monkeypatch, tmp_path, new_type
) -> None:
    import test_dashboard_page_refresh as base

    store, job = base._approved_then_changed(monkeypatch, tmp_path)
    old = page_refresh._spec_file(job.script)
    base._applied(monkeypatch, tmp_path, 4, [{"type": new_type, "every_min": 10, "script": _NEW}])
    asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert store.alerts == [job.id]
    assert job.id not in [j.id for j in store.jobs] and not old.exists()


def test_a_dropped_change_whose_denial_fails_keeps_its_job_and_file(monkeypatch, tmp_path) -> None:
    import test_dashboard_page_refresh as base

    store, job = base._approved_then_changed(monkeypatch, tmp_path)
    old = page_refresh._spec_file(job.script)

    async def busy(_ids: list[str], _reason: str) -> None:
        raise OSError("store busy")

    monkeypatch.setattr(store, "report_changed_script_async", busy)
    base._applied(monkeypatch, tmp_path, 4, [{"type": "ci", "every_min": 10, "script": _NEW}])
    with pytest.raises(RuntimeError):
        asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert [j.id for j in store.jobs] == [job.id] and old.exists()  # the next sync tells it


def test_a_denial_found_outside_a_run_shows_no_earlier_output(tmp_path) -> None:
    from kiro_crew.cron import CronService

    svc = CronService(base_dir=tmp_path)
    svc._load()
    job = svc.add_job(name="a", message="m", every_secs=600)
    with svc._file_lock():
        svc._sync_for_write()
        svc._jobs[0].last_result = "an earlier run's output"
        svc._save()
    asyncio.run(svc.report_changed_script_async([job.id], "Error: changed"))
    fresh = CronService(base_dir=tmp_path)
    fresh._load()
    assert fresh.get_job(job.id).last_error == "Error: changed"
    assert fresh.get_job(job.id).last_result == ""


def test_a_denial_the_store_lock_times_out_on_fails_the_sync_after_the_rest(
    monkeypatch, tmp_path
) -> None:
    """The changed file keeps its job and file, every other entry is reconciled, and
    the sync then raises, so Apply, rollback and Keep say it failed."""
    import test_dashboard_page_refresh as base

    from kiro_crew.cron_service.store import CronStoreBusy

    store, job = base._approved_then_changed(monkeypatch, tmp_path)
    old = page_refresh._spec_file(job.script)

    async def busy(_ids: list[str], _reason: str) -> None:
        raise CronStoreBusy("the cron store lock timed out")

    monkeypatch.setattr(store, "report_changed_script_async", busy)
    entries = [
        {"type": "ci", "every_min": 10, "script": _NEW},
        {"type": "tickets", "every_min": 10, "script": _SRC},
    ]
    base._applied(monkeypatch, tmp_path, 4, entries)
    with pytest.raises(RuntimeError, match="could not be reported"):
        asyncio.run(page_refresh.sync(store, "ada-bot", "ada"))
    assert old.exists() and job in store.jobs
    assert [page_refresh.job_type(j) for j in store.jobs] == ["ci", "tickets"]


def test_start_up_logs_a_failed_sync_and_goes_on(monkeypatch, tmp_path, caplog) -> None:
    import test_dashboard_page_refresh as base

    store, job = base._approved_then_changed(monkeypatch, tmp_path)

    async def busy(_ids: list[str], _reason: str) -> None:
        raise OSError("store busy")

    monkeypatch.setattr(store, "report_changed_script_async", busy)
    asyncio.run(page_refresh.sync_all(store))  # does not raise
    assert "syncing ada-bot's refresh jobs failed" in caplog.text


def test_a_bots_lock_is_shared_while_used_and_gone_when_idle(monkeypatch) -> None:
    import gc

    order: list[str] = []

    async def apply(name: str, gate: asyncio.Event) -> None:
        async with page_refresh.transition("ada-bot"):
            order.append(f"{name} in")
            await gate.wait()
            order.append(f"{name} out")

    async def two_applies() -> int:
        first, second = asyncio.Event(), asyncio.Event()
        a = asyncio.ensure_future(apply("a", first))
        await asyncio.sleep(0)
        b = asyncio.ensure_future(apply("b", second))
        await asyncio.sleep(0)
        second.set()  # b may go on, but must wait for a's turn
        await asyncio.sleep(0)
        first.set()
        await asyncio.gather(a, b)
        del a, b
        gc.collect()
        return len(page_refresh._SYNC_LOCKS[asyncio.get_running_loop()])

    assert asyncio.run(two_applies()) == 0
    assert order == ["a in", "a out", "b in", "b out"]
