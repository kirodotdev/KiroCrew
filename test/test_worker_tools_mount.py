"""A conductor-created chat gains ``work_brief`` and ``work_report``, and nothing else.

rfc-dispatched-agent-worker-tools.md, Phase 1: with ``work_ledger.mount_worker_tools``
on, a session a ledger holder created (or one that is bound) whose agent's spec does
not mount ``kirocrew-work`` gets the server for that session only, on the array hosts
and on KAS. The tool policy narrows it to the two worker tools, the ledger routes
refuse the conductor verbs, and the ``[WORK ITEM]`` note appears only while bound.
Off, or for any other session, nothing changes.
"""

from __future__ import annotations

import asyncio
import json

import pytest

import kiro_crew.validation  # noqa: F401 - break the legacy import cycle first
from kiro_crew import work_ledger, worker_tools
from kiro_crew.acp import worker_tools_mount as mount
from kiro_crew.acp.client import AcpClient, ClaudeAcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.config.section_builders import _build_work_ledger_config

CHAT_KEY = "dashboard:chat-42-1798000000"
SPEC = {"tools": ["*"], "mcpServers": {"asana": {"command": "asana-mcp"}}}
WORK_SPEC = {"tools": ["*"], "mcpServers": {"kirocrew-work": {"command": "k"}}}
EXCLUDING_SPECS = [
    {"tools": ["*"], "excludedTools": ["@kirocrew-work"]},
    {"tools": ["*"], "managedToolPolicy": {"excludeServers": ["kirocrew-work"]}},
]


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    worker_tools._reset_for_tests()
    monkeypatch.setattr(worker_tools, "enabled", lambda: True)
    monkeypatch.setattr(work_ledger, "read_binding", lambda key, strict=False: None)
    yield
    worker_tools._reset_for_tests()


def _off(monkeypatch):
    monkeypatch.setattr(worker_tools, "enabled", lambda: False)


def _bind(monkeypatch, key=CHAT_KEY):
    bound = worker_tools._key(key)
    monkeypatch.setattr(
        work_ledger,
        "read_binding",
        lambda k, strict=False: {"conductor": "chat-1", "item_id": "it_1"} if k == bound else None,
    )


def _base() -> list[dict]:
    return [{"name": "kirocrew-core", "command": "x", "args": [], "env": [], "type": "stdio"}]


def _names(servers: list[dict]) -> list[str]:
    return [e["name"] for e in servers]


class TestSetting:
    def test_off_by_default_and_read_as_a_strict_bool(self):
        assert _build_work_ledger_config({}).mount_worker_tools is False
        assert _build_work_ledger_config({"mount_worker_tools": True}).mount_worker_tools is True
        assert _build_work_ledger_config({"mount_worker_tools": "true"}).mount_worker_tools is False

    def test_a_create_reads_no_ledger_while_off(self, monkeypatch):
        _off(monkeypatch)
        from kiro_crew.dashboard.handlers import work_ledger as handlers

        async def _boom(key):
            raise AssertionError("ledger read while off")

        monkeypatch.setattr(handlers, "holds_ledger", _boom)
        assert asyncio.run(worker_tools.creator_holds_ledger("dashboard:chat-1")) is False


class TestSelection:
    def test_a_conductor_created_chat_is_selected_under_both_spellings(self):
        worker_tools.note_conductor_created("chat-42-1798000000")
        assert worker_tools.selected(CHAT_KEY)
        assert worker_tools.selected("dashboard_chat-42-1798000000")

    def test_a_bound_chat_is_selected_without_the_stamp(self, monkeypatch):
        _bind(monkeypatch)
        assert worker_tools.selected(CHAT_KEY)

    def test_off_nothing_is_selected(self, monkeypatch):
        worker_tools.note_conductor_created(CHAT_KEY)
        _off(monkeypatch)
        assert not worker_tools.selected(CHAT_KEY)

    def test_a_spawn_run_child_of_a_mounted_chat_is_not_selected(self):
        """A Crew sub-agent has its own key, unstamped and unbound: it reads ``not_bound``."""
        worker_tools.note_conductor_created(CHAT_KEY)
        assert not worker_tools.selected("subagent:abc123")

    @pytest.mark.parametrize("key", ["dashboard_member-ar-tpm-bot", "slack:C1:1700000000.1"])
    def test_a_bots_thread_and_a_channel_session_never_are(self, key):
        worker_tools.note_conductor_created(key)
        assert not worker_tools.selected(key)

    def test_an_unreadable_binding_fails_closed(self, monkeypatch):
        def _raise(key, strict=False):
            raise OSError("EIO")

        monkeypatch.setattr(work_ledger, "read_binding", _raise)
        assert not worker_tools.selected(CHAT_KEY)

    def test_the_stamp_set_is_bounded(self, monkeypatch):
        monkeypatch.setattr(worker_tools, "_STAMPS_KEPT", 3)
        for n in range(5):
            worker_tools.note_conductor_created(f"chat-{n}")
        assert not worker_tools.conductor_created("chat-0")
        assert worker_tools.conductor_created("chat-4")


class TestSpec:
    def test_a_spec_that_declares_the_server_keeps_its_own(self):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert not worker_tools.mounts_for(CHAT_KEY, WORK_SPEC)
        muted = {"tools": ["*"], "mcpServers": {"kirocrew-work": {"disabled": True}}}
        assert not worker_tools.mounts_for(CHAT_KEY, muted)

    @pytest.mark.parametrize("spec", EXCLUDING_SPECS, ids=["excludedTools", "excludeServers"])
    def test_a_spec_that_withholds_it_whole_gets_nothing(self, spec):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert not worker_tools.mounts_for(CHAT_KEY, spec)

    def test_a_tool_less_or_unread_spec_gets_nothing(self):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert not worker_tools.mounts_for(CHAT_KEY, {"tools": [], "mcpServers": {}})
        assert not worker_tools.mounts_for(CHAT_KEY, None)


class TestToolPolicy:
    def test_only_the_two_worker_tools_are_included(self, monkeypatch):
        worker_tools.note_conductor_created(CHAT_KEY)
        monkeypatch.setattr(worker_tools, "read_spec", lambda agent, work_dir=None: SPEC)
        policy = worker_tools.with_worker_tools_include(
            {"exclude": ["x"], "include": {"kirocrew-core": ["wait"]}}, CHAT_KEY, "specialist"
        )
        assert policy == {
            "exclude": ["x"],
            "include": {"kirocrew-core": ["wait"], "kirocrew-work": ["work_brief", "work_report"]},
        }
        assert worker_tools.with_worker_tools_include(None, CHAT_KEY, "specialist") == {
            "include": {"kirocrew-work": ["work_brief", "work_report"]}
        }

    def test_the_include_refuses_a_conductor_verb_at_call_time(self, monkeypatch):
        """The shared dispatcher reads the include the way claude and codex reach it."""
        from kiro_crew.mcp_shared_policy import _parse_policy_include

        worker_tools.note_conductor_created(CHAT_KEY)
        monkeypatch.setattr(worker_tools, "read_spec", lambda agent, work_dir=None: SPEC)
        include = _parse_policy_include(
            worker_tools.with_worker_tools_include(None, CHAT_KEY, "specialist")["include"]
        )
        assert include["kirocrew-work"] == frozenset({"work_brief", "work_report"})
        assert "work_ledger_record" not in include["kirocrew-work"]

    def test_every_other_answer_is_unchanged(self, monkeypatch):
        monkeypatch.setattr(worker_tools, "read_spec", lambda agent, work_dir=None: SPEC)
        assert worker_tools.with_worker_tools_include(None, CHAT_KEY, "specialist") is None
        worker_tools.note_conductor_created(CHAT_KEY)
        monkeypatch.setattr(worker_tools, "read_spec", lambda agent, work_dir=None: WORK_SPEC)
        assert worker_tools.with_worker_tools_include({}, CHAT_KEY, "kirocrew-conductor") == {}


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


class TestClientAppend:
    def test_a_conductor_created_chat_gains_the_server_with_its_identity(self):
        worker_tools.note_conductor_created(CHAT_KEY)
        out = mount.append_worker_tools_server(_ClientStub(), _base(), SPEC)
        assert _names(out) == ["kirocrew-core", "kirocrew-work"]
        assert {"name": "KIROCREW_SESSION_KEY", "value": CHAT_KEY} in out[-1]["env"]

    def test_a_bound_chat_gains_it_on_load(self, monkeypatch):
        """``session/load`` composes the array again, and the binding alone selects it."""
        _bind(monkeypatch)
        assert _names(mount.append_worker_tools_server(_ClientStub(), _base(), SPEC))[-1] == (
            "kirocrew-work"
        )

    def test_off_or_unselected_the_array_is_unchanged(self, monkeypatch):
        assert mount.append_worker_tools_server(_ClientStub(), _base(), SPEC) == _base()
        worker_tools.note_conductor_created(CHAT_KEY)
        _off(monkeypatch)
        assert mount.append_worker_tools_server(_ClientStub(), _base(), SPEC) == _base()

    def test_kas_leaves_it_to_the_projection(self):
        worker_tools.note_conductor_created(CHAT_KEY)
        stub = _ClientStub()
        stub.backend = ACP_BACKEND_KAS
        assert mount.append_worker_tools_server(stub, _base(), SPEC) == _base()

    def test_a_disabled_server_is_never_mounted(self):
        worker_tools.note_conductor_created(CHAT_KEY)
        out = mount.append_worker_tools_server(
            _ClientStub(), _base(), SPEC, disabled={"kirocrew-work"}
        )
        assert out == _base()

    @pytest.mark.parametrize("spec", EXCLUDING_SPECS, ids=["excludedTools", "excludeServers"])
    def test_a_spec_opt_out_is_never_mounted(self, spec):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert mount.append_worker_tools_server(_ClientStub(), _base(), spec) == _base()


class TestRuntimeMount:
    @staticmethod
    def _run(monkeypatch, backend, *, disabled=False, narrowed=frozenset(), spec=SPEC):
        from kiro_crew.acp import runtime as runtime_mod
        from kiro_crew.acp import session_mcp

        rt = object.__new__(runtime_mod.AcpRuntime)
        rt._acp_backend = backend
        monkeypatch.setattr(worker_tools, "read_spec", lambda agent, work_dir=None: spec)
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
            )
        )

    def test_codex_mounts_it(self, monkeypatch):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert _names(self._run(monkeypatch, ACP_BACKEND_CODEX))[-1] == "kirocrew-work"

    def test_kas_and_off_leave_the_array(self, monkeypatch):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert self._run(monkeypatch, ACP_BACKEND_KAS) == _base()
        _off(monkeypatch)
        assert self._run(monkeypatch, ACP_BACKEND_CODEX) == _base()

    def test_a_switched_off_server_or_tool_withholds_it(self, monkeypatch):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert self._run(monkeypatch, ACP_BACKEND_CODEX, disabled=True) == _base()
        narrowed = frozenset({("kirocrew-work", "work_report")})
        assert self._run(monkeypatch, ACP_BACKEND_CODEX, narrowed=narrowed) == _base()


class TestKasProjection:
    @staticmethod
    def _patch(monkeypatch, *, disabled=False, narrowed=frozenset()):
        from kiro_crew.acp import session_mcp
        from kiro_crew.agent_materialization import managed_mcp

        monkeypatch.setattr(session_mcp, "session_mcp_server_is_disabled", lambda *a, **k: disabled)
        monkeypatch.setattr(session_mcp, "session_mcp_disabled_tools", lambda *a, **k: narrowed)
        monkeypatch.setattr(
            managed_mcp,
            "managed_mcp_spec_entry",
            lambda name, include_opt_in=False: {"command": "kirocrew", "args": ["mcp-work"]},
        )

    def test_it_declares_refs_and_grants_only_the_two_tools(self, monkeypatch):
        self._patch(monkeypatch)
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

    def test_the_grant_is_absent_when_the_mount_is_withheld(self, monkeypatch):
        self._patch(monkeypatch, disabled=True)
        worker_tools.note_conductor_created(CHAT_KEY)
        spec = {"tools": ["*"], "allowedTools": [], "mcpServers": {}}
        assert mount.with_worker_tools(spec, "specialist", CHAT_KEY) is spec
        self._patch(monkeypatch, narrowed=frozenset({("kirocrew-work", "work_brief")}))
        assert mount.with_worker_tools(spec, "specialist", CHAT_KEY) is spec

    def test_unselected_spec_is_unchanged(self, monkeypatch):
        self._patch(monkeypatch)
        spec = dict(SPEC)
        assert mount.with_worker_tools(spec, "specialist", CHAT_KEY) is spec


class TestConductorRoutes:
    @staticmethod
    def _refusal(monkeypatch, operation, spec=SPEC):
        from kiro_crew.dashboard.handlers import work_ledger as caller

        class _Slot:
            agent = "specialist"

        class _State:
            def get_slot(self, key):
                return _Slot() if key == "chat-42-1798000000" else None

        monkeypatch.setattr(worker_tools, "read_spec", lambda agent, work_dir=None: spec)
        monkeypatch.setattr(caller, "_audit", lambda *a, **k: None)
        return asyncio.run(caller._refuse_worker_tools_only(_State(), CHAT_KEY, operation))

    @pytest.mark.parametrize(
        "operation",
        [
            "work_ledger_record",
            "work_ledger_read",
            "work_ledger_rebuild",
            "work_ledger_accept_eval",
        ],
    )
    def test_every_conductor_route_is_refused(self, monkeypatch, operation):
        worker_tools.note_conductor_created(CHAT_KEY)
        response = self._refusal(monkeypatch, operation)
        assert response is not None and response.status == 403
        assert json.loads(response.text)["code"] == "worker_tools_only"

    @pytest.mark.parametrize("operation", ["work_brief", "work_report"])
    def test_the_two_worker_routes_stay_open(self, monkeypatch, operation):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert self._refusal(monkeypatch, operation) is None

    def test_a_spec_that_declares_the_server_keeps_its_conductor_routes(self, monkeypatch):
        worker_tools.note_conductor_created(CHAT_KEY)
        assert self._refusal(monkeypatch, "work_ledger_record", spec=WORK_SPEC) is None

    def test_off_nothing_is_refused(self, monkeypatch):
        worker_tools.note_conductor_created(CHAT_KEY)
        _off(monkeypatch)
        assert self._refusal(monkeypatch, "work_ledger_record") is None


class TestWorkItemNote:
    def test_it_appears_only_while_bound(self, monkeypatch):
        monkeypatch.setattr(worker_tools, "read_spec", lambda agent, work_dir=None: SPEC)
        worker_tools.note_conductor_created(CHAT_KEY)
        assert worker_tools.work_item_note(CHAT_KEY, "specialist") == ""
        _bind(monkeypatch)
        note = worker_tools.work_item_note(CHAT_KEY, "specialist")
        assert note.startswith("[WORK ITEM]\n") and "`work_brief` first" in note

    def test_an_agent_that_mounts_the_server_itself_gets_none(self, monkeypatch):
        monkeypatch.setattr(worker_tools, "read_spec", lambda agent, work_dir=None: WORK_SPEC)
        _bind(monkeypatch)
        assert worker_tools.work_item_note(CHAT_KEY, "kirocrew-worker") == ""

    def test_off_it_never_appears(self, monkeypatch):
        monkeypatch.setattr(worker_tools, "read_spec", lambda agent, work_dir=None: SPEC)
        _bind(monkeypatch)
        _off(monkeypatch)
        assert worker_tools.work_item_note(CHAT_KEY, "specialist") == ""

    def test_the_note_is_booked_as_its_own_block(self):
        from kiro_crew.context_blocks import _MARKERS

        assert ("work_item", r"\[WORK ITEM\]") in _MARKERS
