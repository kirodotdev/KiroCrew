"""How the live voice tells of a task whose chat was closed: done only when it was seen to finish.

The gateway, its chats and the voice's tools are those of ``test_live_voice_tasks``.
"""

from __future__ import annotations

import json

import pytest
import test_live_voice_tasks as voice

from kiro_crew.dashboard import live_voice_tasks as mod
from kiro_crew.testing.wait import async_wait_until

crew = voice.crew
pytestmark = pytest.mark.asyncio


async def test_what_was_told_as_finished_is_so_once_its_chat_is_closed(crew: voice._Desk) -> None:
    """Also when only a tool saw it finish, before the voice looked by itself."""
    task_id, slot = await crew.created()
    crew.engine.go.set()
    await async_wait_until(lambda: not slot.running)
    assert (await crew.call("get_task_status", task_id=task_id))["state"] == mod.FINISHED
    del crew.state._slots[slot.key]
    assert json.loads((await crew.desk.look())[0].text)["state"] == mod.CLOSED


async def test_a_follow_up_closed_before_its_end_is_not_told_as_done(crew: voice._Desk) -> None:
    """What was finished is the work before it."""
    task_id, slot = await crew.created()
    crew.engine.go.set()
    await async_wait_until(lambda: not slot.running)
    await crew.desk.look()
    assert crew.state_of(task_id) == mod.FINISHED
    crew.engine.go.clear()
    answer = await crew.call("send_message", "and a list", task_id=task_id, message="A list.")
    assert answer["state"] == "passed on, not done yet"
    del crew.state._slots[slot.key]
    told = json.loads((await crew.desk.look())[0].text)["state"]
    assert told == "closed, and nothing shows that it was finished"


async def test_a_task_that_finished_stays_so_when_a_later_chat_of_the_panel_takes_a_new_one(
    crew: voice._Desk,
) -> None:
    first, slot = await crew.created("Open Notes.", in_my_apps=True)
    crew.engine.go.set()
    await async_wait_until(lambda: not slot.running)
    await crew.desk.look()
    crew.book.tasks[first].identity = "the conversation that was there before"
    assert crew.state_of(first) == mod.CLOSED
    second, same = await crew.created("Open Mail.", in_my_apps=True)
    assert same is slot, "the panel goes on in the chat it shows"
    assert [crew.state_of(task) for task in (first, second)] == [mod.CLOSED, mod.RUNNING]


@pytest.mark.parametrize("finished", [True, False])
async def test_a_task_closed_before_its_end_is_not_told_as_done(
    crew: voice._Desk, finished: bool
) -> None:
    """The model said "The git push is finished" of a task that was told as "closed"."""
    task_id, slot = await crew.created()
    if finished:
        crew.engine.go.set()
        await async_wait_until(lambda: not slot.running)
    await crew.desk.look()
    del crew.state._slots[slot.key]
    told = json.loads((await crew.desk.look())[0].text)["state"]
    assert told == (mod.CLOSED if finished else "closed, and nothing shows that it was finished")
    assert not await crew.desk.look(), "once"
    assert crew.desk.states()[0]["state"] == told, "also in what the next conversation gets"
    for tool in ("get_task_status", "cancel_task"):
        assert (await crew.call(tool, "cancel it", task_id=task_id))["state"] == told
    assert crew.desk.shown()[0]["state"] == mod.CLOSED, "the page has a word of its own"
