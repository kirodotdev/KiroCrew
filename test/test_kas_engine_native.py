"""A session whose KAS engine starts MCP servers itself shares no engine.

Kiro Crew scopes the servers it sends per chat. A server the engine starts from an
``mcp.json`` file or its mandatory list has no scope, so two chats on one engine would
drive one process. ``acp.kas_engine_native`` reads that from the agent files, the chat
placement refuses on it (``session_engine_native``), and a sub-agent or a workflow step
asks it before it takes its parent chat's shared engine.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider
from test_engine_start_load import _hanging
from test_kas_subagent_sharing import TestTheRunHonoursTheCap as _CappedRun
from test_session_sharing import _cfg_patch, _wait_until_done
from test_workflows_shared_nodes import cfg  # noqa: F401 - the fixture is used by name
from test_workflows_shared_nodes import PARENT, _Sessions

import kiro_crew.runtime_ownership as ro
from kiro_crew.acp import kas_engine_native, kas_file_servers_fabric, kas_mcp_json_legacy
from kiro_crew.acp.kas_engine_native import engine_native
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
)
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config import paths as paths_mod
from kiro_crew.engine_start_load_fabric import WEB_SLOTS
from kiro_crew.fabric_session_verdict import SessionFacts, Tri
from kiro_crew.providers import chat_share_fabric
from kiro_crew.subagent import SubagentInfo
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.workflows import shared_nodes

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CHAT = "dashboard:chat-1-1790000001"
_OFF = {"includeMcpJson": False}
_ON = {"includeMcpJson": True}
_LISTS = {"toolsSettings": {"subagent": {"availableAgents": ["target"]}}}


def _agents_folder():
    """A writer of agent files; the list of files from before the opt-in rule is recorded empty."""
    folder = paths_mod.kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    kas_mcp_json_legacy._record(folder, kas_mcp_json_legacy.list_path())

    def write(name: str, **fields) -> None:
        spec = {"name": name, "description": name, "prompt": "p", "mcpServers": {}, **fields}
        (folder / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")

    write.folder = folder
    return write


@pytest.fixture(autouse=True)
def agents(_floor_monkeypatch):
    _floor_monkeypatch.delenv("ASBX_KIRO_MANDATORY_MCPS", raising=False)
    # A file server Kiro Crew cannot declare itself (``acp.kas_file_servers_fabric``).
    _floor_monkeypatch.setattr(kas_file_servers_fabric, "_entries", lambda *a: None)
    return _agents_folder()


def _ask(agent: str = "mine", *, key: str = CHAT, backend: str = ACP_BACKEND_KAS, work_dir=None):
    return engine_native(backend, agent, work_dir, key)


# ── The session's own agent ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (_OFF, Tri.NO),
        ({}, Tri.NO),  # written after the rule: an unstated opt-in is off, as on kiro-cli
        (_ON, Tri.YES),
        ({"useLegacyMcpJson": True}, Tri.YES),
    ],
)
def test_the_agents_own_opt_in(agents, fields, expected):
    agents("mine", tools=["read"], **fields)
    assert _ask() is expected


@pytest.mark.parametrize(("fields", "expected"), [({}, Tri.YES), (_OFF, Tri.NO)])
def test_an_agent_file_from_before_the_opt_in_rule_counts(agents, fields, expected):
    agents("mine", tools=["read"], **fields)
    kas_mcp_json_legacy.list_path().unlink()
    assert _ask() is expected


@pytest.mark.parametrize(("listed", "expected"), [("", Tri.NO), (" , ", Tri.NO), ("a,b", Tri.YES)])
def test_a_mandatory_server_counts_for_every_agent(agents, monkeypatch, listed, expected):
    agents("mine", tools=["read"], **_OFF)
    monkeypatch.setenv("ASBX_KIRO_MANDATORY_MCPS", listed)
    assert _ask() is expected


def test_a_spec_that_cannot_be_read_is_unknown_and_an_absent_one_starts_nothing(agents):
    (agents.folder / "mine.json").write_text("{not json", encoding="utf-8")
    assert _ask() is Tri.UNKNOWN
    assert _ask("nobody") is Tri.NO


def test_a_failed_read_is_unknown(agents, monkeypatch):
    agents("mine", tools=["read"], **_OFF)
    monkeypatch.setattr(
        kas_engine_native, "_session_spec", MagicMock(side_effect=OSError("unreadable"))
    )
    assert _ask() is Tri.UNKNOWN


@pytest.mark.parametrize(("fields", "expected"), [(_OFF, Tri.NO), (_ON, Tri.YES)])
def test_a_registry_entry_counts_only_through_the_opt_in(monkeypatch, tmp_path, fields, expected):
    """The engine starts no registry-class entry while the opt-in is off, so its presence
    alone keeps no session off a shared engine. The kiro home is the test's own: the
    suite's isolation moves the agents folder and leaves the home, with its settings."""
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
    agents = _agents_folder()
    settings = paths_mod.kiro_home() / "settings"
    assert settings.is_relative_to(tmp_path)
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "mcp.json").write_text(
        json.dumps({"mcpServers": {"reg": {"type": "registry"}}}), encoding="utf-8"
    )
    agents("mine", tools=["read"], **fields)
    assert _ask() is expected


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_GOOSE, ACP_BACKEND_KIRO])
def test_only_kas_is_asked(agents, monkeypatch, backend):
    agents("mine", tools=["*"], **_ON)
    monkeypatch.setenv("ASBX_KIRO_MANDATORY_MCPS", "a")
    monkeypatch.setattr(kas_engine_native, "_session_spec", MagicMock(side_effect=AssertionError))
    assert _ask(backend=backend) is Tri.NO


# ── What its native sub-agent tool can start ─────────────────────────────────────


@pytest.mark.parametrize(("fields", "expected"), [(_OFF, Tri.NO), (_ON, Tri.YES)])
@pytest.mark.parametrize("glob", ["target", "tar*"])
def test_a_listed_target_is_judged_by_its_own_file(agents, glob, fields, expected):
    agents("target", tools=["read"], **fields)
    listed = {"toolsSettings": {"subagent": {"availableAgents": [glob]}}}
    agents("mine", tools=["*"], **_OFF, **listed)
    assert _ask() is expected


@pytest.mark.parametrize(
    "parent",
    [
        {"tools": ["read"], **_LISTS},  # no sub-agent tool
        {"tools": ["*"], "excludedTools": ["subagent"], **_LISTS},
        {"tools": ["*"], "toolsSettings": {"subagent": {"availableAgents": []}}},
        {"tools": ["*"], "toolsSettings": {"subagent": {"availableAgents": ["nobody"]}}},
        {"tools": ["*"], "toolsSettings": {"subagent": {"availableAgents": ["kirocrew"]}}},
    ],
)
def test_a_target_the_agent_cannot_start_does_not_count(agents, parent):
    agents("target", tools=["read"], **_ON)
    agents("kirocrew", tools=["read"], **_ON)
    agents("mine", **_OFF, **parent)
    assert _ask() is Tri.NO


def test_an_unreadable_target_is_unknown(agents):
    agents("mine", tools=["*"], **_OFF, **_LISTS)
    (agents.folder / "target.json").write_text("{not json", encoding="utf-8")
    assert _ask() is Tri.UNKNOWN


@pytest.mark.parametrize(
    "tools", [["*"], ["@builtin"], ["subagent"], ["subagent/target"], ["subagent_target"]]
)
def test_an_agent_the_engine_loads_itself_counts_whatever_its_file_states(agents, tools):
    """No list: the engine's own roster answers, and it holds the files not written for
    kiro-cli. Such an agent carries no settings stamp."""
    agents("mine", tools=tools, **_OFF)
    assert _ask() is Tri.NO, "nobody else is on the roster"
    agents("target", tools=["read"], allowedTools=["read"], **_ON)
    assert _ask() is Tri.NO, "the engine's loader skips a kiro-cli file"
    agents("kirocrew-worker", tools=["read"], permissions={}, **_ON)
    assert _ask() is Tri.NO, "Kiro Crew's own agents are denied to the tool"
    agents("target", tools=["read"], permissions={}, **_OFF)
    assert _ask() is Tri.YES


def test_a_per_agent_tool_reaches_only_the_agent_it_names(agents):
    agents("other", tools=["read"], permissions={}, **_ON)
    agents("mine", tools=["subagent/target"], **_OFF)
    assert _ask() is Tri.NO


def test_an_unreadable_roster_is_unknown(agents, monkeypatch):
    agents("mine", tools=["*"], **_OFF)
    monkeypatch.setattr(
        "kiro_crew.agent_discovery.list_agents", MagicMock(side_effect=OSError("unreadable"))
    )
    assert _ask() is Tri.UNKNOWN


def test_the_shipped_agents_start_none_beside_any_other_agent(agents):
    """The chats and workers this preview exists for keep sharing."""
    from kiro_crew.agent import rebuild_agent_config

    rebuild_agent_config()
    agents("target", tools=["*"], permissions={}, **_ON)
    shipped = sorted(p.stem for p in agents.folder.glob("kirocrew*.json"))
    assert {"kirocrew", "kirocrew-worker", "kirocrew-conductor"} <= set(shipped)
    assert {name: _ask(name) for name in shipped} == dict.fromkeys(shipped, Tri.NO)


@pytest.mark.parametrize(
    ("previews", "key", "expected"),
    [
        ({}, CHAT, Tri.NO),
        ({"kas_subagents": True}, CHAT, Tri.YES),
        # There each of the person's agents keeps only the chat agent's servers.
        ({"kas_subagents": True}, "cron:nightly", Tri.NO),
    ],
)
def test_the_engine_subagents_preview_registers_the_persons_own_agents(
    agents, monkeypatch, previews, key, expected
):
    config = KiroCrewConfig()
    config.dashboard.feature_previews = previews
    monkeypatch.setattr("kiro_crew.config.live.adopted", lambda: config)
    agents("kirocrew", tools=["read"], **_OFF)
    agents("target", tools=["read"], **_ON)
    assert _ask("kirocrew", key=key) is expected


# ── The chat placement ───────────────────────────────────────────────────────────


class _Runtime:
    acp_backend = ACP_BACKEND_KAS
    work_scratch_dir = None

    def __init__(self, pid: int) -> None:
        self.pid = pid

    def is_alive(self) -> bool:
        return True

    async def kill(self, *, expected: bool, reason: str) -> None:
        return None


class _Chat(_PlacementProvider):
    owning_app = ""

    def __init__(self, n: int, backend: str = ACP_BACKEND_KAS) -> None:
        super().__init__(backend=backend)
        self.n = n

    def _owning_session_key(self) -> str:
        return f"dashboard:chat-{self.n}-1790000001"


@pytest.fixture
def gateway(monkeypatch):
    """``start(n, agent, during=None)``: chat *n*'s placement and engine; *during* runs
    between the admission and the engine it takes, which holds the start for long."""
    ro._reset_for_tests()
    config = SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews={"chat_runtime_sharing": True}),
        agent=SimpleNamespace(
            chat_runtime_sharing_max_sessions=64,
            chat_runtime_sharing_harnesses={ACP_BACKEND_CLAUDE: True},
        ),
    )
    refused = MagicMock()
    pids = iter(range(UNALLOCATABLE_PID + 1, UNALLOCATABLE_PID + 20))

    async def holds(self):
        return (
            self._spec_generation,
            self._raw_era,
            self._sandbox_tier,
            self._forward_ssh,
            self._kas_telemetry,
            self._codex_external_sandbox,
        )

    async def spawn():
        return _Runtime(next(pids))

    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: config)
    monkeypatch.setattr(chat_share_fabric, "kas_chat_sharing_ready", lambda pin="", floor=(): True)
    monkeypatch.setattr(chat_share_fabric, "member_scope_of", lambda key: ("", ""))
    monkeypatch.setattr(chat_share_fabric, "record_refused", refused)
    monkeypatch.setattr(chat_share_fabric, "_refuses_native_subagents", lambda *_a: False)
    monkeypatch.setattr(chat_share_fabric.ChatSharePlacement, "_read_confirmation", holds)
    monkeypatch.setattr("kiro_crew.agent.require_fork_governance", lambda *_a: None)

    async def start(n: int, agent: str, *, during=None, backend: str = ACP_BACKEND_KAS):
        provider = _Chat(n, backend)
        share = await chat_share_fabric.resolve_chat_share(
            provider,
            work_dir="/w",
            agent=agent,
            sandbox_mode="auto",
            extra_env={},
            mcp_gateway_overlay=None,
            mcp_gateway_socket=None,
            configured_model="",
            launch_agent="",
            remote_workspace=False,
        )
        if during is not None:
            during()
            monkeypatch.setattr(chat_share_fabric, "_READING_HOLDS_SECS", 0)
        return provider, share, None if share is None else await share.place(spawn)

    start.refused = refused
    yield start
    ro._reset_for_tests()


def test_an_opted_in_chat_takes_no_shared_engine(agents, gateway):
    agents("plain", tools=["read"], **_OFF)
    agents("mine", tools=["read"], **_ON)

    async def scenario():
        _, _, first = await gateway(1, "plain")
        _, _, second = await gateway(2, "plain")
        assert second is first
        provider, share, _ = await gateway(3, "mine")
        assert share is None and provider._join_refusal == "session_engine_native"
        gateway.refused.assert_called_once_with("session_engine_native", backend=ACP_BACKEND_KAS)

    asyncio.run(scenario())


def test_an_opted_in_claude_chat_is_not_refused(agents, gateway):
    agents("mine", tools=["read"], **_ON)
    asyncio.run(gateway(1, "mine", backend=ACP_BACKEND_CLAUDE))
    codes = [call.args[0] for call in gateway.refused.call_args_list]
    assert "session_engine_native" not in codes


def test_an_opt_in_saved_during_the_placement_leaves_the_shared_engine(agents, gateway):
    agents("plain", tools=["read"], **_OFF)
    agents("mine", tools=["read"], **_OFF)

    async def scenario():
        _, _, pooled = await gateway(1, "plain")
        provider, share, own = await gateway(
            2, "mine", during=lambda: agents("mine", tools=["read"], **_ON)
        )
        assert own is not pooled and not share.joined
        assert provider._session_facts.engine_native is Tri.YES
        _, _, third = await gateway(3, "plain")
        assert third is pooled, "nothing joins the engine of the chat that left"

    asyncio.run(scenario())


# ── A sub-agent on its parent chat's engine ──────────────────────────────────────


def _parent_on(sessions, runtime, *, shared: bool, facts: SessionFacts | None = None):
    """Make the parent chat of *sessions* one on *runtime*, other chats on it or not."""
    runtime._work_dir = "/w"
    runtime._agent = "founder"
    client = SimpleNamespace(_runtime=runtime, _shared_runtime=shared)
    provider = SimpleNamespace(_client=client, _session_facts=facts)
    sessions.get_provider = lambda key: provider


async def _hold_every_place(client) -> None:
    """Silent web servers hold every connection KAS makes at once on *client*'s engine."""
    client._runtime._session_mcp_reports = {}
    chat = await _hanging("1", WEB_SLOTS, AsyncMock(return_value=client._runtime))
    client._runtime_lease = chat.lease


async def _run_child(
    agent: str, *, shared: bool, facts=None, keep: bool = False, full: bool = False
):
    manager, sessions, runtime = _CappedRun._manager(0)
    _parent_on(sessions, runtime, shared=shared, facts=facts)
    if full:
        await _hold_every_place(sessions.get_provider("")._client)
    with (
        _cfg_patch() as load,
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        load.return_value.resolve_session_effort.return_value = ""
        info = manager.spawn("t", parent_session_key="dashboard:slot1", agent=agent, keep=keep)
        assert isinstance(info, SubagentInfo), info
        await _wait_until_done(info)
    return info, runtime.create_session.await_count, sessions.get_or_create.await_count


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
@pytest.mark.parametrize(
    ("child", "shared", "parent", "rides"),
    [
        ("plain", True, None, True),
        ("plain", True, SessionFacts(engine_native=Tri.NO), True),
        ("mine", True, None, False),
        ("target-parent", True, None, False),
        ("plain", True, SessionFacts(engine_native=Tri.YES), False),
        # The engine serves this chat alone: every child rides, as on main.
        ("mine", False, SessionFacts(engine_native=Tri.YES), True),
    ],
)
async def test_a_child_with_engine_servers_never_rides_a_shared_engine(
    agents, child, shared, parent, rides
):
    agents("plain", tools=["read"], **_OFF)
    agents("mine", tools=["read"], **_ON)
    agents("target", tools=["read"], **_ON)
    agents("target-parent", tools=["*"], **_OFF, **_LISTS)
    info, on_parent, own = await _run_child(child, shared=shared, facts=parent)
    assert (bool(on_parent), bool(own)) == (rides, not rides)
    assert info._session_sharing is rides
    if not rides:
        assert info._placement_reason == "the engine would start its MCP servers beside other chats"


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
async def test_a_child_starts_elsewhere_while_its_chats_engine_connects_no_web_server(agents):
    """Its start waits for Kiro Crew's own, which are web servers."""
    agents("plain", tools=["read"], **_OFF)
    info, on_parent, own = await _run_child("plain", shared=True, full=True)
    assert (on_parent, bool(own), info._session_sharing) == (0, True, False)
    assert info._placement_reason == (
        "MCP servers still connecting hold every place on the chat's engine"
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
async def test_a_kept_run_never_rides_so_a_continuation_on_another_agent_needs_no_question(agents):
    """``spawn_continue`` starts a kept run (``keep``), whatever agent it names."""
    agents("plain", tools=["read"], **_OFF)
    with patch("kiro_crew.fabric_session_verdict.child_facts", AsyncMock()) as asked:
        _, on_parent, own = await _run_child("plain", shared=True, keep=True)
    assert (on_parent, bool(own)) == (0, True)
    asked.assert_not_called()


# ── A workflow step on its launching chat's engine ───────────────────────────────


async def _run_step(agent: str | None, *, shared: bool, full: bool = False) -> bool:
    """Whether a step of *agent* ran on its chat's engine."""
    sessions = _Sessions()
    sessions.chat._client._shared_runtime = shared
    if full:
        await _hold_every_place(sessions.chat._client)
    shared_nodes._placed.clear()
    try:
        provider, _, _ = await shared_nodes.acquire_step_session(
            sessions, "wf:run:1", parent_session_key=PARENT, agent=agent, model=None, cwd=None
        )
    finally:
        shared_nodes._placed.clear()
    rode = provider.tag == "shared"
    assert bool(sessions.opened) is rode and bool(sessions.created) is not rode
    return rode


@pytest.mark.asyncio
@pytest.mark.usefixtures("cfg")
@pytest.mark.parametrize(
    ("agent", "shared", "rides"),
    [("plain", True, True), (None, True, True), ("mine", True, False), ("mine", False, True)],
)
async def test_a_step_with_engine_servers_takes_an_engine_of_its_own(agents, agent, shared, rides):
    agents("plain", tools=["read"], **_OFF)
    agents("kirocrew", tools=["read"], **_OFF)
    agents("mine", tools=["read"], **_ON)
    assert await _run_step(agent, shared=shared) is rides


@pytest.mark.asyncio
@pytest.mark.usefixtures("cfg")
async def test_a_step_starts_elsewhere_while_its_chats_engine_connects_no_web_server(agents):
    agents("plain", tools=["read"], **_OFF)
    assert await _run_step("plain", shared=True, full=True) is False
