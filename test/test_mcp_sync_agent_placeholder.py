"""The MCP page's enable paths never grant a server only a placeholder names.

Turning one tool off on the MCP page writes ``{"disabledTools": [...]}`` into
``~/.kiro/settings/mcp.json`` for a server another file supplies. Enabling that
entry (one server, or Enable all) mounts a server the spec already holds and grants
it nothing; a server the Kiro Crew store installs is granted only on the rules of
``mcp_page_grant.row_maps_to_one_mount``, and a grant the spec already holds is left
as it is.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.dashboard.handlers.mcp as mcp_mod
from kiro_crew.mcp_provenance import COPIED_KEY

_GRANTED = {"command": "slack-mcp"}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture()
def placeholder_env(tmp_path: Path):
    """A global holding the placeholder for ``notes-mcp`` beside an installed ``slack-mcp``."""
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    agent_cfg.write_text(json.dumps({"mcpServers": {}, "tools": [], "allowedTools": []}))
    mcp_json.write_text(
        json.dumps(
            {"mcpServers": {"notes-mcp": {"disabledTools": ["write_note"]}, "slack-mcp": _GRANTED}}
        )
    )
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        yield agent_cfg


def _mount_notes(agent_cfg: Path, *, granted: bool = False) -> None:
    """The spec already holds ``notes-mcp``, as it does an edition server."""
    cfg = _load(agent_cfg)
    cfg["mcpServers"]["notes-mcp"] = {"command": "notes-mcp"}
    if granted:
        cfg["allowedTools"].append("@notes-mcp")
    agent_cfg.write_text(json.dumps(cfg))


@pytest.mark.parametrize("mounted", [False, True], ids=["unmounted", "mounted"])
def test_enabling_one_server_never_grants_a_placeholder(placeholder_env, mounted):
    """No entry is copied from the placeholder, and a held server is mounted only."""
    if mounted:
        _mount_notes(placeholder_env)

    mcp_mod._sync_mcp_to_agent("notes-mcp", enabled=True)
    cfg = _load(placeholder_env)
    assert ("notes-mcp" in cfg["mcpServers"]) is mounted
    assert ("@notes-mcp" in cfg["tools"]) is mounted
    assert "@notes-mcp" not in cfg["allowedTools"]


@pytest.mark.parametrize("mounted", [False, True], ids=["unmounted", "mounted"])
def test_enable_all_never_grants_a_placeholder_and_grants_an_installed_server(
    placeholder_env, mounted
):
    if mounted:
        _mount_notes(placeholder_env)

    mcp_mod._sync_mcp_to_agent_batch(["notes-mcp", "slack-mcp"], enabled=True)
    cfg = _load(placeholder_env)
    assert ("@notes-mcp" in cfg["tools"]) is mounted
    assert "@notes-mcp" not in cfg["allowedTools"]
    assert cfg["mcpServers"]["slack-mcp"] == {**_GRANTED, COPIED_KEY: True}
    assert "@slack-mcp" in cfg["allowedTools"]


def test_enabling_a_store_row_over_an_edition_mount_grants_nothing(
    placeholder_env, tmp_path, monkeypatch
):
    """The mount is the edition's server, not a copy of the store's entry: it asks."""
    from types import SimpleNamespace

    import kiro_crew.agent as agent

    tooling = SimpleNamespace(
        extra_mcp_servers=lambda: {"notes-mcp": {"command": "notes-mcp"}},
        extra_mcp_scopes=lambda: [],
    )
    monkeypatch.setattr(agent, "current_context", lambda: SimpleNamespace(mcp_tooling=tooling))
    _mount_notes(placeholder_env)
    store = tmp_path / "crew" / "mcp.json"
    store.parent.mkdir()
    store.write_text(json.dumps({"mcpServers": {"notes-mcp": {"command": "notes-mcp"}}}))
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", store)

    mcp_mod._sync_mcp_to_agent("notes-mcp", enabled=True)
    assert "@notes-mcp" not in _load(placeholder_env)["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_enabling_keeps_a_grant_the_spec_already_holds(placeholder_env, batch):
    """The grant may be the user's own or another tool's; enabling never withdraws it."""
    _mount_notes(placeholder_env, granted=True)

    if batch:
        mcp_mod._sync_mcp_to_agent_batch(["notes-mcp"], enabled=True)
    else:
        mcp_mod._sync_mcp_to_agent("notes-mcp", enabled=True)
    assert _load(placeholder_env)["allowedTools"] == ["@notes-mcp"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_slash_named_placeholder_is_read_under_its_listed_alias(tmp_path, batch):
    """The page lists ``ns/notes`` as ``ns-notes`` and enables it by that name; the
    placeholder is found through the one key the row stands for, so no grant."""
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    agent_cfg.write_text(
        json.dumps(
            {"mcpServers": {"ns-notes": {"command": "notes"}}, "tools": [], "allowedTools": []}
        )
    )
    mcp_json.write_text(json.dumps({"mcpServers": {"ns/notes": {"disabledTools": ["write_note"]}}}))
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        if batch:
            mcp_mod._sync_mcp_to_agent_batch(["ns-notes"], enabled=True)
        else:
            mcp_mod._sync_mcp_to_agent("ns-notes", enabled=True)
    cfg = _load(agent_cfg)
    assert "@ns-notes" in cfg["tools"]
    assert "@ns-notes" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_enabling_a_card_added_server_mounts_it_without_the_grant(
    placeholder_env, tmp_path, monkeypatch, batch
):
    """A server a change card stamped mount-only keeps asking after Enable, as on rebuild."""
    from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY

    _mount_notes(placeholder_env)
    store = tmp_path / "crew" / "mcp.json"
    store.parent.mkdir()
    stamped = {"command": "notes-mcp", MOUNT_ONLY_KEY: True}
    store.write_text(json.dumps({"mcpServers": {"notes-mcp": stamped}}))
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", store)

    if batch:
        mcp_mod._sync_mcp_to_agent_batch(["notes-mcp"], enabled=True)
    else:
        mcp_mod._sync_mcp_to_agent("notes-mcp", enabled=True)
    cfg = _load(placeholder_env)
    assert "@notes-mcp" in cfg["tools"]
    assert "@notes-mcp" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_enabling_a_merged_row_keeps_the_mounted_entrys_mount_only_stamp(
    placeholder_env, tmp_path, monkeypatch, batch
):
    """Two store rows with one launch share one stamped mount; Enable grants it nothing.

    The rebuild merges ``ns/notes`` (stamped) and ``ns-notes`` (unstamped) onto one
    ``ns-notes`` mount that keeps the stamp. Enabling the unstamped row reads that
    mount, so it mounts without the whole-server grant, as the rebuild does.
    """
    from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY

    launch = {"command": "ns-notes-mcp"}
    store = tmp_path / "crew" / "mcp.json"
    store.parent.mkdir()
    store.write_text(
        json.dumps(
            {"mcpServers": {"ns/notes": {**launch, MOUNT_ONLY_KEY: True}, "ns-notes": launch}}
        )
    )
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", store)
    cfg = _load(placeholder_env)
    cfg["mcpServers"]["ns-notes"] = {**launch, MOUNT_ONLY_KEY: True, "disabled": True}
    cfg["tools"].append("@ns-notes")
    placeholder_env.write_text(json.dumps(cfg))

    if batch:
        mcp_mod._sync_mcp_to_agent_batch(["ns-notes"], enabled=True)
    else:
        mcp_mod._sync_mcp_to_agent("ns-notes", enabled=True)
    cfg = _load(placeholder_env)
    assert "@ns-notes" in cfg["tools"]
    assert "@ns-notes" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_enabling_a_stamped_mount_drops_an_older_whole_server_grant(
    placeholder_env, tmp_path, monkeypatch, batch
):
    """An earlier ``@alias`` grant on a stamped mount goes, as on rebuild; a per-tool one stays."""
    from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY

    launch = {"command": "ns-notes-mcp"}
    store = tmp_path / "crew" / "mcp.json"
    store.parent.mkdir()
    store.write_text(json.dumps({"mcpServers": {"ns-notes": launch}}))
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", store)
    cfg = _load(placeholder_env)
    cfg["mcpServers"]["ns-notes"] = {**launch, MOUNT_ONLY_KEY: True}
    cfg["tools"].append("@ns-notes")
    cfg["allowedTools"] += ["@ns-notes", "@ns-notes/read_note"]
    placeholder_env.write_text(json.dumps(cfg))

    if batch:
        mcp_mod._sync_mcp_to_agent_batch(["ns-notes"], enabled=True)
    else:
        mcp_mod._sync_mcp_to_agent("ns-notes", enabled=True)
    cfg = _load(placeholder_env)
    assert "@ns-notes" in cfg["tools"]
    assert cfg["allowedTools"] == ["@ns-notes/read_note"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_enabling_a_row_whose_alias_holds_another_server_grants_nothing(tmp_path, batch):
    """``ns/notes`` maps to ``ns-notes``, which starts another server: mount, never grant."""
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    other = {"command": "other-notes-mcp"}
    agent_cfg.write_text(
        json.dumps({"mcpServers": {"ns-notes": other}, "tools": ["@ns-notes"], "allowedTools": []})
    )
    mcp_json.write_text(json.dumps({"mcpServers": {"ns/notes": {"command": "ns-notes-mcp"}}}))
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        if batch:
            mcp_mod._sync_mcp_to_agent_batch(["ns/notes"], enabled=True)
        else:
            mcp_mod._sync_mcp_to_agent("ns/notes", enabled=True)
    cfg = _load(agent_cfg)
    assert cfg["mcpServers"]["ns-notes"] == other
    assert "@ns-notes" not in cfg["allowedTools"]


def _rewritten_row_env(tmp_path: Path, row: dict, mount: dict, allowed: list) -> tuple[Path, Path]:
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    agent_cfg.write_text(
        json.dumps(
            {"mcpServers": {"ns-notes": mount}, "tools": ["@ns-notes"], "allowedTools": allowed}
        )
    )
    mcp_json.write_text(json.dumps({"mcpServers": {"ns/notes": row}}))
    return agent_cfg, mcp_json


def _enable_with(tmp_path, monkeypatch, batch, *, glob: dict, store: dict, mounts: dict) -> dict:
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    crew = tmp_path / "crew" / "mcp.json"
    crew.parent.mkdir()
    agent_cfg.write_text(json.dumps({"mcpServers": mounts, "tools": [], "allowedTools": []}))
    mcp_json.write_text(json.dumps({"mcpServers": glob}))
    crew.write_text(json.dumps({"mcpServers": store}))
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", crew)
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        if batch:
            mcp_mod._sync_mcp_to_agent_batch(["ns-notes"], enabled=True)
        else:
            mcp_mod._sync_mcp_to_agent("ns-notes", enabled=True)
    return _load(agent_cfg)


_A = {"command": "a-notes-mcp"}
_B = {"command": "b-notes-mcp"}


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("glob", "store", "mounts"),
    [
        ({"ns/notes": _A}, {"ns-notes": _B}, {"ns-notes": _B, "ns-notes-2": _A}),
        ({"ns-notes": _A}, {}, {"ns-notes": _B, "ns-notes-2": _A}),
    ],
    ids=["two-keys-share-the-alias", "suffixed-sibling-mounted"],
)
def test_a_row_that_may_stand_for_two_servers_is_granted_nothing(
    tmp_path, monkeypatch, batch, glob, store, mounts
):
    """Two config keys on one alias, or a rebuild-suffixed sibling: mount, never grant."""
    cfg = _enable_with(tmp_path, monkeypatch, batch, glob=glob, store=store, mounts=mounts)
    assert "@ns-notes" in cfg["tools"]
    assert "@ns-notes" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_row_whose_command_the_rebuild_resolved_keeps_its_grant(tmp_path, monkeypatch, batch):
    """The row's own copy, with the command the rebuild resolved, is granted again."""
    cfg = _enable_with(
        tmp_path,
        monkeypatch,
        batch,
        glob={"ns-notes": {"command": "npx"}},
        store={},
        mounts={"ns-notes": {"command": "/usr/bin/npx", "disabled": True, COPIED_KEY: True}},
    )
    assert "@ns-notes" in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_stamped_mount_drops_its_grant_whatever_launch_the_rebuild_wrote(tmp_path, batch):
    """The stamp is read before the launch compare, so a resolved command still loses it."""
    from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY

    mount = {"command": "/usr/bin/npx", MOUNT_ONLY_KEY: True}
    agent_cfg, mcp_json = _rewritten_row_env(tmp_path, {"command": "npx"}, mount, ["@ns-notes"])
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        if batch:
            mcp_mod._sync_mcp_to_agent_batch(["ns/notes"], enabled=True)
        else:
            mcp_mod._sync_mcp_to_agent("ns/notes", enabled=True)
    assert _load(agent_cfg)["allowedTools"] == []
