"""An agent spec's own PreToolUse guard on a task run's planning, review and lesson turns.

On a backend where Kiro Crew, not the harness, fires the agent spec's ``hooks`` (KAS), a
task run's planning turn (``task_planner.decompose``), its self-review
(``task_executor.self_review``) and its lesson extraction
(``run_reporting._call_llm_for_lesson``) answer their own permission requests with nobody
watching. Each asks ``channel_spec_hooks.SessionSpecGate`` first, so a guard that exits 2
stops the call before the turn's approval, as on the run's step turn.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew import task_executor, task_planner
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.hooks import (
    HOOK_EVENT_PRE_TOOL_USE,
    TOOL_ALLOW,
    ScriptHook,
    ScriptHookResult,
    ToolHookResult,
)
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST
from kiro_crew.sel import SecurityEventLog
from kiro_crew.session import BACKGROUND_KEY
from kiro_crew.task_models import Project, Task
from kiro_crew.taskrunner_parts import run_reporting


class _Session:
    """A task run's session on *backend* whose agent asks to run one shell command.

    It reports its backend's capabilities, as a session on the run's runtime does.
    """

    def __init__(self, backend: str) -> None:
        self.capabilities = capabilities_for(backend)
        self._agent = "a1"
        self.session_id = "acp-1"
        self.cwd = "/w"
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def stream(self, message, **_kw):
        yield AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="rq1", title="Running: echo hi")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw):
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)


def _sessions(session: _Session) -> MagicMock:
    """A session manager double that hands out *session*."""
    sessions = MagicMock()
    sessions.open_task_session = AsyncMock(return_value=(session, True, False))
    sessions.get_or_create = AsyncMock(return_value=(session, True, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.recycle_background = AsyncMock()
    return sessions


@pytest.fixture
def guard(monkeypatch) -> dict:
    """Agent ``a1``'s spec: one PreToolUse guard on every tool; ``exit`` is its exit code.

    The spec read always returns the guard, so whether Crew asks it on a backend is
    decided by the code under test, never by this fixture.
    """
    record: dict = {"exit": 2, "runs": [], "agents": []}

    async def fake_turn_spec_hooks(provider, agent, **_kw):
        record["agents"].append(agent)
        hook = ScriptHook(
            id="spec:a1:preToolUse:0",
            name="guard.sh",
            event=HOOK_EVENT_PRE_TOOL_USE,
            matcher="*",
            command="guard.sh",
            spec_origin="user",
        )
        return spec_hooks.TurnSpecHooks([hook], "/w", False, True)

    async def fake_run(hook, context="", hook_event=None, cwd=None, **_kw):
        record["runs"].append((hook.command, (hook_event or {}).get("session_key")))
        return ScriptHookResult(
            hook_id=hook.id, hook_name=hook.name, event=hook.event, exit_code=record["exit"]
        )

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", fake_turn_spec_hooks)
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    # No Hooks-page store in this process: only the spec's own guard may run.
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
    # The review writes its usage row; keep it off disk.
    monkeypatch.setattr(usage_mod, "_write_token_record", lambda record, now: None)
    return record


@pytest.fixture
def spec_hook_denials(tmp_path, monkeypatch):
    """A synchronous security log under ``tmp_path``; returns its spec-hook refusals."""
    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    log = SecurityEventLog(base_dir=tmp_path / "sel", sync=True)
    assert log is SecurityEventLog()

    def _rows() -> list[tuple[str, str]]:
        path = tmp_path / "sel" / "security_events.jsonl"
        if not path.exists():
            return []
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        # The planning turn writes the step turn's row; review and lesson the shared ladder's.
        return [
            (e["outcome"], e["request_id"])
            for e in events
            if e.get("event_type") == "tool_invocation"
            and (
                (e.get("metadata") or {}).get("mechanism") == "spec_hook"
                or (e.get("metadata") or {}).get("reason") == "spec_hook_deny"
            )
        ]

    return _rows


async def _planning(session: _Session) -> str:
    # A run's context with a Hooks-page store that allows the call.
    ctx = MagicMock()
    ctx.conversation_log.get_metadata_status.return_value = ({}, True)
    ctx.memory_mode_for_session = AsyncMock(return_value="persistent")
    ctx.hooks.on_tool_call = MagicMock(return_value=ToolHookResult(action=TOOL_ALLOW))
    ctx.build_message = MagicMock(return_value=("prompt", None))
    await task_planner.decompose("spec", _sessions(session), ctx=ctx, task_id="r1", agent="a1")
    return "taskrunner:r1:decompose"


async def _review(session: _Session) -> str:
    run = Project(spec_path="t.md", spec_content="s", task_id="r1")
    task = Task(index=1, title="T", description="d")
    run.tasks = [task]
    with patch.object(task_executor.KiroCrewConfig, "load") as cfg:
        cfg.return_value.agent.provider = "acp"
        await task_executor.self_review(run, task, _sessions(session), "a1")
    return "taskrunner:r1:review"


async def _lesson(session: _Session) -> str:
    runner = SimpleNamespace(_ctx=None, _sessions=_sessions(session))
    await run_reporting._call_llm_for_lesson(
        runner, "p", runtime_key="taskrunner:r1:runtime", agent="a1"
    )
    return "taskrunner:r1:runtime:lesson"


async def _background_lesson(session: _Session) -> str:
    # No runtime key: the background session runs its own agent, whatever the run's is.
    runner = SimpleNamespace(_ctx=None, _sessions=_sessions(session))
    await run_reporting._call_llm_for_lesson(runner, "p", agent="run-agent")
    return BACKGROUND_KEY


@pytest.mark.parametrize(
    ("turn", "refusal_outcome"),
    [
        (_planning, "rejected"),
        (_review, "denied"),
        (_lesson, "denied"),
        (_background_lesson, "denied"),
    ],
    ids=["planning", "review", "lesson", "background-lesson"],
)
@pytest.mark.parametrize(
    ("backend", "exit_code", "refused", "runs"),
    [
        (ACP_BACKEND_KAS, 2, True, 1),
        (ACP_BACKEND_KAS, 0, False, 1),
        (ACP_BACKEND_KIRO, 2, False, 0),
    ],
)
def test_a_task_run_turn_asks_its_agents_spec_guard(
    guard, spec_hook_denials, turn, refusal_outcome, backend, exit_code, refused, runs
):
    guard["exit"] = exit_code
    session = _Session(backend)
    key = asyncio.run(turn(session))
    # Exit 2 refuses the call before the turn's approval; exit 0 lets it run as before;
    # kiro-cli runs the spec's hooks itself, so Crew never asks them.
    assert (session.rejected, session.approved) == ((["rq1"], []) if refused else ([], ["rq1"]))
    assert guard["runs"] == [("guard.sh", key)] * runs
    assert guard["agents"] == ["a1"] * runs
    assert spec_hook_denials() == [(refusal_outcome, "rq1")] * refused


class _ChildSession(_Session):
    """A task run's session whose native sub-agent asks to run the shell command."""

    async def stream(self, message, **_kw):
        yield AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="rq1",
            tool_call_id="child-tc",
            title="Running: echo hi",
            native_child_call=True,
            requesting_subagent="kid",
        )
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.mark.parametrize("turn", [_planning, _review], ids=["planning", "review"])
def test_a_task_run_turn_asks_the_guard_for_a_native_sub_agents_call(
    guard, spec_hook_denials, turn
):
    """The sub-agent's request arrives on the run's session, so the session agent's
    spec guard meets it and its exit 2 refuses the call."""
    session = _ChildSession(ACP_BACKEND_KAS)
    key = asyncio.run(turn(session))
    assert (session.rejected, session.approved) == (["rq1"], [])
    assert guard["runs"] == [("guard.sh", key)]
