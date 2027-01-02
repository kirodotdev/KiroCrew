"""A changed MCP set costs an open chat one close and one load, with the Runtime Fabric on.

The session is still open, so for a turn a person waits on it is switched to the start
agent before its close: the load resumes there and queues Kiro Crew's own servers ahead
of the agent's. A stored session gets there with a load and a close more
(``test_kas_reopen_parking``), and so does one that could not be switched. The runtime is
real; the wire answers as the engine does.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any
from unittest.mock import AsyncMock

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
from kiro_crew.acp import mcp_reattempt
from kiro_crew.acp.kas_start_agent import START_AGENT_ID
from kiro_crew.acp.session_handle import AcpRuntimeError
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD, METHOD_SET_MODE
from kiro_crew.dashboard import registry_loopback_site
from kiro_crew.start_priority import StartPriority

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

FOREGROUND, BACKGROUND = StartPriority.FOREGROUND, StartPriority.BACKGROUND
_KEY = "dashboard:one-reload"
_REMOTE = {"url": "https://mcp.example.com/mcp"}
_RELOAD = [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD, _AGENT]
#: What a park sends ahead of the load it is for.
_PARK = [METHOD_SESSION_LOAD, START_AGENT_ID, METHOD_SESSION_CLOSE]


class _Chat:
    """A chat on a real KAS runtime whose agent declares the MCP servers *names*."""

    def __init__(self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
        self.cwd = str(tmp_path)
        self.servers: dict[str, Any] = {name: dict(_REMOTE) for name in names}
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

    async def change(self, *names: str, priority: StartPriority = FOREGROUND) -> None:
        """The agent's servers become *names*, and the chat's next turn comes at *priority*."""
        for seen in (self.wire.sent, self.wire.resumed_in, self.waits):
            seen.clear()
        self.servers.clear()
        self.servers.update({name: dict(_REMOTE) for name in names})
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


@pytest.mark.parametrize(
    ("priority", "switch"),
    [(FOREGROUND, [START_AGENT_ID]), (BACKGROUND, [])],
    ids=["a person", "nobody"],
)
@pytest.mark.asyncio
async def test_a_changed_set_costs_one_close_and_one_load(tmp_path, monkeypatch, priority, switch):
    chat = await _Chat(tmp_path, monkeypatch, "first").open()
    await chat.change("first", "added", priority=priority)
    assert chat.steps() == [*switch, *_RELOAD]
    # Resumed in the start agent, the agent's own servers queue behind Kiro Crew's.
    assert chat.wire.resumed_in == (switch or [_AGENT])
    assert set(_own_servers(chat.wire.sent[-2][1])) == {"first", "added"}
    # Its reports count, and the turn's own waits are the load's.
    assert [(w["start_priority"], w["stale_report_frames"]) for w in chat.waits] == [(priority, 0)]
    assert chat.provider._handle.active_agent == chat.wire.stored == _AGENT


@pytest.mark.asyncio
async def test_a_load_sent_again_while_the_close_runs_is_not_parked_either(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.providers.acp_runtime_start._RESUME_BACKOFF_BASE_S", 0.0)
    chat = await _Chat(tmp_path, monkeypatch, "first").open()
    chat.wire.fail[METHOD_SESSION_LOAD] = AcpRuntimeError("A close is in progress for session")
    await chat.change("first", "added")
    assert chat.steps() == [
        START_AGENT_ID,
        METHOD_SESSION_CLOSE,
        *[METHOD_SESSION_LOAD] * 2,
        _AGENT,
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="the refusal stands on Windows")
@pytest.mark.asyncio
async def test_a_load_sent_again_over_loopback_parks(tmp_path, monkeypatch):
    """The organization's sandbox rule refused Kiro Crew's own servers once the first load had
    switched the session back to its agent: the second resumes in the start agent too."""
    monkeypatch.setattr(registry_loopback_site, "web_port", AsyncMock(return_value=40123))
    chat = await _Chat(tmp_path, monkeypatch, "first").open()
    wait, refused = chat.runtime._wait_managed_mcp, []

    async def wait_once_refused(handle: Any, *args: Any, **kwargs: Any) -> Any:
        if not refused:
            refused.append(handle.session_id)
            await chat.runtime.evict_session(handle.session_id)  # as the wait's own exit does
            raise mcp_reattempt.SandboxRuleRefusal("refused")
        return await wait(handle, *args, **kwargs)

    monkeypatch.setattr(chat.runtime, "_wait_managed_mcp", wait_once_refused)
    await chat.change("first", "added")
    assert refused == [_SID]
    assert chat.wire.resumed_in == [START_AGENT_ID, _AGENT, START_AGENT_ID]


@pytest.mark.asyncio
async def test_a_chat_whose_front_grant_was_lost_is_switched_too(tmp_path, monkeypatch):
    """Its load is compared as equal to no set, and still registers the start agent."""
    monkeypatch.setattr("kiro_crew.acp.mcp_projection_fabric.grant_lost", lambda token: True)
    chat = await _Chat(tmp_path, monkeypatch, "first").open()
    chat.provider._handle.mcp_projection_fingerprint.front = "http://127.0.0.1"
    await chat.change("first")
    assert chat.steps() == [START_AGENT_ID, *_RELOAD]


@pytest.mark.asyncio
async def test_a_session_whose_engine_was_sent_no_start_agent_parks(tmp_path, monkeypatch):
    """An agent with no server of its own registers none, and the engine answers a switch
    to an agent it does not know with success and runs its own."""
    chat = await _Chat(tmp_path, monkeypatch).open()
    await chat.change("added")
    assert chat.steps() == [METHOD_SESSION_CLOSE, *_PARK, METHOD_SESSION_LOAD, _AGENT]
    assert chat.wire.resumed_in == [_AGENT, START_AGENT_ID]


@pytest.mark.asyncio
async def test_a_load_that_registers_no_start_agent_is_not_resumed_in_it(tmp_path, monkeypatch):
    """The agent's last server is gone: the engine would resume the session in its own mode.
    It resumes it in the agent, and is asked for no second switch to it."""
    chat = await _Chat(tmp_path, monkeypatch, "first").open()
    await chat.change()
    assert chat.steps() == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert chat.wire.resumed_in == [_AGENT]


@pytest.mark.asyncio
async def test_a_session_the_switch_failed_on_parks(tmp_path, monkeypatch):
    chat = await _Chat(tmp_path, monkeypatch, "first").open()
    chat.wire.fail[METHOD_SET_MODE] = AcpRuntimeError("busy")
    await chat.change("first", "added")
    assert chat.steps() == [
        START_AGENT_ID,
        METHOD_SESSION_CLOSE,
        *_PARK,
        METHOD_SESSION_LOAD,
        _AGENT,
    ]
    assert chat.wire.resumed_in == [_AGENT, START_AGENT_ID]


@pytest.mark.asyncio
async def test_a_turn_stopped_during_the_switch_leaves_no_session_in_the_start_agent(
    tmp_path, monkeypatch
):
    """A turn the engine starts itself would run there, with no tool: the close still follows."""
    chat = await _Chat(tmp_path, monkeypatch, "first").open()
    chat.wire.fail[METHOD_SET_MODE] = asyncio.CancelledError()  # type: ignore[assignment]
    with pytest.raises(asyncio.CancelledError):
        await chat.change("first", "added")
    assert chat.steps() == [START_AGENT_ID, METHOD_SESSION_CLOSE]
    await chat.change("first", "added")
    assert chat.steps() == [METHOD_SESSION_CLOSE, *_PARK, METHOD_SESSION_LOAD, _AGENT]
    assert chat.provider._handle.active_agent == chat.wire.stored == _AGENT


@pytest.mark.asyncio
async def test_a_reopen_a_person_waits_on_still_parks(tmp_path, monkeypatch):
    chat = await _Chat(tmp_path, monkeypatch, "first").open(FOREGROUND)
    assert chat.steps() == [*_PARK, METHOD_SESSION_LOAD, _AGENT]


@pytest.mark.asyncio
async def test_a_session_with_no_recorded_set_parks_as_a_reopen_does(tmp_path, monkeypatch):
    """Nothing to compare: it is closed before its load is composed, as a turn cut off in
    an earlier reload leaves it."""
    chat = await _Chat(tmp_path, monkeypatch, "first").open()
    chat.provider._handle.mcp_projection_fingerprint = ""
    await chat.change("first", "added")
    assert chat.steps() == [METHOD_SESSION_CLOSE, *_PARK, METHOD_SESSION_LOAD, _AGENT]
