"""WhatsApp: a message sent while the conversation compacts is not folded into it.

A compaction runs as a prompt on the session, so the session reads busy and the
provider reports a live turn. A message steered into that prompt gets "Got it,
adding that to this reply." and is never answered, because the prompt only
compacts. This channel queues nothing, so such a message gets the busy receipt
that asks for it again. Covered here: a message during the person's own
``/compact``, during the hard-threshold compaction that follows an answer, and
during Crew's automatic compaction; and after a ``/compact`` ends, a message during
an ordinary turn still folds.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_whatsapp_dispatch import _DM, FakeProvider, FakeSessions, _make, _msg

from kiro_crew.testing.wait import await_until
from kiro_crew.whatsapp.commands import COMPACT_AUTO_TEXT, COMPACTED_TEXT
from kiro_crew.whatsapp.transport_dispatch import BUSY_NOTE, FOLD_NOTE


class _HeldCompact(FakeProvider):
    """A steerable provider whose compaction prompt runs until the test ends it."""

    supports_steer = True

    def __init__(self, reply: str = "answered") -> None:
        super().__init__(reply)
        self.steered: list[str] = []
        self.running = asyncio.Event()
        self.finish = asyncio.Event()

    def has_active_turn(self) -> bool:
        return True

    async def steer(self, text: str, *, origin: str = "user") -> bool:
        self.steered.append(text)
        return True

    async def compact(self, context: str = "") -> None:
        self.compacts += 1
        self.running.set()
        await self.finish.wait()


class _Permit(FakeSessions):
    """The session reads busy from the acquire until ``release``, as the permit does."""

    async def try_acquire(self, key: str) -> bool:
        if self._busy:
            return False
        self._busy = True
        return True

    async def get_or_create(self, key: str, **kwargs: Any) -> Any:
        self._busy = True
        return await super().get_or_create(key, **kwargs)

    def release(self, key: str) -> None:
        super().release(key)
        self._busy = False


def _dispatcher(provider: FakeProvider, **session_kwargs: Any):
    d, _client, _sessions, transport = _make(provider=provider)
    sessions = _Permit(provider=provider, **session_kwargs)
    d.sessions = sessions
    return d, sessions, transport


def _texts(transport: Any) -> list[str]:
    return [text for _jid, text in transport.sent]


@pytest.mark.asyncio
async def test_a_message_during_compact_is_not_folded_into_it() -> None:
    provider = _HeldCompact()
    d, _sessions, transport = _dispatcher(provider)
    compact = asyncio.create_task(d.handle_message(_msg("/compact")))
    try:
        await await_until(provider.running, what="the /compact prompt to start")
        await d.handle_message(_msg("what next?"))

        assert provider.steered == [], "steered into the /compact prompt"
        assert _texts(transport) == [BUSY_NOTE]
    finally:
        provider.finish.set()
        await await_until(compact, what="the /compact command to end")

    assert _texts(transport) == [BUSY_NOTE, COMPACTED_TEXT]


@pytest.mark.asyncio
async def test_a_message_during_the_hard_threshold_compaction_is_not_folded_into_it() -> None:
    provider = _HeldCompact()
    d, sessions, transport = _dispatcher(provider, context_pct=96.0)
    turn = asyncio.create_task(d.handle_message(_msg("a long conversation")))
    try:
        await await_until(provider.running, what="the hard-threshold compaction to start")
        assert sessions.is_busy(d._session_key(_DM)), "the answered turn holds the session"
        await d.handle_message(_msg("and then?"))

        assert provider.steered == [], "steered into the hard-threshold compaction"
        assert _texts(transport) == ["answered", BUSY_NOTE]
    finally:
        provider.finish.set()
        await await_until(turn, what="the answered turn to end")

    assert _texts(transport) == ["answered", BUSY_NOTE, COMPACT_AUTO_TEXT]


@pytest.mark.asyncio
async def test_a_message_during_automatic_compaction_is_not_folded_into_it() -> None:
    provider = _HeldCompact()
    d, sessions, transport = _dispatcher(provider, busy=True)
    sessions.is_compacting = lambda _key: True  # type: ignore[attr-defined]  # Crew's own

    await d.handle_message(_msg("and this?"))

    assert provider.steered == [], "steered into the automatic compaction"
    assert _texts(transport) == [BUSY_NOTE]


@pytest.mark.asyncio
async def test_after_compact_a_message_during_an_ordinary_turn_still_folds() -> None:
    provider = _HeldCompact()
    provider.finish.set()  # the compaction ends at once
    d, sessions, transport = _dispatcher(provider)
    await d.handle_message(_msg("/compact"))
    assert _texts(transport) == [COMPACTED_TEXT]
    sessions._busy = True  # an ordinary turn now holds the session

    await d.handle_message(_msg("and also this"))

    assert provider.steered == ["and also this"]
    assert _texts(transport) == [COMPACTED_TEXT, FOLD_NOTE]
