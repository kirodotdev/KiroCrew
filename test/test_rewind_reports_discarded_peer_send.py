"""A rewind that discards a queued ``session_send`` tells the session that sent it.

``session_send`` into a busy chat answers ``started: False`` ("queued, it will run
later") and stamps the queue entry with its sender. The dashboard's Edit on an
earlier message (``POST /api/chat/slots/{slot}/rewind``) discards the queue with
the suffix it cuts. The sender does not read that chat, so its commit must report
each stamped entry it removes through ``notify_send_origin_discarded``, as a queue
card's Cancel does, or the sender keeps believing the message will run.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_runner import _start_next_queued_turn
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture(autouse=True)
def _offline(_floor_monkeypatch):
    """Session control on, its audit inline, and no real replacement turn."""
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    _floor_monkeypatch.setattr(sc, "sel", lambda: MagicMock())
    _floor_monkeypatch.setattr(sc, "_sel_off_loop", lambda write, what: write())
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock(return_value=None)
    )


def _chats(state):
    """A worker chat with two exchanges, and the session that sends to it."""
    worker = state.get_or_create_slot("worker")
    for role, text in (("user", "q1"), ("assistant", "a1"), ("user", "q2"), ("assistant", "a2")):
        worker.append(role, text, f"msg msg-{role[0]}")
    worker.drain()
    state.sessions._session_map.get = MagicMock(return_value="")
    return worker, state.get_or_create_slot("bot")


async def _queue_send(state, sender, worker, text):
    """A ``session_send`` into the worker while its turn runs; then the turn ends."""
    running = MagicMock()
    running.done.return_value = False
    worker.task = running
    out = await sc.send_to_target(
        state, caller_session_key=slot_history_key(sender), target=worker.key, message=text
    )
    assert out["started"] is False
    worker.task = None
    await async_wait_until(
        lambda: not worker._queue_persist_inflight,
        describe=lambda: "the queued send's durable write is still in flight",
    )


async def _rewind(state, worker):
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/worker/rewind", json={"at_message_index": 2, "content": "q2 again"}
        )
        status, body = resp.status, await resp.text()
    if worker.task:  # the replacement turn's dispatch; its run is stubbed
        worker.task.cancel()
    return status, body


def _discard_notices(sender):
    return [
        m["content"]
        for m in sender.messages
        if m.get("role") == "notice" and "will not run" in str(m.get("content"))
    ]


@pytest.mark.asyncio
async def test_a_rewind_tells_the_sender_its_queued_send_will_not_run(tmp_path):
    state = _make_state(tmp_path)
    worker, sender = _chats(state)
    await _queue_send(state, sender, worker, "also update the changelog")

    status, body = await _rewind(state, worker)

    assert status == 200, body
    assert worker.queue_depth == 0
    notices = _discard_notices(sender)
    assert len(notices) == 1, f"the sender was not told: {sender.messages!r}"
    assert "worker" in notices[0]
    assert "also update the changelog" in notices[0]


@pytest.mark.asyncio
async def test_a_send_held_behind_running_sub_agents_is_reported_when_rewound(
    tmp_path, monkeypatch
):
    """The drain keeps a peer's message queued while sub-agents work, and a rewind
    admits such a chat by swapping its conversation."""
    state = _make_state(tmp_path)
    worker, sender = _chats(state)
    state.subagents = MagicMock()
    state.subagents.running_agents_for = MagicMock(return_value=[{"id": "child-1"}])
    await _queue_send(state, sender, worker, "also update the changelog")
    assert await _start_next_queued_turn(state, worker) is False
    assert worker.queue_depth == 1

    async def _attached(*_args):
        return True

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_completion.subagents_attached_async", _attached
    )
    state.sessions.swap_conversation = AsyncMock(return_value="swapped")

    status, body = await _rewind(state, worker)

    assert status == 200, body
    state.sessions.swap_conversation.assert_awaited_once()
    assert worker.queue_depth == 0
    assert len(_discard_notices(sender)) == 1, sender.messages


@pytest.mark.asyncio
async def test_a_rewind_opens_again_the_card_a_queued_answer_was_for(tmp_path, monkeypatch):
    """A decision card's queued answer the rewind drops was never read: its card opens."""
    from kiro_crew.dashboard import decision_cards_busy
    from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_ID_META_KEY

    state = _make_state(tmp_path)
    worker, sender = _chats(state)
    await _queue_send(state, sender, worker, "[Decision card: Which page?] Go with B")
    (entry,) = worker._queue
    entry.setdefault("meta", {})[DECISION_CARD_ID_META_KEY] = "c" * 32
    reopened: list[list] = []
    monkeypatch.setattr(
        decision_cards_busy, "reopen_discarded", lambda st, metas: reopened.append(list(metas))
    )

    status, body = await _rewind(state, worker)

    assert status == 200, body
    assert worker.queue_depth == 0
    assert [[m.get(DECISION_CARD_ID_META_KEY) for m in metas] for metas in reopened] == [["c" * 32]]


@pytest.mark.asyncio
async def test_a_refused_rewind_keeps_the_send_and_reports_nothing(tmp_path):
    state = _make_state(tmp_path)
    worker, sender = _chats(state)
    await _queue_send(state, sender, worker, "also update the changelog")
    state.sessions.discard_conversation = AsyncMock(return_value=False)

    status, body = await _rewind(state, worker)

    assert status == 409, body
    assert worker.queue_depth == 1
    assert _discard_notices(sender) == []
