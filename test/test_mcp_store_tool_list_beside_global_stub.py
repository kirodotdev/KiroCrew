"""A store server's ``disabledTools`` follows the store beside a Kiro-global ``{}`` stub.

``POST /api/mcp/toggle-tool`` (the route a ``mcp.toggle`` change card applies) keeps a
store server's tool list in a Kiro-global stub, and leaves ``{}`` there once the tool
is back on (mcp.md). The stub declares nothing, so the store is still the only source
that declares the server: a tool the MCP tab switched back on (the store entry loses
its list) must be on for the agent again (mcp.md, Merge order step 4). A stub that
holds a ``disabledTools`` of its own keeps the spec's list as it was. The real install
runs on one on-disk config, as each MCP tab save does.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp_merge_helpers import bundled_defaults as _bundled_defaults
from mcp_merge_helpers import run_install_mcp_merge as _run_install_mcp_merge

SERVER = "notes"


@pytest.fixture(autouse=True)
def _stable_path(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("PATH", "/usr/bin")


def _exe(tmp_path: Path, name: str) -> str:
    """A real resolvable absolute command, so resolution is not the thing failing."""
    path = tmp_path / "bin" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _rebuild(
    tmp_path: Path, cfg_dir: Path, store: dict, kiro: dict, provider: dict | None = None
) -> dict:
    """One rebuild: *store* is the crew store, *kiro* the Kiro global, *provider* a provider one."""
    return _run_install_mcp_merge(
        tmp_path, cfg_dir, cc_servers=provider or {}, kiro_servers=kiro, kirocrew_servers=store
    )["mcpServers"]


def test_a_tool_switched_back_on_in_the_store_is_on_beside_an_empty_stub(tmp_path: Path) -> None:
    cfg_dir = _bundled_defaults(tmp_path)
    launch = {"command": _exe(tmp_path, "notes-srv"), "args": ["--stdio"]}
    kiro = {SERVER: {}}

    off = _rebuild(tmp_path, cfg_dir, {SERVER: {**launch, "disabledTools": ["delete_note"]}}, kiro)
    assert off[SERVER]["disabledTools"] == ["delete_note"]

    for _ in range(2):  # the switch-on, then the next rebuild (a gateway restart)
        on = _rebuild(tmp_path, cfg_dir, {SERVER: dict(launch)}, kiro)[SERVER]
        assert "disabledTools" not in on, (
            "the store switched delete_note back on, but the agent spec still hides it: "
            f"{on.get('disabledTools')}"
        )


@pytest.mark.parametrize("scope", ["kiro-global", "provider-global"])
def test_a_stubs_own_tool_list_stays_off_across_rebuilds(tmp_path: Path, scope: str) -> None:
    """A stub's own list is never dropped by the store loop: export_all stays off."""
    cfg_dir = _bundled_defaults(tmp_path)
    launch = {"command": _exe(tmp_path, "notes-srv")}
    stub = {SERVER: {"disabledTools": ["export_all"]}}
    kiro, provider = (stub, {}) if scope == "kiro-global" else ({}, stub)

    for _ in range(3):
        merged = _rebuild(tmp_path, cfg_dir, {SERVER: dict(launch)}, kiro, provider)
        assert merged[SERVER].get("disabledTools") == ["export_all"]


def test_a_store_list_dropped_beside_a_stub_with_its_own_list_stays_as_before(
    tmp_path: Path,
) -> None:
    """Left alone: beside a stub that holds a list, the spec keeps the list it had."""
    cfg_dir = _bundled_defaults(tmp_path)
    launch = {"command": _exe(tmp_path, "notes-srv")}
    kiro = {SERVER: {"disabledTools": ["export_all"]}}

    _rebuild(tmp_path, cfg_dir, {SERVER: {**launch, "disabledTools": ["delete_note"]}}, kiro)
    merged = _rebuild(tmp_path, cfg_dir, {SERVER: dict(launch)}, kiro)
    assert merged[SERVER].get("disabledTools") == ["delete_note"]


@pytest.mark.parametrize(
    "stub", [{}, {"disabledTools": ["export_all"]}], ids=["empty-stub", "stub-with-its-own-list"]
)
def test_a_shrunk_store_list_lands_beside_a_stub(tmp_path: Path, stub: dict) -> None:
    """Left alone: a list the store still holds is written as the store has it."""
    cfg_dir = _bundled_defaults(tmp_path)
    launch = {"command": _exe(tmp_path, "notes-srv")}
    kiro = {SERVER: stub}

    _rebuild(tmp_path, cfg_dir, {SERVER: {**launch, "disabledTools": ["a", "b"]}}, kiro)
    merged = _rebuild(tmp_path, cfg_dir, {SERVER: {**launch, "disabledTools": ["a"]}}, kiro)
    assert merged[SERVER]["disabledTools"] == ["a"]


def test_a_store_only_server_without_a_stub_follows_the_store(tmp_path: Path) -> None:
    """Left alone: the name no scope touches is reconciled by the store."""
    cfg_dir = _bundled_defaults(tmp_path)
    launch = {"command": _exe(tmp_path, "notes-srv")}

    _rebuild(tmp_path, cfg_dir, {SERVER: {**launch, "disabledTools": ["a"]}}, {})
    assert "disabledTools" not in _rebuild(tmp_path, cfg_dir, {SERVER: dict(launch)}, {})[SERVER]


def test_a_declaring_kiro_global_keeps_its_list_for_a_store_that_has_none(
    tmp_path: Path,
) -> None:
    """Left alone: a scope global that declares the server claims it (mcp.md step 4)."""
    cfg_dir = _bundled_defaults(tmp_path)
    launch = {"command": _exe(tmp_path, "notes-srv")}
    kiro = {SERVER: {**launch, "disabledTools": ["g"]}}

    _rebuild(tmp_path, cfg_dir, {SERVER: {**launch, "disabledTools": ["s"]}}, kiro)
    merged = _rebuild(tmp_path, cfg_dir, {SERVER: dict(launch)}, kiro)
    assert merged[SERVER]["disabledTools"] == ["g"]


def test_a_stubs_switch_off_still_mutes_the_store_server(tmp_path: Path) -> None:
    """Left alone: the stub's ``disabled`` mutes the store server."""
    cfg_dir = _bundled_defaults(tmp_path)
    launch = {"command": _exe(tmp_path, "notes-srv")}
    store = {SERVER: {**launch, "disabledTools": ["a"]}}

    _rebuild(tmp_path, cfg_dir, store, {SERVER: {}})
    merged = _rebuild(tmp_path, cfg_dir, {SERVER: dict(launch)}, {SERVER: {"disabled": True}})
    assert merged[SERVER].get("disabled") is True


def test_a_store_timeout_still_follows_the_store_beside_a_stub(tmp_path: Path) -> None:
    """Left alone: ``timeout`` beside a stub converges on the store's value."""
    cfg_dir = _bundled_defaults(tmp_path)
    launch = {"command": _exe(tmp_path, "notes-srv")}

    _rebuild(tmp_path, cfg_dir, {SERVER: {**launch, "timeout": 9000}}, {SERVER: {}})
    assert (
        "timeout" not in _rebuild(tmp_path, cfg_dir, {SERVER: dict(launch)}, {SERVER: {}})[SERVER]
    )
    again = _rebuild(tmp_path, cfg_dir, {SERVER: {**launch, "timeout": 7000}}, {SERVER: {}})
    assert again[SERVER]["timeout"] == 7000


def test_a_raw_slash_key_beside_an_alias_stub_keeps_its_list(tmp_path: Path) -> None:
    """Left alone: mcp.md keeps the adopted alias's list when a scope stub holds the alias."""
    cfg_dir = _bundled_defaults(tmp_path)
    launch = {"command": _exe(tmp_path, "notes-srv")}
    raw = "npm:@acme/notes"

    _rebuild(tmp_path, cfg_dir, {raw: {**launch, "disabledTools": ["a"]}}, {"acme-notes": {}})
    merged = _rebuild(tmp_path, cfg_dir, {raw: dict(launch)}, {"acme-notes": {}})
    assert merged["acme-notes"].get("disabledTools") == ["a"]
