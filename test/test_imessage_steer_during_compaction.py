"""iMessage: a message sent while the conversation compacts gets the resend reply.

A compaction runs as a ``/compact`` prompt on the session, so the session reads busy
and the provider reports a live turn. A message steered into that prompt is
acknowledged as folded in and never answered, because the prompt only compacts.
Covered here: a message during the person's own ``/compact``, during the
hard-threshold compaction that follows an answer, and during Crew's automatic
compaction each gets the resend reply and is not steered; once a compaction ends, a
message during an ordinary turn still steers.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from test_imessage_dispatch import _permit  # noqa: F401
from test_imessage_dispatch import HANDLE, FakeProvider, _dispatcher, _inbound

from kiro_crew.imessage.transport_dispatch import IMessageDispatcher
from kiro_crew.testing.wait import await_until

_FOLDED = "⏳ Folded into the reply in progress."
_RESEND = "⏳ Still working on the previous message — please resend in a moment."


class _HeldCompact(FakeProvider):
    """A ``/compact`` prompt that runs until the test ends it."""

    def __init__(self) -> None:
        super().__init__()
        self.running = asyncio.Event()
        self.finish = asyncio.Event()

    async def compact(self) -> None:
        self.running.set()
        await self.finish.wait()
        await super().compact()


def _manual(d: IMessageDispatcher, _key: str, _provider: Any) -> Awaitable[None]:
    return d.handle_message(_inbound("/compact"))


def _hard_threshold(d: IMessageDispatcher, key: str, provider: Any) -> Awaitable[None]:
    # 99 % is past the 95 % hard threshold: the answered turn's notice compacts at once.
    d.sessions.usage_pct = 99.0  # type: ignore[attr-defined]
    return d._maybe_notice(_inbound("hello"), key, provider, gen=d._conv.current_gen(HANDLE))


_Start = Callable[[IMessageDispatcher, str, Any], Awaitable[None]]
_COMPACTIONS: list[_Start] = [_manual, _hard_threshold]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", _COMPACTIONS, ids=["manual", "hard_threshold"])
async def test_message_during_a_dispatcher_compaction_is_not_steered_into_it(
    start: _Start,
) -> None:
    d, client, sessions = _dispatcher()
    key = d._session_key(HANDLE)
    provider = _HeldCompact()
    sessions.providers[key] = provider
    sessions.sessions.add(key)
    task = asyncio.create_task(start(d, key, provider))
    try:
        await await_until(provider.running, what="the compaction prompt to start")
        sessions.busy.add(key)  # the compaction holds the session
        await d.handle_message(_inbound("what did the build log say?"))
    finally:
        provider.finish.set()
        await await_until(task, what="the compaction to end")

    assert provider.compacted == 1
    assert provider.steered == []
    assert _FOLDED not in client.sent
    assert client.sent.count(_RESEND) == 1


@pytest.mark.asyncio
async def test_message_during_automatic_compaction_is_not_steered_into_it() -> None:
    d, client, sessions = _dispatcher()
    key = d._session_key(HANDLE)
    provider = FakeProvider()
    sessions.providers[key] = provider
    sessions.busy.add(key)
    # Crew's own compaction holds the session.
    sessions.is_compacting = lambda _key: True  # type: ignore[attr-defined]

    await d.handle_message(_inbound("are you there?"))

    assert provider.steered == []
    assert client.sent == [_RESEND]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", _COMPACTIONS, ids=["manual", "hard_threshold"])
async def test_after_a_compaction_a_message_during_an_ordinary_turn_steers(
    start: _Start,
) -> None:
    d, client, sessions = _dispatcher()
    key = d._session_key(HANDLE)
    provider = FakeProvider()
    sessions.providers[key] = provider
    sessions.sessions.add(key)
    await start(d, key, provider)
    assert provider.compacted == 1
    sessions.busy.add(key)  # an ordinary turn now holds the session

    await d.handle_message(_inbound("and also this"))

    assert provider.steered == ["and also this"]
    assert client.sent[-1] == _FOLDED
