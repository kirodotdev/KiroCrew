"""opencode Side Chat grep and glob: a proof must cover the paths the tool walks.

grep and glob walk the tree below the root they name, so a root that holds a
sensitive location (a home folder with ``~/.aws`` or ``~/.ssh``) is not proven,
and a glob pattern that climbs out of the one given or roots in a protected
folder (``../x``, ``~/.aws/*``, a Windows drive or leading separator) is not
proven either. The READ_ONLY gate's ``read_only_builtin_paths_proven`` judges
these calls and rejects them. A safe absolute root stays approved.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from kiro_crew import security
from kiro_crew.acp import _dispatch
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_OPENCODE
from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent


def _event(
    *, name: str, raw: dict[str, Any], kind: str = "search", side_read_only: bool = True
) -> LLMEvent:
    """One opencode tool_call + permission pair through the real parser."""
    caches: dict[str, Any] = {
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "harness_tool_name_cache": {},
    }
    first = {
        "sessionUpdate": "tool_call",
        "toolCallId": "call_1",
        "title": name,
        "kind": kind,
        "status": "pending",
        "rawInput": {},
    }
    _dispatch.parse_session_update(first, **caches)
    update = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call_1",
        "title": name,
        "kind": kind,
        "status": "in_progress",
        "rawInput": raw,
    }
    _dispatch.parse_session_update(update, **caches)
    msg = JsonRpcMessage(
        id="perm-1",
        method="session/request_permission",
        params={
            "sessionId": "opencode-session-1",
            "toolCall": {
                "toolCallId": "call_1",
                "title": name,
                "kind": kind,
                "status": "pending",
                "rawInput": raw,
            },
            "options": [
                {"optionId": "once", "kind": "allow_once", "name": "Allow once"},
                {"optionId": "always", "kind": "allow_always", "name": "Always allow"},
                {"optionId": "reject", "kind": "reject_once", "name": "Reject"},
            ],
        },
    )
    event, _ = _dispatch.build_permission_event(
        msg,
        **caches,
        harness_backend=ACP_BACKEND_OPENCODE,
        side_read_only=side_read_only,
    )
    assert event is not None
    return AcpProvider._to_llm_event(event)


class _ScriptedProvider:
    def __init__(self, event: LLMEvent) -> None:
        self._events = [
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="on it"),
            event,
            LLMEvent(kind=EVENT_COMPLETE, text=""),
        ]
        self.approved: list[Any] = []
        self.rejected: list[Any] = []

    async def stream(self, message: str):
        for event in self._events:
            yield event

    async def approve_tool(self, request_id: Any) -> None:
        self.approved.append(request_id)

    async def reject_tool(self, request_id: Any) -> None:
        self.rejected.append(request_id)


async def _gate(acp_event: LLMEvent, policy: ToolApprovalPolicy) -> _ScriptedProvider:
    from kiro_crew.hooks import HookManager, HooksConfig

    provider = _ScriptedProvider(acp_event)
    await stream_and_collect(
        provider,  # type: ignore[arg-type]
        "q",
        approval_policy=policy,
        hooks=HookManager(HooksConfig()),
        retry_transient=False,
    )
    return provider


def _sensitive_under(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """Make ``root`` (and only it) read as a folder holding a sensitive location."""
    real = security.path_contains_sensitive

    def fake(path: str, *args: Any, **kwargs: Any) -> bool:
        if Path(path) == root:
            return True
        return real(path, *args, **kwargs)

    monkeypatch.setattr(security, "path_contains_sensitive", fake)


async def _assert_refused(event: LLMEvent, name: str) -> None:
    """The call reaches the gate as the named built-in, and READ_ONLY rejects it."""
    assert event.harness_builtin_tool == name
    assert event.side_read_only_refusal == ""
    provider = await _gate(event, ToolApprovalPolicy.READ_ONLY)
    assert provider.approved == [] and provider.rejected == ["perm-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["grep", "glob"])
async def test_a_root_holding_a_sensitive_location_is_refused(tmp_path, monkeypatch, name):
    _sensitive_under(monkeypatch, tmp_path)
    raw = {"pattern": "x" if name == "grep" else "*", "path": str(tmp_path)}
    await _assert_refused(_event(name=name, raw=raw), name)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pattern",
    ["~/.aws/*", "../outside/*", "sub/../../outside/*", "..\\outside\\*", 5, None],
)
async def test_a_glob_pattern_that_leaves_its_root_is_refused(tmp_path, pattern):
    raw: dict[str, Any] = {"pattern": pattern, "path": str(tmp_path)}
    await _assert_refused(_event(name="glob", raw=raw), "glob")


@pytest.mark.asyncio
async def test_a_glob_with_no_pattern_is_refused(tmp_path):
    await _assert_refused(_event(name="glob", raw={"path": str(tmp_path)}), "glob")


@pytest.mark.asyncio
async def test_a_glob_pattern_rooted_in_a_sensitive_location_is_refused(tmp_path, monkeypatch):
    protected = tmp_path / "protected"
    protected.mkdir()
    _sensitive_under(monkeypatch, protected)
    raw = {"pattern": f"{protected}/*", "path": str(tmp_path)}
    await _assert_refused(_event(name="glob", raw=raw), "glob")


@pytest.mark.asyncio
@pytest.mark.parametrize("pattern", ["\\etc\\*", "C:\\Users\\*.txt", "C:secret/*"])
async def test_a_windows_rooted_glob_pattern_is_refused(tmp_path, monkeypatch, pattern):
    """The gate's glob-root rule reads Windows roots the Windows way on any host."""
    import ntpath

    from kiro_crew import hooks

    original = hooks._glob_pattern_leaves_root
    monkeypatch.setattr(
        hooks,
        "_glob_pattern_leaves_root",
        lambda p, pathmod=ntpath: original(p, pathmod),
    )
    raw = {"pattern": pattern, "path": str(tmp_path)}
    await _assert_refused(_event(name="glob", raw=raw), "glob")


@pytest.mark.asyncio
async def test_a_safe_absolute_grep_and_glob_stay_approved(tmp_path):
    for name, raw in (
        ("grep", {"pattern": "x", "path": str(tmp_path)}),
        ("glob", {"pattern": "*.txt", "path": str(tmp_path)}),
    ):
        event = _event(name=name, raw=raw)
        assert event.harness_builtin_tool == name
        provider = await _gate(event, ToolApprovalPolicy.READ_ONLY)
        assert provider.approved == ["perm-1"] and provider.rejected == []


@pytest.mark.asyncio
async def test_a_glob_pattern_inside_its_root_stays_approved_when_root_is_safe(
    tmp_path, monkeypatch
):
    """A sensitive location under a different root does not taint this one."""
    _sensitive_under(monkeypatch, tmp_path / "elsewhere")
    event = _event(name="glob", raw={"pattern": "docs/*.md", "path": str(tmp_path)})
    assert event.harness_builtin_tool == "glob"
