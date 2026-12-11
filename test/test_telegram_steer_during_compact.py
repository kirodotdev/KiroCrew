"""Telegram: a message sent while the conversation compacts is queued, not steered.

A compaction runs as a prompt on the session, so the session reads busy and the
provider reports a live turn. A message steered into that prompt is acknowledged and
never answered, because the prompt only compacts. Covered here: a message during the
person's own ``/compact`` gets the queued receipt and is answered once the compaction
gives the session back; a message during Crew's automatic compaction queues too; and
after a ``/compact`` ends, a message during an ordinary turn still steers.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeProvider, _dispatcher

from kiro_crew.messaging.queue_drain import reset_drains
from kiro_crew.telegram.transport import TelegramInboundMessage
from kiro_crew.telegram.transport_dispatch import _STEER_ACK_EMOJI
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest.fixture(autouse=True)
def _clean_drains():
    """A pending drain retry is process-wide; never inherit or leave one."""
    reset_drains()
    yield
    reset_drains()


class _HeldCompact(FakeProvider):
    """A ``/compact`` prompt that runs until the test ends it."""

    def __init__(self) -> None:
        super().__init__()
        self.running = asyncio.Event()
        self.finish = asyncio.Event()

    async def compact(self, context: str = "") -> None:
        self.running.set()
        await self.finish.wait()


def _hold_the_permit(sess: Any) -> None:
    """``try_acquire`` takes the session and ``release`` gives it back, as the permit does."""
    acquire, release = sess.try_acquire, sess.release

    async def _acquire(key: str) -> bool:
        took = await acquire(key)
        sess._busy = sess._busy or took
        return took

    def _release(key: str) -> None:
        release(key)
        sess._busy = False

    sess.try_acquire, sess.release = _acquire, _release


def _msg(text: str) -> TelegramInboundMessage:
    return TelegramInboundMessage(
        channel_type="telegram", user_id="7", conversation_id="7", text=text, message_id=42
    )


@pytest.mark.asyncio
async def test_a_message_during_compact_is_queued_and_answered_after_it() -> None:
    d, cli, sess = _dispatcher({7})
    provider = _HeldCompact()
    sess._gp = provider
    _hold_the_permit(sess)
    handle = d.handle_message
    replayed: list[str] = []

    async def _replay(msg: Any, **_kw: Any) -> None:
        replayed.append(msg.text)

    d.handle_message = _replay  # type: ignore[method-assign]  # the drain's replay
    compact = asyncio.create_task(handle(_msg("/compact")))
    try:
        await await_until(provider.running, what="the /compact prompt to start")
        await handle(_msg("what next?"))

        assert provider.steered == [], "steered into the /compact prompt"
        assert cli.reactions == []
        assert [t for _ts, t, _kw in sess.queued] == ["what next?"]
        assert any(t.startswith("⏳ Queued") for t, _ in cli.sent)
    finally:
        provider.finish.set()
        await await_until(compact, what="the /compact turn to end")

    await async_wait_until(lambda: replayed, describe=lambda: (sess.queued, cli.sent))
    assert replayed == ["what next?"], "answered once the compaction gave the session back"


def test_a_message_during_automatic_compaction_is_queued(monkeypatch: Any) -> None:
    d, cli, sess = _dispatcher({7})
    sess._busy = True
    # Crew's own compaction holds the session.
    monkeypatch.setattr(sess, "is_compacting", lambda _key: True, raising=False)

    asyncio.run(d.handle_message(_msg("and this?")))

    assert sess._gp.steered == [], "steered into the automatic compaction"
    assert cli.reactions == []
    assert [t for _ts, t, _kw in sess.queued] == ["and this?"]


def test_after_compact_a_message_during_an_ordinary_turn_steers() -> None:
    d, cli, sess = _dispatcher({7})
    asyncio.run(d.handle_message(_msg("/compact")))
    assert cli.edits[-1][1].endswith("Context compacted.")
    sess._busy = True  # an ordinary turn now holds the session

    asyncio.run(d.handle_message(_msg("and also this")))

    assert sess._gp.steered == ["and also this"]
    assert cli.reactions == [(42, _STEER_ACK_EMOJI)]
    assert sess.queued == []
