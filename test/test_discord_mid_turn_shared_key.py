"""Discord dispatcher: a mid-turn message under ``dm_scope = "unified"``.

Under ``unified`` two people's DMs share one session key, so the turn running on it
can be answering someone else's channel. A message from another channel must queue and
run as its sender's own turn, not be folded into that turn and acknowledged.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import FakeProvider, _dispatcher, _Ev, _inbound_with_id, _prime_live

from kiro_crew.acp.types import EVENT_COMPLETE
from kiro_crew.messaging.link import DM_SCOPE_PER_CHANNEL_PEER, DM_SCOPE_UNIFIED
from kiro_crew.testing.wait import await_until


def _held_turn(sess: Any, provider: FakeProvider) -> tuple[asyncio.Event, asyncio.Event]:
    started = asyncio.Event()
    finish = asyncio.Event()

    async def _held(message: str) -> Any:
        started.set()
        await finish.wait()
        yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")

    async def _acquire(key: str, **kw: Any) -> Any:
        sess._busy = True
        return provider, True, False

    provider.stream = _held  # type: ignore[method-assign]
    sess.get_or_create = _acquire  # type: ignore[method-assign]
    return started, finish


class TestMidTurnSharedKey:
    def test_another_channels_message_is_queued_not_steered(self, monkeypatch: Any) -> None:
        from kiro_crew.messaging import auto_title

        monkeypatch.setattr(auto_title, "try_claim", lambda _key: False)
        d, cli, sess = _dispatcher({"u1", "u2"}, dm_scope=DM_SCOPE_UNIFIED)
        # Only the owner steers at all, so u1, whose own follow-up steers, is the owner.
        d.cfg.discord.owner_id = "u1"
        _prime_live(d.cfg)
        provider = FakeProvider()
        sess._gp = provider
        started, finish = _held_turn(sess, provider)
        d._drain_queue = AsyncMock()  # type: ignore[method-assign]

        async def _go() -> None:
            turn = asyncio.create_task(
                d.handle_message(
                    _inbound_with_id(
                        "long job", message_id="m1", user_id="u1", conversation_id="c1"
                    )
                )
            )
            await await_until(started, what="u1's turn streaming")
            await d.handle_message(
                _inbound_with_id(
                    "hello from u2", message_id="m2", user_id="u2", conversation_id="c2"
                )
            )
            await d.handle_message(
                _inbound_with_id("and from u1", message_id="m3", user_id="u1", conversation_id="c1")
            )
            finish.set()
            await await_until(turn, what="u1's turn ending")

        asyncio.run(_go())

        assert provider.steered == ["and from u1"]
        assert [(kw["discord_channel_id"], t) for _ts, t, kw in sess.queued] == [
            ("c2", "hello from u2")
        ]
        assert [mid for mid, _emoji in cli.reactions] == ["m3"]

    def test_a_turn_waiting_for_the_key_does_not_own_the_running_turn(
        self, monkeypatch: Any
    ) -> None:
        # u2's message passes the busy check before u1's turn holds the key, so u2's
        # turn publishes its renderer after u1's and then waits for the key. u2's
        # follow-up must still queue.
        from kiro_crew.messaging import auto_title

        monkeypatch.setattr(auto_title, "try_claim", lambda _key: False)
        d, cli, sess = _dispatcher({"u1", "u2"}, dm_scope=DM_SCOPE_UNIFIED)
        # u2 is the owner, so its follow-up queues because the turn is u1's.
        d.cfg.discord.owner_id = "u2"
        _prime_live(d.cfg)
        provider = FakeProvider()
        sess._gp = provider
        started, finish = _held_turn(sess, provider)
        d._drain_queue = AsyncMock()  # type: ignore[method-assign]
        u1_waiting = asyncio.Event()
        u2_waiting = asyncio.Event()
        u2_admitted = asyncio.Event()

        async def _acquire(key: str, **kw: Any) -> Any:
            # The asker names the conversation by its sender (``discord:<user>``).
            if str(kw.get("channel_id")).endswith("u2"):
                u2_waiting.set()
                await u2_admitted.wait()
            else:
                u1_waiting.set()
                await u2_waiting.wait()
            sess._busy = True
            return provider, True, False

        sess.get_or_create = _acquire  # type: ignore[method-assign]

        async def _go() -> None:
            first = asyncio.create_task(
                d.handle_message(
                    _inbound_with_id(
                        "long job", message_id="m1", user_id="u1", conversation_id="c1"
                    )
                )
            )
            await await_until(u1_waiting, what="u1's turn acquiring")
            second = asyncio.create_task(
                d.handle_message(
                    _inbound_with_id("from u2", message_id="m2", user_id="u2", conversation_id="c2")
                )
            )
            await await_until(started, what="u1's turn streaming")
            await d.handle_message(
                _inbound_with_id("u2 again", message_id="m3", user_id="u2", conversation_id="c2")
            )
            finish.set()
            u2_admitted.set()
            await await_until(first, what="u1's turn ending")
            await await_until(second, what="u2's turn ending")

        asyncio.run(_go())

        assert provider.steered == []
        assert cli.reactions == []
        assert [(kw["discord_channel_id"], t) for _ts, t, kw in sess.queued] == [("c2", "u2 again")]

    def test_a_turn_another_channel_holds_on_a_unified_key_is_not_steered(self) -> None:
        # Busy with no Discord turn recorded: another channel's DM, a dashboard turn or
        # an injected event holds the shared key, and it may be anyone's.
        d, cli, sess = _dispatcher({"u2"}, dm_scope=DM_SCOPE_UNIFIED)
        sess._busy = True

        asyncio.run(
            d.handle_message(
                _inbound_with_id(
                    "hello from u2", message_id="m2", user_id="u2", conversation_id="c2"
                )
            )
        )

        assert sess._gp.steered == []
        assert cli.reactions == []
        assert [t for _ts, t, _kw in sess.queued] == ["hello from u2"]


def test_a_turn_held_elsewhere_on_a_per_peer_key_is_still_steered() -> None:
    d, cli, sess = _dispatcher({"u1"}, dm_scope=DM_SCOPE_PER_CHANNEL_PEER)
    sess._busy = True

    asyncio.run(
        d.handle_message(
            _inbound_with_id("steer text", message_id="m1", user_id="u1", conversation_id="c1")
        )
    )

    assert sess._gp.steered == ["steer text"]
    assert [mid for mid, _emoji in cli.reactions] == ["m1"]
