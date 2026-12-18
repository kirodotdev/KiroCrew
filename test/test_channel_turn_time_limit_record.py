"""A channel turn cut at its time limit records the sentence the chat showed.

When the session handle ends a turn the backend never finished (a stop reason in
``UNFINISHED_STOP_REASONS``), ``TurnDriver`` posts ``UNFINISHED_TURN_NOTICE``
into the chat as the turn's last text but leaves it out of the text ``run``
returns. ``ChannelTurns`` hands the channel's record adapter the reply, so that
reply has to carry the sentence: without it the transcript shows a cut-off
answer as the whole reply, and a textless cut-off turn as a question nobody
answered. A cut-off turn whose reply never reached the channel must still reset
its session, because the runtime the handle gave up on still reads alive.

Each case drives the real ``TurnDriver`` behind ``ChannelTurns`` (and behind
``drive_turn`` for the exchange-only record adapter) with the repo's channel
fakes, and reads what the record adapter, the outcome and the session manager
were handed.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from channel_turn_fakes import (
    FakeDiscordClient,
    FakeSessions,
    Recorder,
    RecordingCtxBuilder,
    RecordingRenderer,
    ScriptedProvider,
    answer,
    complete,
    text,
)
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from channel_turns_helpers import CONV, KEY, _answer, _turns

from kiro_crew.acp.types import STOP_REASON_CANCELLED, STOP_REASON_MAX_TURN_REQUESTS
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.messaging.dispatch import DISCORD_DRIFT, ChannelTurn, Verdict, drive_turn
from kiro_crew.messaging.driver import UNFINISHED_STOP_REASONS
from kiro_crew.messaging.empty_turn_copy import STEP_LIMIT_TURN_NOTICE, UNFINISHED_TURN_NOTICE

_UNFINISHED = sorted(UNFINISHED_STOP_REASONS)
assert _UNFINISHED, "the driver names no unfinished stop reason"

DRIFTS = [
    pytest.param(frozenset(), id="default"),
    pytest.param(DISCORD_DRIFT, id="discord-drift"),
]
# What the provider streamed before the handle cut the turn, and the reply the
# record must hold for it. A whitespace-only partial counts as no text, as the
# driver reads it when it picks the separator.
PARTIALS = [
    pytest.param("half an answer", "half an answer\n\n" + UNFINISHED_TURN_NOTICE, id="after-text"),
    pytest.param("", UNFINISHED_TURN_NOTICE, id="textless"),
    pytest.param("  \n", UNFINISHED_TURN_NOTICE, id="whitespace"),
]


def _cut_off(stop_reason: str, partial: str) -> ScriptedProvider:
    """Some text (or none), then the handle ends the turn at its limit."""
    script = ([text(partial)] if partial else []) + [complete(stop_reason)]
    return ScriptedProvider(script)


class _BreakerAtThreshold(FakeSessions):
    """``record_failure`` as the real breaker answers at its threshold: it resets
    the session itself and returns True."""

    async def record_failure(self, key: str) -> bool:
        await super().record_failure(key)
        await self.reset(key)
        return True


# ── the record, the outcome and the chat say one thing ───────────────────────


@pytest.mark.parametrize("drift", DRIFTS)
@pytest.mark.parametrize(("partial", "recorded"), PARTIALS)
@pytest.mark.parametrize("stop_reason", _UNFINISHED)
def test_a_cut_off_turn_is_recorded_with_its_time_limit_sentence(
    stop_reason: str, partial: str, recorded: str, drift: Any
) -> None:
    sessions = FakeSessions(_cut_off(stop_reason, partial))
    recorder = Recorder()
    renderer = RecordingRenderer()

    outcome = _answer(_turns(sessions, recorder=recorder, drift=drift), renderer=renderer)

    assert UNFINISHED_TURN_NOTICE in "".join(renderer.shown), renderer.shown
    (record,) = recorder.records
    assert record.kind == "answered"
    assert record.reply_text == recorded, f"the record lacks what the chat showed: {record!r}"
    assert record.notice == "", "the sentence is the reply, not a second notice row"
    assert outcome.reply_text == recorded
    assert outcome.verdict is Verdict.FAILED and outcome.stop_reason == stop_reason
    assert sessions.count("record_failure") == 1 and sessions.count("reset") == 1


@pytest.mark.parametrize("stop_reason", _UNFINISHED)
def test_an_exchange_only_channel_persists_the_time_limit_sentence(stop_reason: str) -> None:
    persisted: list[tuple[str, str, bool]] = []
    sessions = FakeSessions(_cut_off(stop_reason, "half an answer"))
    turn = ChannelTurn(
        channel_type="weixin",
        conversation_id=CONV,
        agent="agentA",
        user_text="hi",
        renderer=RecordingRenderer(),
        session_key=KEY,
        approval_mode="auto",
        owner="",
        persist=lambda u, r, n: persisted.append((u, r, n)),
    )

    asyncio.run(drive_turn(turn, sessions=sessions, ctx_builder=RecordingCtxBuilder()))

    assert persisted == [("hi", "half an answer\n\n" + UNFINISHED_TURN_NOTICE, False)]


# ── a cut-off turn nobody heard still resets its session ─────────────────────


@pytest.mark.parametrize("drift", DRIFTS)
@pytest.mark.parametrize(("partial", "recorded"), PARTIALS)
@pytest.mark.parametrize("stop_reason", _UNFINISHED)
def test_an_undelivered_cut_off_turn_still_resets_its_session(
    stop_reason: str, partial: str, recorded: str, drift: Any
) -> None:
    sessions = FakeSessions(_cut_off(stop_reason, partial))
    recorder = Recorder()

    outcome = _answer(
        _turns(sessions, recorder=recorder, drift=drift),
        renderer=RecordingRenderer(delivery_failed=True),
    )

    assert outcome.verdict is Verdict.UNDELIVERED, "the sentence is text the chat never got"
    assert sessions.count("record_failure") == 1 and sessions.count("record_success") == 0
    assert sessions.count("reset") == 1, "the wedged runtime is left for the next message"
    assert [r.reply_text for r in recorder.records] == [recorded], "still recorded as said"


@pytest.mark.parametrize("delivery_failed", [None, True], ids=["delivered", "undelivered"])
@pytest.mark.parametrize("stop_reason", _UNFINISHED)
def test_at_the_breaker_threshold_a_cut_off_turn_resets_once(
    stop_reason: str, delivery_failed: Any
) -> None:
    """The failure that trips the breaker resets the session inside
    ``record_failure``; a second reset would end the successor a same-key
    message may have claimed meanwhile."""
    sessions = _BreakerAtThreshold(_cut_off(stop_reason, "half an answer"))

    _answer(_turns(sessions), renderer=RecordingRenderer(delivery_failed=delivery_failed))

    assert sessions.count("record_failure") == 1 and sessions.count("reset") == 1


@pytest.mark.parametrize("stop_reason", _UNFINISHED)
def test_a_cut_off_turn_whose_reset_fails_is_still_recorded(stop_reason: str) -> None:
    sessions = FakeSessions(_cut_off(stop_reason, "half an answer"), reset_raises=True)
    recorder = Recorder()

    outcome = _answer(
        _turns(sessions, recorder=recorder), renderer=RecordingRenderer(delivery_failed=True)
    )

    assert outcome.verdict is Verdict.UNDELIVERED and sessions.count("reset") == 1
    assert [r.kind for r in recorder.records] == ["answered"]


@pytest.mark.parametrize("stop_reason", _UNFINISHED)
def test_the_real_discord_renderer_whose_sends_fail_resets_the_cut_off_session(
    stop_reason: str,
) -> None:
    client = FakeDiscordClient(fail_sends=True)
    renderer = DiscordRenderer(client, "c1", DISCORD_CAPABILITIES, session_key=KEY)
    sessions = FakeSessions(_cut_off(stop_reason, "half an answer"))
    recorder = Recorder()

    outcome = _answer(_turns(sessions, recorder=recorder, drift=DISCORD_DRIFT), renderer=renderer)

    assert outcome.verdict is Verdict.UNDELIVERED
    assert sessions.count("record_failure") == 1 and sessions.count("reset") == 1
    assert [r.reply_text for r in recorder.records] == [
        "half an answer\n\n" + UNFINISHED_TURN_NOTICE
    ]


# ── every other turn is recorded as before ───────────────────────────────────


@pytest.mark.parametrize(
    ("script", "recorded"),
    [
        pytest.param(answer("the reply"), "the reply", id="end-turn"),
        pytest.param([text("partial"), complete(STOP_REASON_CANCELLED)], "partial", id="cancelled"),
        pytest.param(
            [text("partial"), complete(STOP_REASON_MAX_TURN_REQUESTS)],
            "partial\n\n" + STEP_LIMIT_TURN_NOTICE,
            id="request-cap",
        ),
    ],
)
@pytest.mark.parametrize("delivery_failed", [None, True], ids=["delivered", "undelivered"])
def test_a_turn_the_handle_did_not_cut_gets_no_time_limit_sentence_and_no_reset(
    script: list[Any], recorded: str, delivery_failed: Any
) -> None:
    sessions = FakeSessions(ScriptedProvider(script))
    recorder = Recorder()

    outcome = _answer(
        _turns(sessions, recorder=recorder),
        renderer=RecordingRenderer(delivery_failed=delivery_failed),
    )

    assert [r.reply_text for r in recorder.records] == [recorded]
    assert outcome.reply_text == recorded and sessions.count("reset") == 0
