"""A Cancel of a delivered run before its launch: one mechanism for the drain and the delivery.

The Cancel keeps the run's reservation, waits for its owner's store write, then turns the
run's stored claim into its "cancelled before it started" row in one locked write. The
owner waits for that before it starts or drops the run. Each test names the path it pins
(C1-C19 in the PR's paths list, and the r21 review's Q1, Q3 and Q6).
"""

from __future__ import annotations

import asyncio
import shutil
import threading
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_cron_cancel import _make_app, _make_job, _make_state
from test_cron_delivery import _ADMITTED, _REFUSED, _START, _deliver, _rows, _service, _tick
from test_cron_delivery_breaker_hold import _dispatch, _edit, _next_start
from test_cron_delivery_lost_merge import _settled

import kiro_crew.cron as cron_mod
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.cron import CronCancelNotSaved, CronJob, CronService
from kiro_crew.cron_service import fields as fields_mod
from kiro_crew.cron_service.store import CronStoreBusy
from kiro_crew.testing.clock import ManualClock

_BEFORE_START = "before it started"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(start=_START)
    clock.install(monkeypatch, cron_mod)
    clock.install(monkeypatch, fields_mod)
    return clock


def _cancel_inside(
    svc: CronService, job_id: str, loop: asyncio.AbstractEventLoop
) -> asyncio.Task[bool]:
    """From the owner's write thread: start a Cancel, and return once it took the reservation."""

    async def begin() -> asyncio.Task[bool]:
        task = asyncio.ensure_future(svc.cancel(job_id))
        await asyncio.sleep(0)  # the Cancel takes the claim in its first step
        return task

    return asyncio.run_coroutine_threadsafe(begin(), loop).result(30)


async def _answer(task: asyncio.Task[bool]) -> object:
    """The Cancel's answer: True, False, or the CronCancelNotSaved it raised."""
    try:
        return await task
    except CronCancelNotSaved as exc:
        return exc


def _refused(answer: object) -> bool:
    return isinstance(answer, CronCancelNotSaved)


class _Held:
    """Hold the Cancel's own row write (``_cancel_claim_locked``) until the test lets it go."""

    def __init__(self, fate: str = "land") -> None:
        self.fate = fate
        # Set from the write's thread onto the loop: a wait parked on a pool thread could
        # hold the thread the write itself needs.
        self.loop = asyncio.get_running_loop()
        self.entered = asyncio.Event()
        self.go = threading.Event()
        self.real = CronService._cancel_claim_locked

    def __call__(self, svc: CronService, *args: object) -> object:
        self.loop.call_soon_threadsafe(self.entered.set)
        assert self.go.wait(30)
        if self.fate == "busy":
            raise CronStoreBusy("the store lock is busy")
        return self.real(svc, *args)  # type: ignore[arg-type]

    async def reached(self) -> None:
        await asyncio.wait_for(self.entered.wait(), 30)

    def patched(self):  # type: ignore[no-untyped-def]
        held = self

        def write(svc: CronService, *args: object) -> object:
            return held(svc, *args)

        return patch.object(CronService, "_cancel_claim_locked", write)


async def _queued(svc: CronService, occurrence: float = _START) -> CronJob:
    job = await svc.add_job_async("tick", "m", every_secs=300)
    assert (await _deliver(svc, job.id, occurrence, admission=_REFUSED)).result == "queued"
    return job


def _take_with_cancel(svc: CronService, job_id: str, tasks: list[asyncio.Task[bool]], take: str):  # type: ignore[no-untyped-def]
    """Patch the drain's take: a Cancel inside it, and the take lands or is refused."""
    loop = asyncio.get_running_loop()
    real = CronService._take_queued_locked

    def taken(self: CronService, *args: object) -> object:
        tasks.append(_cancel_inside(self, job_id, loop))
        if take == "busy":
            raise CronStoreBusy("the store lock is busy")
        if take == "withheld":
            return None, "withheld"
        return real(self, *args)  # type: ignore[arg-type]

    return patch.object(CronService, "_take_queued_locked", taken)


def _record_with_cancel(svc: CronService, job_id: str, tasks: list[asyncio.Task[bool]], write: str):  # type: ignore[no-untyped-def]
    """Patch the delivery's own write: a Cancel inside it, and the write lands or is refused."""
    loop = asyncio.get_running_loop()
    real = CronService._record_delivery_locked

    def recorded(self: CronService, *args: object) -> object:
        tasks.append(_cancel_inside(self, job_id, loop))
        if write == "busy":
            raise CronStoreBusy("the store lock is busy")
        return real(self, *args)  # type: ignore[arg-type]

    return patch.object(CronService, "_record_delivery_locked", recorded)


async def _before_start_rows(svc: CronService, job_id: str) -> int:
    return sum(_BEFORE_START in str(r.get("summary")) for r in await _rows(svc, job_id))


# ── The drain (C1-C6) ──


@pytest.mark.parametrize("take", ["lands", "busy"])
@pytest.mark.asyncio
async def test_a_cancel_inside_the_drains_take_files_its_row_and_nothing_runs(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, take: str
) -> None:
    # C1 and C2: the row replaces whichever claim the take left, launched or queued.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    try:
        job = await _queued(svc)
        launched: list[object] = []
        with (
            _take_with_cancel(svc, job.id, tasks, take),
            patch.object(CronService, "_launch_delivered", lambda _s, *a: launched.append(a)),
        ):
            await _tick(svc)
        assert [await _answer(t) for t in tasks] == [True]
        assert launched == [], "the drain launched a run its Cancel filed"
        assert job.id not in svc._delivery_queue and job.id not in svc._claims
        await _settled(svc, clock)
        assert runs == [], "a delivery its Cancel reported cancelled ran"
        assert await _before_start_rows(svc, job.id) == 1
        assert svc.get_job(job.id).delivery_claims == []
    finally:
        await svc.stop()


@pytest.mark.parametrize("take", ["lands", "busy"])
@pytest.mark.asyncio
async def test_a_refused_cancel_inside_the_drains_take_leaves_the_run_to_start_once(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, take: str
) -> None:
    # C3 and C4: not cancelled, so it starts now (the take landed) or on the next tick.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    try:
        job = await _queued(svc)
        with (
            _take_with_cancel(svc, job.id, tasks, take),
            patch.object(CronService, "_cancel_claim_locked", side_effect=CronStoreBusy("busy")),
        ):
            await _tick(svc)
        (answer,) = [await _answer(t) for t in tasks]
        assert _refused(answer), "a Cancel whose row did not land answered"
        if take == "lands":
            assert runs == [job.id], "the drain did not start the run its Cancel left"
        else:
            assert job.id in svc._delivery_queue and runs == []
        await _settled(svc, clock)
        assert runs == [job.id]
        assert await _before_start_rows(svc, job.id) == 0
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_cancel_of_a_drain_whose_claim_is_gone_answers_not_running(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # C5: another writer dropped the claim (a newer delivery's write, a removal).
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    loop = asyncio.get_running_loop()
    real = CronService._take_queued_locked
    try:
        job = await _queued(svc)

        def no_claims(stored: CronJob) -> None:
            stored.delivery_claims = []

        def taken(self: CronService, *args: object) -> object:
            tasks.append(_cancel_inside(self, job.id, loop))
            _edit(tmp_path, job.id, no_claims)
            return real(self, *args)  # type: ignore[arg-type]

        with patch.object(CronService, "_take_queued_locked", taken):
            await _tick(svc)
        assert [await _answer(t) for t in tasks] == [False]
        await _settled(svc, clock)
        assert runs == [] and await _before_start_rows(svc, job.id) == 0
        assert job.id not in svc._claims
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_cancel_of_a_withheld_drain_files_the_queued_claim(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # C6: the breaker held the take, so the queued claim is still stored for the Cancel.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    try:
        job = await _queued(svc)
        with _take_with_cancel(svc, job.id, tasks, "withheld"):
            await _tick(svc)
        assert [await _answer(t) for t in tasks] == [True]
        assert job.id not in svc._delivery_queue
        await _settled(svc, clock)
        assert runs == [] and await _before_start_rows(svc, job.id) == 1
    finally:
        await svc.stop()


# ── The delivery's own write (C7-C10, Q1) ──


@pytest.mark.asyncio
async def test_a_cancel_inside_an_accepting_delivery_write_files_its_row(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # C7
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        with _record_with_cancel(svc, job.id, tasks, "lands"):
            answer = await _deliver(svc, job.id, _START)
        assert (answer.result, answer.reason) == ("skipped", "cancelled")
        assert [await _answer(t) for t in tasks] == [True]
        await _settled(svc, clock)
        assert runs == [] and await _before_start_rows(svc, job.id) == 1
        assert (await _deliver(svc, job.id, _START, "exec-2")).result == "already_ran"
    finally:
        await svc.stop()


@pytest.mark.parametrize("after", ["same_process", "restart"])
@pytest.mark.asyncio
async def test_a_cancel_inside_a_refused_delivery_write_is_not_saved_and_the_retry_runs(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, after: str
) -> None:
    # C8, the r21 review's Q1: nothing was recorded, so the scheduler's retry delivers it
    # again; the Cancel says it saved nothing rather than True.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)
    tasks: list[asyncio.Task[bool]] = []
    job = await svc.add_job_async("tick", "m", every_secs=3600)
    with _record_with_cancel(svc, job.id, tasks, "busy"):
        first = await _deliver(svc, job.id, _START)
    assert (first.result, first.reason) == ("retry", "store_busy")
    (answer,) = [await _answer(t) for t in tasks]
    assert _refused(answer), "a Cancel answered for a delivery its scheduler retries"
    if after == "restart":
        shutil.copytree(live, snap)
        await svc.stop()
        svc = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        assert (await _deliver(svc, job.id, _START)).result == "ran"
        assert runs == [job.id]
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_cancel_inside_a_write_that_decides_no_run_answers_not_running(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # C9: a redelivery of a decided occurrence starts nothing, so there is nothing to cancel.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        assert (await _deliver(svc, job.id, _START)).result == "ran"
        with _record_with_cancel(svc, job.id, tasks, "lands"):
            assert (await _deliver(svc, job.id, _START, "exec-2")).result == "already_ran"
        assert [await _answer(t) for t in tasks] == [False]
        assert runs == [job.id] and job.id not in svc._claims
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_refused_cancel_inside_an_accepting_delivery_write_leaves_the_run(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # C10
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        with (
            _record_with_cancel(svc, job.id, tasks, "lands"),
            patch.object(CronService, "_cancel_claim_locked", side_effect=CronStoreBusy("busy")),
        ):
            assert (await _deliver(svc, job.id, _START)).result == "ran"
        (answer,) = [await _answer(t) for t in tasks]
        assert _refused(answer) and runs == [job.id]
    finally:
        await svc.stop()


# ── While a Cancel writes (C11, C16-C18, Q3, Q6) ──


@pytest.mark.parametrize("fate", ["land", "busy"])
@pytest.mark.asyncio
async def test_nothing_takes_the_job_while_a_cancel_writes_and_a_refused_one_hands_it_back(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, fate: str
) -> None:
    # C11 and the r21 review's Q6 (F2): no manual run, restart hold or requeue takes the job
    # in that window; a refused Cancel leaves the run its drain accepted, which starts once.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    held = _Held(fate)
    try:
        job = await _queued(svc)
        entry = svc._delivery_queue[job.id]
        with (
            _take_with_cancel(svc, job.id, tasks, "lands"),
            held.patched(),
        ):
            tick = asyncio.ensure_future(_tick(svc))
            await held.reached()
            assert await svc.run_job(job.id) is False, "a manual run took the job mid-cancel"
            svc._requeue_stored_claims()
            assert svc._delivery_queue.get(job.id) is entry, "the requeue queued it again"
            # A restart's hold commits only with no run claimed: this one still is.
            assert job.id in svc._claims, "the job read as idle mid-cancel"
            held.go.set()
            await tick
        (answer,) = [await _answer(t) for t in tasks]
        if fate == "land":
            assert answer is True and runs == []
        else:
            assert _refused(answer) and runs == [job.id]
        await _settled(svc, clock)
        assert runs == ([] if fate == "land" else [job.id])
        assert job.id not in svc._claims
    finally:
        held.go.set()
        await svc.stop()


@pytest.mark.parametrize("fate", ["land", "busy"])
@pytest.mark.asyncio
async def test_a_newer_delivery_while_a_cancel_writes_never_runs_the_older_one_after_it(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, fate: str
) -> None:
    # C18 and the r21 review's Q3 (and GPT F3 for the drain): the newer delivery waits for
    # the job's decision lock until the Cancel settles, then supersedes the older queued
    # one whatever the Cancel came to. Only the newer one runs, never the older after it.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    held = _Held(fate)
    try:
        job = await _queued(svc)
        with (
            _take_with_cancel(svc, job.id, tasks, "busy"),
            held.patched(),
        ):
            tick = asyncio.ensure_future(_tick(svc))
            await held.reached()
            clock.advance(300)
            with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
                newer = asyncio.ensure_future(svc.run_delivered(job.id, _START + 300, "exec-2"))
                for _ in range(5):
                    await asyncio.sleep(0)
                assert not newer.done(), "the newer delivery decided while a Cancel wrote"
                held.go.set()
                await tick
                assert (await newer).result == "ran"
        await _settled(svc, clock)
        (answer,) = [await _answer(t) for t in tasks]
        assert (answer is True) if fate == "land" else _refused(answer)
        assert runs == [job.id], "the older delivery ran beside the newer one"
        assert svc.get_job(job.id).last_delivered_occurrence == _START + 300
        assert job.id not in svc._delivery_queue and job.id not in svc._claims
    finally:
        held.go.set()
        await svc.stop()


@pytest.mark.parametrize("fate", ["land", "busy"])
@pytest.mark.asyncio
async def test_a_stop_while_a_cancel_writes_keeps_what_the_cancel_decided(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, fate: str
) -> None:
    # C16: a filed Cancel is never marked queued again by the stop; a refused one is, so
    # the next start runs the delivery it did not cancel.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    held = _Held(fate)
    job = await _queued(svc)
    with (
        _take_with_cancel(svc, job.id, tasks, "lands"),
        held.patched(),
    ):
        tick = asyncio.ensure_future(_tick(svc))
        await held.reached()
        stopping = asyncio.ensure_future(svc.stop())
        await asyncio.sleep(0)
        held.go.set()
        await stopping
        await tick
    (answer,) = [await _answer(t) for t in tasks]
    reborn = await _next_start(tmp_path, runs, "delivery", monkeypatch)
    try:
        await _settled(reborn, clock)
        if fate == "land":
            assert answer is True and runs == []
        else:
            assert _refused(answer) and runs == [job.id]
    finally:
        await reborn.stop()


@pytest.mark.asyncio
async def test_a_dropped_cancel_request_still_decides_the_run(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # C17: the caller stops waiting, and the owner still gets the Cancel's outcome.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    held = _Held("land")
    try:
        job = await _queued(svc)
        with (
            _take_with_cancel(svc, job.id, tasks, "lands"),
            held.patched(),
        ):
            tick = asyncio.ensure_future(_tick(svc))
            await held.reached()
            tasks[0].cancel()
            held.go.set()
            await tick
        await _settled(svc, clock)
        assert runs == [] and await _before_start_rows(svc, job.id) == 1
        assert job.id not in svc._claims, "the owner left the reservation held"
    finally:
        held.go.set()
        await svc.stop()


@pytest.mark.parametrize("second", ["land", "busy"])
@pytest.mark.asyncio
async def test_a_second_cancel_right_after_a_refused_one_decides_the_run(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    # C20 (GPT F2): the second Cancel takes the claim back in the loop step after the
    # first one's refusal, before the delivery resumes; the delivery waits for it too.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    loop = asyncio.get_running_loop()
    real = CronService._cancel_claim_locked
    writes = [0]

    def cancel_again(_done: object) -> None:
        # Eager: it takes the claim now, inside the refusal's own callbacks.
        tasks.append(asyncio.Task(svc.cancel(job.id), loop=loop, eager_start=True))

    def write(self: CronService, *args: object) -> object:
        writes[0] += 1
        if writes[0] == 1:
            outcome = self._claims[job.id].cancel_outcome
            assert outcome is not None
            loop.call_soon_threadsafe(outcome.add_done_callback, cancel_again)
            raise CronStoreBusy("the store lock is busy")
        if second == "busy":
            raise CronStoreBusy("the store lock is busy")
        return real(self, *args)  # type: ignore[arg-type]

    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        with (
            _record_with_cancel(svc, job.id, tasks, "lands"),
            patch.object(CronService, "_cancel_claim_locked", write),
        ):
            answer = await _deliver(svc, job.id, _START)
        first, again = [await _answer(t) for t in tasks]
        assert _refused(first)
        if second == "land":
            assert again is True
            assert (answer.result, answer.reason) == ("skipped", "cancelled")
            assert runs == []
        else:
            assert _refused(again)
            assert answer.result == "ran" and runs == [job.id], "neither Cancel took it, nor ran"
        assert job.id not in svc._claims
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_retry_while_a_cancel_of_a_refused_write_is_pending_runs_once(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # C21 (GPT F3): the refused delivery waits for the Cancel before it leaves the job's
    # decision lock, so the scheduler's retry never reads the job as claimed and records
    # the occurrence as running.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    held = _Held("busy")
    loop = asyncio.get_running_loop()
    real = CronService._record_delivery_locked
    calls = [0]

    def first_refused(self: CronService, *args: object) -> object:
        calls[0] += 1
        if calls[0] == 1:
            tasks.append(_cancel_inside(self, job.id, loop))
            raise CronStoreBusy("the store lock is busy")
        return real(self, *args)  # type: ignore[arg-type]

    try:
        job = await svc.add_job_async("tick", "m", every_secs=3600)
        with (
            patch("kiro_crew.cron.admission_check", return_value=_ADMITTED),
            patch.object(CronService, "_record_delivery_locked", first_refused),
            held.patched(),
        ):
            first = asyncio.ensure_future(svc.run_delivered(job.id, _START, "exec-1"))
            await held.reached()
            retry = asyncio.ensure_future(svc.run_delivered(job.id, _START, "exec-1"))
            for _ in range(5):
                await asyncio.sleep(0)
            assert not first.done(), "the refused delivery left before its Cancel settled"
            held.go.set()
            assert (await first).result == "retry"
            assert (await retry).result == "ran", "the retry recorded the occurrence as running"
        await _settled(svc, clock)
        (answer,) = [await _answer(t) for t in tasks]
        assert _refused(answer) and runs == [job.id]
    finally:
        held.go.set()
        await svc.stop()


@pytest.mark.asyncio
async def test_a_cancel_filed_during_a_stops_remark_is_answered_cancelled(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # C22 (GPT F4)
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    real_record = CronService._record_delivery_locked
    real_remark = CronService._remark_queued
    job = await svc.add_job_async("tick", "m", every_secs=300)

    def record_then_stop(self: CronService, *args: object) -> object:
        decided = real_record(self, *args)  # type: ignore[arg-type]
        self._running = False  # the service stops as the write lands
        return decided

    async def remark_with_cancel(self: CronService, *args: object) -> bool:
        tasks.append(asyncio.ensure_future(self.cancel(job.id)))
        await asyncio.sleep(0)  # the Cancel takes the job inside the re-mark
        await tasks[0]
        return await real_remark(self, *args)  # type: ignore[arg-type]

    try:
        with (
            patch.object(CronService, "_record_delivery_locked", record_then_stop),
            patch.object(CronService, "_remark_queued", remark_with_cancel),
        ):
            answer = await _deliver(svc, job.id, _START)
        assert [await _answer(t) for t in tasks] == [True]
        assert (answer.result, answer.reason) == ("skipped", "cancelled")
        assert runs == [] and await _before_start_rows(svc, job.id) == 1
    finally:
        svc._running = True
        await svc.stop()


# ── Exits (C12, C13) ──


@pytest.mark.parametrize("take", ["lands", "busy"])
@pytest.mark.asyncio
async def test_an_exit_while_a_cancel_writes_answers_nothing_and_runs_at_most_once(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, take: str
) -> None:
    # C12: the take's unmarked claim is filed as cut; a queued one runs once.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)
    tasks: list[asyncio.Task[bool]] = []

    def exit_here(self: CronService, *args: object) -> object:
        shutil.copytree(live, snap)
        raise CronStoreBusy("the process ends here")

    job = await _queued(svc)
    with (
        _take_with_cancel(svc, job.id, tasks, take),
        patch.object(CronService, "_cancel_claim_locked", exit_here),
    ):
        await _tick(svc)
    svc._delivery_queue.clear()
    await svc.stop()
    runs.clear()
    reborn = await _next_start(snap, runs, "delivery", monkeypatch)
    try:
        await _settled(reborn, clock)
        assert runs == ([] if take == "lands" else [job.id])
        assert len(await _rows(reborn, job.id)) == 1
    finally:
        await reborn.stop()


@pytest.mark.parametrize("mode", ["delivery", "timer"])
@pytest.mark.asyncio
async def test_a_cancel_that_answered_true_never_runs_after_a_hard_exit(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # C13 (r20 S3)
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    live, snap = tmp_path / "live", tmp_path / "snap"
    live.mkdir()
    svc = await _service(live, runs)
    tasks: list[asyncio.Task[bool]] = []
    job = await _queued(svc)
    with _take_with_cancel(svc, job.id, tasks, "busy"):
        await _tick(svc)
    assert [await _answer(t) for t in tasks] == [True]
    shutil.copytree(live, snap)
    await svc.stop()
    reborn = await _next_start(snap, runs, mode, monkeypatch)
    try:
        await _settled(reborn, clock)
        if mode == "delivery":
            assert (await _deliver(reborn, job.id, _START, "exec-1")).result == "already_ran"
        assert runs == [], "a delivery its Cancel reported cancelled ran after a restart"
    finally:
        await reborn.stop()


# ── Two Cancels, a held retry, a moved store (C14, C15) ──


@pytest.mark.asyncio
async def test_a_second_cancel_answers_not_running_and_two_cancelled_deliveries_keep_both_rows(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # C14 (r20 S1, P4)
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    loop = asyncio.get_running_loop()
    real = CronService._take_queued_locked
    try:
        job = await _queued(svc)

        def twice(self: CronService, *args: object) -> object:
            tasks.append(_cancel_inside(self, job.id, loop))
            tasks.append(_cancel_inside(self, job.id, loop))
            return real(self, *args)  # type: ignore[arg-type]

        with patch.object(CronService, "_take_queued_locked", twice):
            await _tick(svc)
        assert [await _answer(t) for t in tasks] == [True, False]
        clock.advance(300)
        assert (await _deliver(svc, job.id, _START + 300, "exec-2", _REFUSED)).result == "queued"
        with _take_with_cancel(svc, job.id, tasks, "busy"):
            await _tick(svc)
        assert await _answer(tasks[-1]) is True
        await _settled(svc, clock)
        assert runs == [] and await _before_start_rows(svc, job.id) == 2
    finally:
        await svc.stop()


@pytest.mark.parametrize("take", ["lands", "busy"])
@pytest.mark.asyncio
async def test_a_cancel_of_a_held_retry_files_whichever_token_the_take_left(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, take: str
) -> None:
    # C15 (F4): one lock for the stored token and the retry's own.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    try:
        once = await svc.add_job_async("once", "m", at_ts=_START + 10, delete_after_run=True)

        def held(stored: CronJob) -> None:
            stored.last_delivered_occurrence = _START + 10
            stored.decided_occurrences = [_START + 10]
            stored.delivery_claims = [
                {
                    "run": "kept",
                    "occurrence": _START + 10,
                    "delivery_id": "d",
                    "at": _START,
                    "queued": True,
                    "held": True,
                }
            ]

        _edit(tmp_path, once.id, held)
        await asyncio.to_thread(svc._sync)
        svc.requeue_held_one_shot(svc.get_job(once.id), "kept")
        retry = svc._delivery_queue[once.id]
        assert retry.replaces == "kept"
        with _take_with_cancel(svc, once.id, tasks, take):
            await _tick(svc)
        assert [await _answer(t) for t in tasks] == [True]
        await _settled(svc, clock)
        assert runs == []
        left = svc.get_job(once.id)
        assert left is None or not [c for c in left.delivery_claims if "note" not in c]
        # The retry's own token: the stored one names the held run, whose row is its own.
        (row,) = [r for r in await _rows(svc, once.id) if _BEFORE_START in str(r.get("summary"))]
        assert row["run_id"] == retry.run
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_cancel_inside_a_take_that_files_a_skip_keeps_that_row(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The take turned the claim into the row its skip owes (here: late); the Cancel never
    # writes over a row, so it finds nothing left to cancel.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    try:
        job = await _queued(svc)
        clock.advance(3 * 3600)  # past the lateness window
        with _take_with_cancel(svc, job.id, tasks, "lands"):
            await _tick(svc)
        assert [await _answer(t) for t in tasks] == [False]
        await _settled(svc, clock)
        assert runs == [] and await _before_start_rows(svc, job.id) == 0
        assert len(await _rows(svc, job.id)) == 1
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_the_requeue_leaves_a_job_whose_reservation_a_cancel_holds(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The stored claim is still marked queued while the Cancel writes: the claim held in
    # memory alone keeps the requeue from queueing it a second time.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    tasks: list[asyncio.Task[bool]] = []
    held = _Held("land")
    try:
        job = await _queued(svc)
        with _take_with_cancel(svc, job.id, tasks, "busy"), held.patched():
            tick = asyncio.ensure_future(_tick(svc))
            await held.reached()
            entry = svc._delivery_queue.pop(job.id)
            svc._requeue_stored_claims()
            assert job.id not in svc._delivery_queue, "the requeue queued a cancelling run"
            svc._delivery_queue[job.id] = entry
            held.go.set()
            await tick
        assert [await _answer(t) for t in tasks] == [True]
        await _settled(svc, clock)
        assert runs == []
    finally:
        held.go.set()
        await svc.stop()


@pytest.mark.parametrize("owner", ["drain", "delivery"])
@pytest.mark.parametrize("cancel_write", ["land", "busy"])
@pytest.mark.asyncio
async def test_a_job_removed_while_its_run_is_reserved_never_runs(
    tmp_path: Path,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    owner: str,
    cancel_write: str,
) -> None:
    # The r22 review's S1 (X1): a removal's Cancel writes nothing, so a busy store cannot
    # hand the reservation back; and the owner checks the job is still there.
    from kiro_crew.cron_service.removed_runs import end_removed_runs

    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    loop = asyncio.get_running_loop()
    ended: list[asyncio.Future[None]] = []
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        if owner == "drain":
            assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"

        async def remove_now() -> None:
            # The Schedule page's delete: the removal is saved, then its runs are ended.
            assert await svc.remove_job_async(job.id, actor="owner", source="test")
            ended.append(asyncio.ensure_future(end_removed_runs(svc, [job.id])))
            await asyncio.sleep(0)

        name = "_take_queued_locked" if owner == "drain" else "_record_delivery_locked"
        real = getattr(CronService, name)

        def written_then_removed(self: CronService, *args: object) -> object:
            out = real(self, *args)
            asyncio.run_coroutine_threadsafe(remove_now(), loop).result(30)
            return out

        cancel_claim = (
            {"side_effect": CronStoreBusy("busy")}
            if cancel_write == "busy"
            else {"return_value": False}
        )
        with (
            patch.object(CronService, name, written_then_removed),
            patch.object(CronService, "_cancel_claim_locked", **cancel_claim),
        ):
            if owner == "drain":
                await _tick(svc)
            else:
                answer = await _deliver(svc, job.id, _START)
                assert answer.result != "ran"
            await asyncio.gather(*ended)
        await _settled(svc, clock)
        assert runs == [], "a removed job's run started"
        assert svc.get_job(job.id) is None and job.id not in svc._claims
    finally:
        await svc.stop()


@pytest.mark.parametrize("owner", ["drain", "delivery"])
@pytest.mark.parametrize("guard", ["removal_cancel", "listing"])
@pytest.mark.asyncio
async def test_each_removal_guard_alone_keeps_the_run_from_starting(
    tmp_path: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, guard: str, owner: str
) -> None:
    # removal_cancel: a removal's Cancel settles as none without a write, though the job
    # still lists. listing: a plain Cancel is refused, and the owner finds the job gone.
    _dispatch(monkeypatch, "delivery")
    runs: list[str] = []
    svc = await _service(tmp_path, runs)
    loop = asyncio.get_running_loop()
    tasks: list[asyncio.Task[bool]] = []
    name = "_take_queued_locked" if owner == "drain" else "_record_delivery_locked"
    real = getattr(CronService, name)
    try:
        job = await svc.add_job_async("tick", "m", every_secs=300)
        if owner == "drain":
            assert (await _deliver(svc, job.id, _START, admission=_REFUSED)).result == "queued"

        async def begin() -> None:
            if guard == "listing":
                assert await svc.remove_job_async(job.id, actor="owner", source="test")
            tasks.append(
                asyncio.ensure_future(svc.cancel(job.id, job_removed=guard == "removal_cancel"))
            )
            await asyncio.sleep(0)

        def written(self: CronService, *args: object) -> object:
            out = real(self, *args)
            asyncio.run_coroutine_threadsafe(begin(), loop).result(30)
            return out

        with (
            patch.object(CronService, name, written),
            patch.object(CronService, "_cancel_claim_locked", side_effect=CronStoreBusy("busy")),
        ):
            if owner == "drain":
                await _tick(svc)
            else:
                assert (await _deliver(svc, job.id, _START)).result != "ran"
        (cancelled,) = [await _answer(t) for t in tasks]
        assert runs == [], "a removed job's run started"
        assert (cancelled is True) if guard == "removal_cancel" else _refused(cancelled)
        assert job.id not in svc._claims
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_a_cron_tab_stop_whose_cancel_is_not_saved_falls_back_to_a_turn_stop() -> None:
    # C19 (F5): the Stop goes on as a turn stop instead of raising out of its handler.
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_api.turn_stop import _cancel_cron_run

    crons = SimpleNamespace(cancel=AsyncMock(side_effect=CronCancelNotSaved("not saved")))
    assert await _cancel_cron_run(SimpleNamespace(crons=crons), "cron:j1") is False
    crons.cancel.assert_awaited_once_with("j1")


def test_a_cancel_never_writes_a_store_moved_aside(tmp_path: Path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job("tick", "m", every_secs=300)

    def claimed(stored: CronJob) -> None:
        stored.delivery_claims = [
            {"run": "r1", "occurrence": _START, "delivery_id": "d", "at": _START}
        ]

    _edit(tmp_path, job.id, claimed)
    svc._sync()
    store = svc._path
    rename_with_retry(store, store.with_name(store.name + ".moved"))
    assert svc._cancel_claim_locked(job.id, ("r1",), _START) is False
    assert not store.exists(), "a cancel recreated a store moved aside"


# ── The route (C19, F5) ──


@pytest.mark.asyncio
async def test_a_cancel_not_saved_answers_a_retryable_503() -> None:
    state = _make_state(_make_job("j1"))
    state.crons.cancel = AsyncMock(side_effect=CronCancelNotSaved("not saved"))
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/crons/j1/cancel")
        assert resp.status == 503
        body = await resp.json()
    assert body["code"] == "cron_cancel_not_saved" and body["retryable"] is True
