"""WhatsApp: a reply that ends after ``/new`` leaves the fresh conversation's notices alone.

The reply ends on the old conversation and reads that conversation's usage, but the
chat, and its once-per-conversation flag, belong to the fresh conversation by then.
"""

from __future__ import annotations

import asyncio

import pytest
from test_whatsapp_dispatch import _DM, FakeEvent, FakeProvider, _make, _msg

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.messaging.commands import context_recycle_warning
from kiro_crew.whatsapp.commands import COMPACT_AUTO_TEXT, CONTEXT_LONG_TEXT, NEW_SESSION_TEXT

SOFT, HARD = 85.0, 96.0  # past the default 80 % and 95 % thresholds
RECYCLE_AT, IN_BAND, BELOW_BAND = 70.0, 65.0, 10.0  # a recycle backend's warning band
RECYCLE_WARNING = context_recycle_warning()
NOTICES = (NEW_SESSION_TEXT, CONTEXT_LONG_TEXT, COMPACT_AUTO_TEXT, RECYCLE_WARNING)


class _HeldProvider(FakeProvider):
    """The first reply, or its compaction, runs until the test releases it."""

    def __init__(self, *, recycle: bool = False, hold_compaction: bool = False) -> None:
        super().__init__("an answer")
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.hold_compaction = hold_compaction
        if recycle:  # Crew restarts this backend's session instead of compacting it
            self.manual_compact_unsupported_backend = "deepseek"

    async def stream(self, message: str):
        self.prompts.append(message)
        yield FakeEvent(EVENT_TEXT_CHUNK, self.reply)
        if len(self.prompts) == 1 and not self.hold_compaction:
            self.started.set()
            await self.release.wait()
        yield FakeEvent(EVENT_COMPLETE)

    async def wait_for_compaction(self, *a, **kw) -> dict:
        if self.hold_compaction and not self.started.is_set():
            self.started.set()
            await self.release.wait()
        return await super().wait_for_compaction(*a, **kw)


def _notices(provider, old_pct, fresh_pct, *, fresh_turn_first=False):
    """``/new`` while the first reply runs; that reply then ends, and the fresh conversation talks.

    Returns the notices the chat got up to the old reply's end, then those of the
    fresh conversation's next turn.
    """
    d, _client, sessions, transport = _make(provider=provider)
    usage: dict[str, float] = {}

    def check_context_usage(key, _provider):
        sessions.context_checks.append(key)
        return usage[key]

    sessions.check_context_usage = check_context_usage  # type: ignore[method-assign]
    sessions.effective_autocompact_pct = lambda _key: RECYCLE_AT  # type: ignore[attr-defined]
    mark: list[int] = []

    async def run() -> None:
        old_key = d._session_key(_DM)
        usage[old_key] = old_pct
        turn = asyncio.create_task(d.handle_message(_msg("summarise the whole repo")))
        await asyncio.wait_for(provider.started.wait(), timeout=60)
        await d.handle_message(_msg("/new"))
        usage[d._session_key(_DM)] = fresh_pct
        if fresh_turn_first:
            await d.handle_message(_msg("a quick question"))
        provider.release.set()
        await asyncio.wait_for(turn, timeout=60)
        assert old_key in sessions.context_checks, "the old conversation's usage is still read"
        mark.append(len(transport.sent))
        await d.handle_message(_msg("hello again"))

    asyncio.run(run())
    sent = [t for _, t in transport.sent]
    before, after = sent[: mark[0]], sent[mark[0] :]
    return [t for t in before if t in NOTICES], [t for t in after if t in NOTICES]


@pytest.mark.parametrize(
    ("recycle", "pct", "own_notice"),
    [
        (False, SOFT, CONTEXT_LONG_TEXT),
        (False, HARD, COMPACT_AUTO_TEXT),
        (True, IN_BAND, RECYCLE_WARNING),
    ],
    ids=["soft", "hard", "recycle"],
)
def test_the_old_reply_tells_the_fresh_conversation_nothing(recycle, pct, own_notice):
    # The fresh conversation is as full later, so it still gets its own notice.
    before, after = _notices(_HeldProvider(recycle=recycle), old_pct=pct, fresh_pct=pct)
    assert (before, after) == ([NEW_SESSION_TEXT], [own_notice])


def test_new_while_the_old_reply_compacts_gets_no_compaction_notice():
    provider = _HeldProvider(hold_compaction=True)
    before, after = _notices(provider, old_pct=HARD, fresh_pct=0.0)
    assert (before, after) == ([NEW_SESSION_TEXT], [])
    assert provider.compacts == 1, "the old conversation is still compacted"


@pytest.mark.parametrize(
    ("recycle", "old_pct", "fresh_pct", "fresh_notice"),
    [(False, HARD, SOFT, CONTEXT_LONG_TEXT), (True, BELOW_BAND, IN_BAND, RECYCLE_WARNING)],
    ids=["hard", "recycle"],
)
def test_the_old_reply_leaves_the_fresh_conversations_warning_spent(
    recycle, old_pct, fresh_pct, fresh_notice
):
    # The fresh conversation is warned first; the old reply must not re-arm that
    # warning, or the fresh conversation gets it twice.
    provider = _HeldProvider(recycle=recycle)
    before, after = _notices(provider, old_pct, fresh_pct, fresh_turn_first=True)
    assert (before, after) == ([NEW_SESSION_TEXT, fresh_notice], [])
