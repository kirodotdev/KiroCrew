"""Webex: a message sent while the conversation compacts is queued, not steered.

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
from webex_dispatch_helpers import (
    _EMAIL,
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _dispatcher,
    _inbound,
)

from kiro_crew.messaging.queue_drain import reset_drains
from kiro_crew.testing.wait import async_wait_until, await_until
from kiro_crew.webex.transport_dispatch import WebexDispatcher, _route_of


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

    async def compact(self, *_focus: str) -> None:
        self.running.set()
        await self.finish.wait()


class _Permit(FakeSessions):
    """``try_acquire`` takes the session and ``release`` gives it back, as the permit does."""

    async def try_acquire(self, key: Any) -> bool:
        self._busy = await super().try_acquire(key)
        return self._busy

    def release(self, key: Any) -> None:
        super().release(key)
        self._busy = False


def _setup(sessions: FakeSessions) -> tuple[WebexDispatcher, Any, FakeClient, list[str]]:
    """The dispatcher, its own ``handle_message``, its client, and what the drain replays."""
    client = FakeClient()
    d = _dispatcher(sessions, FakeCtx(), client)
    handle = d.handle_message
    replayed: list[str] = []

    async def _replay(inbound: Any, **_kw: Any) -> None:
        replayed.append(inbound.text)

    d.handle_message = _replay  # type: ignore[method-assign]  # the drain's replay
    return d, handle, client, replayed


def _folded(client: FakeClient) -> list[str]:
    return [m for _room, m in client.sent if "Folded" in m]


def _queued(sessions: FakeSessions) -> list[str]:
    return [text for _ts, text, _kw in sessions.queued]


@pytest.mark.asyncio
async def test_a_message_during_compact_is_queued_and_answered_after_it() -> None:
    provider = _HeldCompact()
    sessions = _Permit(provider)
    d, handle, client, replayed = _setup(sessions)
    compact = asyncio.create_task(handle(_inbound("/compact")))
    try:
        await await_until(provider.running, what="the /compact prompt to start")
        await handle(_inbound("what next?"))

        assert provider.steered == [], "steered into the /compact prompt"
        assert _folded(client) == []
        assert _queued(sessions) == ["what next?"]
    finally:
        provider.finish.set()
        await await_until(compact, what="the /compact turn to end")

    await async_wait_until(lambda: replayed, describe=lambda: (sessions.queued, client.sent))
    assert replayed == ["what next?"], "answered once the compaction gave the session back"


@pytest.mark.asyncio
async def test_a_message_during_the_hard_threshold_compaction_is_queued() -> None:
    provider = _HeldCompact()
    sessions = _Permit(provider, ctx_pct=96.0)
    d, handle, client, replayed = _setup(sessions)
    sessions._busy = True  # the answered turn still holds the session for its notice
    inbound = _inbound("hello")
    gen = d._conv.current_gen(_route_of(inbound))
    notice = asyncio.create_task(
        d._maybe_notice(inbound, d._session_key(_EMAIL), provider, gen=gen)
    )
    try:
        await await_until(provider.running, what="the hard-threshold compaction to start")
        await handle(_inbound("and then?"))

        assert provider.steered == [], "steered into the hard-threshold compaction"
        assert _folded(client) == []
        assert _queued(sessions) == ["and then?"]
    finally:
        provider.finish.set()
        await await_until(notice, what="the hard-threshold compaction to end")
        sessions._busy = False  # the turn gives the session back

    await async_wait_until(lambda: replayed, describe=lambda: (sessions.queued, client.sent))
    assert replayed == ["and then?"], "answered once the turn gave the session back"


@pytest.mark.asyncio
async def test_a_message_during_automatic_compaction_is_queued(monkeypatch: Any) -> None:
    provider = FakeProvider([])
    sessions = FakeSessions(provider)
    sessions._busy = True
    # Crew's own compaction holds the session.
    monkeypatch.setattr(sessions, "is_compacting", lambda _key: True, raising=False)
    client = FakeClient()
    d = _dispatcher(sessions, FakeCtx(), client)

    await d.handle_message(_inbound("and this?"))

    assert provider.steered == [], "steered into the automatic compaction"
    assert _folded(client) == []
    assert _queued(sessions) == ["and this?"]


@pytest.mark.asyncio
async def test_after_compact_a_message_during_an_ordinary_turn_steers() -> None:
    provider = FakeProvider([])
    sessions = _Permit(provider)
    client = FakeClient()
    d = _dispatcher(sessions, FakeCtx(), client)
    await d.handle_message(_inbound("/compact"))
    assert client.sent[-1][1] == "🗜️ Context compacted."
    sessions._busy = True  # an ordinary turn now holds the session

    await d.handle_message(_inbound("and also this"))

    assert provider.steered == ["and also this"]
    assert _folded(client) == ["⏳ Folded into the reply in progress."]
    assert sessions.queued == []
