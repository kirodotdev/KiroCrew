"""Regenerate refuses a reply whose turn a wake or a sub-agent result opened.

A monitor or AutoNudge cycle writes a ``nudge`` row (``session_deliver.write_origin_row``)
and a sub-agent completion drained on an idle chat writes a ``subagent`` row; each
opens a turn with no ``user`` row of its own. Re-running the person's request above
such a row would arm every row after it as the previous reply, and the swap would
remove them from the chat and the transcript. The press is refused as for a reply to
a cron notification (``automated_turn_reply``): nothing re-runs, nothing is removed.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_regenerate_cov80_helpers import _client, state_fixture  # noqa: F401

from kiro_crew.constants import SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard import session_deliver
from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history
from kiro_crew.dashboard.chat_turn.file_changes import _note_reply_row
from kiro_crew.dashboard.chat_turn.queue_drain import _start_next_queued_turn
from kiro_crew.dashboard.chat_turn.regenerate_swap import settle_regenerate

_REQUEST = "watch PR 812 and tell me when CI is green"
_NEW_REPLY = "regenerated reply"


def _wake(slot, cycle: int, **extra_meta) -> None:
    session_deliver.write_origin_row(
        slot,
        f"[AutoNudge cycle {cycle}] check PR 812 CI",
        session_deliver.automation(cycle, "loop-pr-812"),
        extra_meta=extra_meta or None,
    )


async def _press(state, slot):
    """POST regenerate; a stubbed turn writes one reply and settles like a turn end."""
    prompts: list[str] = []

    async def _turn(_state, _slot, message, **_kw):
        prompts.append(message)
        _note_reply_row(slot, slot.append("assistant", _NEW_REPLY))
        await settle_regenerate(state, slot)

    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=AsyncMock(side_effect=_turn)):
        async with _client(state) as client:
            resp = await client.post(f"/api/chat/slots/{slot.key}/regenerate")
            body = await resp.json()
            if slot.task is not None:
                await asyncio.wait_for(asyncio.shield(slot.task), timeout=30)
    return resp.status, body.get("code"), prompts


def _texts(rows) -> list[str]:
    return [m.get("content") for m in rows]


def _on_disk(state, slot) -> list[str]:
    return _texts(state.conversation_log.read_messages(_history_key_for(slot.key)))


async def _assert_refused_and_kept(state, slot) -> None:
    before = _texts(slot.messages)
    status, code, prompts = await _press(state, slot)
    assert prompts == [], "an earlier request was re-run for a reply to an automated turn"
    assert _texts(slot.messages) == before
    assert _on_disk(state, slot) == before
    assert (status, code) == (400, "automated_turn_reply")


@pytest.mark.asyncio
@pytest.mark.parametrize("cycles", [1, 3])
async def test_reply_to_a_monitor_wake_is_refused(state, cycles) -> None:
    slot = state.get_or_create_slot("wake")
    slot.append("user", _REQUEST)
    slot.append("assistant", "Watching PR 812.")
    for n in range(1, cycles + 1):
        _wake(slot, n)
        slot.append("assistant", f"Cycle {n}: CI still running.")
    await _assert_refused_and_kept(state, slot)


@pytest.mark.asyncio
async def test_reply_followed_by_an_unanswered_wake_is_refused(state) -> None:
    slot = state.get_or_create_slot("trailing")
    slot.append("user", _REQUEST)
    slot.append("assistant", "Watching PR 812.")
    _wake(slot, 1)
    await _assert_refused_and_kept(state, slot)


@pytest.mark.asyncio
async def test_reply_to_a_drained_subagent_result_is_refused(state) -> None:
    slot = state.get_or_create_slot("sub")
    slot.append("user", "spawn a sub-agent to find the flaky test")
    slot.append("assistant", "Started sub-agent a1.")
    slot.drain()
    slot.queue_append(f"{SUBAGENT_COMPLETION_PREFIX}\nAgent `a1` completed\n\ntest_upload_retry")

    def _no_turn(_state, _slot, coro):
        coro.close()
        return MagicMock()

    with patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", side_effect=_no_turn):
        assert await _start_next_queued_turn(state, slot) is True
    slot.task = None
    slot.append("assistant", "The flaky test is test_upload_retry.")
    assert [m["role"] for m in slot.messages] == ["user", "assistant", "subagent", "assistant"]
    await _assert_refused_and_kept(state, slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("steered_wake", [False, True])
async def test_the_persons_own_turn_still_regenerates(state, steered_wake) -> None:
    """A wake steered into a running turn opens no turn, so the press re-runs the request."""
    slot = state.get_or_create_slot(f"own-{steered_wake}")
    slot.append("user", _REQUEST)
    if steered_wake:
        slot.append("assistant", "Checking PR 812.")
        _wake(slot, 1, steer=True)
    slot.append("assistant", "Watching PR 812.")
    status, _code, prompts = await _press(state, slot)
    assert (status, prompts) == (200, [_REQUEST])
    assert _texts(slot.messages) == [_REQUEST, _NEW_REPLY]
