"""Teams dispatcher: a mid-turn message under ``dm_scope = "unified"``.

Under ``unified`` two people's chats share one session key, so the turn running on it
can be answering someone else's conversation. A message from another conversation must
queue and run as its sender's own turn, not be folded into that turn and acknowledged.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_teams_commands_dispatch import _Client, _dispatcher, _Sessions

from kiro_crew.messaging.link import (
    DM_SCOPE_PER_CHANNEL_PEER,
    DM_SCOPE_UNIFIED,
    build_dm_session_key,
)
from kiro_crew.messaging.queue_receipt import STEER_ACK_EMOJI
from kiro_crew.teams.client import TeamsInbound
from kiro_crew.teams.turn_conversations import TurnConversations
from kiro_crew.testing.wait import await_until

_SVC = "https://smba.trafficmanager.net/teams"


class _Provider:
    supports_steer = True

    def __init__(self) -> None:
        self.steered: list[str] = []
        self.work_scratch_dir = ""

    def has_active_turn(self) -> bool:
        return True

    async def steer(self, text: str, *, origin: str = "user") -> bool:
        self.steered.append(text)
        return True


class _HeldSessions(_Sessions):
    """Only the key u1's turn holds is busy, so a message on any other key runs its own turn."""

    def __init__(self, provider: _Provider) -> None:
        super().__init__(busy=True)
        self._provider = provider
        self.held: str | None = None

    def is_busy(self, key: Any) -> bool:
        return key == self.held

    def get_provider(self, key: Any) -> Any:
        return self._provider


def _from(email: str, conversation: str, activity: str, text: str) -> TeamsInbound:
    return TeamsInbound(
        conversation_id=conversation,
        conversation_type="personal",
        service_url=_SVC,
        text=text,
        user_email=email,
        resolved_identity=email,
        activity_id=activity,
    )


async def _run(monkeypatch: Any, scope: str) -> tuple[Any, ...]:
    """u1's turn holds the session; u2 then u1 each send a message."""
    started = asyncio.Event()
    finish = asyncio.Event()
    provider = _Provider()
    sessions = _HeldSessions(provider)
    client = _Client()

    async def _fake_drive(turn: Any, **kw: Any) -> None:
        turn.bind_provider(provider)
        if started.is_set():
            return  # a later message's own turn, on a key u1's turn does not hold
        sessions.held = turn.session_key
        started.set()
        await await_until(finish, what="u1's turn released")
        sessions.held = None

    async def _permitted(_c: Any, **_kw: Any) -> bool:
        return True

    monkeypatch.setattr("kiro_crew.teams.transport_dispatch.drive_turn", _fake_drive)
    monkeypatch.setattr("kiro_crew.teams.transport_dispatch.inbound_permitted", _permitted)
    d = _dispatcher(client, sessions)
    d.cfg.messaging.dm_scope = scope
    d._live_cfg = lambda: d.cfg  # type: ignore[method-assign]
    d._drain_queue = _noop  # type: ignore[method-assign]
    turn = asyncio.ensure_future(d.handle_message(_from("u1@example.com", "C1", "a1", "long job")))
    try:
        await await_until(started, what="u1's turn running")
        await d.handle_message(_from("u2@example.com", "C2", "a2", "hello from u2"))
        await d.handle_message(_from("u1@example.com", "C1", "a3", "and from u1"))
    finally:
        finish.set()
    await await_until(turn, what="u1's turn ending")
    return provider, sessions, client


async def _noop(*_a: Any, **_k: Any) -> None:
    return None


class TestMidTurnSharedKey:
    @pytest.mark.asyncio
    async def test_another_chats_message_is_queued_not_steered(self, monkeypatch: Any) -> None:
        provider, sessions, client = await _run(monkeypatch, DM_SCOPE_UNIFIED)

        assert provider.steered == ["and from u1"]
        queued = [text for q in sessions.queues.values() for _ts, text, _kw in q]
        assert queued == ["hello from u2"]
        # Only the sender whose message was folded in is told so; u2 gets the queue
        # receipt in their own turn instead.
        assert len([m for m in client.sent if m.startswith(STEER_ACK_EMOJI)]) == 1

    @pytest.mark.asyncio
    async def test_a_per_peer_key_still_steers_into_its_own_turn(self, monkeypatch: Any) -> None:
        provider, sessions, _client = await _run(monkeypatch, DM_SCOPE_PER_CHANNEL_PEER)

        # Separate keys: u2's message runs as its own turn on its own key, and u1's
        # follow-up on u1's key is steered into u1's turn as before.
        assert provider.steered == ["and from u1"]
        assert sessions.queues == {}


class TestTurnConversations:
    def test_a_turn_releases_only_its_own_record(self) -> None:
        key = build_dm_session_key("teams", "a", "u1", dm_scope=DM_SCOPE_UNIFIED)
        provider = object()
        first, later = object(), object()
        records = TurnConversations()
        records.hold(key, first, _from("u1@example.com", "C1", "a1", "x"), provider)
        records.hold(key, later, _from("u2@example.com", "C2", "a2", "y"), provider)

        records.release(key, first)

        # The later turn's record survives the earlier turn's release.
        assert records.steers(key, _from("u2@example.com", "C2", "a3", "z"), provider)
        assert not records.steers(key, _from("u1@example.com", "C1", "a4", "z"), provider)
        records.release(key, later)
        # No record on a unified key: the turn may be anyone's.
        assert not records.steers(key, _from("u2@example.com", "C2", "a5", "z"), provider)

    def test_a_record_a_reset_replaced_counts_as_none(self) -> None:
        unified = build_dm_session_key("teams", "a", "u1", dm_scope=DM_SCOPE_UNIFIED)
        per_peer = build_dm_session_key("teams", "a", "u1", dm_scope=DM_SCOPE_PER_CHANNEL_PEER)
        records = TurnConversations()
        for key in (unified, per_peer):
            records.hold(key, object(), _from("u1@example.com", "C1", "a1", "x"), object())

        replaced_by = object()
        message = _from("u1@example.com", "C1", "a2", "y")
        assert not records.steers(unified, message, replaced_by)
        assert records.steers(per_peer, message, replaced_by)
