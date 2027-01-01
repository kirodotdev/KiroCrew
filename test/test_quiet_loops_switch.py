"""The switch: plain dashboard nudge loops arm, and run, on the quiet-time schedule.

``AutoNudgeService.add`` sends a plain dashboard arm to Scheduling while it runs
(``schedule_bridge.route``), with the right of who armed it; every other arm stays on the
old engine. At start the service's running plain dashboard loops are carried there with
their id, count and deadline (``ScheduleBridge.carry``). Each test here runs with the switch on
(``channel_servers.loops_on_schedule``, :func:`switch`); ``test_quiet_loops_switch_off.py``
holds it off. The schedule, its store and the service are real, as in
``test_quiet_loops.py``, whose fixtures these share.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_quiet_loops as quiet
from test_quiet_loops import CHAT, HOUR, Chat, Host, _job, _started

from kiro_crew.autonudge import AutoNudgeService, arming, join_loop_jobs
from kiro_crew.autonudge_service.model import MonitorUpdateConflict
from kiro_crew.autonudge_service.schedule_bridge import MOVED_REASON
from kiro_crew.channel_host import wake_rights
from kiro_crew.scheduling.chat_wakes import ChatWakes
from kiro_crew.testing.wait import async_wait_until

key, home, host, chat = quiet.key, quiet.home, quiet.host, quiet.chat
SLOT = SimpleNamespace(key=CHAT.tab, running=True, mode="chat")


def switch(on: bool) -> None:
    """Start "the gateway" with the switch *on* or off, as boot records it.
    ``conftest_resets_dev_switches.py`` puts it back to unrecorded (off) per test."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import dev_switches_at_start

    cfg = KiroCrewConfig()
    cfg.channel_servers.loops_on_schedule = on
    dev_switches_at_start.record(cfg)


@pytest.fixture(autouse=True)
def _switched_on() -> None:
    switch(True)


@pytest.fixture
def tab(monkeypatch: pytest.MonkeyPatch) -> Any:
    """CHAT's tab, with a saved transcript."""
    monkeypatch.setattr(
        "kiro_crew.scheduling.chat_wakes.conversation_of",
        lambda slot: CHAT if getattr(slot, "key", "") == CHAT.tab else None,
    )
    return SLOT


async def _setup(home: Path, *, scheduling: bool = True) -> tuple[ChatWakes, AutoNudgeService]:
    wakes = await _started(SLOT)
    svc = AutoNudgeService(base_dir=home / "nudges")
    join_loop_jobs(svc, lambda: wakes if scheduling else None)
    return wakes, svc


def _code(wakes: ChatWakes) -> str:
    (job,) = wakes.loops.jobs_of(CHAT)
    return str(job.header).split(":")[1]


@pytest.mark.parametrize(
    ("source", "right", "code"),
    [
        ("dashboard", None, "1"),
        ("mcp-directive", True, "1"),
        ("mcp-directive", wake_rights.LISTED, "2"),
        ("mcp-directive", False, "0"),
    ],
)
@pytest.mark.asyncio
async def test_a_plain_dashboard_arm_runs_on_the_schedule_with_its_setters_right(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    right: Any,
    code: str,
) -> None:
    """The popover's Start (the owner's route) follows the chat; ``monitor_start`` takes
    its turn's right, a listed sender's included, and never more."""
    monkeypatch.setattr(wake_rights, "setter_follows", lambda _slot: right)
    wakes, svc = await _setup(home)
    try:
        with arming(source=source):
            loop = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=300, max_cycles=5)
        assert svc._loops == {} and len(wakes.loops.jobs_of(CHAT)) == 1
        assert svc.get_by_slot(CHAT.tab) == loop and loop.max_cycles == 5
        assert len(loop.id) == 8 and loop.gate is False and loop.monitor is None
        assert _code(wakes) == code
    finally:
        await wakes.stop()


@pytest.mark.parametrize("follows", [True, False])
@pytest.mark.asyncio
async def test_a_workflow_nudge_takes_the_right_of_the_turn_that_started_its_run(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, follows: bool
) -> None:
    wakes, svc = await _setup(home)
    try:
        with arming(source="workflow", follows=follows):
            await svc.add(slot_key=CHAT.tab, message="check", idle_secs=300)
        assert _code(wakes) == ("1" if follows else "0")
    finally:
        await wakes.stop()


@pytest.mark.parametrize(
    "arm",
    [
        {"gate": True},
        {"watch": "work-ledger"},
        {"judge": {"criteria": "x"}},
        {"slot_key": "slack:1234.5678"},
        {"source": None},
    ],
)
@pytest.mark.asyncio
async def test_every_other_arm_stays_on_the_old_engine(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, arm: dict[str, Any]
) -> None:
    wakes, svc = await _setup(home)
    try:
        source = arm.pop("source", "mcp-directive")
        kw: dict[str, Any] = {"slot_key": CHAT.tab, "message": "check", "idle_secs": 300}
        kw.update(arm)
        with arming(source=source):
            loop = await svc.add(**kw)
        assert wakes.loops.jobs_of(None) == [] and svc._loops[loop.id] is loop
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_with_the_schedule_off_a_plain_arm_stays_on_the_old_engine(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    wakes, svc = await _setup(home, scheduling=False)
    try:
        with arming(source="dashboard"):
            loop = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=300)
        assert svc._loops[loop.id] is loop and wakes.loops.jobs_of(None) == []
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_one_loop_per_chat_across_both_engines(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    """An arm that replaces takes the old engine's loop away once the job is stored; a
    create-only arm is refused, as on the old engine."""
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="old", idle_secs=300)
        with arming(source="dashboard"), pytest.raises(MonitorUpdateConflict):
            await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300, replace_existing=False)
        with arming(source="mcp-directive"):
            loop = await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300)
        assert own.id not in svc._loops and [v.id for v in svc.list_all()] == [loop.id]
        with arming(source="mcp-directive"):
            again = await svc.add(slot_key=CHAT.tab, message="newer", idle_secs=300)
        assert [v.id for v in svc.list_all()] == [again.id]
        assert len(wakes.loops.jobs_of(CHAT)) == 1
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_running_plain_loop_is_carried_with_its_id_count_and_deadline(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    """Its old row stays, stopped ``moved_to_schedule`` (an older build shows it paused),
    and no reader here sees it."""
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR, max_cycles=9)
        own.cycle_count = 4
        due = own.next_due_ts
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(lambda: bool(wakes.loops.jobs_of(CHAT)) and not svc._inflight_adds)
        (job,) = wakes.loops.jobs_of(CHAT)
        view = svc.get_by_id(own.id)
        assert view is not None and view.active and view.cycle_count == 4
        assert abs(view.next_due_ts - due) < 1 and view.max_cycles == 9
        assert wakes.loops.row(job.id).legacy_id == own.id
        assert own.stopped_reason == MOVED_REASON and not own.active
        assert [v.id for v in svc.list_all()] == [own.id] and svc.get_by_slot(CHAT.tab) == view
        stored = json.loads((home / "nudges" / "autonudge.json").read_text("utf-8"))
        (row,) = stored["loops"]
        assert (row["active"], row["stopped_reason"]) == (False, MOVED_REASON)
        assert _code(wakes) == "1"
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_carry_tells_the_dashboard_the_loop_runs_last(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    """The old row's stop shares the job's id, so the last frame for that id is the job's:
    an open dashboard shows the carried loop running, not Paused."""
    wakes, svc = await _setup(home)
    try:
        frames: list[tuple[str, Any]] = []
        svc.subscribe(lambda event, loop: frames.append((event, loop)))
        own = await _carried(home, wakes, svc)
        last = [loop for _event, loop in frames if loop is not None and loop.id == own.id][-1]
        assert last.active and last.stopped_reason in ("", None)
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.parametrize("meanwhile", ["cleared", "stopped"])
@pytest.mark.asyncio
async def test_a_carry_sends_no_running_frame_for_a_job_that_ended_meanwhile(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
) -> None:
    """A job cleared or stopped while its row's stop was written: the carry adds no frame
    of its own, so the dashboard keeps the job's last word."""
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
        real_update = svc.update

        async def update(loop_id: str, **kw: Any) -> Any:
            done = await real_update(loop_id, **kw)
            if kw.get("stopped_reason") == MOVED_REASON:
                (job,) = wakes.loops.jobs_of(CHAT)
                if meanwhile == "cleared":
                    await wakes.loops.cancel(job.id)
                else:
                    await wakes.loops.stop(job.id, "manual_stop", saved_first=True)
                ended.append(len(frames))
            return done

        monkeypatch.setattr(svc, "update", update)
        frames: list[tuple[str, Any]] = []
        ended: list[int] = []
        svc.subscribe(lambda event, loop: frames.append((event, loop)))
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(lambda: bool(ended) and not svc._inflight_adds)
        assert all(loop is not None for _event, loop in frames)
        later = [loop for _event, loop in frames[ended[0] :] if loop.id == own.id]
        assert not any(loop.active for loop in later)
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_row_resumed_on_an_older_build_gives_its_job_its_text_and_count(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    """Or a start cut off between the two steps: the job is there, the row runs; the next
    start finishes once, and nothing runs twice."""
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="edited on the old build", idle_secs=HOUR)
        own.cycle_count = 6
        await wakes.loops.add(
            CHAT, "check", HOUR, follows=True, origin="carried", loop_id=own.id, legacy_id=own.id
        )
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(
            lambda: own.stopped_reason == MOVED_REASON and not svc._inflight_adds
        )
        (job,) = wakes.loops.jobs_of(CHAT)
        assert _job(wakes, job.id).message == "edited on the old build"
        assert wakes.loops.wakes(job.id) == 6
    finally:
        svc.stop()
        await wakes.stop()


def test_a_listed_senders_loop_wake_runs_with_that_senders_right(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.channel_host import deliver

    runs: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._run_chat",
        lambda _state, _slot, prompt, **kw: runs.append(kw) or "turn",
    )
    monkeypatch.setattr("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", lambda *_a: "task")
    slot = SimpleNamespace(append=lambda *a, **k: {"meta": {}}, task=None)
    state = SimpleNamespace(run_background_turn=lambda *_a: None, push_slots_update=lambda: None)
    nudge = {"cycle": 1, "loop_id": "ab12cd34", "shown": "x", "trigger": "x"}
    deliver._start_loop_turn(state, slot, "p", nudge, untrusted=False, delivery="d", listed=True)
    deliver._start_loop_turn(state, slot, "p", nudge, untrusted=False, delivery="e")
    assert runs[0].get("_listed_sender") is True and "_listed_sender" not in runs[1]


@pytest.mark.parametrize(
    ("verified", "crew", "listed"),
    [(False, False, True), (True, False, False), (False, True, False)],
)
@pytest.mark.asyncio
async def test_a_listed_senders_loop_wake_delivered_runs_with_that_senders_right(
    monkeypatch: pytest.MonkeyPatch, verified: bool, crew: bool, listed: bool
) -> None:
    """Through ``deliver_to_session``: a trusted wake neither verified nor the chat's own is
    a listed sender's, and its turn takes that sender's right (``_listed_sender``)."""
    import asyncio

    from kiro_crew import crew_pause
    from kiro_crew.channel_host import deliver
    from kiro_crew.scheduling import loops

    slot = SimpleNamespace(
        key=CHAT.tab, is_closing=False, running=False, messages=[], _lock=asyncio.Lock()
    )

    async def resolved(_state: Any, _key: str) -> Any:
        return slot

    async def saved(*_a: Any) -> bool:
        return True

    started: list[dict[str, Any]] = []
    monkeypatch.setattr(deliver, "_resolve_slot", resolved)
    monkeypatch.setattr(deliver, "_saved", saved)
    monkeypatch.setattr(deliver, "_restart_holds", lambda *_a: False)
    monkeypatch.setattr(deliver, "_waiting_work", lambda *_a: False)
    monkeypatch.setattr(deliver, "_idle_slot_admits_drain", lambda *_a: True)
    monkeypatch.setattr(deliver, "_start_loop_turn", lambda *_a, **kw: started.append(kw))
    monkeypatch.setattr(crew_pause, "holds_send", lambda *_a, **_k: False)
    monkeypatch.setattr(loops, "admits", lambda *_a: True)
    nudge = {"cycle": 1, "loop_id": "ab12cd34", "shown": "x", "trigger": "x"}
    assert await deliver.deliver_to_session(
        lambda: SimpleNamespace(),
        CHAT.tab,
        "p",
        lambda _slot: True,
        trusted=True,
        verified=verified,
        crew=crew,
        nudge=nudge,
    )
    assert [kw["listed"] for kw in started] == [listed]


@pytest.mark.parametrize("follows", [True, False])
def test_a_workflow_run_passes_its_starters_right_to_its_nudge(follows: bool) -> None:
    """``RunLaunch.follows_now``, read at the nudge, reaches its authorizer, and its
    authorizer can ask it again while the grant is signed (a teammate removed meanwhile)."""
    import asyncio

    from kiro_crew.workflows.service import WorkflowService

    seen: list[dict[str, Any]] = []

    async def authorizer(**kw: Any) -> None:
        seen.append(kw)

    async def run() -> None:
        svc = object.__new__(WorkflowService)
        svc._nudge_authorizer = authorizer
        svc._nudge_tasks = {}
        svc._nudge_port(
            run_id="r",
            session_key="dashboard:chat-1-111",
            idle_secs=60,
            message="m",
            launch=launch,
        )
        await asyncio.gather(*svc._nudge_tasks["r"])

    launch = SimpleNamespace(follows_now=follows)
    asyncio.run(run())
    assert seen and seen[0].get("follows", False) is follows
    if follows:
        launch.follows_now = False
        assert seen[0]["lends"]() is False


@pytest.mark.asyncio
async def test_a_loop_jobs_quiet_time_is_edited_down_to_the_floor_it_is_armed_with(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    """15 s, as an arm takes; an ordinary schedule or cron job keeps its own minimum."""
    wakes, svc = await _setup(home)
    try:
        with arming(source="dashboard"):
            loop = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=300)
        edited = await svc.update(loop.id, idle_secs=20)
        assert edited is not None and edited.idle_secs == 20
        (job,) = wakes.loops.jobs_of(CHAT)
        assert job.schedule.every_secs == 20
        said = [job.message, quiet.chat_wakes.time_rule(job)]
        assert wake_rights.grant_follows(job.header, CHAT.inbox, job.name, said) is True
        assert wakes.cron is not None
        plain = wakes.cron.add_job("plain", "x", every_secs=3600)
        with pytest.raises(ValueError):
            await wakes.cron.update_job_async(plain.id, every_secs=20)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_old_loop_a_switch_arm_replaced_stays_replaced_while_its_removal_fails(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The arm names the old engine's loop it replaces in its own write: while that loop's
    removal fails, no reader shows it and clearing the new loop fails too, and after a
    restart the settle removes it."""
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="old", idle_secs=300)

        async def full(*_a: Any, **_k: Any) -> bool:
            raise OSError(28, "the service's store is full")

        monkeypatch.setattr(svc, "_remove_unserialized", full)
        with arming(source="mcp-directive"):
            loop = await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300)
        assert own.id in svc._loops and [v.id for v in svc.list_all()] == [loop.id]
        view = svc.get_by_slot(CHAT.tab)
        assert view is not None and view.id == loop.id
        with pytest.raises(OSError):
            await svc.remove(loop.id)
        assert [v.id for v in svc.list_all()] == [loop.id]
    finally:
        svc.stop()
        await wakes.stop()
    again = await _started(SLOT)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        await svc.start()
        assert own.id in svc._loops
        join_loop_jobs(svc, lambda: again, started=True)
        await async_wait_until(lambda: own.id not in svc._loops and not svc._inflight_adds)
        assert [v.id for v in svc.list_all()] == [loop.id]
    finally:
        svc.stop()
        await again.stop()


@pytest.mark.parametrize("stamps", ["equal", "the job's older"])
@pytest.mark.asyncio
async def test_the_settle_keeps_the_loop_whose_arm_wrote_the_replacement_whatever_the_clocks(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    stamps: str,
) -> None:
    """Two arms can share a stamp (a coarse clock), or a clock is set back: the job that
    names the old loop it replaced wins the settle, and the old loop goes."""
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="old", idle_secs=300)

        async def full(*_a: Any, **_k: Any) -> bool:
            raise OSError(28, "the service's store is full")

        monkeypatch.setattr(svc, "_remove_unserialized", full)
        with arming(source="mcp-directive"):
            loop = await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300)
    finally:
        svc.stop()
        await wakes.stop()
    again = await _started(SLOT)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        await svc.start()
        (job,) = again.loops.jobs_of(CHAT)
        svc._loops[own.id].created_ts = job.created_ts + (0.0 if stamps == "equal" else 60.0)
        join_loop_jobs(svc, lambda: again, started=True)
        await async_wait_until(lambda: own.id not in svc._loops and not svc._inflight_adds)
        assert [v.id for v in svc.list_all()] == [loop.id]
        assert [j.id for j in again.loops.jobs_of(CHAT)] == [job.id]
    finally:
        svc.stop()
        await again.stop()


@pytest.mark.asyncio
async def test_with_no_replacement_written_a_tie_keeps_the_old_engines_loop(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    """Neither arm named the other (an old-engine arm that replaced a job before its
    removal landed): equal stamps keep the old engine's loop, as before."""
    wakes = await _started(SLOT)
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        # Gated, so the start's carry leaves it where it is: only the settle decides.
        own = await svc.add(slot_key=CHAT.tab, message="old", idle_secs=300, gate=True)
        await wakes.loops.add(CHAT, "job", 300, follows=True, origin="popover")
        (job,) = wakes.loops.jobs_of(CHAT)
        own.created_ts = job.created_ts
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(lambda: not wakes.loops.jobs_of(CHAT) and not svc._inflight_adds)
        assert [v.id for v in svc.list_all()] == [own.id] and own.active
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_clearing_a_loop_that_replaced_a_job_first_removes_that_job(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old-engine arm replaced a loop job, and neither the job's mark nor its removal
    could be written: clearing the new loop removes that job first, and fails while it
    cannot, so the old job never comes back as the chat's loop."""
    from kiro_crew.cron_service.store import CronStoreBusy
    from kiro_crew.scheduling import loops

    wakes, svc = await _setup(home)
    try:
        with arming(source="dashboard"):
            job_loop = await svc.add(slot_key=CHAT.tab, message="a job", idle_secs=300)
        assert wakes.cron is not None
        real_remove, real_write = wakes.cron.remove_job_async, loops.LoopRows.write

        async def busy(*_a: Any, **_k: Any) -> bool:
            raise CronStoreBusy("busy")

        def full(_self: Any, _text: str) -> None:
            raise OSError(28, "the loop store is full")

        monkeypatch.setattr(wakes.cron, "remove_job_async", busy)
        monkeypatch.setattr(loops.LoopRows, "write", full)
        # No arm source: the old engine's arm, as a gated or channel one is.
        own = await svc.add(slot_key=CHAT.tab, message="old engine", idle_secs=300)
        assert [v.id for v in svc.list_all()] == [own.id]
        with pytest.raises(OSError):
            await svc.remove(own.id)
        assert own.id in svc._loops and [v.id for v in svc.list_all()] == [own.id]
        monkeypatch.setattr(wakes.cron, "remove_job_async", real_remove)
        monkeypatch.setattr(loops.LoopRows, "write", real_write)
        assert await svc.remove(own.id)
        assert wakes.loops.jobs_of(CHAT) == [] and svc.list_all() == []
        assert svc.get_by_id(job_loop.id) is None
    finally:
        svc.stop()
        await wakes.stop()


async def _carried(home: Path, wakes: ChatWakes, svc: AutoNudgeService) -> Any:
    own = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
    join_loop_jobs(svc, lambda: wakes, started=True)
    await async_wait_until(lambda: bool(wakes.loops.jobs_of(CHAT)) and not svc._inflight_adds)
    return own


_REFUSED = {
    "deleted": "This chat was deleted. Nothing was set.",
    "not writable": "this computer cannot keep the loop now. Nothing was set.",
    "too long": "the loop's text is too long for its inbox",
    "stopping": "The gateway is restarting",
}


@pytest.mark.parametrize("cause", list(_REFUSED))
@pytest.mark.parametrize("source", ["dashboard", "mcp-directive", "workflow"])
@pytest.mark.asyncio
async def test_a_refused_loop_job_arm_says_why_and_keeps_the_loop_it_would_replace(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    cause: str,
) -> None:
    """Every way in (the popover, ``monitor_start``, ``ctx.nudge``) gets a refusal its
    authorizer answers with the sentence (``MonitorUpdateConflict``, or the shutdown
    refusal), never a bare ``ValueError``; the old loop stays, running, and still wakes."""
    from kiro_crew.autonudge_service.model import NudgeAdmissionRefused

    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="old", idle_secs=300)
        if cause == "deleted":

            async def gone(_chat: Any) -> bool:
                return False

            monkeypatch.setattr(wakes.reader, "may_send", gone)
        elif cause == "not writable":

            async def full(*_a: Any, **_k: Any) -> Any:
                raise OSError(28, "full")

            monkeypatch.setattr(wakes.loops, "_transact", full)
        elif cause == "too long":
            monkeypatch.setattr("kiro_crew.portable_events.api.EVENT_MAX_BYTES", 64)
        else:
            monkeypatch.setattr(wakes, "_stopping", True)
        expected = NudgeAdmissionRefused if cause == "stopping" else MonitorUpdateConflict
        with arming(source=source, follows=True), pytest.raises(expected) as refused:
            await svc.add(slot_key=CHAT.tab, message="new", idle_secs=300)
        assert _REFUSED[cause] in str(refused.value)
        assert wakes.loops.jobs_of(None) == []
        assert svc._loops[own.id] is own and own.active and own.id in svc._timers
        assert [v.id for v in svc.list_all()] == [own.id]
    finally:
        svc.stop()
        monkeypatch.setattr(wakes, "_stopping", False)
        await wakes.stop()


@pytest.mark.parametrize("source", ["dashboard", "mcp-directive", "workflow"])
@pytest.mark.asyncio
async def test_the_authorizer_answers_a_refused_loop_job_arm_with_its_sentence(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    from unittest.mock import MagicMock

    from kiro_crew import autonudge_authz as authz

    monkeypatch.setattr(
        authz, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **_kw: None)
    )
    wakes, svc = await _setup(home)
    try:

        async def gone(_chat: Any) -> bool:
            return False

        monkeypatch.setattr(wakes.reader, "may_send", gone)
        slot = MagicMock(
            workspace="default", memory_mode="persistent", mode="chat", is_closing=False
        )
        state = SimpleNamespace(_slots={CHAT.tab: slot}, sessions=None, channel_transports={})
        loop, error, status = await authz.authorize_and_add_nudge(
            svc=svc, state=state, slot_key=CHAT.tab, message="new", idle_secs=300, source=source
        )
        assert (loop, error, status) == (None, _REFUSED["deleted"], 409)
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.parametrize("answer", ["an approval answer", "a person's message"])
@pytest.mark.asyncio
async def test_a_carried_loops_hold_ends_with_an_answer_as_an_old_loops_does(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    """The stopped row a carry leaves in the store is no loop: a hold the job takes ends
    with an approval answer or a person's message, as an old loop's hold does."""
    from kiro_crew import autonudge

    wakes, svc = await _setup(home)
    try:
        monkeypatch.setattr(autonudge, "_INSTANCE", svc)
        own = await _carried(home, wakes, svc)
        assert svc._loops[own.id].stopped_reason == MOVED_REASON
        (job,) = wakes.loops.jobs_of(CHAT)
        await wakes.loops.hold(job.id)
        assert wakes.loops.row(job.id).held
        if answer == "an approval answer":
            autonudge.release_approval_hold_for(CHAT.tab, why="answered")
        else:
            svc.notify_user_input(CHAT.tab, human=True)
        await async_wait_until(lambda: not wakes.loops.row(job.id).held)
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_quiet_time_out_of_range_is_clamped_as_the_old_engine_clamps_it(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    wakes, svc = await _setup(home)
    try:
        with arming(source="dashboard"):
            loop = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=10)
        assert loop.idle_secs == 15
        with arming(source="dashboard"):
            loop = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=100_000)
        assert loop.idle_secs == 86400
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_cleared_carried_loop_leaves_no_row_and_no_occupant(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    """Clearing a carried loop drops its stopped old row too, so no create-only or gated arm
    finds it in the way, an older build cannot resume it, and Automations lists nothing."""
    from kiro_crew.automations_inventory import collect

    wakes, svc = await _setup(home)
    try:
        own = await _carried(home, wakes, svc)
        assert await svc.remove(own.id)
        await async_wait_until(lambda: own.id not in svc._loops and not svc._inflight_adds)
        stored = json.loads((home / "nudges" / "autonudge.json").read_text("utf-8"))
        assert stored["loops"] == []
        gated = await svc.add(slot_key=CHAT.tab, message="gated", idle_secs=300, gate=True)
        assert gated.gate and [v.id for v in svc.list_all()] == [gated.id]
    finally:
        svc.stop()
        await wakes.stop()
    report = collect(home / "nudges", home, autonudge_jobs=[])
    loops = next(s for s in report["stores"] if s["source"] == "autonudge")
    assert loops["rows"] == 1  # the gated loop only


@pytest.mark.asyncio
async def test_a_moved_row_holds_no_slot_and_goes_with_the_next_arm(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    """A moved row whose drop did not land is no loop: a gated arm replaces the job and the
    row goes in its save. A create-only structured watch is refused while the job runs."""
    from kiro_crew.autonudge_service import schedule_bridge
    from kiro_crew.monitoring.models import MonitorBudgets

    wakes, svc = await _setup(home)
    try:
        own = await _carried(home, wakes, svc)
        assert schedule_bridge.hidden_own(svc) == [own.id]
        with pytest.raises(MonitorUpdateConflict):
            await svc.add_monitor(
                slot_key=CHAT.tab,
                kind="github_pull_request",
                target="owner/repo#1",
                objective="review_ready",
                cadence_secs=60,
                budgets=MonitorBudgets(),
                replace_existing=False,
            )
        with pytest.raises(MonitorUpdateConflict):
            await svc.add(
                slot_key=CHAT.tab, message="g", idle_secs=300, gate=True, replace_existing=False
            )
        gated = await svc.add(slot_key=CHAT.tab, message="g", idle_secs=300, gate=True)
        await async_wait_until(
            lambda: not wakes.loops.jobs_of(CHAT)
            or all(wakes.loops.retiring(j.id) for j in wakes.loops.jobs_of(CHAT))
        )
        assert own.id not in svc._loops and [v.id for v in svc.list_all()] == [gated.id]
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_loop_its_stop_file_ended_resumes_once_the_file_is_gone(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    stop = home / "STOP"
    wakes, svc = await _setup(home)
    try:
        with arming(source="dashboard"):
            loop = await svc.add(
                slot_key=CHAT.tab, message="c", idle_secs=300, stop_sentinel_path=str(stop)
            )
        (job,) = wakes.loops.jobs_of(CHAT)
        stop.write_text("done", encoding="utf-8")
        await wakes.loops.stop(job.id, "stop_sentinel")
        resumed = await svc.update(loop.id, active=True)
        assert resumed is not None and not resumed.active
        stop.unlink()
        resumed = await svc.update(loop.id, active=True)
        assert resumed is not None and resumed.active
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_carried_loop_keeps_self_armed_only_with_its_trust_record(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As the old engine's fire reads it: the stored bit alone does not vouch."""
    monkeypatch.setattr("kiro_crew.autonudge_selfarm.is_recorded_self_arm", lambda *_a: False)
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="c", idle_secs=HOUR, self_armed=True)
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(lambda: bool(wakes.loops.jobs_of(CHAT)) and not svc._inflight_adds)
        (job,) = wakes.loops.jobs_of(CHAT)
        assert own.self_armed and wakes.loops.row(job.id).self_armed is False
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_removing_a_loop_job_revokes_its_self_arm_record(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    revoked: list[str] = []
    monkeypatch.setattr(AutoNudgeService, "_revoke_self_arm", staticmethod(revoked.append))
    wakes, svc = await _setup(home)
    try:
        with arming(source="dashboard"):
            loop = await svc.add(slot_key=CHAT.tab, message="c", idle_secs=300)
        assert await svc.remove(loop.id)
        assert loop.id in revoked
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.parametrize("fault", ["the stop is not saved", "the row is edited meanwhile"])
@pytest.mark.asyncio
async def test_a_carry_never_leaves_two_engines_waking_or_an_edit_lost(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    """A row whose stop did not land wakes nothing beside its job; a row edited while it was
    copied keeps its edit and stays, and its copy goes."""
    from kiro_crew.autonudge_service import schedule_bridge

    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
        real_update = svc.update

        async def update(loop_id: str, **kw: Any) -> Any:
            if kw.get("stopped_reason") == MOVED_REASON:
                if fault == "the stop is not saved":
                    raise OSError(28, "full")
                await real_update(loop_id, message="edited meanwhile")
            return await real_update(loop_id, **kw)

        monkeypatch.setattr(svc, "update", update)
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(lambda: not svc._inflight_adds)
        if fault == "the stop is not saved":
            assert own.active and schedule_bridge.carried_own(svc, own.id)
            assert [v.id for v in svc.list_all()] == [own.id]  # the job's view
            fired: list[str] = []
            monkeypatch.setattr(svc, "_arm_timer", lambda loop, delay=None: fired.append(loop.id))
            await svc._run_timer_callback(own)
            assert fired == [own.id] and own.cycle_count == 0
        else:
            assert own.active and own.message == "edited meanwhile"
            assert wakes.loops.jobs_of(CHAT) == []
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_directive_loop_has_no_right_its_turn_lost_while_it_was_signed(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = iter([True, False])
    monkeypatch.setattr(wake_rights, "setter_follows", lambda _slot: next(answers, False))
    wakes, svc = await _setup(home)
    try:
        with arming(source="mcp-directive"):
            await svc.add(slot_key=CHAT.tab, message="check", idle_secs=300)
        assert _code(wakes) == "0"
    finally:
        svc.stop()
        await wakes.stop()


async def _carry_with_a_stop_that_fails(
    home: Path, wakes: ChatWakes, svc: AutoNudgeService, monkeypatch: pytest.MonkeyPatch
) -> Any:
    """A carry whose job is stored and whose row's stop is not saved."""
    own = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
    real_update = svc.update

    async def update(loop_id: str, **kw: Any) -> Any:
        if kw.get("stopped_reason") == MOVED_REASON:
            raise OSError(28, "full")
        return await real_update(loop_id, **kw)

    monkeypatch.setattr(svc, "update", update)
    join_loop_jobs(svc, lambda: wakes, started=True)
    await async_wait_until(lambda: bool(wakes.loops.jobs_of(CHAT)) and not svc._inflight_adds)
    monkeypatch.setattr(svc, "update", real_update)
    assert own.active
    return own


@pytest.mark.parametrize("how", ["the popover's Clear", "closing the tab"])
@pytest.mark.asyncio
async def test_clearing_a_loop_whose_carry_did_not_stop_its_row_removes_the_row_too(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    wakes, svc = await _setup(home)
    try:
        own = await _carry_with_a_stop_that_fails(home, wakes, svc, monkeypatch)
        if how == "the popover's Clear":
            assert await svc.remove(own.id, stop_reason="dashboard_delete")
        else:
            assert await svc.remove_by_slot(CHAT.tab) is not None
        await async_wait_until(lambda: not svc._inflight_adds)
        assert own.id not in svc._loops and wakes.loops.jobs_of(CHAT) == []
        assert svc.list_all() == [] and svc.get_by_slot(CHAT.tab) is None
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_edit_after_a_carry_that_did_not_stop_its_row_survives_the_next_start(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row as it was carried was not run again: the next start stops it and copies
    nothing of it over the job's newer text."""
    wakes, svc = await _setup(home)
    try:
        own = await _carry_with_a_stop_that_fails(home, wakes, svc, monkeypatch)
        assert await svc.update(own.id, message="a new goal") is not None
        bridge = next(b for b in svc._bridges if hasattr(b, "carry"))
        await bridge.carry()
        (job,) = wakes.loops.jobs_of(CHAT)
        assert _job(wakes, job.id).message == "a new goal"
        assert own.stopped_reason == MOVED_REASON and not own.active
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_row_resumed_on_an_older_build_gives_its_job_a_fresh_count_too(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    """A Resume there reset its count: the job takes that count, zero included."""
    wakes, svc = await _setup(home)
    try:
        own = await _carried(home, wakes, svc)
        (job,) = wakes.loops.jobs_of(CHAT)
        assert wakes.idle is not None
        wakes.idle.rows[job.id] = {"end": 0.0, "wakes": 9}
        # What an older build's Resume writes: running again, a fresh count.
        own.active, own.stopped_reason, own.cycle_count = True, "", 0
        own.config_generation += 1
        bridge = next(b for b in svc._bridges if hasattr(b, "carry"))
        await bridge.carry()
        assert wakes.loops.wakes(job.id) == 0 and not own.active
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.parametrize("meanwhile", ["an edit", "a wake", "a watch bound"])
@pytest.mark.asyncio
async def test_a_carry_drops_its_copy_when_the_row_changed_and_keeps_its_trust(
    key: None,
    home: Path,
    host: Host,
    chat: Chat,
    tab: Any,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
) -> None:
    """Whatever changed the row while it was copied (a person, a fire, a bound watch), the
    row keeps it and stays, the copy goes, and the row's self-arm record stays."""
    revoked: list[str] = []
    monkeypatch.setattr(AutoNudgeService, "_revoke_self_arm", staticmethod(revoked.append))
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
        real_update = svc.update

        async def update(loop_id: str, **kw: Any) -> Any:
            if kw.get("stopped_reason") == MOVED_REASON:
                if meanwhile == "an edit":
                    own.message = "edited meanwhile"
                elif meanwhile == "a wake":
                    own.cycle_count += 1
                else:
                    own.gate = True
            return await real_update(loop_id, **kw)

        monkeypatch.setattr(svc, "update", update)
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(lambda: not svc._inflight_adds)
        assert own.active and wakes.loops.jobs_of(CHAT) == []
        assert own.id not in revoked
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_loop_waking_now_is_not_carried(
    key: None, home: Path, host: Host, chat: Chat, tab: Any
) -> None:
    wakes, svc = await _setup(home)
    try:
        own = await svc.add(slot_key=CHAT.tab, message="check", idle_secs=HOUR)
        svc._firing.add(own.id)
        join_loop_jobs(svc, lambda: wakes, started=True)
        await async_wait_until(lambda: not svc._inflight_adds)
        assert own.active and wakes.loops.jobs_of(CHAT) == []
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_recarry_whose_stop_fails_is_not_copied_over_the_job_again(
    key: None, home: Path, host: Host, chat: Chat, tab: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row resumed on an older build gives its job its count once: if its stop then fails,
    the next start does not copy it again over the job's own count and text."""
    wakes, svc = await _setup(home)
    try:
        own = await _carried(home, wakes, svc)
        (job,) = wakes.loops.jobs_of(CHAT)
        own.active, own.stopped_reason, own.cycle_count = True, "", 3
        own.config_generation += 1
        real_update = svc.update

        async def full(loop_id: str, **kw: Any) -> Any:
            if kw.get("stopped_reason") == MOVED_REASON:
                raise OSError(28, "full")
            return await real_update(loop_id, **kw)

        bridge = next(b for b in svc._bridges if hasattr(b, "carry"))
        monkeypatch.setattr(svc, "update", full)
        await bridge.carry()
        monkeypatch.setattr(svc, "update", real_update)
        assert own.active and wakes.loops.wakes(job.id) == 3
        assert wakes.idle is not None
        wakes.idle.rows[job.id] = {"end": 0.0, "wakes": 5}
        assert await svc.update(own.id, message="a new goal") is not None
        await bridge.carry()
        assert wakes.loops.wakes(job.id) == 5 and _job(wakes, job.id).message == "a new goal"
        assert not own.active and own.stopped_reason == MOVED_REASON
    finally:
        svc.stop()
        await wakes.stop()
