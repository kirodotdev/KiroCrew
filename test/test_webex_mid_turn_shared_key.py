"""Webex dispatcher: a mid-turn message under ``dm_scope = "unified"``.

Under ``unified`` two people's direct rooms share one session key, so the turn running
on it can be answering someone else's room. A message from another room must queue and
run as its sender's own turn, not be folded into that turn and acknowledged.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from webex_dispatch_helpers import (
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _cfg,
    _dispatcher,
)

from kiro_crew.messaging.link import DM_SCOPE_PER_CHANNEL_PEER, DM_SCOPE_UNIFIED
from kiro_crew.testing.wait import await_until
from kiro_crew.webex.client import WebexInbound

_U1 = "kyle@example.com"
_U2 = "dana@example.com"


class _HeldSessions(FakeSessions):
    """Only the key u1's turn holds is busy, so a message on any other key runs its own turn."""

    held: str | None = None
    turn_key: str | None = None  # the key u1's turn held

    def is_busy(self, key: Any) -> bool:
        return key == self.held


def _direct(email: str, room: str, text: str) -> WebexInbound:
    return WebexInbound(person_email=email, room_id=room, text=text, room_type="direct")


async def _noop(*_a: Any, **_k: Any) -> None:
    return None


async def _run(
    monkeypatch: Any, scope: str, u2_text: str = "hello from u2", *, u1_done: bool = False
) -> tuple[FakeProvider, _HeldSessions, FakeClient, Any]:
    """u1's turn holds the session; u2 then u1 each send a message.

    With *u1_done*, u1's turn has finished answering first and the key is held by a
    turn on the same provider that Webex did not start: the moment between the
    pipeline giving the session back and the dispatcher's own cleanup.
    """
    started = asyncio.Event()
    finish = asyncio.Event()
    provider = FakeProvider([])
    sessions = _HeldSessions(provider)
    client = FakeClient()

    async def _fake_drive(turn: Any, **_kw: Any) -> None:
        # The pipeline's order: the renderer starts, the turn takes the session and
        # binds its provider, and the renderer closes before the session goes back.
        await turn.renderer.on_turn_start()
        turn.bind_provider(provider)
        if started.is_set():
            await turn.renderer.close()
            return  # a later message's own turn, on a key u1's turn does not hold
        sessions.held = sessions.turn_key = turn.session_key
        if u1_done:
            await turn.renderer.close()
        started.set()
        await await_until(finish, what="u1's turn released")
        await turn.renderer.close()
        sessions.held = None

    monkeypatch.setattr("kiro_crew.webex.transport_dispatch.drive_turn", _fake_drive)
    cfg = _cfg()
    cfg.webex.allowed_emails = [_U1, _U2]
    cfg.webex.owner_email = _U1  # only the owner's message steers
    cfg.messaging.dm_scope = scope
    d = _dispatcher(sessions, FakeCtx(), client, cfg=cfg)
    d._drain_queue = _noop  # type: ignore[method-assign]
    turn = asyncio.ensure_future(d.handle_message(_direct(_U1, "ROOM1", "long job")))
    try:
        await await_until(started, what="u1's turn running")
        await d.handle_message(_direct(_U2, "ROOM2", u2_text))
        await d.handle_message(_direct(_U1, "ROOM1", "and from u1"))
    finally:
        finish.set()
    await await_until(turn, what="u1's turn ending")
    return provider, sessions, client, d


class TestMidTurnSharedKey:
    @pytest.mark.asyncio
    async def test_another_rooms_message_is_queued_not_steered(self, monkeypatch: Any) -> None:
        provider, sessions, client, _d = await _run(monkeypatch, DM_SCOPE_UNIFIED)

        assert provider.steered == ["and from u1"]
        assert [text for _ts, text, _kw in sessions.queued] == ["hello from u2"]
        # Only the sender whose message was folded in is told so, in their own room;
        # u2 gets the queue receipt instead and their message runs as their own turn.
        assert [(room, m) for room, m in client.sent if "Folded" in m] == [
            ("ROOM1", "⏳ Folded into the reply in progress.")
        ]

    @pytest.mark.asyncio
    async def test_a_steer_prefix_from_another_room_is_queued_too(self, monkeypatch: Any) -> None:
        provider, sessions, _client, _d = await _run(
            monkeypatch, DM_SCOPE_UNIFIED, u2_text="/steer hello from u2"
        )

        # ``/steer`` forces the steer path, which asks whose room the turn answers in.
        assert provider.steered == ["and from u1"]
        assert [text for _ts, text, _kw in sessions.queued] == ["hello from u2"]

    @pytest.mark.asyncio
    async def test_a_unified_turn_webex_did_not_start_is_not_steered_into(self) -> None:
        # Another channel's or a dashboard turn holds the shared key: Webex has no record
        # of whose it is, so even a message from a room Webex served before queues.
        provider = FakeProvider([])
        sessions = FakeSessions(provider)
        sessions._busy = True
        client = FakeClient()
        cfg = _cfg()
        cfg.messaging.dm_scope = DM_SCOPE_UNIFIED
        d = _dispatcher(sessions, FakeCtx(), client, cfg=cfg)

        await d.handle_message(_direct(_U1, "ROOM1", "later"))

        assert provider.steered == []
        assert [text for _ts, text, _kw in sessions.queued] == ["later"]

    @pytest.mark.asyncio
    async def test_a_finished_turn_leaves_no_record_behind(self, monkeypatch: Any) -> None:
        provider, sessions, _client, d = await _run(monkeypatch, DM_SCOPE_UNIFIED)
        # u1's Webex turn has ended; a turn Webex did not start now holds the same key,
        # so u1's next message must not be steered into it on the old record.
        sessions.held = sessions.turn_key

        await d.handle_message(_direct(_U1, "ROOM1", "after the turn"))

        assert provider.steered == ["and from u1"]
        assert [text for _ts, text, _kw in sessions.queued] == ["hello from u2", "after the turn"]

    @pytest.mark.asyncio
    async def test_a_record_whose_turn_finished_answering_does_not_steer(
        self, monkeypatch: Any
    ) -> None:
        # u1's turn has answered and given the session back, but its record is not yet
        # removed; another channel's turn on the same provider now holds the key.
        provider, sessions, _client, _d = await _run(monkeypatch, DM_SCOPE_UNIFIED, u1_done=True)

        assert provider.steered == []
        assert [text for _ts, text, _kw in sessions.queued] == ["hello from u2", "and from u1"]

    @pytest.mark.asyncio
    async def test_a_per_peer_key_still_steers_into_its_own_turn(self, monkeypatch: Any) -> None:
        provider, sessions, _client, _d = await _run(monkeypatch, DM_SCOPE_PER_CHANNEL_PEER)

        # Separate keys: u2's message runs as its own turn on its own key, and u1's
        # follow-up on u1's key is steered into u1's turn as before.
        assert provider.steered == ["and from u1"]
        assert sessions.queued == []
