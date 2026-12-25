"""Where a worker's MCP selection meets the gateway's way of carrying a server.

The selection (``worker_mcp_selection``) decides WHICH servers a session has; the
front (``mcp_gateway.http_session``) decides only HOW each one that remains is
carried. For a server gatewayd keeps one copy of per chat:

1. a dispatched worker with no list has no entry for it, and no copy is asked for;
2. a worker that names it gets the carried (``http``) entry, asked for per chat;
3. a grant to the worker of (1) gives it that same entry at its next load.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from kiro_crew import worker_mcp_selection as sel
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.runtime_session_setup import _drop_withdrawn_stubs
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.mcp_gateway import http_session
from kiro_crew.mcp_gateway import session_servers as session_servers_mod

_KEY = "dashboard:w"
_SOCK = "/gatewayd.sock"
_PORT = 4321
#: The server gatewayd does not share: it is served on the front one copy per chat.
_PER_CHAT = "puppeteer"


@pytest.fixture
def home(monkeypatch, tmp_path):
    """A worker spec with two user servers, and gatewayd's answer for one of them."""
    import kiro_crew.agent as agent_mod
    import kiro_crew.config.paths as paths_mod

    agents = tmp_path / "home" / "agents"
    agents.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    spec = {
        "name": "narrowed",
        "description": "a worker",
        "prompt": "You work.",
        "tools": ["fs_read", "@slack", f"@{_PER_CHAT}"],
        "allowedTools": ["fs_read"],
        "mcpServers": {"slack": {"command": "slack-mcp"}, _PER_CHAT: {"command": "npx"}},
    }
    (agents / "narrowed.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(
        session_servers_mod,
        "injection_server_names",
        lambda overlay, agent, work_dir=None: frozenset({"slack", _PER_CHAT}),
    )
    selections: dict[str, tuple[str, ...]] = {}
    monkeypatch.setattr(sel, "session_scope", lambda key: (selections.get(key), False))

    asked: list[dict] = []

    async def grant(_socket, frame):
        asked.append(frame)
        served = sorted(frame["servers"])
        return _PORT, 99, served, [n for n in served if n == _PER_CHAT]

    monkeypatch.setattr(http_session, "_grant", grant)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda _s: _PORT)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda _s: 99)
    monkeypatch.setattr(
        http_session, "build_claim_frame", lambda *a, **k: {"type": "claim", "caller": {}}
    )
    monkeypatch.setattr(http_session, "_GRANTED", {})
    return selections, asked


def _stub(name: str) -> dict:
    return {
        "name": name,
        "command": "python3",
        "args": ["-s", "-m", http_session.STUB_MODULE, "--server", name],
        "env": [],
    }


def _start() -> list[dict]:
    """One start of the worker's session: its projection, its stubs, then the front."""
    extras = asyncio.run(KasHarness().session_extras("narrowed", work_dir=None, session_key=_KEY))
    stubs = _drop_withdrawn_stubs([_stub("slack"), _stub(_PER_CHAT)], extras.withdrawn_stub_names)
    return asyncio.run(
        http_session.serve_over_http(_SOCK, 1234, _KEY, "stub-token", stubs, launch={"argv": []})
    )


@pytest.mark.usefixtures("runtime_fabric_on")  # off a worker keeps every server, as on main
def test_a_worker_with_no_list_has_no_entry_and_no_copy_is_asked_for(home):
    selections, asked = home
    selections[_KEY] = ()

    entries = _start()

    assert _PER_CHAT not in {e["name"] for e in entries}
    assert all(_PER_CHAT not in frame["servers"] for frame in asked)


def test_a_worker_that_names_it_gets_the_carried_entry(home):
    selections, asked = home
    selections[_KEY] = (_PER_CHAT,)

    entries = _start()

    [entry] = [e for e in entries if e["name"] == _PER_CHAT]
    assert entry["type"] == "http" and http_session.stands_for_stub(entry)
    assert _PER_CHAT in asked[-1]["servers"]
    assert http_session._GRANTED["stub-token"].frame["per_chat_names"] == [_PER_CHAT]


@pytest.mark.usefixtures("runtime_fabric_on")  # off a worker keeps every server, as on main
def test_a_grant_carries_it_at_the_next_load_as_if_named(home):
    selections, asked = home
    selections[_KEY] = ()
    assert _PER_CHAT not in {e["name"] for e in _start()}

    record = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        "narrowed",
        mcp_selection=(),
        mcp_granted=(_PER_CHAT,),
    )
    selections[_KEY] = sel.selection_of(record)
    entries = _start()

    [entry] = [e for e in entries if e["name"] == _PER_CHAT]
    assert entry["type"] == "http" and http_session.stands_for_stub(entry)
    assert _PER_CHAT in asked[-1]["servers"]
    assert http_session._GRANTED["stub-token"].frame["per_chat_names"] == [_PER_CHAT]
