"""A started ``delete_after_run`` one-shot that a gateway shutdown cuts.

``CronService.stop()`` cancels the run; the run files a ``cancelled`` row with its
interruption note and starts the interrupt notice as it unwinds. The gateway runs
``stop()`` inside ``_shutdown``, which ``_shutdown_and_exit`` bounds with an
``asyncio.timeout_at`` deadline ``GRACEFUL_SHUTDOWN_SECS`` away, and a planned
restart bounds it with ``_RESTART_STOP_SECS`` and then cancels it. Either cut
lands while the runs ``stop()`` cancelled still unwind.
These tests cut ``stop()`` at the awaits of that unwind, or end the process there,
and read what is left: the store, the history row, the notice and the next start.
"""

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from kiro_crew import cron_inflight, cron_script
from kiro_crew.cron import CronJob, CronService
from kiro_crew.cron_service.execution import interruption_note
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, finished

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_SLOT = 1_700_000_000.0
_FINISHED_NOTE = interruption_note(dispatched=True)


class _Notices:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def __call__(self, job: CronJob, detail: str) -> None:
        self.sent.append((job.id, detail))


def _held_run(started: asyncio.Event, cleanup: asyncio.Event | None = None):
    """A prompt job's callback: runs until cancelled, then (optionally) cleans up
    until it is cancelled again."""

    async def on_job(job: CronJob) -> str | None:
        started.set()
        loop = asyncio.get_running_loop()
        try:
            await loop.create_future()
        finally:
            if cleanup is not None:
                # The cron turn's own finally: the session release and reset the
                # cut run still awaits (``_cron_end_run_session``).
                cleanup.set()
                await loop.create_future()
        return None

    return on_job


async def _service(tmp_path, on_job) -> tuple[CronService, CronJob, _Notices]:
    svc = CronService(base_dir=tmp_path, on_job=on_job)
    notices = _Notices()
    svc.set_interrupt_alert(notices)
    job = await svc.add_job_async(
        "release-step", "run the release step", at_ts=_SLOT, delete_after_run=True
    )
    return svc, job, notices


async def _cut_stop_at(svc: CronService, reached: asyncio.Event, what: str) -> list:
    """Run ``stop()`` and cut it, as the shutdown bound does, once *reached* is set.

    Returns the run tasks ``stop()`` was waiting on."""
    runs = [claim.task for claim in svc._claims.values() if claim.task is not None]
    stop_task = asyncio.ensure_future(svc.stop())
    await await_until(reached, what=what)
    stop_task.cancel()
    await finished(asyncio.gather(stop_task, return_exceptions=True), what="the cut stop()")
    return runs


async def _let_the_exit_drains_run(svc: CronService, runs: list = ()) -> None:
    """The gateway's loop keeps running its exit drains after the bound; so does this:
    whatever the cut runs and their notices still do on the loop gets to finish."""
    if runs:
        await finished(asyncio.gather(*runs, return_exceptions=True), what="the cut runs")
    pending = set(svc._interrupt_alerts)
    if pending:
        await finished(asyncio.gather(*pending, return_exceptions=True), what="the notices")


async def _next_start(tmp_path) -> tuple[list[str], _Notices, CronService]:
    """Start the next gateway's cron service and drive its first due scan."""
    ran: list[str] = []

    async def on_job(job: CronJob) -> str | None:
        ran.append(job.id)
        return None

    svc = await CronService.create(base_dir=tmp_path, on_job=on_job)
    svc._dumps_dir = tmp_path / "no-dumps"
    notices = _Notices()
    svc.set_interrupt_alert(notices)
    await svc.start()
    await svc._on_timer()
    runs = [claim.task for claim in svc._claims.values() if claim.task is not None]
    if runs:
        await finished(asyncio.gather(*runs, return_exceptions=True), what="the next start's runs")
    return ran, notices, svc


async def _rows(svc: CronService, job_id: str) -> list[dict]:
    rows, _total = await svc._history.get_job_history(job_id)
    return rows


@pytest.mark.asyncio
async def test_a_stop_within_its_budget_files_and_tells_the_cut(tmp_path) -> None:
    """Control: ``stop()`` runs to its end. The one-shot is consumed, its row says it
    was interrupted, and its owner is told."""
    started = asyncio.Event()
    svc, job, notices = await _service(tmp_path, _held_run(started))

    assert svc.trigger_run(job.id)
    await await_until(started, what="the run's callback")
    await finished(svc.stop(), what="stop()")

    assert CronService(base_dir=tmp_path).get_job(job.id) is None
    rows = await _rows(svc, job.id)
    assert [(r["status"], r["error"]) for r in rows] == [("cancelled", _FINISHED_NOTE)]
    assert notices.sent == [(job.id, _FINISHED_NOTE)]


@pytest.mark.asyncio
async def test_a_bound_that_cuts_the_callbacks_cleanup_still_files_and_tells(tmp_path) -> None:
    """The bound lands while the callback still cleans up its session: the second
    cancel ends that cleanup, and the run's own finally still files and tells."""
    started, cleanup = asyncio.Event(), asyncio.Event()
    svc, job, notices = await _service(tmp_path, _held_run(started, cleanup))

    assert svc.trigger_run(job.id)
    await await_until(started, what="the run's callback")
    runs = await _cut_stop_at(svc, cleanup, "the callback's cleanup")
    await _let_the_exit_drains_run(svc, runs)

    assert CronService(base_dir=tmp_path).get_job(job.id) is None
    rows = await _rows(svc, job.id)
    assert [(r["status"], r["error"]) for r in rows] == [("cancelled", _FINISHED_NOTE)]
    assert notices.sent == [(job.id, _FINISHED_NOTE)]


@pytest.mark.asyncio
async def test_a_bound_that_cuts_the_result_merge_still_files_and_tells(tmp_path) -> None:
    """The bound lands while the run's finally waits on its result merge, which
    deletes the one-shot. The cut does not cancel the run there, so its row and its
    notice follow the merge, and the next start runs and files nothing more."""
    started = asyncio.Event()
    svc, job, notices = await _service(tmp_path, _held_run(started))
    loop = asyncio.get_running_loop()
    entered, release, merged = asyncio.Event(), threading.Event(), asyncio.Event()
    real_merge = svc._merge_job_result

    def slow_merge(terminal: CronJob) -> None:
        # A store lock held by another writer at shutdown: the merge waits for it.
        loop.call_soon_threadsafe(entered.set)
        release.wait(FALLBACK_TIMEOUT_SECS)
        try:
            real_merge(terminal)
        finally:
            loop.call_soon_threadsafe(merged.set)

    svc._merge_job_result = slow_merge  # type: ignore[method-assign]

    assert svc.trigger_run(job.id)
    await await_until(started, what="the run's callback")
    try:
        runs = await _cut_stop_at(svc, entered, "the run's result merge")
    finally:
        release.set()
    await await_until(merged, what="the merge thread")
    await _let_the_exit_drains_run(svc, runs)
    await _assert_filed_and_told_once(tmp_path, svc, job, notices)


@pytest.mark.asyncio
async def test_a_bound_that_cuts_the_marker_clear_still_files_and_tells(
    tmp_path, monkeypatch
) -> None:
    """The bound lands while the run's finally clears its in-flight marker, its last
    step for a cut run: the row and the notice are already out, and the one-shot is
    consumed, so it never runs twice."""
    started = asyncio.Event()
    svc, job, notices = await _service(tmp_path, _held_run(started))
    loop = asyncio.get_running_loop()
    entered, release, cleared = asyncio.Event(), threading.Event(), asyncio.Event()
    real_clear = cron_inflight.clear_marker

    def slow_clear(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        release.wait(FALLBACK_TIMEOUT_SECS)
        try:
            return real_clear(*args, **kwargs)
        finally:
            loop.call_soon_threadsafe(cleared.set)

    monkeypatch.setattr(cron_inflight, "clear_marker", slow_clear)

    assert svc.trigger_run(job.id)
    await await_until(started, what="the run's callback")
    try:
        runs = await _cut_stop_at(svc, entered, "the run's marker clear")
    finally:
        release.set()
    await await_until(cleared, what="the marker clear thread")
    monkeypatch.setattr(cron_inflight, "clear_marker", real_clear)
    await _let_the_exit_drains_run(svc, runs)
    await _assert_filed_and_told_once(tmp_path, svc, job, notices)


@pytest.mark.asyncio
async def test_a_stop_that_meets_a_run_already_settling_leaves_it_to_settle(
    tmp_path, monkeypatch
) -> None:
    """The run's callback returned and its finally clears its marker when ``stop()``
    begins: ``stop()`` does not cancel it there, so its merge consumes the one-shot,
    its row lands, and the next start does not run it again."""
    ran: list[str] = []

    async def on_job(job: CronJob) -> str | None:
        ran.append(job.id)
        return "done"

    svc, job, _notices = await _service(tmp_path, on_job)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    real_clear = cron_inflight.clear_marker

    def slow_clear(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        release.wait(FALLBACK_TIMEOUT_SECS)
        return real_clear(*args, **kwargs)

    monkeypatch.setattr(cron_inflight, "clear_marker", slow_clear)
    assert svc.trigger_run(job.id)
    try:
        await await_until(entered, what="the run's marker clear")
        claim = svc._claims[job.id]
        assert claim.settling and claim.task is not None
        run = claim.task
        stop_task = asyncio.ensure_future(svc.stop())
    finally:
        release.set()
    await finished(stop_task, what="stop()")
    assert not run.cancelled(), "stop() cancelled a run that was settling"
    monkeypatch.setattr(cron_inflight, "clear_marker", real_clear)

    assert CronService(base_dir=tmp_path).get_job(job.id) is None
    assert [r["status"] for r in await _rows(svc, job.id)] == ["success"]
    ran_again, _next_notices, nxt = await _next_start(tmp_path)
    await finished(nxt.stop(), what="the next start's stop()")
    assert ran == [job.id] and ran_again == []


@pytest.mark.asyncio
async def test_cancel_takes_a_naturally_ended_run_while_its_marker_clear_waits(
    tmp_path, monkeypatch
) -> None:
    """A cancel that takes the claim during the natural-end marker clear owns the
    terminal merge and history row."""

    async def on_job(job: CronJob) -> str | None:
        return "done"

    svc, job, _notices = await _service(tmp_path, on_job)
    loop = asyncio.get_running_loop()
    clear_entered, cancel_entered = asyncio.Event(), asyncio.Event()
    clear_release, cancel_release = threading.Event(), threading.Event()
    real_clear = cron_inflight.clear_marker

    def held_clear(*args, **kwargs):
        loop.call_soon_threadsafe(clear_entered.set)
        clear_release.wait(FALLBACK_TIMEOUT_SECS)
        return real_clear(*args, **kwargs)

    def held_kill(_job_id: str) -> bool:
        loop.call_soon_threadsafe(cancel_entered.set)
        cancel_release.wait(FALLBACK_TIMEOUT_SECS)
        return False

    monkeypatch.setattr(cron_inflight, "clear_marker", held_clear)
    monkeypatch.setattr(cron_script, "kill_running_process", held_kill)
    assert svc.trigger_run(job.id)
    claim = svc._claims[job.id]
    assert claim.task is not None
    run = claim.task
    cancel_task: asyncio.Task[bool] | None = None
    cancel_result: bool | None = None
    try:
        await await_until(clear_entered, what="the natural-end marker clear")
        cancel_task = asyncio.ensure_future(svc.cancel(job.id))
        await await_until(cancel_entered, what="cancel() taking the run")
        assert claim.cancelled and claim.taken
        clear_release.set()
        await finished(run, what="the taken run's finalizer")
    finally:
        clear_release.set()
        cancel_release.set()
        if cancel_task is not None:
            cancel_result = await finished(cancel_task, what="cancel()")
    assert cancel_task is not None and cancel_result is True

    parked = CronService(base_dir=tmp_path).get_job(job.id)
    assert parked is not None and parked.enabled is False
    rows = await _rows(svc, job.id)
    assert len(rows) == 1
    assert rows[0]["status"] == "cancelled"
    assert rows[0]["error"].startswith("Cancelled by user")


async def _assert_filed_and_told_once(tmp_path, svc, job, notices) -> None:
    """The cut one-shot is consumed with one row and one notice, and the next start
    neither runs it nor files or tells it again."""
    assert CronService(base_dir=tmp_path).get_job(job.id) is None
    assert cron_inflight.abandoned_markers(tmp_path) == []
    ran_again, next_notices, nxt = await _next_start(tmp_path)
    try:
        rows = await _rows(nxt, job.id)
    finally:
        await finished(nxt.stop(), what="the next start's stop()")
    assert ran_again == [], "a consumed one-shot ran again"
    assert [(r["status"], r["error"]) for r in rows] == [("cancelled", _FINISHED_NOTE)]
    assert notices.sent + next_notices.sent == [(job.id, _FINISHED_NOTE)]


async def _end_the_process_in(tmp_path, monkeypatch, step: str) -> tuple:
    """Cut ``stop()`` while the run's finally is in *step*, then end the process
    there: its loop's teardown cancels the run, the thread under that await runs on,
    and the next image (an exec keeps the pid) starts twice."""
    started = asyncio.Event()
    svc, job, notices = await _service(tmp_path, _held_run(started))
    loop = asyncio.get_running_loop()
    entered, release, done = asyncio.Event(), threading.Event(), asyncio.Event()

    def held(real):
        def call(*args, **kwargs):
            loop.call_soon_threadsafe(entered.set)
            release.wait(FALLBACK_TIMEOUT_SECS)
            try:
                return real(*args, **kwargs)
            finally:
                loop.call_soon_threadsafe(done.set)

        return call

    if step == "merge":
        svc._merge_job_result = held(svc._merge_job_result)  # type: ignore[method-assign]
    else:
        write = cron_inflight.write_marker
        held_write = held(write)
        monkeypatch.setattr(
            cron_inflight,
            "write_marker",
            lambda *a, **kw: held_write(*a, **kw) if kw.get("notice") else write(*a, **kw),
        )

    assert svc.trigger_run(job.id)
    await await_until(started, what="the run's callback")
    try:
        runs = await _cut_stop_at(svc, entered, f"the run's {step}")
        for run in runs:
            run.cancel()
        await finished(asyncio.gather(*runs, return_exceptions=True), what="the cut runs")
    finally:
        release.set()
    await await_until(done, what=f"the {step} thread")
    assert await _rows(svc, job.id) == [] and notices.sent == []

    monkeypatch.setattr(cron_inflight, "_IMAGE", "the next image")
    ran, first_notices, first = await _next_start(tmp_path)
    await finished(first.stop(), what="the first next start's stop()")
    ran_after, later_notices, later = await _next_start(tmp_path)
    try:
        rows = await _rows(later, job.id)
        stored = later.get_job(job.id)
    finally:
        await finished(later.stop(), what="the later start's stop()")
    assert ran == ran_after == [], "the one-shot's payload ran again"
    assert later_notices.sent == [], "the run was told twice"
    assert cron_inflight.abandoned_markers(tmp_path) == []
    return job, rows, first_notices.sent, stored


@pytest.mark.asyncio
async def test_a_process_that_ends_in_the_cut_runs_merge_leaves_the_run_to_the_next_start(
    tmp_path, monkeypatch
) -> None:
    """The merge thread consumes the one-shot after the process ended: the marker
    carries what the next start files the row and the notice from, once."""
    job, rows, told, stored = await _end_the_process_in(tmp_path, monkeypatch, "merge")

    assert stored is None
    assert [(r["status"], r["error"]) for r in rows] == [("cancelled", _FINISHED_NOTE)]
    assert told == [(job.id, _FINISHED_NOTE)]


@pytest.mark.asyncio
async def test_a_process_that_ends_in_the_cut_runs_marker_rewrite_parks_the_one_shot(
    tmp_path, monkeypatch
) -> None:
    """The process ends before the merge: the one-shot is still in the store, so the
    next start parks it as any cut run whose outcome is unknown, and tells once."""
    job, rows, told, stored = await _end_the_process_in(tmp_path, monkeypatch, "notice rewrite")

    assert stored is not None and stored.enabled is False and stored.auto_paused is True
    assert [r["status"] for r in rows] == ["cancelled"]
    assert len(told) == 1 and told[0][0] == job.id and "paused" in told[0][1]


def test_a_notice_too_large_for_the_marker_keeps_the_marker_and_drops_its_channel(
    tmp_path,
) -> None:
    notice = cron_inflight.CutRunNotice(
        dispatched=True, silent=True, session_key="é" * 2000, created_by="U123"
    )
    cron_inflight.write_marker(tmp_path, "abc123", "job", 1.0, run="tok1", notice=notice)

    (marker,) = cron_inflight.read_markers(tmp_path)
    assert marker.notice == cron_inflight.CutRunNotice(
        dispatched=True, silent=True, created_by="U123"
    )


def test_a_marker_the_previous_image_of_this_process_wrote_reads_as_gone(
    tmp_path, monkeypatch
) -> None:
    """An in-app restart execs in place: the pid and its start identity stay, so only
    the image id tells the old image's marker from a run this image has in flight."""
    cron_inflight.write_marker(tmp_path, "abc123", "job", 1.0, run="tok1")
    (marker,) = cron_inflight.read_markers(tmp_path)
    assert marker.owner_alive() is True

    monkeypatch.setattr(cron_inflight, "_IMAGE", "the next image")

    assert marker.owner_alive() is False
    assert [m.path for m in cron_inflight.abandoned_markers(tmp_path)] == [marker.path]


def _write_older_build_marker(base_dir, job_id: str, name: str) -> None:
    """The marker a build without the image id wrote in this process: the same pid,
    PID domain and start id, and no ``image`` field."""
    cron_inflight.write_marker(base_dir, job_id, name, run="tok1")
    path = cron_inflight.marker_path(base_dir, job_id, "tok1")
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["image"]
    path.write_text(json.dumps(data), encoding="utf-8")


def test_a_marker_an_older_build_of_this_process_wrote_reads_as_gone(tmp_path) -> None:
    """The in-app update that installed this image ran in the older build and kept the
    pid, so its marker names this very process with no image id at all."""
    _write_older_build_marker(tmp_path, "abc123", "job")
    (marker,) = cron_inflight.read_markers(tmp_path)
    assert marker.image is None

    assert marker.owner_alive() is False
    assert cron_inflight.running_since_by_job(tmp_path) == {}
    assert [m.path for m in cron_inflight.abandoned_markers(tmp_path)] == [marker.path]


@pytest.mark.asyncio
async def test_the_next_start_files_a_run_an_older_build_of_this_process_left(tmp_path) -> None:
    """The older build's restart cut a started one-shot and left its marker: this
    image's start files the run, parks the one-shot and tells once."""
    svc = CronService(base_dir=tmp_path)
    job = await svc.add_job_async(
        "release-step", "run the release step", at_ts=_SLOT, delete_after_run=True
    )
    _write_older_build_marker(tmp_path, job.id, job.name)

    ran, notices, nxt = await _next_start(tmp_path)
    try:
        rows = await _rows(nxt, job.id)
        stored = nxt.get_job(job.id)
    finally:
        await finished(nxt.stop(), what="the next start's stop()")
    assert ran == [], "the cut one-shot's payload ran again"
    assert stored is not None and stored.enabled is False and stored.auto_paused is True
    assert [r["status"] for r in rows] == ["cancelled"]
    assert len(notices.sent) == 1 and notices.sent[0][0] == job.id
    assert cron_inflight.abandoned_markers(tmp_path) == []
