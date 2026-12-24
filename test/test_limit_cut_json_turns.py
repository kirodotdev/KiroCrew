"""A JSON reply cut at a limit is a failed turn, never an answer.

A turn that ends at ``max_tokens`` or ``max_turn_requests`` carries cut text, and a
complete record nested in a cut object still parses. Only the model's stream is faked:
the collectors, the parsing and each caller's own failure path run.
"""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from history_consolidation_retry_helpers import KEY, _make_consolidator, _seed_log

from kiro_crew import history_consolidation as consolidation_facade
from kiro_crew import task_executor
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.agent_sdk.drivers.acp_vocab import LIMIT_STOP_REASONS, AcpTimeoutError
from kiro_crew.knowledge.extractor import EntityExtractor, extraction_failed
from kiro_crew.knowledge.llm_pool_session import SessionWorker
from kiro_crew.llm_helpers import run_bg_oneliner, stream_and_collect, stream_and_collect_json
from kiro_crew.task_models import Project, Task, TaskStatus

LIMITS = sorted(LIMIT_STOP_REASONS)

#: Cut inside its list, after one complete nested record.
CUT = '{"lessons": [{"rule": "use tabs"}, {"rule": "nev'


def _events(text: str, stop_reason: str) -> list[AcpEvent]:
    return [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text=text),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=stop_reason),
    ]


def _provider(text: str, stop_reason: str) -> MagicMock:
    async def _stream(_message, **_kwargs):
        for event in _events(text, stop_reason):
            yield event

    provider = MagicMock()
    provider.stream = _stream
    return provider


def _bg_sessions(text: str, stop_reason: str) -> SimpleNamespace:
    async def _prompt(_message, **_kwargs):
        for event in _events(text, stop_reason):
            yield event

    session = SimpleNamespace(prompt=_prompt, destroy=AsyncMock())
    return SimpleNamespace(get_bg_session=AsyncMock(return_value=session))


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", LIMITS)
async def test_the_json_collector_raises_and_the_text_one_returns(reason: str) -> None:
    with pytest.raises(AcpTimeoutError, match=reason) as excinfo:
        await stream_and_collect_json(_provider(CUT, reason), "p")
    assert excinfo.value.partial_output == CUT
    assert excinfo.value.transient is False

    assert await stream_and_collect(_provider(CUT, reason), "p") == CUT


@pytest.mark.asyncio
async def test_a_finished_json_turn_still_parses() -> None:
    assert await stream_and_collect_json(_provider('{"a": 1}', "end_turn"), "p") == {"a": 1}


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_free_memory")
@pytest.mark.parametrize("reason", LIMITS)
async def test_a_oneliner_raises_only_when_asked(reason: str) -> None:
    with pytest.raises(AcpTimeoutError, match=reason):
        await run_bg_oneliner(_bg_sessions(CUT, reason), "p", limits_fail=True)

    assert await run_bg_oneliner(_bg_sessions(CUT, reason), "p") == CUT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ('{"ok": false, "issue": "The diff removes the permission ch', "max_tokens"),
        ("I'll read the files first", "max_turn_requests"),
    ],
)
async def test_a_cut_self_review_fails_the_step_and_keeps_its_usage_row(
    reply: str, reason: str, tmp_path
) -> None:
    run = Project(spec_path=str(tmp_path / "spec.md"), spec_content="s")
    run.task_id = "review_cut"
    run.branch_name = ""  # non-git run: no git calls
    task = Task(index=1, title="t", description="d")
    task.status = TaskStatus.REVIEWING
    run.tasks = [task]
    sessions = MagicMock()
    sessions.open_task_session = AsyncMock(return_value=(_provider(reply, reason), True, False))
    sessions.reset = AsyncMock()
    row = AsyncMock()
    with (
        patch("kiro_crew.context.inherit_session_memory", AsyncMock(return_value=None)),
        patch("kiro_crew.dashboard.handlers.usage.persist_token_record_async", row),
        patch.object(task_executor, "SessionSpecGate", return_value=None),
    ):
        ok = await task_executor.self_review(run, task, sessions, "kirocrew")

    assert ok is False
    assert task.error.startswith(task_executor._REVIEW_UNVERIFIED)
    assert run.memory.blockers == []
    row.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", LIMITS)
async def test_a_cut_consolidation_keeps_the_span_for_a_retry(reason: str, tmp_path) -> None:
    @contextlib.asynccontextmanager
    async def _turn(_sessions, **_kwargs):
        yield _provider(CUT, reason)

    log = _seed_log(tmp_path)
    consolidator = _make_consolidator(log, sessions=MagicMock())
    with patch.object(consolidation_facade, "background_turn", _turn):
        await consolidator._consolidate(KEY, include_history=True)

    assert log.unconsolidated_count(KEY) == 3
    assert log.consolidation_retry_state(KEY)[0] == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_free_memory")
@pytest.mark.parametrize("reason", [*LIMITS, "end_turn"])
async def test_a_cut_extraction_is_a_failed_one(reason: str) -> None:
    whole = json.dumps({"title": "T", "entities": [{"name": "A", "type": "api"}], "summary": "s"})
    cut = reason in LIMIT_STOP_REASONS
    # Cut after the first entity, which is a complete object of its own.
    text = whole[: whole.index("]")] if cut else whole
    worker = SessionWorker(_bg_sessions(text, reason), backend="kas")
    pool = MagicMock()
    pool.send = lambda prompt, **_: worker._call(prompt, model=None, timeout=None)

    with patch.object(SessionWorker, "_confirm_session", AsyncMock()):
        result = await EntityExtractor(pool).extract("chunk")

    assert extraction_failed(result) is cut
