"""A KAS session that starts in its own agent gets no ``session/set_mode``, with the Runtime Fabric on.

``session/new`` names the agent and ``session/load`` resumes in the stored one, and the
engine's answer says which agent the session runs. Pinned here, for both requests: no switch to
the agent the answer names; main's switch when it names another or none, and when the agent
brings MCP servers of its own; and, without a switch too, the check that the file the agent
was built from did not change while the session started.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _make_runtime
from test_acp_load_replay_fabric import _no_pooled_stub_read  # noqa: F401

from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_settings_mcp import stamp_settings_mcp
from kiro_crew.acp.kas_start_agent import START_AGENT_ID
from kiro_crew.acp.session_handle import AcpRuntimeError, AcpSessionHandle
from kiro_crew.acp.start_steps_fabric import switch_needed
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    METHOD_SET_MODE,
)
from kiro_crew.agent import DerivedSpecSnapshot
from kiro_crew.agent_files import kas_wire_agent_id

_SID = "sess-switch"
_AGENT = "kirocrew"
#: An agent the engine knows under another id than Kiro Crew does.
_RENAMED = "default"
_OWN = {"own": {"type": "http", "url": "https://own.example/mcp"}}
_STARTS = [METHOD_SESSION_NEW, METHOD_SESSION_LOAD]


class _Engine:
    """Answers a start as the engine does: in the agent *runs* names, else in the one the
    request asks for or the session is stored in. ``None`` names no agent."""

    def __init__(self, runs: str | None) -> None:
        self.runs = runs
        self.sent: list[str] = []

    async def __call__(self, method: str, params: dict[str, Any], timeout=None, **_kw) -> dict:
        if method == METHOD_SET_MODE:
            method = f"{method} {params['modeId']}"
        self.sent.append(method)
        if method not in _STARTS:
            return {}
        kiro = params["_meta"]["kiro"]
        modes: dict[str, Any] = {
            "availableModes": [{"id": entry["id"]} for entry in kiro["customAgents"]]
        }
        if self.runs is not None:
            own = kiro["customAgents"][0]["id"]
            modes["currentModeId"] = self.runs or kiro.get("modeId") or own
        return {"sessionId": _SID, "modes": modes}


async def _start(
    method: str,
    monkeypatch,
    tmp_path,
    *,
    agent: str = _AGENT,
    runs: str | None = "",
    snapshot: Any = None,
    **entry: Any,
) -> tuple[list[str], Any, AsyncMock]:
    """One start by *method*: (what went to the engine, its outcome, the ends of a session).

    *entry* is what the agent's definition carries beside its prompt and tools, *snapshot*
    the state of the file it was built from.
    """
    rt, _reader, _proc = _make_runtime()
    rt._pid = None
    rt._acp_backend = ACP_BACKEND_KAS
    rt._can_load_session = True
    wire, ended = _Engine(runs), AsyncMock()

    async def _agents(agent, **_kw):
        own = {"id": agent, "prompt": "p", "tools": ["fs_read"], **entry}
        return SessionExtras(
            custom_agents=stamp_settings_mcp([own], agent, tmp_path),
            derived_spec_snapshot=snapshot,
        )

    monkeypatch.setattr(rt, "_send_and_await", wire)
    monkeypatch.setattr(rt, "_kas_custom_agents", _agents)
    monkeypatch.setattr(rt, "_wait_managed_mcp", AsyncMock())
    monkeypatch.setattr(rt, "terminate_session", ended)
    try:
        if method == METHOD_SESSION_NEW:
            outcome: Any = await rt.create_session(cwd=str(tmp_path), agent=agent)
        else:
            outcome = await rt.load_session("", _SID, cwd=str(tmp_path), agent=agent)
    except AcpRuntimeError as exc:
        outcome = exc
    return wire.sent, outcome, ended


_SWITCH = f"{METHOD_SET_MODE} {_AGENT}"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", _STARTS)
class TestTheSwitch:
    @pytest.mark.parametrize("agent", [_AGENT, _RENAMED])
    async def test_a_session_already_in_its_agent_gets_none(
        self, monkeypatch, tmp_path, runtime_fabric_on, method, agent
    ):
        sent, outcome, ended = await _start(method, monkeypatch, tmp_path, agent=agent)

        assert sent == [method]
        assert isinstance(outcome, AcpSessionHandle)
        assert outcome.active_agent == agent
        ended.assert_not_awaited()

    @pytest.mark.parametrize("runs", ["vibe", START_AGENT_ID, None])
    async def test_an_answer_that_names_another_agent_or_none_gets_mains(
        self, monkeypatch, tmp_path, runtime_fabric_on, method, runs
    ):
        sent, outcome, _ended = await _start(method, monkeypatch, tmp_path, runs=runs)

        assert sent == [method, _SWITCH]
        assert outcome.active_agent == _AGENT

    @pytest.mark.parametrize("tools", [["fs_read"], ["fs_read", "subagent"]])
    async def test_an_agent_with_servers_of_its_own_gets_mains(
        self, monkeypatch, tmp_path, runtime_fabric_on, method, tools
    ):
        """One that mounts the sub-agent tool starts in itself and is named by the answer."""
        sent, _outcome, _ended = await _start(
            method, monkeypatch, tmp_path, mcpServers=_OWN, tools=tools
        )

        assert sent == [method, _SWITCH]

    async def test_with_the_fabric_off_every_session_gets_one(
        self, monkeypatch, tmp_path, runtime_fabric_off, method
    ):
        sent, outcome, _ended = await _start(method, monkeypatch, tmp_path)

        assert sent == [method, _SWITCH]
        assert outcome.active_agent == _AGENT


@pytest.mark.asyncio
@pytest.mark.parametrize("method", _STARTS)
@pytest.mark.parametrize("runs", ["", "vibe"])
async def test_a_session_whose_agents_file_changed_meanwhile_is_ended(
    monkeypatch, tmp_path, runtime_fabric_on, method, runs
):
    """The file the snapshot describes is not there any more."""
    snapshot = DerivedSpecSnapshot(identity="1:2:3", fingerprint="0" * 64)
    _sent, outcome, ended = await _start(
        method, monkeypatch, tmp_path, runs=runs, snapshot=snapshot
    )

    assert isinstance(outcome, AcpRuntimeError)
    assert "default agent spec became unreadable" in str(outcome)
    assert {call.args for call in ended.await_args_list} == {(_SID,)}


@pytest.mark.parametrize("agents", [None, [], [{"id": "another"}]])
def test_an_agent_this_start_did_not_register_gets_mains(agents):
    """A host that reads its agents from files is sent none, and its answer names them too."""
    assert switch_needed(agents, {"modes": {"currentModeId": _AGENT}}, _AGENT) is True


def test_the_renamed_agent_is_one():
    assert kas_wire_agent_id(_RENAMED) != _RENAMED
