"""WhatsApp: a reply that finishes after ``/new`` must not speak for the fresh conversation.

It ends on the old generation and reads the OLD session's usage, so it must not
post a context notice to the chat or spend the fresh conversation's one nudge.
"""

from __future__ import annotations

import asyncio

import pytest
from test_whatsapp_dispatch import _DM, FakeEvent, FakeProvider, _make, _msg

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.whatsapp.commands import COMPACT_AUTO_TEXT, CONTEXT_LONG_TEXT, NEW_SESSION_TEXT


class _GatedProvider(FakeProvider):
    """The first reply runs until the test releases it; later replies finish at once."""

    def __init__(self, hold_compaction: bool = False) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.hold_compaction = hold_compaction

    async def wait_for_compaction(self, *a, **kw) -> dict:
        if self.hold_compaction:  # the reply has ended; its compaction is running
            self.started.set()
            await self.release.wait()
        return await super().wait_for_compaction(*a, **kw)

    async def stream(self, message: str):
        self.prompts.append(message)
        yield FakeEvent(EVENT_TEXT_CHUNK, "a long answer on the old conversation " * 2)
        if len(self.prompts) == 1 and not self.hold_compaction:
            self.started.set()
            await self.release.wait()
        yield FakeEvent(EVENT_COMPLETE)


def _scenario(old_pct: float, fresh_pct: float, hold_compaction: bool = False, fresh_first=False):
    provider = _GatedProvider(hold_compaction)
    d, _client, sessions, transport = _make(provider=provider)
    held: set[str] = set()
    usage: dict[str, float] = {}
    real_get_or_create = sessions.get_or_create
    real_release = sessions.release

    async def get_or_create(key, *a, **kw):
        held.add(key)
        return await real_get_or_create(key, *a, **kw)

    def release(key):
        held.discard(key)
        real_release(key)

    def check_context_usage(key, _provider):
        sessions.context_checks.append(key)
        return usage[key]

    sessions.is_busy = lambda key: key in held  # type: ignore[method-assign]
    sessions.get_or_create = get_or_create  # type: ignore[method-assign]
    sessions.release = release  # type: ignore[method-assign]
    sessions.check_context_usage = check_context_usage  # type: ignore[method-assign]

    mark: list[int] = []

    async def run() -> None:
        old_key = d._session_key(_DM)
        usage[old_key] = old_pct
        turn = asyncio.create_task(d.handle_message(_msg("summarise the whole repo")))
        await asyncio.wait_for(provider.started.wait(), timeout=60)
        await d.handle_message(_msg("/new"))
        usage[d._session_key(_DM)] = fresh_pct
        if fresh_first:  # the fresh conversation answers while the old reply runs
            await d.handle_message(_msg("a quick question"))
        provider.release.set()
        await asyncio.wait_for(turn, timeout=60)  # the old reply ends after /new
        mark.append(len(transport.sent))
        # The fresh conversation's own turn, at the given usage.
        await d.handle_message(_msg("hello again"))

    asyncio.run(run())
    shown = (NEW_SESSION_TEXT, CONTEXT_LONG_TEXT, COMPACT_AUTO_TEXT)
    sent = [t for _, t in transport.sent]
    # What the chat got up to the old reply's end, and what the fresh turn got.
    return [t for t in sent[: mark[0]] if t in shown], [t for t in sent[mark[0] :] if t in shown]


#: Below, at and just above each threshold: (soft or hard, offset).
LEVELS = [(0, -1), (0, 0), (0, 1), (1, -1), (1, 0), (1, 1)]


def _pct(level: tuple[int, int]) -> float:
    return float(_make()[0]._thresholds()[level[0]] + level[1])


def _notice_for(pct: float) -> list[str]:
    """What a conversation at *pct* is told when one of its own turns ends."""
    soft, hard = _make()[0]._thresholds()
    if pct >= hard:
        return [COMPACT_AUTO_TEXT]
    return [CONTEXT_LONG_TEXT] if pct >= soft else []


@pytest.mark.parametrize("level", LEVELS)
def test_the_old_reply_says_nothing_to_the_fresh_conversation(level):
    before, after = _scenario(old_pct=_pct(level), fresh_pct=0.0)
    assert (before, after) == ([NEW_SESSION_TEXT], []), f"before={before!r} after={after!r}"


def test_new_while_the_old_reply_compacts_gets_no_compaction_notice():
    before, after = _scenario(old_pct=_pct((1, 1)), fresh_pct=0.0, hold_compaction=True)
    assert (before, after) == ([NEW_SESSION_TEXT], []), f"before={before!r} after={after!r}"


def test_the_old_reply_does_not_reset_the_fresh_conversations_nudge():
    # The fresh conversation is nudged first; the old reply then ends past the
    # hard threshold and must not clear that flag, or the nudge comes twice.
    before, after = _scenario(old_pct=_pct((1, 1)), fresh_pct=_pct((0, 1)), fresh_first=True)
    assert (before, after) == ([NEW_SESSION_TEXT, CONTEXT_LONG_TEXT], []), f"{before!r} {after!r}"


@pytest.mark.parametrize("level", LEVELS)
def test_the_fresh_conversation_still_gets_its_own_notice_when_it_fills(level):
    # The old conversation was as full, so its reply would have spent the nudge.
    pct = _pct(level)
    before, after = _scenario(old_pct=pct, fresh_pct=pct)
    assert (before, after) == ([NEW_SESSION_TEXT], _notice_for(pct)), f"{before!r} {after!r}"


@pytest.mark.parametrize("level", LEVELS)
def test_new_with_no_reply_running_leaves_the_notices_as_they_were(level):
    pct = _pct(level)
    provider = FakeProvider()
    d, _client, _sessions, transport = _make(provider=provider, context_pct=pct)

    async def run() -> None:
        await d.handle_message(_msg("/new"))
        await d.handle_message(_msg("hello"))

    asyncio.run(run())
    shown = (NEW_SESSION_TEXT, CONTEXT_LONG_TEXT, COMPACT_AUTO_TEXT)
    assert [t for _, t in transport.sent if t in shown] == [NEW_SESSION_TEXT, *_notice_for(pct)]


def test_without_new_the_nudge_still_goes_out_once():
    """The ordinary path the fix must not change."""
    provider = FakeProvider()
    d, _client, sessions, transport = _make(provider=provider, context_pct=85.0)

    async def run() -> None:
        await d.handle_message(_msg("first"))
        await d.handle_message(_msg("second"))

    asyncio.run(run())
    assert [t for _, t in transport.sent if t == CONTEXT_LONG_TEXT] == [CONTEXT_LONG_TEXT]
