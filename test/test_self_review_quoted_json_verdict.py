"""Self-review reads the reviewer's verdict, not a JSON value its reply quotes.

The review prompt asks for ``{"ok": true}`` or ``{"ok": false, "issue": "..."}``.
A reviewer that explains first can quote JSON from the step's change before its
verdict (a config line, a fixture, an API response); the first object in the
reply must not decide the step. Only the model's text is faked: the real
``self_review``, ``stream_and_collect_json`` and reply parsing run.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import task_executor
from kiro_crew.task_models import Project, Task, TaskStatus

_ISSUE = "loader.py never reads retries or timeout_s"
_REJECTION = f'{{"ok": false, "issue": "{_ISSUE}"}}'

_REJECTING_REPLY = (
    "The step adds the new keys to config/defaults.json:\n\n"
    '    {"retries": 3, "timeout_s": 30}\n\n'
    "but nothing in loader.py reads them, so the setting has no effect.\n\n" + _REJECTION
)

_APPROVING_REPLY = (
    "The fixture added in test/fixtures/health.json is the API's failure response\n"
    '{"ok": false, "error": "db unreachable"}\n'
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
    assert task.error == f"Self-review: {_ISSUE}"
    assert run.memory.blockers == [f"Task 1 review: {_ISSUE}"]


@pytest.mark.asyncio
async def test_approving_verdict_after_a_quoted_ok_false_response_approves(tmp_path: Path) -> None:
    ok, task, run = await _review(_APPROVING_REPLY, tmp_path)

    assert ok is True, f"the reviewer said ok:true, but the step was rejected: {task.error!r}"
    assert run.memory.blockers == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        # A quote, the rejection, then another boolean-ok object after it.
        f'Adds {{"retries": 3}}. {_REJECTION} The fixture stays {{"ok": true}}.',
        f'Adds {{"retries": 3}}. {_REJECTION} Health answers {{"ok": true, "code": 200}}.',
        # A rejection with a key besides its issue, then a quoted approval.
        f'Adds {{"retries": 3}}. {{"ok": false, "issue": "{_ISSUE}", "severity": "high"}} {{"ok": true}}',
        # A rejection whose ok is falsy but not false, then a quoted approval.
        f'Adds {{"retries": 3}}. {{"ok": null, "issue": "{_ISSUE}"}} {{"ok": true}}',
        # A quoted approval before the rejection.
        f'The health handler returns {{"ok": true}} even when the db is down. {_REJECTION}',
        # Two rejections: the first one is reported.
        f'{_REJECTION} and {{"ok": false, "issue": "missing test"}}',
    ],
)
async def test_a_rejection_among_several_verdicts_rejects(reply: str, tmp_path: Path) -> None:
    ok, task, _run = await _review(reply, tmp_path)

    assert ok is False, "the reviewer rejected the step, but it passed review"
    assert task.error == f"Self-review: {_ISSUE}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('{"ok": true}', True),
        ('{"ok": false, "issue": "typo in name"}', False),
        ('```json\n{"ok": false, "issue": "typo in name"}\n```', False),
        ('{"ok": false, "issue": "typo in name", "severity": "high"}', False),
        ('Looks right. {"ok": true}', True),
        ('Found one problem. {"ok": false, "issue": "typo in name"}', False),
        ("Looks right to me.", True),
    ],
)
async def test_plain_verdicts_read_as_before(reply: str, expected: bool, tmp_path: Path) -> None:
    ok, _task, _run = await _review(reply, tmp_path)

    assert ok is expected
