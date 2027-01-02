"""A conductor-created chat gains ``work_brief`` and ``work_report``, and nothing else.

rfc-dispatched-agent-worker-tools.md, Phase 1: with ``work_ledger.mount_worker_tools``
on, a session a ledger holder created (or one that is bound) whose agent's spec does
not mount ``kirocrew-work`` gets the server for that session only, on the array hosts
and on KAS. Each mount site records what the session received; the tool policy, the
ledger routes and the ``[WORK ITEM]`` note read that record and nothing else.
"""

from __future__ import annotations

import asyncio
import json

import pytest
import test_member_mount_deepseek as _deepseek

import kiro_crew.validation  # noqa: F401 - break the legacy import cycle first
from kiro_crew import worker_tools
from kiro_crew.acp import worker_tools_mount as mount
from kiro_crew.acp.client import AcpClient, ClaudeAcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.config.section_builders import _build_work_ledger_config
from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

#: The deepseek tests' spec-on-disk fixture, shared rather than copied.
agents_dir = _deepseek.agents_dir
CHAT_KEY = "dashboard:chat-42-1798000000"
BOTH = frozenset({"work_brief", "work_report"})
SPEC = {"tools": ["*"], "mcpServers": {"asana": {"command": "asana-mcp"}}}
WORK_SPEC = {"tools": ["*"], "mcpServers": {"kirocrew-work": {"command": "k"}}}
EXCLUDING_SPECS = [
    {"tools": ["*"], "excludedTools": ["@kirocrew-work"]},
    {"tools": ["*"], "managedToolPolicy": {"excludeServers": ["kirocrew-work"]}},
    {
        "tools": ["*"],
        "permissions": {
            "rules": [{"capability": "mcp", "effect": "deny", "match": ["kirocrew-work"]}]
        },
    },
]
EXCLUDING_IDS = ["excludedTools", "excludeServers", "permissions-deny"]


@pytest.fixture
def on(monkeypatch):
    """The setting on, no binding, and fresh records."""
    worker_tools.reset_for_tests()
    monkeypatch.setattr(worker_tools, "enabled", lambda: True)
    monkeypatch.setattr(worker_tools, "_bound", lambda key: False)
    return monkeypatch


def _off(monkeypatch):
    monkeypatch.setattr(worker_tools, "enabled", lambda: False)


def _bind(monkeypatch, key=CHAT_KEY):
    bound = worker_tools._key(key)
    monkeypatch.setattr(worker_tools, "_bound", lambda k: worker_tools._key(k) == bound)


def _base() -> list[dict]:
    return [{"name": "kirocrew-core", "command": "x", "args": [], "env": [], "type": "stdio"}]


def _names(servers: list[dict]) -> list[str]:
    return [e["name"] for e in servers]


class TestSetting:
    def test_off_by_default_and_read_as_a_strict_bool(self):
        assert _build_work_ledger_config({}).mount_worker_tools is False
        assert _build_work_ledger_config({"mount_worker_tools": True}).mount_worker_tools is True
        assert _build_work_ledger_config({"mount_worker_tools": "true"}).mount_worker_tools is False

    def test_a_create_reads_no_ledger_while_off(self, on):
        _off(on)

        async def _boom(key):
            raise AssertionError("ledger read while off")

        on.setattr(ledger_routes, "holds_ledger", _boom)
        assert asyncio.run(worker_tools.creator_holds_ledger("dashboard:chat-1")) is False


class TestSelection:
    def test_a_conductor_created_chat_is_selected_under_both_spellings(self, on):
        worker_tools.note_conductor_created("chat-42-1798000000")
        assert worker_tools.selected(CHAT_KEY)
        assert worker_tools.selected("dashboard_chat-42-1798000000")

    def test_a_bound_chat_is_selected_without_the_stamp(self, on):
        _bind(on)
        assert worker_tools.selected(CHAT_KEY)

    def test_off_nothing_is_selected(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        _off(on)
        assert not worker_tools.selected(CHAT_KEY)

    def test_a_spawn_run_child_of_a_mounted_chat_is_not_selected(self, on):
        """A Crew sub-agent has its own key, unstamped and unbound: it reads ``not_bound``."""
        worker_tools.note_conductor_created(CHAT_KEY)
        assert not worker_tools.selected("subagent:abc123")

    @pytest.mark.parametrize("key", ["dashboard_member-ar-tpm-bot", "slack:C1:1700000000.1"])
    def test_a_bots_thread_and_a_channel_session_never_are(self, on, key):
        worker_tools.note_conductor_created(key)
        assert not worker_tools.selected(key)

    def test_an_unreadable_binding_fails_closed(self, monkeypatch):
        monkeypatch.setattr(worker_tools, "enabled", lambda: True)

        def _raise(key):
            raise OSError("EIO")

        monkeypatch.setattr(ledger_routes, "session_is_bound_worker", _raise)
        assert not worker_tools.selected(CHAT_KEY)

    def test_the_stamp_set_is_bounded(self, on):
        on.setattr(worker_tools, "_KEPT", 3)
        for n in range(5):
            worker_tools.note_conductor_created(f"chat-{n}")
        assert not worker_tools.conductor_created("chat-0")
        assert worker_tools.conductor_created("chat-4")


class TestSpecGrant:
    def test_a_spec_that_declares_the_server_keeps_its_own(self):
        assert mount.granted_tools(WORK_SPEC) == frozenset()
        muted = {"tools": ["*"], "mcpServers": {"kirocrew-work": {"disabled": True}}}
        assert mount.granted_tools(muted) == frozenset()

    @pytest.mark.parametrize("spec", EXCLUDING_SPECS, ids=EXCLUDING_IDS)
    def test_a_whole_server_withhold_gets_nothing(self, spec):
        assert mount.granted_tools(spec) == frozenset()

    def test_a_deny_on_a_conductor_verb_leaves_both_worker_tools(self):
        spec = {"tools": ["*"], "excludedTools": ["@kirocrew-work/work_ledger_record"]}
        assert mount.granted_tools(spec) == BOTH
        rule = {"capability": "mcp", "effect": "deny", "match": ["kirocrew-work/work_ledger_*"]}
        assert mount.granted_tools({"tools": ["*"], "permissions": {"rules": [rule]}}) == BOTH

    def test_a_per_tool_deny_removes_only_that_tool(self):
        spec = {"tools": ["*"], "excludedTools": ["@kirocrew-work/work_report"]}
        assert mount.granted_tools(spec) == frozenset({"work_brief"})

    def test_an_absent_or_malformed_tools_list_grants_nothing(self):
        assert mount.granted_tools({"mcpServers": {}}) == frozenset()
        assert mount.granted_tools({"tools": "*", "mcpServers": {}}) == frozenset()

    def test_a_tool_less_or_unread_spec_gets_nothing(self):
        assert mount.granted_tools({"tools": [], "mcpServers": {}}) == frozenset()
        assert mount.granted_tools({"tools": [123, None, ""], "mcpServers": {}}) == frozenset()
        assert mount.granted_tools(None) == frozenset()

    @pytest.mark.parametrize("exclude", [["work_report"], ["@kirocrew-work/work_report"], ["@*"]])
    def test_a_managed_exclude_removes_the_tool_it_matches(self, exclude):
        spec = {"tools": ["*"], "managedToolPolicy": {"exclude": exclude}, "mcpServers": {}}
        assert "work_report" not in mount.granted_tools(spec)

    @pytest.mark.parametrize(
        "policy",
        [
            {"exclude": "work_report"},
            {"exclude": None},
            {"exclude": [1]},
            None,
            "exclude everything",
            {"honourToolRefs": None},
            {"excludeServers": None},
            {"excludeServers": "kirocrew-work"},
        ],
    )
    def test_a_present_malformed_managed_policy_withholds_every_tool(self, policy):
        spec = {"tools": ["*"], "managedToolPolicy": policy, "mcpServers": {}}
        assert mount.granted_tools(spec) == frozenset()

    def test_a_well_formed_managed_policy_leaves_both(self):
        policy = {"exclude": [], "honourToolRefs": False, "excludeServers": ["asana"]}
        spec = {"tools": ["*"], "managedToolPolicy": policy, "mcpServers": {}}
        assert mount.granted_tools(spec) == BOTH

    def test_a_spec_that_names_one_worker_tool_gets_only_that_one(self):
        spec = {"tools": ["@asana", "@kirocrew-work/work_brief"], "mcpServers": {}}
        assert mount.granted_tools(spec) == frozenset({"work_brief"})
        assert mount.granted_tools(SPEC) == BOTH


class TestRecordedMount:
    """Item 2: everything that judges a running session reads the mount's record."""

    def test_the_include_follows_the_record_not_the_setting(self, on):
        worker_tools.record_mount(CHAT_KEY, BOTH)
        _off(on)
        assert worker_tools.with_worker_tools_include(None, CHAT_KEY) == {
            "include": {"kirocrew-work": ["work_brief", "work_report"]}
        }

    def test_no_record_no_narrowing(self, on):
        assert worker_tools.with_worker_tools_include({"exclude": []}, CHAT_KEY) == {"exclude": []}

    def test_an_authors_narrower_include_is_intersected_not_replaced(self, on):
        """Item 3: an author's ``["work_brief"]`` stays ``["work_brief"]``."""
        worker_tools.record_mount(CHAT_KEY, BOTH)
        policy = {"include": {"kirocrew-work": ["work_brief"], "kirocrew-core": ["wait"]}}
        assert worker_tools.with_worker_tools_include(policy, CHAT_KEY) == {
            "include": {"kirocrew-work": ["work_brief"], "kirocrew-core": ["wait"]}
        }

    def test_the_include_refuses_a_conductor_verb_at_call_time(self, on):
        from kiro_crew.mcp_shared_policy import _parse_policy_include

        worker_tools.record_mount(CHAT_KEY, BOTH)
        include = _parse_policy_include(
            worker_tools.with_worker_tools_include(None, CHAT_KEY)["include"]
        )
        assert include["kirocrew-work"] == BOTH

    def test_a_mount_record_is_never_evicted_by_other_sessions(self, on):
        on.setattr(worker_tools, "_KEPT", 3)
        worker_tools.record_mount(CHAT_KEY, BOTH)
        for n in range(10):
            worker_tools.record_mount(f"chat-other-{n}", BOTH)
        assert worker_tools.mounted_tools(CHAT_KEY) == BOTH

    def test_forget_clears_it(self, on):
        worker_tools.record_mount(CHAT_KEY, BOTH)
        worker_tools.forget_mount("chat-42-1798000000")
        assert worker_tools.mounted_tools(CHAT_KEY) is None


class _ClientStub:
    backend = ACP_BACKEND_CLAUDE
    _agent = "specialist"
    _session_key = CHAT_KEY
    _claude_settings_authored = True
    _claude_settings_shared = False
    _permission_surface_share_validated = False
    _stub_session_token = "e" * 64
    _withhold_is_the_only_deny_channel = AcpClient._withhold_is_the_only_deny_channel
    _member_mount_withheld = AcpClient._member_mount_withheld

    @property
    def _permission_surface_governed(self):
        return ClaudeAcpClient._permission_surface_governed.fget(self)


def _append(client, servers, spec, *, restricted=(), disabled=(), disabled_tools=()):
    return mount.append_worker_tools_server(
        client, servers, spec, restricted, disabled, disabled_tools
    )


class TestClientAppend:
    def test_a_conductor_created_chat_gains_the_server_and_a_record(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        out = _append(_ClientStub(), _base(), SPEC)
        assert _names(out) == ["kirocrew-core", "kirocrew-work"]
        assert {"name": "KIROCREW_SESSION_KEY", "value": CHAT_KEY} in out[-1]["env"]
        assert worker_tools.mounted_tools(CHAT_KEY) == BOTH

    def test_the_projected_spec_decides_so_a_project_spec_is_judged_as_mounted(self, on):
        """Item 1: the client judges the spec its projection parsed, project or package
        file alike, and the record carries that answer to the policy and routes."""
        worker_tools.note_conductor_created(CHAT_KEY)
        _append(_ClientStub(), _base(), SPEC)
        assert worker_tools.with_worker_tools_include(None, CHAT_KEY)["include"] == {
            "kirocrew-work": ["work_brief", "work_report"]
        }
        assert ledger_routes._refuse_worker_tools_only(CHAT_KEY, "work_ledger_record")

    def test_a_bound_chat_gains_it_on_load(self, on):
        _bind(on)
        assert _names(_append(_ClientStub(), _base(), SPEC))[-1] == ("kirocrew-work")

    def test_a_start_that_withholds_it_forgets_an_earlier_record(self, on):
        worker_tools.record_mount(CHAT_KEY, BOTH)
        assert _append(_ClientStub(), _base(), WORK_SPEC) == _base()
        assert worker_tools.mounted_tools(CHAT_KEY) is None

    def test_kas_leaves_it_to_the_projection(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        stub = _ClientStub()
        stub.backend = ACP_BACKEND_KAS
        assert _append(stub, _base(), SPEC) == _base()

    @pytest.mark.parametrize("where", ["disabled", "restricted"])
    def test_a_switched_off_server_or_tool_is_never_mounted(self, on, where):
        worker_tools.note_conductor_created(CHAT_KEY)
        out = _append(_ClientStub(), _base(), SPEC, **{where: {"kirocrew-work"}})
        assert out == _base() and worker_tools.mounted_tools(CHAT_KEY) is None

    def test_a_global_per_tool_switch_off_withholds_it_on_the_client(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        out = _append(
            _ClientStub(), _base(), SPEC, disabled_tools={("kirocrew-work", "work_report")}
        )
        assert out == _base() and worker_tools.mounted_tools(CHAT_KEY) is None

    def test_a_start_outside_the_backend_set_clears_an_earlier_record(self, on):
        worker_tools.record_mount(CHAT_KEY, BOTH)
        stub = _ClientStub()
        stub.backend = "copilot"
        assert _append(stub, _base(), SPEC) == _base()
        assert worker_tools.mounted_tools(CHAT_KEY) is None

    def test_an_ungoverned_claude_surface_is_never_mounted(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        stub = _ClientStub()
        stub._claude_settings_authored = False
        assert _append(stub, _base(), SPEC) == _base()


class TestTheClientResolverWiresIt:
    """The real deepseek (mirror) and pi (mirrorless) resolvers, so a call site that
    hands the append an empty switch-off set turns this red."""

    @pytest.mark.parametrize("backend", ["deepseek", "pi"])
    def test_a_global_per_tool_switch_off_withholds_it(self, on, agents_dir, tmp_path, backend):
        _client = _deepseek._client

        (tmp_path / "agents" / "specialist.json").write_text(
            json.dumps({"name": "specialist", "tools": ["read"], "mcpServers": {}}),
            encoding="utf-8",
        )
        worker_tools.note_conductor_created(CHAT_KEY)
        client = _client(tmp_path, CHAT_KEY, backend)
        client._agent = "specialist"
        assert "kirocrew-work" in _names(client._resolve_session_mcp_servers())
        (tmp_path / "settings-mcp.json").write_text(
            json.dumps({"mcpServers": {"kirocrew-work": {"disabledTools": ["work_report"]}}}),
            encoding="utf-8",
        )
        client = _client(tmp_path, CHAT_KEY, backend)
        client._agent = "specialist"
        assert "kirocrew-work" not in _names(client._resolve_session_mcp_servers())
        assert worker_tools.mounted_tools(CHAT_KEY) is None


class TestRuntimeMount:
    @staticmethod
    def _run(monkeypatch, backend, *, disabled=False, narrowed=frozenset(), spec=SPEC, owned=True):
        from kiro_crew.acp import runtime as runtime_mod
        from kiro_crew.acp import session_mcp

        rt = object.__new__(runtime_mod.AcpRuntime)
        rt._acp_backend = backend
        monkeypatch.setattr(session_mcp, "session_mcp_server_is_disabled", lambda *a, **k: disabled)
        monkeypatch.setattr(session_mcp, "session_mcp_disabled_tools", lambda *a, **k: narrowed)
        return asyncio.run(
            mount.mount_worker_tools(
                rt,
                _base(),
                session_key=CHAT_KEY,
                agent_name="specialist",
                session_work_dir="/work",
                stub_token="t" * 64,
                spec=spec,
                permission_surface_owned=owned,
            )
        )

    def test_codex_mounts_it_from_the_consumed_spec(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert _names(self._run(on, ACP_BACKEND_CODEX))[-1] == "kirocrew-work"
        assert worker_tools.mounted_tools(CHAT_KEY) == BOTH

    def test_a_codex_whole_server_deny_withholds_it(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        spec = EXCLUDING_SPECS[2]
        assert self._run(on, ACP_BACKEND_CODEX, spec=spec) == _base()
        assert worker_tools.mounted_tools(CHAT_KEY) is None

    def test_a_codex_per_tool_deny_records_only_the_other_tool(self, on):
        """Codex cannot refuse one tool of an injected server; the recorded grant, which
        the dispatcher's include enforces at call time, leaves the denied tool out."""
        worker_tools.note_conductor_created(CHAT_KEY)
        spec = {"tools": ["*"], "excludedTools": ["@kirocrew-work/work_report"]}
        assert _names(self._run(on, ACP_BACKEND_CODEX, spec=spec))[-1] == "kirocrew-work"
        assert worker_tools.mounted_tools(CHAT_KEY) == frozenset({"work_brief"})

    def test_a_session_that_already_reaches_the_server_is_left_alone(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        servers = [*_base(), {"name": "kirocrew-work", "command": "k", "args": [], "env": []}]
        assert worker_tools.mounted_tools(CHAT_KEY) is None
        assert mount._mounted(CHAT_KEY, servers, BOTH, "t") == servers

    def test_claude_without_an_owned_permission_surface_mounts_nothing(self, on):
        """Item 4: the same check the client path makes, on runtime create and load."""
        worker_tools.note_conductor_created(CHAT_KEY)
        assert self._run(on, ACP_BACKEND_CLAUDE, owned=False) == _base()
        assert _names(self._run(on, ACP_BACKEND_CLAUDE, owned=True))[-1] == "kirocrew-work"

    def test_a_runtime_start_outside_the_backend_set_clears_an_earlier_record(self, on):
        worker_tools.record_mount(CHAT_KEY, BOTH)
        assert self._run(on, "strands") == _base()
        assert worker_tools.mounted_tools(CHAT_KEY) is None

    def test_kas_and_off_leave_the_array(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert self._run(on, ACP_BACKEND_KAS) == _base()
        _off(on)
        assert self._run(on, ACP_BACKEND_CODEX) == _base()

    def test_a_switched_off_server_or_tool_withholds_it(self, on):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert self._run(on, ACP_BACKEND_CODEX, disabled=True) == _base()
        narrowed = frozenset({("kirocrew-work", "work_report")})
        assert self._run(on, ACP_BACKEND_CODEX, narrowed=narrowed) == _base()

    def test_with_no_consumed_spec_a_project_only_spec_is_found(self, on, tmp_path):
        """Item 1: the session's project folder is read first."""
        agents = tmp_path / ".kiro" / "agents"
        agents.mkdir(parents=True)
        (agents / "specialist.json").write_text(
            json.dumps({"name": "specialist", "tools": ["*"], "mcpServers": {}})
        )
        found = mount._resolve_spec("specialist", str(tmp_path))
        assert isinstance(found, dict) and found.get("name") == "specialist"


class TestKasProjection:
    @staticmethod
    def _patch(monkeypatch, *, disabled=False, narrowed=frozenset(), settings=None, complete=True):
        from kiro_crew import agent as managed_mcp
        from kiro_crew.acp import kas_settings_mcp, session_mcp

        monkeypatch.setattr(
            kas_settings_mcp,
            "settings_file_servers",
            lambda work_dir=None: (dict(settings or {}), complete),
        )

        monkeypatch.setattr(session_mcp, "session_mcp_server_is_disabled", lambda *a, **k: disabled)
        monkeypatch.setattr(session_mcp, "session_mcp_disabled_tools", lambda *a, **k: narrowed)
        from kiro_crew import mcp_cleanup

        monkeypatch.setattr(mcp_cleanup, "mcp_server_muted_in_any_store", lambda *a, **k: False)
        monkeypatch.setattr(
            managed_mcp,
            "managed_mcp_spec_entry",
            lambda name, include_opt_in=False: {"command": "kirocrew", "args": ["mcp-work"]},
        )

    def test_it_declares_refs_and_grants_only_the_granted_tools(self, on):
        self._patch(on)
        worker_tools.note_conductor_created(CHAT_KEY)
        spec = {"tools": ["@asana"], "allowedTools": ["@asana/list"], "mcpServers": {}}
        out = mount.with_worker_tools(spec, "specialist", CHAT_KEY)
        assert "kirocrew-work" in out["mcpServers"]
        assert out["tools"] == ["@asana", "@kirocrew-work/work_brief", "@kirocrew-work/work_report"]
        assert out["allowedTools"] == [
            "@asana/list",
            "@kirocrew-work/work_brief",
            "@kirocrew-work/work_report",
        ]
        assert spec == {"tools": ["@asana"], "allowedTools": ["@asana/list"], "mcpServers": {}}
        assert worker_tools.mounted_tools(CHAT_KEY) == BOTH

    def test_kas_reads_a_scalar_wildcard_as_every_tool(self, on):
        self._patch(on)
        worker_tools.note_conductor_created(CHAT_KEY)
        spec = {"tools": "*", "allowedTools": [], "mcpServers": {}}
        out = mount.with_worker_tools(spec, "specialist", CHAT_KEY)
        assert out["tools"] == "*"
        assert "kirocrew-work" in out["mcpServers"]
        assert worker_tools.mounted_tools(CHAT_KEY) == BOTH

    def test_a_global_per_tool_switch_off_withholds_it(self, on):
        """A ``disabledTools`` entry on the server leaves the spec as written, unrecorded."""
        self._patch(on, narrowed=frozenset({("kirocrew-work", "work_report")}))
        worker_tools.note_conductor_created(CHAT_KEY)
        worker_tools.record_mount(CHAT_KEY, BOTH)
        spec = {"tools": ["*"], "allowedTools": [], "mcpServers": {}}
        assert mount.with_worker_tools(spec, "specialist", CHAT_KEY) is spec
        assert worker_tools.mounted_tools(CHAT_KEY) is None

    def test_a_spec_with_no_allowlist_still_gets_the_grant(self, on):
        """Decision 5 on KAS: with no ``allowedTools`` list, an ``allow`` rule in
        ``permissions`` (never an added list, which would drop the author's own grants)."""
        self._patch(on)
        worker_tools.note_conductor_created(CHAT_KEY)
        bare = mount.with_worker_tools({"tools": ["*"], "mcpServers": {}}, "specialist", CHAT_KEY)
        assert "allowedTools" not in bare
        assert bare["permissions"]["rules"] == [
            {
                "capability": "mcp",
                "match": ["kirocrew-work/work_brief", "kirocrew-work/work_report"],
                "effect": "allow",
            }
        ]
        authored = {"capability": "mcp", "match": ["asana/*"], "effect": "allow"}
        spec = {"tools": ["*"], "mcpServers": {}, "permissions": {"rules": [authored]}}
        out = mount.with_worker_tools(spec, "specialist", CHAT_KEY)
        assert "allowedTools" not in out
        assert out["permissions"]["rules"] == [
            authored,
            {
                "capability": "mcp",
                "match": ["kirocrew-work/work_brief", "kirocrew-work/work_report"],
                "effect": "allow",
            },
        ]

    @pytest.mark.parametrize(
        "permissions",
        [
            # A bundle: the projection leaves out every allow beside it.
            {"policies": ["team-bundle"], "rules": []},
            # Malformed blocks the projection refuses whole stay refused.
            {"rules": "allow everything"},
            {"rules": [{"capability": "mcp", "effect": "maybe"}]},
            {},
        ],
    )
    def test_a_block_kas_would_not_relay_is_left_alone(self, on, permissions):
        """The block holds no allow that travels, so a list of the refs loses nothing."""
        self._patch(on)
        worker_tools.note_conductor_created(CHAT_KEY)
        spec = {"tools": ["*"], "mcpServers": {}, "permissions": permissions}
        out = mount.with_worker_tools(spec, "specialist", CHAT_KEY)
        assert out["permissions"] == permissions
        assert out["allowedTools"] == ["@kirocrew-work/work_brief", "@kirocrew-work/work_report"]
        assert worker_tools.mounted_tools(CHAT_KEY) == BOTH

    def test_no_list_is_added_over_a_full_block_that_relays_its_allows(self, on):
        """A block at the rule cap takes no added rule, and its own allows still travel."""
        self._patch(on)
        worker_tools.note_conductor_created(CHAT_KEY)
        deny = {"capability": "mcp", "match": ["other"], "effect": "deny"}
        allow = {"capability": "mcp", "match": ["myserver"], "effect": "allow"}
        permissions = {"rules": [deny] * 199 + [allow]}
        spec = {"tools": ["*"], "mcpServers": {}, "permissions": permissions}
        out = mount.with_worker_tools(spec, "specialist", CHAT_KEY)
        assert out["permissions"] == permissions
        assert "allowedTools" not in out

    def test_no_list_is_added_over_tools_settings_grants(self, on):
        """An added list would drop the toolsSettings allows: no grant, the tools ask."""
        self._patch(on)
        worker_tools.note_conductor_created(CHAT_KEY)
        permissions = {"policies": ["team-bundle"], "rules": []}
        spec = {
            "tools": ["*"],
            "mcpServers": {},
            "permissions": permissions,
            "toolsSettings": {"fs_read": {"allowedPaths": ["~/notes"]}},
        }
        out = mount.with_worker_tools(spec, "specialist", CHAT_KEY)
        assert out["permissions"] == permissions
        assert "allowedTools" not in out
        assert worker_tools.mounted_tools(CHAT_KEY) == BOTH

    @pytest.mark.parametrize(
        "settings, complete",
        [
            ({"kirocrew-work": {"command": "x", "disabled": True}}, True),
            ({"kirocrew-work": {"command": "x", "disabledTools": ["work_report"]}}, True),
            ({}, False),
        ],
    )
    def test_a_settings_file_switch_off_withholds_it(self, on, settings, complete):
        """A workspace mcp.json KAS reads, or one it could not check, mounts nothing."""
        self._patch(on, settings=settings, complete=complete)
        worker_tools.note_conductor_created(CHAT_KEY)
        worker_tools.record_mount(CHAT_KEY, BOTH)
        spec = {"tools": ["*"], "allowedTools": [], "mcpServers": {}}
        out = mount.with_worker_tools(spec, "specialist", CHAT_KEY, work_dir="/repo")
        assert out is spec
        assert worker_tools.mounted_tools(CHAT_KEY) is None

    def test_the_grant_and_record_are_absent_when_the_mount_is_withheld(self, on):
        self._patch(on, disabled=True)
        worker_tools.note_conductor_created(CHAT_KEY)
        worker_tools.record_mount(CHAT_KEY, BOTH)
        spec = {"tools": ["*"], "allowedTools": [], "mcpServers": {}}
        assert mount.with_worker_tools(spec, "specialist", CHAT_KEY) is spec
        assert worker_tools.mounted_tools(CHAT_KEY) is None

    def test_a_crew_store_mute_withholds_it_on_kas(self, on):
        from kiro_crew import mcp_cleanup

        self._patch(on)
        on.setattr(mcp_cleanup, "mcp_server_muted_in_any_store", lambda *a, **k: True)
        worker_tools.note_conductor_created(CHAT_KEY)
        spec = {"tools": ["*"], "mcpServers": {}}
        assert mount.with_worker_tools(spec, "specialist", CHAT_KEY) is spec
        assert worker_tools.mounted_tools(CHAT_KEY) is None

    def test_unselected_spec_is_unchanged(self, on):
        self._patch(on)
        spec = dict(SPEC)
        assert mount.with_worker_tools(spec, "specialist", CHAT_KEY) is spec


class TestConductorRoutes:
    @pytest.mark.parametrize(
        "operation",
        [
            "work_ledger_record",
            "work_ledger_read",
            "work_ledger_rebuild",
            "work_ledger_accept_eval",
        ],
    )
    def test_every_conductor_route_is_refused(self, on, operation):
        on.setattr(ledger_routes, "_audit", lambda *a, **k: None)
        worker_tools.record_mount(CHAT_KEY, BOTH)
        response = ledger_routes._refuse_worker_tools_only(CHAT_KEY, operation)
        assert response is not None and response.status == 403
        assert json.loads(response.text)["code"] == "worker_tools_only"

    @pytest.mark.parametrize("operation", ["work_brief", "work_report"])
    def test_the_two_worker_routes_stay_open(self, on, operation):
        worker_tools.record_mount(CHAT_KEY, BOTH)
        assert ledger_routes._refuse_worker_tools_only(CHAT_KEY, operation) is None

    def test_a_brief_only_grant_refuses_work_report(self, on):
        on.setattr(ledger_routes, "_audit", lambda *a, **k: None)
        worker_tools.record_mount(CHAT_KEY, frozenset({"work_brief"}))
        assert ledger_routes._refuse_worker_tools_only(CHAT_KEY, "work_brief") is None
        response = ledger_routes._refuse_worker_tools_only(CHAT_KEY, "work_report")
        assert response is not None and response.status == 403

    def test_a_session_with_no_record_keeps_its_routes(self, on):
        assert ledger_routes._refuse_worker_tools_only(CHAT_KEY, "work_ledger_record") is None

    def test_turning_the_setting_off_keeps_the_refusal_for_a_mounted_session(self, on):
        on.setattr(ledger_routes, "_audit", lambda *a, **k: None)
        worker_tools.record_mount(CHAT_KEY, BOTH)
        _off(on)
        assert ledger_routes._refuse_worker_tools_only(CHAT_KEY, "work_ledger_record")


class TestWorkItemNote:
    def test_it_appears_only_while_mounted_and_bound(self, on):
        worker_tools.record_mount(CHAT_KEY, BOTH)
        assert worker_tools.work_item_note(CHAT_KEY) == ""
        _bind(on)
        note = worker_tools.work_item_note(CHAT_KEY)
        assert note.startswith("[WORK ITEM]\n") and "`work_brief` first" in note

    @pytest.mark.parametrize(
        ("granted", "asks", "never"),
        [
            ({"work_brief"}, "`work_brief` first", "work_report"),
            ({"work_report"}, "Report with `work_report`", "work_brief"),
        ],
    )
    def test_the_note_asks_only_for_the_granted_tools(self, on, granted, asks, never):
        worker_tools.record_mount(CHAT_KEY, frozenset(granted))
        _bind(on)
        note = worker_tools.work_item_note(CHAT_KEY)
        assert asks in note and never not in note

    def test_a_bound_session_whose_mount_was_withheld_gets_none(self, on):
        _bind(on)
        assert worker_tools.work_item_note(CHAT_KEY) == ""

    def test_it_comes_back_after_compaction(self):
        """Item 5: ``post_compaction_parts`` appends the note beside the tool names."""
        import ast
        import inspect

        from kiro_crew.context_assembly import turn

        tree = ast.parse(inspect.getsource(turn.post_compaction_parts))
        calls = {
            n.func.id
            for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        assert "work_item_note" in calls

    def test_only_the_owner_may_switch_the_setting(self):
        from kiro_crew.shared_crew.teammate_rules import owner_rule_for_config_key

        assert owner_rule_for_config_key("work_ledger.mount_worker_tools") is not None

    def test_the_note_is_booked_as_its_own_block(self):
        from kiro_crew.context_blocks import _MARKERS

        assert ("work_item", r"\[WORK ITEM\]") in _MARKERS
