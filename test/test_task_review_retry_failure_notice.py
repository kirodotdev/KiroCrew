"""A step whose review-rejected re-run fails still gets its failure notice and lesson.

``execute_single_task`` re-runs a step once after a real ``{"ok": false}`` review
verdict. When that re-run fails, the step ends FAILED like any other failed step, so
the run's chat must get the usual ``Error: Task N/M failed`` notice (spec
``taskrunner.md`` § Notifications) and the failure lesson must be extracted, as for
a step whose first run fails.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from taskrunner_helpers import _make_mock_provider, _make_mock_sessions

from kiro_crew.providers.base import LLMEvent
from kiro_crew.task_executor import _REVIEW_UNVERIFIED
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner


def _provider_done_then_raising(fail_from: int = 2):
    """A provider whose turn number ``fail_from`` and every later one raise."""
    provider = MagicMock()
    turns: list[str] = []

    async def _stream(message: str):
        turns.append(message)
        if len(turns) >= fail_from:
            raise RuntimeError("ModuleNotFoundError: No module named 'widgets'")
        yield LLMEvent(kind="text_chunk", text="wrote widgets.py")
        yield LLMEvent(kind="complete")

    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=0.0)
    return provider, turns


async def _review_rejects(r, s, sessions, agent, session_key="", *, ctx=None, **_kw):
    s.error = "Self-review: widgets.py is never imported"
    return False


@pytest.mark.asyncio
async def test_a_failed_rerun_after_a_review_rejection_sends_the_failure_notice(
    tmp_path: Path,
) -> None:
    sessions = _make_mock_sessions()
    provider, turns = _provider_done_then_raising()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    notify = AsyncMock()
    lesson = AsyncMock()
    runner._notify = notify
    runner._extract_lesson = lesson
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    step = Step(index=1, title="Add widgets", description="d")
    run.tasks = [step]

    with patch("kiro_crew.task_executor.self_review", side_effect=_review_rejects):
        success = await runner._execute_single_task(run, step, "key")

    assert success is False
    assert step.status == StepStatus.FAILED
    assert len(turns) > 1, "the review-rejected re-run never ran"
    titles = [c.args[0] for c in notify.await_args_list]
    failed = [t for t in titles if t == "Error: Task 1/1 failed"]
    assert len(failed) == 1, f"failure notices sent: {len(failed)}; all notices: {titles}"
    assert lesson.await_count == 1, f"failure lessons extracted: {lesson.await_count}"


@pytest.mark.asyncio
async def test_a_first_run_failure_sends_one_failure_notice(tmp_path: Path) -> None:
    """Control: the same failure on the first run gets one notice and one lesson."""
    sessions = _make_mock_sessions()
    provider, turns = _provider_done_then_raising(fail_from=1)
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    notify = AsyncMock()
    lesson = AsyncMock()
    runner._notify = notify
    runner._extract_lesson = lesson
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    step = Step(index=1, title="Add widgets", description="d")
    run.tasks = [step]

    success = await runner._execute_single_task(run, step, "key")

    assert success is False
    titles = [c.args[0] for c in notify.await_args_list]
    assert titles.count("Error: Task 1/1 failed") == 1, titles
    assert lesson.await_count == 1


@pytest.mark.asyncio
async def test_a_passing_rerun_after_a_review_rejection_sends_no_failure_notice(
    tmp_path: Path,
) -> None:
    """Control: a re-run that passes is reported done, with no failure notice."""
    sessions = _make_mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(_make_mock_provider("ok"), True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    notify = AsyncMock()
    lesson = AsyncMock()
    runner._notify = notify
    runner._extract_lesson = lesson
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    step = Step(index=1, title="Add widgets", description="d")
    run.tasks = [step]

    with patch("kiro_crew.task_executor.self_review", side_effect=_review_rejects):
        success = await runner._execute_single_task(run, step, "key")

    assert success is True
    titles = [c.args[0] for c in notify.await_args_list]
    assert "Error: Task 1/1 failed" not in titles
    assert "Done: Task 1/1" in titles
    assert lesson.await_count == 0


async def _review_unverified(r, s, sessions, agent, session_key="", *, ctx=None, **_kw):
    s.error = f"{_REVIEW_UNVERIFIED}: the reviewer raised"
    return False


@pytest.mark.asyncio
async def test_an_unverified_review_still_sends_one_notice_and_no_lesson(
    tmp_path: Path,
) -> None:
    """Control: an unverified review fails the step with no re-run and no lesson."""
    sessions = _make_mock_sessions()
    provider, turns = _provider_done_then_raising()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    notify = AsyncMock()
    lesson = AsyncMock()
    runner._notify = notify
    runner._extract_lesson = lesson
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    step = Step(index=1, title="Add widgets", description="d")
    run.tasks = [step]

    with patch("kiro_crew.task_executor.self_review", side_effect=_review_unverified):
        success = await runner._execute_single_task(run, step, "key")

    assert success is False
    assert step.status == StepStatus.FAILED
    assert len(turns) == 1, "an unverified review must not re-run the step"
    titles = [c.args[0] for c in notify.await_args_list]
    assert titles.count("Error: Task 1/1 failed") == 1, titles
    assert lesson.await_count == 0


def _provider_done_then_asking():
    """A provider whose first turn finishes and whose re-run ends with a choice."""
    provider = MagicMock()
    turns: list[str] = []

    async def _stream(message: str):
        turns.append(message)
        text = "wrote widgets.py" if len(turns) == 1 else "Which name?\n\n[OPTIONS: a | b]"
        yield LLMEvent(kind="text_chunk", text=text)
        yield LLMEvent(kind="complete")

    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=0.0)
    return provider, turns


@pytest.mark.asyncio
async def test_a_rerun_that_asks_a_question_sends_no_failure_notice(
    tmp_path: Path,
) -> None:
    """Control: a re-run that pauses the run on a question is not a failure."""
    sessions = _make_mock_sessions()
    provider, turns = _provider_done_then_asking()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    notify = AsyncMock()
    lesson = AsyncMock()
    runner._notify = notify
    runner._extract_lesson = lesson
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    step = Step(index=1, title="Add widgets", description="d")
    run.tasks = [step]

    with patch("kiro_crew.task_executor.self_review", side_effect=_review_rejects):
        success = await runner._execute_single_task(run, step, "key")

    assert success is False
    assert step.status == StepStatus.PENDING
    assert len(turns) > 1, "the review-rejected re-run never ran"
    titles = [c.args[0] for c in notify.await_args_list]
    assert "Task 1 needs input" in titles, titles
    assert "Error: Task 1/1 failed" not in titles, titles
    assert lesson.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("reverted", [False, True], ids=["nothing undone", "commit reverted"])
async def test_a_rejected_step_is_told_what_it_already_did(tmp_path: Path, reverted: bool) -> None:
    """Without a commit to revert, a plain re-run would do an outside action twice."""
    sessions = _make_mock_sessions()
    provider, turns = _provider_done_then_raising(fail_from=99)
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    runner._notify = AsyncMock()
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    run.branch_name = "task/1" if reverted else ""
    step = Step(index=1, title="Deploy", description="run the deploy once")
    run.tasks = [step]

    with (
        patch("kiro_crew.task_executor.self_review", side_effect=_review_rejects),
        patch("kiro_crew.git_coord.commit_step", AsyncMock(return_value="abc123")),
        patch("kiro_crew.git_coord.revert_step", AsyncMock()) as revert,
        patch("kiro_crew.git_coord.adds_nothing", AsyncMock(return_value=False)),
    ):
        assert await runner._execute_single_task(run, step, "key") is True

    first, again = turns
    assert "already ran once" not in first
    assert "already ran once" in again and "widgets.py is never imported" in again
    assert ("nothing it did was undone" in again) is not reverted
    assert ("Its commit was then taken back" in again) is reverted
    assert revert.await_count == int(reverted)
    assert step.resume_hint == ""


def test_a_review_with_no_diff_knows_the_step_and_that_it_may_leave_no_file() -> None:
    from kiro_crew.task_review_verdict import no_diff_review_prompt

    prompt = no_diff_review_prompt(Step(index=3, title="Tag", description="push the tag v1"))

    assert "push the tag v1" in prompt
    assert "can leave no file here" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["question", "failed test"])
async def test_a_rejected_step_keeps_the_hint_until_it_passes(tmp_path: Path, ends: str) -> None:
    """Its second turn ends in a question or a failed test: the next one knows it too."""
    sessions = _make_mock_sessions()
    provider = MagicMock(context_usage_pct=MagicMock(return_value=0.0))
    turns: list[str] = []

    async def _stream(message: str):
        turns.append(message)
        asks = ends == "question" and len(turns) == 2
        yield LLMEvent(kind="text_chunk", text="Which one?\n\n[OPTIONS: a | b]" if asks else "ok")
        yield LLMEvent(kind="complete")

    provider.stream = _stream
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(
        sessions=sessions, auto_test=ends != "question", test_cmd=["true"], work_dir=tmp_path
    )
    runner._notify = AsyncMock()
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    step = Step(index=1, title="Deploy", description="run the deploy once")
    run.tasks = [step]
    tests = AsyncMock(side_effect=[(True, ""), (False, "1 failed"), (True, ""), (True, "")])

    with (
        patch("kiro_crew.task_executor.self_review", side_effect=_review_rejects) as review,
        patch("kiro_crew.task_executor.run_tests", tests),
    ):
        done = await runner._execute_single_task(run, step, "key")
        if ends == "question":
            assert done is False and step.status == StepStatus.PENDING
            review.side_effect = None
            review.return_value = True
            done = await runner._execute_single_task(run, step, "key")

    assert done is True
    assert ["already ran once" in turn for turn in turns] == [False, True, True]
    assert step.resume_hint == ""
