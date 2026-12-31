"""The broker adds, drops and changes one server without a daemon restart.

A stop of the gateway's daemon fails every call that does not end within the stop's
drain, in every chat and on every server, so these changes keep the daemon up.
``_replace_mcp_targets`` runs the start's rewrite pass, saves the approvals it records,
has the running daemon take just those servers' targets (``replace-targets``) and only
then rewrites the overlays. Anything else moving in the same pass, or a daemon that
refuses, leaves everything as it was, and the caller restarts.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp_launch_approval_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APPROVED_CMD,
    toggle_home_fixture,
)

from kiro_crew import mcp_hot_reload
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.mcp_gateway import auto_share, folder_use
from kiro_crew.mcp_gateway import launch_approval as la
from kiro_crew.mcp_gateway import overlay_refresh, owned_targets, rewriter
from kiro_crew.mcp_gateway.launch_resolve import rewrite_kwargs
from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec
from kiro_crew.slack.gateway import GatewayOrchestrator

#: Opts this module out of the conftest fixtures that approve every launch and
#: turn auto-share off.
ENFORCE_LAUNCH_APPROVAL = True
AUTO_SHARE = True


def _declare(
    agents: Path,
    srv_args: list[str],
    two_args: list[str],
    srv_env: dict | None = None,
    new_args: list[str] | None = None,
    new_name: str = "new",
    new_command: str = _APPROVED_CMD,
) -> None:
    servers = {
        "srv": {"command": _APPROVED_CMD, "args": srv_args, "env": srv_env or {"API_URL": "x"}},
        "two": {"command": _APPROVED_CMD, "args": two_args},
    }
    if new_args is not None:
        servers[new_name] = {"command": new_command, "args": new_args}
    (agents / "a.json").write_text(json.dumps({"name": "a", "tools": ["*"], "mcpServers": servers}))


def _stem_entries(env: dict[str, str], stem: str) -> dict[str, str]:
    return {k: v for k, v in env.items() if la.target_env_stem(k) == stem}


def _digest(token: str) -> str:
    """How gatewayd's mount ledger keys a stub session token."""
    return hashlib.sha256(token.encode()).hexdigest()


class _Sessions:
    """The session manager, as far as a target swap reads and resets it.

    ``chat-used`` is a Kiro chat whose stubs registered ``srv``; ``chat-other``
    is one that never used it; ``chat-claude`` runs a provider with no stub
    session token, which the mount ledger cannot place. A chat in ``reinjects`` takes
    an MCP change at its next turn, as a KAS chat does.
    """

    def __init__(self) -> None:
        self.tokens = {"chat-used": "tok-used", "chat-other": "tok-other", "chat-claude": ""}
        self.reinjects: set[str] = set()
        self.reset: list[str] = []
        self.refreshed = 0

    def session_keys(self):
        return frozenset(self.tokens)

    def get_provider(self, key):
        return SimpleNamespace(
            session_identity_token=self.tokens[key],
            mcp_config_wire_reinject=key in self.reinjects,
        )

    async def reset_after_turns(self, keys):
        self.reset.extend(keys)
        return len(keys)

    async def refresh_defaults(self):
        self.refreshed += 1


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
    # What gatewayd's mount ledger holds: only chat-used's stubs registered srv.
    answer = {
        "type": "targets-replaced",
        "mounted": [_digest("tok-used")],
        "unplaced": [],
        "complete": True,
    }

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
    orch.sessions = _Sessions()
    orch.dashboard_state = SimpleNamespace(_mcp_events=None)
    marked: list = []
    monkeypatch.setattr(mcp_hot_reload, "mark_sessions_for_mcp_change", marked.append)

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
            "sessions": orch.sessions,
            "marked": marked,
            "overlay": Path(inputs["overlay_dir"]) / "a.json",
        },
    )


def _overlay_args(broker) -> str:
    return json.dumps(json.loads(broker.overlay.read_text())["mcpServers"]["srv"])


def test_one_servers_launch_edit_swaps_only_its_target(broker):
    before = _overlay_args(broker)
    _declare(broker.agents, ["-c", "pass"], ["-V"])

    result = asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert result["applied"] is True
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
    # The overlays were rewritten for the new launch, which can add the server to
    # another agent: a chat that applies an MCP change at its next turn is marked.
    assert _overlay_args(broker) != before
    assert broker.marked == [broker.sessions]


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


def test_a_chat_that_never_used_the_server_keeps_its_mcp_servers(broker):
    """Reported on Slack: one server's change reset chats that never use it."""
    _declare(broker.agents, ["-c", "pass"], ["-V"])

    result = asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert result["applied"] is True
    assert "chat-other" not in broker.sessions.reset
    # The warm pool read the old overlays, so it is refilled.
    assert broker.sessions.refreshed == 1


def test_an_args_edit_resets_the_chats_whose_stubs_would_re_attach(broker):
    """An open chat's stub re-attaches under its old pool key, whose env check
    names the retired launch, so its backend would start without its declared env."""
    _declare(broker.agents, ["-c", "pass"], ["-V"])

    asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert "chat-used" in broker.sessions.reset


def test_an_env_only_edit_resets_the_chats_that_used_the_server(broker):
    """The target command line does not move, but the declared env does: a chat
    re-registering under its old env hash would find no sidecar for it."""
    _declare(broker.agents, [], ["-V"], srv_env={"API_URL": "y"})

    result = asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert result["applied"] is True
    assert "chat-used" in broker.sessions.reset
    assert "chat-other" not in broker.sessions.reset


def test_a_chat_the_mount_ledger_cannot_place_is_reset(broker):
    """A provider with no stub session token (a Claude chat, which reloads no MCP
    config) cannot be placed, and a changed handshake would leave its stub refused."""
    _declare(broker.agents, ["-c", "pass"], ["-V"])

    asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert sorted(broker.sessions.reset) == ["chat-claude", "chat-used"]


def test_a_ledger_that_may_have_forgotten_a_chat_resets_every_chat(broker):
    broker.answer["complete"] = False
    _declare(broker.agents, ["-c", "pass"], ["-V"])

    asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert sorted(broker.sessions.reset) == ["chat-claude", "chat-other", "chat-used"]


def test_a_chat_that_opens_during_the_swap_is_reset(broker):
    """Its stubs may register from the old overlays after the daemon read its ledger."""
    _declare(broker.agents, ["-c", "pass"], ["-V"])
    sessions = broker.sessions
    real = broker.manager._control_roundtrip

    async def _opens_meanwhile(frame):
        sessions.tokens["chat-new"] = "tok-new"
        return await real(frame)

    broker.manager._control_roundtrip = _opens_meanwhile

    asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert "chat-new" in sessions.reset
    assert "chat-other" not in sessions.reset


def test_an_approval_mode_saved_since_the_start_still_swaps_in_place(broker, tmp_path):
    """``agent.approval_mode`` applies live, and the stub only carries it as ballast."""
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "agent": {"approval_mode": "interactive"},
                "mcp_gateway": {"stub_overrides": {"srv": True, "two": True}},
            }
        )
    )
    _declare(broker.agents, ["-c", "pass"], ["-V"])

    result = asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert result["applied"] is True
    assert [f["servers"] for f in broker.frames] == [["srv"]]


def _route(tmp_path: Path, **stubs: bool) -> None:
    """What a press on the MCP Servers page, or the share pass, saves."""
    (tmp_path / "config.json").write_text(json.dumps({"mcp_gateway": {"stub_overrides": stubs}}))


def _names(frame: dict) -> dict:
    return {k: frame[k] for k in ("servers", "added", "dropped")}


def test_an_added_server_is_routed_with_no_restart(broker, tmp_path):
    _declare(broker.agents, [], ["-V"], new_args=["-c", "1"])
    _route(tmp_path, srv=True, two=True, new=True)
    broker.sessions.reinjects = {"chat-other"}

    result = asyncio.run(broker.orch._replace_mcp_targets())

    assert result == {"applied": True, "sessions_reset": 2}
    (frame,) = broker.frames
    assert _names(frame) == {"servers": ["new"], "added": ["new"], "dropped": []}
    assert set(frame["targets"]) == set(_stem_entries(broker.orch._mcp_target_env, "NEW"))
    # The other servers' targets are what the daemon already held.
    for stem in ("SRV", "TWO"):
        assert _stem_entries(broker.orch._mcp_target_env, stem) == _stem_entries(broker.env, stem)
    assert broker.orch._mcp_stub_servers_started == {"srv", "two", "new"}
    # The daemon's spawn check admits it, and the agent's overlay mounts its stub.
    assert la.load_approvals().admits_command(
        "NEW", rewriter.hash_command(_APPROVED_CMD, ["-c", "1"])
    )
    assert "new" in json.loads(broker.overlay.read_text())["mcpServers"]
    # A chat that takes an MCP change at its next turn is marked for it, not reset. The
    # others read their stubs once, so they get the server from a reset after their turn.
    assert broker.sessions.reset == ["chat-claude", "chat-used"]
    assert broker.marked == [broker.sessions]


def test_an_added_server_with_no_target_resets_the_chats_that_read_servers_once(broker, tmp_path):
    """Its command does not resolve, so the daemon gets nothing and each chat runs it itself."""
    _declare(broker.agents, [], ["-V"], new_args=[], new_command="no-such-mcp-command")
    _route(tmp_path, srv=True, two=True, new=True)
    broker.sessions.reinjects = {"chat-other"}

    result = asyncio.run(broker.orch._replace_mcp_targets())

    assert result == {"applied": True, "sessions_reset": 2}
    assert broker.frames == []
    assert _stem_entries(broker.orch._mcp_target_env, "NEW") == {}
    assert broker.sessions.reset == ["chat-claude", "chat-used"]
    assert broker.marked == [broker.sessions]


def test_a_server_with_a_slash_in_its_name_is_changed_in_place(broker, tmp_path):
    """The daemon keys its target by the name in the spec, not by the slash-free alias."""
    _declare(broker.agents, [], ["-V"], new_args=[], new_name="acme/new")
    _route(tmp_path, **{"srv": True, "two": True, "acme/new": True})

    assert asyncio.run(broker.orch._replace_mcp_targets())["applied"] is True
    assert _names(broker.frames[0])["added"] == ["acme/new"]

    broker.orch._mcp_overlay_refresh_lock = None
    _route(tmp_path, srv=True, two=True)
    assert asyncio.run(broker.orch._replace_mcp_targets())["applied"] is True
    assert _names(broker.frames[1])["dropped"] == ["acme/new"]
    assert broker.orch._mcp_target_env == broker.env


def test_a_dropped_server_resets_only_the_chats_that_used_it(broker, tmp_path):
    _route(tmp_path, srv=False, two=True)

    result = asyncio.run(broker.orch._replace_mcp_targets())

    assert result == {"applied": True, "sessions_reset": 2}
    (frame,) = broker.frames
    assert _names(frame) == {"servers": ["srv"], "added": [], "dropped": ["srv"]}
    assert frame["targets"] == {}
    assert _stem_entries(broker.orch._mcp_target_env, "SRV") == {}
    assert _stem_entries(broker.orch._mcp_target_env, "TWO") == _stem_entries(broker.env, "TWO")
    assert broker.manager._spec.mcp_target_env == broker.orch._mcp_target_env
    assert broker.orch._mcp_stub_servers_started == {"two"}
    assert broker.sessions.reset == ["chat-claude", "chat-used"]


def test_a_server_can_be_switched_off_and_on_again(broker, tmp_path):
    _route(tmp_path, srv=False, two=True)
    asyncio.run(broker.orch._replace_mcp_targets())
    broker.orch._mcp_overlay_refresh_lock = None
    _route(tmp_path, srv=True, two=True)

    result = asyncio.run(broker.orch._replace_mcp_targets())

    assert result["applied"] is True
    assert [_names(f)["added"] for f in broker.frames] == [[], ["srv"]]
    assert broker.orch._mcp_target_env == broker.env


def test_an_edit_an_add_and_a_drop_in_one_pass_are_one_change(broker, tmp_path):
    _declare(broker.agents, ["-c", "pass"], ["-V"], new_args=[])
    _route(tmp_path, srv=True, two=False, new=True)

    result = asyncio.run(broker.orch._replace_mcp_targets(["srv"]))

    assert result["applied"] is True
    (frame,) = broker.frames
    assert _names(frame) == {
        "servers": ["new", "srv", "two"],
        "added": ["new"],
        "dropped": ["two"],
    }


def test_a_pass_with_nothing_to_change_changes_nothing(broker):
    assert asyncio.run(broker.orch._replace_mcp_targets()) == {"applied": False}
    assert (broker.frames, broker.sessions.reset, broker.marked) == ([], [], [])


def test_the_last_server_gone_is_left_to_the_restart_which_stops_the_broker(broker, tmp_path):
    _route(tmp_path, srv=False, two=False)

    assert asyncio.run(broker.orch._replace_mcp_targets()) == {"applied": False}
    assert broker.frames == []


def test_a_setting_fixed_at_start_is_left_to_the_restart(broker, tmp_path):
    """The restart reads it; a change in place would keep the old value."""
    _declare(broker.agents, [], ["-V"], new_args=[])
    _route(tmp_path, srv=True, two=True, new=True)
    broker.orch._mcp_rewrite_inputs["socket_path"] = tmp_path / "other.sock"

    assert asyncio.run(broker.orch._replace_mcp_targets()) == {"applied": False}
    assert broker.frames == []


def test_more_servers_than_backend_slots_are_left_to_the_restart(broker, tmp_path):
    """The daemon's slot count is fixed at its start, one per server at least."""
    _declare(broker.agents, [], ["-V"], new_args=[])
    _route(tmp_path, srv=True, two=True, new=True)
    broker.manager._spec = dataclasses.replace(broker.manager._spec, max_backends=2)

    assert asyncio.run(broker.orch._replace_mcp_targets()) == {"applied": False}
    assert broker.frames == []


def test_a_server_that_takes_an_owned_name_is_left_to_the_restart(broker, tmp_path, monkeypatch):
    """The offer of the gateway's own server is in the daemon's start env."""
    broker.orch._mcp_owned_servers = frozenset({"kirocrew-watch"})
    monkeypatch.setattr(owned_targets, "names_to_offer", lambda _cfg, _stubs: frozenset())
    _declare(broker.agents, [], ["-V"], new_args=[])
    _route(tmp_path, srv=True, two=True, new=True)

    assert asyncio.run(broker.orch._replace_mcp_targets()) == {"applied": False}
    assert broker.frames == []


def test_the_idle_exemption_follows_an_added_and_a_dropped_server(broker, tmp_path, monkeypatch):
    monkeypatch.setattr(auto_share, "app_servers_kept_alive", lambda stubs: {"new"} & set(stubs))
    broker.manager._spec = dataclasses.replace(
        broker.manager._spec, keep_alive_servers=("srv", "two")
    )
    _declare(broker.agents, [], ["-V"], new_args=[])
    _route(tmp_path, srv=False, two=True, new=True)

    assert asyncio.run(broker.orch._replace_mcp_targets())["applied"] is True

    assert broker.frames[0]["keep_alive"] == ["new", "two"]
    assert broker.manager._spec.keep_alive_servers == ("new", "two")


def test_an_added_server_lifts_its_withhold_and_wakes_its_event_holders(broker, tmp_path):
    """A subscription kept while its server was off polls again at once, and the agent
    spec that withheld a server with a vault reference is rebuilt before chats reset."""
    order: list = []

    async def _lift():
        order.append(("lift", list(broker.sessions.reset)))

    broker.orch._lift_withheld_mcp_servers = _lift
    broker.orch.dashboard_state._mcp_events = SimpleNamespace(
        holders=SimpleNamespace(kick=lambda names: order.append(("kick", list(names))))
    )
    _declare(broker.agents, [], ["-V"], new_args=[])
    _route(tmp_path, srv=True, two=True, new=True)

    assert asyncio.run(broker.orch._replace_mcp_targets())["applied"] is True

    assert order == [("lift", []), ("kick", ["new"])]


def test_a_press_is_applied_in_place_and_restarts_only_when_it_cannot(broker, tmp_path):
    """``_apply_mcp_stub`` is what a press on the MCP Servers page runs."""
    orch, stopped = broker.orch, []

    async def _stop():
        stopped.append(True)
        orch._mcp_gateway_manager = None

    async def _start(stub_servers=None):
        orch._mcp_gateway_manager = broker.manager
        orch._mcp_stub_servers_started = stub_servers

    orch._stop_mcp_broker, orch._init_mcp_gateway = _stop, _start
    orch._mcp_gateway_pending = None
    orch.sessions = None
    _declare(broker.agents, [], ["-V"], new_args=[])
    _route(tmp_path, srv=True, two=True, new=True)

    answer = asyncio.run(orch._apply_mcp_stub(launch_approved=True, servers=["new"]))

    assert answer == {
        "applied": True,
        "restart_required": False,
        "stub_servers": ["new", "srv", "two"],
        "sessions_reset": 0,
    }
    assert stopped == []

    # The daemon refuses (one that does not know an added server, say).
    broker.answer.clear()
    broker.answer.update({"type": "replace-targets-rejected", "reason": "not routed"})
    orch._mcp_overlay_refresh_lock = None
    _route(tmp_path, srv=True, two=True, new=False)

    assert asyncio.run(orch._apply_mcp_stub())["applied"] is True
    assert stopped == [True]
    assert orch._mcp_stub_servers_started == {"srv", "two"}
