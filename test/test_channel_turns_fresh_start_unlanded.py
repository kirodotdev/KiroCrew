"""A channel conversation's first turn that never lands leaves its session-start context owed.

A fresh session's first prompt is the only one that carries the session-start
context (the agent system prompt block, the skills index, the member section, the
response preferences, the memory index). ``get_or_create`` hands the session's
one-shot first-turn observation to the claim that takes it, so every later claim
on the same live session reads ``is_new=False``. When that first turn does not
land -- a Stop (the backend drops a cancelled turn from its own log), an error
terminal, a stream that ended with no completion -- nothing in the conversation
holds that context any more. The next turn must re-send it, as a slim resume that
did not land already does through the re-injection flag.

The test drives the real :class:`~kiro_crew.messaging.dispatch.ChannelTurns`
pipeline and its real :class:`~kiro_crew.messaging.turn_bracket.TurnBracket`, and
counts what the next turn's ``build_message`` is told.
"""

from __future__ import annotations

import pytest
from channel_turn_fakes import (
    FakeSessions,
    RecordingCtxBuilder,
    ScriptedProvider,
    answer,
    compaction_status,
    complete,
    text,
)
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from channel_turns_helpers import _answer, _turns

from kiro_crew.acp.types import EVENT_TEXT_CHUNK, STOP_REASON_COMPACTION_FAILED, AcpEvent
from kiro_crew.messaging.dispatch import Verdict


def _owes_session_start(build: dict) -> bool:
    """Whether a build is told to carry the session-start context."""
    return bool(build["is_new"]) or build.get("needs_reinjection") is True


def _two_turns(first_turn: list) -> tuple[RecordingCtxBuilder, ScriptedProvider, list]:
    provider = ScriptedProvider(first_turn, answer("second reply"))
    # The real manager reports the fresh observation to the first claim only.
    sessions = FakeSessions(provider, is_new=[True, False], resumed=False)
    ctx = RecordingCtxBuilder(ledger=sessions.ledger)
    turns = _turns(sessions, ctx=ctx)
    verdicts = [
        _answer(turns, message="write the release notes").verdict,
        _answer(turns, message="shorter, please").verdict,
    ]
    return ctx, provider, verdicts


@pytest.mark.parametrize(
    "first_turn",
    [
        pytest.param([text("Here is a first draft of"), complete("cancelled")], id="stopped"),
        pytest.param([text("partial"), complete("error: internal")], id="error-terminal"),
        pytest.param([text("partial")], id="no-completion"),
    ],
)
def test_the_turn_after_an_unlanded_first_turn_carries_the_session_start(first_turn) -> None:
    ctx, provider, verdicts = _two_turns(first_turn)

    assert len(provider.prompts) == 2, verdicts
    assert ctx.builds[0]["is_new"] is True, "the first turn was the session's start"
    assert _owes_session_start(ctx.builds[1]), (
        "the first turn never landed, so the next prompt must carry the session-start "
        f"context again; it was built is_new={ctx.builds[1]['is_new']} "
        f"needs_reinjection={ctx.builds[1].get('needs_reinjection')}"
    )


def test_a_landed_first_turn_owes_nothing_to_the_next() -> None:
    ctx, provider, verdicts = _two_turns(answer("the draft"))

    assert verdicts == [Verdict.ANSWERED, Verdict.ANSWERED]
    assert not _owes_session_start(ctx.builds[1]), "a landed start is not sent twice"
    assert ctx.builds[1].get("needs_reinjection") is False


def test_the_debt_is_paid_once() -> None:
    provider = ScriptedProvider(
        [text("Here is a first draft of"), complete("cancelled")],
        answer("second reply"),
        answer("third reply"),
    )
    sessions = FakeSessions(provider, is_new=[True, False], resumed=False)
    ctx = RecordingCtxBuilder(ledger=sessions.ledger)
    turns = _turns(sessions, ctx=ctx)
    for message in ("first", "second", "third"):
        _answer(turns, message=message)

    owed = [_owes_session_start(build) for build in ctx.builds]
    assert owed == [True, True, False], owed


def test_a_first_turn_handed_back_is_not_also_owed_as_a_re_injection() -> None:
    """The memory pool refused the build: the observation goes back, the flag stays down."""
    from kiro_crew.executors import EmbedAdmissionTimeout

    provider = ScriptedProvider()
    sessions = FakeSessions(provider, is_new=True, resumed=False)
    handed_back: list[bool] = []
    sessions.rearm_first_turn = lambda _key, _prov, *, resumed: handed_back.append(  # type: ignore[attr-defined]
        resumed
    )
    ctx = RecordingCtxBuilder(build_raises=EmbedAdmissionTimeout("busy"), ledger=sessions.ledger)

    assert _answer(_turns(sessions, ctx=ctx)).verdict is Verdict.MEMORY_REFUSED

    assert handed_back == [False], "the next claim reads the session as new again"
    assert sessions.count("mark_reinjection") == 0, "and is not told to re-inject on top"


def test_a_fresh_start_replayed_after_a_throttled_compaction_owes_nothing_more() -> None:
    """The replay's fresh claim landed, so the session start reached the model."""
    notice = AcpEvent(kind=EVENT_TEXT_CHUNK, text="Compacting...\n\n", control_notice=True)
    throttled = ScriptedProvider(
        [compaction_status("started"), notice, complete(STOP_REASON_COMPACTION_FAILED)],
        transient=True,
    )
    replay = ScriptedProvider(answer("first reply"), answer("second reply"))
    # The reset successor is a new session of its own; its next claim is warm.
    sessions = FakeSessions(throttled, replay, is_new=[True, True, False], resumed=False)
    ctx = RecordingCtxBuilder(ledger=sessions.ledger)
    turns = _turns(sessions, ctx=ctx)

    verdicts = [_answer(turns, message=m).verdict for m in ("first", "second")]

    assert verdicts == [Verdict.ANSWERED, Verdict.ANSWERED]
    assert replay.prompts and throttled.prompts
    assert not _owes_session_start(ctx.builds[-1]), [
        (b["is_new"], b.get("needs_reinjection")) for b in ctx.builds
    ]


@pytest.mark.parametrize(
    "stopped", [True, False], ids=["stopped-during-prepare", "nothing-to-send"]
)
def test_a_first_turn_ended_in_prepare_is_handed_back(stopped: bool) -> None:
    """Nothing was prompted: the next claim reads the session as new, with no flag on top."""
    provider = ScriptedProvider(answer("must not run"))
    sessions = FakeSessions(provider, is_new=True, resumed=False)
    handed_back: list[bool] = []
    sessions.rearm_first_turn = lambda _key, _prov, *, resumed: handed_back.append(  # type: ignore[attr-defined]
        resumed
    )

    async def _prepare(_provider: object, prompt: str) -> str:
        if stopped:
            sessions.stop_gen += 1
            return prompt
        return ""

    outcome = _answer(_turns(sessions), prepare=_prepare)

    assert provider.prompts == []
    assert outcome.verdict is (Verdict.ABANDONED if stopped else Verdict.EMPTY)
    assert handed_back == [False]
    assert sessions.count("mark_reinjection") == 0
