"""The switch off: ``channel_servers.loops_on_schedule``, read as the gateway started.

Off, the default, every new arm stays on the old engine with its rights, and a start
carries nothing (``schedule_bridge.route``, ``ScheduleBridge.carry``). A loop already on
the schedule never stops, vanishes or gains a right when the switch goes off: it runs,
shows and edits there until it ends or is cleared, and still holds its chat's one loop.
The schedule, its store and the service are real, as in ``test_quiet_loops_switch.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import test_quiet_loops as quiet
import test_quiet_loops_switch as on_tests
from test_quiet_loops import CHAT, HOUR, Chat, Host, _job, _next_occurrence, _started, _wake
from test_quiet_loops_switch import _code, _setup, switch

from kiro_crew.autonudge import AutoNudgeService, arming, join_loop_jobs
from kiro_crew.autonudge_service import schedule_bridge
from kiro_crew.autonudge_service.model import MonitorUpdateConflict
from kiro_crew.autonudge_service.schedule_bridge import MOVED_REASON
from kiro_crew.channel_host import chat_gone, wake_rights
from kiro_crew.channel_host.inbox_worker import NOT_OPEN
from kiro_crew.portable_events.worker import NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes
from kiro_crew.testing.wait import async_wait_until

key, home, host, chat, tab = quiet.key, quiet.home, quiet.host, quiet.chat, on_tests.tab


def test_the_switch_is_off_by_default() -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections_channels import build_channel_servers_config
    from kiro_crew.dashboard import dev_switches_at_start

    assert KiroCrewConfig().channel_servers.loops_on_schedule is False
    assert build_channel_servers_config({}).loops_on_schedule is False
    assert build_channel_servers_config({"loops_on_schedule": "yes"}).loops_on_schedule is False
    assert schedule_bridge.SWITCH in dev_switches_at_start.DEV_SWITCH_KEYS
    assert schedule_bridge.switched_on() is False  # no gateway started: off
    dev_switches_at_start.record(KiroCrewConfig())
    assert schedule_bridge.switched_on() is False


@pytest.mark.parametrize("source", ["dashboard", "mcp-directive", "workflow"])
@pytest.mark.asyncio
async def test_off_every_way_to_arm_stays_on_the_old_engine(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    """The popover, ``monitor_start`` and ``ctx.nudge``, with the schedule running."""
    monkeypatch.setattr(wake_rights, "setter_follows", lambda _slot: False)
    wakes, svc = await _setup(home)
    try:
        with arming(source=source, follows=False):
            loop = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=300)
        assert svc._loops[loop.id] is loop and loop.active
        assert wakes.loops.jobs_of(None) == [] and svc.list_all() == [loop]
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_off_a_start_carries_nothing(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(lambda: not svc._inflight_adds)
        assert own.active and own.stopped_reason in ("", None)
        assert wakes.loops.jobs_of(None) == [] and svc.list_all() == [own]
        stored = json.loads((home / "nudges" / "autonudge.json").read_text("utf-8"))
        assert [row["active"] for row in stored["loops"]] == [True]
    finally:
        svc.stop()
        await wakes.stop()


async def _settled(wakes: ChatWakes, job_id: str) -> None:
    """Until *job_id*'s wake is ended and its pending row settled: a stop before that cuts
    it, and the next start offers the same cycle again."""
    assert wakes.pending is not None
    pending = wakes.pending
    await async_wait_until(lambda: not pending.row(job_id).pending and not wakes._ends)


async def _woken(wakes: ChatWakes, job_id: str, chat: Chat) -> None:
    await _wake(wakes, job_id, chat)
    await _settled(wakes, job_id)


async def _restarted(home: Path) -> tuple[ChatWakes, AutoNudgeService]:
    """A gateway start: the schedule and the service read their stores again. No tab is
    loaded, as after a restart, so a wake's turn ends as soon as it is taken."""
    wakes = await _started()
    svc = AutoNudgeService(base_dir=home / "nudges")
    await svc.start()
    join_loop_jobs(svc, lambda: wakes, started=True)
    await async_wait_until(lambda: not svc._inflight_adds)
    return wakes, svc


async def _moved(home: Path, how: str) -> str:
    """A loop on the schedule, switch on: armed there, or carried there at a start."""
    wakes, svc = await _setup(home)
    try:
        if how == "armed":
            with arming(source="dashboard"):
                loop = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
        else:
            loop = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
            join_loop_jobs(svc, lambda: wakes, started=True)
            await async_wait_until(lambda: bool(wakes.loops.jobs_of(CHAT)))
            await async_wait_until(lambda: not svc._inflight_adds)
        assert len(wakes.loops.jobs_of(CHAT)) == 1 and _code(wakes) == "1"
        return loop.id
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.parametrize("how", ["armed", "carried"])
@pytest.mark.asyncio
async def test_on_off_on_across_restarts_a_moved_loop_runs_shows_and_edits(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, how: str
) -> None:
    """Off: the loop job keeps waking with the same right, shows, takes an edit and holds
    the chat's one loop; a carried row stays stopped. On again: it goes on from there."""
    switch(True)
    loop_id = await _moved(home, how)
    switch(False)
    wakes, svc = await _restarted(home)
    try:
        (job,) = wakes.loops.jobs_of(CHAT)
        view = svc.get_by_id(loop_id)
        assert view is not None and view.active and [v.id for v in svc.list_all()] == [loop_id]
        assert _code(wakes) == "1"  # no right gained or lost
        if how == "carried":
            own = svc._loops[loop_id]
            assert (own.active, own.stopped_reason) == (False, MOVED_REASON)
        await svc.update(loop_id, message="edited while off")
        assert _job(wakes, job.id).message == "edited while off"
        await _woken(wakes, job.id, chat)
        assert chat.taken[-1]["own_text"].startswith("[auto-nudge cycle 1]")
        assert "edited while off" in chat.taken[-1]["own_text"]
        with arming(source="dashboard"), pytest.raises(MonitorUpdateConflict):
            await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300, replace_existing=False)
    finally:
        svc.stop()
        await wakes.stop()
    switch(True)
    wakes, svc = await _restarted(home)
    try:
        assert [j.id for j in wakes.loops.jobs_of(CHAT)] == [job.id]
        assert [v.id for v in svc.list_all()] == [loop_id]
        await _woken(wakes, job.id, chat)
        assert chat.taken[-1]["own_text"].startswith("[auto-nudge cycle 2]")
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_off_a_new_arm_in_a_chat_with_a_loop_job_replaces_it_on_the_old_engine(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    switch(True)
    loop_id = await _moved(home, "armed")
    switch(False)
    wakes, svc = await _restarted(home)
    try:
        with arming(source="dashboard"):
            loop = await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300)
        await async_wait_until(
            lambda: all(wakes.loops.retiring(j.id) for j in wakes.loops.jobs_of(CHAT))
        )
        assert svc._loops[loop.id] is loop and loop.id != loop_id
        assert [v.id for v in svc.list_all()] == [loop.id]
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_on_off_on_a_wake_in_flight_at_the_restart_still_arrives(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wake the closed chat had not taken when the gateway stopped with the switch on is
    taken after a start with it off, and the loop goes on after one with it on again."""

    async def tell(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(chat_gone, "is_gone", lambda _state, _chat, _late: False)
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    monkeypatch.setattr(tab, "turn_running", False, raising=False)
    switch(True)
    wakes, svc = await _setup(home)
    try:
        monkeypatch.setattr(wakes.reader._notes, "tell", tell)
        with arming(source="dashboard"):
            await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
        (job,) = wakes.loops.jobs_of(CHAT)
        chat.answer = NotNow(NOT_OPEN)
        _job(wakes, job.id).timeout_secs = 1
        await wakes._fire(_next_occurrence(wakes, job.id))
        assert wakes.pending is not None and wakes.pending.row(job.id).pending
    finally:
        svc.stop()
        await wakes.stop()
    chat.answer = None
    switch(False)
    wakes, svc = await _restarted(home)
    try:
        monkeypatch.setattr(wakes.reader._notes, "tell", tell)
        # The schedule's reader offers it again at start: no fire needed.
        assert wakes.idle is not None
        idle = wakes.idle
        await async_wait_until(lambda: len(chat.taken) == 1 and idle.wakes(job.id) == 1)
        await _settled(wakes, job.id)
        assert chat.taken[0]["own_text"].startswith("[auto-nudge cycle 1]")
        assert [v.id for v in svc.list_all()] == [wakes.loops.row(job.id).loop_id]
    finally:
        svc.stop()
        await wakes.stop()
    switch(True)
    wakes, svc = await _restarted(home)
    try:
        await _woken(wakes, job.id, chat)
        # The loop goes on: it wakes, runs and shows. Its number is the schedule's (a wake
        # a stop cut is offered again under its own number), not what this switch decides.
        assert chat.taken[-1]["own_text"].startswith("[auto-nudge cycle ")
        assert _job(wakes, job.id).enabled and not wakes.loops.row(job.id).stopped_reason
        assert [v.id for v in svc.list_all()] == [wakes.loops.row(job.id).loop_id]
    finally:
        svc.stop()
        await wakes.stop()
