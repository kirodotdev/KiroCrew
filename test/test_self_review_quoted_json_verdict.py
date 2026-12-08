"""Self-review must read the reviewer's verdict, not a JSON value it quotes from the diff.

``self_review`` takes ``stream_and_collect_json``'s dict and reads
``result.get("ok", True)``. ``parse_llm_json`` returns the FIRST JSON object in a
reply that is not pure JSON, so a reviewer that quotes a JSON line of the step's
change (a config file, a fixture) before its ``{"ok": false, ...}`` verdict has
that quote read as the verdict: it holds no ``ok`` key, so the rejected step
passes. A prose reply fails closed: any ``{"ok": false}`` in it is the verdict,
so neither a quoted ``{"ok": true}`` nor any other quoted JSON outranks a real
rejection; a quoted ``{"ok": false}`` fixture before an ``{"ok": true}``
verdict still rejects, the safe side (a re-run, not a shipped bad step).

Only the model's text is faked: the real ``stream_and_collect_json`` parse runs.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import task_executor
from kiro_crew.task_models import Project, Task, TaskStatus

_REJECTING_REPLY = (
    "The step adds the new keys to config/defaults.json:\n\n"
    '    {"retries": 3, "timeout_s": 30}\n\n'
    "but nothing in loader.py reads them, so the setting has no effect.\n\n"
    '{"ok": false, "issue": "loader.py never reads retries or timeout_s"}'
)

_APPROVING_REPLY = (
    "The fixture added in test/fixtures/health.json is\n"
    '{"status": "down", "error": "db down"}\n'
    "and the handler maps it to a 503 as the task asks.\n"
    '{"ok": true}'
)


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.open_task_session = AsyncMock(return_value=(MagicMock(), True, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    return sessions


async def _review(reply: str, tmp_path: Path) -> tuple[bool, Task, Project]:
    run = Project(spec_path=str(tmp_path / "spec.md"), spec_content="s")
    run.task_id = "review_quote"
    run.branch_name = ""  # non-git run: the generic review prompt, no git calls
    task = Task(index=1, title="Add retry settings", description="add retries and timeout_s")
    task.status = TaskStatus.REVIEWING
    run.tasks = [task]
    with (
        patch(
            "kiro_crew.llm_helpers_parts.turn_stream.stream_and_collect",
            AsyncMock(return_value=reply),
        ),
        patch("kiro_crew.context.inherit_session_memory", AsyncMock(return_value=None)),
        patch("kiro_crew.dashboard.handlers.usage.persist_token_record_async", AsyncMock()),
    ):
        ok = await task_executor.self_review(run, task, _sessions(), "kirocrew")
    return ok, task, run


@pytest.mark.asyncio
async def test_rejecting_verdict_after_a_quoted_json_line_rejects(tmp_path: Path) -> None:
    ok, task, run = await _review(_REJECTING_REPLY, tmp_path)

    assert ok is False, "the reviewer said ok:false, but the step passed review"
    assert task.error == "Self-review: loader.py never reads retries or timeout_s"
    assert run.memory.blockers == ["Task 1 review: loader.py never reads retries or timeout_s"]


@pytest.mark.asyncio
async def test_approving_verdict_after_a_quoted_fixture_approves(tmp_path: Path) -> None:
    ok, task, run = await _review(_APPROVING_REPLY, tmp_path)

    assert ok is True, f"the reviewer said ok:true, but the step was rejected: {task.error!r}"
    assert run.memory.blockers == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('{"ok": true}', True),
        ('{"ok": false, "issue": "typo in name"}', False),
        ('```json\n{"ok": false, "issue": "typo in name"}\n```', False),
        ('Looks right. {"ok": true}', True),
        ('Found one problem. {"ok": false, "issue": "typo in name"}', False),
    ],
)
async def test_plain_verdicts_read_as_before(reply: str, expected: bool, tmp_path: Path) -> None:
    ok, _task, _run = await _review(reply, tmp_path)

    assert ok is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        '{"ok": false, "issue": "typo"}\n{"ok": false, "issue": "missing test"}',
        'Verdict: {"ok": false, "issue": "typo"}. The fixture {"ok": true} is fine.',
        '{"ok": false, "issue": "typo", "reason": "fixture wrong"} It should read {"ok": true}.',
        'Problem: {"ok": false, "issue": "typo", "severity": "high"}. Expected {"ok": true}',
        'Adds {"retries": 3}. Verdict {"ok": false, "issue": "typo"} not {"ok": true}',
        'Adds {"retries": 3}. Fixture {"ok": true} quoted. Verdict: {"ok": false, "issue": "typo"}',
        'The fixture {"ok": true} is fine. Verdict: {"ok": false, "issue": "typo"}',
        '{"ok": false, "issue": "typo"} then {"ok": false, "issue": "missing test"} {"a": 1}',
    ],
)
async def test_any_rejection_rejects_on_the_first(reply: str, tmp_path: Path) -> None:
    ok, task, _run = await _review(reply, tmp_path)

    assert ok is False
    assert task.error == "Self-review: typo"
