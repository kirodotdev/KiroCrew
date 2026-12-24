"""A background turn's transient retry drops the failed prompt from the backend's history.

On KAS a prompt that fails before any output (a throttle, a 5xx) still leaves its
user row in the engine's history. The dashboard's retry rewinds that row before it
re-sends (``discard_unanswered_prompt``), so the model reads the prompt once.
``stream_and_collect`` runs a cron job's first prompt, a heartbeat, a workflow step,
an app pooled task and consolidation, and re-sends the same prompt on the same session
in its same-model retry and its fallback-chain walk. Without the rewind the model
reads one copy per failed attempt.

The fake session below appends a user row for every prompt, keeps it when the prompt
fails before any output, and removes the last row on ``discard_unanswered_prompt``
only while it is unanswered, as ``acp/session_handle_kas.py`` does. The last test runs
the real ``AcpSessionHandle`` over a scripted KAS runtime.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from test_kas_unanswered_prompt_rewind import (
    _REVERT,
    _REVERTED,
    _TEXT,
    _THROTTLE,
    _make,
    _row_assigned,
)

from kiro_crew.acp.client import AcpError, AcpPromptBusy, AcpTimeoutError
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import METHOD_PROMPT, STOP_REASON_TOOL_STALL, AcpPromptStats
from kiro_crew.llm_helpers import (
    _TRANSIENT_RETRIES,
    FALLBACK_CANDIDATE_ATTEMPTS,
    TOOL_ACTIVITY_ATTR,
    provider_last_turn_usage,
    stream_and_collect,
)
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PROMPT = "Post the daily digest to #team."


@pytest.fixture
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("throttle_retry_delay", "transient_retry_delay"):
        monkeypatch.setattr(f"kiro_crew.llm_helpers.{name}", lambda *_a, **_k: 0.0)
    monkeypatch.setattr("kiro_crew.llm_helpers._PROMPT_BUSY_DELAY", 0.0)


class _KasSession:
    """One KAS session whose first *failures* prompts fail before any output."""

    def __init__(self, failures: int, *, throttle: bool = False) -> None:
        self.failures = failures
        self.throttle = throttle
        self.history: list[str] = []  # the user rows the model reads
        self._unanswered = False
        self.discards = 0
        self.last_prompt_stats = AcpPromptStats()
        self.served_model = "primary-model"

    async def stream(self, message: str, **_kwargs: Any) -> AsyncIterator[LLMEvent]:
        self.history.append(message)
        self._unanswered = True
        self.last_prompt_stats = AcpPromptStats()
        if self.failures > 0:
            self.failures -= 1
            err = AcpError("Prompt error: {'message': 'Internal error: Internal server error'}")
            err.transient = True
            err.throttle = self.throttle
            raise err
        self._unanswered = False
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Posted.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def discard_unanswered_prompt(self) -> bool:
        self.discards += 1
        if not self._unanswered or not self.history:
            return False
        self.history.pop()
        self._unanswered = False
        return True

    def available_models(self) -> list[dict]:
        return [{"modelId": "fb-1"}]

    async def set_model(self, model_id: str) -> None:
        self.served_model = model_id

    async def cancel(self) -> None:
        return None


class _SingleDispatchSession:
    """A provider whose first dispatch asks each retry path to send again."""

    def __init__(self, case: str) -> None:
        self.case = case
        self.calls: list[str] = []
        self.cancels = 0
        self.shutdowns = 0
        self.discards = 0
        self.models: list[str] = []
        self.first_error: AcpError | None = None
        self.last_prompt_stats = AcpPromptStats()
        self.served_model = "primary-model"
        self._model = "primary-model"

    def _error(self) -> AcpError:
        if self.case == "prompt_busy":
            return AcpPromptBusy("prompt already in progress")
        if self.case == "rejected_model":
            error = AcpError("model 'auto' not available")
            error.rejected_model = "auto"  # type: ignore[attr-defined]
            error.advertised = ["fb-1"]  # type: ignore[attr-defined]
            return error
        return AcpError("temporary backend error", transient=True)

    async def stream(self, message: str, **_kwargs: Any) -> AsyncIterator[LLMEvent]:
        self.calls.append(message)
        stats = AcpPromptStats()
        stats.credits = 1.25
        self.last_prompt_stats = stats
        if self.case == "tool_stall" and len(self.calls) == 1:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Drafting.")
            yield LLMEvent(
                kind=EVENT_COMPLETE,
                stop_reason=STOP_REASON_TOOL_STALL,
                title="Editing notes.md",
                text="silence_timer=builtin: no frame for this call in 301s (bound 300s)",
            )
            return
        failing = len(self.calls) == 1 or (
            self.case == "fallback_chain" and len(self.calls) <= _TRANSIENT_RETRIES + 1
        )
        if failing:
            error = self._error()
            if self.first_error is None:
                self.first_error = error
            raise error
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Posted.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def cancel(self) -> None:
        self.cancels += 1

    async def shutdown(self) -> None:
        self.shutdowns += 1

    async def discard_unanswered_prompt(self) -> bool:
        self.discards += 1
        return True

    def available_models(self) -> list[dict[str, str]]:
        return [{"modelId": "fb-1"}]

    async def set_model(self, model_id: str) -> None:
        self.models.append(model_id)
        self.served_model = model_id
        self._model = model_id


@pytest.mark.parametrize(
    ("case", "options"),
    [
        ("prompt_busy", {}),
        ("transient", {}),
        ("rejected_model", {"model_fallback": True}),
        ("fallback_chain", {"fallback_models": ["fb-1"]}),
        ("tool_stall", {}),
    ],
    ids=["prompt-busy", "transient", "rejected-model", "fallback-chain", "tool-stall"],
)
@pytest.mark.asyncio
async def test_single_dispatch_sends_once_and_raises_instead_of_resending(
    no_backoff: None, case: str, options: dict[str, Any]
) -> None:
    session = _SingleDispatchSession(case)

    with pytest.raises(AcpError) as raised:
        await stream_and_collect(  # type: ignore[arg-type]
            session, _PROMPT, single_dispatch=True, **options
        )

    assert session.calls == [_PROMPT]
    assert session.cancels == session.shutdowns == session.discards == 0
    assert session.models == []
    assert getattr(raised.value, TOOL_ACTIVITY_ATTR) is False
    if case == "tool_stall":
        assert isinstance(raised.value, AcpTimeoutError)
        assert raised.value.partial_output == "Drafting."
        assert raised.value.transient is False
    else:
        assert raised.value is session.first_error
    assert provider_last_turn_usage(session).credits == 1.25


class _CutShortSession(_SingleDispatchSession):
    """A provider whose one turn ends with the *complete* fields after part of an answer."""

    def __init__(self, **complete: Any) -> None:
        super().__init__("cut-short")
        self.complete = complete

    async def stream(self, message: str, **_kwargs: Any) -> AsyncIterator[LLMEvent]:
        self.calls.append(message)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Hi Sam, could the")
        yield LLMEvent(kind=EVENT_COMPLETE, **self.complete)


@pytest.mark.parametrize(
    "complete",
    [
        {"stop_reason": "max_tokens"},
        {"stop_reason": "refusal"},
        {"stop_reason": "cancelled"},
        # What the client synthesizes after a silent stall, and after a tool interrupt.
        {"stop_reason": "end_turn", "synthetic_completion": True},
        {"stop_reason": "", "tool_interrupted": True},
    ],
    ids=["max-tokens", "refusal", "cancelled", "synthesized", "tool-interrupted"],
)
@pytest.mark.asyncio
async def test_single_dispatch_refuses_a_turn_that_ended_early(complete: dict[str, Any]) -> None:
    session = _CutShortSession(**complete)

    with pytest.raises(AcpError, match="before it finished") as raised:
        await stream_and_collect(session, _PROMPT, single_dispatch=True)  # type: ignore[arg-type]

    assert session.calls == [_PROMPT]
    assert raised.value.transient is False


@pytest.mark.asyncio
async def test_without_single_dispatch_a_token_limited_turn_keeps_its_text() -> None:
    session = _CutShortSession(stop_reason="max_tokens")

    answer = await stream_and_collect(session, _PROMPT)  # type: ignore[arg-type]

    assert answer == "Hi Sam, could the"


class _WakeSession(_SingleDispatchSession):
    """A provider whose engine started a turn on its own that a tool call stalls."""

    def __init__(self) -> None:
        super().__init__("wake")
        self.unsolicited = 0

    async def stream_unsolicited(self) -> AsyncIterator[LLMEvent]:
        self.unsolicited += 1
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Drafting.")
        yield LLMEvent(
            kind=EVENT_COMPLETE,
            stop_reason=STOP_REASON_TOOL_STALL,
            title="Editing notes.md",
            text="silence_timer=builtin: no frame for this call in 301s (bound 300s)",
        )


@pytest.mark.asyncio
async def test_single_dispatch_sends_no_continuation_after_an_agent_started_turn() -> None:
    session = _WakeSession()

    with pytest.raises(AcpTimeoutError):
        await stream_and_collect(  # type: ignore[arg-type]
            session, _PROMPT, single_dispatch=True, agent_started=True
        )

    assert (session.unsolicited, session.calls) == (1, [])


@pytest.mark.asyncio
async def test_a_retried_background_turn_leaves_one_copy_of_its_prompt(no_backoff: None) -> None:
    session = _KasSession(failures=2)
    text = await stream_and_collect(session, _PROMPT)  # type: ignore[arg-type]

    assert text == "Posted."
    assert session.history.count(_PROMPT) == 1, session.history


@pytest.mark.parametrize("candidate_failures", range(FALLBACK_CANDIDATE_ATTEMPTS))
@pytest.mark.asyncio
async def test_a_fallback_candidate_reads_the_prompt_once(
    no_backoff: None, candidate_failures: int
) -> None:
    """The same-model budget is spent; the chain's candidate answers on its Nth attempt."""
    session = _KasSession(failures=_TRANSIENT_RETRIES + 1 + candidate_failures, throttle=True)
    text = await stream_and_collect(  # type: ignore[arg-type]
        session, _PROMPT, fallback_models=["fb-1"]
    )

    assert text == "Posted."
    assert session.served_model == "fb-1"
    assert session.history.count(_PROMPT) == 1, session.history


@pytest.mark.asyncio
async def test_a_turn_that_answers_first_time_rewinds_nothing() -> None:
    session = _KasSession(failures=0)
    text = await stream_and_collect(session, _PROMPT)  # type: ignore[arg-type]

    assert text == "Posted."
    assert session.discards == 0
    assert session.history == [_PROMPT]


class _HandleProvider:
    """The real session handle as ``stream_and_collect`` reaches it through its provider."""

    def __init__(self, handle: AcpSessionHandle) -> None:
        self._handle = handle

    def stream(self, message: str, **_kwargs: Any):
        return self._handle.prompt(message, timeout=FALLBACK_TIMEOUT_SECS)

    async def discard_unanswered_prompt(self) -> bool:
        return await self._handle.discard_unanswered_prompt()

    @property
    def last_prompt_stats(self):
        return self._handle.last_prompt_stats

    async def cancel(self) -> None:
        return None


@pytest.mark.asyncio
async def test_a_kas_background_turn_retried_twice_rewinds_each_failed_row(
    no_backoff: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="kiro_crew.llm_helpers")
    handle, runtime = _make(
        [
            ([_row_assigned("row-1")], None, _THROTTLE),
            _REVERTED,
            ([_row_assigned("row-2")], None, _THROTTLE),
            _REVERTED,
            ([_row_assigned("row-3"), _TEXT], {"stopReason": "end_turn"}, None),
        ]
    )
    text = await stream_and_collect(_HandleProvider(handle), _PROMPT)  # type: ignore[arg-type]

    # Each failed prompt's row is rewound before the same prompt goes out again.
    assert [(method, params.get("messageId")) for method, params in runtime.requests] == [
        (METHOD_PROMPT, None),
        (_REVERT, "row-1"),
        (METHOD_PROMPT, None),
        (_REVERT, "row-2"),
        (METHOD_PROMPT, None),
    ]
    assert text == "hi"
    # Each landed rewind is logged, as the dashboard's retry logs its own.
    dropped = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.llm_helpers" and "dropped the failed prompt" in r.getMessage()
    ]
    assert len(dropped) == 2
