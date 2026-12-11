"""A Bot chat send steered into the running reply keeps its paste blocks and knowledge mark.

A Bot's chat sends every message through ``responsive_chat.accept``. While the Bot is
answering, the send is steered into that reply (``_steer_first`` ->
``chat_delivery.steer_into_running_turn``), which writes the person's user row itself.
A dispatched send's row keeps the send's ``meta.pastes`` (the composer's
``[ Paste #N ]`` blocks) and its knowledge mark, and a queued send's row keeps both
through its queue entry. The steered row, the ``steer_push`` frame other tabs draw it
from, and the entry a teardown requeue writes must keep them too, or another tab,
another device or a reload shows the whole pasted text as if it were typed.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from test_responsive_chat import _busy
from test_responsive_chat import fixture as responsive_fixture  # noqa: F401  (registers it)

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import responsive_chat as rc
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PASTED = "| a | b |\n| - | - |\n| 1 | 2 |"
_BLOCK = {"id": "p1", "seq": 1, "lines": 3, "content": _PASTED}
_MARK = {"len": 40, "hash": "1abc2de"}
_MESSAGE = f"{_PASTED}\nwhich row is larger?"


def _send_meta() -> dict:
    return {"sendId": "s-paste-1", "pastes": [dict(_BLOCK)], "knowledge": {"envelope": dict(_MARK)}}


@pytest.fixture
def env(responsive_fixture):  # noqa: F811  (the shared fixture, by its imported name)
    state, slot, request, *_ = responsive_fixture
    state.broadcast_ws = MagicMock()
    return state, slot, request


def _answering(slot) -> list[str]:
    """The Bot is mid-reply on a client that takes steers; returns what it was sent."""
    _busy(slot)
    wires: list[str] = []

    async def steer(message, **_kwargs):
        wires.append(message)
        return True

    slot._acp_client.supports_steer = True
    slot._acp_client.steer = steer
    return wires


def _frames(state, kind: str) -> list[dict]:
    return [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == kind]


async def _drop_grace(slot) -> None:
    """Stop the steer's grace timer, so no timer outlives the test."""
    grace = rc.turn_state(slot).grace
    if grace is not None:
        grace.cancel()
        await asyncio.gather(grace, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_steered_send_keeps_its_paste_blocks_and_knowledge_mark(env):
    state, slot, request = env
    wires = _answering(slot)

    response = await asyncio.wait_for(
        rc.accept(request, slot, _MESSAGE, _send_meta()), FALLBACK_TIMEOUT_SECS
    )

    assert b'"steered": true' in response.body, "precondition: the send took the steer arm"
    assert len(wires) == 1
    (row,) = [m for m in slot.messages if (m.get("meta") or {}).get("steer")]
    assert row["meta"].get("pastes") == [_BLOCK], "the steered row lost the paste blocks"
    assert row["meta"].get("knowledgeEnvelope") == _MARK, "the steered row lost the mark"
    (push,) = _frames(state, "steer_push")
    assert (push.get("meta") or {}).get("pastes") == [_BLOCK], "the frame lost the blocks"
    assert (push.get("meta") or {}).get("knowledgeEnvelope") == _MARK
    await _drop_grace(slot)
    slot.task.cancel()


@pytest.mark.asyncio
async def test_a_steer_the_reply_never_read_keeps_its_paste_blocks_on_the_drained_row(
    env, monkeypatch
):
    state, slot, request = env
    _answering(slot)
    await asyncio.wait_for(rc.accept(request, slot, _MESSAGE, _send_meta()), FALLBACK_TIMEOUT_SECS)

    # The reply ends before the engine reads the steer: its teardown requeues it.
    chat_runner._requeue_unconsumed_steers(state, slot)
    (entry,) = slot._queue
    assert entry["meta"].get("pastes") == [_BLOCK], "the requeued entry lost the blocks"
    assert entry["meta"].get("knowledgeEnvelope") == _MARK

    async def run(*_args, **_kwargs):
        return None

    monkeypatch.setattr(chat_runner, "_run_chat", run)
    await _drop_grace(slot)
    slot.task.cancel()
    slot.task = None
    assert await chat_runner._start_next_queued_turn(state, slot)
    await asyncio.wait_for(slot.task, timeout=FALLBACK_TIMEOUT_SECS)
    (row,) = [
        m
        for m in slot.messages
        if m.get("role") == "user"
        and m.get("content") == _MESSAGE
        and (m.get("meta") or {}).get("steerState") != "superseded"
    ]
    assert row["meta"].get("pastes") == [_BLOCK], "the drained row lost the paste blocks"
