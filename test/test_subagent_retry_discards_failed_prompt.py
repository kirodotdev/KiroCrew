"""A sub-agent's retry drops its failed prompt from the backend's history first.

On KAS a prompt that fails before any output (a throttle, a 5xx) keeps its user row.
``_stream_with_transient_retry`` (``subagent_manager/run_turn.py``) sends the same task
again on the same session after a parked run wakes, on a fallback candidate and in its
same-model retry. Each of those re-sends first calls the provider's
``discard_unanswered_prompt``, as the dashboard's retry and ``stream_and_collect`` do, so
the sub-agent reads its task once.

The session double below keeps a row for every prompt and drops the last one on
``discard_unanswered_prompt`` only while it is unanswered, as
``acp/session_handle_kas.py`` does.
"""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from overload_fakes import backoff
from subagent_turn_resilience_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _close_subagent_managers,
    _complete_event,
    _manager,
    _mock_sessions,
    _spawn_and_wait,
    _text_event,
    _TransientError,
)
from test_subagent_turn_resilience_retry import (
    _THROTTLE_TEXT,
    _queued_manager,
    _spawn_with_queue,
)

from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.llm_helpers import FALLBACK_CANDIDATE_ATTEMPTS, TRANSIENT_RETRIES

pytestmark = pytest.mark.usefixtures("healthy_host_memory")


class _KasRows:
    """The user rows of one KAS session whose first *failures* prompts fail before output."""

    def __init__(self, failures: int, error: Callable[[], Exception]) -> None:
        self.failures = failures
        self.error = error
        self.rows: list[object] = []
        self.unanswered = False
        self.discards = 0

    def stream(self, msg: object, *_args: object, **_kwargs: object):
        async def _gen():
            self.rows.append(msg)
            self.unanswered = True
            if self.failures > 0:
                self.failures -= 1
                raise self.error()
            self.unanswered = False
            yield _text_event("task done")
            yield _complete_event()

        return _gen()

    async def discard_unanswered_prompt(self) -> bool:
        self.discards += 1
        if not self.unanswered:
            return False
        self.rows.pop()
        self.unanswered = False
        return True


def _on(provider: MagicMock, session: _KasRows) -> None:
    provider.discard_unanswered_prompt = AsyncMock(side_effect=session.discard_unanswered_prompt)


@pytest.mark.asyncio
async def test_a_same_model_retry_leaves_the_task_once():
    session = _KasRows(2, lambda: _TransientError("backend 500"))
    sessions = _mock_sessions(session.stream)
    _on(sessions._provider, session)

    with patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0):
        info = await _spawn_and_wait(_manager(sessions))

    assert info.error == ""
    assert "task done" in info.result
    assert session.rows == ["built_message"]
    assert session.discards == 2


@pytest.mark.parametrize("candidate_failures", range(FALLBACK_CANDIDATE_ATTEMPTS))
@pytest.mark.asyncio
async def test_a_fallback_candidate_reads_the_task_once(candidate_failures: int):
    """The same-model budget is spent; the candidate answers on its Nth attempt."""
    failures = 1 + TRANSIENT_RETRIES + candidate_failures
    session = _KasRows(failures, lambda: _TransientError("backend throttle"))
    sessions = _mock_sessions(session.stream)
    provider = sessions._provider
    _on(provider, session)
    provider.available_models = MagicMock(return_value=[{"modelId": "fb-1"}])
    provider.served_model = provider._model = "primary-model"

    async def _move(model_id: str) -> None:
        provider.served_model = provider._model = model_id

    provider.set_model = AsyncMock(side_effect=_move)

    with (
        patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0),
        patch("kiro_crew.subagent.configured_fallback_chain", return_value=("fb-1",)),
    ):
        info = await _spawn_and_wait(_manager(sessions))

    assert info.error == ""
    assert info.resolved_model == "fb-1"
    assert session.rows == ["built_message"]
    assert session.discards == failures


@pytest.mark.asyncio
async def test_a_run_woken_after_a_throttle_park_reads_the_task_once():
    session = _KasRows(1, lambda: AcpError(_THROTTLE_TEXT, transient=True))
    mgr, parks = await _queued_manager(session.stream)
    _on(mgr._sessions._provider, session)
    coordinator = await mgr.dependency_coordinator_async()
    coordinator._backoff = backoff(0.01, 0.02)

    info = await _spawn_with_queue(mgr)

    assert parks == [True], parks
    assert info.error == "", info.error
    assert session.rows == ["built_message"]
    assert session.discards == 1
