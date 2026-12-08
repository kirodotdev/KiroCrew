"""A rewind that discards a queued cross-session send tells the sending session.

``session_send`` into a busy chat answers ``started: False`` ("queued, it will run
later") and stamps the queue entry with the sender (``send_origin_meta``). Every
deliberate discard of such an entry writes a notice to the sender
(``notify_send_origin_discarded``): a person's Cancel on the card, a hard stop,
an edit-resend's put-back withdrawal. ``POST /api/chat/slots/{slot}/rewind``
(the dashboard's Edit on a past message) discards the whole queue as part of the
suffix it cuts, and must report each stamped entry the same way, or the sending
Bot keeps believing its message will run.

The entry is queued through the real ``enqueue_or_run_prompt`` while the target's
turn runs, and stays queued after that turn ends, as a chat whose sub-agents are
still working holds a queued message. Counts notices, never time.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard.session_control import SESSION_SEND_QUEUED_META, send_origin_meta
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture(autouse=True)
def _mock_run_chat(_floor_monkeypatch):
    run_chat_mock = AsyncMock(return_value=None)
    _floor_monkeypatch.setattr("kiro_crew.dashboard.chat_rewind._run_chat", run_chat_mock)
    return run_chat_mock


def _populate(state):
    target = state.get_or_create_slot("src")
    target.title = "Worker"
    target._titled = True
    target.append("user", "first question", "msg msg-u", ts="2026-05-21T16:00:00Z")
    target.append("assistant", "first answer", "msg msg-a", ts="2026-05-21T16:00:01Z")
    target.append("user", "second question", "msg msg-u", ts="2026-05-21T16:00:02Z")
    target.append("assistant", "second answer", "msg msg-a", ts="2026-05-21T16:00:03Z")
    target.drain()
    sender = state.get_or_create_slot("bot")
    sender._tab_id = sender._tab_id or "tab-bot-1"
    sender.drain()
    return target, sender


async def _queue_peer_send(state, target, sender_key, text):
    """Queue *text* from *sender_key* the way session_send's queue arm does."""
    loop = asyncio.get_running_loop()
    running = loop.create_future()
    target.task = running  # the target's turn is running: the send queues
    assert target.running

    async def _never(*_a, **_k):  # the run arm is not taken while running
        raise AssertionError("the send should have queued")

    started = target.enqueue_or_run_prompt(
        text,
        _never,
        state,
        extra_meta={**send_origin_meta(state, sender_key), SESSION_SEND_QUEUED_META: True},
    )
    assert started is False
    # The turn ends; the entry stays queued (held while sub-agents work).
    running.cancel()
    target.task = None
    assert not target.running
    assert target.queue_depth == 1
    await _queue_written(target)


async def _queue_written(target):
    """Wait on the signal: the queue's own durable write has settled."""
    await async_wait_until(
        lambda: not target._queue_persist_inflight,
        describe=lambda: "the queued send's durable write is still in flight",
    )


def _discard_notices(sender, target_key):
    return [
        m
        for m in sender.messages
        if m.get("role") == "notice"
        and f"Message you sent to {target_key}" in str(m.get("content", ""))
        and "will not run" in str(m.get("content", ""))
    ]


class TestRewindReportsDiscardedPeerSend:
    @pytest.mark.asyncio
    async def test_held_behind_running_sub_agents_then_rewound(self, tmp_path, monkeypatch):
        """The realistic path: the drain holds the peer send for the children, the
        person edits an earlier message (the swap keeps the children), the send is
        discarded, and its sender is told."""
        from kiro_crew.dashboard.chat_turn.queue_drain import _start_next_queued_turn

        state = _make_state(tmp_path)
        target, sender = _populate(state)
        state.sessions._session_map.get = MagicMock(return_value="")
        state.subagents = MagicMock()
        state.subagents.running_agents_for = MagicMock(return_value=[{"id": "child-1"}])
        await _queue_peer_send(state, target, "bot", "please also update the changelog")

        # The turn's end drain: a peer's message waits for the wave.
        assert await _start_next_queued_turn(state, target) is False
        assert target.queue_depth == 1 and not target.running
        await _queue_written(target)

        async def _attached(state, slot, session_key, operation):
            return True

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_utils_completion.subagents_attached_async", _attached
        )
        state.sessions.swap_conversation = AsyncMock(return_value="swapped")
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/src/rewind",
                json={"at_message_index": 2, "content": "second question, reworded"},
            )
            assert resp.status == 200, await resp.text()

        state.sessions.swap_conversation.assert_awaited_once()
        assert target.queue_depth == 0
        assert len(_discard_notices(sender, "src")) == 1, sender.messages
        if target.task:
            target.task.cancel()

    @pytest.mark.asyncio
    async def test_the_sender_is_told_its_queued_message_will_not_run(self, tmp_path):
        state = _make_state(tmp_path)
        target, sender = _populate(state)
        state.sessions._session_map.get = MagicMock(return_value="")
        await _queue_peer_send(state, target, "bot", "please also update the changelog")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/src/rewind",
                json={"at_message_index": 2, "content": "second question, reworded"},
            )
            assert resp.status == 200, await resp.text()

        # The rewind discarded the queued send, as documented.
        assert target.queue_depth == 0
        notices = _discard_notices(sender, "src")
        assert len(notices) == 1, (
            "the sending session holds a 'queued, will run later' receipt and was "
            f"never told the rewind discarded it: sender rows={sender.messages!r}"
        )
        assert "please also update the changelog" in notices[0]["content"]
        if target.task:
            target.task.cancel()

    @pytest.mark.asyncio
    async def test_a_persons_own_queued_card_writes_no_sender_notice(self, tmp_path):
        """No stamp, no sender: the person's own queued text is not reported anywhere."""
        state = _make_state(tmp_path)
        target, sender = _populate(state)
        state.sessions._session_map.get = MagicMock(return_value="")
        target.queue_append("my own queued follow-up")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/src/rewind",
                json={"at_message_index": 2, "content": "second question, reworded"},
            )
            assert resp.status == 200, await resp.text()

        assert target.queue_depth == 0
        assert _discard_notices(sender, "src") == []
        if target.task:
            target.task.cancel()

    @pytest.mark.asyncio
    async def test_a_refused_rewind_reports_nothing_and_keeps_the_send(self, tmp_path):
        """Nothing is discarded when the rewind is refused, so nothing is reported."""
        state = _make_state(tmp_path)
        target, sender = _populate(state)
        state.sessions._session_map.get = MagicMock(return_value="")
        await _queue_peer_send(state, target, "bot", "please also update the changelog")
        state.sessions.discard_conversation = AsyncMock(return_value=False)  # busy session

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/src/rewind",
                json={"at_message_index": 2, "content": "second question, reworded"},
            )
            assert resp.status == 409, await resp.text()

        assert target.queue_depth == 1
        assert _discard_notices(sender, "src") == []
        if target.task:
            target.task.cancel()
