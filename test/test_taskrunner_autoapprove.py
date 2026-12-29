"""Regression tests for task runner must honor explicit auto-approve.

Before the fix, task_executor.execute_task's EVENT_PERMISSION_REQUEST loop only
handled TOOL_DENY and unconditionally fell through to the interactive
`on_tool_approval` prompt — ignoring the user-configured auto-approve trust
(`hooks.auto_approve_tools` → TOOL_AUTO_APPROVE). These tests drive a single
permission_request through execute_task with an interactive handler present and
assert the handler is bypassed only on the explicit-trust path, and still fires
otherwise. (Global YOLO / safety-override is deliberately NOT honored here.)
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import task_executor
from kiro_crew.context import ContextBuilder
from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE, HookManager, ToolHookResult
from kiro_crew.providers.base import LLMEvent
from kiro_crew.sel import SecurityEventLog
from kiro_crew.task_models import Project, Task, TaskStatus


def _mock_sessions(provider):
    s = MagicMock()
    s.get_or_create = AsyncMock(return_value=(provider, True, False))

    async def _open_task_session(_pk, session_key, *, agent=None, cwd=None, approval_policy="", start_priority=None):
        return await s.get_or_create(session_key, agent=agent, cwd=cwd)

    s.open_task_session = _open_task_session
    s.release_subagent_runtime = AsyncMock()
    s.release = MagicMock()
    s.reset = AsyncMock()
    s.record_success = MagicMock()
    return s


def _provider_one_tool_then_done():
    provider = MagicMock()

    async def _stream(msg: str):
        yield LLMEvent(kind="permission_request", title="read", text="",
                       request_id="req-1", tool_kind="tool")
        yield LLMEvent(kind="text_chunk", text="done")
        yield LLMEvent(kind="complete")

    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=0.0)
    return provider


def _ctx_with_hook_action(action: str) -> ContextBuilder:
    hooks = MagicMock(spec=HookManager)
    hooks.on_tool_call = MagicMock(return_value=ToolHookResult(action=action))
    ctx = MagicMock(spec=ContextBuilder)
    ctx.hooks = hooks
    ctx.build_message = MagicMock(return_value=("prompt", None))
    return ctx


def _run_and_task():
    run = Project(spec_path="t.md", spec_content="s", status="running", task_id="tid")
    task = Task(index=1, title="T", description="d")
    run.tasks = [task]
    return run, task


@pytest.fixture(name="audit_rows")
def audit_rows_fixture(tmp_path, monkeypatch):
    """A synchronous SEL under ``tmp_path``; returns a reader of its tool rows.

    The process singleton is swapped through ``monkeypatch``, so the original
    instance is back in place when the test ends.
    """
    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    log = SecurityEventLog(base_dir=tmp_path / "sel", sync=True)

    def _rows():
        path = tmp_path / "sel" / "security_events.jsonl"
        if not path.exists():
            return []
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [
            (
                e["operation"],
                e["outcome"],
                e["request_id"],
                (e.get("metadata") or {}).get("reason"),
            )
            for e in events
            if e.get("event_type") == "tool_invocation"
        ]

    assert log is SecurityEventLog()
    return _rows


@pytest.mark.asyncio
async def test_hook_auto_approve_bypasses_interactive_prompt(tmp_path, audit_rows):
    """TOOL_AUTO_APPROVE (config auto_approve_tools) → no interactive prompt."""
    prompt = AsyncMock(return_value=True)
    provider = _provider_one_tool_then_done()
    sessions = _mock_sessions(provider)
    run, task = _run_and_task()
    ctx = _ctx_with_hook_action(TOOL_AUTO_APPROVE)
    with patch.object(task_executor.KiroCrewConfig, "load") as cfg:
        cfg.return_value.agent.provider = "acp"
        await task_executor.execute_task(
            run=run, task=task, sessions=sessions, ctx=ctx, agent="",
            on_tool_approval=prompt, auto_test=False, test_cmd=None,
            work_dir=Path(tmp_path), on_notify=AsyncMock(), session_key="k",
        )
    assert audit_rows() == [("read", "approved", "req-1", "hook_auto_approve")]
    prompt.assert_not_called()
    provider.approve_tool.assert_awaited_once_with("req-1")


@pytest.mark.asyncio
async def test_headless_no_authorization_rejects(tmp_path, audit_rows):
    """No handler + no explicit hook auto-approve → deny-by-default (reject)."""
    provider = _provider_one_tool_then_done()
    sessions = _mock_sessions(provider)
    run, task = _run_and_task()
    ctx = _ctx_with_hook_action(TOOL_ALLOW)
    with patch.object(task_executor.KiroCrewConfig, "load") as cfg:
        cfg.return_value.agent.provider = "acp"
        await task_executor.execute_task(
            run=run, task=task, sessions=sessions, ctx=ctx, agent="",
            on_tool_approval=None, auto_test=False, test_cmd=None,
            work_dir=Path(tmp_path), on_notify=AsyncMock(), session_key="k",
        )
    assert audit_rows() == [("read", "rejected", "req-1", "headless_no_authorization")]
    provider.reject_tool.assert_awaited_once_with("req-1")
    provider.approve_tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_headless_hook_auto_approve_still_approves(tmp_path, audit_rows):
    """No handler but tool is on the user's auto_approve_tools allowlist
    (TOOL_AUTO_APPROVE) → approve. Explicit trust works headless."""
    provider = _provider_one_tool_then_done()
    sessions = _mock_sessions(provider)
    run, task = _run_and_task()
    ctx = _ctx_with_hook_action(TOOL_AUTO_APPROVE)
    with patch.object(task_executor.KiroCrewConfig, "load") as cfg:
        cfg.return_value.agent.provider = "acp"
        await task_executor.execute_task(
            run=run, task=task, sessions=sessions, ctx=ctx, agent="",
            on_tool_approval=None, auto_test=False, test_cmd=None,
            work_dir=Path(tmp_path), on_notify=AsyncMock(), session_key="k",
        )
    assert audit_rows() == [("read", "approved", "req-1", "hook_auto_approve")]
    provider.approve_tool.assert_awaited_once_with("req-1")
    provider.reject_tool.assert_not_awaited()


def _refused_read(request_id: str = "req-1") -> LLMEvent:
    return LLMEvent(kind="permission_request", title="read", text="",
                    request_id=request_id, tool_kind="tool")


def _done(text: str = "done") -> list[LLMEvent]:
    return [LLMEvent(kind="text_chunk", text=text), LLMEvent(kind="complete")]


async def _run_unattended_step(
    tmp_path, turns, *, hook_action=TOOL_ALLOW, task=None, configure=None, **kwargs
):
    """Run one unattended step whose Nth turn yields ``turns[N]``; returns (passed, run, task, n).

    A ``turns`` entry is a list of events, or a callable returning an async iterator for
    turns that must raise or read shared state mid-stream.
    """
    provider = _provider_one_tool_then_done()
    prompts: list[str] = []

    async def _stream(msg: str):
        prompts.append(msg)
        turn = turns[len(prompts) - 1]
        if callable(turn):
            async for event in turn():
                yield event
            return
        for event in turn:
            yield event

    provider.stream = _stream
    if configure is not None:
        configure(provider)
    sessions = _mock_sessions(provider)
    sessions.record_failure = AsyncMock()
    run, default_task = _run_and_task()
    if task is not None:
        run.tasks = [task]
    step = task or default_task
    run_kwargs = {"auto_test": False, "test_cmd": None, **kwargs}
    with patch.object(task_executor.KiroCrewConfig, "load") as cfg, patch.object(
        task_executor, "self_review", AsyncMock(return_value=True)
    ):
        cfg.return_value.agent.provider = "acp"
        passed = await task_executor.execute_task(
            run=run, task=step, sessions=sessions, ctx=_ctx_with_hook_action(hook_action),
            agent="", on_tool_approval=None, work_dir=Path(tmp_path), on_notify=AsyncMock(),
            session_key="k", **run_kwargs,
        )
    return passed, run, step, len(prompts), provider


def _assert_failed_on_refusal(passed, run, task, refused=1):
    calls = "1 tool call was" if refused == 1 else f"{refused} tool calls were"
    assert passed is False
    assert task.status is TaskStatus.FAILED
    assert run.status == "failed"
    assert task.error.startswith(f"{calls} refused because")
    assert "hooks.auto_approve_tools" in task.error
    assert run.error == f"Task 1 failed: {task.error}"


# A step that had a call refused on the unattended rung, crossed with every way a step
# ends. Each test is one row of that table; the PR description carries the table.


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hook_action", "passes"),
    [(TOOL_ALLOW, False), (TOOL_AUTO_APPROVE, True)],
    ids=["refused-call-fails-the-step", "auto-approved-call-passes"],
)
async def test_headless_refused_call_fails_the_step_and_its_run(
    tmp_path, audit_rows, hook_action, passes
):
    """The turn ends normally after the refusal, so it is the only sign the work never ran.
    The step fails on that attempt with no retry: the run's authorization is fixed."""
    passed, run, task, turns, _ = await _run_unattended_step(
        tmp_path, [[_refused_read(), *_done()]], hook_action=hook_action
    )
    assert turns == 1
    if passes:
        assert passed is True
        assert task.status is TaskStatus.PASSED
        assert run.status == "running"
        return
    _assert_failed_on_refusal(passed, run, task)


@pytest.mark.asyncio
async def test_a_refusal_in_an_abandoned_attempt_still_fails_the_step(tmp_path, audit_rows):
    """The refused call's turn never completed and the retry does not repeat it."""
    passed, run, task, turns, _ = await _run_unattended_step(
        tmp_path,
        [[_refused_read(), LLMEvent(kind="text_chunk", text="partial")], _done()],
    )
    assert turns == 2
    _assert_failed_on_refusal(passed, run, task)


@pytest.mark.asyncio
async def test_a_refusal_before_a_compaction_still_fails_the_step(tmp_path, audit_rows):
    """The turn is abandoned for compaction after the refusal; the re-run is clean."""
    context = {"pct": 0.0}

    async def _refused_then_full():
        yield _refused_read("req-1")
        context["pct"] = 95.0
        yield _refused_read("req-2")

    async def _clean_after_compaction():
        context["pct"] = 0.0
        for event in _done():
            yield event

    async def _no_wait(**_kwargs):
        return {"type": "completed"}

    def _compactable(provider):
        provider.context_usage_pct = MagicMock(side_effect=lambda: context["pct"])
        provider.compact = AsyncMock()
        provider.wait_for_compaction = _no_wait

    with patch.object(task_executor, "compact_unsupported_backend", return_value=""):
        passed, run, task, turns, provider = await _run_unattended_step(
            tmp_path, [_refused_then_full, _clean_after_compaction], configure=_compactable
        )
    assert turns == 2
    provider.compact.assert_awaited_once()
    _assert_failed_on_refusal(passed, run, task)


@pytest.mark.asyncio
async def test_a_refusal_before_a_dependency_wait_still_fails_the_step(
    tmp_path, audit_rows, monkeypatch
):
    """The step parks on a dependency after the refusal, wakes, and re-runs clean."""
    from kiro_crew.taskq import dependency

    async def _refused_then_rate_limited():
        yield _refused_read()
        raise RuntimeError("429 Too Many Requests")

    signal = SimpleNamespace(retryable=True, dependency_scope="model", kind="rate_limit",
                             detail="retry later")
    monkeypatch.setattr(dependency, "classify_exception", lambda exc: signal)
    admission = SimpleNamespace(
        yield_dependency=AsyncMock(return_value=True),
        consume_answer_async=AsyncMock(),
        recorded_answer_async=AsyncMock(return_value=None),
    )
    taskq = SimpleNamespace(task_id="row-1", admission=admission)
    passed, run, task, turns, _ = await _run_unattended_step(
        tmp_path, [_refused_then_rate_limited, _done()], taskq=taskq
    )
    assert turns == 2
    admission.yield_dependency.assert_awaited_once()
    _assert_failed_on_refusal(passed, run, task)


@pytest.mark.asyncio
async def test_a_refusal_fails_the_step_before_its_tests_retry_it(tmp_path, audit_rows):
    """A failing test run would retry the step; the refusal ends it on the first turn."""
    run_tests = AsyncMock(return_value=(False, "1 failed"))
    with patch.object(task_executor, "run_tests", run_tests):
        passed, run, task, turns, _ = await _run_unattended_step(
            tmp_path, [[_refused_read(), *_done()]] * 4, auto_test=True, test_cmd=["pytest"]
        )
    assert turns == 1
    run_tests.assert_not_awaited()
    _assert_failed_on_refusal(passed, run, task)


@pytest.mark.asyncio
async def test_a_refusal_fails_a_step_whose_status_file_says_ok(tmp_path, audit_rows):
    """A declared non-failed status lets the step go on, and the refusal then fails it."""
    (tmp_path / "status.json").write_text('{"status": "ok"}', encoding="utf-8")
    step = Task(index=1, title="T", description="d", status_file="status.json")
    passed, run, task, _, _ = await _run_unattended_step(
        tmp_path, [[_refused_read(), *_done()]], task=step
    )
    _assert_failed_on_refusal(passed, run, task)


@pytest.mark.asyncio
async def test_a_declared_failure_outranks_a_refusal(tmp_path, audit_rows):
    (tmp_path / "status.json").write_text('{"status": "failed", "reason": "no marker"}',
                                          encoding="utf-8")
    step = Task(index=1, title="T", description="d", status_file="status.json")
    passed, run, task, _, _ = await _run_unattended_step(
        tmp_path, [[_refused_read(), *_done()]], task=step
    )
    assert passed is False
    assert task.error.startswith("The step reported failure in status.json")
    assert run.status == "failed"


@pytest.mark.asyncio
async def test_an_options_ask_after_a_refusal_still_pauses_the_run(tmp_path, audit_rows):
    """A reply ending in an [OPTIONS:] ask pauses the run, refusal or not."""
    passed, run, task, _, _ = await _run_unattended_step(
        tmp_path,
        [[_refused_read(), *_done("The read was refused.\n\n[OPTIONS: Continue | Skip]")]],
    )
    assert passed is False
    assert task.status is TaskStatus.PENDING
    assert run.status == "paused"
    assert task.error.startswith("Waiting on input:")


def test_unattended_refusal_count_names_every_refused_call():
    from kiro_crew.task_unattended import fail_on_unattended_refusals

    run, task = _run_and_task()
    assert fail_on_unattended_refusals(run, task, 0) is False
    assert (task.status, run.status) == (TaskStatus.PENDING, "running")
    assert fail_on_unattended_refusals(run, task, 13) is True
    assert task.error.startswith("13 tool calls were refused because")


@pytest.mark.asyncio
async def test_interactive_prompt_fires_when_handler_present(tmp_path, audit_rows):
    """Handler present + no auto lever (TOOL_ALLOW) → interactive prompt fires."""
    prompt = AsyncMock(return_value=True)
    provider = _provider_one_tool_then_done()
    sessions = _mock_sessions(provider)
    run, task = _run_and_task()
    ctx = _ctx_with_hook_action(TOOL_ALLOW)
    with patch.object(task_executor.KiroCrewConfig, "load") as cfg:
        cfg.return_value.agent.provider = "acp"
        await task_executor.execute_task(
            run=run, task=task, sessions=sessions, ctx=ctx, agent="",
            on_tool_approval=prompt, auto_test=False, test_cmd=None,
            work_dir=Path(tmp_path), on_notify=AsyncMock(), session_key="k",
        )
    assert audit_rows() == [("read", "approved", "req-1", "interactive_approved")]
    prompt.assert_awaited_once()
    provider.approve_tool.assert_awaited_once_with("req-1")
