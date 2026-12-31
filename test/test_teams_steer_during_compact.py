"""Teams: a message sent while the conversation compacts is queued, not steered.

A compaction runs as a prompt on the session, so the session reads busy and the
provider reports a live turn. A message steered into that prompt is acknowledged and
never answered, because the prompt only compacts. Covered here: a message during the
person's own ``/compact`` gets the queued receipt and is answered once the compaction
gives the session back; a message during the hard-threshold compaction that follows an
answer, and one during Crew's automatic compaction, queue too; and after a ``/compact``
ends, a message during an ordinary turn still steers.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_teams_dispatch import (
    _EMAIL,
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _cfg,
    _inbound,
)

from kiro_crew.messaging.queue_drain import reset_drains
from kiro_crew.messaging.queue_receipt import STEER_ACK_EMOJI
from kiro_crew.teams.transport_dispatch import TeamsDispatcher
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest.fixture(autouse=True)
def _clean_drains():
    """A pending drain retry is process-wide; never inherit or leave one."""
    reset_drains()
    yield
    reset_drains()


class _HeldCompact(FakeProvider):
    """A compaction prompt that runs until the test ends it."""

    def __init__(self) -> None:
        super().__init__([])
        self.running = asyncio.Event()
        self.finish = asyncio.Event()

    async def compact(self) -> None:
        self.running.set()
        await self.finish.wait()


class _Permit(FakeSessions):
    """``try_acquire`` takes the session and ``release`` gives it back, as the permit does."""

    async def try_acquire(self, key) -> bool:
        self._busy = await super().try_acquire(key)
        return self._busy

    def release(self, key) -> None:
        super().release(key)
        self._busy = False


class _Client(FakeClient):
    async def update_message(self, conversation_id, activity_id, content, service_url) -> bool:
        return True


def _dispatcher(sessions: FakeSessions) -> tuple[TeamsDispatcher, _Client]:
    client = _Client()
    d = TeamsDispatcher(
        sessions=sessions, ctx_builder=FakeCtx(), cfg=_cfg(), allowed_emails={_EMAIL}
    )
    d.client = client
    return d, client


def _queued(sessions: FakeSessions) -> list[str]:
    return [text for q in sessions.queues.values() for _ts, text, _kw in q]


def _steer_acks(client: _Client) -> list[str]:
    return [body for _c, body, _s in client.sent if body.startswith(STEER_ACK_EMOJI)]


@pytest.mark.asyncio
async def test_a_message_during_compact_is_queued_and_answered_after_it() -> None:
    provider = _HeldCompact()
    sessions = _Permit(provider)
    d, client = _dispatcher(sessions)
    handle = d.handle_message
    replayed: list[str] = []

    async def _replay(inbound: Any, **_kw: Any) -> None:
        replayed.append(inbound.text)

    d.handle_message = _replay  # type: ignore[method-assign]  # the drain's replay
    compact = asyncio.create_task(handle(_inbound("/compact")))
    try:
        await await_until(provider.running, what="the /compact prompt to start")
        await handle(_inbound("what next?"))

        assert provider.steered == [], "steered into the /compact prompt"
        assert _steer_acks(client) == []
        assert _queued(sessions) == ["what next?"]
    finally:
        provider.finish.set()
        await await_until(compact, what="the /compact turn to end")

    await async_wait_until(lambda: replayed, describe=lambda: (sessions.queues, client.sent))
    assert replayed == ["what next?"], "answered once the compaction gave the session back"


@pytest.mark.asyncio
async def test_a_message_during_the_hard_threshold_compaction_is_queued() -> None:
    provider = _HeldCompact()
    sessions = _Permit(provider, ctx_pct=96.0)
    d, client = _dispatcher(sessions)
    handle = d.handle_message
    replayed: list[str] = []

    async def _replay(inbound: Any, **_kw: Any) -> None:
        replayed.append(inbound.text)

    d.handle_message = _replay  # type: ignore[method-assign]  # the drain's replay
    sessions._busy = True  # the answered turn still holds the session for its notice
    notice = asyncio.create_task(
        d._maybe_notice(
            _inbound("hello"),
            d._session_key(_EMAIL),
            provider,
            gen=d._conv.current_gen(_EMAIL),
        )
    )
    try:
        await await_until(provider.running, what="the hard-threshold compaction to start")
        await handle(_inbound("and then?"))

        assert provider.steered == [], "steered into the hard-threshold compaction"
        assert _steer_acks(client) == []
        assert _queued(sessions) == ["and then?"]
    finally:
        provider.finish.set()
        await await_until(notice, what="the hard-threshold compaction to end")
        sessions._busy = False  # the turn gives the session back

    await async_wait_until(lambda: replayed, describe=lambda: (sessions.queues, client.sent))
    assert replayed == ["and then?"], "answered once the turn gave the session back"


@pytest.mark.asyncio
async def test_a_message_during_automatic_compaction_is_queued(monkeypatch: Any) -> None:
    provider = FakeProvider([])
    sessions = FakeSessions(provider)
    sessions._busy = True
    # Crew's own compaction holds the session.
    monkeypatch.setattr(sessions, "is_compacting", lambda _key: True, raising=False)
    d, client = _dispatcher(sessions)

    await d.handle_message(_inbound("and this?"))

    assert provider.steered == [], "steered into the automatic compaction"
    assert _steer_acks(client) == []
    assert _queued(sessions) == ["and this?"]


@pytest.mark.asyncio
async def test_after_compact_a_message_during_an_ordinary_turn_steers() -> None:
    provider = FakeProvider([])
    sessions = _Permit(provider)
    d, client = _dispatcher(sessions)
    await d.handle_message(_inbound("/compact"))
    assert client.sent[-1][1] == "🗜️ Context compacted."
    sessions._busy = True  # an ordinary turn now holds the session

    await d.handle_message(_inbound("and also this"))

    assert provider.steered == ["and also this"]
    assert len(_steer_acks(client)) == 1
    assert sessions.queues == {}
