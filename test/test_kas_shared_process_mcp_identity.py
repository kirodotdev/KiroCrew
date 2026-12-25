"""Two sessions on one KAS process declare a same-named MCP server as their own.

KAS (from 0.66.117) keeps one MCP instance per declaration (name, config,
workspace), so a call reaches the session's own child only while the two
sessions' declarations differ wherever the server holds the caller's identity
or state. Before that engine one pool keyed by NAME let the newest session's
child answer every co-tenant (kirodotdev/KiroCrew#17545). These tests pin
Crew's half on the wire: both ``session/new`` requests on ONE runtime, each
carrying its own identity for Crew's managed server and nothing of the other
session's; each user stdio server is the session's own copy too.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _make_runtime, _next, _start_reader, _stop_reader

from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.kas_mcp_session_scope import SESSION_SCOPE_ENV
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_NEW
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

STATEFUL = {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-sequential-thinking"]}
STATELESS = {"command": "uvx", "args": ["mcp-server-time"]}
KEYS = ("dashboard:chat-a", "dashboard:chat-b")


def _extras_for(session_key: str) -> SessionExtras:
    spec = {
        "mcpServers": {
            "kirocrew-core": {"command": "kc", "args": ["mcp"]},
            "thinking": dict(STATEFUL),
            "time": dict(STATELESS),
        },
        "tools": ["@kirocrew-core", "@thinking", "@time"],
    }
    agent = to_client_custom_agent("worker", spec, "p", session_key=session_key)
    return SessionExtras(custom_agents=[agent])


def _env(entry: dict) -> dict:
    raw = entry.get("env")
    if isinstance(raw, list):
        return {pair["name"]: pair["value"] for pair in raw}
    return dict(raw or {})


def _declarations(request: dict) -> dict[str, dict]:
    """Every MCP declaration a ``session/new`` makes, by server name."""
    out = {e["name"]: e for e in request["params"].get("mcpServers", [])}
    for agent in request["params"]["_meta"]["kiro"]["customAgents"]:
        for name, entry in (agent.get("mcpServers") or {}).items():
            out.setdefault(name, entry)
    return out


async def _session_new(rt, sent: asyncio.Queue, tmp_path, session_key: str) -> dict:
    start = asyncio.create_task(
        rt.create_session(cwd=tmp_path, agent="worker", session_key=session_key)
    )
    try:
        request = await _next(sent, what=f"session/new for {session_key}")
        while request.get("method") != METHOD_SESSION_NEW:
            request = await _next(sent, what=f"session/new for {session_key}")
        return request
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)


@pytest.mark.asyncio
async def test_two_sessions_on_one_process_declare_a_same_named_server_as_their_own(
    monkeypatch, tmp_path
):
    import json

    import kiro_crew.acp.runtime as rt_mod

    rt, _reader, proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._work_dir = tmp_path
    monkeypatch.setattr(rt, "_session_start_budget", AsyncMock(return_value=30.0))
    monkeypatch.setattr(rt_mod, "publish_session_token", lambda *_a, **_k: None)

    async def _custom_agents(_agent, **kwargs):
        return _extras_for(kwargs["session_key"])

    monkeypatch.setattr(rt, "_kas_custom_agents", _custom_agents)
    sent: asyncio.Queue = asyncio.Queue()
    proc.stdin.write.side_effect = lambda raw: sent.put_nowait(json.loads(raw))
    reader_task = await _start_reader(rt)
    try:
        a = _declarations(await _session_new(rt, sent, tmp_path, KEYS[0]))
        b = _declarations(await _session_new(rt, sent, tmp_path, KEYS[1]))
    finally:
        await _stop_reader(reader_task)

    core_a, core_b = _env(a["kirocrew-core"]), _env(b["kirocrew-core"])
    assert core_a["KIROCREW_SESSION_KEY"] == KEYS[0]
    assert core_b["KIROCREW_SESSION_KEY"] == KEYS[1]
    token_a, token_b = core_a.get(STUB_SESSION_TOKEN_ENV), core_b.get(STUB_SESSION_TOKEN_ENV)
    assert token_a and token_b and token_a != token_b
    assert a["kirocrew-core"] != b["kirocrew-core"], "one instance would serve both"

    # Every user stdio server is one copy per session: sharing one across chats
    # is the gateway's, never the engine's dedupe.
    assert _env(a["thinking"])[SESSION_SCOPE_ENV] != _env(b["thinking"])[SESSION_SCOPE_ENV]
    assert _env(a["time"])[SESSION_SCOPE_ENV] != _env(b["time"])[SESSION_SCOPE_ENV]

    # Nothing of A's identity rides B's request, and the reverse.
    blob_a, blob_b = json.dumps(a), json.dumps(b)
    assert token_a not in blob_b and token_b not in blob_a
    assert KEYS[0] not in blob_b and KEYS[1] not in blob_a
