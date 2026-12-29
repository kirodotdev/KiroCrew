"""A tool toggle on a raw-key MCP server's row reaches the one server mounted for it.

A server stored as ``npm:@playwright/mcp`` is mounted, and listed, as
``playwright-mcp``. Each case drives ``POST /api/mcp/apply`` the way the MCP tab
sends it, through the real non-clean rebuild, then reads the store, the rendered
``kirocrew.json`` and ``GET /api/mcp``. The edited raw entry must reach the one
``playwright-mcp`` mount rather than mount again as ``playwright-mcp-2``, and with a
Kiro global that declares ``playwright-mcp`` itself the toggle must reach that
declared mount rather than the raw key's ``playwright-mcp-2``. The last three cases
drive ``POST /api/mcp/toggle-tool``, which a change card or a direct call sends: the
alias edits the raw Kiro global entry, an alias of two raw keys is refused, and a
name the store holds itself keeps its list under that name. The cases after
them drive ``POST /api/mcp/toggle``: a name the store declares is switched there,
a provider declaration beside a raw Kiro global key is refused, a modifier-only
store entry leaves the switch to the raw key, an enable copies no raw sibling
into the store server's mount, an enable lifts a raw key's mute beside the
store's, an alias of two raw keys one of them muted is refused, and a switch-off of
a store server mutes a raw key that launches the same server too.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from body_stream_helpers import attach_body
from dashboard_owner_helpers import owner_claims
from mcp_merge_helpers import bundled_defaults

from kiro_crew import agent as agent_mod
from kiro_crew.agent_materialization import mcp_aliases
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION
from kiro_crew.mcp_discovery import SCOPE_KIRO_GLOBAL, SCOPE_KIROCREW

RAW = "npm:@playwright/mcp"
ALIAS = "playwright-mcp"
TOOL = "browser_install"


class _NoLock:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> None:
        return None


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """An isolated store, Kiro global and agents dir that the rebuild, the apply
    writers and the listing all read."""
    config_dir = bundled_defaults(tmp_path)
    store = mcp_mod._kirocrew_mcp_json()
    assert store == Path(agent_mod._user_dir()) / "mcp.json"
    kiro_global = tmp_path / "kiro-global-mcp.json"
    mc_config = tmp_path / "config.json"
    mc_config.write_text(json.dumps({"agent": {"kiro_hooks_autoimport": False}}), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    commands = {}
    for label in ("raw", "global"):
        command = bin_dir / f"{label}-server"
        command.write_text("#!/bin/sh\n", encoding="utf-8")
        command.chmod(0o755)
        commands[label] = str(command)

    monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )
    monkeypatch.setattr(agent_mod, "_BUNDLED_CFG_DIR", config_dir)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", kiro_global)
    monkeypatch.setattr(agent_mod, "_MANAGED_MCP_SERVERS", {})
    monkeypatch.setattr(agent_mod, "_prompt_path", lambda: config_dir / "prompt.md")
    monkeypatch.setattr(agent_mod, "_shipped_defaults", lambda: config_dir / "defaults.json")
    monkeypatch.setattr(agent_mod, "_project_dir", lambda: None)
    monkeypatch.setattr(agent_mod, "_aim_skill_paths", list)
    monkeypatch.setattr(agent_mod, "_mc_config_path", lambda: mc_config)
    monkeypatch.setattr(agent_mod, "_extra_mcp_scope_globals", list)
    monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", kiro_global)
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", list)
    monkeypatch.setattr(mcp_mod, "_get_mcp_lock", _NoLock)
    monkeypatch.setattr(mcp_mod, "sel", MagicMock)
    monkeypatch.setattr(
        "kiro_crew.mcp_discovery._MCP_SOURCES",
        ((store, SCOPE_KIROCREW), (kiro_global, SCOPE_KIRO_GLOBAL)),
    )
    monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (store, kiro_global))
    # The listing would arm a background re-probe that spawns every server.
    monkeypatch.setattr(mcp_mod, "_mcp_probe_in_progress", True)
    monkeypatch.setattr(mcp_mod, "_bg_mcp_probe", AsyncMock(return_value=None))
    monkeypatch.setattr(mcp_mod, "_mcp_probe_cache", [])
    return SimpleNamespace(store=store, kiro_global=kiro_global, commands=commands)


def _write(path: Path, servers: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def _owner_request(body: dict) -> MagicMock:
    state = MagicMock()
    state._background_tasks = set()
    state.owner_id = ""
    request = MagicMock(spec=web.Request)
    request.app = {"state": state}
    attach_body(request, body)
    return owner_claims(request)


def _list_request() -> dict:
    class _Req(dict):
        def __init__(self) -> None:
            super().__init__(user="local-app", app="")
            self.app = {
                "state": SimpleNamespace(
                    _background_tasks=set(),
                    sessions=SimpleNamespace(final_drain_started=False),
                )
            }

    return _Req()


def _mounted() -> dict:
    spec = json.loads((kiro_agents_dir() / "kirocrew.json").read_text(encoding="utf-8"))
    return {k: v for k, v in spec["mcpServers"].items() if mcp_aliases._is_alias_family(k, ALIAS)}


async def _toggle(*, enabled: bool, kiro_global: bool) -> dict:
    change = {
        "name": ALIAS,
        "kirocrew": True,
        "kiroGlobal": kiro_global,
        "toolOverrides": {TOOL: enabled},
    }
    response = await mcp_mod.api_mcp_apply(_owner_request({"changes": [change]}))
    assert response.status == 200
    body = json.loads(response.body)
    assert body["rebuild"]["ok"] is True
    return body


async def _listed_rows() -> list[str]:
    response = await mcp_mod.api_mcp_servers(_list_request())
    assert response.status == 200
    return [row["name"] for row in json.loads(response.body) if ALIAS in row["name"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False], ids=["re-enable", "disable"])
async def test_a_raw_key_tool_toggle_mounts_the_server_once(
    home: SimpleNamespace, enabled: bool
) -> None:
    """Layout A (re-enable a tool the raw entry holds off) and its disable twin."""
    raw = {"command": home.commands["raw"]}
    before = dict(raw, disabledTools=[TOOL]) if enabled else raw
    after = raw if enabled else dict(raw, disabledTools=[TOOL])
    _write(home.store, {RAW: before})
    agent_mod.rebuild_agent_config(refresh_forks=False)
    assert set(_mounted()) == {ALIAS}

    body = await _toggle(enabled=enabled, kiro_global=False)

    assert body["results"][0]["actions"]["tools"] == [TOOL]
    assert json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"] == {RAW: after}
    mounted = _mounted()
    assert set(mounted) == {ALIAS}
    assert mounted[ALIAS].get("disabledTools", []) == after.get("disabledTools", [])
    assert await _listed_rows() == [ALIAS]


@pytest.mark.asyncio
async def test_a_tool_toggle_reaches_an_alias_the_kiro_global_declares(
    home: SimpleNamespace,
) -> None:
    """The Kiro global declares ``playwright-mcp`` with its own program, so the raw
    store key mounts beside it as ``playwright-mcp-2``. Switching a tool off from the
    ``playwright-mcp`` row switches it off on that mount and leaves the raw entry,
    which is the other server, as it was."""
    raw = {"command": home.commands["raw"]}
    _write(home.kiro_global, {ALIAS: {"command": home.commands["global"]}})
    _write(home.store, {RAW: raw})
    agent_mod.rebuild_agent_config(refresh_forks=False)
    assert set(_mounted()) == {ALIAS, f"{ALIAS}-2"}

    await _toggle(enabled=False, kiro_global=True)

    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored[RAW] == raw
    assert stored[ALIAS]["disabledTools"] == [TOOL]
    mounted = _mounted()
    assert set(mounted) == {ALIAS, f"{ALIAS}-2"}
    assert mounted[ALIAS]["command"] == home.commands["global"]
    assert mounted[ALIAS]["disabledTools"] == [TOOL]
    assert mounted[f"{ALIAS}-2"]["command"] == home.commands["raw"]
    assert "disabledTools" not in mounted[f"{ALIAS}-2"]


@pytest.mark.asyncio
async def test_a_toggle_seeds_a_newly_declared_alias_from_its_declaration(
    home: SimpleNamespace,
) -> None:
    """The Kiro global starts declaring ``playwright-mcp`` after the raw key was
    rendered under that name, and a tool is switched off before any rebuild. The
    alias-keyed store entry takes the Kiro global's program, not the raw key's
    program the rendered spec still holds under the alias."""
    raw = {"command": home.commands["raw"]}
    _write(home.store, {RAW: raw})
    agent_mod.rebuild_agent_config(refresh_forks=False)
    assert set(_mounted()) == {ALIAS}
    _write(home.kiro_global, {ALIAS: {"command": home.commands["global"]}})

    await _toggle(enabled=False, kiro_global=True)

    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored[RAW] == raw
    assert stored[ALIAS] == {"command": home.commands["global"], "disabledTools": [TOOL]}
    mounted = _mounted()
    assert set(mounted) == {ALIAS, f"{ALIAS}-2"}
    assert mounted[ALIAS]["command"] == home.commands["global"]
    assert mounted[ALIAS]["disabledTools"] == [TOOL]
    assert mounted[f"{ALIAS}-2"]["command"] == home.commands["raw"]
    assert "disabledTools" not in mounted[f"{ALIAS}-2"]


@pytest.mark.parametrize("scope", ["store", "kiro-global"])
def test_a_list_added_to_a_raw_key_by_hand_updates_its_one_mount(
    home: SimpleNamespace, scope: str
) -> None:
    """The raw entry gains ``disabledTools`` by hand after its first rebuild, in the
    store or in the Kiro global, and the next non-clean rebuild carries it."""
    path = home.store if scope == "store" else home.kiro_global
    raw = {"command": home.commands["raw"]}
    _write(path, {RAW: raw})
    agent_mod.rebuild_agent_config(refresh_forks=False)
    assert set(_mounted()) == {ALIAS}

    _write(path, {RAW: dict(raw, disabledTools=[TOOL])})
    agent_mod.rebuild_agent_config(refresh_forks=False)

    mounted = _mounted()
    assert set(mounted) == {ALIAS}
    assert mounted[ALIAS]["disabledTools"] == [TOOL]


def test_a_kiro_global_guard_survives_a_store_entry_that_omits_the_list(
    home: SimpleNamespace,
) -> None:
    """The alias takes the MERGED raw entry's list, so a guard the Kiro global sets on
    the raw key is kept when the store's copy of that key has no list."""
    raw = {"command": home.commands["raw"]}
    _write(home.kiro_global, {RAW: dict(raw, disabledTools=[TOOL])})
    _write(home.store, {RAW: raw})
    agent_mod.rebuild_agent_config(refresh_forks=False)
    agent_mod.rebuild_agent_config(refresh_forks=False)

    mounted = _mounted()
    assert set(mounted) == {ALIAS}
    assert mounted[ALIAS]["disabledTools"] == [TOOL]


def test_an_alias_the_kiro_global_declares_keeps_its_own_list(home: SimpleNamespace) -> None:
    """A ``playwright-mcp`` entry a source declares is not the raw key's rendering, so
    the raw key's list is not projected onto it even when the programs match."""
    raw = {"command": home.commands["raw"]}
    _write(home.kiro_global, {ALIAS: dict(raw, disabledTools=[TOOL])})
    _write(home.store, {RAW: raw})
    agent_mod.rebuild_agent_config(refresh_forks=False)
    agent_mod.rebuild_agent_config(refresh_forks=False)

    mounted = _mounted()
    assert mounted[ALIAS]["disabledTools"] == [TOOL]
    assert "disabledTools" not in mounted[f"{ALIAS}-2"]


def test_a_spec_already_holding_both_mounts_folds_back_to_one(
    home: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A spec a rebuild without the reconcile and the alias adoption left with
    ``playwright-mcp`` (stale list) beside ``playwright-mcp-2`` heals on the next
    rebuild: one mount, the source's list, and no ref left naming the second mount."""
    raw = {"command": home.commands["raw"]}
    _write(home.store, {RAW: dict(raw, disabledTools=[TOOL])})
    agent_mod.rebuild_agent_config(refresh_forks=False)
    _write(home.store, {RAW: raw})
    with monkeypatch.context() as patched:
        patched.setattr(
            "kiro_crew.agent_materialization.mcp_sources.reconcile_raw_key_tool_overrides",
            lambda config, sources: None,
        )
        patched.setattr(
            "kiro_crew.agent_materialization.mcp_sources._adopt_stale_alias_rendering",
            lambda *args, **kwargs: None,
        )
        agent_mod.rebuild_agent_config(refresh_forks=False)
    assert set(_mounted()) == {ALIAS, f"{ALIAS}-2"}

    agent_mod.rebuild_agent_config(refresh_forks=False)

    spec = json.loads((kiro_agents_dir() / "kirocrew.json").read_text(encoding="utf-8"))
    assert set(_mounted()) == {ALIAS}
    assert "disabledTools" not in spec["mcpServers"][ALIAS]
    refs = [*spec.get("tools", []), *spec.get("allowedTools", [])]
    assert not [ref for ref in refs if isinstance(ref, str) and f"{ALIAS}-2" in ref]


async def _toggle_tool(server: str) -> web.Response:
    body = {"server": server, "tool": TOOL, "enabled": False}
    return await mcp_mod.api_mcp_toggle_tool(_owner_request(body))


@pytest.mark.asyncio
async def test_toggle_tool_by_alias_edits_the_raw_key_entry_without_a_stub(
    home: SimpleNamespace,
) -> None:
    raw = {"command": home.commands["raw"]}
    _write(home.kiro_global, {RAW: raw})

    response = await _toggle_tool(ALIAS)

    assert response.status == 200
    servers = json.loads(home.kiro_global.read_text(encoding="utf-8"))["mcpServers"]
    assert servers == {RAW: dict(raw, disabledTools=[TOOL])}


@pytest.mark.asyncio
async def test_toggle_tool_by_an_alias_of_two_raw_keys_is_409_and_writes_nothing(
    home: SimpleNamespace,
) -> None:
    _write(home.kiro_global, {"team/foo": {"command": "a"}, "other:team/foo": {"command": "b"}})
    before = home.kiro_global.read_bytes()

    response = await _toggle_tool("team-foo")

    assert response.status == 409
    assert json.loads(response.body)["code"] == "mcp_server_name_ambiguous"
    assert home.kiro_global.read_bytes() == before


@pytest.mark.asyncio
async def test_toggle_tool_keeps_the_list_under_a_name_the_store_holds(
    home: SimpleNamespace,
) -> None:
    """The store holds ``playwright-mcp`` itself, so the raw Kiro global key mounts
    beside it as ``playwright-mcp-2``: the row's list stays under its own name."""
    raw = {"command": home.commands["raw"]}
    _write(home.store, {ALIAS: {"command": home.commands["global"]}})
    _write(home.kiro_global, {RAW: raw})

    response = await _toggle_tool(ALIAS)

    assert response.status == 200
    servers = json.loads(home.kiro_global.read_text(encoding="utf-8"))["mcpServers"]
    assert servers == {RAW: raw, ALIAS: {"disabledTools": [TOOL]}}


async def _toggle_server(name: str, *, enabled: bool) -> web.Response:
    return await mcp_mod.api_mcp_toggle(_owner_request({"name": name, "enabled": enabled}))


@pytest.mark.asyncio
async def test_server_switch_off_lands_in_the_store_that_holds_the_name(
    home: SimpleNamespace,
) -> None:
    """The store holds ``playwright-mcp`` and the Kiro global a different server under
    the raw key, mounted beside it as ``playwright-mcp-2``. Switching the row off mutes
    the store's entry, so it stays off after a rebuild, and the raw key is untouched."""
    raw = {"command": home.commands["raw"]}
    store_entry = {"command": home.commands["global"]}
    _write(home.store, {ALIAS: store_entry})
    _write(home.kiro_global, {RAW: raw})
    before = home.kiro_global.read_bytes()

    response = await _toggle_server(ALIAS, enabled=False)

    assert response.status == 200
    assert home.kiro_global.read_bytes() == before
    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored == {ALIAS: dict(store_entry, disabled=True)}
    agent_mod.rebuild_agent_config(refresh_forks=False)
    mounted = _mounted()
    assert mounted[ALIAS]["command"] == home.commands["global"]
    assert mounted[ALIAS].get("disabled") is True
    others = [v for k, v in mounted.items() if k != ALIAS]
    assert [v["command"] for v in others] == [home.commands["raw"]]
    assert not [v for v in others if v.get("disabled")]


@pytest.mark.asyncio
async def test_server_switch_off_of_a_provider_declared_name_beside_a_raw_key_is_409(
    home: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provider global declares ``playwright-mcp`` and the Kiro global holds the raw
    key: neither file write is the provider's server alone, so the switch is refused
    and both files stay as they were."""
    provider = tmp_path / "provider-mcp.json"
    _write(provider, {ALIAS: {"url": "https://example.invalid/mcp"}})
    scopes = [SimpleNamespace(id="provider", global_json=provider)]
    # Through the facade: it sets the name on every module that binds it.
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: scopes)
    _write(home.kiro_global, {RAW: {"command": home.commands["raw"]}})
    before = (home.kiro_global.read_bytes(), provider.read_bytes())

    response = await _toggle_server(ALIAS, enabled=False)

    assert response.status == 409
    assert json.loads(response.body)["code"] == "mcp_server_name_ambiguous"
    assert (home.kiro_global.read_bytes(), provider.read_bytes()) == before


@pytest.mark.asyncio
async def test_server_switch_off_passes_a_modifier_only_store_entry(
    home: SimpleNamespace,
) -> None:
    """The store's ``playwright-mcp`` carries only ``disabledTools`` and launches
    nothing, so the raw Kiro global key is the server mounted under the row: the
    flag lands there and the rebuild mounts it off."""
    raw = {"command": home.commands["raw"]}
    _write(home.store, {ALIAS: {"disabledTools": [TOOL]}})
    _write(home.kiro_global, {RAW: raw})

    response = await _toggle_server(ALIAS, enabled=False)

    assert response.status == 200
    servers = json.loads(home.kiro_global.read_text(encoding="utf-8"))["mcpServers"]
    assert servers == {RAW: dict(raw, disabled=True)}
    agent_mod.rebuild_agent_config(refresh_forks=False)
    mounted = _mounted()
    assert [v["command"] for v in mounted.values()] == [home.commands["raw"]]
    assert mounted[ALIAS].get("disabled") is True


@pytest.mark.asyncio
async def test_server_switch_off_mutes_a_store_registry_pointer_not_the_raw_key(
    home: SimpleNamespace,
) -> None:
    """A store registry pointer installs its server under the name, so the switch
    mutes that pointer and leaves the raw Kiro global key as it was."""
    _write(home.store, {ALIAS: {"type": "registry"}})
    _write(home.kiro_global, {RAW: {"command": home.commands["raw"]}})
    before = home.kiro_global.read_bytes()

    response = await _toggle_server(ALIAS, enabled=False)

    assert response.status == 200
    assert home.kiro_global.read_bytes() == before
    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored == {ALIAS: {"type": "registry", "disabled": True}}


@pytest.mark.asyncio
async def test_switching_on_a_store_server_copies_no_raw_sibling_into_its_mount(
    home: SimpleNamespace,
) -> None:
    """A store server not yet in the rendered spec is switched on while the Kiro
    global holds a different server under the raw key: the spec sync copies nothing
    under the store's name, so the raw key's program never runs as it."""
    agent_mod.rebuild_agent_config(refresh_forks=False)
    assert _mounted() == {}
    _write(home.store, {ALIAS: {"command": home.commands["global"], "disabled": True}})
    _write(home.kiro_global, {RAW: {"command": home.commands["raw"]}})

    response = await _toggle_server(ALIAS, enabled=True)

    assert response.status == 200
    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored == {ALIAS: {"command": home.commands["global"]}}
    commands = [v.get("command") for v in _mounted().values()]
    assert home.commands["raw"] not in commands


@pytest.mark.asyncio
async def test_switching_on_lifts_a_raw_key_mute_beside_an_unmuted_store_entry(
    home: SimpleNamespace,
) -> None:
    """The Kiro global holds the raw key muted (an old switch-off wrote it) and
    the store holds the name unmuted: switching the row on lifts the raw key's mute,
    so the call that answers applied changes the file."""
    raw = {"command": home.commands["raw"]}
    store_entry = {"command": home.commands["global"]}
    _write(home.store, {ALIAS: store_entry})
    _write(home.kiro_global, {RAW: dict(raw, disabled=True)})

    response = await _toggle_server(ALIAS, enabled=True)

    assert response.status == 200
    servers = json.loads(home.kiro_global.read_text(encoding="utf-8"))["mcpServers"]
    assert servers == {RAW: raw}
    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored == {ALIAS: store_entry}


def _session_sees(home: SimpleNamespace) -> dict:
    """What a new session gets for the row: the rebuilt mounts, each read as on or off
    the way a session's mute check reads it (a mute on any key folds to its alias)."""
    from kiro_crew.mcp_cleanup import mcp_scope_muted_aliases

    agent_mod.rebuild_agent_config(refresh_forks=False)
    muted = ALIAS in mcp_scope_muted_aliases()
    return {k: v["command"] for k, v in _mounted().items() if not (muted or v.get("disabled"))}


@pytest.mark.asyncio
async def test_switching_on_a_muted_store_entry_lifts_a_muted_raw_sibling_too(
    home: SimpleNamespace,
) -> None:
    """The store holds the name muted and the Kiro global a different server muted
    under the raw key. One muted key keeps every server with the alias off, so the
    switch-on lifts both mutes, and a new session gets both servers."""
    raw = {"command": home.commands["raw"]}
    store_entry = {"command": home.commands["global"]}
    _write(home.store, {ALIAS: dict(store_entry, disabled=True)})
    _write(home.kiro_global, {RAW: dict(raw, disabled=True)})

    response = await _toggle_server(ALIAS, enabled=True)

    assert response.status == 200
    servers = json.loads(home.kiro_global.read_text(encoding="utf-8"))["mcpServers"]
    assert servers == {RAW: raw}
    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored == {ALIAS: store_entry}
    seen = _session_sees(home)
    assert sorted(seen.values()) == sorted([home.commands["raw"], home.commands["global"]])


@pytest.mark.asyncio
async def test_switching_on_beside_two_raw_keys_one_muted_is_409_and_writes_nothing(
    home: SimpleNamespace,
) -> None:
    """The store holds the name and the Kiro global two raw keys with that alias, one
    muted. Neither raw key is the row's, so the switch-on is refused as on main
    rather than answering applied while the mute keeps the row off."""
    _write(home.store, {ALIAS: {"command": home.commands["global"]}})
    _write(
        home.kiro_global,
        {
            RAW: {"command": home.commands["raw"], "disabled": True},
            "other:@playwright/mcp": {"command": home.commands["raw"], "args": ["x"]},
        },
    )
    before = (home.kiro_global.read_bytes(), home.store.read_bytes())

    response = await _toggle_server(ALIAS, enabled=True)

    assert response.status == 409
    assert json.loads(response.body)["code"] == "mcp_server_name_ambiguous"
    assert (home.kiro_global.read_bytes(), home.store.read_bytes()) == before


@pytest.mark.asyncio
async def test_switching_off_a_store_server_mutes_a_raw_key_that_launches_it_too(
    home: SimpleNamespace,
) -> None:
    """The store and the raw key launch the same server, which mounts once. The
    switch-off mutes both, so the rebuild keeps one mount and a new session gets
    no copy of the server under ``playwright-mcp-2``; the switch-on lifts both."""
    entry = {"command": home.commands["raw"]}
    _write(home.store, {ALIAS: dict(entry)})
    _write(home.kiro_global, {RAW: dict(entry)})
    assert list(_session_sees(home)) == [ALIAS]

    response = await _toggle_server(ALIAS, enabled=False)

    assert response.status == 200
    servers = json.loads(home.kiro_global.read_text(encoding="utf-8"))["mcpServers"]
    assert servers == {RAW: dict(entry, disabled=True)}
    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored == {ALIAS: dict(entry, disabled=True)}
    assert _session_sees(home) == {}
    assert list(_mounted()) == [ALIAS]

    response = await _toggle_server(ALIAS, enabled=True)

    assert response.status == 200
    assert _session_sees(home) == {ALIAS: home.commands["raw"]}


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="a bare command resolves through PATHEXT there; the fixture programs are POSIX scripts",
)
@pytest.mark.asyncio
async def test_switching_off_a_store_server_mutes_a_raw_key_with_a_bare_command_too(
    home: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Kiro global names the program bare and the store by its full path, as
    Kiro Crew writes a store entry from the rendered spec. The rebuild resolves both
    to one launch and mounts it once, so the switch-off compares them in that form
    and mutes both: no copy starts again as ``playwright-mcp-2``."""
    full = home.commands["raw"]
    bin_dir = str(Path(full).parent)
    monkeypatch.setenv("PATH", bin_dir + os.pathsep + os.environ.get("PATH", ""))
    _write(home.store, {ALIAS: {"command": full}})
    _write(home.kiro_global, {RAW: {"command": Path(full).name}})
    assert list(_session_sees(home)) == [ALIAS]

    response = await _toggle_server(ALIAS, enabled=False)

    assert response.status == 200
    servers = json.loads(home.kiro_global.read_text(encoding="utf-8"))["mcpServers"]
    assert servers == {RAW: {"command": Path(full).name, "disabled": True}}
    assert _session_sees(home) == {}
    assert list(_mounted()) == [ALIAS]


@pytest.mark.asyncio
async def test_switching_off_beside_two_raw_keys_one_launching_it_is_409(
    home: SimpleNamespace,
) -> None:
    """The store holds the name, one raw key launches the store's server and another
    raw key with the alias a different one. Muting the pair would leave a switch-on
    that is refused (two raw keys, one muted), so the switch-off is refused as on
    main and nothing is written."""
    entry = {"command": home.commands["raw"]}
    _write(home.store, {ALIAS: dict(entry)})
    _write(
        home.kiro_global,
        {RAW: dict(entry), "other:@playwright/mcp": {"command": home.commands["global"]}},
    )
    before = (home.kiro_global.read_bytes(), home.store.read_bytes())

    response = await _toggle_server(ALIAS, enabled=False)

    assert response.status == 409
    assert json.loads(response.body)["code"] == "mcp_server_name_ambiguous"
    assert (home.kiro_global.read_bytes(), home.store.read_bytes()) == before


@pytest.mark.asyncio
async def test_switching_off_a_store_url_server_beside_a_raw_key_with_other_fields_is_409(
    home: SimpleNamespace,
) -> None:
    """The store and the raw key reach one url, and the store also holds sign-in
    ``scopes``. The rebuild may carry such fields over and mount the two once, so a
    mute on the store alone may not keep the server off: the switch-off is refused
    as main refuses what it is not sure of, and nothing is written."""
    url = "https://mcp.example.test/sse"
    _write(home.store, {ALIAS: {"url": url, "scopes": ["read"]}})
    _write(home.kiro_global, {RAW: {"url": url}})
    before = (home.kiro_global.read_bytes(), home.store.read_bytes())

    response = await _toggle_server(ALIAS, enabled=False)

    assert response.status == 409
    assert json.loads(response.body)["code"] == "mcp_server_name_ambiguous"
    assert (home.kiro_global.read_bytes(), home.store.read_bytes()) == before


@pytest.mark.asyncio
async def test_switching_off_a_store_server_leaves_a_raw_key_with_other_tool_offs(
    home: SimpleNamespace,
) -> None:
    """A raw key that differs from the store's entry only in ``disabledTools`` mounts
    apart, as ``playwright-mcp-2``: it is another row, so the store's switch-off
    leaves it on."""
    entry = {"command": home.commands["raw"]}
    raw = dict(entry, disabledTools=["browser_close"])
    _write(home.store, {ALIAS: dict(entry)})
    _write(home.kiro_global, {RAW: dict(raw)})
    before = home.kiro_global.read_bytes()

    response = await _toggle_server(ALIAS, enabled=False)

    assert response.status == 200
    assert home.kiro_global.read_bytes() == before
    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored == {ALIAS: dict(entry, disabled=True)}


@pytest.mark.asyncio
async def test_switching_on_a_muted_store_entry_leaves_a_commented_global_alone(
    home: SimpleNamespace,
) -> None:
    """The Kiro global carries a comment and an unmuted raw key, and the store holds
    the name muted: the switch-on lifts the store mute without touching the global,
    so the comment does not refuse it."""
    store_entry = {"command": home.commands["global"]}
    _write(home.store, {ALIAS: dict(store_entry, disabled=True)})
    raw_text = json.dumps({"mcpServers": {RAW: {"command": home.commands["raw"]}}})
    home.kiro_global.write_text("// kept\n" + raw_text, encoding="utf-8")
    before = home.kiro_global.read_bytes()

    response = await _toggle_server(ALIAS, enabled=True)

    assert response.status == 200
    assert home.kiro_global.read_bytes() == before
    stored = json.loads(home.store.read_text(encoding="utf-8"))["mcpServers"]
    assert stored == {ALIAS: store_entry}
