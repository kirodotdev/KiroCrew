"""A changed MCP set costs an open chat one close and one load, with the Runtime Fabric on.

The load that sends a set again carries its turn's own start priority. A re-open with a
person's priority parks the stored session first, which takes a load and a close more
(``test_kas_reopen_parking``); this load is not parked. The runtime is real; the wire
answers as the engine does.
"""

from __future__ import annotations

from typing import Any

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from test_kas_reopen_parking import (  # noqa: F401 -- a fixture registers by import
    _AGENT,
    _SID,
    _no_pooled_stub_read,
    _own_servers,
    _resumable,
    _runtime,
    _Wire,
)

from kiro_crew import cpu_lane
from kiro_crew.acp.kas_start_agent import START_AGENT_ID
from kiro_crew.acp.session_handle import AcpRuntimeError
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD, METHOD_SET_MODE
from kiro_crew.start_priority import StartPriority

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

FOREGROUND, BACKGROUND = StartPriority.FOREGROUND, StartPriority.BACKGROUND
_KEY = "dashboard:one-reload"
_REMOTE = {"url": "https://mcp.example.com/mcp"}
#: What a park sends ahead of the load it is for.
_PARK = [METHOD_SESSION_LOAD, START_AGENT_ID, METHOD_SESSION_CLOSE]


class _Chat:
    """A chat on a real KAS runtime whose agent declares one MCP server."""

    def __init__(self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.cwd = str(tmp_path)
        self.servers: dict[str, Any] = {"first": dict(_REMOTE)}
        self.wire = _Wire()
        self.runtime = _runtime(tmp_path)
        self.waits = _resumable(self.runtime, monkeypatch, self.wire, servers=self.servers)
        self.provider: Any = None

    async def open(self, priority: StartPriority = BACKGROUND) -> "_Chat":
        handle = await self.runtime.load_session(
            "", _SID, cwd=self.cwd, agent=_AGENT, session_key=_KEY, start_priority=priority
        )
        self.provider = AcpSessionProvider(handle, self.runtime, session_key=_KEY)
        self.provider.reclaim = lambda: None
        return self

    async def change(self, priority: StartPriority = FOREGROUND) -> None:
        """A server is added to the agent, and the chat's next turn comes at *priority*."""
        for seen in (self.wire.sent, self.wire.resumed_in, self.waits):
            seen.clear()
        self.servers["added"] = dict(_REMOTE)
        self.provider.mark_mcp_config_changed()
        previous = cpu_lane.PRIORITY.get()
        cpu_lane.PRIORITY.set(priority)
        try:
            await self.provider.apply_pending_mcp_reinjection()
        finally:
            cpu_lane.PRIORITY.set(previous)

    def steps(self) -> list[str]:
        """What the engine was sent, a switch by the mode it names."""
        return [
            params["modeId"] if method == METHOD_SET_MODE else method
            for method, params in self.wire.sent
        ]


@pytest.mark.parametrize("priority", [FOREGROUND, BACKGROUND], ids=["a person", "nobody"])
@pytest.mark.asyncio
async def test_a_changed_set_costs_one_close_and_one_load(tmp_path, monkeypatch, priority):
    chat = await _Chat(tmp_path, monkeypatch).open()
    await chat.change(priority)
    assert chat.steps() == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD, _AGENT]
    assert set(_own_servers(chat.wire.sent[1][1])) == {"first", "added"}
    # Resumed in its own agent, whose reports count, and with the turn's own waits.
    assert chat.wire.resumed_in == [_AGENT]
    assert [(w["start_priority"], w["stale_report_frames"]) for w in chat.waits] == [(priority, 0)]
    assert chat.provider._handle.active_agent == chat.wire.stored == _AGENT


@pytest.mark.asyncio
async def test_a_load_sent_again_while_the_close_runs_is_not_parked_either(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.providers.acp_runtime_start._RESUME_BACKOFF_BASE_S", 0.0)
    chat = await _Chat(tmp_path, monkeypatch).open()
    chat.wire.fail[METHOD_SESSION_LOAD] = AcpRuntimeError("A close is in progress for session")
    await chat.change()
    assert chat.steps() == [METHOD_SESSION_CLOSE, *[METHOD_SESSION_LOAD] * 2, _AGENT]


@pytest.mark.asyncio
async def test_a_reopen_a_person_waits_on_still_parks(tmp_path, monkeypatch):
    chat = await _Chat(tmp_path, monkeypatch).open(FOREGROUND)
    assert chat.steps() == [*_PARK, METHOD_SESSION_LOAD, _AGENT]


@pytest.mark.asyncio
async def test_a_session_with_no_recorded_set_parks_as_a_reopen_does(tmp_path, monkeypatch):
    """Nothing to compare: it is closed before its load is composed, as a turn cut off in
    an earlier reload leaves it."""
    chat = await _Chat(tmp_path, monkeypatch).open()
    chat.provider._handle.mcp_projection_fingerprint = ""
    await chat.change()
    assert chat.steps() == [METHOD_SESSION_CLOSE, *_PARK, METHOD_SESSION_LOAD, _AGENT]
