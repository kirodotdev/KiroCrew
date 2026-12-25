"""KAS: a spec that names no ``tool_search`` defers its MCP tools behind the engine's own loader.

KAS gives every session ``load_resource``, ``tool_load`` and ``tool_call`` itself,
and only ``excludedTools`` can take them away. These tests pin Crew's side: the
closed list of rows the spawn asks (``kas_engine_loader.GATE_ROWS``), that no check
can raise out of the handshake, what stays loaded when the spawn defers, that the
wire still says ``enabled: false`` so no session is refused, and that a deferring
process takes no other chat, sub-agent or run step.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import pathlib
import re

import pytest

from kiro_crew.acp import kas_engine_loader
from kiro_crew.acp.harness._common import MANDATORY_MCPS_ENV
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import (
    ToolSearchSettings,
    engine_loader_never_defer_ids,
    job_tool_ids,
    kas_engine_loader_survives,
)

#: What KAS's own tool filter did with each ``excludedTools`` entry, run from the
#: engine bundles 0.66.104, 0.66.117 and 0.66.157 (the same answer on each; ``[`` is
#: a literal character to the engine, not a class): True when every loader tool was
#: left in the session's list. The engine was handed
#: :func:`kas_engine_loader.kas_exclusions` of the entry.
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
    "kirocrew-core": ["mcp_server_wait", "memory_recall", "spawn_run"],
}

#: A dashboard chat's key (``messaging.link.telemetry_channel_of`` answers "dashboard").
_CHAT = "chat-1-2"


@pytest.mark.parametrize(
    ("excluded", "survives"), ENGINE_TABLE, ids=[str(e) for e, _ in ENGINE_TABLE]
)
def test_the_predicate_answers_as_the_engine_s_own_filter(excluded, survives):
    projected = kas_engine_loader.kas_exclusions({"excludedTools": excluded})
    assert kas_engine_loader_survives(projected) is survives


def test_a_glob_with_many_stars_that_matches_nothing_keeps_the_loader():
    """A regex built from this glob backtracks exponentially; the matcher
    (``allowed_paths._glob_match``, linear) answers it."""
    assert kas_engine_loader_survives(["*a" * 40 + "z"]) is True


@pytest.mark.parametrize(
    ("version", "gives"),
    [
        ("0.66.157-node22.23.4", True),
        ("0.66.117-node22.23.4", True),
        ("0.66.104", True),
        ("0.66.103", False),
        ("", False),
        ("not-a-version", False),
    ],
)
def test_the_engine_version_gate(version, gives):
    class Bundle:
        bundle_engine_version = version

    class Relay:
        # A relay reading is no engine Crew runs: it never answers the gate.
        bundle_engine_version = ""
        relay_engine_version = version

    assert kas_engine_loader.engine_gives_loader(Bundle()) is gives
    assert kas_engine_loader.engine_gives_loader(Relay()) is False
    assert kas_engine_loader.engine_gives_loader(object()) is False


@pytest.mark.parametrize(
    ("permissions", "denies"),
    [
        (None, False),
        ([{"capability": "mcp", "effect": "deny", "match": ["*"]}], True),
        ({"rules": [{"capability": "all", "effect": "deny"}]}, True),
        ({"rules": [{"capability": "mcp", "effect": "ask", "match": ["linear/*"]}]}, False),
        ([{"capability": "shell", "effect": "deny"}], False),
        ({"rules": "garbled"}, True),
        (["garbled"], True),
    ],
)
def test_a_capability_deny_on_mcp_is_read(permissions, denies):
    spec = {"tools": ["@srv"]} if permissions is None else {"permissions": permissions}
    assert kas_engine_loader.denies_mcp(spec) is denies


def test_what_stays_loaded_is_the_picks_and_the_wait():
    """The owner's answer 2: a pick the author made (``@server/tool``) stays loaded;
    a whole-server grant and a glob defer."""
    spec = {"tools": ["read", "@srv", "@other/pick", "@glob/read_*", "@builtin", "@kirocrew-core"]}
    assert engine_loader_never_defer_ids(spec) == ["kirocrew-core::mcp_server_wait", "other::pick"]


class _Gate:
    """The gate's inputs, every row clear unless a test changes one."""

    @pytest.fixture(autouse=True)
    def _clear(self, _floor_monkeypatch):
        from kiro_crew.acp import kas_engine_subagents, kas_env_launch, kas_settings_mcp
        from kiro_crew.apps import manager

        mp = _floor_monkeypatch
        mp.delenv(MANDATORY_MCPS_ENV, raising=False)
        mp.setattr(kas_env_launch, "crew_connection_slug", lambda n, e, b: "")
        mp.setattr(manager, "owning_app_for_agent", lambda agent, **_: None)
        mp.setattr(kas_engine_subagents, "kas_subagents_preview_on", lambda cfg: False)
        mp.setattr(kas_settings_mcp, "_file_servers", lambda work_dir, notices: {})

    @staticmethod
    def spec(**extra):
        return {
            "tools": ["read", "shell", "@srv", "@other/pick"],
            "mcpServers": {"srv": {}},
            **extra,
        }

    @staticmethod
    def harness(engine="0.66.157-node22.23.4"):
        return type("H", (), {"bundle_engine_version": engine})()

    def defers(self, spec=None, *, key=_CHAT, engine="0.66.157-node22.23.4", agent="my-agent"):
        return kas_engine_loader.defers_behind_engine_loader(
            self.harness(engine),
            agent,
            self.spec() if spec is None else spec,
            key,
            ACP_BACKEND_KAS,
            "/work",
        )


class TestGateClosure(_Gate):
    def test_every_row_clear_defers(self):
        assert self.defers() is True

    def test_the_rows_are_the_closed_list(self):
        rows = kas_engine_loader._gate_rows(self.harness(), "a", self.spec(), _CHAT, "kas", "/work")
        assert tuple(name for name, _ in rows) == kas_engine_loader.GATE_ROWS

    def test_a_row_not_on_the_list_pins(self, monkeypatch):
        real = kas_engine_loader._gate_rows
        monkeypatch.setattr(
            kas_engine_loader,
            "_gate_rows",
            lambda *a: (*real(*a), ("unlisted", lambda: True)),
        )
        assert self.defers() is False

    def test_every_gate_input_is_read_by_a_row(self):
        """A new input to the gate must come with its row: the two signatures match,
        and each input names the rows that read it."""
        reads = {
            "harness": {"engine_gives_loader"},
            "agent": {"no_app"},
            "spec": {
                "spec_mounts_tools",
                "spec_keeps_loader",
                "no_server_named_as_a_loader_tag",
                "no_sub_agents",
                "no_connection_server",
            },
            "founder_session_key": {"founder_is_dashboard_chat", "no_app"},
            "backend": {"no_connection_server"},
            "work_dir": {"no_server_named_as_a_loader_tag"},
        }
        gate = list(inspect.signature(kas_engine_loader.defers_behind_engine_loader).parameters)
        rows = list(inspect.signature(kas_engine_loader._gate_rows).parameters)
        assert gate == rows == list(reads)
        assert set().union(*reads.values()) <= set(kas_engine_loader.GATE_ROWS)


class TestEachRowPins(_Gate):
    def test_the_operator_list_pins(self, monkeypatch):
        monkeypatch.setenv(MANDATORY_MCPS_ENV, "")
        assert self.defers() is False

    @pytest.mark.parametrize("engine", ["", "0.66.103"])
    def test_an_unknown_or_older_engine_pins(self, engine):
        assert self.defers(engine=engine) is False

    @pytest.mark.parametrize(
        "extra",
        [
            {"excludedTools": ["read"]},
            {"excludedTools": ["@builtin"]},
            {"permissions": [{"capability": "mcp", "effect": "deny"}]},
        ],
    )
    def test_a_spec_that_drops_the_loader_pins(self, extra):
        assert self.defers(self.spec(**extra)) is False

    @pytest.mark.parametrize(
        "spec",
        [
            {"tools": "*"},
            {"mcpServers": {}},
            {"tools": ["read", "use_subagent"]},
            {"tools": ["read", "@builtin"]},
            {"tools": ["read", "subagent/helper"]},
            {"tools": ["read"], "toolsSettings": {"subagent": {"availableAgents": []}}},
        ],
    )
    def test_a_spec_that_can_start_a_sub_agent_pins(self, spec):
        assert self.defers(spec) is False

    def test_the_kas_subagents_preview_pins(self, monkeypatch):
        from kiro_crew.acp import kas_engine_subagents

        monkeypatch.setattr(kas_engine_subagents, "kas_subagents_preview_on", lambda cfg: True)
        assert self.defers() is False

    @pytest.mark.parametrize("name", ["mcp-disclosure", "builtin"])
    def test_a_server_whose_whole_exclusion_drops_the_loader_pins(self, monkeypatch, name):
        """The session excludes a switched-off server, or an mcp.json server a
        not-opted-in agent does not start, as ``@<name>`` after the spawn."""
        from kiro_crew.acp import kas_settings_mcp

        assert self.defers(self.spec(mcpServers={"srv": {}, name: {"disabled": True}})) is False
        seen = []
        monkeypatch.setattr(
            kas_settings_mcp,
            "_file_servers",
            lambda work_dir, notices: seen.append(work_dir) or {name: {}},
        )
        assert self.defers() is False
        assert seen == ["/work"]
        monkeypatch.setattr(kas_settings_mcp, "_file_servers", lambda work_dir, notices: {"x": {}})
        assert self.defers() is True

    def test_a_tool_less_spec_pins(self):
        """Its spawn switches MCP off, so deferring would save nothing and only
        close the process to other chats."""
        spec = {"tools": [], "includeMcpJson": False}
        assert self.defers(spec) is False
        assert self.defers(self.spec()) is True

    def test_a_connection_server_pins(self, monkeypatch):
        from kiro_crew.acp import kas_env_launch

        monkeypatch.setattr(
            kas_env_launch, "crew_connection_slug", lambda n, e, b: "linear" if n == "srv" else ""
        )
        assert self.defers() is False

    def test_a_server_a_sign_in_through_crew_could_bridge_pins(self, monkeypatch):
        """No grant yet, so it is not a Connection at spawn; a sign-in mid-chat would
        make it one, with its tools deferred behind a loader that refuses them."""
        from kiro_crew.acp import kas_app_identity
        from kiro_crew.connections import crew_oauth

        monkeypatch.setattr(kas_app_identity, "gateway_bound_port", lambda: 7000)
        monkeypatch.setattr(crew_oauth, "enabled", lambda: True)
        monkeypatch.setattr(crew_oauth, "_card_claims", lambda name, entry: False)
        remote = {"type": "http", "url": "https://mcp.example.invalid/mcp"}
        spec = self.spec(mcpServers={"srv": {}, "mine": remote})
        assert crew_oauth.holds_grant(crew_oauth.custom_key("mine", remote["url"])) is not True
        assert self.defers(spec) is False
        monkeypatch.setattr(crew_oauth, "enabled", lambda: False)
        assert self.defers(spec) is True
        monkeypatch.setattr(crew_oauth, "enabled", lambda: True)
        assert self.defers(self.spec(mcpServers={"srv": {"command": "/bin/srv"}})) is True

    def test_an_owning_app_pins(self, monkeypatch):
        from kiro_crew.apps import manager

        monkeypatch.setattr(manager, "owning_app_for_agent", lambda agent, **_: object())
        assert self.defers() is False

    def test_an_app_binding_of_the_founder_pins(self):
        from kiro_crew.apps import agent_launch

        agent_launch.bind_session_app_agent(_CHAT, "some-app", "my-agent")
        try:
            assert self.defers() is False
        finally:
            agent_launch.unbind_session_app_agent(_CHAT)
        assert self.defers() is True


class TestFounderEntry(_Gate):
    @pytest.mark.parametrize("key", ["", "cron:job", "subagent:abc", "slack:C1:1.2", "x"])
    def test_a_key_that_is_not_a_dashboard_chat_pins_before_any_other_row(self, monkeypatch, key):
        from kiro_crew.acp.harness import _common

        def asked():
            raise AssertionError("asked past the founder row")

        monkeypatch.setattr(_common, "operator_mandatory_mcps", asked)
        assert self.defers(key=key) is False

    def test_a_dashboard_chat_s_key_reaches_the_other_rows(self, monkeypatch):
        from kiro_crew.acp.harness import _common

        seen = []
        monkeypatch.setattr(_common, "operator_mandatory_mcps", lambda: seen.append(1) or ["x"])
        assert self.defers() is False
        assert seen == [1]

    def test_the_same_pinning_row_is_said_at_info_once_per_agent(self, caplog):
        """Each ``kirocrew-lite`` start said its pin at INFO: 99 lines in 8 hours on one install.

        Agent names no other test starts keep a runtime another test left running out of
        the count. A start that defers ends the key, so the next pin is said again.
        """
        caplog.set_level(logging.DEBUG, logger=kas_engine_loader.logger.name)
        for agent, key in [("b122-a", ""), ("b122-a", ""), ("b122-b", ""), ("b122-a", _CHAT)]:
            self.defers(key=key, agent=agent)
        self.defers(key="", agent="b122-a")
        self.defers("not a spec", key="", agent="b122-a")
        self.defers(key="", agent="b122-a")
        pins = [
            (r.levelname, r.getMessage().rsplit("agent=", 1)[1])
            for r in caplog.records
            if r.name == kas_engine_loader.logger.name
            and r.getMessage().startswith("kas-engine-loader: row founder_is_dashboard_chat pins")
            and r.getMessage().rsplit("agent=", 1)[1] in ("b122-a", "b122-b")
        ]
        assert pins == [
            ("INFO", "b122-a"),
            ("DEBUG", "b122-a"),
            ("INFO", "b122-b"),
            ("INFO", "b122-a"),
            ("INFO", "b122-a"),
        ]


class TestHandshake(_Gate):
    """The ``initialize`` request on KAS."""

    def _wire(
        self, monkeypatch, spec, *, key=_CHAT, enabled=True, agent="my-agent", hosts_others=False
    ):
        from kiro_crew.acp import kas_secret_storage, runtime_spawn_launch

        monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
        monkeypatch.setattr(runtime_spawn_launch, "_known_server_tool_names", _TOOLS.get)
        rt = AcpRuntime(
            acp_backend=ACP_BACKEND_KAS,
            founder_session_key=key,
            founder_hosts_other_sessions=hosts_others,
        )
        rt._agent = agent
        rt._harness.bundle_engine_version = "0.66.157-node22.23.4"
        rt._tool_search = ToolSearchSettings(enabled, 5, 50_000)
        rt._projected_spawn_spec = lambda: spec
        caps = asyncio.run(runtime_spawn_launch._handshake_client_capabilities(rt))
        return rt, caps["_meta"]["kiro"]["settings"]["toolSearch"]

    def test_a_deferring_spawn_sends_enabled_false_and_the_short_list(self, monkeypatch):
        rt, wire = self._wire(monkeypatch, self.spec())
        assert wire["enabled"] is False
        assert wire["neverDefer"] == ["other::pick"]
        assert rt.defers_mcp_tools is True
        # The one reader lets the session start: no session is refused.
        assert rt._refuse_if_loader_unreachable("other-agent", [{"id": "other-agent"}]) is None

    def test_a_key_less_spawn_pins_as_main_does(self, monkeypatch):
        rt, wire = self._wire(monkeypatch, self.spec(), key="")
        assert wire["enabled"] is False
        assert {"srv::one", "srv::two", "srv::three", "other::pick"} <= set(wire["neverDefer"])
        assert rt.defers_mcp_tools is False

    def test_a_task_run_s_bootstrap_process_pins_on_the_kas_handshake(self, monkeypatch):
        """The provider passes its key and ``hosts_other_sessions`` as they are; only
        the KAS handshake reads them, so the Kiro CLI start gains no conditional."""
        rt, wire = self._wire(monkeypatch, self.spec(), hosts_others=True)
        assert {"srv::one", "srv::two", "srv::three", "other::pick"} <= set(wire["neverDefer"])
        assert rt.defers_mcp_tools is False
        rt, wire = self._wire(monkeypatch, self.spec())
        assert rt.defers_mcp_tools is True

    def test_tool_search_off_pins(self, monkeypatch):
        rt, wire = self._wire(monkeypatch, self.spec(), enabled=False)
        assert "srv::one" in wire["neverDefer"]
        assert rt.defers_mcp_tools is False

    @pytest.mark.parametrize(
        "broken",
        [
            "_is_dashboard_chat",
            "engine_gives_loader",
            "kas_exclusions",
            "denies_mcp",
            "_has_sub_agents",
            "_names_connection_server",
            "_could_sign_in",
            "_has_app",
            "_gate_rows",
        ],
    )
    def test_a_check_that_raises_pins_and_never_leaves_the_handshake(self, monkeypatch, broken):
        def boom(*_a, **_k):
            raise RuntimeError(broken)

        monkeypatch.setattr(kas_engine_loader, broken, boom)
        rt, wire = self._wire(monkeypatch, self.spec())
        assert "srv::one" in wire["neverDefer"]
        assert rt.defers_mcp_tools is False

    def test_the_operator_list_check_raising_pins(self, monkeypatch):
        from kiro_crew.acp.harness import _common

        monkeypatch.setattr(_common, "operator_mandatory_mcps", lambda: 1 / 0)
        rt, _ = self._wire(monkeypatch, self.spec())
        assert rt.defers_mcp_tools is False

    @pytest.mark.parametrize("operator_list", [None, ""])
    def test_a_loader_granting_spec_keeps_main_s_branch(self, monkeypatch, operator_list):
        if operator_list is not None:
            monkeypatch.setenv(MANDATORY_MCPS_ENV, operator_list)
        spec = {"tools": ["tool_search", "@kirocrew-core", "@srv"]}
        rt, wire = self._wire(monkeypatch, spec, agent="kirocrew")
        assert wire["enabled"] is True
        expected = [] if operator_list is not None else job_tool_ids("kirocrew", spec)
        assert wire.get("neverDefer", []) == expected
        assert rt.defers_mcp_tools is False

    def test_the_reporter_s_shape_defers_and_every_tool_stays_reachable(self, monkeypatch):
        """44 servers and 476 tools, granted whole with ``read`` and ``shell``: the
        spawn defers, the short list holds only the picks, and the loader survives,
        so every other tool is in the engine's catalogue (the engine run over 0.66.117
        and 0.66.157 listed 476 of 476 callable)."""
        servers = {f"s{i}": [f"t{j}" for j in range(11 if i < 36 else 10)] for i in range(44)}
        assert sum(map(len, servers.values())) == 476
        spec = {
            "tools": ["read", "shell", *(f"@{s}" for s in servers), "@s0/t0"],
            "mcpServers": {s: {} for s in servers},
        }
        monkeypatch.setattr(kas_engine_loader, "_has_app", lambda key, agent: False)
        rt, wire = self._wire(monkeypatch, spec)
        assert rt.defers_mcp_tools is True
        assert wire["neverDefer"] == ["s0::t0"]
        assert kas_engine_loader_survives(kas_engine_loader.kas_exclusions(spec)) is True


class TestADeferringProcessTakesNoOneElse:
    def test_it_is_published_closed_to_other_chats(self, monkeypatch):
        from kiro_crew.acp import runtime_spawn_entry

        src = inspect.getsource(runtime_spawn_entry)
        assert 'getattr(self, "defers_mcp_tools", False) is not True' in src

    def test_a_run_step_takes_its_own_process_and_a_run_s_process_never_defers(self):
        from kiro_crew import session_allocation
        from kiro_crew.session_allocation_parts import companions

        assert 'if getattr(runtime, "defers_mcp_tools", False) is True:' in inspect.getsource(
            session_allocation
        )
        assert "provider.hosts_other_sessions = True" in inspect.getsource(companions)

    def test_its_sub_agents_take_their_own_process(self):
        from kiro_crew.acp.kas_subagent_sharing import subagent_host_refusal

        rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
        rt.can_release = lambda: True
        rt.defers_mcp_tools = True
        assert "defers MCP tools" in subagent_host_refusal(rt)

    def test_every_runtime_construction_with_a_founder_is_in_the_provider_start(self):
        root = pathlib.Path(kas_engine_loader.__file__).resolve().parents[1]
        users = {
            p.relative_to(root).as_posix()
            for p in root.rglob("*.py")
            if "founder_session_key=" in p.read_text(encoding="utf-8")
        }
        assert users == {"providers/acp_runtime_start.py"}
        text = (root / "providers/acp_runtime_start.py").read_text(encoding="utf-8")
        assert text.count("founder_session_key=self._owning_session_key(),") == 3
        assert text.count("founder_hosts_other_sessions=self.hosts_other_sessions,") == 3
        assert "_founder_session_key" not in text


def test_the_wire_value_has_one_reader():
    """``enabled: false`` on a deferring process is safe only while the refusal in
    ``runtime_session_setup`` is the one code that acts on what was sent. The share key
    compares the bytes of the whole and reads no field."""
    root = pathlib.Path(kas_engine_loader.__file__).resolve().parents[1]
    uses = {}
    for path in root.rglob("*.py"):
        code = re.sub(r'"""[\s\S]*?"""|#.*', "", path.read_text(encoding="utf-8"))
        n = code.count("_tool_search_wire")
        if n:
            uses[path.relative_to(root).as_posix()] = n
    assert uses == {
        "acp/kas_deferral_share_fabric.py": 1,
        "acp/runtime_class.py": 1,
        "acp/runtime_spawn_launch.py": 1,
        "acp/runtime_session_setup.py": 1,
    }
