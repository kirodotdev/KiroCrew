"""A double tap on one [OPTIONS:] button answers once.

Telegram keeps a button live until the keyboard-removal call lands, so a person
who taps twice sends two callback queries for the same message. Slack takes a
once-only claim on the card (``claim_options_answer``); Telegram has to do the
same, or the second tap echoes the choice again and then says it was NOT applied
although the first tap applied it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from telegram_helpers import FakeProvider, FakeSessions, _dispatcher

from kiro_crew.messaging.renderer import session_provenance_tag
from kiro_crew.telegram.dispatch import callbacks
from kiro_crew.testing.wait import default_timeout


def _tap(data: str, label: str = "Say Hi", message_id: int = 99, user_id: int = 7) -> Any:
    return SimpleNamespace(
        callback_query_id="q1",
        user_id=user_id,
        chat_id=7,
        message_id=message_id,
        data=data,
        label=label,
        chat_type="private",
    )


class _HeldTurn:
    """Make a turn hold the session lease until the test lets it finish."""

    def __init__(self, sess: FakeSessions) -> None:
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.turns = 0
        real_get = sess.get_or_create
        real_release = sess.release

        async def _get(key: str, **kw: Any) -> Any:
            provider, created, flag = await real_get(key, **kw)
            if key.startswith("telegram:"):
                sess._busy = True
                provider = _HeldProvider(self)
            return provider, created, flag

        def _release(key: str) -> None:
            real_release(key)
            if key.startswith("telegram:"):
                sess._busy = False

        sess.get_or_create = _get  # type: ignore[method-assign]
        sess.release = _release  # type: ignore[method-assign]


class _HeldProvider(FakeProvider):
    def __init__(self, held: _HeldTurn) -> None:
        super().__init__()
        self._held = held

    async def stream(self, message: str) -> Any:
        self._held.turns += 1
        self._held.started.set()
        await self._held.finish.wait()
        async for ev in super().stream(message):
            yield ev


def _echoes(cli: Any) -> list[str]:
    return [text for text, _ in cli.sent if "Say Hi" in text]


def _refusals(cli: Any) -> list[str]:
    return [text for text, _ in cli.sent if "NOT applied" in text]


def test_second_tap_while_the_first_turn_runs_is_ignored() -> None:
    async def _go() -> tuple[Any, _HeldTurn]:
        d, cli, sess = _dispatcher({7})
        held = _HeldTurn(sess)
        tag = session_provenance_tag(d._session_key(("direct", "7")))
        first = asyncio.create_task(d.on_callback(_tap(f"opt:0:{tag}")))
        await asyncio.wait_for(held.started.wait(), default_timeout())
        await asyncio.wait_for(d.on_callback(_tap(f"opt:0:{tag}")), default_timeout())
        held.finish.set()
        await asyncio.wait_for(first, default_timeout())
        return cli, held

    cli, held = asyncio.run(_go())
    assert held.turns == 1
    assert _refusals(cli) == []
    assert len(_echoes(cli)) == 1


def test_taps_in_the_same_batch_start_one_turn() -> None:
    async def _go() -> tuple[Any, _HeldTurn, set[asyncio.Task]]:
        d, cli, sess = _dispatcher({7})
        held = _HeldTurn(sess)
        # The keyboard removal suspends until released, so a claim written after
        # that await instead of before it lets every tap through.
        removal = asyncio.Event()
        real_removal = cli.edit_message_reply_markup

        async def _slow_removal(*args: Any) -> bool:
            await removal.wait()
            return await real_removal(*args)

        cli.edit_message_reply_markup = _slow_removal  # type: ignore[method-assign]
        tag = session_provenance_tag(d._session_key(("direct", "7")))
        taps = [asyncio.create_task(d.on_callback(_tap(f"opt:0:{tag}"))) for _ in range(3)]
        # Which tap claims first is not defined, so count finished taps: the two
        # that lost the claim finish while the winner still waits on the removal.
        done: set[asyncio.Task] = set()
        pending: set[asyncio.Task] = set(taps)
        while len(done) < 2:
            newly, pending = await asyncio.wait(
                pending, timeout=default_timeout(), return_when=asyncio.FIRST_COMPLETED
            )
            if not newly:
                break
            done |= newly
        removal.set()
        await asyncio.wait_for(held.started.wait(), default_timeout())
        held.finish.set()
        await asyncio.wait_for(asyncio.gather(*taps), default_timeout())
        return cli, held, done

    cli, held, done = asyncio.run(_go())
    assert len(done) == 2
    assert held.turns == 1
    assert _refusals(cli) == []
    assert len(_echoes(cli)) == 1


def test_a_different_card_still_answers_after_an_earlier_press() -> None:
    async def _go() -> tuple[Any, _HeldTurn]:
        d, cli, sess = _dispatcher({7})
        held = _HeldTurn(sess)
        held.finish.set()
        tag = session_provenance_tag(d._session_key(("direct", "7")))
        await asyncio.wait_for(
            d.on_callback(_tap(f"opt:0:{tag}", message_id=99)), default_timeout()
        )
        await asyncio.wait_for(
            d.on_callback(_tap(f"opt:0:{tag}", message_id=120)), default_timeout()
        )
        return cli, held

    cli, held = asyncio.run(_go())
    assert held.turns == 2
    assert len(_echoes(cli)) == 2


def test_an_unauthorized_press_does_not_use_up_the_keyboard() -> None:
    async def _go() -> tuple[Any, _HeldTurn]:
        d, cli, sess = _dispatcher({7})
        held = _HeldTurn(sess)
        held.finish.set()
        tag = session_provenance_tag(d._session_key(("direct", "7")))
        await asyncio.wait_for(d.on_callback(_tap(f"opt:0:{tag}", user_id=8)), default_timeout())
        await asyncio.wait_for(d.on_callback(_tap(f"opt:0:{tag}")), default_timeout())
        return cli, held

    cli, held = asyncio.run(_go())
    assert held.turns == 1
    assert len(_echoes(cli)) == 1


def test_a_press_governance_refuses_does_not_use_up_the_keyboard(monkeypatch: Any) -> None:
    verdicts = iter([False, True])

    async def _gov(channel: str) -> bool:
        return next(verdicts)

    monkeypatch.setattr("kiro_crew.telegram.transport_dispatch.channel_inbound_permitted", _gov)

    async def _go() -> tuple[Any, _HeldTurn]:
        d, cli, sess = _dispatcher({7})
        held = _HeldTurn(sess)
        held.finish.set()
        tag = session_provenance_tag(d._session_key(("direct", "7")))
        await asyncio.wait_for(d.on_callback(_tap(f"opt:0:{tag}")), default_timeout())
        await asyncio.wait_for(d.on_callback(_tap(f"opt:0:{tag}")), default_timeout())
        return cli, held

    cli, held = asyncio.run(_go())
    assert held.turns == 1
    assert len(_echoes(cli)) == 1


def test_the_answered_record_keeps_only_the_newest_keyboards() -> None:
    cap = callbacks._ANSWERED_OPTIONS_MAX

    async def _go() -> tuple[Any, Any]:
        d, cli, _sess = _dispatcher({7})
        # Untagged legacy buttons: each press is claimed, then refused with no turn.
        for message_id in range(cap + 1):
            await asyncio.wait_for(
                d.on_callback(_tap("opt:0", message_id=message_id)), default_timeout()
            )
        await asyncio.wait_for(d.on_callback(_tap("opt:0", message_id=cap)), default_timeout())
        return d, cli

    d, cli = asyncio.run(_go())
    assert list(d._answered_options) == [f"7:{m}" for m in range(1, cap + 1)]
    assert len(_refusals(cli)) == cap + 1


def test_a_keyboard_whose_removal_failed_is_never_evicted() -> None:
    cap = callbacks._ANSWERED_OPTIONS_MAX

    async def _go() -> tuple[Any, Any]:
        d, cli, _sess = _dispatcher({7})
        real_removal = cli.edit_message_reply_markup

        async def _removal(chat_id: int, message_id: int, reply_markup: Any = None) -> bool:
            await real_removal(chat_id, message_id, reply_markup)
            return message_id != 0

        cli.edit_message_reply_markup = _removal  # type: ignore[method-assign]
        for message_id in range(cap + 1):
            await asyncio.wait_for(
                d.on_callback(_tap("opt:0", message_id=message_id)), default_timeout()
            )
        # Keyboard 0 is still on screen, so a later tap on it must stay a no-op.
        await asyncio.wait_for(d.on_callback(_tap("opt:0", message_id=0)), default_timeout())
        return d, cli

    d, cli = asyncio.run(_go())
    assert "7:0" in d._answered_options
    assert "7:1" not in d._answered_options
    assert len(d._answered_options) == cap
    assert len(_refusals(cli)) == cap + 1
