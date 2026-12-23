"""An app run that requires a harness guarantee (``ctx.spawn.run(require=...)``).

Design: ``docs/request-for-change/rfc-app-run-tool-enforcement.md``, Phase 2. Each
class below is one "Exit, as tests" bullet of that phase, or one of the H3/H17 rows
(``docs/system-specs/modules/harness-parity.md``) the phase amends. Everything is
faked: no harness is started and no model is asked.
"""

from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import required_harness as rh
from kiro_crew.agent_sdk.harness_guarantees import ROUTE_BUNDLE, HarnessGuarantee, guarantee_claim
from kiro_crew.apps.spawn_sdk import SpawnError, SpawnSDK, build_spawn_impl
from kiro_crew.config.loader import KiroCrewAgentConfig

APP = "probe"
AGENT = "probe-bg"
REQ = ["tools_allowlist"]
BOUNDED = {
    "name": AGENT,
    "tools": ["@probe"],
    "includeMcpJson": False,
    "mcpServers": {"probe": {"command": "probe-server"}},
}
# The tools_allowlist floor the claim registry sets for KAS on the bundle route, read
# from the registry so a raised floor moves these tests with it; BELOW is one patch under.
_FLOOR_PARTS = guarantee_claim(
    "kas", ROUTE_BUNDLE, HarnessGuarantee.TOOLS_ALLOWLIST
).min_version  # type: ignore[union-attr]
FLOOR = ".".join(str(p) for p in _FLOOR_PARTS)
BELOW = ".".join(str(p) for p in (*_FLOOR_PARTS[:-1], _FLOOR_PARTS[-1] - 1))
MEMBER_ID = "atlas-0123456789ab"
DM_KEY = f"dashboard:member-{MEMBER_ID}"


def _state(installed: str = "installed", restart_required: bool = False) -> SimpleNamespace:
    return SimpleNamespace(installed=installed, restart_required=restart_required)


class _Host:
    """The machine a required run is judged on, every input a test may move."""

    def __init__(self) -> None:
        self.selectable = {"", "kas", "claude"}
        self.probes: dict[str, SimpleNamespace] = {}
        self.bundle = True
        self.version = FLOOR
        # The claude-agent-acp version on disk: unread by default, so Claude Code
        # holds no claim and a test about the KAS pick is about KAS alone.
        self.claude_version = ""
        #: The Claude Code build the adapter ships, ``""`` when it ships none.
        self.claude_build = (
            "/lab/adapter/node_modules/@anthropic-ai/claude-agent-sdk-linux-x64/claude"
        )
        self.approved = frozenset(REQ)
        self.spec: dict | None = dict(BOUNDED)
        self.lts_refusal: str = ""
        self.startable_calls: list[str] = []


@pytest.fixture
def host(_floor_monkeypatch) -> _Host:
    from kiro_crew import lts_boot
    from kiro_crew.agent_sdk import backend_install, backends, kas_bundle
    from kiro_crew.agent_sdk.drivers import acp as acp_driver
    from kiro_crew.apps import harness_requirements
    from kiro_crew.crewmate_harness import KasUnavailable

    h = _Host()
    m = _floor_monkeypatch
    m.setattr(backends, "selectable_backends", lambda: frozenset(h.selectable))
    m.setattr(backend_install, "probe_backend", lambda b: h.probes.get(b, _state()))
    real_startable = backend_install.startable_now

    def _startable(state, **kw):
        h.startable_calls.append(state.installed)
        return real_startable(state, **kw)

    m.setattr(backend_install, "startable_now", _startable)
    m.setattr(kas_bundle, "kas_route", lambda: SimpleNamespace(bundle=h.bundle))
    m.setattr(kas_bundle, "pinned_version", lambda: h.version)
    m.setattr(acp_driver, "claude_adapter_disk_version", lambda: h.claude_version)
    m.setattr(acp_driver, "claude_required_run_build", lambda: h.claude_build)
    m.setattr(harness_requirements, "approved_requirements", lambda app: h.approved)
    m.setattr(rh, "app_agent_spec", lambda app, agent: h.spec)

    def _lts():
        if h.lts_refusal:
            raise KasUnavailable(h.lts_refusal, "start the gateway again")

    m.setattr(lts_boot, "refuse_unstartable_kas", _lts)
    return h


def _cfg(acp_backend: str = "claude", pin: str | None = None) -> SimpleNamespace:
    agents = {}
    if pin is not None:
        agents["atlas"] = KiroCrewAgentConfig(
            member_id=MEMBER_ID, kiro_agent="atlas", acp_backend=pin
        )
    return SimpleNamespace(
        agent=SimpleNamespace(
            acp_backend=acp_backend, member_acp_backend="kas", kas_bundle=False, acp_failover=None
        ),
        agents=agents,
    )


@pytest.fixture
def audit(_floor_monkeypatch) -> list[dict]:
    """Every Security Event Log row a refusal or a start writes."""
    import kiro_crew.apps.spawn_sdk as spawn_sdk
    import kiro_crew.sel as sel_mod

    rows: list[dict] = []
    recorder = SimpleNamespace(log_tool_invocation=lambda **kw: rows.append(kw))
    _floor_monkeypatch.setattr(sel_mod, "sel", lambda: recorder)
    _floor_monkeypatch.setattr(spawn_sdk, "sel", lambda: recorder)
    return rows


class _FakeManager:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def spawn(self, task: str, **kwargs: object) -> object:
        self.calls.append({"task": task, **kwargs})
        return types.SimpleNamespace(id="sub-1", error="")


@pytest.fixture
def sdk(_floor_monkeypatch, host):
    """``ctx.spawn`` for app ``probe`` over a fake manager, its config the owner's."""
    import kiro_crew.apps.spawn_sdk as spawn_sdk
    from kiro_crew.config.loader import KiroCrewConfig

    _floor_monkeypatch.setattr(
        spawn_sdk,
        "list_agents",
        lambda: [types.SimpleNamespace(name=AGENT, filename=f"{APP}--{AGENT}.json")],
    )
    _floor_monkeypatch.setattr(spawn_sdk, "_app_spawn_model", lambda app, agent: "")
    host.config = _cfg()
    _floor_monkeypatch.setattr(
        KiroCrewConfig, "load", classmethod(lambda _cls, *a, **k: host.config)
    )
    mgr = _FakeManager()
    return SpawnSDK(APP, build_spawn_impl(mgr)), mgr


def _run(coro):
    return asyncio.run(coro)


# ── No require: today's spawn ──────────────────────────────────────────────


class TestNoRequire:
    def test_spawn_kwargs_are_byte_identical_to_today(self, sdk, audit):
        spawn, mgr = sdk
        assert _run(spawn.run("t", AGENT)) == "sub-1"
        assert mgr.calls == [
            {
                "task": "t",
                "agent": AGENT,
                "silent": False,
                "approval_mode": "auto",
                "model": None,
                "app": APP,
                "keep": False,
                "_agent_prevalidated": True,
            }
        ]
        assert audit == []

    def test_the_sdk_does_not_pass_require_to_the_impl(self):
        seen: list[dict] = []

        async def _impl(task, agent, silent, model, app, **kw):
            seen.append(kw)
            return "id"

        assert _run(SpawnSDK(APP, _impl).run("t", AGENT)) == "id"
        assert _run(SpawnSDK(APP, _impl).run("t", AGENT, require=[])) == "id"
        assert seen == [{}, {}]

    def test_an_old_impl_refuses_require_with_an_empty_code(self):
        async def _old(task, agent, silent, model, app, *, keep=False):
            return "id"

        with pytest.raises(SpawnError) as raised:
            _run(SpawnSDK(APP, _old).run("t", AGENT, require=REQ))
        assert raised.value.code == ""


# ── Step 1 and step 2 ──────────────────────────────────────────────────────


class TestUnknownRequirement:
    @pytest.mark.parametrize("bad", [["no_such"], [7], ["tools_allowlist", "x"]])
    def test_an_unknown_name_refuses(self, sdk, audit, bad):
        spawn, mgr = sdk
        with pytest.raises(SpawnError) as raised:
            _run(spawn.run("t", AGENT, require=bad))
        assert raised.value.code == rh.UNKNOWN_REQUIREMENT
        assert mgr.calls == []

    def test_a_bare_string_refuses(self, sdk):
        spawn, mgr = sdk
        with pytest.raises(SpawnError):
            _run(spawn.run("t", AGENT, require="tools_allowlist"))  # type: ignore[arg-type]
        assert mgr.calls == []


class TestNoGrant:
    def test_requirement_not_enabled_nothing_spawned_one_audit_row(self, sdk, audit, host):
        host.approved = frozenset()
        spawn, mgr = sdk
        with pytest.raises(SpawnError) as raised:
            _run(spawn.run("t", AGENT, require=REQ))
        assert raised.value.code == rh.REQUIREMENT_NOT_ENABLED
        assert mgr.calls == []
        assert len(audit) == 1
        row = audit[0]
        assert row["outcome"] == "denied" and row["error"] == rh.REQUIREMENT_NOT_ENABLED
        assert row["metadata"]["app"] == APP
        assert row["metadata"]["require_reasons"] == {
            "tools_allowlist": "not approved by the owner"
        }

    def test_the_app_sees_the_code_and_not_the_reasons(self, sdk, host):
        host.approved = frozenset()
        spawn, _ = sdk
        with pytest.raises(SpawnError) as raised:
            _run(spawn.run("t", AGENT, require=REQ))
        assert "not approved by the owner" not in str(raised.value)


# ── Step 3 ─────────────────────────────────────────────────────────────────


class TestSpecNotBounded:
    @pytest.mark.parametrize(
        "spec",
        [
            {**BOUNDED, "tools": "*"},
            {**BOUNDED, "tools": ["*"]},
            {k: v for k, v in BOUNDED.items() if k != "includeMcpJson"},
            {**BOUNDED, "includePowers": True},
            {**BOUNDED, "tools": ["@probe", "use_subagent"]},
            {**BOUNDED, "tools": ["@probe", "tool_search"]},
        ],
        ids=["star", "star-list", "mcp-json-absent", "powers", "use_subagent", "tool_search"],
    )
    def test_each_rule_refuses(self, sdk, host, spec):
        host.spec = spec
        spawn, mgr = sdk
        with pytest.raises(SpawnError) as raised:
            _run(spawn.run("t", AGENT, require=REQ))
        assert raised.value.code == rh.SPEC_NOT_BOUNDED
        assert mgr.calls == []

    def test_an_unreadable_spec_is_not_bounded(self, sdk, host):
        host.spec = None
        spawn, mgr = sdk
        with pytest.raises(SpawnError) as raised:
            _run(spawn.run("t", AGENT, require=REQ))
        assert raised.value.code == rh.SPEC_NOT_BOUNDED
        assert mgr.calls == []

    def test_the_app_spec_is_read_from_the_apps_own_agent_file(self, _floor_monkeypatch, tmp_path):
        import kiro_crew.agent_discovery as discovery

        (tmp_path / f"{APP}--{AGENT}.json").write_text(json.dumps(BOUNDED), encoding="utf-8")
        (tmp_path / f"other--{AGENT}.json").write_text(
            json.dumps({**BOUNDED, "tools": "*"}), encoding="utf-8"
        )
        _floor_monkeypatch.setattr(discovery, "_kiro_agents_dir", lambda: tmp_path)
        _floor_monkeypatch.setattr(
            discovery,
            "list_agents",
            lambda: [
                SimpleNamespace(name=AGENT, filename=f"other--{AGENT}.json"),
                SimpleNamespace(name=AGENT, filename=f"{APP}--{AGENT}.json"),
            ],
        )
        assert rh.app_agent_spec(APP, AGENT) == BOUNDED
        assert rh.app_agent_spec("nobody", AGENT) is None


# ── Steps 4-6: the pick ────────────────────────────────────────────────────


class TestThePick:
    def test_owner_on_claude_code_with_no_adapter_version_starts_on_kas(self, sdk, audit, host):
        spawn, mgr = sdk
        assert _run(spawn.run("t", AGENT, require=REQ)) == "sub-1"
        (call,) = mgr.calls
        assert call["backend"] == "kas"
        assert call["require"] == ("tools_allowlist",)
        # The audit fields of a started run.
        (row,) = audit
        assert row["outcome"] == "allowed"
        assert row["session_key"] == "subagent:sub-1"
        assert row["metadata"]["require"] == "tools_allowlist"
        assert row["metadata"]["backend"] == "kas"
        assert row["metadata"]["route"] == "bundle"
        assert row["metadata"]["engine_version"] == FLOOR

    def test_a_pin_above_the_floor_qualifies(self, host):
        host.version = "0.70.0-node22.23.4-al2.2"
        pick = rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert pick.backend == "kas" and pick.engine_version == host.version

    def test_kas_denied_by_governance_refuses(self, sdk, host):
        host.selectable = {"", "claude"}
        spawn, mgr = sdk
        with pytest.raises(SpawnError) as raised:
            _run(spawn.run("t", AGENT, require=REQ))
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert mgr.calls == []

    @pytest.mark.parametrize(
        "probe", [_state("unknown"), _state("missing"), _state("installed", True)]
    )
    def test_a_kas_probe_that_is_not_startable_refuses(self, host, probe):
        host.probes["kas"] = probe
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert raised.value.code == rh.NO_ENFORCING_HARNESS

    def test_lts_build_kas_probe_unknown_refuses(self, host, _floor_monkeypatch):
        from kiro_crew import edition

        _floor_monkeypatch.setattr(edition, "is_lts", lambda: True)
        host.probes["kas"] = _state("unknown")
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert raised.value.reasons["kas"] == "probe reads unknown"

    @pytest.mark.parametrize("version", [BELOW, "", "not-a-version"])
    def test_a_pin_or_override_below_the_floor_or_unknown_refuses(self, host, version):
        # ``pinned_version`` is the pin, or a ``KIROCREW_KAS_VERSION`` override.
        host.version = version
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert "floor" in raised.value.reasons["kas"]

    def test_the_relay_route_has_no_claim(self, host):
        host.bundle = False
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert "relay" in raised.value.reasons["kas"]

    def test_the_shared_startable_check_is_read_and_failover_is_not(self, host, _floor_monkeypatch):
        from kiro_crew import acp_failover_chain

        def _read_failover():
            raise AssertionError("a required run read agent.acp_failover")

        _floor_monkeypatch.setattr(acp_failover_chain, "_failover_block", _read_failover)
        pick = rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert pick.backend == "kas"
        assert host.startable_calls, "the pick did not ask agent_sdk's startable_now"
        info = SimpleNamespace(require=("tools_allowlist",), backend="kas")
        assert (
            acp_failover_chain.runtime_hop_verdict(info, RuntimeError(), shutting_down=False)
            is None
        )

    def test_the_spawn_endpoint_and_the_hop_read_the_same_rule(self):
        from kiro_crew.acp_failover_chain import can_start
        from kiro_crew.agent_sdk.backend_install import startable_now

        for state in (_state(), _state("unknown"), _state("missing"), _state("installed", True)):
            assert can_start(state) is startable_now(state)
        assert startable_now(_state("unknown")) is True
        assert startable_now(_state("unknown"), unknown_blocks=True) is False


# ── Phase 3: Claude Code holds the claim ───────────────────────────────────


class TestClaudeCodeClaim:
    def test_owner_on_claude_code_with_a_tested_adapter_starts_on_claude(self, sdk, audit, host):
        host.claude_version = "0.115.4"
        spawn, mgr = sdk
        assert _run(spawn.run("t", AGENT, require=REQ)) == "sub-1"
        (call,) = mgr.calls
        assert call["backend"] == "claude"
        (row,) = audit
        assert row["metadata"]["backend"] == "claude"
        assert row["metadata"]["route"] == ""
        assert row["metadata"]["engine_version"] == "0.115.4"

    def test_kas_not_installed_claude_code_qualifies_alone(self, host):
        host.claude_version = "0.115.0"
        host.probes["kas"] = _state("missing")
        pick = rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg("kas"))
        assert (pick.backend, pick.route, pick.engine_version) == ("claude", "", "0.115.0")
        assert "kas" in pick.passed_over

    def test_owner_on_kas_keeps_kas_when_both_qualify(self, host):
        host.claude_version = "0.115.0"
        assert rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg("kas")).backend == "kas"

    def test_a_harness_profile_default_is_refused_and_its_base_still_qualifies(
        self, host, tmp_path
    ):
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.config.loader_locations import config_path

        table = {"claude-work": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": str(tmp_path)}}}
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        agent = {"acp_backend": "claude-work", "harness_profiles": table}
        path.write_text(json.dumps({"agent": agent}), encoding="utf-8")
        # Loaded as the gateway loads it: the default reads as its base, ``claude``.
        cfg = KiroCrewConfig.load()
        assert cfg.agent.acp_backend == "claude"
        host.claude_version = "0.115.0"
        host.probes["kas"] = _state("missing")
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(REQ, app=APP, agent=AGENT, config=cfg)
        # Never the base's own sign-in in the profile's place (Phase 1).
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert raised.value.detail == rh.PROFILE_REFUSED
        assert rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg()).backend == "claude"

    @pytest.mark.parametrize(
        "version,why",
        [
            ("0.114.9", "below the tools_allowlist floor"),
            ("0.116.0", "at or above the tools_allowlist ceiling"),
            ("1.0.0", "at or above the tools_allowlist ceiling"),
            ("", "below the tools_allowlist floor"),
            ("wrapper", "below the tools_allowlist floor"),
        ],
    )
    def test_an_adapter_outside_the_tested_range_or_unread_does_not_qualify(
        self, host, version, why
    ):
        host.claude_version = version
        host.selectable = {"", "claude"}
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert why in raised.value.reasons["claude"]

    @pytest.mark.parametrize(
        "tools", [["@probe/probe_note"], ["@probe", "@probe/probe_note"]], ids=["one", "mixed"]
    )
    def test_a_one_tool_row_leaves_claude_code_out_and_kas_in(self, host, tools):
        host.claude_version = "0.115.0"
        host.spec = {**BOUNDED, "tools": tools}
        pick = rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert pick.backend == "kas"
        assert "mcp_tool_row" in pick.passed_over["claude"]

    def test_a_one_tool_row_with_no_kas_refuses(self, host):
        host.claude_version = "0.115.0"
        host.spec = {**BOUNDED, "tools": ["@probe/probe_note"]}
        host.selectable = {"", "claude"}
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert "mcp_tool_row" in raised.value.reasons["claude"]

    def test_the_cold_start_check_reads_the_adapter_again(self, host):
        """Planned on 0.115.0; the owner moves the adapter to 0.116.0 before it starts."""
        host.claude_version = "0.115.0"
        host.selectable = {"", "claude"}
        assert rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg()).backend == "claude"
        host.claude_version = "0.116.0"
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.required_backend_pick(REQ, "claude", app=APP, agent=AGENT, config=_cfg())
        assert raised.value.code == rh.NO_ENFORCING_HARNESS

    def test_an_adapter_without_its_own_claude_code_build_does_not_qualify(self, host):
        """A required run runs the adapter's bundled build only; without it, no claim."""
        host.claude_version = "0.115.0"
        host.claude_build = ""
        host.selectable = {"", "claude"}
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert "ships no Claude Code build" in raised.value.reasons["claude"]

    def test_without_the_bundled_build_kas_still_qualifies(self, host):
        host.claude_version = "0.115.0"
        host.claude_build = ""
        pick = rh.plan_required_run(REQ, app=APP, agent=AGENT, config=_cfg())
        assert pick.backend == "kas"
        assert "ships no Claude Code build" in pick.passed_over["claude"]

    def test_the_engine_build_check_reads_claude_code_only(self, host):
        host.claude_build = ""
        assert rh.pre_spawn_engine_missing("kas") == ""
        assert rh.pre_spawn_engine_missing("codex") == ""
        assert rh.pre_spawn_engine_missing("claude")
        host.claude_build = "/lab/claude"
        assert rh.pre_spawn_engine_missing("claude") == ""

    def test_the_pre_spawn_version_is_read_per_backend(self, host):
        from kiro_crew.agent_sdk.harness_guarantees import ROUTE_BUNDLE, ROUTE_DEFAULT

        host.claude_version = "0.115.2"
        assert rh.pre_spawn_version(ROUTE_DEFAULT, "claude") == "0.115.2"
        assert rh.pre_spawn_version(ROUTE_BUNDLE, "kas") == FLOOR
        assert rh.pre_spawn_version(ROUTE_DEFAULT, "codex") == ""
        assert rh.pre_spawn_version("relay", "kas") == ""


class TestLtsRefusal:
    def test_refuse_unstartable_kas_reads_as_no_enforcing_harness(self, sdk, audit, host):
        host.lts_refusal = "kas cannot start: the bundle is absent"
        spawn, mgr = sdk
        with pytest.raises(SpawnError) as raised:
            _run(spawn.run("t", AGENT, require=REQ))
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert mgr.calls == []
        (row,) = audit
        assert "the bundle is absent" in row["metadata"]["require_reasons"]["kas"]

    def test_the_cold_start_check_meets_it_too(self, host):
        host.lts_refusal = "kas cannot start"
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.required_backend_pick(REQ, "kas", app=APP, agent=AGENT, config=_cfg())
        assert raised.value.code == rh.NO_ENFORCING_HARNESS

    def test_it_applies_only_to_kas(self, host):
        host.lts_refusal = "kas cannot start"
        rh._refuse_lts("claude", {})
        rh._refuse_lts("kiro", {})
        with pytest.raises(rh.RequiredHarnessUnavailable):
            rh._refuse_lts("kas", {})


class TestRouteFor:
    def test_kas_takes_the_bundle_or_the_relay(self, host):
        from kiro_crew.agent_sdk.harness_guarantees import ROUTE_BUNDLE, ROUTE_RELAY

        host.bundle = True
        assert rh.route_for("kas") == ROUTE_BUNDLE
        host.bundle = False
        assert rh.route_for("kas") == ROUTE_RELAY

    @pytest.mark.parametrize("backend", ["claude", "kiro", "codex", ""])
    def test_every_other_backend_has_no_route(self, host, backend):
        host.bundle = True
        assert rh.route_for(backend) == ""


# ── The pre-gate check at cold start ───────────────────────────────────────


def _info(backend: str | None = "kas", require=("tools_allowlist",), parent: str = ""):
    return SimpleNamespace(
        require=require, backend=backend, app=APP, parent_session_key=parent, error_code=""
    )


@pytest.fixture
def owner_config(_floor_monkeypatch, host):
    from kiro_crew.config.loader import KiroCrewConfig

    host.config = _cfg()
    _floor_monkeypatch.setattr(
        KiroCrewConfig, "load", classmethod(lambda _cls, *a, **k: host.config)
    )
    return host


class TestColdStart:
    def test_a_run_that_requires_nothing_has_no_pick(self, owner_config):
        assert _run(rh.cold_start_pick(_info(require=()), AGENT)) is None

    def test_a_qualifying_harness_hands_the_gate_its_pick(self, owner_config):
        pick = _run(rh.cold_start_pick(_info(), AGENT))
        assert isinstance(pick, rh.StartableRequiredPick) and pick.backend == "kas"

    def test_a_harness_made_unselectable_refuses_before_the_gate(
        self, owner_config, _floor_monkeypatch
    ):
        """Planned on KAS, then KAS denied: refused, and the gate is never asked."""
        from kiro_crew import members

        assert rh.plan_required_run(REQ, app=APP, agent=AGENT).backend == "kas"
        owner_config.selectable = {"", "claude"}

        def _gate(*a, **k):
            raise AssertionError("the gate was asked to degrade a required pick")

        _floor_monkeypatch.setattr(members, "select_provider_backend", _gate)
        info = _info()
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            _run(rh.cold_start_pick(info, AGENT))
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert info.error_code == rh.NO_ENFORCING_HARNESS
        assert info.backend == "kas", "the run was moved"

    def test_a_queued_run_whose_harness_was_removed_is_refused_when_it_leaves(self, owner_config):
        """Accepted and queued while KAS qualified; KAS is uninstalled meanwhile."""
        info = _info()
        owner_config.probes["kas"] = _state("missing")
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            _run(rh.cold_start_pick(info, AGENT))
        assert raised.value.code == rh.NO_ENFORCING_HARNESS

    def test_a_backend_never_picked_is_refused(self, owner_config):
        with pytest.raises(rh.RequiredHarnessUnavailable):
            _run(rh.cold_start_pick(_info(backend=None), AGENT))

    def test_the_refusal_is_a_runtime_error_that_leads_with_its_code(self, owner_config):
        owner_config.selectable = set()
        with pytest.raises(RuntimeError, match=r"^no_enforcing_harness: "):
            _run(rh.cold_start_pick(_info(), AGENT))

    def test_run_turn_checks_before_the_session_is_acquired(self):
        """Every cold start, a queued run's and a continue's, passes ``_run_inner_impl``."""
        src = (
            Path(__file__).resolve().parents[1] / "src/kiro_crew/subagent_manager/run_turn.py"
        ).read_text(encoding="utf-8")
        body = src[src.index("async def _run_inner_impl(") :]
        check = body.index("cold_start_pick(info, agent)")
        acquire = body.index("_session.acquire_session(")
        assert check < acquire

    def test_a_queued_run_whose_grant_was_removed_is_refused_and_audited(self, owner_config, audit):
        owner_config.approved = frozenset()
        info = _info()
        with pytest.raises(rh.RequiredHarnessUnavailable):
            _run(rh.cold_start_pick(info, AGENT))
        assert info.error_code == rh.REQUIREMENT_NOT_ENABLED
        (row,) = audit
        assert row["outcome"] == "denied" and row["tool_name"] == "spawn_cold_start"
        assert row["error"] == rh.REQUIREMENT_NOT_ENABLED
        assert row["metadata"]["app"] == APP and row["metadata"]["agent"] == AGENT
        assert row["metadata"]["require_refusal"] == rh.REQUIREMENT_NOT_ENABLED
        assert row["metadata"]["require_reasons"] == {
            "tools_allowlist": "not approved by the owner"
        }

    def test_a_cold_start_that_qualifies_writes_no_denied_row(self, owner_config, audit):
        assert _run(rh.cold_start_pick(_info(), AGENT)) is not None
        assert audit == []


def _live_pick(host) -> rh.StartableRequiredPick:
    """The pick a live required run's session holds: checked once, when it started."""
    return rh.required_backend_pick(REQ, "kas", app=APP, agent=AGENT, config=host.config)


_REPLACEMENT_SITES = [
    ("src/kiro_crew/session_compaction.py", "**allocation_identity(owner, key, session)"),
    (
        "src/kiro_crew/session_lifecycle_parts/teardown.py",
        "functools.partial(allocation_identity, owner, key, session)",
    ),
    (
        "src/kiro_crew/session_lifecycle_parts/turn_stop.py",
        "self._respawn_as(key, allocation_identity(owner, key, session))",
    ),
    (
        "src/kiro_crew/session_allocation_parts/get_or_create.py",
        "allocation_identity(owner, key, session).items()",
    ),
]


class TestEveryReplacementIsCheckedAgain:
    """A reset, turn-stop or teardown successor, a compaction or held restart and a tier
    recycle all reach ``get_or_create`` with the live session's stored pick
    (``allocation_identity``); :func:`recheck_replayed_pick` runs the check there."""

    @pytest.mark.parametrize(
        "change, code",
        [
            ("kas_unselectable", rh.NO_ENFORCING_HARNESS),
            ("kas_missing", rh.NO_ENFORCING_HARNESS),
            ("grant_revoked", rh.REQUIREMENT_NOT_ENABLED),
            ("spec_widened", rh.SPEC_NOT_BOUNDED),
            ("lts_refuses_kas", rh.NO_ENFORCING_HARNESS),
        ],
    )
    def test_a_successor_after_the_change_is_refused_and_never_degrades(
        self, owner_config, audit, change, code
    ):
        pick = _live_pick(owner_config)
        if change == "kas_unselectable":
            owner_config.selectable = {"", "claude"}
        elif change == "kas_missing":
            owner_config.probes["kas"] = _state("missing")
        elif change == "grant_revoked":
            owner_config.approved = frozenset()
        elif change == "spec_widened":
            owner_config.spec = {**BOUNDED, "tools": "*"}
        else:
            owner_config.lts_refusal = "kas cannot start"
        kwargs = {"required_pick": pick, "agent": AGENT}
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            _run(rh.recheck_replayed_pick(kwargs))
        assert raised.value.code == code
        # Nothing new was handed on for a factory to start, on KAS or degraded elsewhere.
        assert kwargs["required_pick"] is pick
        (row,) = audit
        assert row["outcome"] == "denied" and row["tool_name"] == "session_restart"
        assert row["error"] == code and row["metadata"]["app"] == APP

    def test_a_successor_that_still_qualifies_gets_a_fresh_pick(self, owner_config, audit):
        pick = _live_pick(owner_config)
        kwargs = {"required_pick": pick}
        fresh = _run(rh.recheck_replayed_pick(kwargs))
        assert fresh is kwargs["required_pick"] and fresh is not pick
        assert (fresh.backend, fresh.require, fresh.app, fresh.agent) == (
            "kas",
            ("tools_allowlist",),
            APP,
            AGENT,
        )
        assert audit == []

    def test_the_pick_names_who_it_was_checked_for(self, owner_config):
        pick = rh.required_backend_pick(
            REQ, "kas", app=APP, agent=AGENT, session_key="", config=owner_config.config
        )
        assert (pick.app, pick.agent, pick.origin_session_key) == (APP, AGENT, "")
        planned = rh.plan_required_run(REQ, app=APP, agent=AGENT, config=owner_config.config)
        assert (planned.app, planned.agent, planned.origin_session_key) == (APP, AGENT, "")

    def test_a_pick_that_names_no_app_is_refused(self, owner_config, audit):
        bare = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            _run(rh.recheck_replayed_pick({"required_pick": bare}))
        assert raised.value.code == rh.REQUIREMENT_NOT_ENABLED

    def test_an_unreadable_pick_is_refused(self, owner_config):
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            _run(rh.recheck_replayed_pick({"required_pick": "kas"}))
        assert raised.value.code == rh.NO_ENFORCING_HARNESS

    def test_a_session_with_no_pick_is_untouched(self, owner_config, audit):
        kwargs = {"backend_override": "kas"}
        assert _run(rh.recheck_replayed_pick(kwargs)) is None
        assert kwargs == {"backend_override": "kas"} and audit == []

    @pytest.mark.parametrize(
        "path, call",
        _REPLACEMENT_SITES,
        ids=["compaction-restart", "teardown-respawn", "turn-stop-respawn", "tier-recycle"],
    )
    def test_each_replacement_replays_the_identity_into_the_allocation(self, path, call):
        """Each replacement carries the stored pick into ``get_or_create``, whose re-check
        is the one place they all pass before a provider is built."""
        root = Path(__file__).resolve().parents[1]
        assert call in (root / path).read_text(encoding="utf-8")
        respawn = (root / "src/kiro_crew/session_lifecycle_parts/turn_stop.py").read_text(
            encoding="utf-8"
        )
        body = respawn[respawn.index("async def _respawn_as(") :]
        assert "owner.get_or_create(key, **identity)" in body[:2000]


class TestTheGate:
    def test_the_gate_never_raises_for_a_required_pick(self, _floor_monkeypatch):
        """H3: the gate takes a confirmed required pick, outranks every input, never raises."""
        from kiro_crew.agent_sdk import backends
        from kiro_crew.members import select_provider_backend

        pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)

        def _not_consulted():
            raise AssertionError("the gate re-judged a pick the pre-gate check confirmed")

        _floor_monkeypatch.setattr(backends, "selectable_backends", _not_consulted)
        assert (
            select_provider_backend(
                "subagent:x",
                "claude",
                "claude",
                backend_override="claude",
                crew_backend=None,
                required_pick=pick,
            )
            == "kas"
        )

    def test_the_provider_factory_hands_its_pick_to_the_gate(self):
        import inspect

        from kiro_crew.config import loader_config

        src = inspect.getsource(loader_config)
        assert "required_pick=required_pick" in src


# ── A Bot's pin ────────────────────────────────────────────────────────────


class TestTheBotPin:
    def test_a_pin_with_no_claim_refuses(self, host):
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(
                REQ, app=APP, agent=AGENT, session_key=DM_KEY, config=_cfg(pin="claude")
            )
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        # The pin is the only candidate: KAS, which qualifies, is not taken instead.
        assert "kas" in raised.value.reasons and "pin" in raised.value.reasons["kas"]

    def test_a_pin_that_cannot_start_refuses(self, host):
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(
                REQ, app=APP, agent=AGENT, session_key=DM_KEY, config=_cfg(pin="no-such")
            )
        assert raised.value.code == rh.NO_ENFORCING_HARNESS

    def test_a_pin_to_a_harness_profile_refuses(self, host, tmp_path):
        from kiro_crew.agent_sdk import harness_profiles as hp

        hp.install(
            hp.parse_harness_profiles(
                {"claude-work": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": str(tmp_path)}}}
            )
        )
        host.claude_version = "0.115.0"
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.plan_required_run(
                REQ, app=APP, agent=AGENT, session_key=DM_KEY, config=_cfg(pin="claude-work")
            )
        assert raised.value.detail == rh.PROFILE_REFUSED

    def test_a_pin_to_the_base_is_admitted_under_a_profile_default(self, host, tmp_path):
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.config.loader_locations import config_path

        table = {"claude-work": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": str(tmp_path)}}}
        bot = {"member_id": MEMBER_ID, "kiro_agent": "atlas", "acp_backend": "claude"}
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        agent = {"acp_backend": "claude-work", "harness_profiles": table}
        path.write_text(json.dumps({"agent": agent, "agents": {"atlas": bot}}), encoding="utf-8")
        cfg = KiroCrewConfig.load()
        assert cfg.agent.acp_backend == "claude"
        assert cfg.agents["atlas"].acp_backend == "claude"
        host.claude_version = "0.115.0"
        # The Bot chose the base's own sign-in, so the profile default does not refuse.
        pick = rh.plan_required_run(REQ, app=APP, agent=AGENT, session_key=DM_KEY, config=cfg)
        assert pick.backend == "claude"

    def test_a_pin_on_the_claimed_harness_is_the_pick(self, host):
        pick = rh.plan_required_run(
            REQ, app=APP, agent=AGENT, session_key=DM_KEY, config=_cfg(pin="kas")
        )
        assert pick.backend == "kas"


# ── Continue ───────────────────────────────────────────────────────────────


class TestContinue:
    @pytest.fixture(autouse=True)
    def _paths(self, tmp_path, _floor_monkeypatch):
        for var, sub in (("KIROCREW_HOME", "home"), ("KIROCREW_WORKSPACE", "workspace")):
            path = tmp_path / sub
            path.mkdir()
            _floor_monkeypatch.setenv(var, str(path))

    def test_require_is_stored_beside_backend(self):
        from kiro_crew import subagent_persistence as sp

        sp.create_agent_folder(
            "sub-r", task="t", app=APP, backend="kas", require=("tools_allowlist",)
        )
        row = sp.read_state("sub-r")
        assert row["backend"] == "kas" and row["require"] == ["tools_allowlist"]
        sp.create_agent_folder("sub-n", task="t", app=APP)
        assert "require" not in sp.read_state("sub-n")

    def test_a_continue_after_restart_reads_require_and_starts_on_the_same_harness(
        self, owner_config
    ):
        from kiro_crew.subagent_manager.continuation import _run_require

        row = {"backend": "kas", "require": ["tools_allowlist"]}
        require = _run_require(None, row)
        assert require == ("tools_allowlist",)
        pick = _run(rh.cold_start_pick(_info(backend=row["backend"], require=require), AGENT))
        assert pick.backend == "kas"

    def test_a_continue_whose_harness_dropped_out_refuses_and_never_moves(self, owner_config):
        from kiro_crew.subagent_manager.continuation import _run_require

        owner_config.selectable = {"", "claude"}
        info = _info(require=_run_require(None, {"backend": "kas", "require": REQ}))
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            _run(rh.cold_start_pick(info, AGENT))
        assert raised.value.code == rh.NO_ENFORCING_HARNESS
        assert info.backend == "kas"

    def test_a_row_without_require_continues_as_today(self, owner_config):
        from kiro_crew.subagent_manager.continuation import _run_require

        assert _run_require(None, {"backend": "kas"}) == ()
        assert _run(rh.cold_start_pick(_info(require=()), AGENT)) is None

    def test_a_malformed_stored_require_refuses_rather_than_runs_unchecked(self, owner_config):
        from kiro_crew.subagent_manager.continuation import _run_require

        for raw in ("tools_allowlist", [1], {"x": 1}):
            require = _run_require(None, {"backend": "kas", "require": raw})
            assert require
            with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
                _run(rh.cold_start_pick(_info(require=require), AGENT))
            assert raised.value.code == rh.UNKNOWN_REQUIREMENT

    def test_the_live_record_wins(self):
        from kiro_crew.subagent_manager.continuation import _run_require

        live = SimpleNamespace(require=("tools_allowlist",))
        assert _run_require(live, {"require": ["x"]}) == ("tools_allowlist",)
        assert _run_require(SimpleNamespace(require=()), {"require": REQ}) == ()

    def test_the_continuation_passes_require_into_the_spawn(self):
        src = (
            Path(__file__).resolve().parents[1] / "src/kiro_crew/subagent_manager/continuation.py"
        ).read_text(encoding="utf-8")
        assert '**({"require": run_require} if run_require else {})' in src


# ── can_require ────────────────────────────────────────────────────────────


class TestCanRequire:
    @pytest.mark.parametrize(
        "move, code",
        [
            (lambda h: None, "ok"),
            (lambda h: setattr(h, "approved", frozenset()), rh.REQUIREMENT_NOT_ENABLED),
            (lambda h: setattr(h, "spec", {**BOUNDED, "tools": "*"}), rh.SPEC_NOT_BOUNDED),
            (lambda h: setattr(h, "selectable", {""}), rh.NO_ENFORCING_HARNESS),
            (lambda h: setattr(h, "version", "0.1.0"), rh.NO_ENFORCING_HARNESS),
        ],
        ids=["ok", "no-grant", "unbounded", "no-harness", "old-engine"],
    )
    def test_it_answers_as_run_would_and_spawns_nothing(self, sdk, audit, host, move, code):
        spawn, mgr = sdk
        move(host)
        assert _run(spawn.can_require(REQ, AGENT)) == code
        assert mgr.calls == [] and audit == []
        if code == "ok":
            assert _run(spawn.run("t", AGENT, require=REQ)) == "sub-1"
        else:
            with pytest.raises(SpawnError) as raised:
                _run(spawn.run("t", AGENT, require=REQ))
            assert raised.value.code == code

    def test_an_unknown_name_or_a_bare_string(self, sdk):
        spawn, _ = sdk
        assert _run(spawn.can_require(["nope"], AGENT)) == rh.UNKNOWN_REQUIREMENT
        assert _run(spawn.can_require("tools_allowlist", AGENT)) == rh.UNKNOWN_REQUIREMENT  # type: ignore[arg-type]


# ── Session start (the KAS harness) ────────────────────────────────────────


def test_check_session_engine():
    pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
    rh.check_session_engine(pick, bundle=True, engine_version=FLOOR)
    for bundle, version in ((True, BELOW), (True, ""), (False, FLOOR)):
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.check_session_engine(pick, bundle=bundle, engine_version=version)
        assert raised.value.code == rh.NO_ENFORCING_HARNESS


def test_check_sent_entry():
    batch = [{"id": AGENT, "tools": ["@probe"]}, {"id": "other", "tools": ["*"]}]
    rh.check_sent_entry(batch, AGENT, ["@probe"])
    for bad in (
        [{"id": AGENT, "tools": ["@probe", "invoke_sub_agent"]}],
        [{"id": AGENT, "tools": "*"}],
        [{"id": "other", "tools": []}],
    ):
        with pytest.raises(rh.RequiredHarnessUnavailable) as raised:
            rh.check_sent_entry(bad, AGENT, ["@probe"])
        assert raised.value.code == rh.SPEC_NOT_BOUNDED


def test_the_session_pick_table():
    pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
    assert rh.session_pick("subagent:a") is None
    rh.note_session_pick("subagent:a", pick)
    try:
        assert rh.session_pick("subagent:a") is pick
        assert rh.session_pick("subagent:b") is None and rh.session_pick("") is None
    finally:
        rh.forget_session_pick("subagent:a")
    assert rh.session_pick("subagent:a") is None


# ── Every start of the session, a rebuilt one's included ───────────────────


class TestEverySessionStart:
    def test_the_mark_lasts_as_long_as_the_provider_that_holds_it(self):
        """Every projection of the live session is checked, not only its first start."""
        pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
        holder, other = object(), object()
        with rh.session_start_mark("subagent:m", pick, holder):
            assert rh.session_pick("subagent:m") is pick
        assert rh.session_pick("subagent:m") is pick
        rh.release_session_pick("subagent:m", other)
        assert rh.session_pick("subagent:m") is pick
        rh.release_session_pick("subagent:m", holder)
        assert rh.session_pick("subagent:m") is None

    def test_a_failed_start_drops_its_mark(self):
        pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
        holder = object()
        with pytest.raises(RuntimeError):
            with rh.session_start_mark("subagent:m", pick, holder):
                raise RuntimeError("the start failed")
        assert rh.session_pick("subagent:m") is None

    def test_a_successor_keeps_its_mark_when_the_old_provider_ends(self):
        old_pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
        new_pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
        old, new = object(), object()
        with rh.session_start_mark("subagent:m", old_pick, old):
            pass
        with rh.session_start_mark("subagent:m", new_pick, new):
            pass
        rh.release_session_pick("subagent:m", old)
        assert rh.session_pick("subagent:m") is new_pick
        rh.release_session_pick("subagent:m", new)

    def test_a_start_without_a_pick_marks_nothing_and_frees_nothing(self):
        pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
        for nothing in (None, "kas", object()):
            with rh.session_start_mark("subagent:n", nothing, object()):
                assert rh.session_pick("subagent:n") is None
        holder = object()
        with rh.session_start_mark("subagent:n", pick, holder):
            pass
        with rh.session_start_mark("subagent:n", None, object()):
            pass
        assert rh.session_pick("subagent:n") is pick
        rh.release_session_pick("subagent:n", holder)

    def test_release_by_holder_drops_only_that_holders_marks(self):
        pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
        holder, other = object(), object()
        with rh.session_start_mark("subagent:p", pick, holder):
            pass
        with rh.session_start_mark("subagent:q", pick, other):
            pass
        rh.release_picks_held_by(None)
        rh.release_picks_held_by(object())
        assert rh.session_pick("subagent:p") is pick
        rh.release_picks_held_by(holder)
        assert rh.session_pick("subagent:p") is None
        assert rh.session_pick("subagent:q") is pick
        rh.release_picks_held_by(other)

    def test_the_outer_provider_shutdown_releases_by_its_own_identity(self):
        """``AcpProvider.shutdown`` releases with ``self``, the object ``get_or_create``
        marks with; the inner ``AcpSessionProvider`` never held the mark."""
        root = Path(__file__).resolve().parents[1] / "src/kiro_crew"
        outer = (root / "providers/acp_lifecycle.py").read_text(encoding="utf-8")
        body = outer[outer.index("async def shutdown(self: AcpProvider)") :]
        body = body[: body.index("\ndef ")]
        assert "required_harness.release_picks_held_by(self)" in body
        inner = (root / "acp/session_provider.py").read_text(encoding="utf-8")
        assert "release_session_pick" not in inner and "release_picks_held_by" not in inner

    def test_the_allocation_rechecks_then_marks_the_provider_start(self):
        """``get_or_create`` re-runs the check before it builds a provider, then wraps
        ``provider.start()``, the one place a session opens, with the fresh pick."""
        src = (
            Path(__file__).resolve().parents[1]
            / "src/kiro_crew/session_allocation_parts/get_or_create.py"
        ).read_text(encoding="utf-8")
        recheck = "required_pick = await recheck_replayed_pick(extra_factory_kwargs)"
        assert src.count(recheck) == 1
        assert src.index(recheck) < src.index("def build_provider() -> LLMProvider:")
        assert src.index(recheck) < src.index("provider = build_provider()")
        mark = "with session_start_mark(key, required_pick, provider):"
        assert src.count(mark) == 1
        after = src[src.index(mark) + len(mark) :].lstrip()
        assert after.startswith("await provider.start()")
        assert 'session.required_pick = extra_factory_kwargs.get("required_pick")' in src

    def test_a_reset_successor_or_compaction_restart_keeps_the_pick(self):
        from kiro_crew.session_lifecycle_parts.parked_queue import allocation_identity

        pick = rh.StartableRequiredPick("kas", "bundle", ("tools_allowlist",), FLOOR)
        owner = SimpleNamespace(get_channel=lambda key: None)

        def _session(**kw):
            return SimpleNamespace(
                agent=AGENT,
                approval_policy="",
                provider=SimpleNamespace(cwd=None),
                requested_model="",
                capability_member="",
                **kw,
            )

        identity = allocation_identity(
            owner, "subagent:s", _session(backend_override="kas", required_pick=pick)
        )
        assert identity["backend_override"] == "kas" and identity["required_pick"] is pick
        plain = allocation_identity(owner, "subagent:s", _session(backend_override="kas"))
        assert "required_pick" not in plain
