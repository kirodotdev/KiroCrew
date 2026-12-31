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

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import METHOD_PROMPT, AcpPromptStats
from kiro_crew.llm_helpers import (
    _TRANSIENT_RETRIES,
    FALLBACK_CANDIDATE_ATTEMPTS,
    stream_and_collect,
)
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PROMPT = "Post the daily digest to #team."


@pytest.fixture
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("throttle_retry_delay", "transient_retry_delay"):
        monkeypatch.setattr(f"kiro_crew.llm_helpers.{name}", lambda *_a, **_k: 0.0)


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
