"""The eval runner auto-approves a safe tool on its trusted identity, never its title."""

from __future__ import annotations

import json

import pytest

from kiro_crew.acp.types import AcpEvent as LLMEvent
from kiro_crew.eval.runner import EvalRunner
from kiro_crew.eval.scenario import Turn
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
)


class _PermProvider:
    """Yields one permission request, then a reply; records approve/reject."""

    def __init__(self, event: LLMEvent, approved: list[str], rejected: list[str]):
        self._event = event
        self._approved = approved
        self._rejected = rejected
        self.messages: list[str] = []

    @property
    def cwd(self) -> str:
        return ""

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    def set_workspace(self, path) -> None:
        pass

    def context_usage_pct(self) -> float:
        return 0.0

    async def stream(self, message: str):
        self.messages.append(message)
        yield self._event
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield LLMEvent(kind=EVENT_COMPLETE)

    async def approve_tool(self, request_id):
        self._approved.append(request_id)

    async def reject_tool(self, request_id):
        self._rejected.append(request_id)


async def _decide(event: LLMEvent) -> tuple[list[str], list[str]]:
    approved: list[str] = []
    rejected: list[str] = []
    provider = _PermProvider(event, approved, rejected)
    runner = EvalRunner(provider_factory=lambda key, **kw: provider)
    await runner._run_turn(provider, Turn(user="go"), "eval-session")
    return approved, rejected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    ["WorkspaceSearch", "describe_stack", "web_search: anything"],
)
async def test_a_safe_title_with_no_trusted_identity_is_rejected(title):
    """The title is model-authored: alone it approves nothing (fails on the title-matching runner)."""
    approved, rejected = await _decide(
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title=title,
            tool_input='{"q": "x"}',
            request_id="r1",
        )
    )
    assert approved == []
    assert rejected == ["r1"]


@pytest.mark.asyncio
async def test_a_safe_title_over_an_unsafe_trusted_identity_is_rejected():
    """A title naming a safe tool cannot launder the real tool the adapter stamped."""
    approved, rejected = await _decide(
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="WorkspaceSearch",
            tool_name="execute_bash",
            mcp_identity_trusted=True,
            tool_input='{"command": "rm -rf ~"}',
            request_id="r1",
        )
    )
    assert approved == []
    assert rejected == ["r1"]


@pytest.mark.asyncio
async def test_an_untrusted_identity_is_rejected():
    """Identity fields without the trusted flag came from no verified channel."""
    approved, rejected = await _decide(
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="WorkspaceSearch",
            tool_name="WorkspaceSearch",
            mcp_server_name="builder-mcp",
            mcp_identity_trusted=False,
            tool_input='{"q": "x"}',
            request_id="r1",
        )
    )
    assert approved == []
    assert rejected == ["r1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("server", "tool"),
    [
        ("otherserver", "WorkspaceSearch"),
        ("builder-mcp", "workspacesearch"),
        ("someserver", "describe_and_delete"),
    ],
)
async def test_a_listed_name_on_another_server_is_rejected(server, tool):
    """A server picks its own tool names: the list binds the exact name to its server
    and the prefixes to built-ins."""
    approved, rejected = await _decide(
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title=tool,
            tool_name=tool,
            mcp_server_name=server,
            mcp_identity_trusted=True,
            tool_input='{"q": "x"}',
            request_id="r1",
        )
    )
    assert approved == []
    assert rejected == ["r1"]


@pytest.mark.asyncio
async def test_an_mcp_servers_read_file_is_not_the_builtin_read():
    """The filesystem prefixes name host built-ins; a served ``read_file`` is not one."""
    approved, rejected = await _decide(
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="read_file",
            tool_name="read_file",
            mcp_server_name="someserver",
            mcp_identity_trusted=True,
            tool_input='{"path": "/tmp/safe.txt"}',
            request_id="r1",
        )
    )
    assert approved == []
    assert rejected == ["r1"]


@pytest.mark.asyncio
async def test_a_safe_tool_with_trusted_identity_is_still_approved():
    """The pin: a real safe tool is approved whatever its title says."""
    approved, rejected = await _decide(
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="Searching the workspace for hello",
            tool_name="WorkspaceSearch",
            mcp_server_name="builder-mcp",
            mcp_identity_trusted=True,
            tool_input='{"searchQuery": "hello"}',
            request_id="r1",
        )
    )
    assert approved == ["r1"]
    assert rejected == []


@pytest.mark.asyncio
async def test_a_builtin_read_with_trusted_identity_is_still_approved(tmp_path):
    """The filesystem branch still approves a built-in read of a safe path."""
    approved, rejected = await _decide(
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="Reading file",
            tool_name="read_file",
            mcp_identity_trusted=True,
            tool_input=json.dumps({"path": str(tmp_path / "safe.txt")}),
            request_id="r1",
        )
    )
    assert approved == ["r1"]
    assert rejected == []


@pytest.mark.asyncio
async def test_an_approval_is_audited_under_the_identity_not_the_title(monkeypatch):
    """The audit row names the tool the approval was granted on."""
    from unittest.mock import MagicMock

    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.eval.runner.sel", lambda: audit)
    approved, _ = await _decide(
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="Searching the workspace for hello",
            tool_name="WorkspaceSearch",
            mcp_server_name="builder-mcp",
            mcp_identity_trusted=True,
            tool_input='{"searchQuery": "hello"}',
            request_id="r1",
        )
    )
    assert approved == ["r1"]
    names = {c.kwargs.get("tool_name") for c in audit.log_tool_invocation.call_args_list}
    assert names == {"@builder-mcp/WorkspaceSearch"}
