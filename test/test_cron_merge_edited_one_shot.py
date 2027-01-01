"""A one-shot another writer made recurring keeps its new schedule after its run ends.

A finished run's record carries the schedule that fired. When the stored row
holds a different one by the time the run lands, the fired one-shot's park and
its ``delete_after_run`` consume belong to the old schedule: the result merge
takes the run's result and generation and leaves the row enabled, and a consume
queued for the next tick (a busy store refused the merge) is dropped, whether or
not the run's record is still held. A one-shot made recurring also stops being
deleted after a run, so its next interval run keeps it too.

The other writer is a second ``CronService`` on the same directory, so the edit
takes the ordinary locked reload and write path. The real ``update_job``,
``_run_job_isolated``, ``_merge_job_result``, ``_tick_scan_locked``, ``_sync`` and
``_load`` run unmodified; a busy store is the lock raising what its spin raises.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cron_merge_result_busy_store import _ADMITTED, _BusyStore, _service, _tick

from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronPauseNotSaved, CronService
from kiro_crew.cron_service.model import ROUTINE_CHANGED_NOTE
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.mcp_cron_list_render import _render_cron_list_compact, _render_cron_list_full
from kiro_crew.testing.wait import await_until, default_timeout

_AT = 1_800_000_000.0


def _one_shot(service: CronService, *, delete_after_run: bool) -> CronJob:
    return service.add_job(
        name="reminder", message="go", at_ts=_AT, timezone="UTC", delete_after_run=delete_after_run
    )


def _finished_run(job: CronJob, *, enabled: bool) -> CronJob:
    """The record a completed run of ``job`` hands the merge (``close_run``'s copy)."""
    record = copy.copy(job)
    record.schedule = copy.copy(job.schedule)
    record.last_run_ts = _AT + 1
    record.last_status = "ok"
    record.enabled = enabled
    record.run_generation = 1
    return record


def _stored(tmp_path: Path, job_id: str) -> CronJob | None:
    return CronService(base_dir=tmp_path).get_job(job_id)


_MERGED = (1, "ok", _AT + 1)


@pytest.mark.parametrize(
    ("delete_after_run", "every_secs", "expected"),
    [
        (False, None, ("at", False, True, *_MERGED)),
        (True, None, None),
        (False, 3600, ("every", True, False, *_MERGED)),
        (True, 3600, ("every", True, False, *_MERGED)),
    ],
    ids=["plain-parked", "consumed", "plain-made-recurring", "consumable-made-recurring"],
)
def test_a_fired_one_shot_merge_keeps_a_schedule_saved_since(
    tmp_path: Path, delete_after_run: bool, every_secs: int | None, expected: tuple | None
) -> None:
    service = CronService(base_dir=tmp_path)
    job = _one_shot(service, delete_after_run=delete_after_run)
    record = _finished_run(job, enabled=False)
    if every_secs is not None:
        assert CronService(base_dir=tmp_path).update_job(job.id, every_secs=every_secs)

    service._merge_job_result(record)

    stored = _stored(tmp_path, job.id)
    assert expected == (
        None
        if stored is None
        else (
            stored.schedule.kind,
            stored.enabled,
            stored.user_paused,
            stored.run_generation,
            stored.last_status,
            stored.last_run_ts,
        )
    )


@pytest.mark.parametrize(
    ("delete_after_run", "editor", "expected"),
    [
        (True, "none", None),
        (True, "same-service", ("every", True, True)),
        (True, "other-service", ("every", True, True)),
        # A Done() removal is the script's own request, not the fired schedule's.
        (False, "other-service", None),
    ],
    ids=["consumed", "same-service-edit", "other-service-edit", "done-removal"],
)
@pytest.mark.asyncio
async def test_a_consume_queued_by_a_busy_merge_keeps_a_schedule_saved_since(
    tmp_path: Path, delete_after_run: bool, editor: str, expected: tuple | None
) -> None:
    service = await _service(tmp_path, [])
    job = await service.add_job_async(
        "reminder", "go", at_ts=time.time() - 1, delete_after_run=delete_after_run
    )
    store = _BusyStore(service, merges_only=True)
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            # The run's merge cannot lock the store, so its finalizer holds the record
            # and queues the consume. The Done() path queues its removal alone.
            store.on = True
            await _tick(service, job.id)
            store.on = False
            if not delete_after_run:
                service.defer_removal(job.id)
            # A tick that drained before the queue saves and releases the record.
            with service._file_lock():
                service._sync()
                service._save_held_run_records_locked()
            if editor != "none":
                writer = service if editor == "same-service" else CronService(base_dir=tmp_path)
                assert writer.update_job(job.id, every_secs=3600)
            service._tick_scan_locked()
            listed = service.get_job(job.id)
    finally:
        store.on = False
        await service.stop()

    stored = _stored(tmp_path, job.id)
    assert expected == (
        None
        if stored is None or listed is None
        else (stored.schedule.kind, stored.enabled, listed.enabled)
    )


def test_a_one_shot_made_recurring_survives_its_next_run(tmp_path: Path) -> None:
    service = CronService(base_dir=tmp_path)
    job = _one_shot(service, delete_after_run=True)
    edited = service.update_job(job.id, every_secs=3600)
    assert edited is not None

    service._merge_job_result(_finished_run(edited, enabled=True))

    stored = _stored(tmp_path, job.id)
    assert stored is not None
    assert (stored.schedule.kind, stored.enabled, stored.run_generation) == ("every", True, 1)


@pytest.mark.parametrize("editor", ["same-service", "other-service"])
@pytest.mark.parametrize(
    ("edit", "after"),
    [
        ({"message": "other words"}, "stays"),
        # What it is called is no other job.
        ({"name": "renamed"}, "consumed"),
        ({}, "consumed"),
    ],
)
@pytest.mark.parametrize("queued", [False, True], ids=["merged", "drained"])
@pytest.mark.parametrize("resumed", [False, True], ids=["paused", "resumed"])
@pytest.mark.asyncio
async def test_a_one_time_routine_changed_during_its_run_stays(
    tmp_path: Path, editor: str, edit: dict, after: str, queued: bool, resumed: bool
) -> None:
    """The person's new words are not deleted with the run of the old ones."""
    service = await _service(tmp_path, [])

    async def work(job: CronJob) -> str:
        if edit:
            writer = service if editor == "same-service" else CronService(base_dir=tmp_path)
            assert await writer.update_job_async(job.id, **edit)
            if resumed:  # as an ordinary job, before the run of the old words is over
                assert await writer.enable_job_async(job.id, True)
        store.on = queued  # its merge finds the store busy, so the consume waits for the drain
        return "done"

    service._on_job = work
    store = _BusyStore(service, merges_only=True)
    job = await asyncio.to_thread(
        service.add_job,
        "notes",
        "go",
        at_ts=time.time() - 1,
        delete_after_run=True,
        works_in_apps=True,
    )
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await _tick(service, job.id)
        store.on = False
        before_drain = service.get_job(job.id)
        if after == "stays" and editor == "same-service":  # not switched off meanwhile
            assert before_drain is not None and before_drain.enabled is resumed
        await asyncio.to_thread(service._tick_scan_locked)
        listed = service.get_job(job.id)
    finally:
        store.on = False
        await service.stop()

    stored = _stored(tmp_path, job.id)
    if after == "consumed":
        assert stored is None
        return
    assert stored is not None and stored.message == "other words"
    assert (stored.enabled, stored.works_in_apps) == (resumed, False)
    assert (stored.routine_ended, stored.last_error) == (not resumed, None)
    # The scheduler's own copy as well.
    assert listed is not None and listed.enabled is resumed


@pytest.mark.parametrize("editor", ["same-service", "other-service"])
@pytest.mark.parametrize(
    ("ending", "says"),
    [
        ("done", None),
        ("stopped", "the run before"),
        ("failed", "no app"),
        ("cancelled", "Cancelled by user"),
        ("reaped", "Reaped after"),
    ],
)
@pytest.mark.asyncio
async def test_a_routine_changed_during_its_run_stays_paused_and_says_why(
    tmp_path: Path, editor: str, ending: str, says: str | None
) -> None:
    service = await _service(tmp_path, [])
    changed = asyncio.Event()

    async def work(job: CronJob) -> str:
        writer = service if editor == "same-service" else CronService(base_dir=tmp_path)
        assert await writer.update_job_async(job.id, message="other words")
        changed.set()
        if ending == "failed":
            raise RuntimeError("no app")
        if ending == "stopped":
            job.run_skipped = True
        elif ending != "done":
            await asyncio.Event().wait()
        return "done"

    service._on_job = work
    job = await asyncio.to_thread(
        service.add_job, "notes", "go", every_secs=86400, works_in_apps=True, strict_schedule=True
    )
    job.last_run_ts = 1.0  # due
    job.last_status, job.last_error = "error", "the run before"
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await service._on_timer()
            task = service._claims[job.id].task
            await await_until(changed, what="the change during the run")
            if ending == "cancelled":
                assert await service.cancel(job.id)
            elif ending == "reaped":
                await service._force_reap(job.id, 5.0, 1, claim=service._claims[job.id])
            assert task is not None
            done, _ = await asyncio.wait({task}, timeout=default_timeout())
            assert done
    finally:
        await service.stop()

    stored = _stored(tmp_path, job.id)
    assert stored is not None and stored.message == "other words"
    assert (stored.enabled, stored.last_status) == (False, "ok" if ending == "done" else "error")
    # How that run went, and beside it why the job is paused.
    assert stored.routine_ended
    assert stored.last_error is None if says is None else stored.last_error.startswith(says)


@pytest.mark.asyncio
async def test_a_change_that_could_not_be_saved_lets_no_finished_one_shot_run_again(
    tmp_path: Path,
) -> None:
    runs: list[str] = []
    service = await _service(tmp_path, runs)

    async def work(job: CronJob) -> str:
        runs.append(job.message)
        with patch.object(service, "_save", side_effect=OSError("disk full")):
            with pytest.raises(OSError, match="disk full"):
                await service.update_job_async(job.id, message="other words")
        listed = service.get_job(job.id)
        assert listed is not None and (listed.message, listed.works_in_apps) == ("go", True)
        return "done"

    service._on_job = work
    job = await asyncio.to_thread(
        service.add_job,
        "notes",
        "go",
        at_ts=time.time() - 1,
        delete_after_run=True,
        works_in_apps=True,
    )
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await _tick(service, job.id)
            await _tick(service, job.id)
    finally:
        await service.stop()
    assert runs == ["go"]
    assert _stored(tmp_path, job.id) is None


@pytest.mark.parametrize("paused", [True, False])
def test_the_reason_that_an_earlier_build_wrote_as_an_error_is_read_as_the_reason(
    tmp_path: Path, paused: bool
) -> None:
    service = CronService(base_dir=tmp_path)
    job = service.add_job("notes", "go", every_secs=86400)
    job.last_error, job.user_paused, job.enabled = ROUTINE_CHANGED_NOTE, paused, not paused
    job.consecutive_failures = 4
    service._save()
    stored = _stored(tmp_path, job.id)
    assert stored is not None and (stored.last_error, stored.routine_ended) == (None, paused)
    assert stored.consecutive_failures == 0


def test_a_resumed_routine_no_longer_says_that_it_is_paused(tmp_path: Path) -> None:
    service = CronService(base_dir=tmp_path)
    job = service.add_job("notes", "go", every_secs=86400, works_in_apps=True)
    changed = service.update_job(job.id, message="other words")
    assert changed is not None and changed.routine_ended
    assert service.enable_job(job.id, True)
    stored = _stored(tmp_path, job.id)
    assert stored is not None and (stored.enabled, stored.routine_ended) == (True, False)


@pytest.mark.parametrize("editor", ["same-service", "other-service"])
@pytest.mark.parametrize("edit", [{"message": "other words"}, {"every_secs": 3600}])
@pytest.mark.parametrize("at_once", [False, True], ids=["resumed-after", "resumed-with-it"])
@pytest.mark.parametrize("repeats", [False, True], ids=["one-shot", "repeating"])
@pytest.mark.parametrize(
    "ending", ["failed", "cancelled", "cancelled by hand", "reaped", "reaped by hand"]
)
@pytest.mark.asyncio
async def test_the_old_run_of_a_resumed_routine_ends_badly_and_is_not_held_against_it(
    tmp_path: Path, editor: str, edit: dict, at_once: bool, repeats: bool, ending: str
) -> None:
    service = await _service(tmp_path, [])
    changed = asyncio.Event()

    async def work(job: CronJob) -> str:
        writer = service if editor == "same-service" else CronService(base_dir=tmp_path)
        if at_once:
            assert await writer.enable_job_async(job.id, True, edits=edit)
        else:
            assert await writer.update_job_async(job.id, **edit)
            assert await writer.enable_job_async(job.id, True)
        changed.set()
        if ending != "failed":
            await asyncio.Event().wait()
        job.record_failure()  # as the desktop agent's run does, here the last one allowed
        raise RuntimeError("no app")

    service._on_job = work
    when: dict = {"every_secs": 86400} if repeats else {"at_ts": time.time() - 1}
    job = await asyncio.to_thread(
        service.add_job,
        "notes",
        "go",
        **when,
        delete_after_run=not repeats,
        auto_pause_after_failures=1,
        works_in_apps=True,
        strict_schedule=True,
    )
    if repeats:
        job.last_run_ts = 1.0  # due
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            if ending.endswith("by hand"):
                assert service.trigger_run(job.id)
            else:
                await service._on_timer()
            claim = service._claims[job.id]
            await await_until(changed, what="the change during the run")
            if ending.startswith("cancelled"):
                # Where it asked for a one-shot to be paused, it is told that the job goes on.
                asks = not repeats and ("message" in edit or editor == "other-service")
                told = pytest.raises(CronPauseNotSaved) if asks else contextlib.nullcontext()
                with told:
                    assert await service.cancel(job.id)
            elif ending.startswith("reaped"):
                await service._force_reap(job.id, 5.0, 1, claim=claim)
            assert claim.task is not None
            done, _ = await asyncio.wait({claim.task}, timeout=default_timeout())
            assert done
        listed = service.get_job(job.id)
    finally:
        await service.stop()
    stored = _stored(tmp_path, job.id)
    assert stored is not None and stored.last_status == "error" and stored.last_error
    for seen in (stored, listed):
        assert seen is not None and seen.enabled
        assert not (seen.auto_paused or seen.user_paused or seen.routine_ended)
        assert seen.consecutive_failures == 0


@pytest.mark.parametrize("ending", ["cancelled", "cancelled by hand", "reaped"])
@pytest.mark.asyncio
async def test_a_busy_store_at_the_end_of_the_old_run_switches_no_resumed_routine_off(
    tmp_path: Path, ending: str
) -> None:
    service = await _service(tmp_path, [])
    changed = asyncio.Event()

    async def work(job: CronJob) -> str:
        assert await service.update_job_async(job.id, message="other words")
        assert await service.enable_job_async(job.id, True)
        changed.set()
        await asyncio.Event().wait()
        return "never"

    service._on_job = work
    job = await asyncio.to_thread(
        service.add_job,
        "notes",
        "go",
        at_ts=time.time() - 1,
        delete_after_run=True,
        works_in_apps=True,
    )
    store = _BusyStore(service, merges_only=False)
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            if ending == "cancelled by hand":
                assert service.trigger_run(job.id)
            else:
                await service._on_timer()
            claim = service._claims[job.id]
            await await_until(changed, what="the change during the run")
            store.on = True
            if ending != "reaped":
                with contextlib.suppress(CronPauseNotSaved):
                    await service.cancel(job.id)
            else:
                await service._force_reap(job.id, 5.0, 1, claim=claim)
            store.on = False

        def tick() -> None:  # what the next tick saves of the run
            with service._file_lock():
                service._sync()
                service._save_held_run_records_locked()

        await asyncio.to_thread(tick)
        listed = service.get_job(job.id)
    finally:
        store.on = False
        await service.stop()
    for seen in (listed, _stored(tmp_path, job.id)):
        assert seen is not None and seen.enabled and not seen.auto_paused


def test_an_agents_change_of_a_routine_on_trust_says_one_reason_and_starts_a_new_count(
    tmp_path: Path,
) -> None:
    service = CronService(base_dir=tmp_path)
    job = service.add_job("notes", "go", every_secs=86400, works_in_apps=True)
    assert service.update_job(job.id, approval_mode="trust")
    listed = service.get_job(job.id)
    assert listed is not None
    listed.consecutive_failures = 2
    # As the agent's tool sends it: the change turns the approval off as well.
    assert service.update_job(job.id, message="other words", approval_mode="", approval_reset=True)
    stored = _stored(tmp_path, job.id)
    assert stored is not None and stored.routine_ended
    assert (stored.last_error, stored.approval_mode, stored.consecutive_failures) == (None, "", 0)


def test_a_later_pause_by_an_earlier_build_is_not_the_changes(tmp_path: Path) -> None:
    service = CronService(base_dir=tmp_path)
    job = service.add_job("notes", "go", every_secs=86400, works_in_apps=True)
    assert service.update_job(job.id, message="other words")
    path = tmp_path / _CRONS_FILE
    data = json.loads(path.read_text())
    stored = _stored(tmp_path, job.id)
    assert stored is not None and stored.routine_ended
    # It resumed and paused the job, each a new generation, and kept the field it does not know.
    data["jobs"][0]["user_pause_generation"] += 2
    path.write_text(json.dumps(data))
    stored = _stored(tmp_path, job.id)
    assert stored is not None and stored.user_paused and not stored.routine_ended


@pytest.mark.parametrize("resumed", [True, False])
@pytest.mark.asyncio
async def test_a_power_loss_during_the_old_run_leaves_a_resumed_routine_on(
    tmp_path: Path, resumed: bool
) -> None:
    service = await _service(tmp_path, [])
    seen: list[cron_inflight.RunningMarker] = []

    async def work(job: CronJob) -> str:
        assert await service.update_job_async(job.id, message="other words")
        if resumed:
            assert await service.enable_job_async(job.id, True)
        seen.extend(cron_inflight.read_markers(tmp_path))
        return "done"

    service._on_job = work
    job = await asyncio.to_thread(
        service.add_job,
        "notes",
        "go",
        at_ts=time.time() - 1,
        delete_after_run=True,
        works_in_apps=True,
    )
    try:
        with patch("kiro_crew.cron.admission_check", return_value=_ADMITTED):
            await _tick(service, job.id)
        (marker,) = seen
        assert marker.routine
        # As the next start finds it: the marker is there and no row of the run is.
        cut = replace(marker, path=marker.path.with_name(f"{job.id}.f00dcafe.json"))
        await asyncio.to_thread(service._file_cut_run, cut)
    finally:
        await service.stop()
    stored = _stored(tmp_path, job.id)
    assert stored is not None and stored.message == "other words"
    assert (stored.enabled, stored.auto_paused, stored.routine_ended) == (
        resumed,
        False,
        not resumed,
    )


def test_a_result_that_came_while_the_change_was_saved_shows_on_the_changed_job(
    tmp_path: Path,
) -> None:
    service = CronService(base_dir=tmp_path)
    job = service.add_job("notes", "go", every_secs=86400, works_in_apps=True)
    listed = service.get_job(job.id)
    assert listed is not None
    listed.routine_at_start = True
    record = _finished_run(listed, enabled=True)
    save = service._save

    def run_ends_during_the_save(jobs: list[CronJob] | None = None) -> None:
        save(jobs)
        service._hold_run_record(listed, record)

    with patch.object(service, "_save", run_ends_during_the_save):
        assert service.update_job(job.id, message="other words")
    after = service.get_job(job.id)
    assert after is not None and (after.message, after.last_status) == ("other words", "ok")
    assert after.routine_ended and not after.enabled


@pytest.mark.parametrize("render", [_render_cron_list_full, _render_cron_list_compact])
def test_the_agents_job_list_says_why_a_changed_routine_is_paused(tmp_path: Path, render) -> None:
    service = CronService(base_dir=tmp_path)
    job = service.add_job("notes", "go", every_secs=86400, works_in_apps=True)
    assert "a change ended this routine" not in render(service.list_jobs(include_disabled=True))
    assert service.update_job(job.id, message="other words")
    assert "a change ended this routine" in render(service.list_jobs(include_disabled=True))
    assert service.enable_job(job.id, True)
    assert "a change ended this routine" not in render(service.list_jobs(include_disabled=True))


def test_the_resume_of_a_changed_routine_that_failures_had_paused_is_in_the_security_log(
    tmp_path: Path,
) -> None:
    service = CronService(base_dir=tmp_path)
    job = service.add_job(
        "notes", "go", every_secs=86400, works_in_apps=True, auto_pause_after_failures=1
    )
    with patch("kiro_crew.cron.sel.sel") as log:
        job.record_failure()
        service._save()
        assert service.update_job(job.id, message="other words")
        assert service.enable_job(job.id, True)
    calls = log.return_value.log_tool_invocation.call_args_list
    told = [c.kwargs["outcome"] for c in calls if c.kwargs["tool_kind"] == "cron_auto_pause"]
    assert told == ["auto_paused", "auto_pause_cleared"]
    stored = _stored(tmp_path, job.id)
    assert stored is not None and (stored.enabled, stored.auto_paused) == (True, False)
