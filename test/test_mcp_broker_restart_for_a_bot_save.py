"""A Bot's new MCP launch reaches the running broker; only a second launch restarts it.

A Bot's save that gives its own file a launch of a shared server the running
daemon does not hold cannot be published by the overlay refresh. The save then has
the broker take it (``restart_broker_after_agent_change``): in place for a server the
daemon holds no target for, so every other server keeps running, and by the
stop-then-start a Share press runs only for a second launch of a server it already
serves, which the save's preview names first (``broker_restart_rows``). A save no
owner previewed never restarts it. A gateway restart is asked for only when neither
brought the server up. A changed broker setting the daemon reads at start
(``_apply_mcp_stub(restart=True)``, the ``mcp_broker`` part) restarts the broker too,
never taking the routed set in place first.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp_launch_approval_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APPROVED_CMD,
    toggle_home_fixture,
)

from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.mcp_gateway import folder_use
from kiro_crew.mcp_gateway import launch_approval as la
from kiro_crew.mcp_gateway import overlay_refresh, rewriter
from kiro_crew.mcp_gateway.launch_resolve import rewrite_kwargs
from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec
from kiro_crew.slack.gateway import GatewayOrchestrator

#: Opts this module out of the conftest fixtures that approve every launch and
#: turn auto-share off.
ENFORCE_LAUNCH_APPROVAL = True
AUTO_SHARE = True


def _server(args: list[str]) -> dict:
    return {"command": _APPROVED_CMD, "args": args, "env": {"API_URL": "x"}}


def _declare(agents: Path, **servers: list[str]) -> None:
    entries = {name: _server(args) for name, args in servers.items()}
    (agents / "a.json").write_text(json.dumps({"name": "a", "tools": ["*"], "mcpServers": entries}))


def _share(config: Path, *names: str) -> None:
    doc = {
        "agents": {"scout": {"kiro_agent": "scout"}},
        "mcp_gateway": {"stub_overrides": {n: True for n in names}},
    }
    config.write_text(json.dumps(doc))
    _invalidate_config_cache()


class _Sessions:
    def __init__(self) -> None:
        self.refreshed = 0

    def session_keys(self):
        return frozenset({"chat"})

    def active_providers(self):
        return []

    def warm_providers(self):
        return []

    def mark_mcp_config_changed(self) -> None:
        return None

    async def reset_after_turns(self, keys):
        return len(keys)

    async def refresh_defaults(self):
        self.refreshed += 1

    def get_provider(self, key):
        # A chat that takes an MCP change at its next turn, as a KAS chat does.
        return SimpleNamespace(session_identity_token="tok", mcp_config_wire_reinject=True)


@pytest.fixture
def broker(tmp_path, toggle_home, monkeypatch):
    """A broker started over two shared servers, as ``_init_mcp_gateway`` starts one."""
    import kiro_crew.config.paths as paths_mod
    import kiro_crew.mcp_gateway.backend_tmp as backend_tmp
    import kiro_crew.slack.gateway as gw

    counter = iter(range(1000))

    def _scratch() -> Path:
        path = tmp_path / "probe" / str(next(counter))
        path.mkdir(parents=True)
        return path

    monkeypatch.setattr(backend_tmp, "allocate_probe_tmp", _scratch)
    mates = tmp_path / "kiro" / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "_mate_agents_dir_override", lambda: mates)
    config = tmp_path / "config.json"
    _share(config, "srv", "two")
    _declare(toggle_home, srv=[], two=["-V"])
    from kiro_crew.mate_config import write_mate_config

    write_mate_config("scout")
    cfg = KiroCrewConfig.load()
    stubs = frozenset(cfg.mcp_gateway.stub_servers)
    assert stubs == {"srv", "two"}
    inputs = rewrite_kwargs(cfg, stubs)
    approvals = la.load_approvals()
    approvals.auto = True
    approvals.auto_withheld = folder_use.mate_vault_stems()
    _r, env = rewriter.rewrite_agents(**inputs, approvals=approvals)
    env, _dropped = gw.filter_target_env(env, approvals)
    la.save_pass(approvals)

    manager = GatewayManager(GatewaySpec(socket_path=tmp_path / "gw.sock", mcp_target_env=env))
    frames: list[dict] = []

    async def _roundtrip(frame):
        frames.append(frame)
        if frame.get("type") == "replace-targets":
            return {"type": "targets-replaced", "mounted": [], "unplaced": [], "complete": True}
        return {}

    manager._control_roundtrip = _roundtrip  # type: ignore[method-assign]

    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch._cfg = cfg
    orch._mcp_gateway_manager = manager
    orch._mcp_gateway_pending = None
    orch._mcp_stub_servers_started = stubs
    orch._mcp_target_env = dict(env)
    orch._mcp_rewrite_inputs = dict(inputs)
    orch._mcp_rewrite_policy = overlay_refresh.rewrite_policy(inputs["overlay_dir"])
    orch._mcp_overlay_refresh_lock = None
    orch._mcp_resolve_prefetch = None
    orch._mcp_unsaved_approvals = None
    orch._mcp_owned_servers = frozenset()
    orch.dashboard_state = None
    orch.sessions = _Sessions()
    stops: list[int] = []
    restarted: list[frozenset] = []

    async def _stop():
        stops.append(1)

    async def _init(*, stub_servers):
        restarted.append(stub_servers)

    async def _quiet(*_a, **_k):
        return None

    orch._stop_mcp_broker = _stop
    orch._init_mcp_gateway = _init
    orch._publish_paused_share_note = _quiet
    orch._mcp_resolve_prefetch_loop = _quiet
    overlay_refresh.set_overlay_refresher(
        orch._refresh_mcp_overlays, orch._apply_mcp_stub, lambda: dict(orch._mcp_target_env)
    )
    yield SimpleNamespace(
        orch=orch,
        frames=frames,
        agents=toggle_home,
        mates=mates,
        config=config,
        stops=stops,
        restarted=restarted,
    )
    overlay_refresh.set_overlay_refresher(None)


def _save_bot(broker, added: dict, **kwargs) -> dict:
    """Save *added* into the Bot's own file the way the capabilities route does."""
    from kiro_crew.dashboard.handlers.agent_capabilities import (
        routed_entries,
        save_and_refresh_overlays,
    )

    mate = broker.mates / "scout.json"

    def _save() -> tuple[dict, dict]:
        spec = json.loads(mate.read_text())
        spec["mcpServers"] = added
        spec["tools"] = [f"@{name}" for name in added]
        mate.write_text(json.dumps(spec))
        return {"member": "scout"}, routed_entries(added)

    return asyncio.run(save_and_refresh_overlays(_save, **kwargs))


def test_a_bot_workers_new_server_is_taken_in_place(broker):
    """A routed server the daemon holds no target for: the other servers keep running."""
    _share(broker.config, "srv", "two", "gamma")

    result = _save_bot(broker, {"gamma": _server(["-c", "pass"])})

    assert broker.stops == [] and broker.restarted == []
    assert [(f["type"], f["added"]) for f in broker.frames] == [("replace-targets", ["gamma"])]
    assert "gamma" in broker.orch._mcp_stub_servers_started
    assert "gateway_restart_required" not in result


def test_only_a_second_launch_of_a_served_server_names_a_broker_restart(broker):
    from kiro_crew.dashboard.handlers.agent_capabilities import broker_restart_rows

    rows = broker_restart_rows({"srv": _server(["-c", "pass"])})
    assert [(r["field"], r["part"]) for r in rows] == [
        ("restarts_part", "mcp_broker"),
        ("restart_interrupts", "mcp_broker"),
        ("restart_scope", "mcp_broker"),
    ]
    # The launch the daemon already serves, and a server it holds no target for.
    assert broker_restart_rows({"srv": _server([])}) == []
    assert broker_restart_rows({"gamma": _server(["-c", "pass"])}) == []
    overlay_refresh.set_overlay_refresher(None)
    assert broker_restart_rows({"srv": _server(["-c", "pass"])}) == []


def test_a_save_no_owner_previewed_never_restarts_the_broker(broker):
    """An app's ``members.create``: the second launch waits for a gateway restart."""
    result = _save_bot(broker, {"srv": _server(["-c", "pass"])}, may_restart_broker=False)

    assert broker.stops == [] and broker.restarted == []
    assert result["gateway_restart_required"] is True


def test_a_bot_workers_second_launch_restarts_the_broker_alone(broker):
    """A second launch of a served server: the preview's broker restart, no gateway restart."""
    result = _save_bot(broker, {"srv": _server(["-c", "pass"])})

    assert broker.frames == []
    assert broker.stops == [1] and broker.restarted == [{"srv", "two"}]
    assert "gateway_restart_required" not in result


def test_a_bot_save_asks_for_a_gateway_restart_only_when_the_broker_restart_fails(broker):
    async def _init(*, stub_servers):
        broker.restarted.append(stub_servers)
        broker.orch._mcp_gateway_manager = None

    broker.orch._init_mcp_gateway = _init

    result = _save_bot(broker, {"srv": _server(["-c", "pass"])})

    assert broker.stops == [1] and broker.restarted == [{"srv", "two"}]
    assert result["gateway_restart_required"] is True


def test_the_restart_hook_is_cleared_with_the_refresh(broker):
    overlay_refresh.set_overlay_refresher(None, broker.orch._apply_mcp_stub)

    assert asyncio.run(overlay_refresh.restart_broker_after_agent_change(["srv"])) is None
    assert broker.stops == []


def test_a_broker_setting_restarts_the_broker_even_beside_a_grown_set(broker):
    """The daemon reads the setting at start, so the added server is not taken in place."""
    _declare(broker.agents, srv=[], two=["-V"], three=["-c", "pass"])
    _share(broker.config, "srv", "two", "three")

    result = asyncio.run(broker.orch._apply_mcp_stub(restart=True))

    assert broker.frames == []
    assert broker.stops == [1] and broker.restarted == [{"srv", "two", "three"}]
    assert result["applied"] is True


def test_a_broker_setting_alone_restarts_the_broker_on_the_same_set(broker):
    result = asyncio.run(broker.orch._apply_mcp_stub(restart=True))

    assert broker.frames == []
    assert broker.stops == [1] and broker.restarted == [{"srv", "two"}]
    assert result["stub_servers"] == ["srv", "two"]
