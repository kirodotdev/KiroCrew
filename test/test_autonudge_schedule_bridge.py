"""``AutoNudgeService`` answers for the plain loops on the quiet-time schedule
(``autonudge_service/schedule_bridge.py``) beside its own.

The schedule, its store, the Receiver and the service are real, as in
``test_quiet_loops.py``, whose fixtures these share; the chat's turn is that file's fake.
Each test names what a reader of loop state gets, so a loop moved to the schedule reads
and acts as the plain loop it was.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import test_quiet_loops as quiet
from test_quiet_loops import CHAT, HOUR, Chat, Host, _job, _started, _stops, _wake

from kiro_crew import ledger_wake
from kiro_crew.automations_inventory import _loop_job_rows
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop, join_loop_jobs
from kiro_crew.autonudge_service.model import AutoNudgeStaleBaseline
from kiro_crew.dashboard.handlers.automations import _autonudge_jobs
from kiro_crew.scheduling import loops
from kiro_crew.scheduling.chat_wakes import ChatWakes
from kiro_crew.testing.wait import async_wait_until, default_timeout

# The loop jobs' own fixtures: a signing key, the data home, the host reads, the chat.
key, home, host, chat = quiet.key, quiet.home, quiet.host, quiet.chat


class Seen:
    """The service's events, as its observers get them."""

    def __init__(self) -> None:
        self.events: list[tuple[str, NudgeLoop | None]] = []

    def __call__(self, event: str, loop: NudgeLoop | None) -> None:
        self.events.append((event, loop))

    def names(self) -> list[str]:
        return [event for event, _loop in self.events]


async def _service(tmp_path: Path, wakes: ChatWakes) -> tuple[AutoNudgeService, Seen]:
    svc = AutoNudgeService(base_dir=tmp_path / "nudges")
    join_loop_jobs(svc, lambda: wakes)
    seen = Seen()
    svc.subscribe(seen)
    return svc, seen


async def _loop_id(wakes: ChatWakes, **kw: Any) -> tuple[str, str]:
    """``(job id, loop id)`` of a new loop job of CHAT."""
    made = await wakes.loops.add(CHAT, "check the build", HOUR, follows=True, **kw)
    return str(made["id"]), str(made["loop_id"])


@pytest.mark.asyncio
async def test_a_loop_job_reads_as_a_plain_loop(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """``get_by_id``, ``get_by_slot`` and ``list_all`` return its view: the 8-hex loop id,
    the tab, its text, caps and count, no gate and no monitor."""
    wakes = await _started()
    try:
        svc, seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes, max_cycles=5, banner="Build")
        await _wake(wakes, job_id, chat)
        view = svc.get_by_id(loop_id)
        assert view is not None and svc.get_by_slot(CHAT.tab) == view
        assert [loop.id for loop in svc.list_all()] == [loop_id]
        assert len(loop_id) == 8 and int(loop_id, 16) >= 0
        assert (view.slot_key, view.message, view.idle_secs) == (CHAT.tab, "check the build", HOUR)
        assert (view.max_cycles, view.cycle_count, view.active) == (5, 1, True)
        assert view.banner == "Build" and view.gate is False and view.monitor is None
        assert view.next_due_ts > 0 and view.stopped_reason == ""
        assert "added" in seen.names() and "fired" in seen.names()
        assert svc.get_by_id("deadbeef") is None and svc.get_by_slot("other-tab") is None
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_slot_with_a_loop_of_its_own_never_reads_the_bridge(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """One slot never yields two rows: the service's own loop wins, and its writes take
    their own path."""
    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        own = await svc.add(slot_key=CHAT.tab, message="old loop", idle_secs=300)
        # Made past the service, which would refuse it: the reads still pick one row.
        await _loop_id(wakes)
        assert svc.get_by_slot(CHAT.tab) is own
        assert [loop.id for loop in svc.list_all()][0] == own.id
        assert await svc.update(own.id, active=False) is not None
        assert own.active is False and own.stopped_reason == "manual"
        assert _job(wakes, wakes.loops.jobs_of(CHAT)[0].id).enabled
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_pause_resume_and_edit_act_on_the_job(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """``update`` as the popover sends it: a pause stops it ``manual``, a resume starts it
    again, an edit changes its text and keeps its right, and a stale fingerprint is the
    409 the popover keys on."""
    wakes = await _started()
    try:
        svc, seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        paused = await svc.update(loop_id, active=False)
        assert paused is not None and not paused.active and paused.stopped_reason == "manual"
        assert not _job(wakes, job_id).enabled
        resumed = await svc.update(loop_id, active=True, fresh_run=True)
        assert resumed is not None and resumed.active and resumed.stopped_reason == ""
        token = resumed.goal_token
        with pytest.raises(AutoNudgeStaleBaseline):
            await svc.update(loop_id, message="x", expect_fingerprint="stale")
        header = _job(wakes, job_id).header
        edited = await svc.update(
            loop_id, message="check the tests", idle_secs=120, expect_fingerprint=token
        )
        assert edited is not None and edited.message == "check the tests"
        assert edited.idle_secs == 120 and edited.goal_token != token
        assert _job(wakes, job_id).header != header
        assert header.split(":")[1] == _job(wakes, job_id).header.split(":")[1] == "1"
        assert seen.names().count("updated") >= 3
        with pytest.raises(ValueError):
            await svc.update(loop_id, watch="work-ledger")
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_edit_never_gives_more_right_than_the_grant_had(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        made = await wakes.loops.add(CHAT, "check", HOUR, follows=False)
        loop_id = str(made["loop_id"])
        await svc.update(loop_id, message="check again")
        assert _job(wakes, str(made["id"])).header.split(":")[1] == "0"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_remove_fire_and_hold_act_on_the_job(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """Run now wakes it; a held loop answers as held and a release frees it; a removal
    writes the stop record and a ``removed`` frame with the loop's id."""
    wakes = await _started()
    try:
        svc, seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        fired, error, status = await svc.fire_now(loop_id)
        assert (error, status) == ("", 200) and fired is not None
        await async_wait_until(lambda: len(chat.taken) == 1)
        svc.notify_approval_stalled(CHAT.tab)
        # The event is told once the hold is on disk.
        await async_wait_until(lambda: "held" in seen.names())
        view = svc.get_by_slot(CHAT.tab)
        assert view is not None and view.approval_stalled
        assert await svc.release_approval_hold(CHAT.tab, why="answered", arm=False)
        assert not wakes.loops.row(job_id).held
        assert await svc.remove(loop_id, stop_reason="dashboard_delete")
        assert wakes.loops.jobs_of(CHAT) == [] and svc.get_by_id(loop_id) is None
        event, gone = seen.events[-1]
        assert event == "removed" and gone is not None and gone.id == loop_id
        assert [stop["reason"] for stop in _stops(home)] == ["dashboard_delete"]
        assert await svc.fire_now(loop_id) == (None, "loop not found", 404)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_its_cap_is_announced_as_expired(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As the old engine's timer does at a cap: ``updated`` with the stopped loop, then
    ``expired``, which tells the owner. A stopped loop answers Run now with 409."""
    monkeypatch.setattr(loops, "CAP_GRACE_SECS", 0.0)
    wakes = await _started()
    try:
        svc, seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes, max_cycles=1)
        await _wake(wakes, job_id, chat)
        await async_wait_until(lambda: "expired" in seen.names())
        names = seen.names()
        assert names[names.index("expired") - 1] == "updated"
        event, loop = seen.events[names.index("expired")]
        assert loop is not None and loop.stopped_reason == "cycle_cap" and not loop.active
        assert await svc.fire_now(loop_id) == (None, "loop is not active", 409)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_turn_producers_reach_the_job(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """``notify_cycle_start_failed``, ``notify_cycle_failed`` and ``notify_cycle_landed``
    count on the loop job as on an old loop."""
    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        svc.notify_cycle_start_failed(CHAT.tab)
        await async_wait_until(lambda: wakes.loops.row(job_id).start_failures == 1)
        await svc.notify_cycle_failed(CHAT.tab, loop_id=loop_id, expected_generation=0)
        assert wakes.loops.row(job_id).failures == 1
        svc.notify_cycle_landed(CHAT.tab)
        await async_wait_until(lambda: wakes.loops.row(job_id).failures == 0)
        assert wakes.loops.row(job_id).start_failures == 0
        assert await svc.remove_by_slot(CHAT.tab) is not None
        assert wakes.loops.jobs_of(CHAT) == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_readers_that_skip_a_looping_chat_see_it(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The heartbeat and stale-field wakes ask ``ledger_wake`` whether a loop drives the
    chat; the Automations page lists it as a loop of the AutoNudge store."""
    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        _job_id, loop_id = await _loop_id(wakes)
        assert ledger_wake.worker_looping(svc, CHAT.tab)
        monkeypatch.setattr(AutoNudgeService, "load_refused", property(lambda _self: False))
        (row,) = _loop_job_rows(_autonudge_jobs(svc))
        assert (row.source, row.id, row.kind, row.state) == ("autonudge", loop_id, "loop", "on")
        assert row.open == f"/chat?slot={CHAT.tab}"
        await svc.update(loop_id, active=False)
        assert not ledger_wake.worker_looping(svc, CHAT.tab)
        (row,) = _loop_job_rows(_autonudge_jobs(svc))
        assert row.state == "stopped (manual)" and row.next_fire is None
    finally:
        await wakes.stop()


# ── Every entry point asks the bridge, behind the same guards ──


@pytest.mark.asyncio
async def test_a_refused_edit_changes_nothing(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """The whole patch is checked first: a refused cap or text leaves the rest. A quiet time
    out of range is clamped, as the old engine's edit clamps it."""
    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes, max_cycles=5)
        with pytest.raises(ValueError):
            await svc.update(loop_id, banner="New", idle_secs=600, max_cycles=5000)
        assert _job(wakes, job_id).schedule.every_secs != 600
        with pytest.raises(ValueError, match="too long"):
            await svc.update(loop_id, max_cycles=2, message="x" * 70_000)
        row = wakes.loops.row(job_id)
        assert (row.max_cycles, row.banner) == (5, "")
        assert _job(wakes, job_id).message == "check the build"
        edited = await svc.update(loop_id, idle_secs=5)
        assert edited is not None and _job(wakes, job_id).schedule.every_secs == 15
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_text_only_edit_keeps_a_short_quiet_time(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        made = await wakes.loops.add(CHAT, "check", 15, follows=True)
        edited = await svc.update(str(made["loop_id"]), message="check again")
        assert edited is not None and edited.message == "check again"
        assert _job(wakes, str(made["id"])).schedule.every_secs == 15
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_answer_releases_a_held_loop_job(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approval answer (``release_approval_hold_for``) and a person's message
    (``notify_user_input``) end its hold, as they end an old loop's; a stopped loop is
    never held."""
    from kiro_crew import autonudge

    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        monkeypatch.setattr(autonudge, "_INSTANCE", svc)
        job_id, loop_id = await _loop_id(wakes)
        for release in (
            lambda: autonudge.release_approval_hold_for(CHAT.tab, why="answered"),
            lambda: svc.notify_user_input(CHAT.tab, human=True),
        ):
            await wakes.loops.hold(job_id)
            assert wakes.loops.row(job_id).held
            release()
            await async_wait_until(lambda: not wakes.loops.row(job_id).held)
        await svc.update(loop_id, active=False)
        svc.notify_approval_stalled(CHAT.tab)
        await async_wait_until(lambda: not wakes._ends)
        assert not wakes.loops.row(job_id).held
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_one_slot_holds_one_loop_across_stores(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """A create-only arm on a slot a loop job holds is refused as on an old loop's slot;
    an arm that replaces takes the loop job away."""
    from kiro_crew.autonudge_service.model import MonitorUpdateConflict

    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        await _loop_id(wakes)
        with pytest.raises(MonitorUpdateConflict):
            await svc.add(slot_key=CHAT.tab, message="old", idle_secs=300, replace_existing=False)
        own = await svc.add(slot_key=CHAT.tab, message="old", idle_secs=300)
        assert wakes.loops.jobs_of(CHAT) == []
        assert [loop.id for loop in svc.list_all()] == [own.id]
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_its_failure_counts_and_the_stop_detail_read_as_an_old_loops(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        await wakes.loops.start_failed(job_id)
        await wakes.loops.turn_failed(job_id)
        view = svc.get_by_id(loop_id)
        assert view is not None
        assert (view.consecutive_start_failures, view.consecutive_failed_cycles) == (1, 1)
        assert await svc.remove(loop_id, stop_reason="autonudge_stop", stop_detail="CI is green")
        (stop,) = _stops(home)
        assert (stop["reason"], stop["detail"]) == ("autonudge_stop", "CI is green")
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_after_shutdown_no_entry_point_changes_a_loop_job(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """The service's own admission guard holds for a bridge loop too."""
    from kiro_crew.autonudge_service.model import NudgeAdmissionRefused

    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        await svc.shutdown()
        with pytest.raises(NudgeAdmissionRefused):
            await svc.update(loop_id, active=False)
        with pytest.raises(NudgeAdmissionRefused):
            await svc.remove(loop_id)
        with pytest.raises(NudgeAdmissionRefused):
            await svc.remove_by_slot(CHAT.tab)
        with pytest.raises(NudgeAdmissionRefused):
            await svc.release_approval_hold(CHAT.tab, why="answered")
        view, _error, status = await svc.fire_now(loop_id)
        assert view is None and status == 503
        svc.notify_approval_stalled(CHAT.tab)
        svc.notify_cycle_start_failed(CHAT.tab)
        await svc.notify_cycle_failed(CHAT.tab, loop_id=loop_id, expected_generation=0)
        await async_wait_until(lambda: not wakes._ends)
        row = wakes.loops.row(job_id)
        assert not row.held and row.start_failures == row.failures == 0
        assert _job(wakes, job_id).enabled and wakes.loops.jobs_of(CHAT)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_refused_legacy_store_still_lists_loop_jobs_and_counts_them(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Automations page and the active-loop gauge read the bridge too."""
    from kiro_crew import autonudge
    from kiro_crew.metrics.inventory_gauges import read_active_monitor_loops

    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        monkeypatch.setattr(autonudge, "_INSTANCE", svc)
        _job_id, loop_id = await _loop_id(wakes)
        monkeypatch.setattr(AutoNudgeService, "load_refused", property(lambda _self: True))
        assert [row.id for row in _loop_job_rows(_autonudge_jobs(svc))] == [loop_id]
        assert read_active_monitor_loops() == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_persons_pause_of_a_loop_job_survives_a_directive_re_arm(
    key: None, home: Path, host: Host, chat: Chat
) -> None:
    """``monitor_start``'s arm (create-only, ``replace_stopped``) keeps a loop job a person
    paused, with its rows, as it keeps such an old loop; a system stop is replaceable."""
    from kiro_crew.autonudge_service.model import MonitorUpdateConflict

    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        await svc.update(loop_id, active=False)
        with pytest.raises(MonitorUpdateConflict, match="retained as evidence"):
            await svc.add(
                slot_key=CHAT.tab,
                message="new",
                idle_secs=300,
                replace_existing=False,
                replace_stopped=True,
            )
        assert [job.id for job in wakes.loops.jobs_of(CHAT)] == [job_id]
        assert wakes.loops.row(job_id).stopped_reason == "manual"
        assert svc.list_all()[0].id == loop_id
        made = await wakes.loops.add(CHAT, "second", HOUR, follows=True)
        await wakes.loops.cancel(job_id)
        await wakes.loops.stop(str(made["id"]), "cycle_cap")
        own = await svc.add(
            slot_key=CHAT.tab,
            message="new",
            idle_secs=300,
            replace_existing=False,
            replace_stopped=True,
        )
        assert wakes.loops.jobs_of(CHAT) == [] and svc.get_by_slot(CHAT.tab) is own
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.parametrize("first", ["text", "quiet time"])
@pytest.mark.asyncio
async def test_two_edits_at_once_keep_each_others_change(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """A text-only edit and a quiet-time-only edit overlap, either one signing first: the
    job ends with both, and its grant signs both."""
    import asyncio
    import threading

    from kiro_crew.channel_host import wake_rights
    from kiro_crew.scheduling import chat_wakes

    wakes = await _started()
    try:
        svc, _seen = await _service(home, wakes)
        job_id, loop_id = await _loop_id(wakes)
        gate, entered = threading.Event(), threading.Event()
        real_sign = wake_rights.sign_grant

        def sign(*args: Any, **kw: Any) -> str:
            if not entered.is_set():
                entered.set()
                assert gate.wait(default_timeout()), "the held signing was never let go"
            return real_sign(*args, **kw)

        monkeypatch.setattr(chat_wakes.wake_rights, "sign_grant", sign)
        text = {"message": "check the tests"}
        quiet = {"idle_secs": 120}
        one, two = (text, quiet) if first == "text" else (quiet, text)
        held = asyncio.ensure_future(svc.update(loop_id, **one))
        await async_wait_until(entered.is_set)
        other = asyncio.ensure_future(svc.update(loop_id, **two))
        await async_wait_until(lambda: wakes._lock.locked())
        gate.set()
        await held
        await other
        job = _job(wakes, job_id)
        assert (job.message, job.schedule.every_secs) == ("check the tests", 120)
        said = [job.message, chat_wakes.time_rule(job)]
        assert wake_rights.grant_follows(job.header, CHAT.inbox, job.name, said) is True
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_automations_page_lists_each_loop_once(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved loop is the AutoNudge store's row; a loop job is added beside it, and the
    service's own loop is not listed twice."""
    from kiro_crew.automations_inventory import collect

    wakes = await _started()
    svc = AutoNudgeService(base_dir=home)
    try:
        await svc.start()
        join_loop_jobs(svc, lambda: wakes)
        own = await svc.add(slot_key="chat-2-456", message="old loop", idle_secs=300)
        _job_id, loop_id = await _loop_id(wakes)
        listed = collect(home, home / "workspace", autonudge_jobs=_autonudge_jobs(svc))
        ids = sorted(row["id"] for row in listed["rows"] if row["source"] == "autonudge")
        assert ids == sorted([own.id, loop_id])
    finally:
        svc.stop()
        await wakes.stop()
