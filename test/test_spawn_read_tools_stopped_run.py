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
from kiro_crew.subagent import SubagentInfo
from kiro_crew.subagent_ending import STOPPED_AS_IT_FINISHED, STOPPED_BEFORE_COMPLETING

PERSON_SAID_NO = (
    "The person rejected the start of this sub-agent. It did not run. Do not start it, "
    "or another sub-agent for the same work, again unless the person asks for it."
)
PARTIAL = "Looked at 3 of 40 modules so far: a.py, b.py, c.py"
FINISHED = "Audited all 40 modules: no findings."
PARENT = "dashboard:chat-1"
STOPPED_RUN_NOTE = f"Stopped {STOPPED_BEFORE_COMPLETING}"
STOPPED_ANSWER_NOTE = f"Stopped {STOPPED_AS_IT_FINISHED}"


def _manager_with(*, stopped: bool, error: str = "", answer_finished: bool = False):
    mgr = _manager()
    info = SubagentInfo(id="abc123", task="audit the repo", parent_session_key=PARENT)
    info.done = True
    info.error = error
    if stopped:
        info.user_stopped = True
        info.result = FINISHED if answer_finished else PARTIAL
        info._answer_finished = answer_finished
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
    assert data["answer_finished"] is False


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


def test_a_stop_that_landed_as_the_answer_finished_says_so(monkeypatch):
    """The completion event's "as it finished its answer": the answer is whole."""
    mgr = _manager_with(stopped=True, answer_finished=True)
    data = _route(mod.api_spawn_status, mgr, match_info={"agent_id": "abc123"})
    assert data["answer_finished"] is True
    (entry,) = _route(mod.api_spawn_list, mgr)["agents"]
    assert entry["answer_finished"] is True
    assert "abc123  [stopped as it finished its answer]" in _read("spawn_list", {}, mgr)
    status = _read("spawn_status", {"agent_id": "abc123"}, mgr)
    assert status.startswith(f"[STOPPED · {STOPPED_ANSWER_NOTE}]\n") and FINISHED in status
    assert STOPPED_RUN_NOTE not in status
    record = _wave_record(_manager_with(stopped=True, answer_finished=True), monkeypatch)
    assert record["status"] == "stopped" and record["note"] == STOPPED_ANSWER_NOTE
    assert record["text"] == FINISHED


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


def test_a_rejected_start_is_told_as_the_persons_no_on_every_read(monkeypatch):
    """``spawn_status``, ``spawn_list`` and ``spawn_sub_agents`` say who said no and what follows."""
    from kiro_crew.subagent_ending import mark_start_rejected

    def rejected():
        mgr = _manager_with(stopped=False)
        info = mgr._agents["abc123"]
        info.result = ""
        mark_start_rejected(info)
        return mgr

    data = _route(mod.api_spawn_status, rejected(), match_info={"agent_id": "abc123"})
    assert (data["outcome"], data["start_rejected"], data["error"]) == ("stopped", True, "")
    status = _read("spawn_status", {"agent_id": "abc123"}, rejected())
    assert status.startswith(f"[STOPPED · {PERSON_SAID_NO}]\n")
    listed = _read("spawn_list", {}, rejected())
    assert "abc123  [stopped: the person rejected its start]" in listed
    assert PERSON_SAID_NO in listed
    record = _wave_record(rejected(), monkeypatch)
    assert (record["status"], record["note"]) == ("stopped", PERSON_SAID_NO)
    row = mcp_core.sel().log_tool_invocation.call_args.kwargs
    assert (row["outcome"], row["metadata"]["completed"], row["metadata"]["stopped"]) == (
        "partial",
        0,
        1,
    )


def test_a_plain_stop_carries_no_start_rejected_field():
    data = _route(
        mod.api_spawn_status, _manager_with(stopped=True), match_info={"agent_id": "abc123"}
    )
    assert "start_rejected" not in data


def test_the_cli_list_says_the_start_was_rejected():
    from kiro_crew.cli_commands_gateway_api import _spawn_done_status

    row = {"outcome": "stopped", "error": "", "start_rejected": True}
    assert _spawn_done_status(row) == ("⏹", "  (start rejected)")
