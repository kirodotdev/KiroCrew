"""Shared frames and a turn runner for the KAS sub-agent dispatch hook tests.

The frames are the recorded ones: the live capture with one ordinary MCP call and one
``invoke_sub_agent`` call, the recorded failed dispatch (no permission request), and the
recorded nested start. A test changes a copy, never the fixture.
"""

from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from chat_runner_coverage_helpers import _complete, _drive, _runner_state, _set_stream, _slot

import kiro_crew.config.paths as paths_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_SUBAGENT_LIST,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.hooks import ScriptHookResult, ScriptHookStore
from kiro_crew.providers.acp_turns import _to_llm_event

FIXTURES = Path(__file__).parent / "fixtures"
LIVE = FIXTURES / "acp_frames/kas/tools-allowlist-kas-subagents-chat-live.jsonl"
NOT_FOUND = FIXTURES / "kas_native_subagents/dispatch-agent-not-found.jsonl"
NESTED = FIXTURES / "kas_native_subagents/nested-dispatch-chain.jsonl"
SESSION = "kas-session-1"
AGENT = "kas-hooked"
DISPATCH_PREFIX = "invoke_subagent_"


def handle(backend: str = ACP_BACKEND_KAS, session: str = SESSION) -> AcpSessionHandle:
    runtime = MagicMock()
    runtime.acp_backend = backend
    runtime.pid = None
    runtime.is_alive = MagicMock(return_value=True)
    runtime.send_notification = AsyncMock()
    return AcpSessionHandle(session, asyncio.Queue(), runtime)


def update_frame(update: dict, sid: str = SESSION) -> dict:
    return {"method": "session/update", "params": {"sessionId": sid, "update": update}}


def request_frame(params: dict, request_id: int = 1) -> dict:
    return {"method": "session/request_permission", "id": request_id, "params": params}


def feed(h: AcpSessionHandle, frame: dict) -> list[AcpEvent]:
    """The events one recorded frame yields from the session handle."""
    msg = JsonRpcMessage(method=frame["method"], id=frame.get("id"), params=frame["params"])
    if frame["method"] == "session/update":
        return h._handle_update(msg)
    event = h._build_permission_event(msg)
    return [event] if event is not None else []


def _is_dispatch(frame: dict) -> bool:
    params = frame.get("params") or {}
    update = params.get("update") or {}
    call = update.get("toolCallId") or (params.get("toolCall") or {}).get("toolCallId") or ""
    return str(call).startswith(DISPATCH_PREFIX)


def live_frames() -> list[dict]:
    lines = LIVE.read_text(encoding="utf-8").splitlines()[1:]
    return [f for f in map(json.loads, lines) if "method" in f]


def live_dispatch() -> dict[str, dict]:
    """The recorded dispatch's frames: ``call``, ``request``, ``progress``, ``done``."""
    frames = [f for f in live_frames() if _is_dispatch(f)]
    updates = [f for f in frames if f["method"] == "session/update"]
    (request,) = [f for f in frames if f["method"] == "session/request_permission"]
    return {"call": updates[0], "request": request, "progress": updates[1], "done": updates[2]}


def not_found_frames() -> list[dict]:
    lines = NOT_FOUND.read_text(encoding="utf-8").splitlines()[1:]
    frames = [{"method": "session/update", **json.loads(line)} for line in lines]
    return [f for f in frames if _is_dispatch(f)]


def with_update(frame: dict, **changes: Any) -> dict:
    out = copy.deepcopy(frame)
    update = out["params"]["update"]
    for key, value in changes.items():
        if value is _DROP:
            update.pop(key, None)
        else:
            update[key] = value
    return out


def with_input(frame: dict, **changes: Any) -> dict:
    out = copy.deepcopy(frame)
    out["params"]["update"].setdefault("rawInput", {}).update(changes)
    return out


_DROP = object()
DROP = _DROP


def roster_rows(events: list[AcpEvent]) -> list[dict]:
    return [row for e in events if e.kind == EVENT_SUBAGENT_LIST for row in e.subagents or []]


def write_spec(hooks: dict) -> None:
    from kiro_crew.agent_discovery import clear_list_agents_cache
    from kiro_crew.config.loader import refresh_materialized_agents

    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    spec = {"name": AGENT, "prompt": "p", "tools": ["*"], "hooks": hooks}
    (agents / f"{AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")
    clear_list_agents_cache()
    refresh_materialized_agents()


ALL_HOOKS = {
    "preToolUse": [{"matcher": "*", "command": "pre"}],
    "postToolUse": [{"matcher": "*", "command": "post"}],
}
POST_ONLY = {"postToolUse": [{"matcher": "*", "command": "post"}]}


@dataclass
class Captured:
    """What the hooks of one turn were handed."""

    stdin: list[dict] = field(default_factory=list)
    fires: list[dict] = field(default_factory=list)

    def stdin_of(self, event: str, tool_name: str = "subagent") -> list[dict]:
        return [
            p
            for p in self.stdin
            if p.get("hook_event_name") == event and p.get("tool_name") == tool_name
        ]

    def fires_of(self, event: str) -> list[dict]:
        """The hook store's fires of *event* for a sub-agent dispatch."""
        return [
            f
            for f in self.fires
            if f["event"] == event and str(f["tool_name"]).startswith("Sub-agent")
        ]


async def run_turn(tmp_path, monkeypatch, events: list[AcpEvent], hooks: dict) -> Captured:
    """One real dashboard turn on KAS over *events*, with only the hook process stubbed."""
    spec_hooks._cache.clear()
    cap = Captured()
    monkeypatch.setattr(hooks_mod, "_script_hooks_capability_denied", lambda sk="": None)

    async def run(hook, context="", hook_event=None, **_kw):
        if hook.id.startswith("spec:"):
            cap.stdin.append(json.loads(json.dumps(hook_event, default=str)))
        return ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event)

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)
    original = ScriptHookStore.fire

    async def spy(self, event, context="", **kwargs):
        cap.fires.append(
            {
                "event": event,
                "tool_name": kwargs.get("tool_name"),
                "tool_input": kwargs.get("tool_input"),
                "tool_response": kwargs.get("tool_response"),
                "extra": kwargs.get("extra_hooks_tool_response"),
                "spec_names": list(kwargs.get("extra_hooks_tool_names") or []),
            }
        )
        return await original(self, event, context, **kwargs)

    monkeypatch.setattr(ScriptHookStore, "fire", spy)
    write_spec(hooks)
    state, client = _runner_state(tmp_path, hook_store=ScriptHookStore(tmp_path / "hooks"))
    client.capabilities = capabilities_for(ACP_BACKEND_KAS)
    client.cwd = str(tmp_path)
    client.session_id = "sess_kas_1"
    client.kas_projected_agent = AGENT
    client.kas_auto_approved_capabilities = frozenset()
    client.approve_tool = MagicMock(side_effect=lambda *a, **k: asyncio.sleep(0))
    client.set_mcp_report_changed_hook = MagicMock()
    client.set_mcp_consent_hook = MagicMock()
    client.client.pop_pending_oauth_requests = MagicMock(return_value=[])
    state.sessions.get_or_create.return_value = (client, False, False)
    slot = _slot()
    slot.agent = AGENT

    def answer():
        for fut in list(slot._approval_futures.values()):
            if not fut.done():
                fut.set_result("approved")

    state.push_slots_update.side_effect = answer
    _set_stream(client, [*[_to_llm_event(e) for e in events], _complete()])
    await _drive(state, slot)
    return cap
