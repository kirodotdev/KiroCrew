"""Characterization: the cron timer re-reads ``crons.json`` within 30 seconds.

Event-routing plan, Phase 0 (contract row "Timer re-syncs the file each 30 s").
Pins today's behaviour: the scheduler's sleep never exceeds 30 s, whatever the
jobs say, and a job another process wrote to the store (a ``kirocrew cron`` call,
an app's ``CronSDK``) is run by the next tick with no call into this service.
"""

from __future__ import annotations

import time

import pytest
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row
from test_cron_merge_result_busy_store import _ADMITTED, _service, _tick

import kiro_crew.cron as cron_mod
from kiro_crew.cron import CronService
from kiro_crew.cron_service.schedule import _TIMER_POLL_SECS


def test_the_timer_poll_is_thirty_seconds() -> None:
    assert _TIMER_POLL_SECS == 30


def test_a_far_job_still_wakes_the_timer_within_the_poll(tmp_path) -> None:
    service = CronService(base_dir=tmp_path)
    service.add_job(name="weekly", message="m", at_ts=time.time() + 7 * 86400)
    assert service._effective_delay() == 30


@pytest.mark.asyncio
async def test_a_job_another_writer_saved_runs_on_the_next_tick(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[str] = []
    service = await _service(tmp_path, runs)
    monkeypatch.setattr(cron_mod, "admission_check", lambda *a, **k: _ADMITTED)
    try:
        other = CronService(base_dir=tmp_path)  # the CLI / another process
        written = await other.add_job_async("remind", "m", at_ts=time.time() - 1)
        assert service.get_job(written.id) is None  # this service has not read it yet
        await _tick(service, written.id)
    finally:
        await service.stop()
    assert runs == [written.id]
