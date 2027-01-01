"""The live voice's "stop everything" and "go on" where a request of the desktop panel waits, the
panel's next chat beside a conversation, and what the voice leaves out of a reply it tells.

The gateway, its chats and the voice's tools are those of ``test_live_voice_tasks``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
import test_live_voice_tasks as voice

from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import desktop_chat_defaults, desktop_next_chat
from kiro_crew.dashboard import live_voice_tasks as mod
from kiro_crew.dashboard import ready_worker
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.testing.wait import async_wait_until

crew = voice.crew
pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("ours", [True, False], ids=["behind_a_task", "behind_the_persons_own"])
async def test_stop_everything_keeps_a_request_that_waits_with_no_run_going_on(
    crew: voice._Desk, ours: bool
) -> None:
    if ours:
        await crew.created("Open Notes.", in_my_apps=True)
        before = crew.agent.current_slot()
    else:
        before = await voice._own_request(crew)
    body = {"new": True, "send_id": "desktop-next", "waits": True}
    asked = await crew.desk._route("POST", f"{panel.PATH}/ask", body)
    assert asked["waits"] is True  # its words are not there yet, so it starts nothing
    crew.engine.go.set()
    await async_wait_until(lambda: not before.running)
    await async_wait_until(lambda: not crew.agent.hold.snapshot().turn_open)
    answer = await crew.desk.stop_all()
    assert "still_running" not in answer and crew.agent.hold.snapshot().state == "paused"
    answer = await crew.call("resume_task", task_id="all")
    assert {"task_id": "the panel", "state": mod.RUNNING} in answer["tasks"]
    assert crew.agent.hold.snapshot().state == "idle" and len(crew.agent.line) == 1


async def test_stop_everything_leaves_a_question_open_and_keeps_what_waits_behind_it(
    crew: voice._Desk,
) -> None:
    task_id, slot = await crew.created("Open Notes.", in_my_apps=True)
    crew.state.mark_question_pending(slot.key, blocking=True, card_id="q1")
    body = {"new": True, "send_id": "desktop-next", "waits": True}
    assert (await crew.desk._route("POST", f"{panel.PATH}/ask", body))["waits"] is True
    await crew.desk.stop_all()
    assert crew.state_of(task_id) == mod.QUESTION
    assert crew.agent.hold.snapshot().state == "running"
    assert crew.agent.line.pauses == mod.REASON_VOICE and not crew.agent.line._may_start()
    answer = await crew.call("resume_task", task_id="all")
    assert answer["tasks"] == [{"task_id": "the panel", "state": mod.RUNNING}]
    assert crew.agent.line.pauses == ""


@pytest.mark.parametrize("ours", [True, False], ids=["behind_a_task", "behind_the_persons_own"])
async def test_stop_everything_reaches_a_request_that_waits_for_the_end_of_a_stop(
    crew: voice._Desk, ours: bool
) -> None:
    if ours:
        await crew.created("Open Notes.", in_my_apps=True)
    else:
        await voice._own_request(crew)
    body = {"new": True, "send_id": "desktop-next", "waits": True}
    assert (await crew.desk._route("POST", f"{panel.PATH}/ask", body))["waits"] is True
    crew.agent.hold.stop(ending=True)  # the person, in the panel: its helpers still end
    await crew.desk.stop_all()
    assert crew.agent.line.pauses == mod.REASON_VOICE
    answer = await crew.call("resume_task", task_id="all")
    assert {"task_id": "the panel", "state": mod.RUNNING} in answer["tasks"]
    assert crew.agent.line.pauses == "" and len(crew.agent.line) == 1


@pytest.mark.parametrize("note", ["[STEERING steer-1a: also the footer]", "[STEERING steer-1a: al"])
async def test_the_note_on_a_message_sent_into_a_turn_is_not_told(
    crew: voice._Desk, note: str
) -> None:
    """The voice reads the end of a reply aloud, and its own messages make agents write such notes."""
    slot, _ = crew.chat("one")
    slot.append("user", "x", "msg msg-u")
    slot.append("assistant", f"The link is fixed.\n\n{note}", "msg msg-a")
    await crew.call("list_tasks")
    status = await crew.call("get_task_status", task_id="session 1")
    assert status["outside_text"] == "The link is fixed."


async def test_new_beside_a_conversation_makes_the_chat_of_its_next_request(
    crew: voice._Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The panel starts its next chat as New is chosen (``desktop_next_chat``). The voice hears
    nothing of it, its task goes on in its own chat, and its next new chat is that one."""
    starts: list[Any] = []

    def start(_state: Any, slot: Any, **_how: Any) -> Any:
        starts.append(slot)
        return asyncio.get_running_loop().create_future()

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.schedule_eager_spawn", start)
    monkeypatch.setattr(ready_worker, "prestarts_on", lambda: True)
    monkeypatch.setattr(panel, "_computer_use_on", lambda: True)
    basis = (1, KiroCrewConfig())
    monkeypatch.setattr(desktop_chat_defaults, "basis", lambda: basis)

    async def new_is_chosen() -> Any:
        await desktop_next_chat.prepare(crew.agent, crew.desk._request, crew.agent.summons)
        return starts[-1]

    ahead = await new_is_chosen()  # and its session is still starting
    assert (await crew.call("list_tasks"))["other_sessions"] == []
    first, slot = await crew.created("Open Notes.", in_my_apps=True)
    assert slot is ahead and crew.agent.current_slot() is slot and not crew.state._ready_workers

    ahead = await new_is_chosen()
    assert ahead is not slot and crew.agent.current_slot() is slot
    assert crew.state_of(first) == mod.RUNNING
    assert (await crew.call("list_tasks"))["other_sessions"] == []
    crew.engine.go.set()
    await async_wait_until(lambda: crew.state_of(first) == mod.FINISHED)
    slot.memory_mode = "incognito"  # the voice may not go on there, so it needs a new chat
    _, slot = await crew.created("Open Mail.", in_my_apps=True)
    assert slot is ahead and len(starts) == 2 and crew.agent.next_chat is None


# ── a step of the voice's own ──


def _at_work(crew: voice._Desk) -> Any:
    """The voice's hands, with a run for what the person just asked."""
    hands = crew.desk.hands
    hands.person_speaks()
    hands._begin(hands.wish(time.monotonic()))
    return hands


async def test_a_stop_from_before_the_wish_that_comes_late_leaves_its_step(
    crew: voice._Desk,
) -> None:
    before = int(time.time() * 1000) - 2000
    _at_work(crew)
    for pressed, state in ((before, "running"), (before + 9000, "stopped")):
        path = f"{panel.PATH}/stop?pressed={pressed}"
        stop = crew.desk._request.clone(method="POST", rel_url=path)
        assert (await panel.api_desktop_agent_stop(stop)).status == 200
        assert crew.agent.hold.snapshot().state == state


async def test_the_voices_stop_of_its_own_step_leaves_an_ask_that_is_being_read(
    crew: voice._Desk,
) -> None:
    hands, made = _at_work(crew), time.time()
    hands.halt()
    run = crew.agent.hold.snapshot()
    assert run.state == "stopped" and run.pressed < made, "the ask compares the two"


@pytest.mark.parametrize("waits", [True, False])
async def test_a_pause_of_the_voices_step_holds_what_waits_behind_it(
    crew: voice._Desk, waits: bool
) -> None:
    hands = _at_work(crew)
    if waits:
        body = {"new": True, "send_id": "desktop-next", "waits": True}
        asked = await crew.desk._route("POST", f"{panel.PATH}/ask", body)
        slot = crew.state.get_slot(asked["slot"])
        await crew.desk._send(slot, "Open Mail.", steer=False, send_id="desktop-next")
    crew.agent.hold.pause()  # right after the step
    hands._over(crew.agent.hold.snapshot().run_id)
    assert crew.agent.hold.snapshot().state == ("paused" if waits else "idle")
    assert crew.agent.line._may_start() is not waits and crew.engine.prompts == []
    if waits:
        await crew.desk._route("POST", f"{panel.PATH}/resume", {})
        await async_wait_until(lambda: len(crew.engine.prompts) == 1)
