"""A task-runner step names the MCP servers its session could not start.

A step runs headless, so a server that failed to start in its session leaves the
step quietly short of tools. These tests drive the real ``execute_task`` turn
with a session whose own MCP report records a failed server, and read the
outcome where an operator reads it: the run's dashboard notifications.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import task_executor
from kiro_crew.acp.mcp_session_report import METHOD_KAS_MCP_STATUS, McpSessionReport
from kiro_crew.acp.types import (
    EVENT_MCP_OAUTH_REQUEST,
    EVENT_MCP_SERVER_INIT_FAILURE,
    EVENT_MCP_SERVER_INITIALIZED,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk import mcp_problems
from kiro_crew.agent_sdk.mcp_problems import UNATTENDED_MCP_WAIT_SECS
from kiro_crew.dashboard.handlers import usage
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.task_models import SESSION_PREFIX, Project, Task

_RUN_TASK_ID = "task-mcp-start"
_SESSION_KEY = f"{SESSION_PREFIX}:{_RUN_TASK_ID}:task1"


def _report(*, failed: bool) -> McpSessionReport:
    report = McpSessionReport()
    report.begin_session([])
    if failed:
        report.record_event(
            EVENT_MCP_SERVER_INIT_FAILURE,
            "azure-devops",
            "Cannot find module 'keytar.node'",
        )
    return report


class _FakeClient:
    def __init__(self, report: McpSessionReport, *, crash: bool = False) -> None:
        self._report = report
        self._crash = crash

    def mcp_session_report(self) -> McpSessionReport:
        return self._report

    def reset_report(self) -> None:
        self._report = _report(failed=False)

    async def stream(self, _prompt: str):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        if self._crash:
            raise RuntimeError("backend went away mid-turn")
        yield LLMEvent(kind=EVENT_COMPLETE)


class _SlowServerClient(_FakeClient):
    """A session whose spec declares a server that reports only if the step waits."""

    def __init__(self, *, reports_when_waited: bool, fails_mid_turn: str = "") -> None:
        report = _report(failed=False)
        report.record_declared({"mcpServers": {"azure-devops": {"command": "node"}}})
        super().__init__(report)
        self._reports_when_waited = reports_when_waited
        self._fails_mid_turn = fails_mid_turn
        self.waits: list[float] = []
        self.prompted_with_tools: bool | None = None

    async def wait_for_declared_mcp(self, timeout: float) -> tuple[str, ...]:
        self.waits.append(timeout)
        if self._reports_when_waited:
            self._report.record_event(EVENT_MCP_SERVER_INITIALIZED, "azure-devops")
        return self._report.declared_not_ready()

    async def stream(self, prompt: str):
        self.prompted_with_tools = not self._report.declared_not_ready()
        if self._fails_mid_turn:
            self._report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, self._fails_mid_turn, "boom")
        async for event in super().stream(prompt):
            yield event


@pytest.fixture()
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    # The usage row is not this test's subject; keep it off disk.
    monkeypatch.setattr(usage, "_write_token_record", lambda *_a, **_k: None)
    monkeypatch.setattr(usage, "read_context_tokens", lambda *a, **k: (100, 1000))
    monkeypatch.setattr(usage, "read_effective_agent", lambda *a, **k: "agentX")
    monkeypatch.setattr(usage, "read_effective_model", lambda *a, **k: "test-model")
    fake_config = MagicMock()
    fake_config.load.return_value = SimpleNamespace(agent=SimpleNamespace(provider="acp"))
    monkeypatch.setattr(task_executor, "KiroCrewConfig", fake_config)
    monkeypatch.setattr(task_executor, "check_context", AsyncMock())
    monkeypatch.setattr(task_executor, "build_task_prompt", AsyncMock(return_value="PROMPT"))


async def _run(client: _FakeClient, *, is_new: bool = True) -> tuple[bool, list[tuple[str, str]]]:
    task = Task(index=1, title="do the thing", description="desc")
    run = Project(spec_path="spec.md", spec_content="body")
    run.task_id = _RUN_TASK_ID
    run.tasks = [task]
    run.branch_name = ""
    run.work_dir = ""
    sessions = MagicMock()
    sessions.open_task_session = AsyncMock(return_value=(client, is_new, False))
    sessions.record_success = MagicMock()
    sessions.check_context_usage = MagicMock()
    sessions.release = MagicMock()
    # A real reset shuts the provider down, which replaces its MCP report with
    # an empty one; the failure handlers reset before the attempt's teardown.
    sessions.reset = AsyncMock(side_effect=lambda _key: client.reset_report())
    sessions.record_failure = AsyncMock()
    on_notify = AsyncMock()

    ok = await task_executor.execute_task(
        run, task, sessions, None, "agentX", None, False, None, "", on_notify, _SESSION_KEY
    )
    return ok, [(c.args[0], c.args[1]) for c in on_notify.call_args_list]


def _mcp_notices(notices: list[tuple[str, str]]) -> list[str]:
    return [body for title, body in notices if "MCP servers unusable" in title]


@pytest.mark.asyncio
async def test_failed_mcp_server_is_named_to_the_operator(quiet) -> None:
    ok, notices = await _run(_FakeClient(_report(failed=True)))

    assert ok is True
    [body] = _mcp_notices(notices)
    assert "azure-devops" in body
    assert "failed to start" in body
    assert "keytar" in body


@pytest.mark.asyncio
async def test_a_failing_step_names_the_server_once_across_retries(quiet) -> None:
    """A turn that never completes still says which server did not start, even
    though its failure handler reset the session before teardown, and a retry
    does not repeat the notice."""
    ok, notices = await _run(_FakeClient(_report(failed=True), crash=True))

    assert ok is False
    [body] = _mcp_notices(notices)
    assert "azure-devops" in body


@pytest.mark.asyncio
async def test_a_clean_session_adds_no_notice(quiet) -> None:
    """Negative control: no failure, no MCP notice."""
    ok, notices = await _run(_FakeClient(_report(failed=False)))

    assert ok is True
    assert _mcp_notices(notices) == []


@pytest.mark.asyncio
async def test_a_new_step_session_waits_for_its_slow_server_before_prompting(quiet) -> None:
    client = _SlowServerClient(reports_when_waited=True)
    ok, notices = await _run(client)

    assert ok is True
    assert client.waits == [UNATTENDED_MCP_WAIT_SECS]
    assert client.prompted_with_tools is True
    assert _mcp_notices(notices) == []


@pytest.mark.asyncio
async def test_a_step_still_missing_a_server_names_it_in_its_notice(quiet) -> None:
    """Named even when another server fails mid-turn and the end-of-step reading wins."""
    client = _SlowServerClient(reports_when_waited=False, fails_mid_turn="jira")
    ok, notices = await _run(client)

    assert ok is True
    [body] = _mcp_notices(notices)
    assert "azure-devops" in body
    assert "jira" in body


@pytest.mark.asyncio
async def test_a_reused_step_session_does_not_wait_again(quiet) -> None:
    client = _SlowServerClient(reports_when_waited=True)
    await _run(client, is_new=False)

    assert client.waits == []


class _LateServerClient(_FakeClient):
    """A step session whose declared server says *at_open* during the open-time
    wait and *mid_turn* once the turn runs (``""`` says nothing)."""

    def __init__(self, *, at_open: str, mid_turn: str, crash: bool = False) -> None:
        report = _report(failed=False)
        report.record_declared({"mcpServers": {"azure-devops": {"command": "node"}}})
        super().__init__(report, crash=crash)
        self._at_open, self._mid_turn = at_open, mid_turn

    def _say(self, kind: str) -> None:
        if kind:
            self._report.record_event(kind, "azure-devops", "spawn ENOENT")

    async def wait_for_declared_mcp(self, timeout: float) -> tuple[str, ...]:
        self._say(self._at_open)
        return self._report.declared_not_ready()

    async def stream(self, prompt: str):
        self._say(self._mid_turn)
        async for event in super().stream(prompt):
            yield event


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "at_open",
    ["", EVENT_MCP_SERVER_INIT_FAILURE, EVENT_MCP_OAUTH_REQUEST],
    ids=["silent", "failed", "awaiting-authorization"],
)
async def test_a_server_that_came_up_during_the_step_is_not_named(quiet, at_open) -> None:
    """Not ready when the session opened, connected by the step's end: the end
    reading is clean, and the reading from the open does not stand in for it."""
    client = _LateServerClient(at_open=at_open, mid_turn=EVENT_MCP_SERVER_INITIALIZED)
    ok, notices = await _run(client)

    assert ok is True
    assert client.mcp_session_report().declared_not_ready() == ()
    assert _mcp_notices(notices) == []


@pytest.mark.asyncio
async def test_a_reset_session_names_the_server_from_its_open_reading_once(quiet) -> None:
    """The crash's failure handler resets the session, and a real reset retires the
    report as the client's shutdown does: a fresh one, handed its reader."""
    client = _LateServerClient(at_open=EVENT_MCP_SERVER_INIT_FAILURE, mid_turn="", crash=True)

    def _retire() -> None:
        retired, client._report = client._report, McpSessionReport()
        retired.hand_over(client._report)

    client.reset_report = _retire
    ok, notices = await _run(client)

    assert mcp_problems.session_mcp_report_blank(client) is True

    assert ok is False
    [body] = _mcp_notices(notices)
    assert "failed to start: azure-devops" in body


@pytest.mark.asyncio
async def test_a_server_that_came_up_before_a_reset_is_not_named(quiet) -> None:
    """Silent at open, connected mid-turn, then the crash's handler resets the
    session: the reading the reset stands in for is the live one, not the open one."""
    client = _LateServerClient(at_open="", mid_turn=EVENT_MCP_SERVER_INITIALIZED, crash=True)
    ok, notices = await _run(client)

    assert ok is False
    assert _mcp_notices(notices) == []


@pytest.mark.asyncio
async def test_a_server_that_never_comes_up_is_named_once(quiet) -> None:
    ok, notices = await _run(_LateServerClient(at_open="", mid_turn=""))

    assert ok is True
    [body] = _mcp_notices(notices)
    assert body.endswith("Declared MCP servers that never reported: azure-devops")


@pytest.mark.asyncio
async def test_a_server_ready_at_open_that_fails_mid_turn_is_named_from_the_end(quiet) -> None:
    client = _LateServerClient(
        at_open=EVENT_MCP_SERVER_INITIALIZED, mid_turn=EVENT_MCP_SERVER_INIT_FAILURE
    )
    ok, notices = await _run(client)

    assert ok is True
    [body] = _mcp_notices(notices)
    assert "failed to start: azure-devops (spawn ENOENT)" in body


def _host_says(**params: object) -> McpSessionReport:
    report = _report(failed=False)
    report.record_frame(JsonRpcMessage(method=METHOD_KAS_MCP_STATUS, params=params), owned=True)
    return report


@pytest.mark.parametrize(
    "params",
    [
        {"servers": [], "accessModeFilteredServers": [{"name": "x"}]},
        {"servers": [{"name": "x", "status": "disabled"}]},
        {"servers": [{"name": "x", "status": "connecting"}]},
    ],
    ids=["registry-dropped", "host-disabled", "host-pending"],
)
def test_a_report_holding_any_server_state_is_not_blank(params) -> None:
    """Nothing declared and no bucket of the payload's own: still not what a reset leaves."""
    report = _host_says(**params)
    assert mcp_problems.session_mcp_report_blank(_FakeClient(report)) is False


def test_what_a_reset_leaves_is_blank() -> None:
    blank = mcp_problems.session_mcp_report_blank
    assert blank(_FakeClient(McpSessionReport())) is True
    assert blank(_FakeClient(_report(failed=False))) is True
    assert blank(None) is True
