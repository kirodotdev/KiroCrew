"""The replay helper (``automation_replay.py``) runs today's cron service on a store copy.

Event-routing plan, Phase 0 (§3.3). Stores are written through the product writer
into ``tmp_path`` and replayed on a virtual clock through the real ``CronService``.
Checked: the fires each kind of job makes, a job that follows its host's zone, a
stable answer on a second run, the copy's bytes left as they were, and a refusal
(``ReplayError``) instead of a partial or empty answer.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import automation_replay
import pytest
from automation_replay import Fire, ReplayError, replay_crons, replay_crons_async
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

from kiro_crew.cron import CronService

_DAY = 86400.0
_DAYS = 3


def _start() -> float:
    # The next UTC midnight at least a day after now: every job below was created
    # before it, so its first fire is the catch-up or the schedule, never "not yet".
    return (math.floor(time.time() / _DAY) + 2) * _DAY


def _cron_store(tmp_path: Path, start: float) -> tuple[Path, dict[str, str]]:
    svc = CronService(base_dir=tmp_path)
    ids = {
        "daily": svc.add_job(name="daily", message="m", cron_expr="0 9 * * *", timezone="UTC").id,
        "hourly": svc.add_job(name="hourly", message="m", every_secs=3600).id,
        "once": svc.add_job(name="once", message="m", at_ts=start + _DAY + 60).id,
        "paused": svc.add_job(name="paused", message="m", every_secs=600, enabled=False).id,
    }
    (path,) = list(tmp_path.rglob("crons.json"))
    return path, ids


def _by_subject(fires: list[Fire]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for fire in fires:
        out.setdefault(fire.subject_id, []).append(fire.ts)
    return out


def test_cron_replay_lists_each_kind_of_job(tmp_path) -> None:
    start = _start()
    path, ids = _cron_store(tmp_path, start)
    fires = replay_crons(path, start, start + _DAYS * _DAY)
    by_job = _by_subject(fires)
    assert len(by_job[ids["daily"]]) == _DAYS
    assert {
        datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M") for ts in by_job[ids["daily"]]
    } == {"09:00"}
    hourly = by_job[ids["hourly"]]
    assert len(hourly) == _DAYS * 24
    assert hourly[0] == start  # an overdue interval job catches up at once
    assert {b - a for a, b in zip(hourly, hourly[1:])} == {3600.0}
    assert by_job[ids["once"]] == [start + _DAY + 60]
    assert ids["paused"] not in by_job
    assert fires == sorted(fires)


def test_a_job_already_due_when_the_window_opens_fires_at_its_start(tmp_path) -> None:
    start = _start() + 9 * 3600  # 09:00 UTC on the day
    svc = CronService(base_dir=tmp_path)
    daily = svc.add_job(name="daily", message="m", cron_expr="0 9 * * *", timezone="UTC")
    late = svc.add_job(name="late", message="m", at_ts=start - 30)
    (path,) = list(tmp_path.rglob("crons.json"))
    by_job = _by_subject(replay_crons(path, start, start + 600))
    assert by_job[daily.id] == [start]
    assert by_job[late.id] == [start]


def test_a_lone_daily_job_due_as_the_window_opens_fires_within_one_poll(tmp_path) -> None:
    start = _start() + 9 * 3600  # 09:00 UTC on the day
    svc = CronService(base_dir=tmp_path)
    daily = svc.add_job(name="daily", message="m", cron_expr="0 9 * * *", timezone="UTC")
    (path,) = list(tmp_path.rglob("crons.json"))
    (tick,) = _by_subject(replay_crons(path, start, start + 60))[daily.id]
    assert start <= tick <= start + 30


def test_an_overdue_one_shot_waits_out_its_skip_dates(tmp_path) -> None:
    start = _start()
    skipped = [
        datetime.fromtimestamp(start + i * _DAY, tz=timezone.utc).strftime("%Y-%m-%d")
        for i in range(2)
    ]
    svc = CronService(base_dir=tmp_path)
    late = svc.add_job(
        name="late", message="m", at_ts=start - 60, timezone="UTC", skip_dates=skipped
    )
    (path,) = list(tmp_path.rglob("crons.json"))
    (tick,) = _by_subject(replay_crons(path, start, start + 3 * _DAY))[late.id]
    assert start + 2 * _DAY <= tick < start + 2 * _DAY + 60


def test_a_simulated_success_ends_the_failure_backoff(tmp_path) -> None:
    start = _start()
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="poll", message="m", every_secs=60, auto_pause_after_failures=0)
    (path,) = list(tmp_path.rglob("crons.json"))
    doc = json.loads(path.read_text(encoding="utf-8"))
    (record,) = [j for j in doc["jobs"] if j["id"] == job.id]
    record["consecutive_failures"] = 12
    record["last_run_ts"] = start - 30
    path.write_text(json.dumps(doc), encoding="utf-8")
    ticks = _by_subject(replay_crons(path, start, start + 2 * 3600))[job.id]
    assert ticks[0] > start + 60  # the streak's backoff holds the first run
    assert {b - a for a, b in zip(ticks, ticks[1:])} == {60.0}  # then the plain cadence


def test_cron_replay_is_stable_and_never_writes_the_copy(tmp_path) -> None:
    start = _start()
    path, _ids = _cron_store(tmp_path, start)
    raw = path.read_bytes()
    first = replay_crons(path, start, start + 2 * _DAY)
    assert replay_crons(path, start, start + 2 * _DAY) == first
    assert path.read_bytes() == raw


@pytest.mark.parametrize("raw", [b"[]", b'{"jobs": [', b"\xff\xfe"])
def test_a_store_the_service_cannot_read_is_refused(tmp_path, raw: bytes) -> None:
    path = tmp_path / "crons.json"
    path.write_bytes(raw)
    with pytest.raises(ReplayError, match="cannot read"):
        replay_crons(path, 0.0, _DAY)


def test_a_window_past_the_fire_cap_is_refused(tmp_path, monkeypatch) -> None:
    start = _start()
    path, _ids = _cron_store(tmp_path, start)
    monkeypatch.setattr(automation_replay, "MAX_FIRES", 5)
    with pytest.raises(ReplayError, match="more than 5 fires"):
        replay_crons(path, start, start + _DAY)


@pytest.mark.parametrize("window", [(_DAY, 0.0), (0.0, math.inf), (math.nan, _DAY)])
def test_a_window_that_is_not_a_forward_range_is_refused(tmp_path, window) -> None:
    path, _ids = _cron_store(tmp_path, _start())
    with pytest.raises(ReplayError, match="forward range"):
        replay_crons(path, *window)


@pytest.mark.asyncio
async def test_cron_replay_runs_from_an_event_loop(tmp_path) -> None:
    start = _start()
    path, ids = await asyncio.to_thread(_cron_store, tmp_path, start)
    fires = await replay_crons_async(path, start, start + _DAY)
    assert ids["hourly"] in _by_subject(fires)


def test_a_job_that_follows_its_host_runs_in_the_source_hosts_zone(tmp_path) -> None:
    start = _start()
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="local", message="m", cron_expr="0 9 * * *", timezone="local")
    (path,) = list(tmp_path.rglob("crons.json"))
    fires = replay_crons(path, start, start + _DAY, host_timezone="America/Los_Angeles")
    zone = ZoneInfo("America/Los_Angeles")
    (tick,) = _by_subject(fires)[job.id]
    assert datetime.fromtimestamp(tick, tz=zone).strftime("%H:%M") == "09:00"


@pytest.mark.parametrize("zone", ["Not/AZone", "local"])
def test_a_host_zone_that_is_not_a_real_zone_is_refused(tmp_path, zone: str) -> None:
    path, _ids = _cron_store(tmp_path, _start())
    with pytest.raises(ReplayError, match="IANA"):
        replay_crons(path, _start(), _start() + _DAY, host_timezone=zone)
