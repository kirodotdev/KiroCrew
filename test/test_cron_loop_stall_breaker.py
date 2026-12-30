"""The cron loop-stall breaker and the in-flight markers behind it.

A gateway the loop-stall watchdog hard-exits runs no ``finally``: the run in
flight writes no ``last_run_ts``, so on the next boot the job is due again,
fires again and stalls again -- an hourly crash loop in the field. These tests
pin the two halves that end it: the run task leaves a marker on disk while it
executes and clears it on every ``finally`` path, and ``CronService.start()``
pauses the one job a cron-surface dump plus a single abandoned marker name,
BEFORE the timer is armed, once per dump.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import time
from pathlib import Path

import pytest
from stall_dump_helpers import CHAT_STACK, CRON_STACK, write_dump

from kiro_crew import cron as cron_module
from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService, CronStoreUnreadable
from kiro_crew.cron_history import CronHistoryStore, CronRunRecord
from kiro_crew.cron_service.execution import interruption_note
from kiro_crew.cron_service.schedule import _TIMER_POLL_SECS
from kiro_crew.cron_service.store import _CRONS_FILE, CronStoreBusy
from kiro_crew.dashboard import crash_dump_store
from kiro_crew.stall_attribution import StallAttribution, attribute_dump, describe
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.asyncio

#: A fixed one-shot time in the past, so the job is due when the service starts.
_ONE_SHOT_SLOT = 1_700_017_200.0


@pytest.fixture
def dead_pids(monkeypatch: pytest.MonkeyPatch) -> set[int]:
    alive: set[int] = set()
    monkeypatch.setattr(crash_dump_store, "pid_exists", lambda pid: pid in alive)
    return alive


def _abandoned_marker(
    base: Path,
    job_id: str,
    name: str,
    pid: int,
    started_at: float,
    run: str | None = None,
    phase: str | None = None,
    domain: str | None = None,
    trigger: str | None = None,
) -> None:
    d = cron_inflight.running_dir(base)
    d.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {
        "job_id": job_id,
        "name": name,
        "started_at": started_at,
        "pid": pid,
        "pid_domain": domain or crash_dump_store._pid_domain(),
    }
    if phase is not None:
        payload["phase"] = phase
    if trigger is not None:
        payload["trigger"] = trigger
    (d / (f"{job_id}.json" if run is None else f"{job_id}.{run}.json")).write_text(
        json.dumps(payload), encoding="utf-8"
    )


async def _started_service(base: Path, dumps: Path) -> CronService:
    svc = await CronService.create(base_dir=base)
    svc._dumps_dir = dumps
    await svc.start()
    return svc


async def _recording_service(
    base: Path, ran: list[str], notices: list[tuple[str, str]]
) -> CronService:
    """A started service over *base* that records every dispatch and interrupt notice."""

    async def on_job(j: CronJob) -> str | None:
        ran.append(j.id)
        return None

    async def notice(j: CronJob, detail: str) -> None:
        notices.append((j.id, detail))

    svc = await CronService.create(base_dir=base, on_job=on_job)
    svc._dumps_dir = base / "dumps"
    svc.set_interrupt_alert(notice)
    await svc.start()
    return svc


async def _held_through_start(
    base: Path, dumps: Path, monkeypatch: pytest.MonkeyPatch, ran: list[str]
) -> tuple[CronService, list[bool]]:
    """A service over *base* started while another process holds its store.

    Every read of the store raises EACCES while the returned list is non-empty
    (``held.clear()`` releases it). Every dispatch is recorded into *ran*, and
    the timer is not armed: the test ticks it.
    """
    store = base / _CRONS_FILE
    held = [True]
    read_bytes = Path.read_bytes

    def store_read(path: Path) -> bytes:
        if held and path == store:
            raise PermissionError(errno.EACCES, "held by another process")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", store_read)

    async def on_job(j: CronJob) -> str | None:
        ran.append(j.id)
        return None

    svc = await CronService.create(base_dir=base, on_job=on_job)
    svc._dumps_dir = dumps
    monkeypatch.setattr(svc, "_arm_timer", lambda: None)
    await svc.start()
    return svc, held


class TestBreaker:
    async def test_pauses_the_attributed_job_before_the_timer_arms(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="twb-refresh", message="refresh", every_secs=3600, strict_schedule=True
        )
        now = time.time()
        # The run the watchdog killed never wrote its last_run_ts, so the store
        # still says the job last ran two periods ago: OVERDUE, and strict, so
        # the timer would dispatch it at zero delay on the first tick.
        job.last_run_ts = now - 7200
        seed._save()
        write_dump(tmp_path / "dumps", 4_100_001, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_001, now - 60)

        fired: list[str] = []
        svc = await CronService.create(base_dir=tmp_path, on_job=lambda j: _record(fired, j))
        svc._dumps_dir = tmp_path / "dumps"
        await svc.start()
        try:
            # Let a timer tick happen: an unpaused overdue `every` job would fire.
            await asyncio.sleep(0.2)
            assert (
                fired == []
            ), "the overdue job fired: the breaker ran after the timer, or not at all"
            paused = svc.get_job(job.id)
            assert paused is not None
            assert paused.auto_paused is True and paused.enabled is False
            assert paused.last_status == "error"
            assert paused.last_error is not None
            assert "loop-stall watchdog" in paused.last_error
            assert f"kirocrew cron resume {job.id}" in paused.last_error
            # Persisted, so a reload sees the pause.
            raw = json.loads((tmp_path / _CRONS_FILE).read_text(encoding="utf-8"))
            (rec,) = [r for r in raw["jobs"] if r["id"] == job.id]
            assert rec["auto_paused"] is True
            # The marker was consumed -- the breaker acted on it, and the verdict
            # now lives in last_error -- and the dump is claimed.
            assert cron_inflight.read_markers(tmp_path) == []
            assert cron_inflight.read_claim(tmp_path).startswith("loopstall-")
        finally:
            await svc.stop()

    async def test_second_boot_does_not_re_pause_a_resumed_job(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="hourly", message="m", every_secs=3600)
        now = time.time()
        write_dump(tmp_path / "dumps", 4_100_002, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_002, now - 60)
        svc = await _started_service(tmp_path, tmp_path / "dumps")
        await svc.stop()
        assert svc.get_job(job.id).auto_paused is True  # type: ignore[union-attr]
        # Operator resumes; the dump is still on disk for a week.
        resumed = CronService(base_dir=tmp_path)
        assert resumed.enable_job(job.id, True) is True
        again = await _started_service(tmp_path, tmp_path / "dumps")
        try:
            j = again.get_job(job.id)
            assert j is not None and j.auto_paused is False and j.enabled is True
        finally:
            await again.stop()

    async def test_non_cron_dump_pauses_nothing(self, tmp_path: Path, dead_pids: set[int]) -> None:
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="bystander", message="m", every_secs=3600)
        now = time.time()
        dump = write_dump(tmp_path / "dumps", 4_100_003, CHAT_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_003, now - 60)
        svc = await _started_service(tmp_path, tmp_path / "dumps")
        try:
            j = svc.get_job(job.id)
            assert j is not None and j.auto_paused is False and j.enabled is True
            # Swept, but the record keeps the bystander for the doctor -- and the
            # chat surface still implicates no job.
            assert cron_inflight.read_markers(tmp_path) == []
            later = attribute_dump(dump, tmp_path)
            assert later.is_cron is False
            assert [m.job_id for m in later.candidates] == [job.id]
        finally:
            await svc.stop()

    async def test_a_host_wide_pause_pauses_nothing(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """The alarm fired 65 s after it was due: the host stopped, not the job."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="hourly", message="m", every_secs=3600)
        fired = 1_762_540_000  # any instant: the breaker does not age dumps
        write_dump(tmp_path / "dumps", 4_100_009, CRON_STACK, mtime=fired, alarm_due=fired - 65)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_009, fired - 60)
        svc = await _started_service(tmp_path, tmp_path / "dumps")
        try:
            j = svc.get_job(job.id)
            assert j is not None and j.auto_paused is False and j.enabled is True
        finally:
            await svc.stop()

    async def test_two_candidates_pause_nothing(self, tmp_path: Path, dead_pids: set[int]) -> None:
        seed = CronService(base_dir=tmp_path)
        a = seed.add_job(name="a", message="m", every_secs=3600)
        b = seed.add_job(name="b", message="m", every_secs=3600)
        now = time.time()
        dump = write_dump(tmp_path / "dumps", 4_100_004, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, a.id, a.name, 4_100_004, now - 60)
        _abandoned_marker(tmp_path, b.id, b.name, 4_100_004, now - 50)
        svc = await _started_service(tmp_path, tmp_path / "dumps")
        try:
            for jid in (a.id, b.id):
                j = svc.get_job(jid)
                assert j is not None and j.auto_paused is False
            # The markers are swept, but the verdict the breaker declined to act
            # on is what the operator needs: the doctor, reading the same dump
            # later, must still name both candidates.
            assert cron_inflight.read_markers(tmp_path) == []
            later = attribute_dump(dump, tmp_path)
            assert later.job is None
            assert sorted(m.job_id for m in later.candidates) == sorted([a.id, b.id])
            assert "2 jobs were in flight" in "\n".join(describe(later))
        finally:
            await svc.stop()

    async def test_a_one_shot_cut_by_a_chat_stall_is_parked_not_run_again(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """The loop wedged in a chat turn while a one-shot ran: the verdict blames
        no job, but the hard exit cut the run all the same. Left as it was, the
        one-shot is still enabled with its time passed, so the first timer tick
        would run its payload a second time."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="send-invoice", message="m", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        now = time.time()
        write_dump(tmp_path / "dumps", 4_100_031, CHAT_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_031, now - 60, run="cutrun")
        ran: list[str] = []
        notices: list[tuple[str, str]] = []
        svc = await _recording_service(tmp_path, ran, notices)
        try:
            await svc._on_timer()  # drive the first due scan instead of sleeping toward it
            # A claimed run is a second run of the cut one-shot, whether or not its
            # payload is reached before the service stops.
            assert not (svc.is_running(job.id) or ran), "the cut one-shot was claimed to run again"
            stored = CronService(base_dir=tmp_path).get_job(job.id)
            assert stored is not None and stored.enabled is False and stored.auto_paused is True
            rows, total = await svc._history.get_job_history(job.id)
            assert total == 1, f"the cut one-shot left {total} history rows, want 1 cancelled row"
            assert (rows[0]["run_id"], rows[0]["status"]) == ("cutrun", "cancelled")
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await svc.stop()
        assert [j for j, _ in notices] == [job.id]
        assert f"kirocrew cron resume {job.id}" in notices[0][1]

    async def test_an_every_job_cut_by_a_chat_stall_is_filed_and_waits(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="hourly-digest", message="m", every_secs=3600)
        now = time.time()
        started_at = now - 600
        # The previous run's stamp: overdue now, so left as it was the timer
        # would run the job again at once.
        job.last_run_ts = started_at - 3600
        seed._save()
        write_dump(tmp_path / "dumps", 4_100_032, CHAT_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_032, started_at, run="cutrun")
        ran: list[str] = []
        notices: list[tuple[str, str]] = []
        svc = await _recording_service(tmp_path, ran, notices)
        try:
            await svc._on_timer()
            assert not (svc.is_running(job.id) or ran), "the cut job was claimed to run again"
            rows, total = await svc._history.get_job_history(job.id)
            assert total == 1, f"the cut run left {total} history rows, want 1 cancelled row"
            note = interruption_note(dispatched=True)
            assert (rows[0]["status"], rows[0]["error"]) == ("cancelled", note)
            stored = CronService(base_dir=tmp_path).get_job(job.id)
            assert stored is not None and stored.last_run_ts == started_at
        finally:
            await svc.stop()
        assert notices == [(job.id, note)]

    async def test_two_runs_cut_by_one_cron_stall_are_both_filed(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """Two runs in flight: the verdict blames neither, and both were cut."""
        seed = CronService(base_dir=tmp_path)
        a = seed.add_job(name="a", message="m", every_secs=3600)
        b = seed.add_job(name="b", message="m", every_secs=3600)
        now = time.time()
        write_dump(tmp_path / "dumps", 4_100_033, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, a.id, a.name, 4_100_033, now - 60, run="runa")
        _abandoned_marker(tmp_path, b.id, b.name, 4_100_033, now - 50, run="runb")
        ran: list[str] = []
        notices: list[tuple[str, str]] = []
        svc = await _recording_service(tmp_path, ran, notices)
        try:
            totals = [(await svc._history.get_job_history(j.id))[1] for j in (a, b)]
            assert totals == [1, 1], f"history rows per cut run: {totals}, want [1, 1]"
            for j in (a, b):
                stored = svc.get_job(j.id)
                assert stored is not None and stored.auto_paused is False
        finally:
            await svc.stop()
        assert sorted(j for j, _ in notices) == sorted([a.id, b.id])

    async def test_a_run_cut_during_a_host_pause_is_filed(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """The alarm fired 65 s late: the host stopped, the verdict blames no job,
        and the run in flight was still cut."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="hourly", message="m", every_secs=3600)
        fired = int(time.time()) - 30
        write_dump(tmp_path / "dumps", 4_100_034, CRON_STACK, mtime=fired, alarm_due=fired - 65)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_034, fired - 60, run="cutrun")
        ran: list[str] = []
        notices: list[tuple[str, str]] = []
        svc = await _recording_service(tmp_path, ran, notices)
        try:
            rows, total = await svc._history.get_job_history(job.id)
            assert total == 1, f"the cut run left {total} history rows, want 1 cancelled row"
            note = interruption_note(dispatched=True)
            assert (rows[0]["status"], rows[0]["error"]) == ("cancelled", note)
            stored = svc.get_job(job.id)
            assert stored is not None and stored.auto_paused is False
        finally:
            await svc.stop()
        assert notices == [(job.id, note)]

    async def test_a_run_in_its_jitter_wait_is_not_a_second_candidate(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """A run still sleeping out its jitter has run nothing, so it cannot
        have stalled the loop: the stalled job is still the one paused, and the
        waiting run is filed as one that never started."""
        seed = CronService(base_dir=tmp_path)
        stalled = seed.add_job(name="stalled", message="m", every_secs=3600)
        waiting = seed.add_job(name="waiting", message="m", cron_expr="0 9 * * *", timezone="UTC")
        now = time.time()
        write_dump(tmp_path / "dumps", 4_100_015, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, stalled.id, stalled.name, 4_100_015, now - 60)
        _abandoned_marker(
            tmp_path, waiting.id, waiting.name, 4_100_015, now - 50, run="waitrun", phase="jitter"
        )
        svc = await _started_service(tmp_path, tmp_path / "dumps")
        try:
            assert svc.get_job(stalled.id).auto_paused is True  # type: ignore[union-attr]
            assert svc.get_job(waiting.id).auto_paused is False  # type: ignore[union-attr]
            rows, total = await svc._history.get_job_history(waiting.id)
            assert total == 1, "the run cut in its jitter wait left no history row"
            assert (rows[0]["status"], rows[0]["error"]) == (
                "cancelled",
                interruption_note(dispatched=False),
            )
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await svc.stop()

    async def test_a_marker_no_dump_explains_is_swept(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """The general cleanup: with no dump left there is nothing to attribute a
        marker to, so keeping it would only make `doctor` report evidence that
        names no crash."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="stale", message="m", every_secs=3600)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_009, time.time() - 600)
        svc = await _started_service(tmp_path, tmp_path / "no-dumps")
        try:
            assert cron_inflight.read_markers(tmp_path) == []
        finally:
            await svc.stop()

    async def test_a_run_no_dump_explains_is_filed_before_its_marker_goes(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """A crash, a kill or a power loss leaves no dump, and the cut run ran
        no ``finally``: its marker is all that says it ran. The boot files it as
        ``stop()`` files a run it cut -- the job waits for its next slot, a
        cancelled row, the interrupt notice -- and only then removes the marker."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="hard-cut", message="m", every_secs=3600)
        started_at = time.time() - 600
        # The previous run's stamp: overdue now, so left as it is the timer
        # would run the job again at once, against what the notice says.
        job.last_run_ts = started_at - 3600
        seed._save()
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_011, started_at)
        notices: list[tuple[str, str]] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append((j.id, detail))

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        await svc.start()
        try:
            rows, total = await svc._history.get_job_history(job.id)
            assert total == 1, "the cut run left no history row"
            note = interruption_note(dispatched=True)
            assert (rows[0]["status"], rows[0]["started_at"], rows[0]["error"]) == (
                "cancelled",
                started_at,
                note,
            )
            assert cron_inflight.read_markers(tmp_path) == []
            filed = CronService(base_dir=tmp_path).get_job(job.id)
            assert filed is not None and filed.last_run_ts == started_at
        finally:
            await svc.stop()
        assert notices == [(job.id, note)]

    async def test_a_cut_run_is_filed_under_the_trigger_its_marker_names(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """The row filed for a cut run says how the run was started: a cut
        manual run must not read as a timer run. A marker an older
        build wrote, with no trigger, still files as ``scheduled``."""
        seed = CronService(base_dir=tmp_path)
        manual = seed.add_job(name="manual-cut", message="m", every_secs=3600)
        legacy = seed.add_job(name="legacy-cut", message="m", every_secs=3600)
        seed._save()
        started_at = time.time() - 600
        _abandoned_marker(
            tmp_path, manual.id, manual.name, 4_100_021, started_at, run="manrun", trigger="manual"
        )
        _abandoned_marker(tmp_path, legacy.id, legacy.name, 4_100_022, started_at, run="oldrun")
        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        await svc.start()
        try:
            rows, _ = await svc._history.get_job_history(manual.id)
            assert [(r["run_id"], r["status"], r["trigger"]) for r in rows] == [
                ("manrun", "cancelled", "manual")
            ]
            rows, _ = await svc._history.get_job_history(legacy.id)
            assert [(r["run_id"], r["trigger"]) for r in rows] == [("oldrun", "scheduled")]
        finally:
            await svc.stop()

    async def test_a_run_cut_in_its_jitter_wait_is_filed_as_never_started(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """A hard exit in the jitter wait leaves the marker written before the
        wait. The run executed nothing, so its row and notice say it never
        started, as a graceful stop at the same point says."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="daily", message="m", cron_expr="0 9 * * *", timezone="UTC")
        claimed_at = time.time() - 600
        _abandoned_marker(
            tmp_path, job.id, job.name, 4_100_014, claimed_at, run="waitrun", phase="jitter"
        )
        notices: list[tuple[str, str]] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append((j.id, detail))

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        await svc.start()
        try:
            rows, total = await svc._history.get_job_history(job.id)
            assert total == 1, "the run cut in its jitter wait left no history row"
            note = interruption_note(dispatched=False)
            assert (rows[0]["status"], rows[0]["started_at"], rows[0]["error"]) == (
                "cancelled",
                claimed_at,
                note,
            )
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await svc.stop()
        assert notices == [(job.id, note)]

    async def test_a_started_one_shot_a_hard_exit_cut_is_parked(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cut one-shot stays inspectable but cannot fire on the first timer tick."""
        from unittest.mock import MagicMock

        from kiro_crew import sel as sel_mod

        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="launch-reminder", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_018, _ONE_SHOT_SLOT + 5, run="cutrun")
        stub = MagicMock()
        monkeypatch.setattr(sel_mod, "sel", lambda: stub)
        ran: list[str] = []
        notices: list[tuple[str, str]] = []

        async def on_job(j: CronJob) -> str | None:
            ran.append(j.id)
            return None

        async def notice(j: CronJob, detail: str) -> None:
            notices.append((j.id, detail))

        svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        await svc.start()
        try:
            # Drive the first due scan instead of sleeping toward it.
            await svc._on_timer()
            stored = CronService(base_dir=tmp_path).get_job(job.id)
            assert stored is not None
            assert stored.enabled is False and stored.auto_paused is True
            assert stored.last_status == "error"
            assert "paused" in (stored.last_error or "").lower()
            assert f"kirocrew cron resume {job.id}" in (stored.last_error or "")
            assert ran == [], "the parked one-shot fired on the first timer tick"
            assert cron_inflight.abandoned_markers(tmp_path) == []
            rows, total = await svc._history.get_job_history(job.id)
            assert (total, rows[0]["run_id"], rows[0]["status"]) == (
                1,
                "cutrun",
                "cancelled",
            )
            note = rows[0]["error"]
            assert "paused" in note.lower()
            assert f"kirocrew cron resume {job.id}" in note
        finally:
            await svc.stop()
        assert notices == [(job.id, note)]
        pause_outcomes = [
            c.kwargs.get("outcome")
            for c in stub.log_tool_invocation.call_args_list
            if c.kwargs.get("tool_kind") == "cron_auto_pause"
        ]
        assert pause_outcomes == ["auto_paused_cut_run"]
        removals = [
            c
            for c in stub.log_api_access.call_args_list
            if c.kwargs.get("outcome") == "one_shot_completed"
        ]
        assert removals == []

    async def test_an_already_filed_failed_one_shot_keeps_its_resume(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A surviving marker cannot undo the operator's resume of a filed run."""
        from unittest.mock import MagicMock

        from kiro_crew import sel as sel_mod

        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="launch-reminder", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        started_at = _ONE_SHOT_SLOT + 5
        finished_at = started_at + 30
        job.last_status = "error"
        job.last_error = "payload failed"
        job.last_run_ts = finished_at
        job.enabled, job.auto_paused = False, True
        seed._save()
        assert seed._history.append_sync(
            CronRunRecord(
                run_id="failedrun",
                job_id=job.id,
                started_at=started_at,
                finished_at=finished_at,
                status="failure",
                error="payload failed",
            )
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_026, started_at, run="failedrun")
        stub = MagicMock()
        monkeypatch.setattr(sel_mod, "sel", lambda: stub)
        resumer = CronService(base_dir=tmp_path)
        assert await resumer.enable_job_async(job.id, True) is True
        stub.reset_mock()
        notices: list[tuple[str, str]] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append((j.id, detail))

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        monkeypatch.setattr(svc, "_arm_timer", lambda: None)
        await svc.start()
        try:
            resumed = svc.get_job(job.id)
            assert resumed is not None
            assert resumed.enabled is True and resumed.auto_paused is False
            assert resumed.last_run_ts == finished_at
            rows, total = await svc._history.get_job_history(job.id)
            assert total == 1 and rows[0]["run_id"] == "failedrun"
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await svc.stop()
        assert notices == []
        pause_outcomes = [
            c.kwargs.get("outcome")
            for c in stub.log_tool_invocation.call_args_list
            if c.kwargs.get("tool_kind") == "cron_auto_pause"
        ]
        assert pause_outcomes == []

    async def test_an_unreadable_history_still_parks_a_cut_one_shot(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed history read keeps the conservative pause and marker."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="launch-reminder", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_027, _ONE_SHOT_SLOT + 5, run="cutrun")
        states_at_read: list[tuple[bool, bool]] = []
        notices: list[tuple[str, str]] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append((j.id, detail))

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)

        def unreadable(_history: CronHistoryStore, _job_id: str, _run_id: str) -> bool:
            current = svc.get_job(job.id)
            if current is not None:
                states_at_read.append((current.enabled, current.auto_paused))
            raise OSError(errno.EIO, "history unreadable")

        monkeypatch.setattr(CronHistoryStore, "has_run_sync", unreadable)
        await svc.start()
        try:
            assert states_at_read == [(True, False)]
            parked = svc.get_job(job.id)
            assert parked is not None
            assert parked.enabled is False and parked.auto_paused is True
            assert [m.run_token for m in cron_inflight.read_markers(tmp_path)] == ["cutrun"]
            assert (await svc._history.get_job_history(job.id))[1] == 0
        finally:
            await svc.stop()
        assert notices == []

    async def test_a_store_held_through_start_parks_the_cut_one_shot_on_the_first_tick(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Another process holds the store through ``create()`` and ``start()``, so
        the breaker keeps the marker. The first tick that reads the store parks the
        one-shot before its due scan, instead of running it again."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="release-step", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_041, _ONE_SHOT_SLOT + 5, run="heldrun")
        ran: list[str] = []
        svc, held = await _held_through_start(tmp_path, tmp_path / "no-dumps", monkeypatch, ran)
        try:
            assert [m.run_token for m in cron_inflight.abandoned_markers(tmp_path)] == ["heldrun"]
            held.clear()
            await svc._on_timer()
            runs = [c.task for c in svc._claims.values() if c.task is not None]
            await finished(asyncio.gather(*runs), what="the runs the tick started")
            assert ran == []
            parked = svc.get_job(job.id)
            assert parked is not None
            assert parked.enabled is False and parked.auto_paused is True
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await svc.stop()

    @pytest.mark.parametrize(
        ("seam", "fault"),
        [
            ("_file_cut_run", CronStoreBusy("held by a concurrent writer")),
            ("_file_cut_run", PermissionError(errno.EACCES, "sharing violation")),
            ("_file_cut_run", RuntimeError("boom")),
            ("_save", OSError(errno.ENOSPC, "disk full")),
        ],
        ids=["lock timeout", "lock open denied", "unexpected error", "park not written"],
    )
    async def test_a_failed_retry_at_the_first_tick_keeps_the_cut_one_shot_out(
        self,
        tmp_path: Path,
        dead_pids: set[int],
        monkeypatch: pytest.MonkeyPatch,
        seam: str,
        fault: Exception,
    ) -> None:
        """The store is held through start, and the first readable tick's breaker
        retry fails to file the cut run: a lock timeout, a denied lock-file open, any
        other error, or a park the store did not write. That tick runs nothing, keeps
        the marker and polls at the normal interval; the next tick parks the one-shot."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="release-step", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_042, _ONE_SHOT_SLOT + 5, run="busyrun")
        ran: list[str] = []
        svc, held = await _held_through_start(tmp_path, tmp_path / "no-dumps", monkeypatch, ran)
        real = getattr(svc, seam)
        faulty = [True]

        def once_failing(*args: object, **kwargs: object) -> object:
            if faulty:
                faulty.pop()
                raise fault
            return real(*args, **kwargs)

        monkeypatch.setattr(svc, seam, once_failing)
        try:
            held.clear()
            await svc._on_timer()
            runs = [c.task for c in svc._claims.values() if c.task is not None]
            await finished(asyncio.gather(*runs), what="the runs the first tick started")
            assert ran == []
            assert [m.run_token for m in cron_inflight.abandoned_markers(tmp_path)] == ["busyrun"]
            assert svc._effective_delay() == _TIMER_POLL_SECS
            await svc._on_timer()
            runs = [c.task for c in svc._claims.values() if c.task is not None]
            await finished(asyncio.gather(*runs), what="the runs the second tick started")
            assert ran == []
            parked = svc.get_job(job.id)
            assert parked is not None
            assert parked.enabled is False and parked.auto_paused is True
            assert cron_inflight.abandoned_markers(tmp_path) == []
            on_disk = CronService(base_dir=tmp_path).get_job(job.id)
            assert on_disk is not None and on_disk.enabled is False and on_disk.auto_paused is True
        finally:
            await svc.stop()

    async def test_a_store_moved_aside_after_start_keeps_the_cut_ones_marker(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The store is held through start, then moved aside before the first tick.
        That tick keeps the marker; once the store is back, the next tick parks the
        one-shot instead of running it."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="release-step", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_043, _ONE_SHOT_SLOT + 5, run="asiderun")
        store = seed._path
        aside = store.with_name(store.name + ".aside")
        ran: list[str] = []
        svc, held = await _held_through_start(tmp_path, tmp_path / "no-dumps", monkeypatch, ran)
        try:
            held.clear()
            store.rename(aside)  # rename-ok: the operator moves the store aside
            await svc._on_timer()
            assert ran == []
            assert [m.run_token for m in cron_inflight.abandoned_markers(tmp_path)] == ["asiderun"]
            aside.rename(store)  # rename-ok: the operator puts the store back
            await svc._on_timer()
            runs = [c.task for c in svc._claims.values() if c.task is not None]
            await finished(asyncio.gather(*runs), what="the runs the tick started")
            assert ran == []
            parked = svc.get_job(job.id)
            assert parked is not None
            assert parked.enabled is False and parked.auto_paused is True
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await svc.stop()

    @pytest.mark.parametrize("fault", ["lock timeout", "disk full"])
    async def test_an_unsettled_pause_keeps_a_blamed_foreign_domain_one_shot_out(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch, fault: str
    ) -> None:
        """The dump blames a run whose gateway died in another PID namespace, so its
        owner cannot be probed here. The first readable tick's pause cannot take the
        store lock, or cannot write the pause (disk full): that tick dispatches
        nothing, keeps the marker and polls, and the next one pauses the job."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="release-step", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        old_domain = "crew-7f3a/pid:[4026532001]"
        dump = write_dump(tmp_path / "dumps", 1, CRON_STACK, mtime=time.time(), domain=old_domain)
        _abandoned_marker(
            tmp_path, job.id, job.name, 1, _ONE_SHOT_SLOT + 5, run="podrun", domain=old_domain
        )
        ran: list[str] = []
        svc, held = await _held_through_start(tmp_path, tmp_path / "dumps", monkeypatch, ran)
        pause, save = svc._pause_for_loop_stall, svc._save
        faulty = [True]

        def pause_once_busy(attribution: StallAttribution) -> tuple[bool, str | None]:
            if faulty:
                faulty.pop()
                raise CronStoreBusy("held by a concurrent writer")
            return pause(attribution)

        def save_once_full(jobs: list[CronJob] | None = None) -> None:
            if faulty:
                faulty.pop()
                raise OSError(errno.ENOSPC, "disk full")
            save(jobs)

        if fault == "lock timeout":
            monkeypatch.setattr(svc, "_pause_for_loop_stall", pause_once_busy)
        else:
            monkeypatch.setattr(svc, "_save", save_once_full)
        try:
            held.clear()
            await svc._on_timer()
            runs = [c.task for c in svc._claims.values() if c.task is not None]
            await finished(asyncio.gather(*runs), what="the runs the first tick started")
            assert ran == []
            assert faulty == [], "the first tick did not retry the pause"
            assert [j.enabled for j in svc._jobs if j.id == job.id] == [True]
            assert [m.run_token for m in cron_inflight.read_markers(tmp_path)] == ["podrun"]
            assert svc._breaker_deferred is True
            assert svc._effective_delay() == _TIMER_POLL_SECS
            await svc._on_timer()
            runs = [c.task for c in svc._claims.values() if c.task is not None]
            await finished(asyncio.gather(*runs), what="the runs the second tick started")
            assert ran == []
            parked = svc.get_job(job.id)
            assert parked is not None
            assert parked.enabled is False and parked.auto_paused is True
            assert dump.name in (parked.last_error or "")
        finally:
            await svc.stop()

    async def test_a_one_shot_cut_in_its_jitter_wait_stays_due(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """A run cut in its jitter wait ran nothing, so the one-shot is kept enabled
        and due, as a graceful stop at that point keeps it (``run_never_started``)."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="launch-reminder", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(
            tmp_path, job.id, job.name, 4_100_019, _ONE_SHOT_SLOT, run="waitrun", phase="jitter"
        )
        svc = await _started_service(tmp_path, tmp_path / "no-dumps")
        try:
            # Read before any await: start() arms the timer last, so it has not fired.
            assert svc._history.has_run_sync(job.id, "waitrun"), "the cut run was not filed"
            assert cron_inflight.abandoned_markers(tmp_path) == []
            kept = CronService(base_dir=tmp_path).get_job(job.id)
            assert kept is not None and kept.enabled
            assert cron_module.is_due(kept, _ONE_SHOT_SLOT + 600)
        finally:
            await svc.stop()

    async def test_a_parked_one_shot_retries_an_unwritable_history(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """A failed row write cannot strand the pause, row, or notice."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="launch-reminder", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_020, _ONE_SHOT_SLOT + 5, run="cutrun")
        notices: list[tuple[str, str]] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append((j.id, detail))

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        with pytest.MonkeyPatch.context() as history_patch:
            history_patch.setattr(CronHistoryStore, "append_sync", lambda self, record: False)
            await svc.start()
            try:
                parked = CronService(base_dir=tmp_path).get_job(job.id)
                assert parked is not None
                assert parked.enabled is False and parked.auto_paused is True
                assert [m.run_token for m in cron_inflight.read_markers(tmp_path)] == ["cutrun"]
                assert (await svc._history.get_job_history(job.id))[1] == 0
            finally:
                await svc.stop()
        assert notices == []

        again = await CronService.create(base_dir=tmp_path)
        again._dumps_dir = tmp_path / "no-dumps"
        again.set_interrupt_alert(notice)
        await again.start()
        try:
            rows, total = await again._history.get_job_history(job.id)
            assert total == 1 and rows[0]["run_id"] == "cutrun"
            note = rows[0]["error"]
            assert "paused" in note.lower()
            assert f"kirocrew cron resume {job.id}" in note
            assert cron_inflight.abandoned_markers(tmp_path) == []
            parked = CronService(base_dir=tmp_path).get_job(job.id)
            assert parked is not None
            assert parked.enabled is False and parked.auto_paused is True
        finally:
            await again.stop()
        assert notices == [(job.id, note)]

    async def test_a_one_shot_park_save_failure_is_retried_on_the_first_tick(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """A failed park save leaves the job as the store holds it and keeps the
        marker; the first tick runs nothing and parks it, and the next boot keeps it."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="launch-reminder", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_021, _ONE_SHOT_SLOT + 5, run="cutrun")
        ran: list[str] = []

        async def on_job(j: CronJob) -> str | None:
            ran.append(j.id)
            return None

        svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
        svc._dumps_dir = tmp_path / "no-dumps"
        original_save = CronService._save
        failed = False

        def fail_once(service: CronService, jobs: list[CronJob] | None = None) -> None:
            nonlocal failed
            if service is svc and not failed:
                failed = True
                raise OSError(errno.ENOSPC, "disk full")
            original_save(service, jobs)

        with pytest.MonkeyPatch.context() as store_patch:
            store_patch.setattr(CronService, "_save", fail_once)
            await svc.start()
            try:
                cached = svc.get_job(job.id)
                assert cached is not None
                assert cached.enabled is True and cached.auto_paused is False
                on_disk = CronService(base_dir=tmp_path).get_job(job.id)
                assert on_disk is not None
                assert on_disk.enabled is True and on_disk.auto_paused is False
                assert [m.run_token for m in cron_inflight.read_markers(tmp_path)] == ["cutrun"]
                # The first due scan retries the park before it can run the job.
                await svc._on_timer()
                runs = [c.task for c in svc._claims.values() if c.task is not None]
                await finished(asyncio.gather(*runs), what="the runs the first tick started")
                assert ran == []
                parked = CronService(base_dir=tmp_path).get_job(job.id)
                assert parked is not None
                assert parked.enabled is False and parked.auto_paused is True
                assert cron_inflight.abandoned_markers(tmp_path) == []
            finally:
                await svc.stop()
        assert failed is True

        again = await CronService.create(base_dir=tmp_path, on_job=on_job)
        again._dumps_dir = tmp_path / "no-dumps"
        await again.start()
        try:
            await again._on_timer()
            assert ran == []
            parked = CronService(base_dir=tmp_path).get_job(job.id)
            assert parked is not None
            assert parked.enabled is False and parked.auto_paused is True
            rows, total = await again._history.get_job_history(job.id)
            assert total == 1 and rows[0]["run_id"] == "cutrun"
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await again.stop()

    async def test_a_queued_one_shot_is_parked_and_the_notice_names_resume(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """A running marker can still name a script queued before payload start."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="queued-script",
            message="",
            at_ts=_ONE_SHOT_SLOT,
            delete_after_run=True,
            script="queued.py:run",
        )
        _abandoned_marker(
            tmp_path,
            job.id,
            job.name,
            4_100_022,
            _ONE_SHOT_SLOT + 5,
            run="queuedrun",
            phase="running",
        )
        ran: list[str] = []
        notices: list[tuple[str, str]] = []

        async def on_job(j: CronJob) -> str | None:
            ran.append(j.id)
            return None

        async def notice(j: CronJob, detail: str) -> None:
            notices.append((j.id, detail))

        svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        await svc.start()
        try:
            await svc._on_timer()
            assert ran == []
            parked = CronService(base_dir=tmp_path).get_job(job.id)
            assert parked is not None
            assert parked.enabled is False and parked.auto_paused is True
            rows, total = await svc._history.get_job_history(job.id)
            assert total == 1 and rows[0]["run_id"] == "queuedrun"
            note = rows[0]["error"]
            assert "paused" in note.lower()
            assert f"kirocrew cron resume {job.id}" in note
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await svc.stop()
        assert notices == [(job.id, note)]

    async def test_a_kept_marker_leaves_a_resume_of_its_parked_one_shot_standing(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The boot that files a parked run's kept marker does not park it again."""
        from unittest.mock import MagicMock

        from kiro_crew import sel as sel_mod

        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="launch-reminder", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_023, _ONE_SHOT_SLOT + 5, run="cutrun")
        stub = MagicMock()
        monkeypatch.setattr(sel_mod, "sel", lambda: stub)
        notices: list[tuple[str, str]] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append((j.id, detail))

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        with pytest.MonkeyPatch.context() as history_patch:
            history_patch.setattr(CronHistoryStore, "append_sync", lambda self, record: False)
            await svc.start()
            await svc.stop()
        parked = CronService(base_dir=tmp_path).get_job(job.id)
        assert parked is not None and parked.auto_paused is True
        assert [m.run_token for m in cron_inflight.read_markers(tmp_path)] == ["cutrun"]
        assert CronService(base_dir=tmp_path).enable_job(job.id, True) is True

        again = await CronService.create(base_dir=tmp_path)
        again._dumps_dir = tmp_path / "no-dumps"
        again.set_interrupt_alert(notice)
        await again.start()
        try:
            # Read before any await: the resumed one-shot is due, and start() arms
            # the timer last, so it has not fired.
            resumed = CronService(base_dir=tmp_path).get_job(job.id)
            assert resumed is not None
            assert resumed.enabled is True and resumed.auto_paused is False
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await again.stop()
        rows, total = await again._history.get_job_history(job.id)
        assert total == 1 and rows[0]["run_id"] == "cutrun"
        assert notices == [(job.id, rows[0]["error"])]
        pause_outcomes = [
            c.kwargs.get("outcome")
            for c in stub.log_tool_invocation.call_args_list
            if c.kwargs.get("tool_kind") == "cron_auto_pause"
        ]
        assert pause_outcomes == ["auto_paused_cut_run", "auto_pause_cleared"]

    async def test_a_later_cut_of_a_resumed_one_shot_is_parked_again(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The park is per run: a run cut after the resume is parked and audited again,
        though the store still holds the first park's status and error."""
        from unittest.mock import MagicMock

        from kiro_crew import sel as sel_mod

        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(
            name="launch-reminder", message="hi", at_ts=_ONE_SHOT_SLOT, delete_after_run=True
        )
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_024, _ONE_SHOT_SLOT + 5, run="cutrun")
        stub = MagicMock()
        monkeypatch.setattr(sel_mod, "sel", lambda: stub)
        svc = await _started_service(tmp_path, tmp_path / "no-dumps")
        await svc.stop()
        assert CronService(base_dir=tmp_path).enable_job(job.id, True) is True
        resumed = CronService(base_dir=tmp_path).get_job(job.id)
        assert resumed is not None
        assert (resumed.enabled, resumed.last_status) == (True, "error")
        assert f"kirocrew cron resume {job.id}" in (resumed.last_error or "")
        # The resumed one-shot runs and a hard exit cuts it too, which leaves only
        # that run's marker: its own token and a later start.
        second_start = _ONE_SHOT_SLOT + 900
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_025, second_start, run="secondrun")

        again = await _started_service(tmp_path, tmp_path / "no-dumps")
        try:
            parked = CronService(base_dir=tmp_path).get_job(job.id)
            assert parked is not None
            assert parked.enabled is False and parked.auto_paused is True
            assert parked.last_run_ts == second_start
            rows, total = await again._history.get_job_history(job.id)
            assert total == 2
            assert sorted(r["run_id"] for r in rows) == ["cutrun", "secondrun"]
            assert cron_inflight.abandoned_markers(tmp_path) == []
        finally:
            await again.stop()
        pause_outcomes = [
            c.kwargs.get("outcome")
            for c in stub.log_tool_invocation.call_args_list
            if c.kwargs.get("tool_kind") == "cron_auto_pause"
        ]
        assert pause_outcomes == [
            "auto_paused_cut_run",
            "auto_pause_cleared",
            "auto_paused_cut_run",
        ]

    async def test_a_run_cancel_already_filed_is_not_filed_again(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """``cancel()`` and the reaper file a run under its marker token before
        its task clears the marker, so a process that ends in between leaves a
        marker for a run that already has its row. The row, not a timestamp,
        says so: the job's ``last_run_ts`` is still the claim's, before the
        marker's start."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="cancelled", message="m", every_secs=3600)
        started_at = time.time() - 600
        job.last_run_ts = started_at - 5
        seed._save()
        filed = CronRunRecord(
            run_id="cancelledrun",
            job_id=job.id,
            started_at=started_at - 5,
            finished_at=started_at + 30,
            status="cancelled",
        )
        assert seed._history.append_sync(filed)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_013, started_at, run="cancelledrun")
        notices: list[str] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append(j.id)

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        await svc.start()
        try:
            rows, total = await svc._history.get_job_history(job.id)
            assert total == 1 and rows[0]["run_id"] == "cancelledrun"
            assert cron_inflight.read_markers(tmp_path) == []
        finally:
            await svc.stop()
        assert notices == []

    async def test_a_cut_run_is_filed_though_a_later_run_stamped_the_job(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """A marker kept by a failed row outlives the job's later runs, so the
        later ``last_run_ts`` says nothing about the cut run: it is filed under
        its own token, and the later run's stamp stays."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="later-run", message="m", every_secs=3600)
        started_at = time.time() - 600
        job.last_run_ts = started_at + 300
        seed._save()
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_014, started_at, run="cutrun")
        notices: list[str] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append(j.id)

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        await svc.start()
        try:
            rows, total = await svc._history.get_job_history(job.id)
            assert total == 1
            assert (rows[0]["run_id"], rows[0]["status"], rows[0]["started_at"]) == (
                "cutrun",
                "cancelled",
                started_at,
            )
            assert cron_inflight.read_markers(tmp_path) == []
            reloaded = CronService(base_dir=tmp_path).get_job(job.id)
            assert reloaded is not None and reloaded.last_run_ts == started_at + 300
        finally:
            await svc.stop()
        assert notices == [job.id]

    async def test_a_cut_run_whose_history_cannot_be_read_keeps_its_marker(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An unread history file is not one without the run's row: the marker
        stays for the next boot, and nothing is filed or sent."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="unreadable", message="m", every_secs=3600)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_015, time.time() - 600, run="unreadrun")
        monkeypatch.setattr(
            CronHistoryStore,
            "_get_run_detail_sync",
            lambda self, job_id, run_id: (_ for _ in ()).throw(OSError(errno.EIO, "io")),
        )
        notices: list[str] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append(j.id)

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        await svc.start()
        try:
            assert (await svc._history.get_job_history(job.id))[1] == 0
        finally:
            await svc.stop()
        assert [m.run_token for m in cron_inflight.read_markers(tmp_path)] == ["unreadrun"]
        assert notices == []

    @pytest.mark.parametrize("cause", ["disk-full", "history-denied", "store-quarantined"])
    async def test_a_cut_run_whose_row_is_not_written_keeps_its_marker(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch, cause: str
    ) -> None:
        """The marker is the only evidence of the cut run, so it stays for the
        next boot until a row has been written, and no notice goes out first:
        also when a denial turned history off, or the store was moved aside."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="full-disk", message="m", every_secs=3600)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_012, time.time() - 600)
        if cause == "disk-full":
            monkeypatch.setattr(
                CronHistoryStore,
                "_append_sync",
                lambda self, record: (_ for _ in ()).throw(OSError(errno.ENOSPC, "disk full")),
            )
        elif cause == "history-denied":
            # ``start()``'s ``rotate_all()`` degrades the store before the breaker runs.
            monkeypatch.setattr(
                CronHistoryStore,
                "_rotate_all_sync",
                lambda self, live_job_ids=None: (_ for _ in ()).throw(
                    PermissionError(errno.EACCES, "denied")
                ),
            )
        else:
            seed._path.write_bytes(b"{")
        notices: list[str] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append(j.id)

        quarantine = cause == "store-quarantined"
        svc = await CronService.create(base_dir=tmp_path, quarantine_unreadable=quarantine)
        svc._dumps_dir = tmp_path / "no-dumps"
        svc.set_interrupt_alert(notice)
        await svc.start()
        await svc.stop()
        assert (svc.quarantined_store is not None) is quarantine
        assert svc._history.enabled is (cause != "history-denied")
        assert [m.job_id for m in cron_inflight.read_markers(tmp_path)] == [job.id]
        assert notices == []

    @pytest.mark.parametrize("settled", [True, False], ids=["claimed-dump", "fresh-dump"])
    async def test_a_run_cut_after_an_older_dump_is_filed(
        self, tmp_path: Path, dead_pids: set[int], settled: bool
    ) -> None:
        """A dump stays on disk long after its stall, so a later hard exit that
        left no dump of its own still finds one; the run that exit cut is filed."""
        seed = CronService(base_dir=tmp_path)
        cut = seed.add_job(name="cut", message="m", every_secs=3600)
        now = time.time()
        dump = write_dump(tmp_path / "dumps", 4_100_016, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, cut.id, cut.name, 4_100_017, now - 10, run="laterexit")
        if settled:
            assert cron_inflight.write_claim(tmp_path, dump.name)
        else:
            stalled = seed.add_job(name="stalled", message="m", every_secs=3600)
            _abandoned_marker(tmp_path, stalled.id, stalled.name, 4_100_016, now - 60)
        notices: list[str] = []

        async def notice(j: CronJob, detail: str) -> None:
            notices.append(j.id)

        svc = await CronService.create(base_dir=tmp_path)
        svc._dumps_dir = tmp_path / "dumps"
        svc.set_interrupt_alert(notice)
        await svc.start()
        try:
            rows, total = await svc._history.get_job_history(cut.id)
            assert total == 1, "the run the later exit cut left no history row"
            assert (rows[0]["run_id"], rows[0]["status"], rows[0]["started_at"]) == (
                "laterexit",
                "cancelled",
                now - 10,
            )
            if not settled:
                j = svc.get_job(stalled.id)
                assert j is not None and j.auto_paused is True
                assert (await svc._history.get_job_history(stalled.id))[1] == 0
            assert cron_inflight.read_markers(tmp_path) == []
        finally:
            await svc.stop()
        assert notices == [cut.id]

    async def test_an_unpersisted_pause_is_retried_on_the_next_boot(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """A store the breaker could not write leaves the job enabled and still
        due, so neither the claim nor the marker may be consumed -- otherwise the
        boot that CAN write the store skips the job and re-runs the crash."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="unwritable", message="m", every_secs=3600)
        now = time.time()
        write_dump(tmp_path / "dumps", 4_100_010, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_010, now - 60)

        def refuse(self: CronService) -> None:
            raise CronStoreUnreadable("store held by another writer")

        # A scoped patch, not ``monkeypatch.setattr`` + ``monkeypatch.undo()``:
        # ``undo()`` reverts EVERY patch on the fixture, including ``dead_pids``'
        # fake of ``pid_exists`` -- after which the second boot below probed the
        # marker's synthetic pid against the real host (``os.kill(4_100_010, 0)``)
        # and the verdict depended on that number being free on this machine.
        with pytest.MonkeyPatch.context() as store_patch:
            store_patch.setattr(CronService, "_save", refuse)
            svc = await _started_service(tmp_path, tmp_path / "dumps")
            await svc.stop()
        assert cron_inflight.read_claim(tmp_path) == ""
        assert [m.job_id for m in cron_inflight.read_markers(tmp_path)] == [job.id]
        # A repaired boot reaches the same verdict and pauses.
        again = await _started_service(tmp_path, tmp_path / "dumps")
        try:
            j = again.get_job(job.id)
            assert j is not None and j.auto_paused is True and j.enabled is False
        finally:
            await again.stop()

    async def test_a_breaker_failure_does_not_stop_the_scheduler(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The breaker is a safety net that runs before the timer arms, so a
        fault in it must cost the net and not the scheduler."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="fine", message="m", every_secs=3600)
        monkeypatch.setattr(
            CronService,
            "_loop_stall_breaker_verdict",
            lambda self: (_ for _ in ()).throw(RuntimeError("breaker exploded")),
        )
        svc = await _started_service(tmp_path, tmp_path / "dumps")
        try:
            assert svc._running is True
            j = svc.get_job(job.id)
            assert j is not None and j.enabled is True
        finally:
            await svc.stop()

    async def test_no_dump_is_a_no_op(self, tmp_path: Path, dead_pids: set[int]) -> None:
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="fine", message="m", every_secs=3600)
        svc = await _started_service(tmp_path, tmp_path / "no-dumps")
        try:
            j = svc.get_job(job.id)
            assert j is not None and j.enabled is True
        finally:
            await svc.stop()

    async def test_breaker_audits_the_pause(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import MagicMock

        from kiro_crew import sel as sel_mod

        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="audited", message="m", every_secs=3600)
        now = time.time()
        write_dump(tmp_path / "dumps", 4_100_005, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_005, now - 60)
        stub = MagicMock()
        monkeypatch.setattr(sel_mod, "sel", lambda: stub)
        svc = await _started_service(tmp_path, tmp_path / "dumps")
        await svc.stop()
        outcomes = [
            c.kwargs.get("outcome")
            for c in stub.log_tool_invocation.call_args_list
            if c.kwargs.get("tool_kind") == "cron_auto_pause"
        ]
        assert outcomes == ["auto_paused_loop_stall"]

    async def test_a_lost_claim_cannot_re_pause_a_resumed_job(
        self, tmp_path: Path, dead_pids: set[int]
    ) -> None:
        """The pause persisted but the claim file did not: the markers must stay
        (nothing else says the dump was handled), and once the operator resumes
        the job the next boot must NOT pause it again -- the store's own
        ``last_error`` names the dump and settles it."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="claimless", message="m", every_secs=3600)
        now = time.time()
        dump = write_dump(tmp_path / "dumps", 4_100_007, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_007, now - 60)
        # Scoped for the same reason as the unwritable-store test: an ``undo()``
        # here would also drop ``dead_pids``' fake of ``pid_exists`` for the
        # second boot below.
        with pytest.MonkeyPatch.context() as claim_patch:
            claim_patch.setattr(cron_inflight, "write_claim", lambda base, name: False)
            svc = await _started_service(tmp_path, tmp_path / "dumps")
            await svc.stop()
        j = svc.get_job(job.id)
        assert j is not None and j.auto_paused is True and dump.name in (j.last_error or "")
        # No claim, so the evidence is retained for the next boot.
        assert [m.job_id for m in cron_inflight.read_markers(tmp_path)] == [job.id]
        assert cron_inflight.read_claim(tmp_path) == ""

        assert CronService(base_dir=tmp_path).enable_job(job.id, True) is True
        again = await _started_service(tmp_path, tmp_path / "dumps")
        try:
            j2 = again.get_job(job.id)
            assert j2 is not None and j2.enabled is True and j2.auto_paused is False
            # This boot could claim, so the dump is settled and the markers go.
            assert cron_inflight.read_claim(tmp_path) == dump.name
            assert cron_inflight.read_markers(tmp_path) == []
        finally:
            await again.stop()

    async def test_an_unrecorded_attribution_is_not_claimed(
        self, tmp_path: Path, dead_pids: set[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The record could not be written: no claim may land either. A claim
        without a record would make the next boot treat the dump as settled
        while the markers -- the only remaining copy of the evidence -- are
        swept; both must stay for the boot that can record."""
        seed = CronService(base_dir=tmp_path)
        job = seed.add_job(name="unrecorded", message="m", every_secs=3600)
        now = time.time()
        dump = write_dump(tmp_path / "dumps", 4_100_009, CRON_STACK, mtime=now - 30)
        _abandoned_marker(tmp_path, job.id, job.name, 4_100_009, now - 60)
        monkeypatch.setattr(cron_inflight, "record_attribution", lambda *a, **k: False)
        svc = await _started_service(tmp_path, tmp_path / "dumps")
        await svc.stop()
        j = svc.get_job(job.id)
        assert j is not None and j.auto_paused is True and dump.name in (j.last_error or "")
        assert cron_inflight.read_claim(tmp_path) == ""
        assert [m.job_id for m in cron_inflight.read_markers(tmp_path)] == [job.id]


async def _record(sink: list[str], job: CronJob) -> str | None:
    sink.append(job.id)
    return None


class TestRunMarker:
    async def test_marker_exists_during_the_run_and_is_gone_after(self, tmp_path: Path) -> None:
        seen: list[list[cron_inflight.RunningMarker]] = []

        async def on_job(job: CronJob) -> str | None:
            seen.append(cron_inflight.read_markers(tmp_path))
            return None

        svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
        job = svc.add_job(name="probe", message="m", every_secs=3600, strict_schedule=True)
        svc._running = True
        await svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled"))
        assert len(seen) == 1
        (marker,) = seen[0]
        assert marker.job_id == job.id and marker.name == "probe" and marker.pid == os.getpid()
        assert cron_inflight.read_markers(tmp_path) == []

    async def test_a_manual_run_writes_its_trigger_on_its_marker(self, tmp_path: Path) -> None:
        seen: list[list[cron_inflight.RunningMarker]] = []

        async def on_job(job: CronJob) -> str | None:
            seen.append(cron_inflight.read_markers(tmp_path))
            return None

        svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
        job = svc.add_job(name="probe", message="m", every_secs=3600, strict_schedule=True)
        svc._running = True
        await svc._run_job_isolated(job, svc._claim_run(job.id, "manual"))
        assert [[m.trigger for m in markers] for markers in seen] == [["manual"]]

    async def test_a_malformed_trigger_reads_as_scheduled(self, tmp_path: Path) -> None:
        for bad in (7, "", "Manual", "x" * 33, "a b", "\u00e9"):
            _abandoned_marker(tmp_path, "j1", "n", 4_100_023, 1.0, run="r1", trigger=bad)  # type: ignore[arg-type]
            (marker,) = cron_inflight.read_markers(tmp_path)
            assert marker.trigger == "scheduled", bad

    async def test_a_run_in_its_jitter_wait_is_on_disk_before_the_wait(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A hard exit in the jitter wait runs no ``finally``, so the claimed run
        is on disk before the wait begins, under its claim time, as a run that
        has not started; it reads as running only once it executes."""
        on_disk: list[list[dict[str, object]]] = []
        executing: list[list[cron_inflight.RunningMarker]] = []

        async def wait_out(_seconds: float) -> None:
            on_disk.append(
                [
                    json.loads(p.read_text(encoding="utf-8"))
                    for p in cron_inflight.running_dir(tmp_path).glob("*.json")
                ]
            )
            executing.append(cron_inflight.read_markers(tmp_path))

        async def on_job(job: CronJob) -> str | None:
            executing.append(cron_inflight.read_markers(tmp_path))
            return None

        monkeypatch.setattr(cron_module, "_sleep_out_jitter", wait_out)
        svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
        job = svc.add_job(name="daily", message="m", cron_expr="0 9 * * *", timezone="UTC")
        monkeypatch.setattr(svc, "_compute_jitter", lambda _job: 30.0)
        svc._running = True
        claim = svc._claim_run(job.id, "scheduled")
        await svc._run_job_isolated(job, claim)
        assert [len(markers) for markers in on_disk] == [1], "no marker before the jitter wait"
        ((waiting,),) = on_disk
        assert (waiting["job_id"], waiting["phase"], waiting["started_at"]) == (
            job.id,
            "jitter",
            claim.claimed_at,
        )
        in_wait, in_run = executing
        assert in_wait == []
        assert [(m.job_id, m.phase) for m in in_run] == [(job.id, "running")]
        assert list(cron_inflight.running_dir(tmp_path).glob("*.json")) == []

    async def test_marker_is_cleared_when_the_callback_raises(self, tmp_path: Path) -> None:
        async def on_job(job: CronJob) -> str | None:
            raise RuntimeError("boom")

        svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
        job = svc.add_job(name="raiser", message="m", every_secs=3600, strict_schedule=True)
        svc._running = True
        await svc._run_job_isolated(job, svc._claim_run(job.id, "scheduled"))
        assert cron_inflight.read_markers(tmp_path) == []
        assert svc.get_job(job.id).last_status == "error"  # type: ignore[union-attr]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/FIFO shapes")
class TestMarkerIoRefusesWhatItDidNotWrite:
    """The markers are evidence an automatic pause rests on, so this module reads
    only plain files it could have written and never follows a link out.

    The fence on ``cron-running`` is the control that keeps an agent out of the
    directory; these are the second half, for a leaf planted before the fence
    existed or by something outside the gate. Async only so the module's
    ``asyncio_mode`` applies uniformly.
    """

    async def test_a_symlinked_marker_is_not_followed(self, tmp_path: Path) -> None:
        secret = tmp_path / "elsewhere.json"
        secret.write_text(
            json.dumps({"job_id": "deadbeef", "name": "forged", "started_at": 1.0, "pid": 4242}),
            encoding="utf-8",
        )
        d = cron_inflight.running_dir(tmp_path)
        d.mkdir(parents=True, exist_ok=True)
        (d / "deadbeef.json").symlink_to(secret)
        assert cron_inflight.read_markers(tmp_path) == []

    async def test_a_fifo_marker_is_refused_rather_than_blocking(self, tmp_path: Path) -> None:
        # A `read_text` here blocks until a writer arrives -- on the worker the
        # cron service awaits inside start(), so it would hang the scheduler
        # instead of arming it. The test would time out rather than fail.
        d = cron_inflight.running_dir(tmp_path)
        d.mkdir(parents=True, exist_ok=True)
        os.mkfifo(d / "cafebabe.json")
        assert (
            await finished(
                asyncio.to_thread(cron_inflight.read_markers, tmp_path),
                "read_markers returning past a FIFO marker",
            )
            == []
        )

    async def test_a_symlinked_claim_is_not_followed(self, tmp_path: Path) -> None:
        elsewhere = tmp_path / "claimed.txt"
        elsewhere.write_text("loopstall-20260101T000000Z.txt\n", encoding="utf-8")
        d = cron_inflight.running_dir(tmp_path)
        d.mkdir(parents=True, exist_ok=True)
        cron_inflight.claim_path(tmp_path).symlink_to(elsewhere)
        assert cron_inflight.read_claim(tmp_path) == ""

    async def test_a_redirecting_parent_link_refuses_the_write(self, tmp_path: Path) -> None:
        # The write must not land the payload wherever the link points: a
        # pre-planted parent link is how a marker write becomes a keystone write.
        target = tmp_path / "attacker"
        target.mkdir()
        cron_inflight.running_dir(tmp_path).symlink_to(target, target_is_directory=True)
        cron_inflight.write_marker(tmp_path, "0badc0de", "victim", run="aaaa")
        cron_inflight.write_claim(tmp_path, "loopstall-20260101T000000Z.txt")
        assert list(target.iterdir()) == []

    async def test_an_oversized_marker_is_refused(self, tmp_path: Path) -> None:
        d = cron_inflight.running_dir(tmp_path)
        d.mkdir(parents=True, exist_ok=True)
        payload = {
            "job_id": "0f0f0f0f",
            "name": "x" * (cron_inflight._MARKER_MAX_BYTES + 64),
            "started_at": 1.0,
            "pid": 7,
        }
        (d / "0f0f0f0f.json").write_text(json.dumps(payload), encoding="utf-8")
        assert cron_inflight.read_markers(tmp_path) == []
