"""Three kinds of loop in one chat: the service's own, a loop job on the quiet-time
schedule, and a pull request watch on MCP events.

One chat holds one loop across the service's own store and the schedule
(``schedule_bridge.occupant``); a watch on MCP events sits beside either, as before this
could be seen. Each test holds the rule that both show in every list,
the chat's own (or schedule) loop is the one a slot read and the stop and update tools act
on, their answer names the watch still running, and a second stop reaches the watch.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_quiet_loops as quiet
from test_events_watch_turn_limits import SLOT, _gated_defaults, _World  # noqa: F401
from test_quiet_loops import CHAT, HOUR, Chat, Host, _started

from kiro_crew.autonudge import AutoNudgeService, join_loop_jobs
from kiro_crew.autonudge_service import event_bridge, schedule_bridge
from kiro_crew.dashboard.session_directive_apply import apply_session_directive

key, home, host, chat = quiet.key, quiet.home, quiet.host, quiet.chat


def _slot(key_: str) -> Any:
    return SimpleNamespace(key=key_, _app="")


async def _watch(tmp: Path, svc: AutoNudgeService, slot: str = SLOT) -> tuple[_World, str]:
    world = _World(tmp / "events")
    gated = await world.arm_gated()
    if slot != SLOT:
        row = world.row(gated)
        world.source._events.set_state(gated, {**row["state"], "slot": slot})
    bridge = await event_bridge.bind(svc, world.source)
    assert bridge is not None
    bridge._find = lambda: world.source
    return world, gated


@pytest.mark.asyncio
async def test_an_own_loop_and_a_watch_in_one_chat(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        world, gated = await _watch(home, svc)
        own = await svc.add(slot_key=SLOT, message="check the build", idle_secs=HOUR)
        assert own.id != gated, "an old-engine arm is neither refused nor replacing it"
        assert {loop.id for loop in event_bridge.with_watches(svc)} == {own.id, gated}
        assert {loop.id for loop in svc.list_all()} == {own.id}, "other readers: as before"
        assert svc.get_by_slot(SLOT).id == own.id, "the slot reads the chat's own loop"
        first = await apply_session_directive(
            object(), _slot(SLOT), f"dashboard:{SLOT}", "autonudge_stop", {}
        )
        assert gated in first and "still running" in first
        assert svc.get_by_id(own.id) is None
        assert world.source._events.get(gated) is not None, "the watch was not stopped"
        second = await apply_session_directive(
            object(), _slot(SLOT), f"dashboard:{SLOT}", "autonudge_stop", {}
        )
        assert "still running" not in second
        assert world.source._events.get(gated) is None, "the second stop reached the watch"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_loop_job_and_a_watch_in_one_chat(
    key: None, home: Path, host: Host, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _started()
    svc = AutoNudgeService(base_dir=home / "nudges")
    join_loop_jobs(svc, lambda: wakes)
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        made = await wakes.loops.add(CHAT, "check the build", HOUR, follows=True, max_cycles=5)
        job = str(made["loop_id"])
        world, gated = await _watch(home, svc, slot=CHAT.tab)
        assert {loop.id for loop in event_bridge.with_watches(svc)} == {job, gated}
        assert svc.get_by_slot(CHAT.tab).id == job, "the loop job holds the chat's place"
        # The loop's producers reach the loop job, never the watch beside it.
        assert schedule_bridge.by_slot(svc, CHAT.tab) is schedule_bridge.schedule_of(svc)
        first = await apply_session_directive(
            object(), _slot(CHAT.tab), f"dashboard:{CHAT.tab}", "autonudge_stop", {}
        )
        assert gated in first and "still running" in first
        assert wakes.loops.jobs_of(CHAT) == []
        assert event_bridge.slot_or_watch(svc, CHAT.tab).id == gated, "now its readers show it"
        assert svc.get_by_slot(CHAT.tab) is None, "it holds no place"
        await apply_session_directive(
            object(), _slot(CHAT.tab), f"dashboard:{CHAT.tab}", "autonudge_stop", {}
        )
        assert world.source._events.get(gated) is None
    finally:
        svc.stop()
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_old_engine_answer_is_unchanged_without_a_watch_in_the_chat(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point 7: the same old loop, the same stop, with and without a watch on MCP events
    in another chat: byte for byte the same answer."""
    answers = []
    for with_watch in (False, True):
        svc = AutoNudgeService(base_dir=home / f"nudges-{with_watch}")
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
        try:
            if with_watch:
                await _watch(home / "w", svc, slot="chat-9-999")
            await svc.add(slot_key=SLOT, message="check the build", idle_secs=HOUR)
            update = await apply_session_directive(
                object(),
                _slot(SLOT),
                f"dashboard:{SLOT}",
                "monitor_update",
                {"patch": {"idle_secs": 120}},
            )
            stop = await apply_session_directive(
                object(), _slot(SLOT), f"dashboard:{SLOT}", "autonudge_stop", {}
            )
            nothing = await apply_session_directive(
                object(), _slot(SLOT), f"dashboard:{SLOT}", "autonudge_stop", {}
            )
            answers.append(
                [answer.replace(loop_id, "<id>") for answer in (update, stop, nothing)]
                if (loop_id := update.split()[2])
                else []
            )
        finally:
            svc.stop()
    assert answers[0] == answers[1]


# -- a watch holds no place: every other slot reader answers as before -------------------


@pytest.mark.asyncio
async def test_a_conductors_patrol_still_arms_beside_a_watch(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``conductor_patrol._loop_on`` asks for the loop holding the chat's place: a watch
    beside it, running or stopped by a person, is not one, so the patrol is armed."""
    from kiro_crew import conductor_patrol

    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    monkeypatch.setattr(conductor_patrol, "nudge_slot_for", lambda _state, _key: SLOT)
    try:
        world, gated = await _watch(home, svc)
        assert conductor_patrol._loop_on(object(), "dashboard:x")[1] is None
        assert event_bridge.slot_or_watch(svc, SLOT).id == gated, "its own readers see it"
        typed_world = _World(home / "typed")
        typed = await typed_world.arm_typed()
        svc2 = AutoNudgeService(base_dir=home / "nudges2")
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc2)
        bridge = await event_bridge.bind(svc2, typed_world.source)
        assert bridge is not None
        bridge._find = lambda: typed_world.source
        await bridge.stop_monitor(typed, by_agent=False)
        bridge.changed(typed_world.row(typed))
        assert conductor_patrol._loop_on(object(), "dashboard:x")[1] is None
        assert svc2.list_all() == [] and [v.id for v in event_bridge.with_watches(svc2)] == [typed]
        svc2.stop()
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_the_heartbeat_skip_reads_a_gated_watch_beside_the_chats_own_loop(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``worker_loop_will_fire`` asks the chat's own loop and its gated watch each on
    its own: a loop that will not fire hides no watch, and a typed watch is no clock."""
    from kiro_crew import ledger_wake

    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        world = _World(home / "events")
        await world.arm_gated(max_cycles=5)  # Bounded, as a loop must be to count.
        bridge = await event_bridge.bind(svc, world.source)
        assert bridge is not None
        assert ledger_wake.worker_loop_will_fire(svc, SLOT) is True
        unbounded = await svc.add(slot_key=SLOT, message="check the build", idle_secs=HOUR)
        assert ledger_wake._loop_can_fire(unbounded) is False
        assert ledger_wake.worker_loop_will_fire(svc, SLOT) is True, "the watch still fires"
        assert ledger_wake.worker_looping(svc, SLOT) is False, "other readers: as before"
        # An older running typed watch, the one the popover shows, hides no gated one.
        typed = await world.arm_typed()
        bridge.changed(world.row(typed))
        older = {**world.row(typed)["state"]}
        older["watch"] = {**older["watch"], "created_ts": 0.0}
        world.source._events.set_state(typed, older)
        bridge.changed(world.row(typed))
        assert bridge.by_slot(SLOT).id == typed
        assert ledger_wake.worker_loop_will_fire(svc, SLOT) is True
    finally:
        svc.stop()
    svc2 = AutoNudgeService(base_dir=home / "nudges2")
    try:
        typed_world = _World(home / "typed")
        await typed_world.arm_typed()
        bridge = await event_bridge.bind(svc2, typed_world.source)
        assert bridge is not None
        assert ledger_wake.worker_loop_will_fire(svc2, SLOT) is False, "a typed watch: no"
    finally:
        svc2.stop()


@pytest.mark.asyncio
async def test_an_ended_watch_deleted_by_its_source_leaves_every_list(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``cancel(id)`` of a stopped watch, and the start's delete of one whose chat is gone,
    both go through ``McpSource._end``: the view lets go of it too."""
    svc = AutoNudgeService(base_dir=home / "nudges")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
    try:
        world = _World(home / "typed")
        typed = await world.arm_typed()
        bridge = await event_bridge.bind(svc, world.source)
        assert bridge is not None
        bridge._find = lambda: world.source
        await bridge.stop_monitor(typed, by_agent=True)
        row = world.row(typed)
        assert [v.id for v in event_bridge.with_watches(svc)] == [typed]
        assert await world.source.cancel(row["made_by"], row["to"], typed)
        assert world.source._events.get(typed) is None
        assert event_bridge.with_watches(svc) == [], "no deleted watch stays listed"
        assert event_bridge.slot_or_watch(svc, SLOT) is None
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_closing_a_chat_leaves_its_watch(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A close (``remove_by_slot``) removes the chat's own loop, never its watch on MCP
    events, with or without an own loop there, as before."""
    svc = AutoNudgeService(base_dir=home / "nudges")
    try:
        world, gated = await _watch(home, svc)
        assert await svc.remove_by_slot(SLOT) is None
        assert world.source._events.get(gated) is not None
        own = await svc.add(slot_key=SLOT, message="check the build", idle_secs=HOUR)
        removed = await svc.remove_by_slot(SLOT)
        assert removed is not None and removed.id == own.id
        assert world.source._events.get(gated) is not None
    finally:
        svc.stop()
