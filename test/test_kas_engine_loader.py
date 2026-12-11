"""KAS: a spec that names no ``tool_search`` defers its MCP tools behind the engine's own loader.

KAS gives every session ``load_resource``, ``tool_load`` and ``tool_call`` itself,
and only ``excludedTools`` can take them away. These tests pin Crew's side: which
spec may defer (the predicate, the engine version, the operator's list, sub-agent
targets), what stays loaded when it does (one-by-one picks, the still-starting
wait, Connection servers, job tools), and the session refusal on a process that
defers.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.acp import kas_engine_loader
from kiro_crew.acp.harness._common import MANDATORY_MCPS_ENV
from kiro_crew.acp.runtime import AcpRuntime, AcpToolSurfaceBindingError
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import (
    ToolSearchSettings,
    engine_loader_never_defer_ids,
    kas_engine_loader_survives,
)

#: What KAS's own tool filter did with each ``excludedTools`` entry, run from the
#: engine bundles 0.66.104 and 0.66.157 (the same answer on both; ``[`` is a literal
#: character to the engine, not a class): True when every
#: loader tool was left in the session's list. The entry is the spec's; the
#: engine was handed :func:`kas_engine_loader.kas_exclusions` of it.
ENGINE_TABLE = [
    ([], True),
    (["read"], False),
    (["@builtin"], False),
    (["@mcp-disclosure"], False),
    (["tool_*"], False),
    (["tool_call"], False),
    (["tool_load"], False),
    (["load_resource"], False),
    (["load_*"], False),
    (["*"], False),
    (["@*"], True),
    (["@mcp"], True),
    (["fs_read"], True),
    (["fs_write"], True),
    (["execute_bash"], True),
    (["@a/z"], True),
    (["?ead"], False),
    (["@builtin/*"], True),
    (["read_file"], True),
    (["@a"], True),
    (["tool_search"], True),
    (["@kirocrew-core"], True),
    (["t??l_call"], False),
    (["*_call"], False),
    (["@*/*"], True),
    (["@builtin*"], False),
    (["shell"], True),
    (["use_aws"], True),
    (["web_fetch"], True),
    (["@mcp*"], False),
    (["READ"], True),
    (["tool_[c]all"], True),
    (["tool_[a-z]*"], True),
    (["[r]ead"], True),
    (["@builtin[*]"], True),
]

#: The servers the probe cache answers for in the handshake tests.
_TOOLS = {
    "srv": ["one", "two", "three"],
    "linear": ["get_issue", "list_issues"],
    "kirocrew-core": ["mcp_server_wait", "memory_recall", "spawn_run"],
}


@pytest.mark.parametrize(
    ("excluded", "survives"), ENGINE_TABLE, ids=[str(e) for e, _ in ENGINE_TABLE]
)
def test_the_predicate_answers_as_the_engine_s_own_filter(excluded, survives):
    projected = kas_engine_loader.kas_exclusions({"excludedTools": excluded})
    assert kas_engine_loader_survives(projected) is survives
    assert kas_engine_loader.spec_keeps_engine_loader({"excludedTools": excluded}) is survives


def test_a_spec_with_no_exclusions_keeps_the_loader():
    assert kas_engine_loader_survives(None) is True
    assert kas_engine_loader.spec_keeps_engine_loader({"tools": ["@srv"]}) is True
    assert kas_engine_loader.spec_keeps_engine_loader(None) is False


@pytest.mark.parametrize(
    ("version", "gives"),
    [
        ("0.66.157-node22.23.4", True),
        ("0.66.104", True),
        ("0.66.103", False),
        ("", False),
        ("not-a-version", False),
    ],
)
def test_the_engine_version_gate(version, gives):
    class Bundle:
        bundle_engine_version = version
        relay_engine_version = ""

    class Relay:
        bundle_engine_version = ""
        relay_engine_version = version

    assert kas_engine_loader.engine_gives_loader(Bundle()) is gives
    assert kas_engine_loader.engine_gives_loader(Relay()) is gives
    assert kas_engine_loader.engine_gives_loader(object()) is False


@pytest.mark.parametrize(
    ("permissions", "denies"),
    [
        (None, False),
        ([{"capability": "mcp", "effect": "deny", "match": ["*"]}], True),
        ({"rules": [{"capability": "all", "effect": "deny"}]}, True),
        ({"rules": [{"capability": "mcp", "effect": "ask", "match": ["linear/*"]}]}, False),
        ([{"capability": "shell", "effect": "deny"}], False),
        ([{"capability": "mcp", "effect": "allow"}], False),
        ({"rules": "garbled"}, True),
        (["garbled"], True),
    ],
)
def test_a_capability_deny_on_mcp_keeps_every_tool_loaded(permissions, denies):
    """A pinned tool such a rule denies is hidden by the engine; a deferred one is
    still listed in the loader's catalogue. Until a refused call is shown, such a spec
    keeps today's pinning."""
    spec = (
        {"tools": ["@srv"]}
        if permissions is None
        else {"tools": ["@srv"], "permissions": permissions}
    )
    assert kas_engine_loader.denies_mcp(spec) is denies


class TestWhatStaysLoaded:
    def test_a_tool_named_one_by_one_stays_loaded(self):
        """The owner's answer 2: a pick the author made (``@server/tool``) stays loaded;
        a whole-server grant and a glob defer."""
        spec = {"tools": ["read", "@srv", "@other/pick", "@glob/read_*", "@builtin", "@builtin/x"]}
        assert engine_loader_never_defer_ids(spec, _TOOLS.get) == ["other::pick"]

    def test_the_still_starting_wait_stays_loaded(self):
        spec = {"tools": ["@kirocrew-core", "@srv"]}
        assert engine_loader_never_defer_ids(spec, _TOOLS.get) == ["kirocrew-core::mcp_server_wait"]

    def test_a_connection_server_stays_loaded_whole(self):
        """The owner's answer 1: until a Connection tool called through the loader
        stops being refused, every granted tool of a Connection server stays loaded."""
        spec = {"tools": ["@linear", "@srv"]}
        got = engine_loader_never_defer_ids(spec, _TOOLS.get, connection_servers={"linear"})
        assert got == ["linear::get_issue", "linear::list_issues"]
        assert engine_loader_never_defer_ids(spec, _TOOLS.get) == []

    def test_crew_s_added_servers_stay_behind_the_loader(self):
        spec = {"tools": ["@kirocrew-core", "@kirocrew-core/memory_recall"]}
        got = engine_loader_never_defer_ids(
            spec, _TOOLS.get, connection_servers={"kirocrew-core"}, added_servers={"kirocrew-core"}
        )
        assert got == ["kirocrew-core::mcp_server_wait", "kirocrew-core::memory_recall"]


class TestConnectionServers:
    def test_the_projection_s_own_test_names_them(self, monkeypatch):
        from kiro_crew.acp import kas_env_launch

        def slug(name, entry, backend):
            assert backend == ACP_BACKEND_KAS
            if name == "broken":
                raise RuntimeError("config unreadable")
            return "linear" if name == "linear" else ""

        monkeypatch.setattr(kas_env_launch, "crew_connection_slug", slug)
        spec = {"mcpServers": {"linear": {"url": "u"}, "srv": {}, "broken": {}, "bad": "x"}}
        # A server the test cannot answer for stays loaded, as a Connection would.
        assert kas_engine_loader.connection_servers(spec, ACP_BACKEND_KAS) == {"linear", "broken"}
        assert kas_engine_loader.connection_servers({}, ACP_BACKEND_KAS) == frozenset()


class TestSubAgentTargets:
    def _patch(self, monkeypatch, targets):
        from kiro_crew.acp import kas_subagent_targets
        from kiro_crew.acp.harness import kas as kas_harness

        monkeypatch.setattr(
            kas_subagent_targets,
            "_target_names",
            lambda parent, globs, work_dir: (list(targets), set(targets), {}),
        )

        def resolve(agents_dir, name, work_dir):
            if targets[name] is None:
                raise OSError("unreadable")
            return (targets[name],)

        monkeypatch.setattr(kas_harness, "resolve_projected_spec", resolve)

    def _spec(self):
        return {"tools": ["@srv"], "toolsSettings": {"subagent": {"availableAgents": ["helper"]}}}

    def test_no_list_registers_nothing(self):
        assert kas_engine_loader.targets_keep_engine_loader("a", {"tools": ["@srv"]}, None) is True

    def test_a_target_that_keeps_the_loader_passes(self, monkeypatch):
        self._patch(monkeypatch, {"helper": {"tools": ["@srv"]}})
        assert kas_engine_loader.targets_keep_engine_loader("a", self._spec(), None) is True

    def test_a_target_that_removes_the_loader_keeps_every_tool_loaded(self, monkeypatch):
        self._patch(monkeypatch, {"helper": {"tools": ["@srv"], "excludedTools": ["@builtin"]}})
        assert kas_engine_loader.targets_keep_engine_loader("a", self._spec(), None) is False

    def test_a_target_that_denies_mcp_keeps_every_tool_loaded(self, monkeypatch):
        """The session check judges every registered entry's ``permissions`` too, so
        the spawn must, or the founder's own session is refused on every runtime."""
        deny = [{"capability": "mcp", "match": ["srv/delete_*"], "effect": "deny"}]
        self._patch(monkeypatch, {"helper": {"tools": ["@srv"], "permissions": deny}})
        assert kas_engine_loader.targets_keep_engine_loader("a", self._spec(), None) is False

    def test_an_unreadable_target_keeps_every_tool_loaded(self, monkeypatch):
        self._patch(monkeypatch, {"helper": None})
        assert kas_engine_loader.targets_keep_engine_loader("a", self._spec(), None) is False


class TestHandshake:
    """The ``initialize`` request for a spec that names no loader, on KAS."""

    @pytest.fixture(autouse=True)
    def _no_operator_list(self, _floor_monkeypatch):
        """A host that exports the operator list would decide these tests; the ones
        about it set it themselves."""
        _floor_monkeypatch.delenv(MANDATORY_MCPS_ENV, raising=False)

    def _wire(
        self, monkeypatch, spec, *, engine="0.66.157-node22.23.4", enabled=True, agent="my-agent"
    ):
        from kiro_crew.acp import kas_env_launch, kas_secret_storage, runtime_spawn_launch

        monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
        monkeypatch.setattr(runtime_spawn_launch, "_known_server_tool_names", _TOOLS.get)
        monkeypatch.setattr(
            kas_env_launch,
            "crew_connection_slug",
            lambda name, entry, backend: "linear" if name == "linear" else "",
        )
        rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
        rt._agent = agent
        rt._harness.bundle_engine_version = engine
        rt._tool_search = ToolSearchSettings(enabled, 5, 50_000)
        rt._projected_spawn_spec = lambda: spec
        caps = asyncio.run(runtime_spawn_launch._handshake_client_capabilities(rt))
        return rt, caps["_meta"]["kiro"]["settings"]["toolSearch"]

    def _hand_written_spec(self, **extra):
        return {
            "tools": ["read", "shell", "@srv", "@linear", "@other/pick", "@kirocrew-core"],
            "mcpServers": {"srv": {}, "linear": {"url": "https://example.invalid/mcp"}},
            **extra,
        }

    def test_a_spec_with_no_loader_defers_on_an_engine_that_gives_one(self, monkeypatch):
        _, wire = self._wire(monkeypatch, self._hand_written_spec())
        assert wire["enabled"] is True
        assert wire["neverDefer"] == [
            "kirocrew-core::mcp_server_wait",
            "linear::get_issue",
            "linear::list_issues",
            "other::pick",
        ]

    @pytest.mark.parametrize("excluded", [["read"], ["@builtin"], ["tool_call"]])
    def test_an_exclusion_that_removes_the_loader_keeps_every_tool_loaded(
        self, monkeypatch, excluded
    ):
        _, wire = self._wire(monkeypatch, self._hand_written_spec(excludedTools=excluded))
        assert wire["enabled"] is False
        assert "srv::one" in wire["neverDefer"]

    @pytest.mark.parametrize("engine", ["", "0.66.103"])
    def test_an_unknown_or_older_engine_keeps_every_tool_loaded(self, monkeypatch, engine):
        _, wire = self._wire(monkeypatch, self._hand_written_spec(), engine=engine)
        assert wire["enabled"] is False
        assert "srv::one" in wire["neverDefer"]

    def test_tool_search_off_keeps_every_tool_loaded(self, monkeypatch):
        _, wire = self._wire(monkeypatch, self._hand_written_spec(), enabled=False)
        assert wire["enabled"] is False
        assert "srv::one" in wire["neverDefer"]

    def test_an_operator_list_keeps_every_tool_loaded(self, monkeypatch):
        monkeypatch.setenv(MANDATORY_MCPS_ENV, "")
        _, wire = self._wire(monkeypatch, self._hand_written_spec())
        assert wire["enabled"] is False
        assert "srv::one" in wire["neverDefer"]

    def test_a_sub_agent_that_removes_the_loader_keeps_every_tool_loaded(self, monkeypatch):
        monkeypatch.setattr(
            kas_engine_loader, "targets_keep_engine_loader", lambda agent, spec, work_dir: False
        )
        _, wire = self._wire(monkeypatch, self._hand_written_spec())
        assert wire["enabled"] is False
        assert "srv::one" in wire["neverDefer"]

    def test_a_custom_agent_keeps_its_job_tools_and_defers_crew_s_servers(self, monkeypatch):
        from kiro_crew.acp import runtime_spawn_launch

        monkeypatch.setattr(
            runtime_spawn_launch, "crew_added_servers", lambda agent, spec: ("kirocrew-core",)
        )
        _, wire = self._wire(monkeypatch, self._hand_written_spec(), agent="mine")
        assert wire["enabled"] is True
        assert "kirocrew-core::spawn_run" in wire["neverDefer"]
        assert "kirocrew-core::memory_recall" not in wire["neverDefer"]
        assert "srv::one" not in wire["neverDefer"]

    def test_a_capability_deny_keeps_every_tool_loaded(self, monkeypatch):
        spec = self._hand_written_spec(permissions=[{"capability": "mcp", "effect": "deny"}])
        _, wire = self._wire(monkeypatch, spec)
        assert wire["enabled"] is False
        assert "srv::one" in wire["neverDefer"]

    def test_the_founder_s_own_session_is_not_refused(self, monkeypatch):
        """The founder's own session, projected: its loader survives on this engine and
        its pick is on the list the handshake sent."""
        rt, wire = self._wire(monkeypatch, self._hand_written_spec())
        entry = {"id": "my-agent", "tools": ["read", "@srv", "@other/pick"]}
        assert "other::pick" in wire["neverDefer"]
        assert rt._refuse_if_loader_unreachable("my-agent", [entry]) is None


class TestSessionRefusal:
    ON = {"toolSearch": {"enabled": True, "minPct": 5, "minTokens": 50_000}}

    @pytest.fixture(autouse=True)
    def _no_operator_list(self, _floor_monkeypatch):
        """A host that exports the operator list would decide these tests; the ones
        about it set it themselves."""
        _floor_monkeypatch.delenv(MANDATORY_MCPS_ENV, raising=False)

    def _rt(self, engine, never_defer=None):
        rt = object.__new__(AcpRuntime)
        rt._agent = "my-agent"
        wire = {"toolSearch": dict(self.ON["toolSearch"])}
        if never_defer is not None:
            wire["toolSearch"]["neverDefer"] = never_defer
        rt._tool_search_wire = wire
        harness = type("H", (), {"bundle_engine_version": engine, "relay_engine_version": ""})()
        rt._harness_resolved = harness
        return rt

    def test_a_session_that_keeps_the_engine_loader_passes(self):
        rt = self._rt("0.66.157")
        assert (
            rt._refuse_if_loader_unreachable("worker", [{"id": "worker", "tools": ["@srv"]}])
            is None
        )

    def test_a_session_that_removes_the_loader_is_refused(self):
        rt = self._rt("0.66.157")
        with pytest.raises(AcpToolSurfaceBindingError):
            rt._refuse_if_loader_unreachable(
                "worker", [{"id": "worker", "tools": ["@srv"], "excludedTools": ["read"]}]
            )

    def test_a_registered_sub_agent_that_removes_the_loader_refuses_the_session(self):
        rt = self._rt("0.66.157")
        batch = [
            {"id": "worker", "tools": ["@srv"]},
            {"id": "helper", "tools": ["@srv"], "excludedTools": ["@builtin"]},
        ]
        with pytest.raises(AcpToolSurfaceBindingError):
            rt._refuse_if_loader_unreachable("worker", batch)

    def test_an_engine_not_known_to_give_the_loader_refuses_as_before(self):
        rt = self._rt("")
        with pytest.raises(AcpToolSurfaceBindingError):
            rt._refuse_if_loader_unreachable("worker", [{"id": "worker", "tools": ["@srv"]}])

    def test_a_session_whose_pick_is_not_on_the_list_is_refused(self):
        """``neverDefer`` was set from another spec: a pick this session needs loaded
        is not on it, so the session gets a runtime of its own."""
        entry = {"id": "worker", "tools": ["@srv", "@srv/one"]}
        with pytest.raises(AcpToolSurfaceBindingError):
            self._rt("0.66.157", ["other::x"])._refuse_if_loader_unreachable("worker", [entry])
        assert (
            self._rt("0.66.157", ["srv::one"])._refuse_if_loader_unreachable("worker", [entry])
            is None
        )

    def test_a_session_whose_connection_tools_are_not_on_the_list_is_refused(self, monkeypatch):
        """The owner's answer 1 at session time: a Connection this session's projection
        bridged (added after the spawn, or another agent's) must be on the list."""
        from kiro_crew.acp import runtime_spawn_launch
        from kiro_crew.connections import crew_oauth_proxy

        monkeypatch.setattr(
            crew_oauth_proxy,
            "is_connection_server",
            lambda session_key, server: (session_key, server) == ("s1", "linear"),
        )
        monkeypatch.setattr(runtime_spawn_launch, "_known_server_tool_names", _TOOLS.get)
        entry = {"id": "worker", "tools": ["@srv", "@linear"], "mcpServers": {"linear": {}}}
        refuse = AcpRuntime._refuse_if_loader_unreachable
        with pytest.raises(AcpToolSurfaceBindingError):
            refuse(self._rt("0.66.157", []), "worker", [entry], "s1")
        both = ["linear::get_issue", "linear::list_issues"]
        assert refuse(self._rt("0.66.157", both), "worker", [entry], "s1") is None
        # Another session's bridge of the same name is not this session's Connection.
        assert refuse(self._rt("0.66.157", []), "worker", [entry], "s2") is None

    def test_a_session_that_denies_mcp_by_capability_is_refused(self):
        entry = {
            "id": "worker",
            "tools": ["@srv"],
            "permissions": [{"capability": "mcp", "effect": "deny"}],
        }
        with pytest.raises(AcpToolSurfaceBindingError):
            self._rt("0.66.157")._refuse_if_loader_unreachable("worker", [entry])

    def test_an_operator_list_refuses_as_before(self, monkeypatch):
        monkeypatch.setenv(MANDATORY_MCPS_ENV, "")
        with pytest.raises(AcpToolSurfaceBindingError):
            self._rt("0.66.157")._refuse_if_loader_unreachable(
                "worker", [{"id": "worker", "tools": ["@srv"]}]
            )
