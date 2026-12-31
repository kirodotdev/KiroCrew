"""A cron turn's post-token continue moves to ``agent.fallback_model`` on a throttle.

``_cron_stream_with_posttoken_resume`` (``slack/gateway_runtime/cron_dispatch.py``)
gives a cron turn one CONTINUE re-prompt on the live session after a transient
error that lands once text has streamed. Before this change a second throttle,
during that continue, failed the run: the fallback chain only ran inside
``stream_and_collect`` before any text or tool call, so a long sweep lost its
whole run to a throttle that another model could have served. These tests drive
the real ``stream_and_collect`` with a scripted session and check that, as the
dashboard (``_on_acp_posttoken_fallback``) and the sub-agent ladder already do,
the live session moves to the next configured candidate through
``advance_fallback_after_activity`` and that candidate gets its own continue,
never the task again; a spent chain, an empty chain and a plain 5xx still raise
after the one continue, as before. Kiro's per-user rate limit does too, unless the
request limit gate paces it: then the run continues again on the same model.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_END_TURN,
    AcpEvent,
    AcpPromptStats,
    TurnUsage,
)
from kiro_crew.agent_sdk import request_limit
from kiro_crew.llm_helpers import (
    TOOL_ACTIVITY_ATTR,
    TRANSIENT_RETRIES,
    TURN_FALLBACK_ATTR,
    fallback_story_of,
)
from kiro_crew.slack.gateway import _cron_stream_with_posttoken_resume
from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG

_PRIMARY = "primary-model"
_FALLBACK = "fb-1"
_SECOND_FALLBACK = "fb-2"


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _tool_call() -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-read", title="read_file")


def _end(credits: float = 2.0) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=TurnUsage(credits=credits)
    )


class _Throttled(Exception):
    """Script marker: the prompt fails with the given error after its text."""

    def __init__(
        self, error: Exception, credits: float, request_ids: tuple[str, ...] = ()
    ) -> None:
        super().__init__(str(error))
        self.error = error
        self.credits = credits
        self.request_ids = request_ids


def _throttle(*, throttle: bool = True, user_rate_limit: bool = False) -> AcpError:
    err = AcpError(
        "The model provider is throttling requests." if throttle else "backend 500 upstream error"
    )
    err.transient = True
    err.throttle = throttle
    err.user_rate_limit = user_rate_limit
    return err


class _Session:
    """One ACP session that answers each prompt from a per-model script.

    Each script is a list of events; a ``_Throttled`` entry ends the prompt on its
    error after the events before it streamed. The session records every prompt
    with the model it ran on, and installs fresh per-prompt billing stats as each
    prompt starts, so ``provider_last_turn_usage`` reads the interrupted prompt's
    credits the way the session handle does.
    """

    def __init__(self, scripts: dict[str, list[list[Any]]], *, advertised: list[str]) -> None:
        self._scripts = {m: list(s) for m, s in scripts.items()}
        self._advertised = advertised
        self.served_model = _PRIMARY
        self._model = _PRIMARY
        self.prompts: list[tuple[str, str]] = []
        self.set_model_calls: list[str] = []
        self.errors: list[Exception] = []
        # Models whose ``set_model`` refuses, as a still-throttled primary does
        # when the start-of-turn restore probe tries to move back to it.
        self.refused_models: set[str] = set()
        self.last_prompt_stats = AcpPromptStats()

    def available_models(self) -> list[dict[str, str]]:
        return [{"modelId": m} for m in self._advertised]

    async def set_model(self, model_id: str) -> None:
        self.set_model_calls.append(model_id)
        if model_id in self.refused_models:
            raise RuntimeError(f"{model_id} is still throttled")
        self.served_model = model_id
        self._model = model_id

    async def stream(self, message: str, **_kwargs: Any) -> AsyncIterator[AcpEvent]:
        self.prompts.append((self.served_model, message))
        scripts = self._scripts[self.served_model]
        script = scripts.pop(0) if len(scripts) > 1 else scripts[0]
        stats = AcpPromptStats()
        for ev in script:
            if isinstance(ev, _Throttled):
                stats.credits = ev.credits
                stats.request_ids = ev.request_ids
            elif ev.kind == EVENT_COMPLETE:
                stats.credits = ev.usage.credits
        self.last_prompt_stats = stats
        await asyncio.sleep(0)
        for ev in script:
            if isinstance(ev, _Throttled):
                self.errors.append(ev.error)
                raise ev.error
            yield ev


async def _resume(session: _Session, chain: tuple[str, ...]):
    with (
        patch("kiro_crew.slack.gateway.configured_fallback_chain", return_value=chain),
        patch("kiro_crew.slack.gateway.transient_retry_delay", return_value=0.0),
        patch("kiro_crew.llm_helpers.transient_retry_delay", return_value=0.0),
    ):
        return await _cron_stream_with_posttoken_resume(
            session,
            "sweep the week",
            job_name="return-sweep",
            directive_refusals=[],
            fallback_models=chain,
        )


@pytest.mark.asyncio
async def test_a_throttle_during_the_continue_moves_the_live_session_to_the_fallback() -> None:
    """The primary wrote text, throttled, got its one continue and throttled again:
    the session moves to the configured fallback, which gets a continue of its own
    and finishes; the result keeps every partial, in order, and the bill carries
    both interrupted prompts."""
    session = _Session(
        {
            _PRIMARY: [
                [
                    _text("Read Slack. "),
                    _Throttled(_throttle(), credits=1.0, request_ids=("cut-1",)),
                ],
                [
                    _text("Read mail. "),
                    _Throttled(_throttle(), credits=0.5, request_ids=("cut-2",)),
                ],
            ],
            _FALLBACK: [[_text("Read the calendar."), _end(credits=2.0)]],
        },
        advertised=[_PRIMARY, _FALLBACK],
    )

    text, carried = await _resume(session, (_FALLBACK,))

    assert text == "Read Slack. Read mail. Read the calendar."
    assert session.prompts == [
        (_PRIMARY, "sweep the week"),
        (_PRIMARY, _TRANSIENT_CONTINUE_MSG),
        (_FALLBACK, _TRANSIENT_CONTINUE_MSG),
    ], "the fallback gets a CONTINUE, never the task again"
    assert session.set_model_calls == [_FALLBACK]
    assert carried is not None and carried.credits == pytest.approx(1.5), (
        "both interrupted prompts are billed"
    )
    assert carried.request_ids == ("cut-1", "cut-2"), (
        "the carried usage keeps each interrupted prompt's backend request ids, "
        "so the interaction event can name them"
    )
    assert getattr(session, TURN_FALLBACK_ATTR) == (_PRIMARY, _FALLBACK), (
        "the sticky marker names the primary and the model that finished, "
        "so annotate_model_fallback and the usage row attribute the run"
    )


@pytest.mark.asyncio
async def test_a_throttle_after_a_tool_call_and_before_any_text_gets_the_continue() -> None:
    """The turn's only output so far is a tool call: the throttle gets the one
    continue on the primary, a throttle on that continue moves the live session to
    the fallback, and the fallback's continue finishes the run. The task is sent
    once, so the tool that already ran is not run again."""
    session = _Session(
        {
            _PRIMARY: [
                [_tool_call(), _Throttled(_throttle(), credits=1.0)],
                [_Throttled(_throttle(), credits=0.5)],
            ],
            _FALLBACK: [[_text("Two pull requests are open."), _end()]],
        },
        advertised=[_PRIMARY, _FALLBACK],
    )

    try:
        text, carried = await _resume(session, (_FALLBACK,))
    except AcpError as exc:
        pytest.fail(f"the throttle after the tool call failed the run: {exc}")

    assert text == "Two pull requests are open."
    assert session.prompts == [
        (_PRIMARY, "sweep the week"),
        (_PRIMARY, _TRANSIENT_CONTINUE_MSG),
        (_FALLBACK, _TRANSIENT_CONTINUE_MSG),
    ], "a continue on each model, never the task again"
    assert session.set_model_calls == [_FALLBACK]
    assert carried is not None and carried.credits == pytest.approx(1.5), (
        "both interrupted prompts are billed"
    )
    assert getattr(session, TURN_FALLBACK_ATTR) == (_PRIMARY, _FALLBACK)


@pytest.mark.asyncio
async def test_each_fallback_candidate_gets_exactly_one_continue() -> None:
    """A throttle on the first fallback's continue walks on to the second; the chain
    advances once per candidate and each candidate is sent exactly one CONTINUE."""
    session = _Session(
        {
            _PRIMARY: [
                [_text("a "), _Throttled(_throttle(), credits=1.0)],
                # The primary's continue is refused before it writes anything.
                [_Throttled(_throttle(), credits=0.5)],
            ],
            _FALLBACK: [[_text("b "), _Throttled(_throttle(), credits=1.0)]],
            _SECOND_FALLBACK: [[_text("c"), _end()]],
        },
        advertised=[_PRIMARY, _FALLBACK, _SECOND_FALLBACK],
    )

    text, carried = await _resume(session, (_FALLBACK, _SECOND_FALLBACK))

    assert text == "a b c"
    assert [m for m, _ in session.prompts] == [_PRIMARY, _PRIMARY, _FALLBACK, _SECOND_FALLBACK]
    assert [p for _, p in session.prompts[1:]] == [_TRANSIENT_CONTINUE_MSG] * 3
    assert session.set_model_calls == [_FALLBACK, _SECOND_FALLBACK]
    assert carried is not None and carried.credits == pytest.approx(2.5), (
        "every interrupted prompt is billed, textless or not"
    )


@pytest.mark.asyncio
async def test_a_spent_chain_raises_the_last_continues_error_with_its_story() -> None:
    """Every candidate throttles too: the run ends on the last continue's error, tagged
    as after tool activity so no caller replays the task, and the chain's story rides
    on it for the failure report."""
    session = _Session(
        {
            _PRIMARY: [[_text("a "), _Throttled(_throttle(), credits=1.0)]],
            _FALLBACK: [[_text("b "), _Throttled(_throttle(), credits=1.0)]],
        },
        advertised=[_PRIMARY, _FALLBACK],
    )

    with pytest.raises(AcpError) as info:
        await _resume(session, (_FALLBACK,))

    assert info.value is session.errors[-1], "the last continue's error, not the primary's"
    assert getattr(info.value, TOOL_ACTIVITY_ATTR, False) is True
    assert _PRIMARY in fallback_story_of(info.value)
    assert _FALLBACK in fallback_story_of(info.value)
    assert session.set_model_calls == [_FALLBACK]
    assert len(session.prompts) == 3, "one task, one continue per model, then the error"


@pytest.mark.asyncio
async def test_a_candidate_the_session_already_left_is_not_revisited() -> None:
    """The session sits on the chain's last candidate (the pre-token walk, or an
    earlier turn, published the sticky marker): a throttle after its continue has no
    candidate left to walk to, so the run raises instead of re-prompting a candidate
    the turn already found throttled."""
    session = _Session(
        {_SECOND_FALLBACK: [[_text("a "), _Throttled(_throttle(), credits=1.0)]]},
        advertised=[_PRIMARY, _FALLBACK, _SECOND_FALLBACK],
    )
    session.served_model = session._model = _SECOND_FALLBACK
    session.refused_models.add(_PRIMARY)  # the start-of-turn restore probe fails
    setattr(session, TURN_FALLBACK_ATTR, (_PRIMARY, _SECOND_FALLBACK))

    with pytest.raises(AcpError):
        await _resume(session, (_FALLBACK, _SECOND_FALLBACK))

    assert session.set_model_calls == [_PRIMARY], (
        "only the restore probe touched set_model; fb-1 sits before the active "
        "candidate and is never retried"
    )
    assert [m for m, _ in session.prompts] == [_SECOND_FALLBACK, _SECOND_FALLBACK]


@pytest.mark.asyncio
async def test_the_walk_resumes_after_the_candidate_the_session_is_on() -> None:
    """The marker names the chain's first candidate: a throttle after its continue
    moves on to the second, so the marker only skips what the session already left."""
    session = _Session(
        {
            _FALLBACK: [
                [_text("a "), _Throttled(_throttle(), credits=1.0)],
                [_Throttled(_throttle(), credits=0.5)],  # its continue, refused before text
            ],
            _SECOND_FALLBACK: [[_text("b"), _end()]],
        },
        advertised=[_PRIMARY, _FALLBACK, _SECOND_FALLBACK],
    )
    session.served_model = session._model = _FALLBACK
    session.refused_models.add(_PRIMARY)  # the start-of-turn restore probe fails
    setattr(session, TURN_FALLBACK_ATTR, (_PRIMARY, _FALLBACK))

    text, _ = await _resume(session, (_FALLBACK, _SECOND_FALLBACK))

    assert text == "a b"
    assert session.set_model_calls == [_PRIMARY, _SECOND_FALLBACK]
    assert getattr(session, TURN_FALLBACK_ATTR) == (_PRIMARY, _SECOND_FALLBACK)


@pytest.mark.asyncio
async def test_an_empty_chain_keeps_the_one_continue_and_then_raises() -> None:
    """``agent.fallback_model = ""``: today's behaviour, byte for byte. One continue
    on the primary, then the second throttle fails the run; no model swap."""
    session = _Session(
        {_PRIMARY: [[_text("a "), _Throttled(_throttle(), credits=1.0)]]},
        advertised=[_PRIMARY, _FALLBACK],
    )

    with pytest.raises(AcpError) as info:
        await _resume(session, ())

    assert session.set_model_calls == []
    assert len(session.prompts) == 2
    assert getattr(info.value, TOOL_ACTIVITY_ATTR, False) is True
    assert fallback_story_of(info.value) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(_throttle(throttle=False), id="plain-5xx"),
        pytest.param(_throttle(user_rate_limit=True), id="per-user-rate-limit"),
    ],
)
async def test_an_error_another_model_cannot_serve_does_not_walk_the_chain(error) -> None:
    """A plain 5xx is not the model's fault and Kiro's per-user rate limit counts every
    model, so neither moves the session: the one continue is spent and the run fails,
    with the chain untouched."""
    session = _Session(
        {_PRIMARY: [[_text("a "), _Throttled(error, credits=1.0)]]},
        advertised=[_PRIMARY, _FALLBACK],
    )

    with pytest.raises(AcpError):
        await _resume(session, (_FALLBACK,))

    assert session.set_model_calls == []
    assert len(session.prompts) == 2
    assert not hasattr(session, TURN_FALLBACK_ATTR)


def _user_limit() -> _Throttled:
    return _Throttled(_throttle(user_rate_limit=True), credits=1.0)


@pytest.mark.asyncio
async def test_a_user_limit_the_gate_paces_continues_the_run_until_it_ends(monkeypatch) -> None:
    """Kiro can refuse any model call of a long job. With the gate on, every refusal
    after output continues the job on the same model, and so does one that ends a
    continue before its first output."""
    monkeypatch.setattr(request_limit, "paces", lambda exc: exc.user_rate_limit)
    session = _Session(
        {
            _PRIMARY: [
                [_text("a "), _user_limit()],
                [_text("b "), _user_limit()],
                [_tool_call(), _user_limit()],
                *[[_user_limit()] for _ in range(TRANSIENT_RETRIES)],
                [_text("c"), _end()],
            ]
        },
        advertised=[_PRIMARY, _FALLBACK],
    )

    text, carried = await _resume(session, (_FALLBACK,))

    assert text == "a b c"
    refused = 3 + TRANSIENT_RETRIES
    assert carried is not None
    assert carried.credits == pytest.approx(refused * 1.0)
    assert session.set_model_calls == []
    assert session.prompts == [
        (_PRIMARY, "sweep the week"),
        *[(_PRIMARY, _TRANSIENT_CONTINUE_MSG)] * refused,
    ]


@pytest.mark.asyncio
async def test_the_fallback_gets_every_retry_of_a_paced_refusal(monkeypatch) -> None:
    """The throttle that moved the session is the primary's, so it does not count among the
    refusals in a row, and a continue that brought nothing is taken back."""
    monkeypatch.setattr(request_limit, "paces", lambda exc: exc.user_rate_limit)
    session = _Session(
        {
            _PRIMARY: [
                [_text("a "), _Throttled(_throttle(), credits=1.0)],
                [_Throttled(_throttle(), credits=0.0)],
            ],
            _FALLBACK: [*[[_user_limit()] for _ in range(TRANSIENT_RETRIES)], [_text("b"), _end()]],
        },
        advertised=[_PRIMARY, _FALLBACK],
    )
    taken_back: list[str] = []

    async def _discard() -> bool:
        taken_back.append(session.served_model)
        return True

    monkeypatch.setattr(session, "discard_unanswered_prompt", _discard, raising=False)

    text, _ = await _resume(session, (_FALLBACK,))

    assert text == "a b"
    assert taken_back == [_FALLBACK] * (1 + TRANSIENT_RETRIES)


@pytest.mark.asyncio
async def test_a_continue_the_user_limit_never_lets_start_ends_the_run(monkeypatch) -> None:
    monkeypatch.setattr(request_limit, "paces", lambda exc: exc.user_rate_limit)
    session = _Session(
        {_PRIMARY: [[_text("a "), _user_limit()], [_user_limit()]]},
        advertised=[_PRIMARY, _FALLBACK],
    )

    with pytest.raises(AcpError):
        await _resume(session, (_FALLBACK,))

    # The task, the one continue, and TRANSIENT_RETRIES more.
    assert len(session.prompts) == 2 + TRANSIENT_RETRIES
    assert session.set_model_calls == []


@pytest.mark.asyncio
async def test_a_continue_that_lands_on_the_primary_never_swaps() -> None:
    """The first continue finishes the turn: no swap, no marker, one carried bill."""
    session = _Session(
        {
            _PRIMARY: [
                [_text("a "), _Throttled(_throttle(), credits=1.0)],
                [_text("b"), _end()],
            ]
        },
        advertised=[_PRIMARY, _FALLBACK],
    )

    text, carried = await _resume(session, (_FALLBACK,))

    assert text == "a b"
    assert session.set_model_calls == []
    assert carried is not None and carried.credits == pytest.approx(1.0)
    assert not hasattr(session, TURN_FALLBACK_ATTR)


@pytest.mark.asyncio
async def test_on_resume_settles_every_interrupted_attempt() -> None:
    """``on_resume`` (the caller's ``settle_turn``) runs once per interrupted prompt:
    the task's attempt before the primary's continue, and the primary's continue
    before the fallback's, so a late inline mark of either is never held under the
    next attempt's token."""
    session = _Session(
        {
            _PRIMARY: [
                [_text("a "), _Throttled(_throttle(), credits=1.0)],
                [_text("b "), _Throttled(_throttle(), credits=1.0)],
            ],
            _FALLBACK: [[_text("c"), _end()]],
        },
        advertised=[_PRIMARY, _FALLBACK],
    )
    settled: list[int] = []
    with (
        patch("kiro_crew.slack.gateway.configured_fallback_chain", return_value=(_FALLBACK,)),
        patch("kiro_crew.slack.gateway.transient_retry_delay", return_value=0.0),
        patch("kiro_crew.llm_helpers.transient_retry_delay", return_value=0.0),
    ):
        text, _ = await _cron_stream_with_posttoken_resume(
            session,
            "sweep the week",
            job_name="return-sweep",
            directive_refusals=[],
            on_resume=lambda: settled.append(len(session.prompts)),
            fallback_models=(_FALLBACK,),
        )

    assert text == "a b c"
    assert settled == [1, 2], "settled after the task's attempt and after the primary's continue"
