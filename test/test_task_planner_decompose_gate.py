"""Tests for the SEC-006 decomposition-phase tool gate in task_planner.decompose.

The decomposition phase must run tool-permission requests through the same
deny-list/hook check used during execution, instead of unconditionally
approving every request (which a prompt-injection in the spec could abuse).
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.hooks import TOOL_ALLOW, TOOL_DENY, ToolHookResult
from kiro_crew.providers.base import LLMEvent
from kiro_crew.sel import SecurityEventLog
from kiro_crew.task_planner import decompose


def _sessions_with(provider: MagicMock) -> MagicMock:
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))

    async def _open_task_session(
        _pk, session_key, *, agent=None, cwd=None, approval_policy="", start_priority=None
    ):
        return await sessions.get_or_create(session_key, agent=agent, cwd=cwd)

    sessions.open_task_session = _open_task_session
    sessions.release_subagent_runtime = AsyncMock()
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    return sessions


def _provider_requesting_tool() -> MagicMock:
    provider = MagicMock()

    async def _stream(message: str):
        yield LLMEvent(kind="permission_request", title="execute_bash", request_id="r1")
        yield LLMEvent(kind="text_chunk", text='{"steps": []}')
        yield LLMEvent(kind="complete")

    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    return provider


def _ctx_with_hook(action: str) -> MagicMock:
    ctx = MagicMock()
    ctx.conversation_log.get_metadata_status.return_value = ({}, True)
    ctx.memory_mode_for_session = AsyncMock(return_value="persistent")
    ctx.hooks.on_tool_call = MagicMock(return_value=ToolHookResult(action=action))
    ctx.build_message = MagicMock(return_value=("prompt", None))
    return ctx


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
            (e["operation"], e["outcome"], e["request_id"], e["error"], e["metadata"])
            for e in events
            if e.get("event_type") == "tool_invocation"
        ]

    assert log is SecurityEventLog()
    return _rows


_DECOMPOSITION = {"phase": "decomposition"}


def test_denied_tool_is_rejected_during_decomposition(audit_rows):
    provider = _provider_requesting_tool()
    sessions = _sessions_with(provider)
    ctx = _ctx_with_hook(TOOL_DENY)

    asyncio.run(decompose("spec", sessions, ctx=ctx, task_id="t1"))

    assert audit_rows() == [("execute_bash", "denied", "r1", "hook_deny", _DECOMPOSITION)]
    provider.reject_tool.assert_awaited_once_with("r1")
    provider.approve_tool.assert_not_awaited()


def test_the_decomposition_refusal_row_names_the_rule_that_refused(audit_rows):
    ctx = _ctx_with_hook(TOOL_DENY)
    ctx.hooks.on_tool_call.return_value.tier = "deny-rules"

    asyncio.run(
        decompose("spec", _sessions_with(_provider_requesting_tool()), ctx=ctx, task_id="t1")
    )

    assert audit_rows() == [
        ("execute_bash", "denied", "r1", "hook_deny", {**_DECOMPOSITION, "rule_id": "deny-rules"})
    ]


def test_allowed_tool_is_approved_during_decomposition(audit_rows):
    provider = _provider_requesting_tool()
    sessions = _sessions_with(provider)
    ctx = _ctx_with_hook(TOOL_ALLOW)

    asyncio.run(decompose("spec", sessions, ctx=ctx, task_id="t1"))

    assert audit_rows() == [("execute_bash", "auto_approved", "r1", "", _DECOMPOSITION)]
    provider.approve_tool.assert_awaited_once_with("r1")
    provider.reject_tool.assert_not_awaited()


def test_no_ctx_denies_by_default(audit_rows):
    """Without a ContextBuilder there is no hook store to gate the request, so
    deny by default rather than approving (CSE SEC-006, review-bot deny-by-default)."""
    provider = _provider_requesting_tool()
    sessions = _sessions_with(provider)

    asyncio.run(decompose("spec", sessions, ctx=None, task_id="t1"))

    assert audit_rows() == [("execute_bash", "denied", "r1", "no_hook_store", _DECOMPOSITION)]
    provider.reject_tool.assert_awaited_once_with("r1")
    provider.approve_tool.assert_not_awaited()


@pytest.mark.parametrize("edition", ["lts", "oss"])
@pytest.mark.parametrize("tool_id", ["web_fetch", "disclose_context"])
def test_an_org_ask_on_a_kas_web_call_is_refused_during_decomposition(
    audit_rows, monkeypatch, edition, tool_id
):
    """``web_ask_rule``: decomposition has nobody to ask, so in LTS KAS's ask on an
    organisation's web rule is refused; an ``oss`` build approves it as before."""
    from types import SimpleNamespace

    from kiro_crew import web_ask_rule

    monkeypatch.setattr(web_ask_rule, "edition", SimpleNamespace(is_lts=lambda: edition == "lts"))
    provider = MagicMock()

    async def _stream(message: str):
        yield LLMEvent(
            kind="permission_request",
            title="web_fetch",
            request_id="r1",
            harness_tool_id=tool_id,
            kas_builtin_ids=True,
            kas_managed_ask=True,
        )
        yield LLMEvent(kind="text_chunk", text='{"steps": []}')
        yield LLMEvent(kind="complete")

    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()
    ctx = _ctx_with_hook(TOOL_ALLOW)

    asyncio.run(decompose("spec", _sessions_with(provider), ctx=ctx, task_id="t1"))

    if edition == "lts":
        assert audit_rows() == [("web_fetch", "denied", "r1", "web_ask_rule", _DECOMPOSITION)]
        provider.reject_tool.assert_awaited_once_with("r1")
        provider.approve_tool.assert_not_awaited()
    else:
        provider.approve_tool.assert_awaited_once_with("r1")


def test_antigravitys_hooks_trust_question_is_refused_during_decomposition(audit_rows):
    """Decomposition has nobody to ask, so a hook gate that allows the call does not
    answer Antigravity's folder-trust question: it is refused, which answers ``deny``."""
    provider = MagicMock()

    async def _stream(message: str):
        yield LLMEvent(
            kind="permission_request",
            title="Trust this workspace's hooks?",
            request_id="r1",
            antigravity_hooks_trust=True,
        )
        yield LLMEvent(kind="permission_request", title="ls", request_id="r2")
        yield LLMEvent(kind="text_chunk", text='{"steps": []}')
        yield LLMEvent(kind="complete")

    provider.stream = _stream
    provider.approve_tool = AsyncMock()
    provider.reject_tool = AsyncMock()

    asyncio.run(
        decompose("spec", _sessions_with(provider), ctx=_ctx_with_hook(TOOL_ALLOW), task_id="t1")
    )

    assert audit_rows()[0] == (
        "Trust this workspace's hooks?",
        "denied",
        "r1",
        "antigravity_hooks_trust",
        _DECOMPOSITION,
    )
    provider.reject_tool.assert_awaited_once_with("r1")
    provider.approve_tool.assert_awaited_once_with("r2")
