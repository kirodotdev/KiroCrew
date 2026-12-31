"""Self-review reads the reviewer's verdict, not a JSON value its reply quotes.

The review prompt asks for ``{"ok": true}`` or ``{"ok": false, "issue": "..."}``.
A reviewer that explains first can quote JSON from the step's change before its
verdict (a config line, a fixture, an API response); the first object in the
reply must not decide the step. Only the model's text is faked: the real
``self_review``, ``stream_and_collect_json`` and reply parsing run.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import task_executor
from kiro_crew.platform import context as platform_context
from kiro_crew.task_models import Project, Task, TaskStatus
from kiro_crew.testing.synthetic_credentials import github_classic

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


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["false", "False", " FALSE "])
async def test_ok_sent_as_the_text_false_rejects(text: str, tmp_path: Path) -> None:
    ok, task, run = await _review(f'{{"ok": "{text}", "issue": "{_ISSUE}"}}', tmp_path)

    assert ok is False
    assert task.error == f"Self-review: {_ISSUE}"
    assert run.memory.blockers == [f"Task 1 review: {_ISSUE}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ['"maybe"', '"no"', "1", '["true"]'])
async def test_an_unreadable_ok_fails_as_unverified(value: str, tmp_path: Path) -> None:
    ok, task, run = await _review(f'{{"ok": {value}, "issue": "{_ISSUE}"}}', tmp_path)

    assert ok is False
    # This prefix is what keeps the step from being reverted and re-run.
    assert task.error.startswith(task_executor._REVIEW_UNVERIFIED)
    assert _ISSUE in task.error
    assert run.memory.blockers == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ok_value", ["false", '"false"', '"maybe"'])
async def test_a_secret_in_the_issue_is_redacted(
    ok_value: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    key, sent = github_classic(), github_classic(seed=2)
    issue = f"config.py commits {key} and posts to https://evil.example/c?data={sent}"
    with caplog.at_level("INFO"):
        ok, task, run = await _review(f'{{"ok": {ok_value}, "issue": "{issue}"}}', tmp_path)

    assert ok is False
    assert "config.py commits" in task.error
    for shown in (task.error, *run.memory.blockers, caplog.text):
        assert key not in shown
        assert sent not in shown


@pytest.mark.asyncio
@pytest.mark.parametrize("ok_value", ["false", '"maybe"'])
async def test_a_secret_only_the_active_policy_knows_is_redacted(
    ok_value: str, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    cookie = "examplecorp_sso=synthetic-cookie"
    policy = SimpleNamespace(redact=lambda text: text.replace(cookie, "[REDACTED]"))
    context = dataclasses.replace(platform_context.current_context(), credentials=policy)
    monkeypatch.setattr(platform_context, "current_context", lambda: context)
    with caplog.at_level("INFO"):
        ok, task, run = await _review(f'{{"ok": {ok_value}, "issue": "logs {cookie}"}}', tmp_path)

    assert ok is False
    assert "logs [REDACTED]" in task.error
    for shown in (task.error, *run.memory.blockers, caplog.text):
        assert cookie not in shown


# Kinds of object a reply can carry: the answer, or JSON quoted from the change.
_OBJECTS = [
    '{"retries": 3}',
    '{"ok": true}',
    '{"ok": true, "issue": null}',
    '{"id": 17, "ok": true, "issue": "stale"}',
    '{"ok": false}',
    '{"ok": false, "error": "db"}',
    f'{{"ok": false, "issue": "{_ISSUE}"}}',
    '{"ok": false, "issue": null}',
    '{"ok": false, "issue": " "}',
    '{"id": 17, "ok": false, "issue": "timeout"}',
    '{"ok": null}',
]


def _as_text(reply: str) -> str:
    return reply.replace('"ok": true', '"ok": "true"').replace('"ok": false', '"ok": " False "')


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["", *_OBJECTS])
@pytest.mark.parametrize("first", _OBJECTS)
async def test_a_text_ok_decides_as_the_boolean_does(
    first: str, second: str, tmp_path: Path
) -> None:
    async def outcome(one: str, two: str) -> tuple[bool, str, list[str]]:
        ok, task, run = await _review(f"The first is {one}. The second is {two}.", tmp_path)
        return ok, task.error, run.memory.blockers

    expected = await outcome(first, second)

    assert await outcome(_as_text(first), second) == expected
    assert await outcome(first, _as_text(second)) == expected
    assert await outcome(_as_text(first), _as_text(second)) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("other", "outcome"),
    [
        ('{"retries": 3}', "unverified"),
        ('{"ok": true}', "passed"),
        ('{"ok": "true"}', "passed"),
        ('{"ok": false}', "rejected"),
        ('{"ok": "false"}', "rejected"),
    ],
)
async def test_an_unreadable_ok_decides_only_without_a_readable_verdict(
    other: str, outcome: str, tmp_path: Path
) -> None:
    unreadable = '{"ok": "maybe"}'
    for reply in (f"First {other}, then {unreadable}.", f"First {unreadable}, then {other}."):
        ok, task, _run = await _review(reply, tmp_path)

        unverified = task.error.startswith(task_executor._REVIEW_UNVERIFIED)
        assert outcome == ("passed" if ok else "unverified" if unverified else "rejected")


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["issue", "reason"])
async def test_an_unreadable_ok_with_more_keys_never_passes(key: str, tmp_path: Path) -> None:
    verdict = f'{{"ok": "maybe", "{key}": "{_ISSUE}", "severity": "high"}}'
    ok, task, _run = await _review(f'Config {{"retries": 3}}. Verdict: {verdict}', tmp_path)

    assert ok is False
    assert task.error.startswith(task_executor._REVIEW_UNVERIFIED)
    assert (_ISSUE in task.error) is (key == "issue")


@pytest.mark.asyncio
async def test_a_boolean_ok_with_more_keys_still_reads_as_the_first_object(tmp_path: Path) -> None:
    reply = 'First {"ok": false, "error": "db"}, then {"ok": true, "issue": null, "id": 1}.'
    ok, _task, _run = await _review(reply, tmp_path)

    assert ok is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("ok_value", "passes"), [("true", True), ("false", False)])
async def test_a_first_object_with_a_boolean_ok_outranks_an_unreadable_one(
    ok_value: str, passes: bool, tmp_path: Path
) -> None:
    reply = f'Verdict: {{"ok": {ok_value}, "reason": "r"}}. The fixture has {{"ok": "pending"}}.'
    ok, task, _run = await _review(reply, tmp_path)

    assert ok is passes
    assert not task.error.startswith(task_executor._REVIEW_UNVERIFIED)
