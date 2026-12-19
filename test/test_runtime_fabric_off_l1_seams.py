"""With the runtime fabric off, five seams answer as main: each pin sets the switch
off itself and goes red when its seam reads the switch as on.

Main (41b3bb88f3c) has none of the fabric-only helpers these pins watch
(``worker_mcp_selection``, ``cpu_lane``, ``kas_app_loader``,
``integration_sections_fabric.reresolve_stub_servers``), so off none of them runs.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod

_CORE = {"command": "test-core", "args": ["mcp"]}
_CRON = {"command": "test-core", "args": ["mcp-cron"]}


def _managed(name, *, include_opt_in=False):
    del include_opt_in
    return {"kirocrew-core": dict(_CORE), "kirocrew-cron": dict(_CRON)}.get(name)


def _refuse(name):
    def call(*_a, **_k):
        raise AssertionError(f"{name} ran with the runtime fabric off")

    return call


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


@pytest.fixture
def fabric_helpers_refused(monkeypatch):
    from kiro_crew import cpu_lane, worker_mcp_selection
    from kiro_crew.acp import kas_app_loader

    for module, name in (
        (worker_mcp_selection, "session_scope"),
        (worker_mcp_selection, "narrowed_spec"),
        (worker_mcp_selection, "narrowed_batch_with"),
        (cpu_lane, "to_thread"),
        (kas_app_loader, "with_app_tool_search_loader"),
    ):
        monkeypatch.setattr(module, name, _refuse(name))


@pytest.fixture
def kas_layout(monkeypatch, tmp_path):
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    checkout = tmp_path / "checkout"
    (checkout / ".kiro" / "agents").mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    monkeypatch.setattr(agent_mod, "managed_mcp_spec_entry", _managed)
    monkeypatch.setattr("kiro_crew.apps.manager.owning_app_for_agent", lambda agent: None)
    spec = {"name": "mine", "prompt": "p", "tools": ["@kept"]}
    (user / "mine.json").write_text(json.dumps(spec), encoding="utf-8")
    return user, checkout


@pytest.mark.asyncio
@pytest.mark.usefixtures("off", "fabric_helpers_refused")
async def test_off_session_extras_reads_no_worker_selection_and_takes_no_cpu_lane(kas_layout):
    from kiro_crew.acp.harness.kas import KasHarness

    _user, checkout = kas_layout
    extras = await KasHarness().session_extras(
        "mine", work_dir=str(checkout), session_key="chat-abc"
    )
    [entry] = extras.custom_agents
    # B=41b3bb88f3c value: the same agent's projected tools
    assert entry["tools"] == ["@kept", "@kirocrew-core", "@kirocrew-cron"]


def _project_with_a_selection(kas_layout):
    """The projected agent when its spec declares ``kept`` and the session's
    selection keeps only ``kirocrew-cron``: with the switch "1" this drops ``@kept``."""
    from kiro_crew.acp.harness import kas_projection
    from kiro_crew.acp.harness.kas import KasHarness

    user, checkout = kas_layout
    spec = {
        "name": "mine",
        "prompt": "p",
        "tools": ["@kept"],
        "mcpServers": {"kept": {"command": "kept-mcp"}},
    }
    (user / "mine.json").write_text(json.dumps(spec), encoding="utf-8")
    harness = KasHarness()
    request = kas_projection.ProjectionRequest(
        agent="mine",
        work_dir=str(checkout),
        mcp_gateway_overlay=None,
        member_dispatch=False,
        crew_panel=False,
        session_key="chat-abc",
        worker_stub_names=None,
        engine_features=frozenset(),
        session_cwd=None,
        ssh_auth_sock_forwarded=False,
        governance_app=None,
        remote_workspace=False,
        session_head_sent=bool(harness.session_head_sent),
        spawn_sandbox_mode=harness.spawn_sandbox_mode,
        mcp_scope=(["kirocrew-cron"], False),
        marks_pointers=False,
        required=None,
    )
    [entry] = kas_projection.project(request).custom_agents
    return entry["tools"]


@pytest.mark.usefixtures("off", "fabric_helpers_refused")
def test_off_the_projection_narrows_nothing_by_a_worker_selection(kas_layout):
    # B=41b3bb88f3c value: session_extras of the same spec (main reads no selection)
    assert _project_with_a_selection(kas_layout) == ["@kept", "@kirocrew-core", "@kirocrew-cron"]


def test_on_the_same_selection_narrows_the_agent(kas_layout, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert _project_with_a_selection(kas_layout) == ["@kirocrew-core", "@kirocrew-cron"]


@pytest.mark.usefixtures("off", "fabric_helpers_refused")
def test_off_the_resolved_spec_is_given_no_app_loader(kas_layout):
    from kiro_crew.acp.harness.kas_spec_projection import resolve_projected_spec

    user, checkout = kas_layout
    spec, prompt_dir = resolve_projected_spec(user, "mine", str(checkout))
    # B=41b3bb88f3c value: resolve_projected_spec(user, "mine", checkout)
    assert (spec["tools"], Path(prompt_dir)) == (
        ["@kept", "@kirocrew-core", "@kirocrew-cron"],
        user,
    )


@pytest.mark.usefixtures("off")
def test_off_adopting_the_sharing_default_resolves_no_stub_set_again(monkeypatch):
    import dataclasses

    from kiro_crew.config import integration_sections_fabric, migration
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setattr(
        integration_sections_fabric, "reresolve_stub_servers", _refuse("reresolve_stub_servers")
    )
    cfg = KiroCrewConfig()
    # The switch stored on, as a load before the gateway's freeze reads it.
    cfg.dashboard.feature_previews = {"runtime_fabric": True}
    [enabled] = [f for f in dataclasses.fields(cfg.mcp_gateway) if f.name == "enabled"]
    cfg.mcp_gateway.enabled = not enabled.default
    cfg.mcp_gateway.stub_servers = []
    migration._adopt_in_memory(cfg, "mcp_gateway.enabled", not enabled.default)
    # B=41b3bb88f3c value: (enabled, stub_servers) after the same adoption
    assert (cfg.mcp_gateway.enabled, cfg.mcp_gateway.stub_servers) == (True, [])


@pytest.mark.usefixtures("off")
def test_off_a_flip_of_the_stored_runtime_fabric_preview_counts_no_toggle(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.config.live import ConfigChange
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.server import _register_config_watch

    counted: list[bool] = []
    monkeypatch.setattr("kiro_crew.metrics.chat_runtime_share.record_toggled", counted.append)
    app = web.Application()
    state = SimpleNamespace(workflow_service=None, channel_manager=None)
    state.set_dynamic_cards_enabled = MagicMock()
    _register_config_watch(app, state, None)
    subs = {s.name: s for s in app["config_watch_subscriptions"]}
    apply = subs["dashboard.chat_runtime_sharing_toggle"].callback()

    def cfg(on):
        c = KiroCrewConfig()
        c.dashboard.feature_previews = {"runtime_fabric": on}
        return c

    changed = frozenset({"dashboard.feature_previews.runtime_fabric"})
    for old, new in ((False, True), (True, True), (True, False)):
        apply(ConfigChange(old=cfg(old), new=cfg(new), changed=changed))
    # B=41b3bb88f3c value: the counts of the same three flips
    assert counted == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("off", "fabric_helpers_refused")
async def test_off_the_build_reads_the_head_flag_where_main_did(kas_layout, monkeypatch):
    from kiro_crew.acp.harness import kas as kas_mod
    from kiro_crew.acp.harness.kas import KasHarness

    _user, checkout = kas_layout
    harness = KasHarness()
    harness.session_head_sent = False
    build = kas_mod.kas_agents_mod.build_kas_custom_agents

    def build_then_flip(*a, **k):
        # A loop write that lands while the build thread runs.
        harness.session_head_sent = True
        return build(*a, **k)

    headed: list[bool] = []
    monkeypatch.setattr(kas_mod.kas_agents_mod, "build_kas_custom_agents", build_then_flip)
    monkeypatch.setattr(kas_mod.session_head, "head_blocks", lambda *a, **k: [])
    monkeypatch.setattr(
        kas_mod.session_head, "with_head", lambda agents, head: headed.append(True) or agents
    )
    await harness.session_extras("mine", work_dir=str(checkout), session_key="chat-abc")
    # B=41b3bb88f3c value: main's _build reads self.session_head_sent after the write
    assert headed == [True]
