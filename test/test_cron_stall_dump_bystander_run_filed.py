"""A cron run a loop-stall dump names, but the breaker does not pause, is still filed.

The loop-stall watchdog hard-exits the gateway, so the cron run in flight runs
no ``finally``: no history row, no interrupt notice, no ``last_run_ts``. The
next start's breaker files every abandoned marker the newest dump does not
explain (``_file_cut_run``), and pauses the one job a cron-surface dump names.
These tests pin the runs in between: the dump's own candidates when its verdict
pauses nothing -- the loop was wedged in a chat turn, the host was suspended, or
two jobs were in flight. Each such run was cut exactly like an unexplained one,
so it gets the same filing: one ``cancelled`` row, one notice, an ``every`` job
waits for its next slot, and a started ``delete_after_run`` one-shot is parked
instead of running again on the first tick.

Counts rows, notices and dispatches; never wall time.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from stall_dump_helpers import CHAT_STACK, CRON_STACK, write_dump

from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.execution import interruption_note
from kiro_crew.dashboard import crash_dump_store

pytestmark = pytest.mark.asyncio

#: A fixed one-shot time in the past, so the job is due when the service starts.
_ONE_SHOT_SLOT = 1_700_017_200.0


@pytest.fixture
def dead_pids(monkeypatch: pytest.MonkeyPatch) -> set[int]:
    alive: set[int] = set()
    monkeypatch.setattr(crash_dump_store, "pid_exists", lambda pid: pid in alive)
    return alive


def _marker(base: Path, job: CronJob, pid: int, started_at: float, run: str) -> None:
    d = cron_inflight.running_dir(base)
    d.mkdir(parents=True, exist_ok=True)
    payload = {
        "job_id": job.id,
        "name": job.name,
        "started_at": started_at,
        "pid": pid,
        "pid_domain": crash_dump_store._pid_domain(),
    }
    (d / f"{job.id}.{run}.json").write_text(json.dumps(payload), encoding="utf-8")


class _Boot:
    def __init__(self) -> None:
        self.ran: list[str] = []
        self.notices: list[tuple[str, str]] = []

    async def on_job(self, j: CronJob) -> str | None:
        self.ran.append(j.id)
        return None

    async def notice(self, j: CronJob, detail: str) -> None:
        self.notices.append((j.id, detail))

    async def start(self, base: Path) -> CronService:
        svc = await CronService.create(base_dir=base, on_job=self.on_job)
        svc._dumps_dir = base / "dumps"
        svc.set_interrupt_alert(self.notice)
        await svc.start()
        return svc


async def test_a_one_shot_cut_by_a_chat_stall_is_parked_not_run_again(
    tmp_path: Path, dead_pids: set[int]
) -> None:
    """The loop wedged in a chat turn while a one-shot ran: the hard exit cut
    the one-shot as surely as a crash would. Left as it is, it is still
    enabled with its time passed, so the first tick runs it a second time."""
    seed = CronService(base_dir=tmp_path)
    job = seed.add_job(
        name="send-invoice", message="m", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
    )
    now = time.time()
    write_dump(tmp_path / "dumps", 4_200_001, CHAT_STACK, mtime=now - 30)
    _marker(tmp_path, job, 4_200_001, now - 60, run="cutrun")

    boot = _Boot()
    svc = await boot.start(tmp_path)
    try:
        await svc._on_timer()  # drive the first due scan instead of sleeping toward it
        # A run the scan claimed is a second run of the cut one-shot, whether or
        # not its payload has been reached by the time the service stops.
        fired = svc.is_running(job.id) or bool(boot.ran)
        rows, total = await svc._history.get_job_history(job.id)
        stored = CronService(base_dir=tmp_path).get_job(job.id)
    finally:
        await svc.stop()
    assert not fired, "the one-shot the hard exit cut was claimed to run again on the first tick"
    assert stored is not None and stored.enabled is False and stored.auto_paused is True
    assert total == 1, f"the cut one-shot left {total} history rows, want 1 cancelled row"
    assert (rows[0]["run_id"], rows[0]["status"]) == ("cutrun", "cancelled")
    assert [j for j, _ in boot.notices] == [job.id]
    assert f"kirocrew cron resume {job.id}" in boot.notices[0][1]


async def test_an_every_job_cut_by_a_chat_stall_is_filed_and_waits(
    tmp_path: Path, dead_pids: set[int]
) -> None:
    seed = CronService(base_dir=tmp_path)
    job = seed.add_job(name="hourly-digest", message="m", every_secs=3600)
    now = time.time()
    started_at = now - 600
    job.last_run_ts = started_at - 3600  # the previous run: overdue if nothing moves it
    seed._save()
    write_dump(tmp_path / "dumps", 4_200_002, CHAT_STACK, mtime=now - 30)
    _marker(tmp_path, job, 4_200_002, started_at, run="cutrun")

    boot = _Boot()
    svc = await boot.start(tmp_path)
    try:
        await svc._on_timer()
        fired = svc.is_running(job.id) or bool(boot.ran)
        rows, total = await svc._history.get_job_history(job.id)
        stored = CronService(base_dir=tmp_path).get_job(job.id)
    finally:
        await svc.stop()
    assert total == 1, f"the cut run left {total} history rows, want 1 cancelled row"
    assert (rows[0]["status"], rows[0]["error"]) == (
        "cancelled",
        interruption_note(dispatched=True),
    )
    assert stored is not None and stored.last_run_ts == started_at
    assert not fired, "the cut job was claimed to run again on the first tick"
    assert boot.notices == [(job.id, interruption_note(dispatched=True))]


async def test_two_jobs_cut_by_one_cron_stall_are_both_filed(
    tmp_path: Path, dead_pids: set[int]
) -> None:
    """Two runs in flight: the breaker names neither, and both were cut."""
    seed = CronService(base_dir=tmp_path)
    a = seed.add_job(name="a", message="m", every_secs=3600)
    b = seed.add_job(name="b", message="m", every_secs=3600)
    now = time.time()
    write_dump(tmp_path / "dumps", 4_200_003, CRON_STACK, mtime=now - 30)
    _marker(tmp_path, a, 4_200_003, now - 60, run="runa")
    _marker(tmp_path, b, 4_200_003, now - 50, run="runb")

    boot = _Boot()
    svc = await boot.start(tmp_path)
    try:
        totals = [(await svc._history.get_job_history(j.id))[1] for j in (a, b)]
        paused = [svc.get_job(j.id).auto_paused for j in (a, b)]  # type: ignore[union-attr]
    finally:
        await svc.stop()
    assert paused == [False, False]
    assert totals == [1, 1], f"history rows per cut run: {totals}, want [1, 1]"
    assert sorted(j for j, _ in boot.notices) == sorted([a.id, b.id])


async def test_a_run_cut_during_a_host_pause_is_filed(tmp_path: Path, dead_pids: set[int]) -> None:
    """The alarm fired 65 s late: the host stopped, the breaker blames no job,
    and the run in flight was still cut."""
    seed = CronService(base_dir=tmp_path)
    job = seed.add_job(name="hourly", message="m", every_secs=3600)
    alarm_fired = int(time.time()) - 30
    write_dump(
        tmp_path / "dumps", 4_200_004, CRON_STACK, mtime=alarm_fired, alarm_due=alarm_fired - 65
    )
    _marker(tmp_path, job, 4_200_004, alarm_fired - 60, run="cutrun")

    boot = _Boot()
    svc = await boot.start(tmp_path)
    try:
        _rows, total = await svc._history.get_job_history(job.id)
    finally:
        await svc.stop()
    assert total == 1, f"the cut run left {total} history rows, want 1 cancelled row"
    assert boot.notices == [(job.id, interruption_note(dispatched=True))]
