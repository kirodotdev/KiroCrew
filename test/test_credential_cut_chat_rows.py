"""A text shortened before it is saved as a chat row keeps no part of a credential.

Each test puts a credential across the point where one writer shortens its text, drives
that writer to the row it saves, and reads the row the way a reader gets it: redacted.
``test_credential_cut*.py`` covers the cut itself.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _slot
from chat_runner_coverage_helpers import _state as _dashboard_state
from handlers_messaging_coverage_helpers import _OWNER_SUBJECT, _Req
from handlers_taskrunner_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _request,
    _stub_sel,
)
from slack_gateway_coverage_helpers import _make_orchestrator
from subagent_coverage_helpers import _manager
from test_taskrunner_verification import _run, _sessions

from kiro_crew import mcp_core, task_executor, task_reporter
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.cron_script import run_command_sandboxed
from kiro_crew.cron_service.model import CronJob
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_utils import SUBAGENT_COMPLETION_KIND
from kiro_crew.dashboard.cron_inject import inject_cron_result_to_dashboard
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_to_chat
from kiro_crew.dashboard.workflow_inject import inject_workflow_result
from kiro_crew.security import redact
from kiro_crew.slack.gateway_runtime.subagent_report import _compose_subagent_completion
from kiro_crew.subagent import SubagentInfo
from kiro_crew.task_planner import auto_name, plan_to_chat_context
from kiro_crew.taskq.adapters import github, http
from kiro_crew.taskq.adapters.runner import RunnerAdmission, RunnerLane
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("close_subagent_managers")

_SECRET = github_classic()
#: How much of the credential the limit leaves on the kept side.
_KEPT = 24


def _across(limit: int, lead: str = "") -> str:
    """A text whose credential starts ``_KEPT`` characters before *limit*."""
    room = limit - _KEPT - len(lead)
    filler = ("word " * (room // 5 + 1))[: room - 1] + " "
    return lead + filler + _SECRET + " more words" * 200


def _clean(row: str) -> None:
    """*row* as its reader gets it holds no piece of the credential, from either end."""
    read = redact(row)
    assert "word" in read
    assert _SECRET[:10] not in read
    assert _SECRET[-10:] not in read


async def _task_chat_row(tmp_path: Path, run: TaskRun) -> str:
    """The row ``POST /api/taskrunner/{task_id}/to-chat`` saves for *run*."""
    state = _dashboard_state(tmp_path)
    runner = MagicMock()
    runner._runs = {run.task_id: run}
    runner.plan_to_chat_context = lambda task_id: plan_to_chat_context(runner._runs[task_id])
    state.task_runner = runner

    async def _no_turn(*_a: Any, **_kw: Any) -> None:
        return None

    with patch("kiro_crew.dashboard.chat._run_chat", new=_no_turn):
        resp = await api_taskrunner_to_chat(_request(state, match_info={"task_id": run.task_id}))
        for task in list(state._background_tasks):
            await task
    slot = state.get_slot(json.loads(bytes(resp.body))["slot"])
    [row] = [m for m in slot.messages if m["role"] == "user"]
    return row["content"]


def _task_run(status: str, **fields: Any) -> TaskRun:
    fields.setdefault("spec_content", "s")
    fields.setdefault("tasks", [Step(index=1, title="step", description="word")])
    return TaskRun(spec_path="/specs/a.md", status=status, task_id="t1", **fields)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"original_input": _across(3000)},
        {"spec_content": _across(3000)},
        {"tasks": [Step(index=1, title="step", description=_across(200))]},
    ],
    ids=["original-input", "spec", "step-description"],
)
async def test_a_plan_sent_to_chat(tmp_path: Path, fields: dict) -> None:
    run = _task_run("planned", **fields)
    row = await _task_chat_row(tmp_path, run)
    # The plan also travels whole in a JSON block; the shortened text is before it.
    _clean(row.split("```json")[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("part", ["spec", "step-error"])
async def test_a_finished_run_sent_to_chat(tmp_path: Path, part: str) -> None:
    step = Step(index=1, title="word", description="", status=StepStatus.FAILED)
    fields: dict[str, Any] = {"tasks": [step]}
    if part == "spec":
        fields["spec_content"] = _across(3000)
    else:
        step.error = _across(300)
    _clean(await _task_chat_row(tmp_path, _task_run("failed", **fields)))


@pytest.fixture()
def _plain_spawns(monkeypatch, posix_test_shell):
    """Commands run without the OS sandbox: these tests are about their output."""
    import os

    async def _plain(argv, **_kw):
        return list(argv), dict(os.environ), None

    monkeypatch.setattr(task_executor, "sandboxed_spawn_argv_async", _plain)
    monkeypatch.setattr("kiro_crew.cron_script.wrap_argv", lambda argv, **_k: (list(argv), None))
    monkeypatch.setattr("kiro_crew.cron_script._resolve_command_shell", lambda: posix_test_shell)
    # A stalled child is reported by its own timeout, inside pytest's 120 s.
    monkeypatch.setattr(task_executor, "TEST_TIMEOUT", 60)


@pytest.mark.usefixtures("_plain_spawns")
def test_a_command_jobs_long_output(tmp_path: Path) -> None:
    printed = tmp_path / "out.txt"
    printed.write_text(_across(64 * 1024), encoding="utf-8")
    result = run_command_sandboxed(
        f"cat {shlex.quote(str(printed))}", timeout=60
    )  # flake-ok: a stall cap under pytest's own timeout, not a wait
    assert result["status"] == "ok"
    # Redacted before its cut (cron_script_redaction._redacted_head), not cut by credential_cut.
    assert result["output"].endswith("[truncated — output exceeded 64KB]")

    state = _dashboard_state(tmp_path)
    job = CronJob(id="j1", name="job", message="")
    inject_cron_result_to_dashboard(
        state, job, redact(result["output"]), history=None, include_prompt=False
    )
    [row] = state.get_slot("cron-j1").messages
    _clean(row["content"])


@pytest.mark.asyncio
@pytest.mark.usefixtures("_plain_spawns")
async def test_a_failing_test_commands_last_lines(tmp_path: Path) -> None:
    """The end is kept here, so the cut takes the credential's first half."""
    tail = " more words" * 200
    tail = tail[-(2000 - _KEPT) :]
    script = tmp_path / "check.py"
    # Each attempt prints other words, or the runner reports a loop in their place.
    script.write_text(
        "import pathlib, sys\n"
        "ran = pathlib.Path('ran.log')\n"
        "nth = len(ran.read_text(encoding='utf-8')) if ran.exists() else 0\n"
        "ran.write_text('x' * (nth + 1), encoding='utf-8')\n"
        f"text = {'word ' * 400 + _SECRET + tail!r}\n"
        "print(text.replace('more', ('more', 'some', 'many', 'last')[nth % 4]), end='')\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    runner = TaskRunner(sessions=_sessions(), auto_test=True, work_dir=tmp_path)
    runner._test_cmd = [sys.executable, str(script)]
    step = Step(index=1, title="Impl", description="d")
    run = _run(tmp_path, step)
    assert not await runner._execute_single_task(run, step)
    assert step.error.count("...\n") >= 1

    # The whole error is what a failed run carries to its chat.
    run.task_id, run.status, run.error = "t1", "failed", step.error
    _clean(await _task_chat_row(tmp_path, run))


@pytest.mark.asyncio
async def test_a_dependency_error_that_ended_a_step(tmp_path: Path) -> None:
    """The provider's words are cut by the adapter, the signal and the chat summary."""
    sessions = _sessions()
    error = AcpError(_across(200, "AccessDeniedException: not authorized. "))
    sessions.get_or_create = AsyncMock(side_effect=error)
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    runner._task_admission = RunnerAdmission(None, lane=RunnerLane(1)).in_memory()
    step = Step(index=1, title="Impl", description="d")
    run = _run(tmp_path, step)
    assert not await runner._execute_single_task(run, step)
    assert step.error.startswith("dependency ")

    run.task_id, run.status = "t1", "failed"
    _clean(await _task_chat_row(tmp_path, run))


class _HttpError(Exception):
    def __init__(self, text: str, status: int) -> None:
        super().__init__(text)
        self.status = status


@pytest.mark.parametrize(
    "signal",
    [
        lambda: http.classify(_HttpError(_across(200), 503)),
        lambda: github.classify_stderr(_across(200, "HTTP 401: Bad credentials ")),
        lambda: github.classify_response(429, {}, body=_across(200)),
        lambda: github.classify_response(503, {}, body=_across(200)),
        lambda: github.classify_graphql_errors([{"type": "RATE_LIMITED", "message": _across(200)}]),
        lambda: github.classify_graphql_errors([{"type": "FORBIDDEN", "message": _across(200)}]),
        lambda: github.classify_graphql_errors([{"type": "NOT_FOUND", "message": _across(200)}]),
    ],
    ids=["http", "gh", "gh-429", "gh-503", "graphql-limit", "graphql-auth", "graphql-missing"],
)
def test_every_adapters_error_detail(signal: Any) -> None:
    _clean(signal().detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("heading", ["# Task: ", "# ", ""], ids=["task", "heading", "line"])
async def test_a_runs_name_in_a_notice_to_its_chat(tmp_path: Path, heading: str) -> None:
    orch = _make_orchestrator()
    for name in ("sessions", "ctx_builder", "conv_log", "consolidator"):
        setattr(orch, name, MagicMock())
    orch._deliver_channel_reply = AsyncMock(return_value=False)
    state = orch.dashboard_state = _dashboard_state(tmp_path)
    state.notify = MagicMock()
    slot = state.get_or_create_slot("chat-1")
    with patch("kiro_crew.slack.gateway.TaskRunner") as built:
        orch._init_task_runner()
    # One unbroken line, so the name is not shortened at a space before the credential.
    line = "word-" * 7 + "/" + _SECRET + "/" + "more-" * 9
    run = _task_run("running", name=auto_name(heading + line))
    assert 0 < len(run.name) <= 60

    await task_reporter.notify(
        "Error: Task 1: process died",
        "stopped",
        run,
        built.call_args.kwargs["on_notify"],
        session_key="dashboard:chat-1",
    )
    [row] = slot.messages
    _clean(row["content"])


def test_a_workflow_runs_long_result(tmp_path: Path) -> None:
    state = _dashboard_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    snapshot = {
        "name": "w",
        "run_id": "wf_1",
        "status": "finished",
        "session_key": "dashboard:chat-1",
        "result": _across(4000),
    }
    assert inject_workflow_result(state, "wf_1", snapshot)
    row = slot.messages[-1]["content"]
    assert "truncated" in row
    _clean(row)


async def _completion_row(tmp_path: Path, info: SubagentInfo) -> str:
    """The row a sub-agent's completion becomes when its parent's queue drains it."""
    state, slot = _dashboard_state(tmp_path), _slot()
    state.subagents = None
    announce = _compose_subagent_completion(info, _flush_only=False).announce
    slot.queue_append(announce, kind=SUBAGENT_COMPLETION_KIND)
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", new=MagicMock(return_value=MagicMock())),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    [row] = [m for m in slot.messages if m["role"] == "subagent"]
    return row["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("story", ["", "tried two other models"], ids=["plain", "after-fallback"])
async def test_a_sub_agent_that_raised(tmp_path: Path, monkeypatch, story: str) -> None:
    from kiro_crew.llm_helpers_parts import model_fallback
    from kiro_crew.process_identity import MAX_ERROR_DETAIL_LEN

    monkeypatch.setattr("kiro_crew.subagent_persistence._SUBAGENTS_DIR", tmp_path / "subagents")
    monkeypatch.setattr(model_fallback, "fallback_story_of", lambda _exc: story)
    lead = "ValueError: "
    limit = MAX_ERROR_DETAIL_LEN - (len(story) + 3 if story else 0)
    message = _across(limit, lead)[len(lead) :]
    manager = _manager(ctx_builder=MagicMock())
    info = SubagentInfo(id="dead1", task="t", parent_session_key="dashboard:chat-1")
    manager._agents["dead1"] = info
    manager._running_count = 1

    async def _raise(*_a: Any, **_kw: Any) -> None:
        raise ValueError(message)

    with (
        patch.object(manager, "_run_inner", _raise),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        await finished(manager._run(info), "the run settling")
    assert info.error.startswith(lead) and len(info.error) <= MAX_ERROR_DETAIL_LEN
    assert story in info.error
    _clean(await _completion_row(tmp_path, info))


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["tool", "http", "manager"])
async def test_a_sub_agent_that_never_started(tmp_path: Path, sender: str) -> None:
    """The reason is cut by the tool that sends it, the handler and the manager."""
    announced: list[SubagentInfo] = []

    async def _on_done(info: SubagentInfo) -> None:
        announced.append(info)

    manager = _manager(on_done=_on_done)
    body = {
        "batch_id": "w1",
        "batch_total": 2,
        "reason": _across(300),
        "parent_session": "dashboard:chat-1",
    }
    if sender == "tool":
        with patch.object(mcp_core, "_post", return_value={"error": body["reason"]}) as post:
            mcp_core._call_tool("spawn_run", {"tasks": ["one", "two"]})
        body = next(c.args[1] for c in post.call_args_list if c.args[0] == "/api/spawn/lost")
        body["parent_session"] = "dashboard:chat-1"
    if sender == "manager":
        with patch("kiro_crew.subagent.sel"):
            manager.record_lost_submission(
                "w1", 2, body["reason"], parent_session_key=body["parent_session"]
            )
    else:
        state = _dashboard_state(tmp_path)
        state.subagents, state.owner_id = manager, _OWNER_SUBJECT
        with patch("kiro_crew.subagent.sel"):
            resp = await messaging.api_spawn_lost(_Req(state, body))
        assert resp.status == 200
    for task in list(manager._tasks.values()):
        await finished(task, "the announce")
    assert "spawn submission lost" in announced[0].error
    _clean(await _completion_row(tmp_path, announced[0]))
