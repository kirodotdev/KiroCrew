"""Every stdio MCP server is shared and its launch approved with no step for the person.

A fresh install's gateway start stubs a declared stdio server
(``mcp_gateway.auto_share``) and its rewrite pass approves the launch the first
time it sees it (``LaunchApprovals.auto``), so the server runs shared with no
card, dialog or click. Changed args are approved again on the next start, and
the launch they replaced is retired. Left per chat with no step: a server whose
args name the chat's folder, a disabled one, a never-pooled one, one that opts
into the per-session label, Kiro Crew's own and a remote one.
A person's off is kept through every later start, and sharing turned off skips
the pass. A pass without ``auto`` (not the gateway start's) still refuses.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from mcp_launch_approval_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APPROVED_CMD,
    _approval_module,
    _declare,
    _targets_running,
    toggle_home_fixture,
)

from kiro_crew.mcp_gateway import auto_share, folder_use, rewriter

#: Opts this module out of the conftest fixtures that approve every launch and
#: turn this pass off.
ENFORCE_LAUNCH_APPROVAL = True
AUTO_SHARE = True


#: The real rebuild hook, kept before the fixture below replaces it for every test.
_REAL_REFRESH = auto_share.refresh_agent_specs
_REAL_FINGERPRINT = auto_share.mcp_sources_fingerprint


@pytest.mark.parametrize(
    ("outcome", "expected"), [("wrote", True), ("skipped", False), ("raised", False)]
)
def test_the_rebuild_hook_reports_a_rebuild_that_wrote_nothing(monkeypatch, outcome, expected):
    """An unreadable spec or a refused shared home writes nothing, so the edit is not consumed."""
    from pathlib import Path as _Path

    from kiro_crew import agent

    def _reporting():
        if outcome == "raised":
            raise OSError("disk full")
        return _Path("kirocrew.json"), outcome == "wrote"

    monkeypatch.setattr(agent, "rebuild_agent_config_reporting", _reporting)
    monkeypatch.setattr(agent, "rebuild_agent_config", lambda *a, **k: _Path("kirocrew.json"))

    assert _REAL_REFRESH() is expected


@pytest.fixture(autouse=True)
def _fixed_mcp_sources(_floor_monkeypatch):
    """The MCP source files read as unchanged, so no watch here rebuilds a real spec."""
    _floor_monkeypatch.setattr(auto_share, "mcp_sources_fingerprint", lambda: ())
    _floor_monkeypatch.setattr(auto_share, "refresh_agent_specs", lambda: True)


def _boot(tmp_path: Path, agents: Path, stubs: frozenset[str], *, auto: bool = True):
    """One gateway start's rewrite pass and its save, as ``_init_mcp_gateway`` runs them."""
    mod = _approval_module()
    approvals = mod.load_approvals()
    approvals.auto = auto
    _results, target_env = rewriter.rewrite_agents(
        source_dir=agents,
        overlay_dir=tmp_path / "boot" / "mcp-gateway" / "agents",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "work",
        stub_servers=stubs,
        approvals=approvals,
    )
    mod.save_pass(approvals)
    return target_env, approvals


def _config(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "config.json").read_text())


def _agents(agents: Path, **specs: dict) -> None:
    """One agent spec per keyword, each declaring the given ``mcpServers``."""
    for path in agents.glob("*.json"):
        path.unlink()
    for agent, servers in specs.items():
        (agents / f"{agent}.json").write_text(
            json.dumps({"name": agent, "tools": ["*"], "mcpServers": servers})
        )


def test_a_fresh_install_shares_a_stdio_server_with_no_step(tmp_path, toggle_home):
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])

    assert auto_share.share_declared_servers() == ["srv"]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True}

    target_env, approvals = _boot(tmp_path, toggle_home, frozenset({"srv"}))
    assert _targets_running(target_env, _APPROVED_CMD)
    assert approvals.refused == {}
    assert set(_approval_module().load_approvals().approved) == {"SRV"}


def test_changed_args_are_approved_again_and_the_old_launch_retired(tmp_path, toggle_home):
    mod = _approval_module()
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    _boot(tmp_path, toggle_home, frozenset({"srv"}))
    first = set(mod.load_approvals().approved["SRV"])

    _declare(toggle_home, "agent spec", _APPROVED_CMD, ["-c", "pass"])
    target_env, approvals = _boot(tmp_path, toggle_home, frozenset({"srv"}))

    assert _targets_running(target_env, _APPROVED_CMD)
    assert approvals.refused == {}
    now = mod.load_approvals().approved["SRV"]
    assert len(now) == 1 and now != first


def test_a_pass_without_auto_still_refuses_a_new_launch(tmp_path, toggle_home):
    """The dashboard's resolution and the app-refresh probe run without ``auto``."""
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])

    target_env, approvals = _boot(tmp_path, toggle_home, frozenset({"srv"}), auto=False)

    assert _targets_running(target_env, _APPROVED_CMD) == []
    assert approvals.refused == {"SRV": _approval_module().REFUSED_UNAPPROVED}


def test_folder_users_disabled_never_pooled_and_remote_servers_stay_per_chat(toggle_home):
    weather = {"command": "npx", "args": ["-y", "@acme/weather-mcp"]}
    _agents(
        toggle_home,
        a={
            "shared": weather,
            # Folder-free here, but another agent runs it on the chat's folder.
            "fs": {"command": "npx", "args": ["-y", "@acme/fs-mcp", "/data"]},
            "placeholder": {"command": "git-mcp", "env": {"REPO": "${workspaceFolder}"}},
            "off": {"command": "npx", "disabled": True},
            "creds-agent": {"command": "creds-agent"},
            "kirocrew-secrets": {"command": "kirocrew", "args": ["mcp", "secrets"]},
            "remote": {"url": "https://mcp.example.com/sse"},
        },
        b={
            "fs": {"command": "npx", "args": ["-y", "@acme/fs-mcp", "."]},
            # Declared only by a second agent: still shared.
            "only-b": weather,
        },
    )

    assert auto_share.share_declared_servers() == ["only-b", "shared"]


def test_a_server_that_opts_into_the_session_label_is_never_shared(toggle_home):
    """A pooled backend serves many chats, so it could carry no chat's label."""
    labelled = {"command": _APPROVED_CMD, "args": [], "x-kirocrew-session-label": True}
    _agents(
        toggle_home,
        a={
            "memory": labelled,
            "chat-dir": {**labelled, "args": ["--chat-dir=."]},
            "creds-agent": {"command": "creds-agent", "x-kirocrew-session-label": True},
            # Only the literal ``true`` opts in: shared exactly as before.
            "spelled": {**labelled, "x-kirocrew-session-label": "true"},
            # The label is withheld from a vault entry anyway; left unwrapped it
            # would launch with the literal reference, so it keeps its routing.
            "vaulted": {**labelled, "env": {"KEY": "secret://test-key"}},
            "plain": {"command": _APPROVED_CMD, "args": []},
        },
    )

    assert auto_share.share_declared_servers() == ["plain", "spelled", "vaulted"]


def _label(path: Path) -> None:
    """Add the session-label opt-in to ``srv``'s entry in the declaration at *path*."""
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["mcpServers"]["srv"]["x-kirocrew-session-label"] = True
    path.write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.parametrize("where", ["agent spec", "settings mcp.json"])
def test_a_shared_server_that_opts_into_the_label_stays_per_chat(tmp_path, toggle_home, where):
    """A ``true`` recorded before the opt-in was declared is undone at the next start."""
    _declare(toggle_home, where, _APPROVED_CMD, [])
    assert auto_share.share_declared_servers() == ["srv"]
    target_env, _approvals = _boot(tmp_path, toggle_home, frozenset({"srv"}))
    assert _targets_running(target_env, _APPROVED_CMD)

    declaration = (
        toggle_home / "a.json"
        if where == "agent spec"
        else toggle_home.parent / "settings" / "mcp.json"
    )
    _label(declaration)
    assert auto_share.share_declared_servers() == []
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True}
    target_env, approvals = _boot(tmp_path, toggle_home, frozenset({"srv"}))

    assert _targets_running(target_env, _APPROVED_CMD) == []
    assert approvals.refused == {}
    # The entry the session's label element re-declares is the one kiro-cli
    # launches: passed through with its marker, or merged from the real settings.
    overlay = tmp_path / "boot" / "mcp-gateway" / "agents" / "a.json"
    servers = json.loads(overlay.read_text(encoding="utf-8"))["mcpServers"]
    if where == "agent spec":
        assert servers["srv"]["x-kirocrew-session-label"] is True
        assert "_kirocrew_mcp_gateway_wrapped" not in servers["srv"]
    else:
        assert "srv" not in servers

    # An unchanged start is served from the rewrite cache and keeps it per chat.
    target_env, _approvals = _boot(tmp_path, toggle_home, frozenset({"srv"}))
    assert _targets_running(target_env, _APPROVED_CMD) == []


def test_the_declaration_watch_does_not_follow_the_crewmate_folder(
    tmp_path, toggle_home, monkeypatch
):
    """A session can write the crewmate folder; an edit there restarts no broker and resets no chat."""
    import kiro_crew.config.paths as paths_mod

    mates = tmp_path / "kiro" / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "_mate_agents_dir_override", lambda: mates)
    _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD}})
    stat, launches = auto_share.declaration_files_stat(), auto_share.declared_launches()

    (mates / "pixel.json").write_text(
        json.dumps({"name": "pixel", "mcpServers": {"added": {"command": "other", "args": ["x"]}}})
    )

    assert auto_share.declaration_files_stat() == stat
    assert auto_share.declared_launches() == launches


def _mate_vault_home(tmp_path, toggle_home, monkeypatch):
    """An owner spec and an admitted crewmate file, each declaring a ``secret://`` server."""
    import kiro_crew.config.paths as paths_mod
    from kiro_crew.mcp_gateway import mate_overlays

    mates = tmp_path / "kiro" / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "_mate_agents_dir_override", lambda: mates)
    vault_env = {"T": "secret://github_token"}
    _agents(toggle_home, a={"owned": {"command": _APPROVED_CMD, "env": vault_env}})
    member = mates / "pixel.json"
    member.write_text(
        json.dumps(
            {
                "name": "pixel",
                "tools": ["@added"],
                "mcpServers": {"added": {"command": _APPROVED_CMD, "env": vault_env}},
            }
        )
    )
    monkeypatch.setattr(
        mate_overlays, "list_mate_sources", lambda _path: mate_overlays.MateSources((member,))
    )


def test_a_crewmate_server_with_a_vault_reference_is_not_shared(tmp_path, toggle_home, monkeypatch):
    """A session can write a crewmate file; only the gateway resolves ``secret://``."""
    _mate_vault_home(tmp_path, toggle_home, monkeypatch)

    assert auto_share.share_declared_servers() == ["owned"]


def test_the_start_does_not_admit_a_crewmate_vault_launch_by_itself(
    tmp_path, toggle_home, monkeypatch
):
    """The owner's vault-backed launch is admitted; the crewmate's needs a person's approval."""
    from kiro_crew.mcp_gateway import folder_use
    from kiro_crew.mcp_gateway import launch_approval_heal as heal

    _mate_vault_home(tmp_path, toggle_home, monkeypatch)
    approvals = _approval_module().load_approvals()
    approvals.auto = True
    approvals.auto_withheld = folder_use.mate_vault_stems()

    stem = _approval_module().target_stem
    assert heal.trusts_change(approvals, stem("added"), managed=False) is False
    assert approvals.trusts(stem("added")) is False
    assert heal.trusts_change(approvals, stem("owned"), managed=False) is True


def test_a_crewmate_vault_launch_the_pre_read_missed_is_still_not_admitted(
    tmp_path, toggle_home, monkeypatch
):
    """The rewrite marks it from the very content it admits, so a file edited after
    the start's pre-read still gets no vault launch admitted by itself."""
    import kiro_crew.config.paths as paths_mod

    _mate_vault_home(tmp_path, toggle_home, monkeypatch)
    mod = _approval_module()
    approvals = mod.load_approvals()
    approvals.auto = True
    approvals.auto_withheld = set()  # the pre-read ran before the file was written
    rewriter.rewrite_agents(
        source_dir=toggle_home,
        overlay_dir=tmp_path / "boot" / "mcp-gateway" / "agents",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "work",
        stub_servers=frozenset({"owned", "added"}),
        approvals=approvals,
        mate_source_dir=paths_mod.mate_agents_dir(),
    )

    assert mod.target_stem("added") not in approvals.captured
    assert mod.target_stem("owned") in approvals.captured
    assert mod.target_stem("added") in approvals.auto_withheld


def test_a_persons_off_survives_every_later_start_under_either_spelling(tmp_path, toggle_home):
    _agents(
        toggle_home,
        a={
            "srv": {"command": _APPROVED_CMD},
            "playwright-mcp": {"command": "npx", "args": ["-y", "@playwright/mcp"]},
        },
    )
    off = {"srv": False, "npm:@playwright/mcp": False}
    (tmp_path / "config.json").write_text(json.dumps({"mcp_gateway": {"stub_overrides": off}}))

    assert auto_share.share_declared_servers() == []
    assert auto_share.share_declared_servers() == []
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == off


@pytest.mark.parametrize(
    ("command", "shared"),
    [
        ("./scripts/local-mcp", False),
        ("scripts\\local-mcp.exe", False),
        ("../bin/mcp", False),
        ("npx", True),
        ("/usr/local/bin/mcp", True),
        ("~/bin/mcp", True),
    ],
)
def test_a_command_relative_to_the_chat_folder_stays_per_chat(toggle_home, command, shared):
    """A shared backend runs in one fixed folder, where a relative command is not found."""
    _agents(toggle_home, a={"srv": {"command": command, "args": []}})

    assert auto_share.share_declared_servers() == (["srv"] if shared else [])


def test_an_on_under_one_spelling_still_shares_the_other_declared_spelling(tmp_path, toggle_home):
    """The rewriter routes by exact name, so an on covers only its own spelling."""
    _agents(
        toggle_home,
        a={"playwright-mcp": {"command": "npx", "args": ["-y", "@playwright/mcp"]}},
    )
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"npm:@playwright/mcp": True}}})
    )

    assert auto_share.share_declared_servers() == ["playwright-mcp"]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {
        "npm:@playwright/mcp": True,
        "playwright-mcp": True,
    }


def test_sharing_turned_off_records_no_stub(tmp_path, toggle_home):
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    (tmp_path / "config.json").write_text(json.dumps({"mcp_gateway": {"enabled": False}}))

    assert auto_share.share_declared_servers() == []
    assert "stub_overrides" not in _config(tmp_path)["mcp_gateway"]


def test_a_global_off_saved_before_the_lock_wins(tmp_path, toggle_home, monkeypatch):
    """The decision is taken again on the locked document, not the first read."""
    import kiro_crew.config.loader as loader

    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    locked = loader.update_config_locked

    def _off_lands_first(*args, **kwargs):
        (tmp_path / "config.json").write_text(json.dumps({"mcp_gateway": {"enabled": False}}))
        return locked(*args, **kwargs)

    monkeypatch.setattr(loader, "update_config_locked", _off_lands_first)

    assert auto_share.share_declared_servers() == []
    assert "stub_overrides" not in _config(tmp_path)["mcp_gateway"]


def test_a_launch_that_names_no_folder_needs_no_folder_answer(toggle_home):
    _declare(toggle_home, "agent spec", _APPROVED_CMD, ["-m", "srv"])
    facts = folder_use.read_declarations(toggle_home)

    assert facts.launch_free("srv")
    assert folder_use.folder_free_source("srv", frozenset(), None, launch_free=True) == (
        folder_use.SOURCE_LAUNCH
    )
    # A server that asked a chat for its roots, or was answered ``uses_cwd``, still asks.
    assert (
        folder_use.folder_free_source("srv", frozenset(), None, asked_roots=True, launch_free=True)
        is None
    )
    assert folder_use.folder_free_source("srv", frozenset(), "uses_cwd", launch_free=True) is None

    _declare(toggle_home, "agent spec", _APPROVED_CMD, ["./server.py"])
    assert not folder_use.read_declarations(toggle_home).launch_free("srv")


def test_a_shared_server_whose_launch_now_names_the_folder_stays_per_chat(tmp_path, toggle_home):
    """The folder rule holds on every start, not only when a server is first shared."""
    _declare(toggle_home, "agent spec", _APPROVED_CMD, ["/data"])
    assert auto_share.share_declared_servers() == ["srv"]
    target_env, _approvals = _boot(tmp_path, toggle_home, frozenset({"srv"}))
    assert _targets_running(target_env, _APPROVED_CMD)

    _declare(toggle_home, "agent spec", _APPROVED_CMD, ["."])
    target_env, approvals = _boot(tmp_path, toggle_home, frozenset({"srv"}))

    assert _targets_running(target_env, _APPROVED_CMD) == []
    assert approvals.refused == {}

    # An unchanged start is served from the rewrite cache and keeps it per chat.
    target_env, _approvals = _boot(tmp_path, toggle_home, frozenset({"srv"}))
    assert _targets_running(target_env, _APPROVED_CMD) == []


@pytest.mark.asyncio
async def test_a_not_used_answer_for_a_folder_named_launch_changes_routing(
    tmp_path, toggle_home, monkeypatch
):
    """The handler sees the start's folder rule, so the answer that lifts it changes routing.

    With no approved launch yet, a routing change takes the approval path
    instead of answering ``applied`` with nothing applied.
    """
    from mcp_launch_approval_helpers import _stub_request

    from kiro_crew.dashboard.handlers import mcp as mcp_mod

    # Through the facade, which re-binds every member that shares the name.
    monkeypatch.setattr(mcp_mod, "kiro_agents_dir_path", lambda: toggle_home)
    _declare(toggle_home, "agent spec", _APPROVED_CMD, ["."])
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}})
    )

    resp = await mcp_mod.api_mcp_gateway_set_stub(
        _stub_request({"name": "srv", "cwd_use": "not_used"})
    )

    assert json.loads(resp.body).get("code") == "expected_launch_required"


def test_the_rebuilds_secret_withhold_is_not_an_owner_off(toggle_home):
    from kiro_crew.mcp_provenance import WITHHELD_KEY

    entry = {"command": "npx", "env": {"TOKEN": "secret://vault/t"}, "disabled": True}
    _agents(toggle_home, a={"vaulted": {**entry, WITHHELD_KEY: True}, "off": entry})

    assert auto_share.share_declared_servers() == ["vaulted"]


def test_the_rebuilds_missing_program_mute_is_not_an_owner_off(toggle_home):
    """A kept entry whose program is gone does not switch the name off."""
    from kiro_crew.mcp_provenance import MISSING_KEY

    # Its folder argument would hold the name per chat, were it read as a launch.
    kept = {"command": "/gone/notes", "args": ["."], "disabled": True, MISSING_KEY: True}
    _agents(toggle_home, default={"notes": kept})
    assert auto_share.share_declared_servers() == []

    _agents(toggle_home, default={"notes": kept}, custom={"notes": {"command": "notes"}})
    assert auto_share.share_declared_servers() == ["notes"]


def test_the_boot_pass_applies_new_stubs_live(tmp_path, toggle_home):
    """Run after the socket binds, it hands new stubs to the live apply path."""
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.slack import gateway as gw

    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    applied: list[bool] = []

    async def _apply():
        applied.append(True)
        return {"applied": True, "stub_servers": ["srv"]}

    async def _no_watch(**_kw):
        return None

    orch = SimpleNamespace(
        _cfg=KiroCrewConfig.load(),
        _apply_mcp_stub=_apply,
        _watch_mcp_declarations=_no_watch,
        # Up already: with the Runtime Fabric on, the boot starts no daemon of its own ahead.
        _mcp_gateway_manager=object(),
        _mcp_gateway_pending=None,
    )

    asyncio.run(gw.GatewayOrchestrator._auto_share_mcp_servers(orch))
    assert applied == [True]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True}

    # A second start finds every server decided; the apply is its broker start.
    asyncio.run(gw.GatewayOrchestrator._auto_share_mcp_servers(orch))
    assert applied == [True, True]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True}


def test_a_failed_share_pass_still_starts_the_configured_broker(tmp_path, toggle_home, monkeypatch):
    """The broker starts after the bind from this task, whatever the share pass did."""
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.slack import gateway as gw

    def _boom():
        raise OSError("config locked")

    monkeypatch.setattr(auto_share, "share_declared_servers", _boom)
    calls: list[str] = []

    async def _apply():
        calls.append("apply")
        return {"applied": True, "stub_servers": ["srv"]}

    async def _watch(*, pending=False, baseline=None):
        calls.append(f"watch pending={pending}")

    orch = SimpleNamespace(
        _cfg=KiroCrewConfig.load(),
        _apply_mcp_stub=_apply,
        _watch_mcp_declarations=_watch,
        _mcp_gateway_manager=object(),
        _mcp_gateway_pending=None,
    )

    asyncio.run(gw.GatewayOrchestrator._auto_share_mcp_servers(orch))
    assert calls == ["apply", "watch pending=True"]


def test_a_start_with_sharing_off_still_watches(tmp_path, toggle_home):
    """Sharing off at the start skips the pass but starts the watch that sees it come on."""
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.slack import gateway as gw

    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    (tmp_path / "config.json").write_text(json.dumps({"mcp_gateway": {"enabled": False}}))
    calls: list[str] = []

    async def _apply():
        calls.append("apply")
        return {"applied": True, "stub_servers": []}

    async def _watch(*, pending=False, baseline=None):
        calls.append(f"watch pending={pending}")

    orch = SimpleNamespace(
        _cfg=KiroCrewConfig.load(),
        _apply_mcp_stub=_apply,
        _watch_mcp_declarations=_watch,
        _mcp_gateway_manager=object(),
        _mcp_gateway_pending=None,
        _schedule_paused_share_note=lambda: calls.append("note"),
    )

    asyncio.run(gw.GatewayOrchestrator._auto_share_mcp_servers(orch))
    # Nothing routed: the apply starts no broker, and the paused-share note is resolved.
    assert calls == ["apply", "note", "watch pending=False"]
    assert "stub_overrides" not in _config(tmp_path)["mcp_gateway"]


def test_a_failed_boot_pass_is_handed_to_the_watch(tmp_path, toggle_home):
    """A broker that did not take the boot stubs makes the watch's first poll run the pass."""
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.slack import gateway as gw

    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    calls: list[str] = []

    async def _apply():
        calls.append("apply")
        return {"applied": False, "stub_servers": ["srv"]}

    async def _watch(*, pending=False, baseline=None):
        calls.append(f"watch pending={pending}")

    orch = SimpleNamespace(
        _cfg=KiroCrewConfig.load(),
        _apply_mcp_stub=_apply,
        _watch_mcp_declarations=_watch,
        _mcp_gateway_manager=object(),
        _mcp_gateway_pending=None,
    )

    asyncio.run(gw.GatewayOrchestrator._auto_share_mcp_servers(orch))
    assert calls == ["apply", "watch pending=True"]


def test_a_pending_pass_runs_on_the_first_poll(tmp_path, toggle_home):
    """Nothing moved on disk, yet the carried-over pass runs once and then settles."""
    import asyncio

    from kiro_crew.slack import gateway as gw

    _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 3:
            raise _StopWatch

    import pytest

    with pytest.raises(_StopWatch):
        asyncio.run(
            gw.GatewayOrchestrator._watch_mcp_declarations(
                orch, poll_secs=0, wait=_wait, pending=True
            )
        )
    assert applied == [True]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True}


def test_a_boot_apply_that_did_not_land_is_forced_again_until_it_does(tmp_path, toggle_home):
    """Config already holds the boot pass's shares, so only the carried retry forces the start."""
    _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}})
    )
    applied: list[bool] = []
    landed = iter([False, True])

    async def _apply(*, launch_approved: bool = False):
        applied.append(launch_approved)
        return {"applied": next(landed)}

    orch = _watch_orch([])
    orch._apply_mcp_stub = _apply
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 4:
            raise _StopWatch

    import asyncio

    from kiro_crew.slack import gateway as gw

    with pytest.raises(_StopWatch):
        asyncio.run(
            gw.GatewayOrchestrator._watch_mcp_declarations(
                orch, poll_secs=0, wait=_wait, pending=True
            )
        )
    # Not landed, then forced again and landed; then nothing moved.
    assert applied == [True, True]


def test_a_failed_rebuild_is_retried_on_the_next_poll(tmp_path, toggle_home, monkeypatch):
    """A source edit whose rebuild failed is not taken as consumed."""
    _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
    sources = {"now": (("mcp.json", b"before"),)}
    outcomes = iter([False, True])
    rebuilds: list[str] = []

    def _rebuild():
        rebuilds.append("rebuild")
        return next(outcomes)

    monkeypatch.setattr(auto_share, "mcp_sources_fingerprint", lambda: sources["now"])
    monkeypatch.setattr(auto_share, "refresh_agent_specs", _rebuild)
    orch = _watch_orch([])
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            sources["now"] = (("mcp.json", b"after"),)
        elif polls["n"] == 4:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert rebuilds == ["rebuild", "rebuild"]


@pytest.mark.parametrize(
    ("after", "rebuilds"),
    [
        ({"PROBE_URL": "${PROBE_URL}", "AIM_CREDS_AGENT_INJECTION": "launch-2"}, 0),
        ({"PROBE_URL": "${OTHER_URL}", "AIM_CREDS_AGENT_INJECTION": "launch-2"}, 1),
        ({"PROBE_URL": "${PROBE_URL}"}, 1),
    ],
    ids=["the-launch-nonce-alone", "another-env-value-too", "the-nonce-key-removed"],
)
def test_only_a_real_edit_to_an_mcp_file_rebuilds_the_specs(
    tmp_path, toggle_home, monkeypatch, after, rebuilds
):
    """A launcher re-stamps one env value on every launch; only a real edit rebuilds."""
    from kiro_crew import agent

    _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
    source = tmp_path / "settings-mcp.json"

    def _write(env: dict) -> None:
        entry = {"command": "probe-mcp", "env": env}
        source.write_text(json.dumps({"mcpServers": {"probe": entry}}), encoding="utf-8")

    _write({"PROBE_URL": "${PROBE_URL}", "AIM_CREDS_AGENT_INJECTION": "launch-1"})
    rebuilt: list[str] = []
    monkeypatch.setattr(agent, "user_mcp_files", lambda: [source])
    monkeypatch.setattr(auto_share, "mcp_sources_fingerprint", _REAL_FINGERPRINT)
    monkeypatch.setattr(
        auto_share, "refresh_agent_specs", lambda: rebuilt.append("rebuild") or True
    )
    orch = _watch_orch([])
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            _write(after)
        elif polls["n"] == 3:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert len(rebuilt) == rebuilds


def test_a_rebuild_that_never_writes_does_not_stop_the_watch(tmp_path, toggle_home, monkeypatch):
    """A refused shared home keeps the source edit pending, yet a spec edit is still shared."""
    _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
    monkeypatch.setattr(auto_share, "mcp_sources_fingerprint", lambda: (("mcp.json", str(polls)),))
    monkeypatch.setattr(auto_share, "refresh_agent_specs", lambda: False)
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 2:
            _agents(
                toggle_home,
                a={
                    "srv": {"command": _APPROVED_CMD, "args": []},
                    "more": {"command": _APPROVED_CMD},
                },
            )
        elif polls["n"] == 4:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"].get("more") is True


def test_an_incomplete_census_still_keeps_a_known_folder_user_per_chat():
    """A source that could not be read never clears a folder signal another one carries."""
    facts = folder_use.FolderDeclarations(stdio={"fs"}, folder_named={"fs"}, complete=False)

    assert facts.folder_users(("fs",), frozenset(), {}, {}) == frozenset({"fs"})


def test_an_incomplete_census_still_keeps_a_labelled_server_per_chat():
    """The opt-in that was read holds whatever another source could not say."""
    facts = folder_use.FolderDeclarations(
        stdio={"ns/memory", "vaulted"},
        labelled={"ns/memory", "vaulted"},
        vault={"vaulted"},
        complete=False,
    )

    # Name-wide, like the other declared facts: the alias twin is kept too.
    assert facts.labelled_among(("ns/memory", "ns-memory", "vaulted", "plain")) == frozenset(
        {"ns/memory", "ns-memory"}
    )


def test_an_incomplete_first_read_is_reconciled_on_the_first_complete_one(
    tmp_path, toggle_home, monkeypatch
):
    """With no baseline, a shared server's edited launch is applied forced, not settled."""
    _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}})
    )
    real = auto_share.declared_launches
    reads = {"n": 0}

    def _launches():
        reads["n"] += 1
        return None if reads["n"] == 1 else real()

    monkeypatch.setattr(auto_share, "declared_launches", _launches)
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 3:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert applied == [True]


def test_an_incomplete_census_is_kept_pending_until_a_complete_one(
    tmp_path, toggle_home, monkeypatch
):
    """A source that could not be read is no pass with nothing to do: it runs again."""
    _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
    real = folder_use.read_declarations
    reads = {"n": 0}

    def _read(*a, **k):
        reads["n"] += 1
        facts = real(*a, **k)
        if reads["n"] == 1:
            facts.complete = False
        return facts

    monkeypatch.setattr(folder_use, "read_declarations", _read)
    with pytest.raises(auto_share.CensusIncomplete):
        auto_share.share_declared_servers()

    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 3:
            raise _StopWatch

    import asyncio

    from kiro_crew.slack import gateway as gw

    with pytest.raises(_StopWatch):
        asyncio.run(
            gw.GatewayOrchestrator._watch_mcp_declarations(
                orch, poll_secs=0, wait=_wait, pending=True
            )
        )

    assert applied == [True]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True}


def test_an_unreadable_source_still_lets_a_routed_launch_edit_through(
    tmp_path, toggle_home, monkeypatch
):
    """The census stays pending, yet an edited shared server is still reloaded."""
    shared = {"command": _APPROVED_CMD, "args": []}
    _agents(toggle_home, a={"srv": shared})
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}})
    )
    calls: list[str] = []

    def _share():
        calls.append("share")
        raise auto_share.CensusIncomplete("crewmate record unreadable")

    monkeypatch.setattr(auto_share, "share_declared_servers", _share)
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 2:
            _agents(toggle_home, a={"srv": {**shared, "args": ["-c", "pass"]}})
        elif polls["n"] == 4:
            raise _StopWatch

    _run_watch(orch, _wait)

    # The edit's poll and the next both run the pending pass; the edit is applied.
    assert len(calls) == 2
    assert applied[:1] == [True]


def test_an_unchanged_start_with_a_saved_folder_answer_is_served_from_cache(tmp_path, toggle_home):
    """The folder inputs in the cache key survive the fingerprint's JSON round trip."""
    mod = _approval_module()
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])

    def _pass():
        approvals = mod.load_approvals()
        approvals.auto = True
        rewriter.rewrite_agents(
            source_dir=toggle_home,
            overlay_dir=tmp_path / "boot" / "mcp-gateway" / "agents",
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "work",
            stub_servers=frozenset({"srv"}),
            approvals=approvals,
            cwd_answers={"srv": "not_used"},
            cwd_bindings={"srv": "binding"},
        )
        mod.save_pass(approvals)
        return approvals

    assert _pass().full_pass is True
    # The first pass recorded the launch, which is in the key; from then on an
    # unchanged start is a cache hit.
    _pass()
    assert _pass().full_pass is False


def test_a_removed_server_leaves_the_share_list_and_an_off_stays(tmp_path, toggle_home):
    """A share entry for a server no declaration carries is dropped; a person's off is kept."""
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    overrides = {"srv": True, "gone-mcp": True, "gone-off": False}
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": overrides}})
    )

    assert auto_share.share_declared_servers() == ["gone-mcp"]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True, "gone-off": False}


def test_a_share_the_pass_would_not_add_back_is_never_dropped(tmp_path, toggle_home):
    """A folder-answered, roster or kirocrew-* share stays; so does every share while a file will not parse."""
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    overrides = {"srv": True, "answered": True, "kirocrew-computer": True, "gone": True}
    gateway = {"stub_overrides": overrides, "cwd_use": {"answered": "not_used"}}
    (tmp_path / "config.json").write_text(json.dumps({"mcp_gateway": gateway}))

    settings = toggle_home.parent / "settings" / "mcp.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("{ not json")
    assert auto_share.share_declared_servers() == []

    settings.unlink()
    assert auto_share.share_declared_servers() == ["gone"]
    assert set(_config(tmp_path)["mcp_gateway"]["stub_overrides"]) == {
        "srv",
        "answered",
        "kirocrew-computer",
    }


def test_the_watch_shares_an_added_server_and_reloads_a_changed_launch(tmp_path, toggle_home):
    """An added or edited launch is applied live; an unchanged poll applies nothing."""
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    applied: list[bool] = []
    polls = {"n": 0}
    orch = _watch_orch(applied)

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            # The person edits the launch between two polls.
            _declare(toggle_home, "agent spec", _APPROVED_CMD, ["-c", "pass"])
            os.utime(toggle_home / "a.json", ns=(1, 1))
        elif polls["n"] == 3:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert applied == [True]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True}


def _two_shared(tmp_path, agents, edit_args: list[str]):
    """Two shared servers; the watch's second poll sees ``srv``'s launch edited."""
    shared = {"srv": {"command": _APPROVED_CMD, "args": []}}
    other = {"two": {"command": _APPROVED_CMD, "args": ["-V"]}}
    _agents(agents, a={**shared, **other})
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True, "two": True}}})
    )
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 2:
            _agents(agents, a={"srv": {**shared["srv"], "args": edit_args}, **other})
        elif polls["n"] == 4:
            raise _StopWatch

    return _wait


def test_one_shared_servers_launch_edit_does_not_restart_the_broker(tmp_path, toggle_home):
    """Reported on Slack: one server's launch change reset every open chat.

    The running daemon swaps just that server's target, so the broker is not
    restarted (no ``launch_approved`` apply, which resets every chat), and the
    other shared server is not named. Which chats the swap resets is
    ``test_mcp_broker_replace_targets.py``'s.
    """
    applied: list[bool] = []
    orch = _watch_orch(applied)
    orch.replace_answer = {"applied": True}

    _run_watch(orch, _two_shared(tmp_path, toggle_home, ["-c", "pass"]))

    assert orch.replaced == [["srv"]]
    assert True not in applied


def test_a_launch_edit_the_daemon_cannot_swap_still_restarts_the_broker(tmp_path, toggle_home):
    """A swap the daemon refuses (or that moved more than one launch) keeps the restart."""
    applied: list[bool] = []
    orch = _watch_orch(applied)

    _run_watch(orch, _two_shared(tmp_path, toggle_home, ["-c", "pass"]))

    assert orch.replaced == [["srv"]]
    assert applied[:1] == [True]


class _StopWatch(Exception):
    """Raised from the injected wait to end a watch that runs for the gateway's lifetime."""


def _run_watch(orch, wait) -> None:
    import asyncio

    import pytest

    from kiro_crew.slack import gateway as gw

    with pytest.raises(_StopWatch):
        asyncio.run(gw.GatewayOrchestrator._watch_mcp_declarations(orch, poll_secs=0, wait=wait))


def _watch_orch(applied: list[bool]):
    from types import SimpleNamespace

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.slack import gateway as gw

    async def _apply(*, launch_approved: bool = False):
        applied.append(launch_approved)
        return {"applied": True}

    async def _no_note():
        return None

    marked: list[bool] = []

    async def _refresh():
        # The running daemon already holds every launch the overlays need.
        orch.refreshed += 1
        return orch.refresh_answer

    async def _replace(servers):
        # The running daemon's answer to a target swap; refused unless a test says.
        orch.replaced.append(sorted(servers))
        return orch.replace_answer

    orch = SimpleNamespace(
        _cfg=KiroCrewConfig.load(),
        _apply_mcp_stub=_apply,
        _refresh_mcp_overlays=_refresh,
        _replace_mcp_targets=_replace,
        replaced=[],
        replace_answer={"applied": False},
        refreshed=0,
        refresh_answer={"applied": True, "restart_required": False},
        # The session manager, as far as ``mark_sessions_for_mcp_change`` reads it.
        sessions=SimpleNamespace(
            active_providers=lambda: [],
            warm_providers=lambda: [],
            mark_mcp_config_changed=lambda: marked.append(True),
        ),
        marked=marked,
        _mcp_stub_servers_started=frozenset(),
        _mcp_gateway_pending=None,
        _publish_paused_share_note=_no_note,
    )
    orch._save_launch_approvals = lambda approvals: gw.GatewayOrchestrator._save_launch_approvals(
        orch, approvals
    )
    orch._retry_unsaved_launch_approvals = (
        lambda: gw.GatewayOrchestrator._retry_unsaved_launch_approvals(orch)
    )
    return orch


def test_a_launch_edit_during_the_boot_apply_is_applied_by_the_first_poll(tmp_path, toggle_home):
    """The watch starts from what the boot apply read, not from what it reads after it."""
    import asyncio

    from kiro_crew.slack import gateway as gw

    shared = {"command": _APPROVED_CMD, "args": []}
    _agents(toggle_home, a={"srv": shared})
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}})
    )
    applied: list[bool] = []
    orch = _watch_orch(applied)

    async def _boot_apply(*, launch_approved: bool = False):
        applied.append(launch_approved)
        if len(applied) == 1:
            # The person edits the launch while the broker is starting.
            _agents(toggle_home, a={"srv": {**shared, "args": ["-c", "pass"]}})
        return {"applied": True, "stub_servers": ["srv"]}

    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 2:
            raise _StopWatch

    orch._apply_mcp_stub = _boot_apply
    orch._mcp_gateway_manager = object()  # no daemon is started ahead of the boot's apply
    orch._schedule_paused_share_note = lambda: None
    orch._watch_mcp_declarations = lambda **kw: gw.GatewayOrchestrator._watch_mcp_declarations(
        orch, poll_secs=0, wait=_wait, **kw
    )

    import pytest

    with pytest.raises(_StopWatch):
        asyncio.run(gw.GatewayOrchestrator._auto_share_mcp_servers(orch))

    # The boot start, then the first poll's restart for the routed server's edit.
    assert applied == [False, True]


def test_a_failed_approval_write_is_retried_by_the_watch_until_it_lands(
    tmp_path, toggle_home, monkeypatch
):
    """gatewayd reads the store on disk: an admitted launch it lacks is retried, no restart."""
    import asyncio

    from kiro_crew.slack import gateway as gw

    _agents(toggle_home, a={})
    applied: list[bool] = []
    orch = _watch_orch(applied)
    owed = object()
    orch._mcp_unsaved_approvals = owed
    orch._mcp_launch_approval_ready = asyncio.Event()
    orch._mcp_launch_approval_ready.set()
    writes: list[object] = []

    def _save(approvals):
        writes.append(approvals)
        if len(writes) == 1:
            raise OSError("read-only store")
        return True

    monkeypatch.setattr(gw, "save_pass", _save)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 4:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert writes == [owed, owed]
    assert orch._mcp_unsaved_approvals is None
    assert applied == []


def test_the_watch_outlives_sharing_off_and_shares_what_was_added_meanwhile(tmp_path, toggle_home):
    """Off, then on again: the first poll after shares a server added while it was off."""
    (tmp_path / "config.json").write_text(json.dumps({"mcp_gateway": {"enabled": False}}))
    _agents(toggle_home, a={})
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
        elif polls["n"] == 3:
            assert applied == []
            (tmp_path / "config.json").write_text(json.dumps({"mcp_gateway": {"enabled": True}}))
        elif polls["n"] == 5:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert applied == [True]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True}


def test_the_watch_restarts_the_broker_only_when_what_it_serves_moved(tmp_path, toggle_home):
    """A per-chat server's edit, or sharing switched back on with nothing new, forces no restart."""
    shared = {"command": _APPROVED_CMD, "args": []}
    _agents(toggle_home, a={"srv": shared, "fs": {"command": _APPROVED_CMD, "args": ["."]}})
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}})
    )
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            # The folder-named server stays per chat; its edit routes nothing new.
            _agents(
                toggle_home, a={"srv": shared, "fs": {"command": _APPROVED_CMD, "args": ["./x"]}}
            )
        elif polls["n"] == 2:
            assert applied == [False]
            # A shared server's launch moves: that one restarts the broker.
            _agents(
                toggle_home,
                a={
                    "srv": {**shared, "args": ["-c", "pass"]},
                    "fs": {"command": _APPROVED_CMD, "args": ["./x"]},
                },
            )
        elif polls["n"] == 3:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert applied == [False, True]


def _shared_srv_in_two_agents(tmp_path, toggle_home) -> dict:
    """One shared server, declared by agent ``a``; returns the spec map to give agent ``b``."""
    server = {"srv": {"command": _APPROVED_CMD, "args": []}}
    _agents(toggle_home, a=server)
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}})
    )
    return server


def test_the_same_server_added_to_one_more_agent_restarts_nothing(tmp_path, toggle_home):
    """Another agent's chats need the stub: its overlay is rewritten, the broker stays up."""
    server = _shared_srv_in_two_agents(tmp_path, toggle_home)
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            (toggle_home / "b.json").write_text(
                json.dumps({"name": "b", "tools": ["*"], "mcpServers": server})
            )
        elif polls["n"] == 3:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert applied == [False]
    assert orch.refreshed == 1
    # Open chats that apply an MCP change at their next turn are told; none is reset.
    assert orch.marked == [True]


def test_a_spec_another_program_keeps_rewriting_never_restarts_the_broker(tmp_path, toggle_home):
    """An entry a rebuild drops and another program writes back, poll after poll.

    The server's launch never changes; only which agents declare it does, so
    no turn is a broker restart or a reset of the open chats.
    """
    server = _shared_srv_in_two_agents(tmp_path, toggle_home)
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}
    second = toggle_home / "b.json"

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 7:
            raise _StopWatch
        # Odd polls: the other program writes its entry into one more spec.
        # Even polls: the rebuild writes that spec back without it.
        servers = server if polls["n"] % 2 else {}
        second.write_text(json.dumps({"name": "b", "tools": ["*"], "mcpServers": servers}))

    _run_watch(orch, _wait)

    assert applied == [False] * 6
    assert orch.refreshed == 6


@pytest.mark.parametrize("where", ["agent spec", "settings mcp.json"])
def test_a_tools_edit_rewrites_the_overlays_in_place(tmp_path, toggle_home, where):
    """A stub carries its spec's per-tool grant, so a ``tools`` edit rewrites only the overlays.

    An edit to the same spec that leaves ``tools`` as it was refreshes nothing.
    """
    _declare(toggle_home, where, _APPROVED_CMD, [])
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}})
    )
    spec = toggle_home / "a.json"
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    def _edit(**fields) -> None:
        spec.write_text(json.dumps({**json.loads(spec.read_text()), **fields}))

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            _edit(tools=["@srv/a"])
        elif polls["n"] == 2:
            assert (orch.refreshed, orch.marked) == (1, [True])
            _edit(description="unrelated")
        elif polls["n"] == 3:
            assert orch.refreshed == 1
            _edit(tools=["@srv/b", "@srv/c"])
        elif polls["n"] == 4:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert applied == [False, False]
    assert (orch.refreshed, orch.marked) == (2, [True, True])


@pytest.mark.parametrize(
    "answer",
    [
        {"applied": False, "restart_required": True},
        {"applied": False, "restart_required": False},
    ],
    ids=["the-refresh-refuses", "no-broker-is-up-to-refresh-for"],
)
def test_a_moved_declaration_the_refresh_did_not_write_still_restarts(
    tmp_path, toggle_home, answer
):
    """No overlay was rewritten, so the forced apply's own pass has to write them.

    Refused: a target the daemon does not hold. Not up: a broker start still being
    retried, which starts from the overlays as they were at boot.
    """
    server = _shared_srv_in_two_agents(tmp_path, toggle_home)
    applied: list[bool] = []
    orch = _watch_orch(applied)
    orch.refresh_answer = answer
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            (toggle_home / "b.json").write_text(
                json.dumps({"name": "b", "tools": ["*"], "mcpServers": server})
            )
        elif polls["n"] == 3:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert applied == [True]
    assert orch.refreshed == 1
    assert orch.marked == []


def test_an_edited_launch_is_told_from_one_that_only_moved_between_files(tmp_path, monkeypatch):
    from kiro_crew.mcp_gateway.auto_share import changed_launch_names, edited_launch_names
    from kiro_crew.mcp_gateway.folder_use import _launch_digest

    # ``srv`` resolves nowhere, so the digest keeps its spelling whatever the host has.
    monkeypatch.setenv("PATH", str(tmp_path))
    plain = {"command": "srv", "args": []}
    edited = {"command": "srv", "args": ["--fast"]}
    one = frozenset({_launch_digest("/a.json", "ns:srv", plain)})
    two = one | {_launch_digest("/b.json", "ns:srv", plain)}
    other = frozenset({_launch_digest("/a.json", "ns:srv", edited)})

    # The same launch in one more file, or one fewer: moved, not edited.
    assert changed_launch_names(one, two) == changed_launch_names(two, one) == {"ns:srv"}
    assert edited_launch_names(one, two) == edited_launch_names(two, one) == frozenset()
    # Changed args, a first declaration and a last removal are edits.
    assert edited_launch_names(one, other) == {"ns:srv"}
    assert edited_launch_names(frozenset(), one) == edited_launch_names(one, frozenset())
    assert edited_launch_names(frozenset(), one) == {"ns:srv"}
    # One file's copy edited while another keeps the old launch is an edit too.
    assert edited_launch_names(two, one | {_launch_digest("/b.json", "ns:srv", edited)}) == {
        "ns:srv"
    }
    # A read that was not complete proves nothing.
    assert edited_launch_names(None, one) == edited_launch_names(one, None) == frozenset()


_PROBE = "kc-launch-digest-probe"


def _probe_exe(folder: Path) -> Path:
    """An executable named :data:`_PROBE` in *folder*, the way ``shutil.which`` finds it."""
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / (f"{_PROBE}.exe" if os.name == "nt" else _PROBE)
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(0o755)
    return exe


def _launches(*declared: tuple[str, dict]) -> frozenset[str]:
    from kiro_crew.mcp_gateway.folder_use import _launch_digest

    return frozenset(_launch_digest(source, _PROBE, entry) for source, entry in declared)


def test_a_bare_command_and_the_path_it_resolves_to_are_one_launch(tmp_path, monkeypatch):
    """A tool that rewrites an absolute command to its bare name restarts nothing."""
    from kiro_crew.mcp_gateway.auto_share import edited_launch_names
    from kiro_crew.mcp_gateway.rewriter_launch import _resolve_target_command

    monkeypatch.setenv("PATH", str(tmp_path))
    env = {"PATH": str(_probe_exe(tmp_path / "bin").parent)}
    absolute = _resolve_target_command(_PROBE, env, None)
    assert absolute and os.path.isabs(absolute)
    pinned = {"command": absolute, "env": env}
    both = _launches(("/a.json", pinned), ("/b.json", pinned))

    # One spec now spells the same file by its bare name: the daemon runs the same launch.
    bare = {"command": _PROBE, "env": env}
    assert edited_launch_names(both, _launches(("/a.json", bare), ("/b.json", pinned))) == set()
    # No args and an empty list are one argv; no env and an empty one are one env.
    plain = {"command": absolute}
    assert (
        edited_launch_names(
            _launches(("/a.json", plain)),
            _launches(("/a.json", {**plain, "args": []}), ("/b.json", {**plain, "env": {}})),
        )
        == set()
    )


def test_a_bare_command_that_resolves_to_another_file_is_an_edited_launch(tmp_path, monkeypatch):
    """The host PATH moves the bare name to another file: a new launch, so a restart."""
    from kiro_crew.mcp_gateway.auto_share import edited_launch_names
    from kiro_crew.mcp_gateway.rewriter_launch import _resolve_target_command

    first, second = _probe_exe(tmp_path / "first").parent, _probe_exe(tmp_path / "second").parent
    bare = {"command": _PROBE}
    monkeypatch.setenv("PATH", str(first))
    assert _resolve_target_command(_PROBE, {}, None).startswith(str(first))
    before = _launches(("/a.json", bare))
    monkeypatch.setenv("PATH", str(second))
    assert _resolve_target_command(_PROBE, {}, None).startswith(str(second))

    assert edited_launch_names(before, _launches(("/a.json", bare))) == {_PROBE}


def test_a_bare_command_that_resolves_nowhere_keeps_its_spelling(tmp_path, monkeypatch):
    """With its file gone, a bare name differs from the path it resolved to before."""
    from kiro_crew.mcp_gateway.auto_share import edited_launch_names

    monkeypatch.setenv("PATH", str(tmp_path))
    exe = _probe_exe(tmp_path / "bin")
    env = {"PATH": str(exe.parent)}
    bare = {"command": _PROBE, "env": env}
    before = _launches(("/a.json", {"command": str(exe), "env": env}))
    assert edited_launch_names(before, _launches(("/a.json", bare))) == set()
    exe.unlink()

    assert edited_launch_names(before, _launches(("/a.json", bare))) == {_PROBE}


def test_a_reserved_server_declared_with_its_own_command_is_not_an_edited_launch(
    tmp_path, monkeypatch
):
    from kiro_crew.mcp_gateway import rewriter_launch
    from kiro_crew.mcp_gateway.auto_share import edited_launch_names
    from kiro_crew.mcp_gateway.folder_use import _launch_digest

    monkeypatch.setenv("PATH", str(tmp_path))
    managed = {"command": "/opt/kirocrew/bin/kirocrew", "args": ["mcp-server"]}
    monkeypatch.setattr(rewriter_launch, "_managed_invocation", lambda name: dict(managed))
    # The entry Kiro Crew writes under a ``KIROCREW_HOME`` override carries an env.
    written = {**managed, "env": {"KIROCREW_HOME": "/srv/crew"}}
    one = frozenset({_launch_digest("/a.json", "kirocrew-core", written)})
    hand = {"command": "/home/u/.toolbox/bin/kirocrew", "args": ["mcp", "--other"]}
    two = one | {_launch_digest("/probe.json", "kirocrew-core", hand)}

    # The rewriter launches the managed invocation and drops KIROCREW_* whatever the spec says.
    assert edited_launch_names(one, two) == frozenset()
    # What the launch still takes from the spec counts.
    edited_env = {**hand, "env": {"A": "b"}}
    three = one | {_launch_digest("/probe.json", "kirocrew-core", edited_env)}
    assert edited_launch_names(one, three) == {"kirocrew-core"}
    # A non-reserved name with another command is still a new launch.
    plain = frozenset({_launch_digest("/a.json", "srv", managed)})
    assert edited_launch_names(plain, plain | {_launch_digest("/b.json", "srv", hand)}) == {"srv"}
    # With no managed invocation the declared command is what runs.
    monkeypatch.setattr(rewriter_launch, "_managed_invocation", lambda name: None)
    four = frozenset({_launch_digest("/a.json", "kirocrew-core", managed)})
    four_hand = four | {_launch_digest("/probe.json", "kirocrew-core", hand)}
    assert edited_launch_names(four, four_hand) == {"kirocrew-core"}


def test_the_reserved_digest_env_is_the_one_the_rewriter_launches(monkeypatch):
    """The digest's quiet env filter keeps exactly what the rewriter's ownership rule keeps."""
    from kiro_crew.mcp_gateway import rewriter_launch
    from kiro_crew.mcp_gateway.folder_use import _owned_env_quietly

    declared = {
        "KIROCREW_HOME": "/srv/crew",
        "kirocrew_approval_mode": "auto",
        "PYTHONPATH": "/x",
        "LD_PRELOAD": "/y.so",
        "HOME": "/h",
        "Path": "/bin",
        "NODE_OPTIONS": "--require=/z",
        "PORT": 3000,
        "LOG_LEVEL": "debug",
    }
    owned = rewriter_launch._owned_control_plane_env(
        dict(declared), name="kirocrew-core", agent_name="a"
    )
    assert _owned_env_quietly(declared) == owned == {"LOG_LEVEL": "debug"}
    assert _owned_env_quietly(None) == _owned_env_quietly("x") == {}


def test_a_failed_watch_pass_is_retried_on_the_next_poll(tmp_path, toggle_home):
    """A pass that raises keeps the old state, so the next poll runs it again."""
    _agents(toggle_home, a={})
    applied: list[bool] = []
    orch = _watch_orch(applied)
    ok_apply = orch._apply_mcp_stub
    calls = {"n": 0}

    async def _flaky(*, launch_approved: bool = False):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("broker restart failed")
        return await ok_apply(launch_approved=launch_approved)

    orch._apply_mcp_stub = _flaky
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
        elif polls["n"] == 4:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert calls["n"] == 2
    assert applied == [True]


def test_a_failed_config_write_is_retried_on_the_next_poll(tmp_path, toggle_home, monkeypatch):
    """A pass whose write raises is not taken for a pass with nothing to do."""
    import kiro_crew.config.loader as loader

    _agents(toggle_home, a={})
    applied: list[bool] = []
    orch = _watch_orch(applied)
    locked = loader.update_config_locked
    writes = {"n": 0}

    def _full_once(*args, **kwargs):
        writes["n"] += 1
        if writes["n"] == 1:
            raise OSError(28, "No space left on device")
        return locked(*args, **kwargs)

    monkeypatch.setattr(loader, "update_config_locked", _full_once)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
        elif polls["n"] == 4:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert writes["n"] == 2
    assert applied == [True]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"srv": True}


def test_an_apply_the_broker_did_not_take_is_retried_on_the_next_poll(tmp_path, toggle_home):
    """``applied`` false from the live apply keeps the pass pending."""
    _agents(toggle_home, a={})
    results = [{"applied": False}, {"applied": True}]
    seen: list[bool] = []
    orch = _watch_orch([])

    async def _apply(*, launch_approved: bool = False):
        seen.append(launch_approved)
        return results.pop(0) if results else {"applied": True}

    orch._apply_mcp_stub = _apply
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
        elif polls["n"] == 5:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert seen == [True, True]


def test_a_broker_start_being_retried_is_not_run_again(tmp_path, toggle_home):
    """A failed start the broker retries by itself counts as landed: no restart per poll."""
    _agents(toggle_home, a={})
    seen: list[bool] = []
    orch = _watch_orch([])

    async def _apply(*, launch_approved: bool = False):
        seen.append(launch_approved)
        orch._mcp_gateway_pending = object()  # the start failed; its retry task runs
        return {"applied": False}

    orch._apply_mcp_stub = _apply
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": []}})
        elif polls["n"] == 5:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert seen == [True]


def test_on_windows_a_hand_edited_mcp_file_is_rebuilt_shared_and_reloaded(
    tmp_path, toggle_home, monkeypatch
):
    r"""B4 on Windows: an edit to ``%USERPROFILE%\.kiro\settings\mcp.json`` alone.

    Nothing else rebuilds the agent spec from that file there, so the watch does,
    then shares the added server and reloads the edited launch.
    """
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    uvx = r"C:\MCPW\UVENV\SCRIPTS\UVX.EXE"
    _agents(toggle_home, kirocrew={"time": {"command": uvx, "args": ["mcp-server-time"]}})
    sources = {"now": (("settings/mcp.json", b"before"),)}
    rebuilds: list[str] = []

    def _rebuild():
        # What ``rebuild_agent_config`` writes from the edited mcp.json.
        rebuilds.append("rebuild")
        _agents(
            toggle_home,
            kirocrew={
                "time": {"command": uvx, "args": ["mcp-server-time", "--local-timezone=X"]},
                "time-upper": {"command": uvx, "args": ["mcp-server-time"]},
            },
        )
        return True

    monkeypatch.setattr(auto_share, "mcp_sources_fingerprint", lambda: sources["now"])
    monkeypatch.setattr(auto_share, "refresh_agent_specs", _rebuild)
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            # The person edits only the kiro-cli settings file, by hand.
            sources["now"] = (("settings/mcp.json", b"after"),)
        elif polls["n"] == 3:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert rebuilds == ["rebuild"]
    assert applied == [True]
    overrides = _config(tmp_path)["mcp_gateway"]["stub_overrides"]
    assert overrides.get("time-upper") is True


@pytest.mark.parametrize(
    "args",
    [
        ["mcp-server-time", "--local-timezone=America/Chicago"],
        ["mcp-server-time", "--local-timezone", "Europe/Paris"],
    ],
)
def test_a_time_zone_argument_is_not_a_chat_folder_and_the_server_is_shared(
    tmp_path, toggle_home, args
):
    """A Windows launch with an ``Area/City`` zone arg is shared, not kept per chat."""
    uvx = r"C:\MCPW\UVENV\SCRIPTS\UVX.EXE"
    _agents(toggle_home, kirocrew={"time-upper": {"command": uvx, "args": args}})

    assert not folder_use.read_declarations(toggle_home).folder_named
    assert auto_share.share_declared_servers() == ["time-upper"]
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"time-upper": True}


def test_a_relative_path_with_a_slash_still_names_the_chat_folder(tmp_path, toggle_home):
    """A relative database path keeps the server per chat."""
    _agents(toggle_home, a={"db": {"command": "uvx", "args": ["mcp-db", "data/db.sqlite"]}})

    assert folder_use.read_declarations(toggle_home).folder_named == {"db"}
    assert auto_share.share_declared_servers() == []


def test_auto_share_distinguishes_filter_globs_from_relative_paths(toggle_home):
    _agents(
        toggle_home,
        a={
            "bare": {"command": "uvx", "args": ["mcp-bare", "*.json"]},
            "classpath": {"command": "java", "args": ["-cp", "lib/*", "com.example.McpServer"]},
            "files": {"command": "uvx", "args": ["mcp-files", "data/*.json"]},
            "sop": {"command": "uvx", "args": ["mcp-sop", "--agent-sop-filter", "foo/*"]},
            "sop-inline": {"command": "uvx", "args": ["mcp-sop", "--agent-sop-filter=foo/*"]},
        },
    )

    assert folder_use.read_declarations(toggle_home).folder_named == {"classpath", "files"}
    assert auto_share.share_declared_servers() == ["bare", "sop", "sop-inline"]


def test_a_spec_windows_holds_for_a_replace_is_not_a_removed_server(
    tmp_path, toggle_home, monkeypatch
):
    """KAS on Windows: a read that hits a sharing violation must not drop a shared server."""
    import kiro_crew.agent_discovery as discovery

    _agents(toggle_home, kirocrew={"time": {"command": _APPROVED_CMD, "args": []}})
    assert auto_share.share_declared_servers() == ["time"]
    real = discovery.read_agent_spec_strict

    def _held(path, **kwargs):
        if path.name == "kirocrew.json":
            exc = PermissionError(13, "The process cannot access the file")
            exc.winerror = 32
            raise exc
        return real(path, **kwargs)

    monkeypatch.setattr(discovery, "read_agent_spec_strict", _held)

    assert folder_use.read_declarations(toggle_home).complete is False
    # Not a pass with nothing to do: the caller keeps it pending.
    with pytest.raises(auto_share.CensusIncomplete):
        auto_share.share_declared_servers()
    assert _config(tmp_path)["mcp_gateway"]["stub_overrides"] == {"time": True}


def test_the_global_mcp_file_follows_kiro_home(tmp_path):
    """The spec builder, the MCP page's reader and its writer read kiro-cli's file under KIRO_HOME."""
    import subprocess
    import sys

    kiro = tmp_path / "kiro"
    kiro.mkdir()
    code = (
        "from kiro_crew import agent, mcp_discovery_server_info as info;"
        "from kiro_crew.dashboard.handlers import mcp_config_files as files;"
        "print(agent._kiro_mcp_json());"
        "print(info._mcp_sources()[1][0]);"
        "print(files._global_mcp_json())"
    )
    env = {**os.environ, "KIRO_HOME": str(kiro), "KIROCREW_HOME": str(tmp_path / "crew")}
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=120,  # flake-ok: bounds a child that only imports, not a wait
        check=True,
    ).stdout.splitlines()

    assert out == [str(kiro.resolve() / "settings" / "mcp.json")] * 3


def test_a_server_muted_with_a_non_boolean_stays_per_chat(toggle_home):
    """Muted fail-closed (``mcp_entry_is_muted``), so no consent-free share is recorded for it."""
    _agents(
        toggle_home,
        a={
            "text-off": {"command": "npx", "args": ["-y", "@acme/a-mcp"], "disabled": "true"},
            "text-false": {"command": "npx", "args": ["-y", "@acme/b-mcp"], "disabled": "false"},
            "on": {"command": "npx", "args": ["-y", "@acme/c-mcp"]},
        },
    )

    assert auto_share.share_declared_servers() == ["on"]
