"""kiro-cli's own sub-agent call, as kiro-cli names it on the wire, is a model turn
inside a tool to the liveness oracle.

The oracle narrows a flat MCP-tool reading to the model-silent window
(``established_flat``) only when the call's trusted ``_meta.kiro.toolName`` is in
``_MODEL_WRAPPING_TOOLS``. kiro-cli 3.1.0 stamps its sub-agent tool ``subagent``
(``test/fixtures/acp_frames/kiro/tool-classes-b-live.jsonl``, the frame Crew's
Kiro CLI backend receives), while the list holds only the spec spelling
``use_subagent``. This test feeds that recorded frame through the real session
handle and asks the oracle about the call the handle records.

It counts verdict tags, never time: two oracle ticks on an injected clock over a
fake ``/proc`` tree.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_acp_liveness import FakeProc, _Clock

from conftest import requires_symlinks
from kiro_crew.acp import session_handle as sh
from kiro_crew.acp.liveness import (
    EVIDENCE_ESTABLISHED_FLAT,
    VERDICT_UNKNOWN,
    LivenessOracle,
)
from kiro_crew.acp.types import METHOD_SESSION_UPDATE, JsonRpcMessage
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_FIXTURE = Path(__file__).parent / "fixtures" / "acp_frames" / "kiro" / "tool-classes-b-live.jsonl"


def _recorded_subagent_tool_call() -> dict:
    """The recorded kiro-cli ``tool_call`` frame for its built-in sub-agent tool."""
    for line in _FIXTURE.read_text(encoding="utf-8").splitlines():
        frame = json.loads(line)
        update = (frame.get("params") or {}).get("update") or {}
        if (
            update.get("sessionUpdate") == "tool_call"
            and ((update.get("_meta") or {}).get("kiro") or {}).get("toolName") == "subagent"
        ):
            return frame
    raise AssertionError("the live kiro-cli fixture no longer records a subagent tool_call")


def _handle_after(frame: dict) -> sh.AcpSessionHandle:
    rt = MagicMock()
    rt._last_activity = time.monotonic()
    rt.pid = None
    rt.acp_backend = "kiro"
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    rt.send_request = AsyncMock(return_value=1)
    session_id = frame["params"]["sessionId"]
    handle = sh.AcpSessionHandle(session_id, asyncio.Queue(), rt)
    handle._handle_update(JsonRpcMessage(method=METHOD_SESSION_UPDATE, params=frame["params"]))
    return handle


@requires_symlinks
def test_kiro_cli_subagent_call_with_a_flat_tree_and_a_live_model_socket_is_established_flat(
    tmp_path,
):
    frame = _recorded_subagent_tool_call()
    handle = _handle_after(frame)
    tool = handle._inflight_tool
    assert tool is not None
    # What the handle recorded is what the wire said: the trusted tool name.
    assert tool.tool_name == "subagent"

    # kiro-cli (the runtime pid) holds its established model connection; its tree is
    # flat between the two ticks: the inner model turn is silent.
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(UNALLOCATABLE_PID, cmdline="kiro-cli acp", io_bytes=1000, cpu=50)
    fake.add_socket_fd(UNALLOCATABLE_PID, 7, "31337")
    fake.set_net_tcp(UNALLOCATABLE_PID, ["31337"])
    oracle = LivenessOracle(str(fake.root), now=clock, sample_min_secs=1.0)

    tags = []
    for _tick in range(2):
        verdict, evidence = oracle.check_tool(UNALLOCATABLE_PID, tool)
        tags.append((verdict, evidence.split(":", 1)[0]))
        clock.advance(2.0)

    # Tick 1 is the baseline; tick 2 is a real flat delta with the runtime's own
    # backend socket established: the model-turn-inside-a-tool shape.
    established_flat_readings = sum(1 for _v, tag in tags if tag == EVIDENCE_ESTABLISHED_FLAT)
    assert tags[1][0] == VERDICT_UNKNOWN
    assert established_flat_readings == 1, tags


def _second_tick(tmp_path, tool_name: str, *, runtime_socket: bool) -> str:
    """The evidence of the second tick for the recorded call stamped *tool_name*."""
    frame = copy.deepcopy(_recorded_subagent_tool_call())
    frame["params"]["update"]["_meta"]["kiro"]["toolName"] = tool_name
    tool = _handle_after(frame)._inflight_tool
    assert tool is not None and tool.tool_name == tool_name
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(UNALLOCATABLE_PID, cmdline="kiro-cli acp", io_bytes=1000, cpu=50)
    if runtime_socket:
        fake.add_socket_fd(UNALLOCATABLE_PID, 7, "31337")
        fake.set_net_tcp(UNALLOCATABLE_PID, ["31337"])
    else:
        fake.set_net_tcp(UNALLOCATABLE_PID, [])
    oracle = LivenessOracle(str(fake.root), now=clock, sample_min_secs=1.0)
    oracle.check_tool(UNALLOCATABLE_PID, tool)  # baseline
    clock.advance(2.0)
    verdict, evidence = oracle.check_tool(UNALLOCATABLE_PID, tool)
    assert verdict == VERDICT_UNKNOWN
    return evidence


@requires_symlinks
@pytest.mark.parametrize(
    ("tool_name", "tagged"),
    [
        ("subagent", True),
        ("use_subagent", True),
        # A plain MCP tool and a built-in that runs no model keep the full window.
        ("search_issues", False),
        ("fs_read", False),
    ],
)
def test_only_a_model_wrapping_tool_is_tagged_established_flat(tmp_path, tool_name, tagged):
    evidence = _second_tick(tmp_path, tool_name, runtime_socket=True)
    assert evidence.startswith(EVIDENCE_ESTABLISHED_FLAT) is tagged, evidence
    if not tagged:
        assert "mcp subtree flat" in evidence


@requires_symlinks
def test_the_wire_name_without_the_runtimes_own_socket_is_not_tagged(tmp_path):
    evidence = _second_tick(tmp_path, "subagent", runtime_socket=False)
    assert not evidence.startswith(EVIDENCE_ESTABLISHED_FLAT), evidence
    assert "mcp subtree flat" in evidence
