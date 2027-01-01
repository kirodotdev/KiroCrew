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


@pytest.mark.parametrize("finished", [True, False])
async def test_a_follow_up_closed_before_its_end_is_told_apart_from_the_work_before_it(
    crew: voice._Desk, finished: bool
) -> None:
    """The model said "the link is not fixed" of a link that was, once a follow-up was cut off."""
    task_id, slot = await crew.created()
    if finished:
        crew.engine.go.set()
        await async_wait_until(lambda: not slot.running)
        await crew.desk.look()
        assert crew.state_of(task_id) == mod.FINISHED
        crew.engine.go.clear()
    for more in ("A list.", "And a table."):  # the second one is sent while the first is at work
        answer = await crew.call("send_message", "and that", task_id=task_id, message=more)
        assert answer["state"] == "passed on, not done yet"
    del crew.state._slots[slot.key]
    told = json.loads((await crew.desk.look())[0].text)["state"]
    assert ("The earlier work on it was finished." in told) is finished
    assert ("is stopped, as its chat was closed" in told) is finished
    assert told.endswith("nothing shows that it was finished")
    assert crew.desk.states()[0]["state"] == told


@pytest.mark.parametrize("end", [mod.FAILED, mod.STOPPED])
async def test_a_follow_up_that_ended_by_itself_is_not_told_as_ended_by_the_close(
    crew: voice._Desk, end: str
) -> None:
    task_id, slot = await crew.created()
    crew.engine.go.set()
    await async_wait_until(lambda: not slot.running)
    if end == mod.STOPPED:
        crew.engine.go.clear()
    before = len(crew.engine.prompts)
    await crew.call("send_message", "and a list", task_id=task_id, message="A list.")
    await async_wait_until(lambda: len(crew.engine.prompts) > before)
    if end == mod.STOPPED:
        await crew.call("cancel_task", "cancel that", task_id=task_id)
    else:
        await async_wait_until(lambda: not slot.running)
        slot.append("assistant", "No room.", "msg msg-a", meta={"ending": "not-done"})
    await crew.desk.look()
    assert crew.state_of(task_id) == end
    chat = crew.state._slots.pop(slot.key)
    told = json.loads((await crew.desk.look())[0].text)["state"]
    assert told.startswith("The earlier work on it was finished. ")
    assert told.endswith(f"ended before its chat was closed: {end}")

    crew.state._slots[slot.key] = chat
    crew.engine.go.clear()  # one more request, and that one is cut off by the close
    await crew.call("send_message", "a table then", task_id=task_id, message="A table.")
    del crew.state._slots[slot.key]
    told = json.loads((await crew.desk.look())[0].text)["state"]
    assert told == "closed, and nothing shows that it was finished", "the list was not finished"


async def test_a_follow_up_that_finished_leaves_nothing_open(crew: voice._Desk) -> None:
    task_id, slot = await crew.created()
    crew.engine.go.set()
    await async_wait_until(lambda: not slot.running)
    before = len(crew.engine.prompts)
    await crew.call("send_message", "and a list", task_id=task_id, message="A list.")
    await async_wait_until(lambda: len(crew.engine.prompts) > before and not slot.running)
    assert crew.state_of(task_id) == mod.FINISHED
    del crew.state._slots[slot.key]
    assert json.loads((await crew.desk.look())[0].text)["state"] == mod.CLOSED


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
