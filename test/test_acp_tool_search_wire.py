"""MCP Tool Search on the wire-settings channel (KAS).

kiro-cli's Rust engine takes Tool Search from the workspace ``cli.json`` overlay
and activates it only when the agent's ``tools`` also grants ``tool_search``.
KAS takes it from ``initialize``'s ``_meta.kiro.settings`` and defers every MCP
spec when told to, loader or no loader. These tests pin the client-side half of
that invariant: the setting is sent as true only when the spec grants the
loader, an explicit false otherwise, and nothing at all when no toggle value was
threaded in. The overlay file, meanwhile, is written only for the engine that
reads it.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.harness._common import MANDATORY_MCPS_ENV
from kiro_crew.acp.runtime import AcpRuntime, AcpToolSurfaceBindingError, AcpWorkspaceBindingError
from kiro_crew.acp.types import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_CLIENT_META_SETTINGS,
    ACP_BACKENDS_KIRO_FAMILY,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_TOOL_SEARCH_OVERLAY,
    KAS_CLIENT_CAPABILITIES,
)
from kiro_crew.agent_sdk.tool_search import (
    DESKTOP_CHAT_TOOLS,
    JOB_TOOLS,
    TOOL_SEARCH_DEFAULT_MIN_PCT,
    TOOL_SEARCH_DEFAULT_MIN_TOKENS,
    ToolSearchSettings,
    kas_client_meta_settings,
    spec_grants_tool_search,
    with_client_meta_settings,
)
from kiro_crew.providers.acp import AcpProvider

#: A custom agent's job tools as the wire lists them, sorted.
_CUSTOM_JOB_IDS = [
    "kirocrew-core::mcp_server_wait",
    "kirocrew-core::spawn_run",
    "kirocrew-core::spawn_status",
    "kirocrew-core::spawn_sub_agents",
]

# ── the grant predicate ──


class TestSpecGrantsToolSearch:
    @pytest.mark.parametrize(
        "tools",
        [
            ["fs_read", "tool_search", "@srv"],
            ["tool_search"],
            "*",
            ["fs_read", "*"],
        ],
    )
    def test_granting_shapes(self, tools):
        assert spec_grants_tool_search({"tools": tools}) is True

    @pytest.mark.parametrize(
        "tools",
        [
            ["fs_read", "@srv"],
            [],
            None,
            "tool_search",  # a bare string is not the list form; only "*" is special
            ["tool_search/"],
            [{"name": "tool_search"}],
        ],
    )
    def test_non_granting_shapes(self, tools):
        assert spec_grants_tool_search({"tools": tools}) is False

    def test_no_spec_grants_nothing(self):
        assert spec_grants_tool_search(None) is False
        assert spec_grants_tool_search({}) is False

    def test_the_builtin_group_grants_the_loader(self):
        assert spec_grants_tool_search({"tools": ["@builtin", "@srv"]}) is True

    @pytest.mark.parametrize(
        "spec",
        [
            {"tools": "*", "excludedTools": ["tool_search"]},
            {"tools": ["*"], "excludedTools": ["tool_search"]},
            {"tools": ["@builtin"], "excludedTools": ["tool_search"]},
            {"tools": ["fs_read", "tool_search"], "excludedTools": ["tool_search"]},
            {"tools": "*", "excludedTools": ["*"]},
        ],
    )
    def test_an_exclusion_wins_over_any_grant(self, spec):
        """A wildcard grant minus the loader is no loader: the engine applies
        ``excludedTools`` after ``tools``, so the gate must too."""
        assert spec_grants_tool_search(spec) is False

    @pytest.mark.parametrize(
        "excluded",
        [["fs_write"], [], None, "tool_search", [{"name": "tool_search"}]],
    )
    def test_an_exclusion_that_does_not_name_the_loader_leaves_the_grant(self, excluded):
        assert spec_grants_tool_search({"tools": "*", "excludedTools": excluded}) is True


# ── the payload ──


class TestKasClientMetaSettings:
    def test_no_toggle_leaves_the_channel_silent(self):
        assert kas_client_meta_settings(None, loader_granted=True) == {}

    def test_enabled_with_loader_sends_true(self):
        out = kas_client_meta_settings(ToolSearchSettings(True, 5, 50_000), loader_granted=True)
        assert out == {"toolSearch": {"enabled": True, "minPct": 5, "minTokens": 50_000}}

    def test_enabled_without_loader_sends_an_explicit_false(self):
        """THE regression: deferral on for a spec that cannot load a deferred tool.

        On KAS that pairing leaves every MCP tool unreachable for the session, so
        the client must turn the setting off itself -- and say so explicitly rather
        than omit the key, because an omitted key is the host's default to fill.
        """
        out = kas_client_meta_settings(ToolSearchSettings(True, 5, 50_000), loader_granted=False)
        assert out["toolSearch"]["enabled"] is False
        assert "enabled" in out["toolSearch"]

    def test_disabled_sends_false_regardless_of_grant(self):
        out = kas_client_meta_settings(ToolSearchSettings(False), loader_granted=True)
        assert out["toolSearch"]["enabled"] is False
        # Off means nothing is deferred, so the list goes out even when empty.
        assert out["toolSearch"]["neverDefer"] == []

    def test_from_config_clamps_like_the_overlay(self):
        s = ToolSearchSettings.from_config(True, 250, -3)
        assert (s.min_pct, s.min_tokens) == (100, 0)
        s = ToolSearchSettings.from_config(True, "junk", None)
        assert (s.min_pct, s.min_tokens) == (
            TOOL_SEARCH_DEFAULT_MIN_PCT,
            TOOL_SEARCH_DEFAULT_MIN_TOKENS,
        )


class TestKasNeverDefer:
    """KAS defers every MCP tool not on ``toolSearch.neverDefer``, whatever
    ``enabled`` says, so a spec without the loader must list its tools there."""

    TOOLS = {
        "kirocrew-core": ["memory_recall", "skill_search", "skill_fetch"],
        "example-app:example-mcp": ["read_state", "write_state"],
    }

    def _ids(self, spec):
        from kiro_crew.agent_sdk.tool_search import kas_never_defer_ids

        return kas_never_defer_ids(spec, self.TOOLS.get)

    def test_a_named_tool_is_spelled_the_way_kas_matches_it(self):
        spec = {"tools": ["fs_read", "@example-app:example-mcp/read_state"]}
        assert self._ids(spec) == ["example-app:example-mcp::read_state"]

    def test_a_whole_server_grant_expands_from_the_known_list(self):
        assert self._ids({"tools": ["@kirocrew-core"]}) == [
            "kirocrew-core::memory_recall",
            "kirocrew-core::skill_fetch",
            "kirocrew-core::skill_search",
        ]

    def test_a_tool_glob_expands_to_its_matches(self):
        assert self._ids({"tools": ["@kirocrew-core/skill_*"]}) == [
            "kirocrew-core::skill_fetch",
            "kirocrew-core::skill_search",
        ]

    def test_the_wait_tool_stays_direct_with_no_probe_for_its_server(self):
        """An app agent's ``@kirocrew-core`` with no probed list still keeps the
        wait its still-starting note tells it to call, and nothing else."""
        from kiro_crew.agent_sdk.tool_search import loaderless_never_defer_ids

        spec = {"tools": ["@kirocrew-core", "@pet:pet"]}
        assert loaderless_never_defer_ids(spec, lambda server: None) == [
            "kirocrew-core::mcp_server_wait"
        ]

    def test_a_server_with_no_known_list_contributes_nothing(self):
        assert self._ids({"tools": ["@unprobed", "@unprobed/x*"]}) == []

    def test_the_wildcard_stands_for_every_declared_server(self):
        spec = {
            "tools": ["*"],
            "excludedTools": ["tool_search"],
            "mcpServers": {"example-app:example-mcp": {}, "unprobed": {}},
        }
        assert self._ids(spec) == [
            "example-app:example-mcp::read_state",
            "example-app:example-mcp::write_state",
        ]

    @pytest.mark.parametrize(
        "spec", [None, {}, {"tools": None}, {"tools": ["@builtin", "fs_read", "@", 3]}]
    )
    def test_no_mcp_grant_lists_nothing(self, spec):
        assert self._ids(spec) == []

    def test_an_added_server_s_whole_grant_and_wildcard_share_stay_deferred(self):
        from kiro_crew.agent_sdk.tool_search import kas_never_defer_ids

        spec = {
            "tools": ["*", "@kirocrew-core", "@example-app:example-mcp"],
            "mcpServers": {"kirocrew-core": {}, "example-app:example-mcp": {}},
        }
        assert kas_never_defer_ids(spec, self.TOOLS.get, added_servers=("kirocrew-core",)) == [
            "example-app:example-mcp::read_state",
            "example-app:example-mcp::write_state",
        ]

    def test_an_added_server_s_tool_the_author_names_stays_direct(self):
        from kiro_crew.agent_sdk.tool_search import kas_never_defer_ids

        spec = {
            "tools": ["@kirocrew-core", "@kirocrew-core/memory_recall", "@kirocrew-core/skill_f*"]
        }
        assert kas_never_defer_ids(spec, self.TOOLS.get, added_servers=("kirocrew-core",)) == [
            "kirocrew-core::memory_recall",
            "kirocrew-core::skill_fetch",
        ]

    def test_a_custom_agent_keeps_its_job_tools_direct(self):
        from kiro_crew.agent_sdk.tool_search import custom_agent_never_defer_ids

        tools = {"kirocrew-core": ["mcp_server_wait", "memory_recall"], "srv": ["one", "two"]}
        spec = {"tools": ["fs_read", "@srv", "@kirocrew-core"]}
        assert custom_agent_never_defer_ids(spec, tools.get, ("kirocrew-core",)) == [
            *_CUSTOM_JOB_IDS,
            "srv::one",
            "srv::two",
        ]

    def test_without_the_loader_the_payload_carries_the_list(self):
        out = kas_client_meta_settings(
            ToolSearchSettings(True, 5, 50_000),
            loader_granted=False,
            never_defer=["b::y", "a::x", "a::x"],
        )
        assert out["toolSearch"]["neverDefer"] == ["a::x", "b::y"]
        assert out["toolSearch"]["enabled"] is False

    def test_without_the_loader_an_empty_list_is_still_sent(self):
        out = kas_client_meta_settings(ToolSearchSettings(False), loader_granted=False)
        assert out["toolSearch"]["neverDefer"] == []

    def test_with_the_loader_an_empty_list_sends_no_key(self):
        """A loader-granting spec whose agent declares no job tools keeps
        deferring exactly as before."""
        out = kas_client_meta_settings(ToolSearchSettings(True, 5, 50_000), loader_granted=True)
        assert "neverDefer" not in out["toolSearch"]

    def test_with_the_loader_the_callers_list_is_sent(self):
        """The agent's job tools: on the list, sorted, with deferral still on."""
        out = kas_client_meta_settings(
            ToolSearchSettings(True, 5, 50_000), loader_granted=True, never_defer=["b::y", "a::x"]
        )
        assert out["toolSearch"] == {
            "enabled": True,
            "minPct": 5,
            "minTokens": 50_000,
            "neverDefer": ["a::x", "b::y"],
        }


class TestHandshakeNeverDefer:
    """The KAS ``initialize`` request built from the projected spawn spec."""

    @pytest.fixture(autouse=True)
    def _no_operator_never_defer_list(self, _floor_monkeypatch):
        """A host that exports ``ASBX_KIRO_MANDATORY_MCPS`` would otherwise decide
        these tests; the ones about that variable set it themselves."""
        _floor_monkeypatch.delenv(MANDATORY_MCPS_ENV, raising=False)

    def _caps(
        self,
        monkeypatch,
        spec,
        *,
        agent=None,
        backend=ACP_BACKEND_KAS,
        enabled=True,
        whole=False,
        known=None,
    ):
        from kiro_crew.acp import kas_secret_storage, runtime_spawn_launch

        monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
        monkeypatch.setattr(
            runtime_spawn_launch,
            "_known_server_tool_names",
            (known or {"kirocrew-core": ["memory_recall", "skill_search"]}).get,
            raising=False,
        )
        rt = AcpRuntime(acp_backend=backend)
        if agent is not None:
            rt._agent = agent
        rt._tool_search = ToolSearchSettings(enabled, 5, 50_000)
        rt._projected_spawn_spec = lambda: spec
        caps = asyncio.run(runtime_spawn_launch._handshake_client_capabilities(rt))
        return caps if whole else caps["_meta"]["kiro"]["settings"]["toolSearch"]

    def test_a_spec_without_the_loader_keeps_its_mcp_tools_direct(self, monkeypatch):
        wire = self._caps(monkeypatch, {"tools": ["@kirocrew-core", "@srv/one"]})
        assert wire["enabled"] is False
        assert wire["neverDefer"] == [
            "kirocrew-core::mcp_server_wait",
            "kirocrew-core::memory_recall",
            "kirocrew-core::skill_search",
            "srv::one",
        ]

    def test_a_custom_agent_defers_the_crew_servers_crew_added(self, monkeypatch):
        """Only the added server's whole grant leaves the list; the author's tools stay."""
        from kiro_crew.acp import runtime_spawn_launch

        seen = []

        def added(agent, spec):
            seen.append(agent)
            return ("kirocrew-core",)

        monkeypatch.setattr(runtime_spawn_launch, "crew_added_servers", added)
        wire = self._caps(monkeypatch, {"tools": ["@kirocrew-core", "@srv/one"]}, agent="mine")
        assert seen == ["mine"]
        assert wire["enabled"] is False
        assert wire["neverDefer"] == [*_CUSTOM_JOB_IDS, "srv::one"]

    @pytest.mark.parametrize(
        "spec",
        [
            pytest.param({"tools": ["*"], "mcpServers": {"kirocrew-core": {}}}, id="star"),
            pytest.param({"tools": "*", "mcpServers": {"kirocrew-core": {}}}, id="bare-star"),
            pytest.param({"tools": ["@builtin", "@kirocrew-core"]}, id="builtin"),
            pytest.param({"tools": ["tool_search", "@kirocrew-core"]}, id="named-loader"),
        ],
    )
    @pytest.mark.parametrize("enabled", [True, False], ids=["tool-search-on", "tool-search-off"])
    def test_a_custom_agent_that_grants_the_loader_keeps_the_spawn_tools_direct(
        self, monkeypatch, spec, enabled
    ):
        """The common hand-written agent, ``"tools": ["*"]``, grants the loader, so it
        never reached the loaderless branch: on that path a custom agent has no
        ``JOB_TOOLS`` row and every Crew tool, ``spawn_run`` included, sat behind
        the loader. Its spawn tools are now its job tools, whatever the toggle says."""
        from kiro_crew.acp import runtime_spawn_launch

        monkeypatch.setattr(
            runtime_spawn_launch, "crew_added_servers", lambda agent, spec: ("kirocrew-core",)
        )
        wire = self._caps(monkeypatch, spec, agent="mine", enabled=enabled)
        assert wire["enabled"] is enabled
        assert wire["neverDefer"] == _CUSTOM_JOB_IDS

    def test_a_custom_agent_that_lists_only_built_ins_gains_the_spawn_tools(self, monkeypatch):
        """``"tools": ["fs_read", "fs_write", "execute_bash"]`` names no Crew tool, so
        Crew adds ``@kirocrew-core`` whole (``with_default_crew_servers``): the spec
        mounts the spawn tools, and the custom row lists them up front. Its own
        built-ins are not MCP tools and stay off the list."""
        from kiro_crew.acp import runtime_spawn_launch

        monkeypatch.setattr(
            runtime_spawn_launch, "crew_added_servers", lambda agent, spec: ("kirocrew-core",)
        )
        spec = {
            "tools": ["fs_read", "fs_write", "execute_bash", "@kirocrew-core"],
            "mcpServers": {"kirocrew-core": {}},
        }
        wire = self._caps(monkeypatch, spec, agent="mine")
        assert wire["enabled"] is False
        assert wire["neverDefer"] == _CUSTOM_JOB_IDS

    def test_a_custom_agent_that_names_one_crew_tool_does_not_gain_the_spawn_tools(
        self, monkeypatch
    ):
        """A per-tool grant keeps its narrowing: only what the author named is direct."""
        from kiro_crew.acp import runtime_spawn_launch

        monkeypatch.setattr(
            runtime_spawn_launch, "crew_added_servers", lambda agent, spec: ("kirocrew-core",)
        )
        for tools in (["@kirocrew-core/memory_recall"], ["*", "@kirocrew-core/memory_recall"]):
            spec = {"tools": tools}
            wire = self._caps(monkeypatch, spec, agent="mine")
            if "*" in tools:
                # ``"*"`` covers only the servers in ``mcpServers``, and this spec declares none.
                assert "neverDefer" not in wire
            else:
                assert wire["neverDefer"] == ["kirocrew-core::memory_recall"]

    def test_a_custom_agent_without_crew_s_server_gains_nothing(self, monkeypatch):
        """``excludedTools: ["@kirocrew-core"]`` is an opt-out: Crew adds no server, so
        ``crew_added_servers`` answers nothing and the wire is the one main sent."""
        spec = {"tools": ["*"], "excludedTools": ["@kirocrew-core"]}
        wire = self._caps(monkeypatch, spec, agent="mine")
        assert wire == {"enabled": True, "minPct": 5, "minTokens": 50_000}

    def test_a_shipped_agent_with_no_row_still_defers(self, monkeypatch):
        """Not a custom agent, so ``crew_added_servers`` answers nothing for it."""
        spec = {"tools": ["*"], "mcpServers": {"kirocrew-core": {}}}
        wire = self._caps(monkeypatch, spec, agent="kirocrew-research")
        assert wire == {"enabled": True, "minPct": 5, "minTokens": 50_000}

    def test_a_host_that_does_not_read_the_channel_is_not_asked(self, monkeypatch):
        from kiro_crew.acp import runtime_spawn_launch

        def added(agent, spec):
            raise AssertionError("judged only for a host that reads _meta.kiro.settings")

        monkeypatch.setattr(runtime_spawn_launch, "crew_added_servers", added)
        wire = self._caps(
            monkeypatch, {"tools": ["@kirocrew-core"]}, agent="mine", backend=ACP_BACKEND_KIRO
        )
        assert wire["neverDefer"] == [
            "kirocrew-core::mcp_server_wait",
            "kirocrew-core::memory_recall",
            "kirocrew-core::skill_search",
        ]

    def test_a_spec_with_the_loader_and_no_declared_job_tools_still_defers(self, monkeypatch):
        """An operator's own agent, an app's agent, a crew member's template: no
        row in the declaration, so the wire is what it was."""
        wire = self._caps(
            monkeypatch, {"tools": ["tool_search", "@kirocrew-core"]}, agent="my-own-agent"
        )
        assert wire == {"enabled": True, "minPct": 5, "minTokens": 50_000}

    @pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_CLIENT_META_SETTINGS))
    @pytest.mark.parametrize("agent", sorted(JOB_TOOLS))
    def test_a_declared_agent_keeps_its_job_tools_direct(self, monkeypatch, backend, agent):
        """Every harness that takes a never-defer list reads the one declaration:
        the agent's job tools are on it, and nothing else the spec mounts is."""
        spec = {"tools": ["tool_search", "@kirocrew-core", "@kirocrew-dashboard", "@kirocrew-work"]}
        wire = self._caps(monkeypatch, spec, agent=agent, backend=backend)
        assert wire["enabled"] is True
        assert wire["neverDefer"] == sorted(JOB_TOOLS[agent])
        assert "kirocrew-core::learn_add" not in wire["neverDefer"]

    def test_an_operators_spec_under_a_shipped_name_takes_that_agents_row(self, monkeypatch):
        """The declaration is keyed by agent name. A spec an operator saved under
        a shipped name is that agent as far as the list goes: it keeps direct the
        row's tools its own ``tools`` mounts, and none of its other tools."""
        own_spec = {"tools": ["tool_search", "@kirocrew-core/spawn_run", "@srv/one"]}
        wire = self._caps(monkeypatch, own_spec, agent="kirocrew")
        assert wire["enabled"] is True
        assert wire["neverDefer"] == ["kirocrew-core::spawn_run"]

    @pytest.mark.parametrize("operator_list", [None, ""], ids=["no-operator-list", "operator-list"])
    def test_tool_search_off_keeps_every_granted_mcp_tool_direct(self, monkeypatch, operator_list):
        """KAS defers on ``neverDefer`` alone, so turning Tool Search off with the
        loader granted must list what the spec can call, as a loaderless spec does:
        sending only ``enabled: false`` left every MCP tool behind ``tool_load``."""
        if operator_list is not None:
            monkeypatch.setenv(MANDATORY_MCPS_ENV, operator_list)
        spec = {"tools": ["tool_search", "@kirocrew-core", "@srv/one"]}
        wire = self._caps(monkeypatch, spec, agent="kirocrew", enabled=False)
        assert wire["enabled"] is False
        assert wire["neverDefer"] == [
            "kirocrew-core::mcp_server_wait",
            "kirocrew-core::memory_recall",
            "kirocrew-core::skill_search",
            "srv::one",
        ]

    @pytest.mark.parametrize("enabled", [True, False], ids=["tool-search-on", "tool-search-off"])
    def test_a_bots_chat_keeps_its_session_level_dispatch_tools_direct(self, monkeypatch, enabled):
        """A Bot's chat gets ``kirocrew-dashboard`` at session level, so its spec file
        never names it; its dispatch tools are listed with Tool Search on or off,
        before any probe has cached that server's tool list."""
        spec = {"tools": ["tool_search", "@kirocrew-core", "@kirocrew-work"]}
        known = {"kirocrew-core": ["nothing_to_do"]}
        wire = self._caps(
            monkeypatch, spec, agent="kirocrew-mate-conductor", enabled=enabled, known=known
        )
        assert "kirocrew-dashboard::work_dispatch" in wire["neverDefer"]
        assert "kirocrew-dashboard::session_create" in wire["neverDefer"]
        assert "kirocrew-work::work_ledger_record" in wire["neverDefer"]

    def test_tool_search_on_with_the_loader_still_sends_only_the_job_tools(self, monkeypatch):
        spec = {"tools": ["tool_search", "@kirocrew-core", "@srv/one"]}
        wire = self._caps(monkeypatch, spec, agent="kirocrew", enabled=True)
        assert wire["enabled"] is True
        assert wire["neverDefer"] == sorted(JOB_TOOLS["kirocrew"])

    @pytest.mark.parametrize("value", ["", "kirocrew-core", "my-server"])
    def test_an_operators_own_never_defer_list_is_the_whole_list(self, monkeypatch, value):
        """``ASBX_KIRO_MANDATORY_MCPS`` in the gateway's environment, even empty,
        is the operator deciding what stays direct: Crew adds no tool beside it."""
        monkeypatch.setenv(MANDATORY_MCPS_ENV, value)
        spec = {"tools": ["tool_search", "@kirocrew-core"]}
        wire = self._caps(monkeypatch, spec, agent="kirocrew")
        assert wire == {"enabled": True, "minPct": 5, "minTokens": 50_000}

    def test_an_operators_list_does_not_take_a_loaderless_spec_s_tools_away(self, monkeypatch):
        """Without the loader a deferred tool is unreachable, so that list is not
        the operator's to empty."""
        monkeypatch.setenv(MANDATORY_MCPS_ENV, "")
        wire = self._caps(monkeypatch, {"tools": ["@srv/one"]}, agent="kirocrew")
        assert wire["neverDefer"] == ["srv::one"]

    def test_the_declaration_changes_one_key_of_the_handshake(self, monkeypatch):
        """The list only says "do not defer". Everything that decides what a session
        may call (the spec's ``tools``, ``excludedTools`` and grants, which travel at
        ``session/new``, and Crew's own gate) is untouched: the same spec under an
        agent with a row and under one without puts the same handshake on the wire,
        but for ``neverDefer``."""
        spec = {
            "tools": ["tool_search", "@kirocrew-core"],
            "excludedTools": ["@kirocrew-core/spawn_run"],
        }
        before = json.dumps(spec, sort_keys=True)
        declared = self._caps(monkeypatch, spec, agent="kirocrew", whole=True)
        undeclared = self._caps(monkeypatch, spec, agent="my-own-agent", whole=True)
        assert json.dumps(spec, sort_keys=True) == before
        listed = declared["_meta"]["kiro"]["settings"]["toolSearch"].pop("neverDefer")
        assert listed == sorted(JOB_TOOLS["kirocrew"])
        assert declared == undeclared

    @pytest.mark.parametrize("operator_list", [None, ""], ids=["none", "operator-list"])
    @pytest.mark.parametrize("loader", [True, False], ids=["loader", "no-loader"])
    def test_a_desktop_chat_s_process_keeps_its_tools_loaded(
        self, monkeypatch, loader, operator_list
    ):
        """Only the desktop agent's chat: every other key sends what it sent before."""
        from kiro_crew.acp import runtime_spawn_launch

        if operator_list is not None:
            monkeypatch.setenv(MANDATORY_MCPS_ENV, operator_list)
        spec = {"tools": ["@kirocrew-core", "@kirocrew-computer", *["tool_search"] * loader]}
        other = self._caps(monkeypatch, spec, agent="kirocrew").get("neverDefer", [])
        monkeypatch.setattr(runtime_spawn_launch, "is_desktop_chat_key", lambda _key: True)
        mine = self._caps(monkeypatch, spec, agent="kirocrew").get("neverDefer", [])
        added = set() if operator_list is not None else set(DESKTOP_CHAT_TOOLS)
        assert set(mine) == set(other) | added
        assert not set(other) & set(DESKTOP_CHAT_TOOLS)

    def test_a_desktop_chat_lists_only_what_its_spec_mounts(self, monkeypatch):
        from kiro_crew.acp import runtime_spawn_launch

        monkeypatch.setattr(runtime_spawn_launch, "is_desktop_chat_key", lambda _key: True)
        wire = self._caps(monkeypatch, {"tools": ["tool_search", "@srv/one"]}, agent="kirocrew")
        assert "neverDefer" not in wire

    def test_an_unreadable_spec_lists_nothing(self, monkeypatch):
        wire = self._caps(monkeypatch, None)
        assert wire["enabled"] is False
        assert wire["neverDefer"] == []


class TestHandshakeCodeIntelligence:
    """KAS creates a session's ``code`` tool only when ``initialize`` enables
    ``codeIntelligence``, so every KAS handshake must still carry it after the
    spawn fills the rest of the settings channel."""

    _ON = {"enabled": True}

    @pytest.fixture(autouse=True)
    def _private_kiro_home(self, tmp_path, _floor_monkeypatch):
        """A private kiro home and workspace: no developer's own ``cli.json`` is read."""
        self._global_cli = tmp_path / "kiro" / "settings" / "cli.json"
        self._work = tmp_path / "work"
        self._global_cli.parent.mkdir(parents=True)
        (self._work / ".kiro" / "settings").mkdir(parents=True)
        _floor_monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))

    def _caps(self, monkeypatch, *, tool_search, telemetry_on=True):
        from kiro_crew.acp import kas_secret_storage, runtime_spawn_launch

        monkeypatch.delenv(MANDATORY_MCPS_ENV, raising=False)
        monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
        monkeypatch.setattr(runtime_spawn_launch, "_known_server_tool_names", {}.get, raising=False)
        monkeypatch.setattr(
            "kiro_crew.acp.kas_cli_settings._warn_opt_out_unconfirmed", lambda: None
        )
        rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
        rt._agent_env_override = {}
        rt._kas_telemetry_override = telemetry_on
        rt._work_dir = self._work
        rt._tool_search = ToolSearchSettings(True, 5, 50_000) if tool_search else None
        rt._projected_spawn_spec = lambda: {"tools": ["tool_search", "@kirocrew-core"]}
        return asyncio.run(runtime_spawn_launch._handshake_client_capabilities(rt))

    @pytest.mark.parametrize("telemetry_on", [True, False])
    def test_tool_search_off_still_enables_code_intelligence(self, monkeypatch, telemetry_on):
        kiro = self._caps(monkeypatch, tool_search=False, telemetry_on=telemetry_on)["_meta"][
            "kiro"
        ]
        # The handshake states background jobs on; each session start states its own.
        assert kiro["settings"] == {
            "codeIntelligence": self._ON,
            "knowledge": self._ON,
            "universalBackgroundTool": {"enabled": True, "autoMoveToBackground": True},
        }
        assert kiro["telemetryEnabled"] is telemetry_on
        assert kiro["openExternalUrl"] is True
        assert kiro["userInput"] is True

    @pytest.mark.parametrize("telemetry_on", [True, False])
    def test_tool_search_on_keeps_code_intelligence_beside_it(self, monkeypatch, telemetry_on):
        kiro = self._caps(monkeypatch, tool_search=True, telemetry_on=telemetry_on)["_meta"]["kiro"]
        assert set(kiro["settings"]) == {
            "codeIntelligence",
            "knowledge",
            "toolSearch",
            "universalBackgroundTool",
        }
        assert kiro["settings"]["codeIntelligence"] == self._ON
        assert kiro["settings"]["toolSearch"]["enabled"] is True
        assert kiro["telemetryEnabled"] is telemetry_on
        assert kiro["openExternalUrl"] is True
        assert kiro["userInput"] is True

    @pytest.mark.parametrize("tool_search", [False, True])
    @pytest.mark.parametrize(
        ("global_value", "workspace_value", "enabled"),
        [(False, None, False), (False, True, True), (None, False, False), (False, "no", False)],
    )
    def test_kiro_cli_enable_code_intelligence_decides_it(
        self, monkeypatch, tool_search, global_value, workspace_value, enabled
    ):
        """kiro-cli's ``chat.enableCodeIntelligence``, the workspace file winning."""
        for path, value in (
            (self._global_cli, global_value),
            (self._work / ".kiro" / "settings" / "cli.json", workspace_value),
        ):
            if value is not None:
                path.write_text(json.dumps({"chat.enableCodeIntelligence": value}))
        kiro = self._caps(monkeypatch, tool_search=tool_search)["_meta"]["kiro"]
        assert kiro["settings"]["codeIntelligence"] == {"enabled": enabled}
        assert ("toolSearch" in kiro["settings"]) is tool_search

    @pytest.mark.parametrize("tool_search", [False, True])
    @pytest.mark.parametrize(
        ("global_value", "workspace_value", "enabled"),
        [
            (None, None, True),
            (False, None, False),
            (False, True, True),
            (None, False, False),
            (False, "no", False),
        ],
    )
    def test_kiro_cli_enable_knowledge_decides_it(
        self, monkeypatch, tool_search, global_value, workspace_value, enabled
    ):
        """kiro-cli's ``chat.enableKnowledge``, the workspace file winning; unset is on."""
        for path, value in (
            (self._global_cli, global_value),
            (self._work / ".kiro" / "settings" / "cli.json", workspace_value),
        ):
            if value is not None:
                path.write_text(json.dumps({"chat.enableKnowledge": value}))
        kiro = self._caps(monkeypatch, tool_search=tool_search)["_meta"]["kiro"]
        assert kiro["settings"]["knowledge"] == {"enabled": enabled}
        # Each setting reads its own key: knowledge off leaves code intelligence on.
        assert kiro["settings"]["codeIntelligence"] == self._ON


class TestKnownServerToolNames:
    def test_a_crew_server_is_never_imported_into_the_gateway(self, monkeypatch):
        """Its declaration module sits in an agent-writable package, so the
        handshake reads the probe cache and imports nothing."""
        from kiro_crew import mcp_discovery
        from kiro_crew.acp.runtime_spawn_launch import _known_server_tool_names

        reads: list[str] = []

        def record(name, *_a, **_k):
            reads.append(name)
            return ["declared_tool"]

        # Through the facade only: it is the one import path the handshake has.
        monkeypatch.setattr(mcp_discovery, "_managed_tools_in_process", record)
        monkeypatch.setattr(
            mcp_discovery, "_get_cached", lambda name: ("unknown", [], "", 0.0, "handshake")
        )
        assert _known_server_tool_names("kirocrew-guide") is None
        assert reads == []

    def test_an_unknown_server_answers_none(self):
        from kiro_crew.acp.runtime_spawn_launch import _known_server_tool_names

        assert _known_server_tool_names("no-such-server-for-this-test") is None

    def test_a_third_party_server_answers_from_the_probe_cache(self, monkeypatch):
        from kiro_crew import mcp_discovery
        from kiro_crew.acp.runtime_spawn_launch import _known_server_tool_names

        monkeypatch.setattr(
            mcp_discovery,
            "_get_cached",
            lambda name: ("outdated", ["a", "b"], "", 0.0, "handshake"),
        )
        assert _known_server_tool_names("third-party") == ["a", "b"]


class TestWithClientMetaSettings:
    def test_fills_the_channel_and_keeps_the_declaration(self):
        out = with_client_meta_settings(KAS_CLIENT_CAPABILITIES, {"toolSearch": {"enabled": True}})
        assert out["_meta"]["kiro"]["settings"] == {
            "codeIntelligence": {"enabled": True},
            "knowledge": {"enabled": True},
            "toolSearch": {"enabled": True},
        }
        assert {k: v for k, v in out.items() if k != "_meta"} == {
            k: v for k, v in KAS_CLIENT_CAPABILITIES.items() if k != "_meta"
        }

    def test_never_mutates_the_shared_constant(self):
        before = json.dumps(KAS_CLIENT_CAPABILITIES, sort_keys=True)
        with_client_meta_settings(KAS_CLIENT_CAPABILITIES, {"toolSearch": {"enabled": True}})
        assert json.dumps(KAS_CLIENT_CAPABILITIES, sort_keys=True) == before
        assert KAS_CLIENT_CAPABILITIES["_meta"]["kiro"]["settings"] == {
            "codeIntelligence": {"enabled": True},
            "knowledge": {"enabled": True},
        }

    def test_empty_settings_is_an_equal_copy(self):
        out = with_client_meta_settings(KAS_CLIENT_CAPABILITIES, {})
        assert out == KAS_CLIENT_CAPABILITIES
        assert out is not KAS_CLIENT_CAPABILITIES

    def test_existing_settings_survive_and_new_keys_win(self):
        base = {"_meta": {"kiro": {"settings": {"a": 1, "toolSearch": {"enabled": False}}}}}
        out = with_client_meta_settings(base, {"toolSearch": {"enabled": True}})
        assert out["_meta"]["kiro"]["settings"] == {"a": 1, "toolSearch": {"enabled": True}}


# ── the membership sets (harness-parity H6) ──


class TestMembership:
    def test_the_two_channels_are_disjoint_and_known(self):
        assert ACP_BACKENDS_TOOL_SEARCH_OVERLAY <= ACP_BACKENDS_KNOWN
        assert ACP_BACKENDS_CLIENT_META_SETTINGS <= ACP_BACKENDS_KNOWN
        assert not (ACP_BACKENDS_TOOL_SEARCH_OVERLAY & ACP_BACKENDS_CLIENT_META_SETTINGS)

    def test_the_overlay_is_narrower_than_the_kiro_family(self):
        """KAS is in the kiro family but never reads the Tool Search overlay."""
        assert ACP_BACKENDS_TOOL_SEARCH_OVERLAY < ACP_BACKENDS_KIRO_FAMILY
        assert ACP_BACKEND_KIRO in ACP_BACKENDS_TOOL_SEARCH_OVERLAY
        assert ACP_BACKEND_KAS not in ACP_BACKENDS_TOOL_SEARCH_OVERLAY
        assert ACP_BACKEND_KAS in ACP_BACKENDS_CLIENT_META_SETTINGS

    @pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
    def test_every_harness_answers_from_the_table(self, backend):
        try:
            harness = harness_for(backend)
        except ValueError:
            pytest.skip("no shared-process harness for this backend")
        assert harness.client_meta_settings is (backend in ACP_BACKENDS_CLIENT_META_SETTINGS)


# ── the provider side ──


def _build_provider(backend: str, **kwargs) -> AcpProvider:
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=backend, **kwargs)
    provider._client = MagicMock()
    provider._client.backend = backend
    return provider


class TestProviderChannels:
    def test_kas_does_not_write_the_overlay_file(self, tmp_path):
        provider = _build_provider(ACP_BACKEND_KAS)
        provider._client._work_dir = tmp_path
        provider._tool_search = True
        provider._apply_tool_search_overlay()
        assert not (tmp_path / ".kiro" / "settings" / "cli.json").exists()

    def test_kiro_still_writes_the_overlay_file(self, tmp_path):
        provider = _build_provider(ACP_BACKEND_KIRO)
        provider._client._work_dir = tmp_path
        provider._tool_search = True
        provider._apply_tool_search_overlay()
        data = json.loads(
            (tmp_path / ".kiro" / "settings" / "cli.json").read_text(encoding="utf-8")
        )
        assert data["toolSearch.enabled"] is True

    def test_resolved_settings_carry_the_configured_values(self):
        provider = _build_provider(ACP_BACKEND_KAS, tool_search=True)
        provider._tool_search_min_pct = 12
        provider._tool_search_min_tokens = 4000
        assert provider._tool_search_settings() == ToolSearchSettings(True, 12, 4000)

    def test_no_toggle_resolves_to_none(self):
        provider = _build_provider(ACP_BACKEND_KAS)
        provider._tool_search = None
        assert provider._tool_search_settings() is None

    @pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_CODEX])
    def test_the_runtime_is_handed_the_resolved_settings(self, backend, monkeypatch):
        """Whatever the backend, the runtime gets the operator's choice; IT decides
        per host whether the handshake carries it."""
        captured: dict = {}

        class _Runtime:
            def __init__(self, **kwargs):
                captured.update(kwargs)
                raise _Stop

        class _Stop(Exception):
            pass

        monkeypatch.setattr("kiro_crew.providers.acp.AcpRuntime", _Runtime)
        provider = _build_provider(backend, tool_search=True)
        provider._client._work_dir = MagicMock()
        provider._client._agent = "kirocrew"
        provider._client._resume_session_id = ""

        async def run():
            with pytest.raises(_Stop):
                await provider._start_kiro_runtime_impl({}, {})

        asyncio.run(run())
        assert captured.get("tool_search") == ToolSearchSettings(
            True, TOOL_SEARCH_DEFAULT_MIN_PCT, TOOL_SEARCH_DEFAULT_MIN_TOKENS
        )

    def test_the_resume_respawn_carries_the_same_settings(self):
        """A runtime that dies during resume is respawned WITH the wire settings.

        On KAS the setting travels only through this constructor argument, so a
        fallback spawn without it would run the replayed session with Tool Search
        silently off for its whole life.
        """
        provider = _build_provider(ACP_BACKEND_KAS, tool_search=True)
        provider._client._work_dir = "/tmp/ws"
        provider._client._agent = "kirocrew"
        provider._client._sandbox_mode = "auto"
        provider._client._extra_env = {}
        provider._client._mcp_gateway_overlay = None
        provider._client._mcp_gateway_socket = None
        provider._client._model = "auto"
        provider._client._resume_session_id = "old-sess"

        dead = MagicMock()
        dead.pid = 1
        dead.spawn = AsyncMock()
        dead.is_alive = MagicMock(return_value=False)
        dead.kill = AsyncMock()
        dead.load_session = AsyncMock(side_effect=RuntimeError("load failed"))
        dead.saw_not_logged_in = MagicMock(return_value=False)
        fresh_handle = MagicMock()
        fresh_handle.session_id = "fresh"
        fresh_handle.set_model = AsyncMock()
        fresh_handle.store_session_config = MagicMock()
        fresh = MagicMock()
        fresh.pid = 2
        fresh.spawn = AsyncMock()
        fresh.is_alive = MagicMock(return_value=True)
        fresh.create_session = AsyncMock(return_value=fresh_handle)
        fresh.saw_not_logged_in = MagicMock(return_value=False)
        runtimes = iter([dead, fresh])
        constructions: list[dict] = []

        def build(**kw):
            constructions.append(kw)
            return next(runtimes)

        with (
            patch("kiro_crew.providers.acp.AcpRuntime", side_effect=build),
            patch(
                "kiro_crew.providers.acp.AcpSessionProvider",
                side_effect=lambda handle, runtime, **kw: MagicMock(
                    _handle=handle, _runtime=runtime, resumed=False
                ),
            ),
            patch("pathlib.Path.exists", return_value=True),
        ):
            asyncio.run(provider._start_kiro_runtime())

        assert len(constructions) == 2, "the resume fallback did not respawn"
        expected = ToolSearchSettings(
            True, TOOL_SEARCH_DEFAULT_MIN_PCT, TOOL_SEARCH_DEFAULT_MIN_TOKENS
        )
        assert [c.get("tool_search") for c in constructions] == [expected, expected]


class TestEveryKasCapableConstructorThreadsTheSetting:
    def test_companion_runtime_kwargs_mirror_the_parent_setting(self):
        from kiro_crew.session_allocation import _collect_parent_runtime_kwargs

        settings = ToolSearchSettings(True, 5, 50_000)
        provider = MagicMock()
        provider._client = MagicMock(
            _sandbox_mode="auto",
            _extra_env={},
            _mcp_gateway_overlay=None,
            _mcp_gateway_socket=None,
            backend=ACP_BACKEND_KAS,
        )
        provider.client = provider._client
        provider.tool_search_settings = settings
        owner = MagicMock()
        owner.get_provider = MagicMock(return_value=provider)
        assert _collect_parent_runtime_kwargs(owner, "parent")["tool_search"] == settings

    def test_the_capability_is_declared_on_the_provider_contract(self):
        """H14: read off ``LLMProvider``, never probed for a private name. The base
        answers None; the ACP provider answers its resolved settings."""
        from kiro_crew.providers.base import LLMProvider

        assert "tool_search_settings" in vars(LLMProvider)
        assert isinstance(vars(LLMProvider)["tool_search_settings"], property)
        provider = _build_provider(ACP_BACKEND_KAS, tool_search=True)
        assert provider.tool_search_settings == ToolSearchSettings(
            True, TOOL_SEARCH_DEFAULT_MIN_PCT, TOOL_SEARCH_DEFAULT_MIN_TOKENS
        )
        provider._tool_search = None
        assert provider.tool_search_settings is None

    def test_companion_runtime_kwargs_stay_silent_without_a_toggle(self):
        from kiro_crew.session_allocation import _collect_parent_runtime_kwargs

        provider = MagicMock()
        provider._client = MagicMock(backend=ACP_BACKEND_KAS)
        provider.client = provider._client
        provider.tool_search_settings = None
        owner = MagicMock()
        owner.get_provider = MagicMock(return_value=provider)
        assert "tool_search" not in _collect_parent_runtime_kwargs(owner, "parent")

    def test_the_background_runtime_is_built_with_the_setting(self):
        """Source-level pin: the background runtime constructor names the kwarg,
        derived from the same ``agent.tool_search*`` config as the foreground."""
        import inspect

        from kiro_crew import session_background

        source = inspect.getsource(session_background)
        assert "tool_search=ToolSearchSettings.from_config(" in source


class TestProjectedSpawnSpecRead:
    def test_the_managed_default_is_materialized_before_it_is_read(self, monkeypatch):
        """A checkout that skipped setup has no managed spec yet; reading it as
        absent would decide "no loader" for the process while the projection,
        moments later, materializes a spec that grants one."""
        from kiro_crew.acp import kas_agents as kas_agents_mod
        from kiro_crew.acp import runtime as runtime_mod

        calls: list[str] = []
        monkeypatch.setattr(
            runtime_mod,
            "ensure_agent_materialized",
            lambda agent: calls.append(f"materialize:{agent}"),
        )
        monkeypatch.setattr(
            kas_agents_mod,
            "load_agent_spec",
            lambda agents_dir, agent, **_kw: (
                calls.append(f"load:{agent}"),
                {"tools": ["tool_search"]},
            )[1],
        )
        rt = object.__new__(AcpRuntime)
        rt._agent = "kirocrew"
        rt._derived_spec_snapshot = None
        assert rt._projected_spawn_spec() == {"tools": ["tool_search"]}
        assert calls == ["materialize:kirocrew", "load:kirocrew"]

    def test_a_derived_snapshot_is_used_without_any_read(self, monkeypatch):
        from types import SimpleNamespace

        from kiro_crew.acp import kas_agents as kas_agents_mod
        from kiro_crew.acp import runtime as runtime_mod

        monkeypatch.setattr(
            runtime_mod,
            "ensure_agent_materialized",
            lambda agent: (_ for _ in ()).throw(AssertionError("must not materialize")),
        )
        monkeypatch.setattr(
            kas_agents_mod,
            "load_agent_spec",
            lambda *a: (_ for _ in ()).throw(AssertionError("must not read")),
        )
        rt = object.__new__(AcpRuntime)
        rt._agent = "kirocrew-worker"
        rt._derived_spec_snapshot = SimpleNamespace(spec={"tools": ["fs_read"]})
        assert rt._projected_spawn_spec() == {"tools": ["fs_read"]}

    def test_an_unreadable_spec_grants_nothing(self, monkeypatch):
        from kiro_crew.acp import kas_agents as kas_agents_mod
        from kiro_crew.acp import runtime as runtime_mod

        monkeypatch.setattr(runtime_mod, "ensure_agent_materialized", lambda agent: None)
        monkeypatch.setattr(
            kas_agents_mod,
            "load_agent_spec",
            lambda *a, **_kw: (_ for _ in ()).throw(FileNotFoundError("gone")),
        )
        rt = object.__new__(AcpRuntime)
        rt._agent = "kirocrew"
        rt._derived_spec_snapshot = None
        assert rt._projected_spawn_spec() is None
        assert spec_grants_tool_search(None) is False

    def test_a_bot_workers_process_reads_the_spec_its_session_runs(self, tmp_path, monkeypatch):
        """The stock worker grants the loader; the Bot's own file excludes it. A
        process started for the Bot's worker session is decided on the merged
        spec that session runs, so it does not turn deferral on for a session the
        loader check then refuses. A process other sessions run on keeps the stock
        spec."""
        from types import SimpleNamespace

        from kiro_crew import mate_worker
        from kiro_crew.acp import kas_agents as kas_agents_mod
        from kiro_crew.acp import runtime as runtime_mod
        from kiro_crew.acp.harness.kas import mate_worker_projection
        from kiro_crew.config import paths

        worker = mate_worker.MATE_WORKER_AGENT
        stock = {"name": worker, "prompt": "You are the worker.", "tools": ["*"]}
        bot = {"name": "pixel", "prompt": "", "excludedTools": ["tool_search"]}
        mates = tmp_path / "mates"
        mates.mkdir()
        (mates / "pixel.json").write_text(json.dumps(bot), encoding="utf-8")
        monkeypatch.setattr(runtime_mod, "ensure_agent_materialized", lambda agent: None)
        # One loader reads both the stock worker and the Bot's own file.
        monkeypatch.setattr(
            kas_agents_mod,
            "load_agent_spec",
            lambda _dir, agent_id, *a, **_kw: dict(bot if agent_id == "pixel" else stock),
        )
        monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
        monkeypatch.setattr(
            mate_worker, "mate_file_for_member", lambda member_id, config=None: "pixel"
        )
        monkeypatch.setattr(
            "kiro_crew.execution_context.read_session_execution",
            lambda key: SimpleNamespace(member_id="pixel"),
        )
        assert spec_grants_tool_search(stock) is True
        assert (
            spec_grants_tool_search(mate_worker_projection(dict(stock), tmp_path, "w-1")) is False
        )
        rt = object.__new__(AcpRuntime)
        rt._agent = worker
        rt._derived_spec_snapshot = None
        rt._work_dir = tmp_path
        rt._founder_session_key = "w-1"
        rt._founder_hosts_other_sessions = False
        assert spec_grants_tool_search(rt._projected_spawn_spec()) is False
        rt._founder_hosts_other_sessions = True
        assert spec_grants_tool_search(rt._projected_spawn_spec()) is True


# ── the process-wide decision vs a later session's agent ──


def _bare_runtime(*, agent: str, wire: dict) -> AcpRuntime:
    rt = object.__new__(AcpRuntime)
    rt._agent = agent
    rt._tool_search_wire = wire
    return rt


class TestLoaderReachabilityOnSharedProcess:
    ON = {"toolSearch": {"enabled": True, "minPct": 5, "minTokens": 50_000}}
    OFF = {"toolSearch": {"enabled": False, "minPct": 5, "minTokens": 50_000}}

    @pytest.mark.parametrize(
        ("wire", "agents", "refused"),
        [
            pytest.param(
                ON,
                [{"id": "worker", "tools": ["fs_read"]}],
                True,
                id="a_different_agent_without_the_loader_is_refused",
            ),
            pytest.param(
                ON,
                [{"id": "worker", "tools": ["tool_search"]}],
                False,
                id="a_different_agent_with_the_loader_passes",
            ),
            pytest.param(
                ON,
                [{"id": "worker", "tools": ["fs_read"]}, {"id": "helper", "tools": ["*"]}],
                True,
                id="a_registered_sub_agent_lends_the_session_no_loader",
            ),
            pytest.param(
                OFF,
                [{"id": "worker", "tools": []}],
                False,
                id="nothing_is_refused_when_deferral_is_off_or_unsent-off",
            ),
            pytest.param(
                {},
                [{"id": "worker", "tools": []}],
                False,
                id="nothing_is_refused_when_deferral_is_off_or_unsent-unsent",
            ),
            pytest.param(ON, None, False, id="a_host_with_no_projection_is_never_refused"),
            pytest.param(
                ON,
                [{"id": "worker", "tools": [], "mcpServers": {"x": {"command": "x"}}}],
                True,
                id="an_agent_that_still_mounts_a_server_is_refused",
            ),
        ],
    )
    def test_a_later_agent_on_the_shared_process(self, wire, agents, refused):
        rt = _bare_runtime(agent="kirocrew", wire=wire)
        if refused:
            with pytest.raises(AcpToolSurfaceBindingError, match="worker"):
                rt._refuse_if_loader_unreachable("worker", agents)
        else:
            assert rt._refuse_if_loader_unreachable("worker", agents) is None

    @pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
    def test_an_agent_with_no_tool_has_nothing_to_defer_with_the_fabric_on(self, request, fabric):
        """With the runtime fabric on an entry granting no tool, no server and no grant
        starts on a deferring process. Off, main's answer: refused, and the caller gives
        the session a runtime of its own."""
        if fabric:
            request.getfixturevalue("runtime_fabric_on")
        else:
            request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
        rt = _bare_runtime(agent="kirocrew", wire=self.ON)
        for agent in ("worker", "kirocrew"):
            entry = [{"id": agent, "tools": []}]
            if fabric:
                assert rt._refuse_if_loader_unreachable(agent, entry) is None
            else:
                with pytest.raises(AcpToolSurfaceBindingError, match=agent):
                    rt._refuse_if_loader_unreachable(agent, entry)

    def test_the_refusal_is_the_binding_error_the_run_runtime_caller_handles(self):
        """Callers that already fall back to a dedicated runtime on a workspace
        binding refusal must take this refusal the same way."""
        assert issubclass(AcpToolSurfaceBindingError, AcpWorkspaceBindingError)

    def test_the_spawn_agent_is_judged_on_its_projection_too(self):
        """The process decision was made from the spec as it stood at spawn; a later
        projection of the SAME agent that has since lost the grant would run
        deferred with no loader, so the name buys no bypass."""
        rt = _bare_runtime(agent="kirocrew", wire=self.ON)
        with pytest.raises(AcpToolSurfaceBindingError):
            rt._refuse_if_loader_unreachable("kirocrew", [{"id": "kirocrew", "tools": ["fs_read"]}])
        # The unchanged spec, as projected (possibly widened), passes.
        rt._refuse_if_loader_unreachable(
            "kirocrew", [{"id": "kirocrew", "tools": ["tool_search", "@kirocrew-dashboard"]}]
        )

    def test_the_projection_seam_itself_refuses_so_both_start_paths_are_covered(self):
        """``create_session`` and ``load_session`` both take their payload from
        ``_kas_custom_agents``; judging it there is what makes a resumed session
        on a deferral-enabled process as safe as a new one."""
        from kiro_crew.acp.harness.base import SessionExtras

        rt = _bare_runtime(agent="kirocrew", wire=self.ON)
        rt._mcp_gateway_overlay = None
        rt._work_dir = None
        harness = MagicMock()
        harness.session_extras = AsyncMock(
            return_value=SessionExtras(custom_agents=[{"id": "worker", "tools": ["fs_read"]}])
        )
        rt._harness_resolved = harness
        with pytest.raises(AcpToolSurfaceBindingError):
            asyncio.run(rt._kas_custom_agents("worker"))
        harness.session_extras = AsyncMock(
            return_value=SessionExtras(custom_agents=[{"id": "worker", "tools": ["tool_search"]}])
        )
        extras = asyncio.run(rt._kas_custom_agents("worker"))
        assert extras.custom_agents == [{"id": "worker", "tools": ["tool_search"]}]
