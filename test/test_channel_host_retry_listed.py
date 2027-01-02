"""A retried turn of a listed Slack sender gives its wake-ups what the first try's get.

A Bot connected to Slack through its own app runs a listed sender's proven live message
on the chat's Trust, and a wake-up that turn sets follows that Trust too (the recorded
decision on a listed Slack sender's wake-up, under ``docs/decisions/``).
When the turn is retried before it lands (a throttle, a Stop hook's block), the retry
replays the same message in the same gateway run, so it gets the same right and no more:
text that is not that message, someone else's words in the turn (including a drained
context note), and an edit of the queued retry each leave its wake-ups asking.

The harness is ``test_channel_host_owner_turn.py``'s. Every name and id below is made up.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from chat_runner_coverage_helpers import _complete, _permission, _runner_state
from test_channel_host_owner_turn import (
    _LS,
    OTHER,
    _cards,
    _granting,
    _host_delivery,
    _message,
    _script_turns,
)

from kiro_crew.channel_host import wake_rights
from kiro_crew.dashboard import chat_runner, deny_override
from kiro_crew.dashboard.chat_api.pending_context import _enqueue_pending_context
from kiro_crew.dashboard.chat_turn import turn_ledgers
from kiro_crew.testing.wait import async_wait_until


async def _first_try_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, how: str
) -> tuple[Any, list[tuple[object, bool]]]:
    """A listed sender's message on Trust whose first try queues one retry, *how*:
    ``"replay"`` its own text, ``"other text"`` a runner-written prompt, ``"steered"``
    its own text after someone else's words entered the turn, or ``"a note drained"``
    its own text with queued context prepended. What each try's tool call may give
    a wake-up, and whether it followed the chat's mode."""
    state, client = _runner_state(tmp_path)
    slot = _granting(state, "trust", monkeypatch)
    note = "An app wrote this note for the next turn."
    if how == "a note drained":
        from kiro_crew.context import ContextBuilder
        from kiro_crew.memory import MemoryStore
        from kiro_crew.skills import SkillsLoader

        state.context_builder = ContextBuilder(
            memory=MemoryStore(workspace=tmp_path / "ws"),
            skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        )
        assert _enqueue_pending_context(slot, note, "test-app", True, None) is None
    _script_turns(client, [_permission(tool_input=_LS), _complete()], turns=2)
    rights: list[tuple[object, bool]] = []

    async def approved(_request_id: str) -> None:
        rights.append(
            (wake_rights.setter_follows(slot), deny_override.turn_follows_chat_mode(slot))
        )

    client.approve_tool.side_effect = approved
    retried: list[bool] = []

    async def retry_once(turn: Any) -> None:
        if retried:
            return
        retried.append(True)
        text = turn._message_without_merge_cards
        if how == "a note drained":
            assert note in text
            assert note not in turn._current_replay_message["content"]
            assert not slot._pending_context
        if how == "other text":
            text = "Continue where you stopped."
        if how == "steered":
            slot._turn_foreign_steered = True
        turn_ledgers._queue_recovery(turn, 0, text, kind="hook")

    with patch.object(chat_runner, "_turn_stop_hook", new=AsyncMock(side_effect=retry_once)):
        async with _host_delivery(monkeypatch, tmp_path, state, slot) as host_deliver:
            assert await host_deliver(_message(OTHER)) is True
            await async_wait_until(
                lambda: len(rights) == 2 and not slot.running and not slot._queue,
                describe=lambda: f"rights={rights} running={slot.running} queue={slot._queue}",
            )
    return slot, rights


@pytest.mark.asyncio
async def test_a_retry_of_a_listed_sender_s_turn_sets_wake_ups_as_its_first_try_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, rights = await _first_try_retried(tmp_path, monkeypatch, how="replay")
    assert rights == [(wake_rights.LISTED, False)] * 2
    assert _cards(slot) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["other text", "steered", "a note drained"])
async def test_a_retry_that_is_not_the_sender_s_own_turn_sets_wake_ups_that_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    _slot, rights = await _first_try_retried(tmp_path, monkeypatch, how=how)
    assert rights[1] == (False, False)


def test_the_mark_is_kept_in_memory_only_and_a_batch_needs_it_on_every_entry() -> None:
    from kiro_crew.dashboard.slot_queue_repository import (
        LISTED_SENDER_KEY,
        batch_listed_sender,
        durable_queue_entries,
    )

    marked = {"id": "q1", "content": "list the folder", "kind": "", LISTED_SENDER_KEY: True}
    other = {"id": "q2", "content": "and another thing", "kind": ""}
    assert batch_listed_sender([marked]) is True
    assert batch_listed_sender([marked, other]) is False
    assert batch_listed_sender([]) is False
    assert all(LISTED_SENDER_KEY not in entry for entry in durable_queue_entries([marked]))
