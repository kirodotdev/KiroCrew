"""Teams dispatcher: a mid-turn message under ``dm_scope = "unified"``.

Under ``unified`` two people's chats share one session key, so the turn running on it
can be answering someone else's conversation. A message from another conversation must
queue and run as its sender's own turn, not be folded into that turn and acknowledged.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from test_teams_commands_dispatch import _Client, _dispatcher, _Sessions

from kiro_crew.messaging.link import (
    DM_SCOPE_PER_CHANNEL_PEER,
    DM_SCOPE_UNIFIED,
    build_dm_session_key,
)
from kiro_crew.messaging.queue_receipt import STEER_ACK_EMOJI
from kiro_crew.messaging.turn_places import TurnPlaces
from kiro_crew.teams.client import TeamsInbound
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
        # The pipeline's order: the renderer starts, the turn takes the session and
        # binds its provider, and the renderer closes before the session goes back.
        await turn.renderer.on_turn_start()
        turn.bind_provider(provider)
        if started.is_set():
            await turn.renderer.close()
            return  # a later message's own turn, on a key u1's turn does not hold
        sessions.held = turn.session_key
        started.set()
        await await_until(finish, what="u1's turn released")
        await turn.renderer.close()
        sessions.held = None

    async def _permitted(_c: Any, **_kw: Any) -> bool:
        return True

    monkeypatch.setattr("kiro_crew.teams.transport_dispatch.drive_turn", _fake_drive)
    monkeypatch.setattr("kiro_crew.teams.transport_dispatch.inbound_permitted", _permitted)
    d = _dispatcher(client, sessions)
    d.cfg.messaging.dm_scope = scope
    d.cfg.teams.owner_id = "u1@example.com"  # only the owner's message steers
    d._allowed_emails = frozenset({"u1@example.com", "u2@example.com"})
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


class TestTurnPlaces:
    def test_a_turn_releases_only_its_own_record(self) -> None:
        key = build_dm_session_key("teams", "a", "u1", dm_scope=DM_SCOPE_UNIFIED)
        provider = object()
        first, later = _answering(True), _answering(True)
        records = TurnPlaces()
        records.hold(key, first, "C1", provider)
        records.hold(key, later, "C2", provider)

        records.release(key, first)

        # The later turn's record survives the earlier turn's release.
        assert records.steers(key, "C2", provider)
        assert not records.steers(key, "C1", provider)
        records.release(key, later)
        # No record on a unified key: the turn may be anyone's.
        assert not records.steers(key, "C2", provider)

    def test_a_record_a_reset_replaced_counts_as_none(self) -> None:
        unified = build_dm_session_key("teams", "a", "u1", dm_scope=DM_SCOPE_UNIFIED)
        per_peer = build_dm_session_key("teams", "a", "u1", dm_scope=DM_SCOPE_PER_CHANNEL_PEER)
        records = TurnPlaces()
        for key in (unified, per_peer):
            records.hold(key, _answering(True), "C1", object())

        replaced_by = object()
        assert not records.steers(unified, "C1", replaced_by)
        assert records.steers(per_peer, "C1", replaced_by)

    def test_a_record_whose_turn_stopped_answering_counts_as_none(self) -> None:
        unified = build_dm_session_key("teams", "a", "u1", dm_scope=DM_SCOPE_UNIFIED)
        per_peer = build_dm_session_key("teams", "a", "u1", dm_scope=DM_SCOPE_PER_CHANNEL_PEER)
        provider = object()
        records = TurnPlaces()
        for key in (unified, per_peer):
            records.hold(key, _answering(False), "C1", provider)

        # The turn gave the session back; whoever holds it now may be anyone on a
        # unified key, and is this conversation's own on any other key.
        assert not records.steers(unified, "C1", provider)
        assert records.steers(per_peer, "C1", provider)


def _answering(value: bool) -> Callable[[], bool]:
    """A turn token: a new callable each time, saying whether its turn still answers."""
    return lambda: value
