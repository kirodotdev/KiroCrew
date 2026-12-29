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
            assert go.wait(10)
        return real(**kw)

    kiro = {"srv": {"command": "srv", "disabled": True}}
    with _page(tmp_path, monkeypatch, kiro) as spec:
        monkeypatch.setattr(agent_mod, "rebuild_agent_config_reporting", _held)
        on = asyncio.ensure_future(_switch("srv", True, every=False))
        assert await asyncio.wait_for(asyncio.to_thread(in_rebuild.wait, 10), 15)
        off = asyncio.ensure_future(_switch("srv", False, every=False))
        # flake-ok: a bounded negative wait; the off must not finish while the on holds
        done, _ = await asyncio.wait({off}, timeout=0.3)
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
