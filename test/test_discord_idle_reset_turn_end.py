"""Discord: ``messaging.idle_reset_minutes`` counts from when a turn ENDED.

A turn longer than the idle window is activity until it answers. The next
message, a follow-up queued during the turn, and an option press on its answer
stay in that turn's conversation generation; a conversation that then stays
silent past the window still rotates.

Every test drives the real ``DiscordDispatcher.handle_message`` with a manual
clock that the turn itself moves forward, and reads the session key each turn
acquired.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

import pytest
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import (
    EVENT_COMPLETE,
    FakeProvider,
    FakeSessions,
    _dispatcher,
    _Ev,
    _inbound,
    _prime_live,
)

from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.discord import transport_dispatch
from kiro_crew.discord.transport_dispatch import _STALE_OPTIONS_REFUSAL
from kiro_crew.messaging.renderer import session_provenance_tag
from kiro_crew.testing.clock import ManualClock

IDLE_MINUTES = 60
LONG_TURN_SECS = 90 * 60


class _Rig:
    """A dispatcher whose next turn can be made long, with a hook run inside it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, queue_mode: str = "steer") -> None:
        self.d, self.client, self.sess = _dispatcher({"u1"})
        self.d.cfg.messaging.idle_reset_minutes = IDLE_MINUTES
        self.d.cfg.messaging.queue_mode = queue_mode
        _prime_live(self.d.cfg)
        self.clock = ManualClock()
        self.clock.install(monkeypatch, transport_dispatch)
        self.keys: list[str] = []
        self._long_next = False
        self._inside: Callable[[], Awaitable[None]] | None = None
        rig = self
        sess: FakeSessions = self.sess

        class _Provider(FakeProvider):
            async def stream(self, message: str) -> Any:
                yield _Ev(EVENT_TEXT_CHUNK, text="working")
                if rig._long_next:
                    rig._long_next = False
                    rig.clock.advance(LONG_TURN_SECS)
                    inside, rig._inside = rig._inside, None
                    if inside is not None:
                        await inside()
                yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")

        async def _get_or_create(key: str, **_kw: Any) -> Any:
            self.keys.append(key)
            sess._busy = True
            sess.last_provider = _Provider()
            return sess.last_provider, True, False

        plain_release = sess.release

        def _release(key: str) -> None:
            sess._busy = False
            plain_release(key)

        monkeypatch.setattr(sess, "get_or_create", _get_or_create)
        monkeypatch.setattr(sess, "release", _release)

    async def say(self, text: str, **kw: Any) -> None:
        await self.d.handle_message(_inbound(text), **kw)

    async def long_turn(
        self, text: str, inside: Callable[[], Awaitable[None]] | None = None
    ) -> None:
        self._long_next = True
        self._inside = inside
        await self.say(text)


@pytest.mark.asyncio
async def test_a_reply_soon_after_a_long_turn_keeps_the_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(monkeypatch)
    await rig.say("hello")
    await rig.long_turn("run the whole suite")
    rig.clock.advance(2 * 60)
    await rig.say("now fix the failure")

    assert len(rig.keys) == 3, rig.keys
    assert rig.keys[2] == rig.keys[1], rig.keys


@pytest.mark.asyncio
async def test_a_follow_up_queued_during_a_long_turn_drains_into_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(monkeypatch, queue_mode="queue")
    await rig.say("hello")

    async def _queue_follow_up() -> None:
        await rig.say("then open a PR")
        assert [entry[1] for entry in rig.sess.queued] == ["then open a PR"]

    await rig.long_turn("run the whole suite", inside=_queue_follow_up)

    assert rig.sess.queued == []
    assert len(rig.keys) == 3, rig.keys
    assert rig.keys[2] == rig.keys[1], rig.keys


@pytest.mark.asyncio
async def test_an_option_press_on_a_long_turns_answer_is_not_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(monkeypatch)
    await rig.say("hello")
    await rig.long_turn("which fix should I apply?")
    asking = rig.keys[-1]
    rig.clock.advance(60)
    await rig.say("Option A", interpret_commands=False, origin_tag=session_provenance_tag(asking))

    assert _STALE_OPTIONS_REFUSAL not in [str(text) for text, _ in rig.client.sent]
    assert rig.keys[-1] == asking, rig.keys


@pytest.mark.asyncio
async def test_a_conversation_idle_past_the_window_after_the_turn_still_rotates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(monkeypatch)
    await rig.say("hello")
    await rig.long_turn("run the whole suite")
    rig.clock.advance(IDLE_MINUTES * 60)
    await rig.say("good morning")

    assert len(rig.keys) == 3, rig.keys
    assert rig.keys[2] != rig.keys[1], rig.keys
