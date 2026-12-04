"""Recorders for a pooled task's limits (App Kit level 43), shared by the pool's task tests.

The session manager, the provider and the hook gate are recorders; the stream is replaced
by one that feeds events through the turn's own observer and the REAL permission resolver,
with exactly the policy, gate, approver and floor the SDK handed the stream.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import llm_helpers, name_grant
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, EVENT_TOOL_CALL, AcpEvent
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.apps import agent_turn_limits, agent_turn_sdk
from kiro_crew.apps.agent_turn_sdk import AgentTurnSDK
from kiro_crew.hooks import ToolHookResult
from kiro_crew.shared_crew import turn_gate

APP = "task-probe"
AGENT = "reviewer"
#: Names a hang only; every awaited turn here finishes on its own signal.
BOUND = 30.0


def pass_turn_checks(mp: pytest.MonkeyPatch) -> None:
    """The pool's launch, ownership and admission checks pass (their own files pin them)."""
    mp.setattr(agent_turn_sdk, "_default_agent", lambda: "host-default")
    mp.setattr(agent_turn_sdk, "_not_own_denial", lambda _app, _agent: None)
    mp.setattr(agent_turn_sdk, "_launch_plan", lambda _app, _agent, _backend, **_kw: (None, ""))
    # Every claim lands on KAS, which asks for each read, grep, write and shell call.
    mp.setattr(agent_turn_sdk, "_turn_backend", AsyncMock(return_value=ACP_BACKEND_KAS))
    mp.setattr(agent_turn_sdk, "_claim_refusal", lambda _app, _provider, _copy: None)
    mp.setattr(agent_turn_sdk, "_entry_owner", lambda _sessions, _key: None)
    mp.setattr(agent_turn_sdk, "_turn_approver", None, raising=False)
    # The registered spec is a dict here, never a file: one stable mark stands for it.
    mp.setattr(agent_turn_limits, "_file_mark", lambda _path: (0,))

    async def _admit(work: Any, **_kwargs: Any) -> Any:
        return await work

    mp.setattr(turn_gate, "run_admitted_or_raise", _admit)

    async def _clean(_event: object) -> None:
        return None

    mp.setattr(name_grant, "refusal_for_event", _clean)


class Provider:
    """The session's provider: approvals, rejections and cancels are recorded."""

    def __init__(self) -> None:
        self.approved: list[str] = []
        self.rejected: list[str] = []
        self.cancels = 0
        self.last_prompt_stats: Any = None
        self.session_id = ""
        self.cwd = ""

    async def approve_tool(self, request_id: str) -> None:
        self.approved.append(request_id)

    async def reject_tool(self, request_id: str) -> None:
        self.rejected.append(request_id)

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        self.cancels += 1
        return "acked"


class Manager:
    """The session manager calls a pooled task makes; every session it opens is recorded."""

    def __init__(self) -> None:
        self.provider = Provider()
        self.opened: list[dict[str, Any]] = []
        self.agents: dict[str, str] = {}

    async def get_or_create(self, key: str, agent: str | None = None, **kwargs: Any):
        self.opened.append({"key": key, "agent": agent, **kwargs})
        self.agents[key] = agent or ""
        return self.provider, True, False

    def get_agent(self, key: str) -> str:
        return self.agents.get(key, "")

    def conversation_provider(self, key: str) -> str:
        return "acp"

    def release(self, key: str) -> None:
        return None

    async def reset(self, key: str) -> None:
        return None

    async def destroy(self, key: str) -> None:
        return None


class Gate:
    """The hook gate: allows every call but the titles it denies, and records what it judged."""

    def __init__(self, deny: tuple[str, ...] = ()) -> None:
        self.deny = set(deny)
        self.asked: list[str] = []

    def effective_denied_regexes(self) -> None:
        return None

    def on_tool_call(self, title: str, **_kwargs: Any) -> ToolHookResult:
        self.asked.append(title)
        if title in self.deny:
            return ToolHookResult.deny_policy("Blocked by policy: this call")
        return ToolHookResult.allow()


def perm(rid: str, **fields: Any) -> AcpEvent:
    """A permission request with the host-read identity *fields* name (``trusted`` it is)."""
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=rid,
        tool_call_id=rid,
        title=fields.pop("title", f"call {rid}"),
        mcp_identity_trusted=fields.pop("trusted", True),
        **fields,
    )


def read(rid: str, path: Path | str, **fields: Any) -> AcpEvent:
    return perm(
        rid, tool_name="read", tool_kind="read", raw_tool_params={"path": str(path)}, **fields
    )


def step(call_id: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=call_id, title=f"step {call_id}")


def sel_recorder(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    rows = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: rows)
    return rows


def tool_rows(rows: MagicMock) -> list[dict[str, Any]]:
    return [call.kwargs for call in rows.log_tool_invocation.call_args_list]


def streaming(monkeypatch: pytest.MonkeyPatch, events: list[Any]) -> dict[str, Any]:
    """Replace the stream with one that feeds *events* as ``stream_and_collect`` would.

    Each event goes to the turn's ``on_event`` first; a permission request then goes to
    the real resolver with the kwargs the SDK passed. A callable is run on the provider
    (a backend moving its billing). Returns the kwargs the SDK passed.
    """
    seen: dict[str, Any] = {}

    async def _stream(provider: Any, _message: str, **kwargs: Any) -> str:
        seen.update(kwargs)
        for event in events:
            if callable(event):
                event(provider)
                continue
            await kwargs["on_event"](event)
            # A real stream reads its next event off the pipe: other tasks run between.
            await asyncio.sleep(0)
            if event.kind == EVENT_PERMISSION_REQUEST:
                await llm_helpers._resolve_permission(
                    provider,
                    event,
                    kwargs["approval_policy"],
                    kwargs["hooks"],
                    on_tool_approval=kwargs.get("on_tool_approval"),
                    session_key=kwargs["session_key"],
                    agent=kwargs["agent"],
                    app=kwargs["app"],
                    turn_floor=kwargs.get("turn_floor"),
                    turn_withdrawal=kwargs.get("turn_withdrawal"),
                )
        return "reply"

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)
    return seen


def sdk(manager: Manager, data_dir: Path | None, gate: Any = None) -> AgentTurnSDK:
    return AgentTurnSDK(APP, lambda: manager, lambda: gate, data_dir=data_dir)


def run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, BOUND))


def work_dir(tmp_path: Path) -> Path:
    """``<tmp>/data/work`` with ``src/a.py`` in it, resolved: a task's work dir."""
    root = tmp_path / "data" / "work"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    return root.resolve()
