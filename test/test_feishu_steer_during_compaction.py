"""Feishu: a message sent while the conversation compacts gets the resend reply.

A compaction runs as a ``/compact`` prompt on the session, so the session reads busy
and the provider reports a live turn. Feishu is steer-only, and a message steered into
that prompt is acknowledged as merged and never answered, because the prompt only
compacts. Covered here: a message during the person's own ``/compact``, during the
hard-threshold compaction that follows an answer, and during Crew's automatic
compaction each gets the resend reply and is not steered; once a compaction ends, a
message during an ordinary turn still steers.
"""

from __future__ import annotations

import asyncio

import pytest
from test_feishu_dispatch import (
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _dispatcher,
    _inbound,
)

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.testing.wait import await_until

_MERGED = "⏳ 已合并到当前回复"
_RESEND = "⏳ 正在处理上一条，请稍后重发"


def _answer() -> list:
    return [AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"), AcpEvent(kind=EVENT_COMPLETE)]


class _HeldCompact(FakeProvider):
    """A ``/compact`` prompt that runs until the test ends it."""

    def __init__(self) -> None:
        super().__init__(_answer())
        self.running = asyncio.Event()
        self.finish = asyncio.Event()

    async def compact(self) -> None:
        self.running.set()
        await self.finish.wait()
        self.compacted = True


async def _send_during_compaction(first: str, text: str, *, ctx_pct: float) -> tuple:
    """Send *first*, then *text* while the compaction *first* starts is running."""
    provider = _HeldCompact()
    sessions = FakeSessions(provider, ctx_pct=ctx_pct)
    client = FakeClient()
    d = _dispatcher(sessions, FakeCtx(), client)
    task = asyncio.create_task(d.handle_message(_inbound(first)))
    try:
        await await_until(provider.running, what="the compaction prompt to start")
        sessions._busy = True  # the compaction holds the session
        await d.handle_message(_inbound(text, message_id="msg2"))
    finally:
        provider.finish.set()
        await await_until(task, what="the compaction to end")
    assert provider.compacted is True
    return provider, client


@pytest.mark.asyncio
async def test_message_during_manual_compact_is_not_steered() -> None:
    provider, client = await _send_during_compaction(
        "/compact", "what about the tests?", ctx_pct=0.0
    )

    assert provider.steered == []
    assert ("msg2", _RESEND) in client.replies
    assert all(content != _MERGED for _, content in client.replies)


@pytest.mark.asyncio
async def test_message_during_hard_threshold_compaction_is_not_steered() -> None:
    # 96 % is past the 95 % hard threshold: the answered turn compacts at once.
    provider, client = await _send_during_compaction("hello", "one more thing", ctx_pct=96.0)

    assert provider.steered == []
    assert ("msg2", _RESEND) in client.replies
    assert all(content != _MERGED for _, content in client.replies)


@pytest.mark.asyncio
async def test_message_during_automatic_compaction_is_not_steered() -> None:
    provider = FakeProvider([])
    sessions = FakeSessions(provider)
    sessions._busy = True
    # Crew's own compaction holds the session.
    sessions.is_compacting = lambda _key: True
    client = FakeClient()
    d = _dispatcher(sessions, FakeCtx(), client)

    await d.handle_message(_inbound("are you there?"))

    assert provider.steered == []
    assert client.replies == [("msg1", _RESEND)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("first", "ctx_pct"), [("/compact", 0.0), ("hello", 96.0)])
async def test_after_a_compaction_a_message_during_an_ordinary_turn_steers(
    first: str, ctx_pct: float
) -> None:
    provider = FakeProvider(_answer())
    sessions = FakeSessions(provider, ctx_pct=ctx_pct)
    client = FakeClient()
    d = _dispatcher(sessions, FakeCtx(), client)
    await d.handle_message(_inbound(first))
    assert provider.compacted is True
    sessions._busy = True  # an ordinary turn now holds the session

    await d.handle_message(_inbound("and also this", message_id="msg2"))

    assert provider.steered == ["and also this"]
    assert ("msg2", _MERGED) in client.replies
