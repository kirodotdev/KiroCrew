"""Discord: ``messaging.idle_reset_minutes`` must measure idleness from the
conversation's last activity, and a turn that is still running (or has just
answered) is activity.

``ConversationState.maybe_rotate`` records ``last_active`` only when a turn STARTS.
A turn that runs longer than the idle window (a 90-minute test run under a 60-minute
idle reset) therefore leaves the conversation looking idle the moment it ends, so:

* the person's next message, sent two minutes after the answer, starts a NEW
  conversation generation (fresh session, no context);
* a message the person queued DURING that turn is replayed by the drain into a new
  generation, so the follow-up never sees the turn it followed;
* an option button on the answer, pressed a minute later, is refused as belonging
  to a conversation the chat has moved away from.

Each case counts which session key every turn acquired; a conversation that really
was idle for longer than the window still rotates.
"""

from __future__ import annotations

from typing import Any

import pytest
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import EVENT_COMPLETE, FakeProvider, _dispatcher, _Ev, _prime_live

from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.discord import transport_dispatch
from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.testing.clock import DEFAULT_START, ManualClock

_IDLE_MINUTES = 60
#: A long but ordinary channel turn: the shipped 4 h turn ceiling is sized for a
#: 90-minute test command (``config/sections_limits.py``).
_TURN_SECS = 90 * 60


def _msg(text: str) -> InboundMessage:
    return InboundMessage(channel_type="discord", user_id="u1", conversation_id="c1", text=text)


def _wire(
    monkeypatch: pytest.MonkeyPatch,
    *,
    queue_mode: str = "steer",
    idle_minutes: int = _IDLE_MINUTES,
    daily_reset_hour: int = -1,
    clock_start: float = DEFAULT_START,
) -> Any:
    d, cli, sess = _dispatcher({"u1"})
    d.cfg.messaging.idle_reset_minutes = idle_minutes
    d.cfg.messaging.daily_reset_hour = daily_reset_hour
    d.cfg.messaging.queue_mode = queue_mode
    _prime_live(d.cfg)
    # The dispatcher's own clock binding: it is what stamps each turn's start and end.
    clock = ManualClock(start=clock_start)
    clock.install(monkeypatch, transport_dispatch)
    acquired: list[str] = []
    # What runs inside the NEXT turn, while it holds the session.
    during_turn: list[Any] = []

    class _LongTurn(FakeProvider):
        async def stream(self, message: str) -> Any:
            yield _Ev(EVENT_TEXT_CHUNK, text=f"Answer: {message[:16]}")
            if during_turn:
                clock.advance(_TURN_SECS)
                await during_turn.pop(0)()
            yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")

    async def _get_or_create(key: str, **kwargs: Any) -> Any:
        acquired.append(key)
        sess._busy = True
        sess.last_provider = _LongTurn()
        return sess.last_provider, True, False

    real_release = sess.release

    def _release(key: str) -> None:
        sess._busy = False
        real_release(key)

    monkeypatch.setattr(sess, "get_or_create", _get_or_create)
    monkeypatch.setattr(sess, "release", _release)
    return d, sess, clock, acquired, during_turn


@pytest.mark.asyncio
async def test_reply_right_after_a_long_turn_stays_in_its_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, _sess, clock, acquired, during_turn = _wire(monkeypatch)
    await d.handle_message(_msg("warm up"))

    async def _nothing() -> None:
        return None

    during_turn.append(_nothing)  # the next turn runs 90 minutes
    await d.handle_message(_msg("run the full test suite"))
    clock.advance(2 * 60)  # the person answers two minutes after the reply
    await d.handle_message(_msg("thanks, now fix the failure"))

    assert len(acquired) == 3, acquired
    assert acquired[2] == acquired[1], (
        "a message sent 2 minutes after a 90-minute turn answered was treated as "
        f"{_IDLE_MINUTES} idle minutes and started a new conversation: {acquired}"
    )


@pytest.mark.asyncio
async def test_message_queued_during_a_long_turn_drains_into_that_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, sess, _clock, acquired, during_turn = _wire(monkeypatch, queue_mode="queue")
    await d.handle_message(_msg("warm up"))

    async def _send_follow_up() -> None:
        await d.handle_message(_msg("and then open a PR"))
        assert [q[1] for q in sess.queued] == ["and then open a PR"]

    during_turn.append(_send_follow_up)
    await d.handle_message(_msg("run the full test suite"))

    assert sess.queued == []
    assert len(acquired) == 3, acquired
    assert acquired[2] == acquired[1], (
        "a follow-up queued during the turn was replayed into a new conversation "
        f"generation once the turn outlasted the idle window: {acquired}"
    )


@pytest.mark.asyncio
async def test_a_really_idle_conversation_still_rotates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, _sess, clock, acquired, during_turn = _wire(monkeypatch)
    await d.handle_message(_msg("warm up"))

    async def _nothing() -> None:
        return None

    during_turn.append(_nothing)
    await d.handle_message(_msg("run the full test suite"))
    clock.advance((_IDLE_MINUTES + 1) * 60)  # silent for longer than the window
    await d.handle_message(_msg("good morning"))

    assert len(acquired) == 3, acquired
    assert acquired[2] != acquired[1], acquired


@pytest.mark.asyncio
async def test_option_press_on_a_long_turns_reply_is_not_refused_as_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.discord.renderer import session_provenance_tag
    from kiro_crew.discord.transport_dispatch import _STALE_OPTIONS_REFUSAL

    d, _sess, clock, acquired, during_turn = _wire(monkeypatch)
    cli = d.client
    await d.handle_message(_msg("warm up"))

    async def _nothing() -> None:
        return None

    during_turn.append(_nothing)
    await d.handle_message(_msg("which fix should I apply?"))
    asking_key = acquired[-1]
    clock.advance(60)  # the person taps a button one minute after the reply
    # What ``on_interaction`` dispatches for an ``opt:`` press (model-authored label,
    # the provenance tag of the session that posted the buttons).
    await d.handle_message(
        _msg("Option A"),
        interpret_commands=False,
        origin_tag=session_provenance_tag(asking_key),
    )

    sent = [str(text) for text, _components in cli.sent]
    assert _STALE_OPTIONS_REFUSAL not in sent, (
        "a button pressed one minute after a 90-minute turn answered was refused as "
        "belonging to a conversation the chat had moved away from"
    )
    assert acquired[-1] == asking_key, acquired


@pytest.mark.asyncio
@pytest.mark.parametrize("zone", ["UTC", "Pacific/Kiritimati", "America/St_Johns"])
async def test_daily_reset_still_reads_the_last_message(
    monkeypatch: pytest.MonkeyPatch, local_tz: Any, zone: str
) -> None:
    """A turn that started before the daily reset hour and ended after it does not
    move the boundary: the next message after the hour still starts fresh."""
    import datetime as dt

    local_tz(zone)  # the reset hour is local wall-clock time
    reset_hour = 4
    boundary = dt.datetime.combine(dt.date(2026, 6, 15), dt.time(reset_hour)).timestamp()
    d, _sess, clock, acquired, during_turn = _wire(
        monkeypatch, idle_minutes=0, daily_reset_hour=reset_hour, clock_start=boundary - 30 * 60
    )
    await d.handle_message(_msg("warm up"))

    async def _nothing() -> None:
        return None

    during_turn.append(_nothing)  # starts 03:30, ends 05:00
    await d.handle_message(_msg("run the full test suite"))
    clock.advance(2 * 60)
    await d.handle_message(_msg("next message after the reset hour"))

    assert len(acquired) == 3, acquired
    assert acquired[2] != acquired[1], acquired
