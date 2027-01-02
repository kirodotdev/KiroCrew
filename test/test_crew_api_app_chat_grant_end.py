"""What waits in an app's chat when its grant runs out or is paused while a turn runs
(``crew_api_app_chats.settle_if_stopped``): the queue drain settles the chat before it
takes any message, so none is taken only to be refused.

``crew`` and ``grants`` are ``test_crew_api_app_chats``'s: a real dashboard state, turn
runner and routes, and a stand-in grant record.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_crew_api_app_chats import (  # noqa: F401 - the fixtures
    PAUSED_SAID,
    _app_sends,
    _made,
    _owner_turn,
    crew,
    grants,
)

from kiro_crew.dashboard import crew_api_app_chats
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.slot_queue_repository import (
    RESTORED_SEND_CHOSEN_KEY,
    is_held_queue_entry,
)
from kiro_crew.testing.wait import async_wait_until


async def _turn_ends(made: Any, slot: Any) -> None:
    """The running turn ends and its queue drain has run."""
    task = slot.task
    made.engine.go.set()
    await async_wait_until(lambda: task.done() and not slot.running)
    await async_wait_until(lambda: slot.task is None or slot.task.done())


async def _owner_queues(made: Any, slot: Any) -> None:
    """The owner types a message in the dashboard while the turn runs: it waits."""
    from test_crew_api_app_chats import _owner_types

    await _owner_types(made, slot, "owner waits")
    await async_wait_until(lambda: any(e["content"] == "owner waits" for e in slot._queue))


def _waiting(slot: Any) -> list[tuple[str, bool]]:
    return [(entry["content"], is_held_queue_entry(entry)) for entry in slot._queue]


@pytest.mark.asyncio
async def test_a_grant_that_runs_out_keeps_the_owners_message_held_across_a_restart(
    crew, grants, monkeypatch, tmp_path_factory  # noqa: F811
) -> None:
    grants.memory = "read_write"
    slot, chat = await _made(crew)
    await _owner_turn(crew, slot)
    await _app_sends(crew, chat, "app waits", when_busy="queue")
    await _owner_queues(crew, slot)
    grants.status[crew_api_app_chats.door_grant(slot)] = la.EXPIRED
    await _turn_ends(crew, slot)
    # Neither ran: the app's is taken back, the owner's waits for the owner, held.
    assert not any("waits" in prompt for prompt in crew.engine.prompts)
    assert _waiting(slot) == [("owner waits", True)]
    # The drain saved the queue before it showed it.
    assert not slot.queue_persist_pending
    # A restart finds the owner's message there.
    await asyncio.to_thread(crew.state._persist_open_slots)
    left = tmp_path_factory.mktemp("left") / "data"
    crew.leave(left)
    crew.restart(left, monkeypatch)
    from kiro_crew.config.paths import config_dir
    from kiro_crew.dashboard.chat import restore_open_slots

    listed = await asyncio.to_thread((left / "open_slots.json").read_text)
    await asyncio.to_thread((config_dir() / "open_slots.json").write_text, listed)
    await asyncio.to_thread(restore_open_slots, crew.state)
    kept = crew.state._slots.get(slot.key)
    assert kept is not None and _waiting(kept) == [("owner waits", True)]
    kept._queue.clear()


@pytest.mark.asyncio
async def test_after_a_resume_the_held_messages_run_only_when_sent(
    crew, grants  # noqa: F811
) -> None:
    from test_crew_api_app_chats import AS_APP, RUN_QUEUED_PATH, _at, _call

    from kiro_crew.dashboard.chat_runner import _start_next_queued_turn

    slot, chat = await _made(crew)
    await _owner_turn(crew, slot)
    app = await _app_sends(crew, chat, "app waits", when_busy="queue")
    await _owner_queues(crew, slot)
    grant = crew_api_app_chats.door_grant(slot)
    grants.status[grant] = la.PAUSED
    await _turn_ends(crew, slot)
    grants.status[grant] = la.ACTIVE
    # Nothing runs them by itself: a drain after the resume takes neither.
    assert not await _start_next_queued_turn(crew.state, slot)
    assert _waiting(slot) == [("app waits", True), ("owner waits", True)]
    # The app runs its own with its run route.
    crew.engine.go.clear()
    path = _at(RUN_QUEUED_PATH, chat, message_id=app["id"])
    started = await _call(crew, "POST", path, {}, status=202, headers=AS_APP)
    assert started["status"] == "started"
    await async_wait_until(lambda: any("app waits" in p for p in crew.engine.prompts))
    await _turn_ends(crew, slot)
    # The owner sends theirs from the card (Run now marks it chosen).
    held = slot._queue[0]
    held[RESTORED_SEND_CHOSEN_KEY] = True
    assert await _start_next_queued_turn(crew.state, slot, required_queue_id=held["id"])
    await async_wait_until(lambda: any("owner waits" in p for p in crew.engine.prompts))
    await crew.settle(slot)


@pytest.mark.asyncio
async def test_a_pause_holds_what_waits_and_a_resume_finds_it_all_there(
    crew, grants  # noqa: F811
) -> None:
    slot, chat = await _made(crew)
    await _owner_turn(crew, slot)
    await _app_sends(crew, chat, "app waits", when_busy="queue")
    await _owner_queues(crew, slot)
    grant = crew_api_app_chats.door_grant(slot)
    # The app chose its message to run next; the pause holds it all the same.
    slot._queue[0][RESTORED_SEND_CHOSEN_KEY] = True
    grants.status[grant] = la.PAUSED
    await _turn_ends(crew, slot)
    assert not any("waits" in prompt for prompt in crew.engine.prompts)
    assert _waiting(slot) == [("app waits", True), ("owner waits", True)]
    # Settling again changes nothing; after the resume both still wait.
    await crew_api_app_chats.settle_if_stopped(crew.state, slot)
    grants.status[grant] = la.ACTIVE
    await crew_api_app_chats.settle_if_stopped(crew.state, slot)
    assert _waiting(slot) == [("app waits", True), ("owner waits", True)]
    # Paused again, then it runs out: the app's held message is taken back.
    grants.status[grant] = la.EXPIRED
    await crew_api_app_chats.settle_if_stopped(crew.state, slot)
    assert _waiting(slot) == [("owner waits", True)]
    slot._queue.clear()


@pytest.mark.asyncio
async def test_after_a_run_out_the_owners_new_message_says_why_and_what_waits_stays(
    crew, grants  # noqa: F811
) -> None:
    from test_crew_api_app_chats import _owner_types

    slot, _chat = await _made(crew)
    await _owner_turn(crew, slot)
    await _owner_queues(crew, slot)
    grants.status[crew_api_app_chats.door_grant(slot)] = la.EXPIRED
    await _turn_ends(crew, slot)
    await _owner_types(crew, slot, "owner types")
    await async_wait_until(
        lambda: crew_api_app_chats.REVOKED_TURN_REFUSAL
        in [row.get("content") for row in slot.messages]
    )
    assert not any("owner types" in prompt for prompt in crew.engine.prompts)
    assert _waiting(slot) == [("owner waits", True)]
    slot._queue.clear()


@pytest.mark.asyncio
async def test_while_the_grant_record_cannot_be_read_the_drain_takes_nothing(
    crew, grants, monkeypatch  # noqa: F811
) -> None:
    slot, _chat = await _made(crew)
    await _owner_turn(crew, slot)
    await _owner_queues(crew, slot)

    def unreadable(_grant: str) -> str:
        raise OSError("record unreadable")

    monkeypatch.setattr(crew_api_app_chats, "grant_stop", unreadable)
    await _turn_ends(crew, slot)
    assert not any("owner waits" in prompt for prompt in crew.engine.prompts)
    assert [entry["content"] for entry in slot._queue] == ["owner waits"]
    slot._queue.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "said"),
    [
        (la.REVOKED, crew_api_app_chats.REVOKED_TURN_REFUSAL),
        (la.EXPIRED, crew_api_app_chats.REVOKED_TURN_REFUSAL),
        (la.PAUSED, PAUSED_SAID),
    ],
)
async def test_the_owner_sending_a_held_message_keeps_it_and_is_told_why(
    crew, grants, status, said  # noqa: F811
) -> None:
    from kiro_crew.dashboard.chat_runner import _start_next_queued_turn

    slot, _chat = await _made(crew)
    await _owner_turn(crew, slot)
    await _owner_queues(crew, slot)
    grants.status[crew_api_app_chats.door_grant(slot)] = status
    await _turn_ends(crew, slot)
    held = slot._queue[0]
    # The owner presses send on the held card (``turn_stop``'s Run now marks it chosen).
    held[RESTORED_SEND_CHOSEN_KEY] = True
    assert not await _start_next_queued_turn(crew.state, slot, required_queue_id=held["id"])
    assert not any("owner waits" in prompt for prompt in crew.engine.prompts)
    assert _waiting(slot) == [("owner waits", True)]
    assert said in [row.get("content") for row in slot.messages]
    slot._queue.clear()


@pytest.mark.asyncio
async def test_a_held_message_chosen_while_a_turn_runs_stays_and_the_owner_is_told_why(
    crew, grants  # noqa: F811
) -> None:
    slot, _chat = await _made(crew)
    await _owner_turn(crew, slot)
    await _owner_queues(crew, slot)
    grants.status[crew_api_app_chats.door_grant(slot)] = la.EXPIRED
    # Run now on the card while the turn runs marks it chosen; the turn's end drains.
    slot._queue[0][RESTORED_SEND_CHOSEN_KEY] = True
    await _turn_ends(crew, slot)
    assert not any("owner waits" in prompt for prompt in crew.engine.prompts)
    assert _waiting(slot) == [("owner waits", True)]
    told = [row.get("content") for row in slot.messages]
    assert told.count(crew_api_app_chats.REVOKED_TURN_REFUSAL) == 1
    slot._queue.clear()
