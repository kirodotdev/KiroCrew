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
