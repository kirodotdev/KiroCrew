"""A run that was stopped reads as stopped through the sub-agent read tools.

The gateway's status and list routes send ``stopped: true`` and ``outcome: "stopped"``
for a stopped run, and leave ``error`` empty on purpose (a stop is neutral). The tools
an agent reads that run with (``spawn_status``, ``spawn_list`` and ``spawn_sub_agents``)
must not show its partial output as a finished result. ``spawn_sub_agents`` marks the
child collected, so the completion event that says "Stopped ... before completing" is
not injected after it: its own record is the only place the parent can learn it.
Driven through the real ``api_spawn_status`` and ``api_spawn_list`` routes over a real
``SubagentManager`` and the real tool handlers.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

from handlers_messaging_coverage_helpers import _Req, _state
from subagent_continuable_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _close_subagent_managers,
    _manager,
)

import kiro_crew.dashboard.handlers.messaging as mod
from kiro_crew import mcp_core
from kiro_crew.mcp_core import _call_tool_inner
from kiro_crew.mcp_shared import DeferredTool, drive_deferred
from kiro_crew.mcp_tools.spawn import _SubAgentsStep, spawn_sub_agents
from kiro_crew.mcp_tools.spawn_parts.listing import STOPPED_RUN_NOTE
from kiro_crew.subagent import SubagentInfo

PARTIAL = "Looked at 3 of 40 modules so far: a.py, b.py, c.py"
FINISHED = "Audited all 40 modules: no findings."
PARENT = "dashboard:chat-1"


def _manager_with(*, stopped: bool, error: str = ""):
    mgr = _manager()
    info = SubagentInfo(id="abc123", task="audit the repo", parent_session_key=PARENT)
    info.done = True
    info.error = error
    if stopped:
        info.user_stopped = True
        info.result = PARTIAL
        info._stop_origin = "stopped by user"
    else:
        info.result = FINISHED
    mgr._agents["abc123"] = info
    mgr.get = lambda agent_id: mgr._agents.get(agent_id)
    return mgr


def _route(handler, mgr, **request_kw):
    response = asyncio.run(handler(_Req(_state(subagents=mgr), None, **request_kw)))
    return json.loads(response.body)


def _gateway(mgr):
    def get(path, *_a, **_k):
        base = path.split("?", 1)[0]
        if base.startswith("/api/spawn/"):
            return _route(
                mod.api_spawn_status, mgr, match_info={"agent_id": base.rsplit("/", 1)[-1]}
            )
        return _route(mod.api_spawn_list, mgr)

    return get


def _read(tool, args, mgr):
    with (
        patch.object(mcp_core, "_get", side_effect=_gateway(mgr)),
        patch.object(mcp_core, "_post", return_value={"status": "ok"}),
        patch.object(mcp_core, "_resolve_session_key", return_value=PARENT),
        patch.object(mcp_core, "_resolve_session_key_strict", return_value=PARENT),
        patch.object(mcp_core, "sel", MagicMock()),
    ):
        reply = _call_tool_inner(tool, args)
        return drive_deferred(reply) if isinstance(reply, DeferredTool) else reply


def _wave_record(mgr, monkeypatch) -> dict:
    monkeypatch.setattr(mcp_core, "sel", MagicMock())
    monkeypatch.setattr(mcp_core, "_post", lambda path, *a, **k: {"id": "abc123"})
    monkeypatch.setattr(mcp_core, "_get", _gateway(mgr))
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: PARENT)
    step = spawn_sub_agents("spawn_sub_agents", {"agents": [{"prompt": "audit the repo"}]})
    assert isinstance(step, _SubAgentsStep)
    reply = drive_deferred(step, clock=mcp_core.time)
    return json.loads(reply.split("\n\n")[0])


def test_the_route_says_the_run_was_stopped():
    """The fresh read the tools contradict on main."""
    data = _route(
        mod.api_spawn_status, _manager_with(stopped=True), match_info={"agent_id": "abc123"}
    )
    assert data["stopped"] is True and data["outcome"] == "stopped" and data["error"] == ""


def test_spawn_status_says_the_run_was_stopped():
    reply = _read("spawn_status", {"agent_id": "abc123"}, _manager_with(stopped=True))
    assert PARTIAL in reply
    assert reply.startswith(f"[STOPPED · {STOPPED_RUN_NOTE}]\n")


def test_spawn_list_says_the_run_was_stopped():
    reply = _read("spawn_list", {}, _manager_with(stopped=True))
    assert "abc123" in reply
    assert "[stopped]" in reply
    assert "[done]" not in reply


def test_spawn_sub_agents_does_not_call_a_stopped_child_completed(monkeypatch):
    record = _wave_record(_manager_with(stopped=True), monkeypatch)
    assert record["status"] == "stopped"
    assert record["note"] == STOPPED_RUN_NOTE
    assert record["text"] == PARTIAL


def test_an_error_wins_over_a_stop(monkeypatch):
    """A stopped run that also ended with an error keeps today's error answers."""
    status = _read(
        "spawn_status", {"agent_id": "abc123"}, _manager_with(stopped=True, error="timed out")
    )
    assert status.startswith("[ENDED WITH ERROR · timed out]") and "[STOPPED" not in status
    assert PARTIAL in status
    listing = _read("spawn_list", {}, _manager_with(stopped=True, error="timed out"))
    assert "abc123  [done]" in listing and "[stopped]" not in listing
    record = _wave_record(_manager_with(stopped=True, error="timed out"), monkeypatch)
    assert record["status"] == "error" and record["error"] == "timed out"
    assert "note" not in record


def test_a_finished_run_still_reads_as_finished(monkeypatch):
    """Control: a run that was not stopped keeps today's answers on all three tools."""
    status = _read("spawn_status", {"agent_id": "abc123"}, _manager_with(stopped=False))
    assert FINISHED in status and "stopped" not in status.lower()
    listing = _read("spawn_list", {}, _manager_with(stopped=False))
    assert "abc123  [done]" in listing
    record = _wave_record(_manager_with(stopped=False), monkeypatch)
    assert record["status"] == "completed" and record["text"] == FINISHED
