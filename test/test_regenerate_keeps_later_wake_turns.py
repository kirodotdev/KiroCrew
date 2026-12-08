"""Regenerate never re-runs a person's request over the turns that came after it.

A monitor or AutoNudge cycle (a ``nudge`` row, ``session_deliver.write_origin_row``)
and a sub-agent completion drained on an idle chat (a ``subagent`` row, the queue
drain) each open a turn of their own, with no new ``user`` row. Regenerate reads
the newest ``user`` row as the request a reply answers, so re-running it for the
reply to such a wake would arm every row after it as the previous reply: the
agent's first answer, each wake row and each wake's reply. The swap would then
remove them all from the window and the transcript.

The press is refused, as for a reply to a cron or app message
(``automated_turn_reply``), so nothing re-runs and nothing is removed. A plain
Regenerate of the person's own turn replaces its reply.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_regenerate_cov80_helpers import _client, state_fixture  # noqa: F401

from kiro_crew.constants import SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard import chat_runner, session_deliver
from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history
from kiro_crew.dashboard.chat_runner import _start_next_queued_turn

_REQUEST = "watch PR 812 and tell me when CI is green"
_FIRST_REPLY = "Watching PR 812. I'll check every 10 minutes."
_REGENERATED = "Re-armed the watch on PR 812."


def _swallow_turn(_state, _slot, coro):
    """Stand-in for ``spawn_guarded_turn``: the drain writes its row, no turn runs."""
    coro.close()
    return MagicMock()


def _monitor_cycles(slot, cycles: int) -> list[str]:
    """Append *cycles* monitor wakes, each with its reply, as the idle fire writes them."""
    replies = []
    for n in range(1, cycles + 1):
        session_deliver.write_origin_row(
            slot,
            f"[AutoNudge cycle {n}] check PR 812 CI",
            session_deliver.automation(n, "loop-pr-812"),
        )
        reply = f"Cycle {n}: CI still running ({n * 10} of 40 jobs done)."
        slot.append("assistant", reply)
        replies.append(reply)
    return replies


async def _subagent_turn(state, slot) -> str:
    """A sub-agent's completion drained on the idle chat, then its reply."""
    slot.queue_append(
        f"{SUBAGENT_COMPLETION_PREFIX}\nAgent `a1` (kirocrew) completed ✅\n"
        "Task: find the flaky test\n\nIt is test_upload_retry."
    )
    with patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", side_effect=_swallow_turn):
        assert await _start_next_queued_turn(state, slot) is True
    slot.task = None
    reply = "The sub-agent found the flaky test: test_upload_retry."
    slot.append("assistant", reply)
    return reply


async def _press_regenerate(state, slot):
    """POST regenerate; the stubbed turn writes a reply and settles it like a turn end."""
    prompts: list[str] = []

    async def _turn(_state, _slot, message, **_kw):
        prompts.append(message)
        chat_runner._note_reply_row(slot, slot.append("assistant", _REGENERATED))
        await chat_runner.settle_regenerate(state, slot)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=AsyncMock(side_effect=_turn)):
        async with _client(state) as client:
            resp = await client.post(f"/api/chat/slots/{slot.key}/regenerate")
            body = await resp.json()
            if slot.task is not None:
                await asyncio.wait_for(asyncio.shield(slot.task), timeout=30)
    return resp.status, body, prompts


def _contents(rows) -> list[str]:
    return [m.get("content") for m in rows]


def _disk(state, slot) -> list[str]:
    return _contents(state.conversation_log.read_messages(_history_key_for(slot.key)))


@pytest.mark.asyncio
@pytest.mark.parametrize("cycles", [1, 3])
async def test_regenerate_on_a_monitor_wake_reply_keeps_every_cycle(state, cycles) -> None:
    slot = state.get_or_create_slot("s1")
    slot.append("user", _REQUEST)
    slot.append("assistant", _FIRST_REPLY)
    replies = _monitor_cycles(slot, cycles)
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    before = _contents(slot.messages)

    status, body, prompts = await _press_regenerate(state, slot)

    assert _REQUEST not in prompts, "the person's earlier request was re-run for a wake's reply"
    assert (
        _contents(slot.messages) == before
    ), f"the press retired the wake turns: {before} became {_contents(slot.messages)}"
    assert _disk(state, slot) == before
    assert _FIRST_REPLY in _contents(slot.messages)
    assert all(r in _contents(slot.messages) for r in replies)
    assert (status, body.get("code")) == (400, "automated_turn_reply")


@pytest.mark.asyncio
async def test_regenerate_on_a_subagent_result_reply_keeps_the_result(state) -> None:
    slot = state.get_or_create_slot("s2")
    slot.append("user", "spawn a sub-agent to find the flaky test")
    slot.append("assistant", "Started sub-agent a1 on it.")
    slot.drain()
    reply = await _subagent_turn(state, slot)
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    before = _contents(slot.messages)
    assert [m["role"] for m in slot.messages] == ["user", "assistant", "subagent", "assistant"]

    status, body, prompts = await _press_regenerate(state, slot)

    assert (
        "spawn a sub-agent to find the flaky test" not in prompts
    ), "the request was re-run, which spawns the sub-agent again"
    assert (
        _contents(slot.messages) == before
    ), f"the press retired the sub-agent result: {before} became {_contents(slot.messages)}"
    assert _disk(state, slot) == before
    assert reply in _contents(slot.messages)
    assert (status, body.get("code")) == (400, "automated_turn_reply")


@pytest.mark.asyncio
async def test_a_plain_regenerate_still_replaces_the_reply(state) -> None:
    """Control: the person's own turn regenerates and keeps the old reply as a version."""
    slot = state.get_or_create_slot("s3")
    slot.append("user", _REQUEST)
    slot.append("assistant", _FIRST_REPLY)
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)

    status, _body, prompts = await _press_regenerate(state, slot)

    assert status == 200
    assert prompts == [_REQUEST]
    assert _contents(slot.messages) == [_REQUEST, _REGENERATED]
    assert [v["content"] for v in slot.messages[-1]["variants"]] == [_FIRST_REPLY, _REGENERATED]


@pytest.mark.asyncio
async def test_regenerate_keeps_a_wake_row_left_with_no_reply(state) -> None:
    """A wake whose turn wrote no reply still opened a turn after the target reply."""
    slot = state.get_or_create_slot("s4")
    slot.append("user", _REQUEST)
    slot.append("assistant", _FIRST_REPLY)
    session_deliver.write_origin_row(
        slot, "[AutoNudge cycle 1] check PR 812 CI", session_deliver.automation(1, "loop-pr-812")
    )
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    before = _contents(slot.messages)

    status, body, prompts = await _press_regenerate(state, slot)

    assert prompts == [], "the request was re-run, which removes the wake row after it"
    assert _contents(slot.messages) == before
    assert _disk(state, slot) == before
    assert (status, body.get("code")) == (400, "automated_turn_reply")


@pytest.mark.asyncio
async def test_a_wake_steered_into_the_persons_turn_still_regenerates(state) -> None:
    """Control: a wake steered into a running turn opens no turn of its own."""
    slot = state.get_or_create_slot("s5")
    slot.append("user", _REQUEST)
    slot.append("assistant", "Checking PR 812.")
    session_deliver.write_origin_row(
        slot,
        "[AutoNudge cycle 1] check PR 812 CI",
        session_deliver.automation(1, "loop-pr-812"),
        extra_meta={"steer": True},
    )
    slot.append("assistant", _FIRST_REPLY)
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)

    status, _body, prompts = await _press_regenerate(state, slot)

    assert status == 200
    assert prompts == [_REQUEST]
    assert _contents(slot.messages)[-1] == _REGENERATED
