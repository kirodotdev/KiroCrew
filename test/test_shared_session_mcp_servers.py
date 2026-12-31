"""The MCP servers a shared session's permission requests are read against.

On the shared runtime the session handle builds the request, and the harness's own state
of that session says which servers it was sent (``HarnessAdapter.placed_mcp_servers``).
Each turn below is a live capture (``test/fixtures/acp_frames``), read by a session that
``AcpRuntime.create_session`` started.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from claude_settings_tier_helpers import empty_claude_settings_tiers

from kiro_crew.acp import harness as harness_mod
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_DEEPSEEK, ACP_BACKEND_GOOSE
from kiro_crew.connections import crew_oauth_proxy
from kiro_crew.testing.ids import UNALLOCATABLE_PID

FRAMES = Path(__file__).parent / "fixtures" / "acp_frames"
KEY = "dashboard:chat-1"
#: A turn that calls one MCP tool, for each harness: the capture, its server and its tool.
TURNS = {
    ACP_BACKEND_CLAUDE: ("claude/mcp-stdio-mount-live.jsonl", "crew-probe", "crew_probe_echo"),
    ACP_BACKEND_DEEPSEEK: ("deepseek/crew-oauth-bridge-args-live.jsonl", "probe", "lookup"),
    ACP_BACKEND_GOOSE: ("goose/crew-oauth-bridge-args-live.jsonl", "probe", "lookup"),
}
PER_SESSION = sorted(b for b in harness_mod._HARNESSES if harness_for(b).per_session_state)


@pytest.fixture(autouse=True)
def _claude_is_installed(tmp_path, _floor_monkeypatch):
    async def argv() -> list[str]:
        return ["/opt/bin/claude-agent-acp"]

    empty_claude_settings_tiers(tmp_path, _floor_monkeypatch)
    _floor_monkeypatch.setattr(claude_mod, "_resolve_claude_argv", argv)
    _floor_monkeypatch.setattr(
        claude_mod, "_claude_adapter_installed_version", lambda _argv: "0.94.0"
    )


@pytest.fixture(autouse=True)
def _no_bridges():
    crew_oauth_proxy._bridges.clear()
    crew_oauth_proxy._approvals.clear()
    yield
    crew_oauth_proxy._bridges.clear()
    crew_oauth_proxy._approvals.clear()


def _server(name: str) -> dict[str, Any]:
    return {"name": name, "command": sys.executable, "args": [], "env": []}


class _Shared:
    """One session of *backend* on a shared process whose answers are a capture's."""

    def __init__(self, backend: str, folder: Path) -> None:
        path, self.server, self.tool = TURNS[backend]
        lines = (FRAMES / path).read_text(encoding="utf-8").splitlines()[1:]
        frames = [json.loads(line) for line in lines if line.strip()]
        start = next(i for i, f in enumerate(frames) if "sessionId" in (f.get("result") or {}))
        self.opened, self.turn = frames[start]["result"], frames[start + 1 :]
        self.args = next(
            u["rawInput"] for u in self._updates("tool_call") if self.tool in json.dumps(u)
        )
        self.folder = folder
        rt = AcpRuntime(work_dir=str(folder), acp_backend=backend, expect_mcp_reports=False)
        # A pid above every pid_max, so no cleanup path can signal a real process.
        rt._process = MagicMock(stdout=None, returncode=None, pid=UNALLOCATABLE_PID)
        rt._pid, rt._initialized, rt._agent_version = UNALLOCATABLE_PID, True, "1.63.0"
        rt._send_and_await = AsyncMock(  # type: ignore[method-assign]
            side_effect=lambda method, *_a, **_kw: self.opened if method == "session/new" else {}
        )
        rt.send_response = self._answer  # type: ignore[method-assign]
        self.rt = rt

    async def _answer(self, _request_id: Any, _result: Any, before_write: Any = None) -> None:
        if before_write is not None:
            before_write()

    def _updates(self, kind: str) -> list[dict[str, Any]]:
        updates = [(f.get("params") or {}).get("update") or {} for f in self.turn]
        return [u for u in updates if u.get("sessionUpdate") == kind]

    async def start(self, *servers: str) -> Any:
        return await self.rt.create_session(
            cwd=str(self.folder),
            agent="kirocrew",
            session_key=KEY,
            mcp_servers=[_server(name) for name in servers],
        )

    async def run(self, *servers: str) -> tuple[AcpEvent, bool, AcpEvent]:
        """The turn's permission request, which Crew approves, whether a Connection's proxy
        would then forward the call, and the event the turn ends with."""
        handle = await self.start(*servers)
        for frame in self.turn:
            self.rt._session_queues[handle.session_id].put_nowait(JsonRpcMessage.from_dict(frame))
        answer = next(f["id"] for f in self.turn if "stopReason" in (f.get("result") or {}))
        asked, last, forwarded = [], None, False
        async for last in handle._dispatch_events(answer, 5.0):
            if last.kind == EVENT_PERMISSION_REQUEST:
                asked.append(last)
                assert await handle.approve_tool(last.request_id)
                forwarded = crew_oauth_proxy.consume_approval(
                    KEY, self.server, self.tool, self.args
                )
        [event] = asked
        assert last is not None
        return event, forwarded, last


def test_every_harness_with_session_state_is_driven_here():
    assert set(PER_SESSION) == set(TURNS)


@pytest.mark.parametrize("backend", PER_SESSION)
def test_every_harness_with_session_state_names_the_servers_it_was_sent(tmp_path, backend):
    """In the array's order, for this session alone, and none where there is no session."""
    shared = _Shared(backend, tmp_path)
    handle = asyncio.run(shared.start("zeta", "alpha", "kirocrew-core"))
    states = shared.rt._session_harness_states
    named = shared.rt._harness.placed_mcp_servers(states[handle.session_id])
    assert named == ("zeta", "alpha", "kirocrew-core")
    assert shared.rt._harness.placed_mcp_servers(None) == ()


@pytest.mark.parametrize("backend", PER_SESSION)
def test_a_shared_chat_calls_an_mcp_tool_and_finishes(tmp_path, backend):
    shared = _Shared(backend, tmp_path)
    event, _forwarded, last = asyncio.run(shared.run("other", shared.server))
    assert last.kind == EVENT_COMPLETE
    if backend == ACP_BACKEND_DEEPSEEK:
        # dsh names a call by its title alone, which is no trusted identity.
        assert (event.mcp_server_name, event.tool_name) == ("", "")
    else:
        assert (event.mcp_server_name, event.tool_name) == (shared.server, shared.tool)
        assert event.mcp_identity_trusted


@pytest.mark.parametrize("backend", PER_SESSION)
def test_a_connections_tool_works_in_a_shared_chat(tmp_path, backend):
    """The gateway's proxy forwards the call only against the approval recorded here."""
    shared = _Shared(backend, tmp_path)
    assert crew_oauth_proxy.register_bridge(
        version="v1",
        token="tok",
        session_key=KEY,
        server=shared.server,
        slug="github",
        mcp_url="https://api.githubcopilot.com/mcp/",
    )
    event, forwarded, last = asyncio.run(shared.run("other", shared.server))
    assert last.kind == EVENT_COMPLETE
    assert crew_oauth_proxy.connection_identity(event) == (shared.server, shared.tool)
    assert forwarded


def test_a_host_with_no_session_state_is_not_asked():
    from kiro_crew.acp.session_handle_permissions import _placed_and_bridged

    for backend in sorted(set(harness_mod._HARNESSES) - set(PER_SESSION)):
        handle = MagicMock(_session_key=KEY)
        handle._runtime = MagicMock(acp_backend=backend, _harness=harness_for(backend))
        assert _placed_and_bridged(handle) == ((), ())
        assert handle._runtime._session_harness_states.mock_calls == []
