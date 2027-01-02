"""With the Runtime Fabric on, a KAS session sends main's shadow of an ``mcp.json`` server.

KAS starts a settings-file server itself and does not expand kiro-cli's ``${env:NAME}``
there, so Kiro Crew launches such a server in its place
(``acp.kas_settings_mcp_env``). The projection that builds the batch lives in
``acp.harness.kas_projection``; these pin that its on path sends the shadow and never the
value, that the per-session scope of a shared engine reaches the shadow, that a worker's
server selection does, and that the shadow is in the batch before the limits of the
sessions above it are applied and before gatewayd counts a pooled launch.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.acp import kas_env_launch, kas_mcp_lazy_launch
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.harness import kas as kas_mod
from kiro_crew.acp.kas_mcp_session_scope import SESSION_SCOPE_ENV, scope_stdio_servers
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.config import paths as paths_mod
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway import session_servers as session_servers_mod
from kiro_crew.testing.synthetic_credentials import github_classic

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

AGENT = "a"
VALUE = github_classic(seed=41)


def _stdio(**env: str) -> dict[str, Any]:
    return {"command": sys.executable, "args": ["-c", "pass"], "env": env}


def _user_servers(agent: dict[str, Any]) -> set[str]:
    return set(agent["mcpServers"]) - set(KIROCREW_BIN_MCP_SERVERS)


@pytest.fixture
def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """``start(servers, stubs=, key=)``: the agent entry one session start projects."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew-home"))
    settings = tmp_path / "kiro-home" / "settings"
    settings.mkdir(parents=True)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", settings / "mcp.json")
    monkeypatch.setenv("KIRO_HOME", str(settings.parent))
    monkeypatch.delenv("ASBX_KIRO_MANDATORY_MCPS", raising=False)
    monkeypatch.setenv("A05_VALUE", VALUE)
    monkeypatch.setattr(agent_mod, "require_fork_governance", lambda agent, work_dir: None)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    spec = {"name": AGENT, "prompt": "p", "tools": ["*"], "includeMcpJson": True}
    (agents / f"{AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()

    async def _start(
        servers: dict[str, Any], stubs: frozenset[str] = frozenset(), key: str = ""
    ) -> dict[str, Any]:
        (settings / "mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
        monkeypatch.setattr(
            session_servers_mod, "injection_server_names", lambda *_a, **_k: frozenset(stubs)
        )
        extras = await harness_for(ACP_BACKEND_KAS).session_extras(
            AGENT, work_dir=str(work), session_key=key
        )
        assert VALUE not in json.dumps(extras.custom_agents)
        return next(a for a in extras.custom_agents if a["id"] == AGENT)

    return _start


@pytest.mark.asyncio
async def test_the_projection_sends_the_shadow_and_never_the_value(start):
    """Every file server the agent reaches is Kiro Crew's to launch, one per chat, so the
    plain one is declared too. Its literal is as private as a resolved reference: both stay
    in the launch file."""
    literal = github_classic(seed=43)
    sent = await start({"envy": _stdio(TOKEN="${env:A05_VALUE}"), "plain": _stdio(TOKEN=literal)})
    assert _user_servers(sent) == {"envy", "plain"}
    assert literal not in json.dumps(sent)
    launched = {}
    for server in ("envy", "plain"):
        entry = {"mcpServers": {server: sent["mcpServers"][server]}}
        [name] = kas_env_launch.batch_snapshot_names([entry])
        text = (kas_env_launch.snapshot_dir() / name).read_text(encoding="utf-8")
        launched[server] = json.loads(text)["env"]["TOKEN"]
    assert launched == {"envy": VALUE, "plain": literal}


@pytest.mark.asyncio
async def test_two_chats_on_one_engine_do_not_share_a_shadow(start):
    """A shadow's launch names no session, and KAS runs one process for two equal
    declarations, so the shared engine's per-session scope must reach the shadow."""
    servers = {"envy": _stdio(TOKEN="${env:A05_VALUE}")}
    entries = []
    for key in ("chat-1-1790000000", "chat-2-1790000000"):
        sent = await start(servers, key=key)
        [scoped], _array = scope_stdio_servers([sent], [], key)
        entries.append(scoped["mcpServers"]["envy"])
    assert all(kas_mcp_lazy_launch.is_wrapped(e) for e in entries)
    assert entries[0]["env"][SESSION_SCOPE_ENV] != entries[1]["env"][SESSION_SCOPE_ENV]
    assert VALUE not in json.dumps(entries)


@pytest.mark.asyncio
async def test_a_selection_that_withholds_the_server_withholds_its_shadow(start, monkeypatch):
    from kiro_crew import worker_mcp_selection

    monkeypatch.setattr(worker_mcp_selection, "session_scope", lambda _key: (("other",), False))
    sent = await start({"envy": _stdio(TOKEN="${env:A05_VALUE}")}, key="chat-3-1790000000")
    assert "envy" not in sent.get("mcpServers", {})
    assert "@envy" in sent["excludedTools"]


@pytest.mark.asyncio
async def test_the_shadow_is_in_the_batch_the_parents_and_founders_limit(start, monkeypatch):
    """Main's order: the stamp first, then what the sessions above allow, so a limit
    reaches a server Kiro Crew launches in the file's place."""
    seen: dict[str, bool] = {}

    def watch(name: str) -> None:
        real = getattr(kas_mod, name)

        def spy(custom_agents: list[dict[str, Any]], *args: Any, **kwargs: Any) -> Any:
            seen[name] = any("envy" in (a.get("mcpServers") or {}) for a in custom_agents)
            return real(custom_agents, *args, **kwargs)

        monkeypatch.setattr(kas_mod, name, spy)

    watch("hold_to_parents")
    watch("limit_to_founders")
    await start({"envy": _stdio(TOKEN="${env:A05_VALUE}")})
    assert seen == {"hold_to_parents": True, "limit_to_founders": True}


@pytest.mark.asyncio
async def test_a_pooled_server_gets_no_shadow_so_its_hot_key_is_the_launch_sent(start, tmp_path):
    """gatewayd counts a pooled launch when its stub registers, after the projection. A
    server the session reaches through a pooled stub is never shadowed, so the key it
    counts is of the one launch the session has."""
    from kiro_crew.mcp_gateway.prewarm import HotKeyStore

    env = {"TOKEN": "${env:A05_VALUE}"}
    sent = await start(
        {"pooled": _stdio(**env), "envy": _stdio(**env)}, stubs=frozenset({"pooled"})
    )
    assert _user_servers(sent) == {"envy"}
    store = HotKeyStore(tmp_path / "hot-keys.json")
    store.record(
        {
            "type": "register",
            "poolable": True,
            "server_name": "pooled",
            "agent_name": AGENT,
            "command_args_hash": "a" * 64,
            "effective_env_hash": "b" * 64,
            "work_dir": str(tmp_path),
            "binary_version": "1",
            "os_uid": 1000,
            "sandbox_mode": "standard",
            "autoapprove_set_hash": "c" * 64,
            "approval_mode": "interactive",
            "trust_all_tools": False,
            "config_snapshot_hash": "d" * 64,
        }
    )
    assert [r["server_name"] for r in store.top_register_payloads(5)] == ["pooled"]
