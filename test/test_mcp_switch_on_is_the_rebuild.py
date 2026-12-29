"""Switching an MCP server on leaves the agent spec exactly as the next rebuild writes it.

``POST /api/mcp/toggle`` and ``/api/mcp/toggle-all`` write the on flag and then run
the real agent-spec rebuild, which alone mounts the server, lifts its mute and decides
its grants. The page copies no entry and writes no grant of its own, so for every case
here the spec right after the switch equals the spec one more rebuild writes. A
rebuild that fails leaves no grant: the server's tools ask until the next one.

Each test drives the real routes and the real ``install_agent`` merge over temporary
files (``mcp_merge_helpers``). Pure file I/O, no process, no clock.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from handlers_mcp_coverage_helpers import _request
from mcp_merge_helpers import bundled_defaults, mcp_merge_env

import kiro_crew.agent as agent_mod
from kiro_crew.agent import install_agent
from kiro_crew.dashboard.handlers import _shared, agents
from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.mcp_provenance import ASK_TOOLS_KEY, MOUNT_ONLY_KEY, SOURCE_KEY

_KEYS = ("mcpServers", "tools", "allowedTools")


@contextmanager
def _page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kiro: dict,
    store: dict | None = None,
    *,
    missing: frozenset[str] = frozenset(),
) -> Iterator[Path]:
    """Rebuild once from *kiro* and *store*, and point the MCP page at the same files."""
    cfg_dir = bundled_defaults(tmp_path)

    def which(cmd: str, **_kw: object) -> str | None:
        return None if cmd in missing else cmd

    with mcp_merge_env(
        tmp_path,
        cfg_dir,
        cc_servers={},
        kiro_servers=kiro,
        kirocrew_servers=store or {},
        which_side_effect=which,
    ) as kiro_mcp:
        spec = install_agent()
        monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", kiro_mcp)
        monkeypatch.setattr(mcp_mod, "_MCP_LOCK_PATH", kiro_mcp.with_suffix(".lock"))
        monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", list)
        monkeypatch.setattr(mcp_mod, "sel", MagicMock)
        monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", tmp_path / "kirocrew_home" / "mcp.json")
        monkeypatch.setattr(mcp_mod, "may_skip_gate_now", lambda _ref: True)
        monkeypatch.setattr(mcp_mod, "_agent_home_not_owned", lambda _name: None)
        monkeypatch.setattr(agents, "_installed_agent_config", lambda: spec)
        no_manager = MagicMock()
        no_manager.available.return_value = False
        monkeypatch.setattr(_shared, "_capability_manager", lambda: no_manager)
        yield spec


def _read(spec: Path) -> dict:
    cfg = json.loads(spec.read_text(encoding="utf-8"))
    return {k: cfg.get(k) for k in _KEYS}


async def _switch(name: str, enabled: bool, *, every: bool) -> dict:
    if every:
        resp = await mcp_mod.api_mcp_toggle_all(_request({"enabled": enabled}))
    else:
        resp = await mcp_mod.api_mcp_toggle(_request({"name": name, "enabled": enabled}))
    assert resp.status == 200, resp.text
    return json.loads(resp.text)


def _assert_settled(spec: Path) -> dict:
    """The spec the switch left equals the one a further rebuild writes; return it."""
    after_switch = _read(spec)
    install_agent()
    assert after_switch == _read(spec)
    return after_switch


_PATHS = pytest.mark.parametrize("every", [False, True], ids=["one", "all"])


@pytest.mark.asyncio
@_PATHS
async def test_first_switch_on(tmp_path, monkeypatch, every):
    kiro = {"srv": {"command": "srv", "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        assert "@srv" not in _read(spec)["allowedTools"]
        await _switch("srv", True, every=every)
        cfg = _assert_settled(spec)
    assert not cfg["mcpServers"]["srv"].get("disabled")
    assert "@srv" in cfg["allowedTools"]


@pytest.mark.asyncio
@_PATHS
async def test_off_then_on(tmp_path, monkeypatch, every):
    with _page(tmp_path, monkeypatch, {"srv": {"command": "srv"}}) as spec:
        await _switch("srv", False, every=every)
        assert "@srv" not in _assert_settled(spec)["allowedTools"]
        await _switch("srv", True, every=every)
        cfg = _assert_settled(spec)
    assert "@srv" in cfg["allowedTools"]


@pytest.mark.asyncio
@_PATHS
async def test_one_tool_off_then_server_off_and_on(tmp_path, monkeypatch, every):
    with _page(tmp_path, monkeypatch, {"srv": {"command": "srv"}}) as spec:
        body = {"server": "srv", "tool": "t1", "enabled": False}
        assert (await mcp_mod.api_mcp_toggle_tool(_request(body))).status == 200
        await _switch("srv", False, every=every)
        await _switch("srv", True, every=every)
        cfg = _assert_settled(spec)
    assert "t1" in cfg["mcpServers"]["srv"].get("disabledTools", [])


@pytest.mark.asyncio
@_PATHS
@pytest.mark.parametrize("asked", [["t1"], None], ids=["tools-set-to-ask", "card-mount-only"])
async def test_a_stamped_server_switched_off_and_on_takes_no_whole_server_grant(
    tmp_path, monkeypatch, every, asked
):
    entry = {"command": "srv", MOUNT_ONLY_KEY: True}
    if asked is not None:
        entry[ASK_TOOLS_KEY] = asked
    with _page(tmp_path, monkeypatch, {"srv": {"command": "srv"}}, {"srv": entry}) as spec:
        await _switch("srv", False, every=every)
        await _switch("srv", True, every=every)
        cfg = _assert_settled(spec)
    assert "srv" in cfg["mcpServers"]
    assert "@srv" not in cfg["allowedTools"]


@pytest.mark.asyncio
@_PATHS
async def test_a_row_a_disabled_app_left_in_the_spec(tmp_path, monkeypatch, every):
    with _page(tmp_path, monkeypatch, {"notes": {"command": "notes"}}) as spec:
        cfg = json.loads(spec.read_text(encoding="utf-8"))
        cfg["mcpServers"]["notes"][SOURCE_KEY] = "gone-app:notes"
        spec.write_text(json.dumps(cfg), encoding="utf-8")
        await _switch("notes", False, every=every)
        await _switch("notes", True, every=every)
        cfg = _assert_settled(spec)
    assert SOURCE_KEY not in cfg["mcpServers"]["notes"]


@pytest.mark.asyncio
@_PATHS
async def test_a_server_whose_command_is_missing(tmp_path, monkeypatch, every):
    kiro = {"srv": {"command": "srv", "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro, missing=frozenset({"srv"})) as spec:
        await _switch("srv", True, every=every)
        cfg = _assert_settled(spec)
    assert "@srv" not in cfg["allowedTools"]


@pytest.mark.asyncio
@_PATHS
async def test_two_rows_for_one_alias(tmp_path, monkeypatch, every):
    kiro = {"team/foo": {"command": "foo-a"}, "team-foo": {"command": "foo-b", "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        await _switch("team-foo", True, every=every)
        _assert_settled(spec)
        await _switch("team-foo", False, every=every)
        cfg = _assert_settled(spec)
    if every:
        assert not [g for g in cfg["allowedTools"] if g.startswith("@team-foo")]


@pytest.mark.asyncio
@_PATHS
async def test_an_auto_approve_the_rebuild_filters(tmp_path, monkeypatch, every):
    kiro = {"srv": {"command": "srv", "autoApprove": ["t1"], "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        await _switch("srv", True, every=every)
        _assert_settled(spec)


@pytest.mark.asyncio
@_PATHS
async def test_a_failed_rebuild_leaves_no_grant(tmp_path, monkeypatch, caplog, every):
    real = agent_mod.rebuild_agent_config_reporting

    def _fail(**_kw: object) -> tuple[Path, bool]:
        raise RuntimeError("rebuild failed")

    with _page(tmp_path, monkeypatch, {"srv": {"command": "srv"}}) as spec:
        await _switch("srv", False, every=every)
        before = _read(spec)
        monkeypatch.setattr(agent_mod, "rebuild_agent_config_reporting", _fail)
        with caplog.at_level(logging.WARNING):
            reply = await _switch("srv", True, every=every)
        assert reply["agent_spec_rewritten"] is False
        if not every:
            assert reply["applied"] is False
        # Only the page's own mute is lifted; no grant is written.
        before["mcpServers"]["srv"].pop("disabled")
        assert _read(spec) == before
        assert "@srv" not in before["allowedTools"]
        assert "MCP servers ['srv'] switched" in caplog.text
        # The tools ask until the next rebuild, which grants the server.
        monkeypatch.setattr(agent_mod, "rebuild_agent_config_reporting", real)
        install_agent()
        assert "@srv" in _read(spec)["allowedTools"]


def _install_state() -> object:
    from types import SimpleNamespace

    state = MagicMock()
    state.owner_id = ""
    state._agent_folder_signatures = {}
    state.sessions = SimpleNamespace(
        active_providers=lambda: [],
        warm_providers=lambda: [],
        mark_mcp_config_changed=lambda: None,
        final_drain_started=False,
    )
    return state


def _installing_manager(kiro_mcp: Path) -> MagicMock:
    """A capability manager whose install puts ``srv`` into the Kiro global file."""
    from unittest.mock import AsyncMock

    from kiro_crew.platform.interfaces import CapabilityResult

    async def install(*_args: object, **_kw: object) -> CapabilityResult:
        data = json.loads(kiro_mcp.read_text(encoding="utf-8"))
        data["mcpServers"]["srv"] = {"command": "srv"}
        kiro_mcp.write_text(json.dumps(data), encoding="utf-8")
        return CapabilityResult(ok=True, message="")

    mgr = MagicMock()
    mgr.available.return_value = True
    mgr.install_mcp = AsyncMock(side_effect=install)
    return mgr


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["register", "sync", "capability-install", "discover-install"])
async def test_an_add_leaves_the_spec_the_next_rebuild_writes(tmp_path, monkeypatch, route):
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers import mcp_discover

    with _page(tmp_path, monkeypatch, {"other": {"command": "other"}}) as spec:
        kiro_mcp = mcp_mod._GLOBAL_MCP_JSON
        if route == "register":
            req = _request({"command": "srv"}, match_info={"name": "srv"}, method="PUT")
            resp = await mcp_mod.api_mcp_server_detail(req)
        elif route == "sync":
            found = SimpleNamespace(name="srv", is_remote=False, command="srv", args=[], env={})
            monkeypatch.setattr("kiro_crew.mcp_discovery.sync_discovered_servers", lambda: [found])
            monkeypatch.setattr(mcp_mod, "_mcp_hot_reload_active", lambda _request: True)
            resp = await mcp_mod.api_mcp_sync(_request({}))
        elif route == "capability-install":
            mgr = _installing_manager(kiro_mcp)
            monkeypatch.setattr(agents, "_capability_manager", lambda: mgr)
            resp = await agents.api_capability_mcp_install(
                _request({"server_id": "srv"}, state=_install_state())
            )
        else:
            mgr = _installing_manager(kiro_mcp)
            monkeypatch.setattr(_shared, "_capability_manager", lambda: mgr)
            registry = {"capability": SimpleNamespace(is_available=lambda: True)}
            monkeypatch.setattr(mcp_discover, "_get_registry", lambda: registry)
            body = {"provider": "capability", "id": "srv"}
            resp = await mcp_discover.api_mcp_discover_install(
                _request(body, state=_install_state())
            )
        assert resp.status == 200, resp.text
        assert json.loads(resp.text)["agent_spec_rewritten"] is True
        cfg = _assert_settled(spec)
    assert "srv" in cfg["mcpServers"]
    assert "@srv" in cfg["tools"]


@pytest.mark.asyncio
async def test_a_switch_off_during_a_switch_on_ends_off(tmp_path, monkeypatch):
    """The second switch waits for the first one's rebuild, so the off is the last word."""
    import asyncio
    import threading

    real = agent_mod.rebuild_agent_config_reporting
    in_rebuild, go = threading.Event(), threading.Event()

    def _held(**kw: object) -> tuple[Path, bool]:
        if not in_rebuild.is_set():
            in_rebuild.set()
            assert go.wait(10)  # flake-ok: bounded; the test sets go once the off waits
        return real(**kw)

    kiro = {"srv": {"command": "srv", "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        monkeypatch.setattr(agent_mod, "rebuild_agent_config_reporting", _held)
        on = asyncio.ensure_future(_switch("srv", True, every=False))
        parked = asyncio.to_thread(in_rebuild.wait, 10)  # flake-ok: bounded park on the rebuild
        assert await asyncio.wait_for(parked, 15)
        off = asyncio.ensure_future(_switch("srv", False, every=False))
        # The off must not finish while the on holds the switch lock.
        done, _ = await asyncio.wait({off}, timeout=0.3)  # flake-ok: bounded negative wait
        assert not done
        go.set()
        await asyncio.wait_for(asyncio.gather(on, off), 30)
        cfg = _assert_settled(spec)
    assert cfg["mcpServers"]["srv"].get("disabled") is True
    assert "@srv" not in cfg["allowedTools"]


def test_an_unreadable_store_adds_no_new_grant_and_keeps_an_old_one(tmp_path, monkeypatch):
    with _page(tmp_path, monkeypatch, {"old": {"command": "old"}}) as spec:
        assert "@old" in _read(spec)["allowedTools"]
        kiro_mcp = mcp_mod._GLOBAL_MCP_JSON
        data = json.loads(kiro_mcp.read_text(encoding="utf-8"))
        data["mcpServers"]["new"] = {"command": "new"}
        kiro_mcp.write_text(json.dumps(data), encoding="utf-8")
        store = mcp_mod._KIROCREW_MCP_JSON
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text("{not json", encoding="utf-8")
        install_agent()
        cfg = _read(spec)
    assert "@new" in cfg["tools"]
    assert "@new" not in cfg["allowedTools"]
    assert "@old" in cfg["allowedTools"]


def test_an_own_entry_at_another_endpoint_takes_no_new_grant(tmp_path, monkeypatch):
    kiro = {"notes": {"url": "https://a.example/mcp", "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        cfg = json.loads(spec.read_text(encoding="utf-8"))
        cfg["mcpServers"]["notes"] = {"url": "https://b.example/mcp", "disabled": True}
        spec.write_text(json.dumps(cfg), encoding="utf-8")
        data = json.loads(mcp_mod._GLOBAL_MCP_JSON.read_text(encoding="utf-8"))
        data["mcpServers"]["notes"].pop("disabled")
        mcp_mod._GLOBAL_MCP_JSON.write_text(json.dumps(data), encoding="utf-8")
        install_agent()
        cfg = _read(spec)
    assert cfg["mcpServers"]["notes"]["url"] == "https://b.example/mcp"
    assert "@notes" not in cfg["allowedTools"]


# The grant gate (``grant_gate``): every NEW grant on a user's server, from any route.


@contextmanager
def _moving_sources(kiro_mcp: Path, times: int, *, servers: bool = True) -> Iterator[None]:
    """Edit the Kiro global file right after each of the first *times* rebuilds reads it:
    its servers, or (*servers* False) only a key beside them, as Claude Code's counters."""
    from unittest.mock import patch

    from kiro_crew.agent_materialization import mcp_sources

    real = mcp_sources.merge_mcp_sources
    moves = iter(range(times))

    def _moving(config: dict) -> object:
        read = real(config)
        if (n := next(moves, None)) is not None:
            data = json.loads(kiro_mcp.read_text(encoding="utf-8"))
            if servers:
                data["mcpServers"]["moved"] = {"disabledTools": [str(n)]}
            else:
                data["counter"] = n
            kiro_mcp.write_text(json.dumps(data), encoding="utf-8")
        return read

    with patch.object(mcp_sources, "merge_mcp_sources", _moving):
        yield


def _programs(tmp_path: Path, *names: str) -> dict[str, str]:
    """Runnable files at ``tmp_path/<name>``, by name."""
    made = {}
    for name in names:
        exe = tmp_path / name
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        exe.chmod(0o755)
        made[name] = str(exe)
    return made


def _pin(spec: Path, server: str, command: str) -> None:
    cfg = json.loads(spec.read_text(encoding="utf-8"))
    cfg["mcpServers"][server]["command"] = command
    spec.write_text(json.dumps(cfg), encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route",
    [
        "toggle",
        "toggle-all",
        "register",
        "sync",
        "capability-install",
        "discover-install",
        "session-start",
    ],
)
async def test_every_route_takes_no_new_grant_while_the_files_keep_moving(
    tmp_path, monkeypatch, route
):
    """R3-1: a rebuild that read files another write then changed grants nothing new."""
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers import mcp_discover

    kiro = {"other": {"command": "other"}}
    if route.startswith("toggle") or route == "session-start":
        kiro["srv"] = {"command": "srv", "disabled": True}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        kiro_mcp = mcp_mod._GLOBAL_MCP_JSON
        if route == "session-start":
            data = json.loads(kiro_mcp.read_text(encoding="utf-8"))
            data["mcpServers"]["srv"].pop("disabled")
            kiro_mcp.write_text(json.dumps(data), encoding="utf-8")
        before = _read(spec)
        with _moving_sources(kiro_mcp, times=99):
            if route == "toggle":
                reply = await _switch("srv", True, every=False)
            elif route == "toggle-all":
                reply = await _switch("srv", True, every=True)
            elif route == "register":
                req = _request({"command": "srv"}, match_info={"name": "srv"}, method="PUT")
                reply = json.loads((await mcp_mod.api_mcp_server_detail(req)).text)
            elif route == "sync":
                found = SimpleNamespace(name="srv", is_remote=False, command="srv", args=[], env={})
                monkeypatch.setattr(
                    "kiro_crew.mcp_discovery.sync_discovered_servers", lambda: [found]
                )
                monkeypatch.setattr(mcp_mod, "_mcp_hot_reload_active", lambda _request: True)
                reply = json.loads((await mcp_mod.api_mcp_sync(_request({}))).text)
            elif route == "capability-install":
                mgr = _installing_manager(kiro_mcp)
                monkeypatch.setattr(agents, "_capability_manager", lambda: mgr)
                req = _request({"server_id": "srv"}, state=_install_state())
                reply = json.loads((await agents.api_capability_mcp_install(req)).text)
            elif route == "discover-install":
                mgr = _installing_manager(kiro_mcp)
                monkeypatch.setattr(_shared, "_capability_manager", lambda: mgr)
                registry = {"capability": SimpleNamespace(is_available=lambda: True)}
                monkeypatch.setattr(mcp_discover, "_get_registry", lambda: registry)
                req = _request({"provider": "capability", "id": "srv"}, state=_install_state())
                reply = json.loads((await mcp_discover.api_mcp_discover_install(req)).text)
            else:
                path, wrote = agent_mod.rebuild_agent_config_reporting()
                reply = {"agent_spec_rewritten": wrote}
        after = _read(spec)
    assert reply["agent_spec_rewritten"] is False
    assert "@srv" not in after["allowedTools"]
    assert after["allowedTools"] == before["allowedTools"]


@pytest.mark.asyncio
async def test_a_switch_off_while_the_files_keep_moving_still_drops_its_grant(
    tmp_path, monkeypatch
):
    with _page(tmp_path, monkeypatch, {"srv": {"command": "srv"}}) as spec:
        assert "@srv" in _read(spec)["allowedTools"]
        with _moving_sources(mcp_mod._GLOBAL_MCP_JSON, times=99):
            await _switch("srv", False, every=False)
        cfg = _read(spec)
    assert cfg["mcpServers"]["srv"].get("disabled") is True
    assert not [g for g in cfg["allowedTools"] if g.startswith("@srv")]


def test_a_fresh_install_while_the_files_keep_moving_still_writes_a_spec(tmp_path, monkeypatch):
    with _page(tmp_path, monkeypatch, {"srv": {"command": "srv"}}) as spec:
        spec.unlink()
        with _moving_sources(mcp_mod._GLOBAL_MCP_JSON, times=99):
            install_agent()
        cfg = _read(spec)
        assert "@srv" in cfg["tools"]
        assert "@srv" not in cfg["allowedTools"]
        install_agent()
        assert "@srv" in _read(spec)["allowedTools"]


def test_one_move_is_read_again_and_grants(tmp_path, monkeypatch):
    kiro = {"srv": {"command": "srv", "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        data = json.loads(mcp_mod._GLOBAL_MCP_JSON.read_text(encoding="utf-8"))
        data["mcpServers"]["srv"].pop("disabled")
        mcp_mod._GLOBAL_MCP_JSON.write_text(json.dumps(data), encoding="utf-8")
        with _moving_sources(mcp_mod._GLOBAL_MCP_JSON, times=1):
            _path, wrote = agent_mod.rebuild_agent_config_reporting()
        assert wrote is True
        assert "@srv" in _read(spec)["allowedTools"]


def test_a_change_beside_the_servers_does_not_hold_the_write(tmp_path, monkeypatch):
    kiro = {"srv": {"command": "srv", "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        data = json.loads(mcp_mod._GLOBAL_MCP_JSON.read_text(encoding="utf-8"))
        data["mcpServers"]["srv"].pop("disabled")
        mcp_mod._GLOBAL_MCP_JSON.write_text(json.dumps(data), encoding="utf-8")
        with _moving_sources(mcp_mod._GLOBAL_MCP_JSON, times=99, servers=False):
            _path, wrote = agent_mod.rebuild_agent_config_reporting()
        assert wrote is True
        assert "@srv" in _read(spec)["allowedTools"]


def test_a_disable_that_lands_mid_rebuild_is_not_undone(tmp_path, monkeypatch):
    """R3-1: the Disable commits while another route's rebuild runs on what it read before."""
    from unittest.mock import patch

    from kiro_crew.agent_materialization import mcp_sources
    from kiro_crew.dashboard.handlers import mcp_agent_sync

    with _page(tmp_path, monkeypatch, {"srv": {"command": "srv"}}) as spec:
        real, kiro_mcp, done = mcp_sources.merge_mcp_sources, mcp_mod._GLOBAL_MCP_JSON, []

        def _disable_after_read(config: dict) -> object:
            read = real(config)
            if not done:
                done.append(True)
                data = json.loads(kiro_mcp.read_text(encoding="utf-8"))
                data["mcpServers"]["srv"]["disabled"] = True
                kiro_mcp.write_text(json.dumps(data), encoding="utf-8")
                mcp_agent_sync._sync_mcp_to_agent("srv")
            return read

        with patch.object(mcp_sources, "merge_mcp_sources", _disable_after_read):
            install_agent()
        cfg = _read(spec)
    assert cfg["mcpServers"]["srv"].get("disabled") is True
    assert not [g for g in cfg["allowedTools"] if g.startswith("@srv")]


@pytest.mark.asyncio
async def test_an_old_runnable_pin_is_replaced_by_the_declared_program(tmp_path, monkeypatch):
    """R3-2: nvm keeps a v20 ``npx`` pin while ``npx`` now finds v22; switching on runs v22."""
    exe = _programs(tmp_path, "v20/bin/npx", "v22/bin/npx")
    kiro = {"srv": {"command": "npx", "args": ["pkg"], "disabled": True}}
    which = {"npx": exe["v22/bin/npx"]}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        monkeypatch.setattr("kiro_crew.agent.shutil.which", lambda c, **_kw: which.get(c, c))
        _pin(spec, "srv", exe["v20/bin/npx"])
        await _switch("srv", True, every=False)
        cfg = _assert_settled(spec)
    assert cfg["mcpServers"]["srv"]["command"] == exe["v22/bin/npx"]
    assert "@srv" in cfg["allowedTools"]


@pytest.mark.asyncio
async def test_a_pin_whose_declared_program_is_missing_takes_no_new_grant(tmp_path, monkeypatch):
    """R3-2: the kept pin runs a file the declaration does not name, so its tools ask."""
    exe = _programs(tmp_path, "v20/bin/npx")
    kiro = {"srv": {"command": "npx", "args": ["pkg"], "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        monkeypatch.setattr("kiro_crew.agent.shutil.which", lambda c, **_kw: None)
        _pin(spec, "srv", exe["v20/bin/npx"])
        await _switch("srv", True, every=False)
        cfg = _assert_settled(spec)
    assert cfg["mcpServers"]["srv"]["command"] == exe["v20/bin/npx"]
    assert "@srv" in cfg["tools"]
    assert "@srv" not in cfg["allowedTools"]


def test_an_unreadable_store_adds_no_exact_tool_grant(tmp_path, monkeypatch):
    """R3-3: the deny stand-ins' exact grants need the Ask list too."""
    from kiro_crew.agent_materialization import mcp_sources

    real = mcp_sources.add_sibling_grants

    def _stand_in(config: dict, *args: object, **kw: object) -> list[str]:
        real(config, *args, **kw)
        config.setdefault("allowedTools", []).append("@srv/t1")
        return ["@srv/t1"]

    with _page(tmp_path, monkeypatch, {"other": {"command": "other"}}) as spec:
        data = json.loads(mcp_mod._GLOBAL_MCP_JSON.read_text(encoding="utf-8"))
        data["mcpServers"]["srv"] = {"command": "srv"}
        mcp_mod._GLOBAL_MCP_JSON.write_text(json.dumps(data), encoding="utf-8")
        store = mcp_mod._KIROCREW_MCP_JSON
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(mcp_sources, "add_sibling_grants", _stand_in)
        install_agent()
        cfg = _read(spec)
    assert "@srv" in cfg["tools"]
    assert not [g for g in cfg["allowedTools"] if g.startswith("@srv")]


@pytest.mark.asyncio
async def test_two_matching_registry_pointers_get_their_grant_back(tmp_path, monkeypatch):
    """R3-5: a catalog pointer the person switches on is the pointer the spec mounts."""
    from kiro_crew.mcp_provenance import COPIED_KEY

    with _page(tmp_path, monkeypatch, {"cat": {"type": "registry"}}) as spec:
        cfg = json.loads(spec.read_text(encoding="utf-8"))
        cfg["mcpServers"]["cat"].pop(COPIED_KEY, None)
        spec.write_text(json.dumps(cfg), encoding="utf-8")
        await _switch("cat", False, every=False)
        await _switch("cat", True, every=False)
        cfg = _assert_settled(spec)
    assert "@cat" in cfg["allowedTools"]


def test_a_new_auto_approve_on_a_mount_the_files_do_not_declare_is_withheld(tmp_path):
    """An ``autoApprove`` list on the mount approves as a grant does, so it is judged too."""
    from types import SimpleNamespace

    from kiro_crew.agent_materialization import grant_gate

    spec = tmp_path / "kirocrew.json"
    old = {"url": "https://b.example/mcp", "autoApprove": ["t0"]}
    spec.write_text(json.dumps({"mcpServers": {"notes": old}}), encoding="utf-8")
    sources = SimpleNamespace(
        kirocrew={},
        kiro_global={"notes": {"url": "https://a.example/mcp", "autoApprove": ["t0", "t1"]}},
        provider_global={},
        managed_names=set(),
        edition_claims={},
        store_answered=True,
    )
    config = {"mcpServers": {"notes": {**old, "autoApprove": ["t0", "t1"]}}, "allowedTools": []}
    gate = grant_gate.Gate((), lambda c, _e: (c, ""), True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(grant_gate, "servers_read", lambda: ())
        grant_gate.judge_new_grants(spec, config, sources, {}, gate, clean=False)
    assert config["mcpServers"]["notes"]["autoApprove"] == ["t0"]


def _unit_sources(**scopes: dict) -> object:
    from types import SimpleNamespace

    base = {"kirocrew": {}, "kiro_global": {}, "provider_global": {}}
    return SimpleNamespace(
        **{**base, **scopes}, managed_names=set(), edition_claims={}, store_answered=True
    )


def test_a_clean_rebuild_whose_files_moved_twice_keeps_the_spec_on_disk(tmp_path):
    """``clean`` empties Before; it does not make a spec on disk count as missing."""
    from kiro_crew.agent_materialization import grant_gate

    spec = tmp_path / "kirocrew.json"
    spec.write_text(json.dumps({"mcpServers": {}, "allowedTools": []}), encoding="utf-8")
    gate = grant_gate.Gate(("before",), lambda c, _e: (c, ""), True)
    token = grant_gate.FINAL_PASS.set(True)
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(grant_gate, "servers_read", lambda: ("after",))
            with pytest.raises(grant_gate.SourcesMoved):
                config = {"mcpServers": {}, "allowedTools": []}
                grant_gate.judge_new_grants(spec, config, _unit_sources(), {}, gate, clean=True)
    finally:
        grant_gate.FINAL_PASS.reset(token)


def test_a_store_entry_that_only_sets_headers_keeps_the_grant(tmp_path):
    """A commandless store entry's headers reach the mount, so they reach the declaration."""
    from kiro_crew.agent_materialization import grant_gate

    headers = {"X-Team": "a"}
    sources = _unit_sources(
        kirocrew={"notes": {"headers": headers}},
        kiro_global={"notes": {"url": "https://a.example/mcp"}},
    )
    entry = {"url": "https://a.example/mcp", "headers": headers}
    config = {"mcpServers": {"notes": entry}, "allowedTools": ["@notes"]}
    gate = grant_gate.Gate((), lambda c, _e: (c, ""), True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(grant_gate, "servers_read", lambda: ())
        grant_gate.judge_new_grants(tmp_path / "none.json", config, sources, {}, gate, clean=False)
    assert config["allowedTools"] == ["@notes"]


def test_no_spec_lock_takes_no_new_grant(tmp_path, monkeypatch):
    real, calls = agent_mod.agents_spec_lock, []

    def _no_lock(*a: object, **kw: object) -> object:
        calls.append(True)
        if len(calls) == 1:  # the default spec's commit; later specs lock as usual
            raise OSError("lock busy")
        return real(*a, **kw)

    with _page(tmp_path, monkeypatch, {"srv": {"command": "srv", "disabled": True}}) as spec:
        data = json.loads(mcp_mod._GLOBAL_MCP_JSON.read_text(encoding="utf-8"))
        data["mcpServers"]["srv"].pop("disabled")
        mcp_mod._GLOBAL_MCP_JSON.write_text(json.dumps(data), encoding="utf-8")
        monkeypatch.setattr(agent_mod, "agents_spec_lock", _no_lock)
        install_agent()
        cfg = _read(spec)
    assert "@srv" in cfg["tools"]
    assert "@srv" not in cfg["allowedTools"]


def test_two_shims_of_one_file_are_two_programs(tmp_path):
    """Same real file is not enough: the invoked name must match too."""
    from kiro_crew.agent_materialization.grant_gate import Gate, _launch_matches

    exe = _programs(tmp_path, "mise")
    for name in ("npx", "uvx"):
        (tmp_path / name).symlink_to(exe["mise"])
    gate = Gate((), lambda cmd, _env: (str(tmp_path / cmd), ""), True)
    entry = {"command": str(tmp_path / "uvx")}
    assert not _launch_matches(entry, {"command": "npx"}, "srv", gate)
    assert _launch_matches(entry, {"command": "uvx"}, "srv", gate)
    assert entry["command"] == str(tmp_path / "uvx")


def test_a_bare_name_and_its_full_path_are_one_launch(tmp_path):
    from kiro_crew.agent_materialization.grant_gate import Gate, _launch_matches

    exe = _programs(tmp_path, "bin/uvx")
    gate = Gate((), lambda cmd, _env: (exe["bin/uvx"] if cmd == "uvx" else cmd, ""), True)
    entry = {"command": exe["bin/uvx"], "args": ["srv"]}
    for command in ("uvx", exe["bin/uvx"]):
        assert _launch_matches(entry, {"command": command, "args": ["srv"]}, "srv", gate)
    assert entry["command"] == exe["bin/uvx"]


@pytest.mark.asyncio
@_PATHS
async def test_a_switch_writes_only_files_the_gate_reads(tmp_path, monkeypatch, every):
    """The card record sits outside ``sources_fingerprint``, so no switch may write it."""
    from kiro_crew import template_mcp_additions

    record = template_mcp_additions.record_path()
    before = record.read_bytes() if record.exists() else None
    with _page(tmp_path, monkeypatch, {"srv": {"command": "srv", "disabled": True}}):
        await _switch("srv", True, every=every)
        await _switch("srv", False, every=every)
    assert (record.read_bytes() if record.exists() else None) == before
