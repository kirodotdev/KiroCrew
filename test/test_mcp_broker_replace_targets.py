"""The broker applies one routed server's launch change without a daemon restart.

Reported on Slack: whenever one shared MCP server's declared launch changed, the
gateway stopped its daemon and reset every open chat, even chats that never use
that server. ``_replace_mcp_targets`` runs the start's rewrite pass, saves the
approvals it records, has the running daemon swap just that server's target
(``replace-targets``) and only then rewrites the overlays. Anything else moving
in the same pass, or a daemon that refuses, leaves everything as it was, and the
caller restarts as before.
"""

from __future__ import annotations

import asyncio
import json
import shlex
from pathlib import Path

import pytest
from mcp_launch_approval_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APPROVED_CMD,
    toggle_home_fixture,
)

from kiro_crew.config.loader import KiroCrewConfig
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


def _declare(agents: Path, srv_args: list[str], two_args: list[str]) -> None:
    servers = {
        "srv": {"command": _APPROVED_CMD, "args": srv_args},
        "two": {"command": _APPROVED_CMD, "args": two_args},
    }
    (agents / "a.json").write_text(json.dumps({"name": "a", "tools": ["*"], "mcpServers": servers}))


def _stem_entries(env: dict[str, str], stem: str) -> dict[str, str]:
    return {k: v for k, v in env.items() if la.target_env_stem(k) == stem}


@pytest.fixture
def broker(tmp_path, toggle_home, monkeypatch):
    """A broker started over two shared servers, as ``_init_mcp_gateway`` starts one."""
    import kiro_crew.mcp_gateway.backend_tmp as backend_tmp
    import kiro_crew.slack.gateway as gw

    counter = iter(range(1000))

    def _scratch() -> Path:
        path = tmp_path / "probe" / str(next(counter))
        path.mkdir(parents=True)
        return path

    monkeypatch.setattr(backend_tmp, "allocate_probe_tmp", _scratch)
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True, "two": True}}})
    )
    _declare(toggle_home, [], ["-V"])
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
    assert _stem_entries(env, "SRV") and _stem_entries(env, "TWO")

    manager = GatewayManager(GatewaySpec(socket_path=tmp_path / "gw.sock", mcp_target_env=env))
    frames: list[dict] = []
    answer = {"type": "targets-replaced"}

    async def _roundtrip(frame):
        frames.append(frame)
        return dict(answer)

    manager._control_roundtrip = _roundtrip  # type: ignore[method-assign]

    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch._cfg = cfg
    orch._mcp_gateway_manager = manager
    orch._mcp_stub_servers_started = stubs
    orch._mcp_target_env = dict(env)
    orch._mcp_rewrite_inputs = dict(inputs)
    orch._mcp_rewrite_policy = overlay_refresh.rewrite_policy(inputs["overlay_dir"])
    orch._mcp_overlay_refresh_lock = None
    orch._mcp_resolve_prefetch = None
    orch._mcp_unsaved_approvals = None

    async def _quiet(*_a, **_k):
        return None

    orch._publish_paused_share_note = _quiet
    orch._mcp_resolve_prefetch_loop = _quiet
    return type(
        "Broker",
        (),
        {
            "orch": orch,
            "manager": manager,
            "frames": frames,
            "answer": answer,
            "env": dict(env),
            "agents": toggle_home,
            "overlay": Path(inputs["overlay_dir"]) / "a.json",
        },
    )


def _overlay_args(broker) -> str:
    return json.dumps(json.loads(broker.overlay.read_text())["mcpServers"]["srv"])


def test_one_servers_launch_edit_swaps_only_its_target(broker):
    before = _overlay_args(broker)
    _declare(broker.agents, ["-c", "pass"], ["-V"])

    result = asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert result == {"applied": True}
    # One frame, naming only srv, with srv's new launch and nothing of two's.
    assert [f["servers"] for f in broker.frames] == [["srv"]]
    sent = broker.frames[0]["targets"]
    assert set(sent) == set(_stem_entries(sent, "SRV"))
    assert sent and all(shlex.split(v)[1:] == ["-c", "pass"] for v in sent.values())
    # two's target is what the daemon already held; the manager and the broker
    # both hold the new map, so a respawn and the next pass read it.
    new_env = broker.orch._mcp_target_env
    assert _stem_entries(new_env, "TWO") == _stem_entries(broker.env, "TWO")
    assert broker.manager._spec.mcp_target_env == new_env
    # The new launch was approved before the daemon was told: its spawn check
    # reads this store.
    stored = la.load_approvals()
    assert stored.admits_command("SRV", rewriter.hash_command(_APPROVED_CMD, ["-c", "pass"]))
    # The overlays were rewritten for the new launch.
    assert _overlay_args(broker) != before


def test_two_servers_moving_at_once_are_left_to_the_restart(broker):
    before = _overlay_args(broker)
    _declare(broker.agents, ["-c", "pass"], ["-c", "1"])

    result = asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert result == {"applied": False}
    assert broker.frames == []
    assert broker.orch._mcp_target_env == broker.env
    assert _overlay_args(broker) == before


def test_a_daemon_that_refuses_the_swap_leaves_the_overlays_for_the_restart(broker):
    before = _overlay_args(broker)
    broker.answer.clear()
    broker.answer.update({"type": "replace-targets-rejected", "reason": "not the owner"})
    _declare(broker.agents, ["-c", "pass"], ["-V"])

    result = asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert result == {"applied": False}
    assert len(broker.frames) == 1
    assert broker.orch._mcp_target_env == broker.env
    assert broker.manager._spec.mcp_target_env == broker.env
    assert _overlay_args(broker) == before


def test_a_changed_routed_set_is_left_to_the_restart(broker, tmp_path):
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True, "two": False}}})
    )
    _declare(broker.agents, ["-c", "pass"], ["-V"])

    result = asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert result == {"applied": False}
    assert broker.frames == []
