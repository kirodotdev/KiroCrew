"""The MCP page grants a server only onto the row's own copy of it.

Turning a server on from the MCP page writes ``@<alias>`` into ``allowedTools``,
which applies to whatever the agent spec mounts under that alias. The grant is
written only when every config file was read, exactly one key maps to the alias (a
per-tool or mute stub counts) and installs a server, every file installing it
declares the same server (every key equal, but for the rebuild's renderings, Kiro
Crew's stamps and the settings that do not change which server starts), no other
key holding a ``/`` maps into the alias's ``-<n>`` family, no name Kiro Crew, the
edition or a provider global supplies maps there, and the mount is absent (this
enable copies the entry in) or a copy of that entry with no app stamp, still
launching it. Every other case is mounted without a new grant, so its tools
ask, on the single and the batch path alike.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.dashboard.handlers.mcp as mcp_mod
from kiro_crew.mcp_cleanup import mcp_entry_installs_server
from kiro_crew.mcp_provenance import COPIED_KEY, DERIVED_KEY, SOURCE_KEY

_A = {"command": "a-notes-mcp"}
_B = {"command": "b-notes-mcp"}
_C = {"command": "c-notes-mcp"}
_U = {"url": "https://a", "type": "http"}
_H = {"command": "a-notes-mcp", "args": ["${HOME}/notes"]}
_PINNED = "/usr/local/bin/a-notes-mcp"
_UNREADABLE = object()
_MISSING = object()


def _enable(tmp_path: Path, monkeypatch, batch: bool, rows, glob, store, mounts) -> dict:
    """*glob* or *store* :data:`_UNREADABLE` writes a file that does not parse;
    *glob* :data:`_MISSING` writes no global file at all."""
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    crew = tmp_path / "crew" / "mcp.json"
    crew.parent.mkdir()
    agent_cfg.write_text(json.dumps({"mcpServers": mounts, "tools": [], "allowedTools": []}))
    if glob is not _MISSING:
        mcp_json.write_text("{" if glob is _UNREADABLE else json.dumps({"mcpServers": glob}))
    crew.write_text("{" if store is _UNREADABLE else json.dumps({"mcpServers": store}))
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", crew)
    monkeypatch.setattr(mcp_mod, "may_skip_gate_now", lambda _ref: True)
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        if batch:
            mcp_mod._sync_mcp_to_agent_batch(list(rows), enabled=True)
        else:
            for row in rows:
                mcp_mod._sync_mcp_to_agent(row, enabled=True)
    return json.loads(agent_cfg.read_text(encoding="utf-8"))


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("row", "glob", "store", "mounts"),
    [
        # A slashed key maps onto a name another source already mounts.
        ("ns-notes", {"ns/notes": _A}, {}, {"ns-notes": _B}),
        # Another sanitised spelling (an npm scope) maps onto the same name.
        ("ns-notes", {"npm:@ns/notes": _A}, {}, {"ns-notes": _B}),
        # The row's own key is a ``-<n>`` name the rebuild gave a collision loser.
        (
            "ns-notes-2",
            {"ns/notes": _A, "ns-notes-2": _C},
            {},
            {"ns-notes": {**_B, SOURCE_KEY: "app"}, "ns-notes-2": {**_A, COPIED_KEY: True}},
        ),
        # An app's server holds the row's exact name.
        ("ns-notes", {"ns-notes": _A}, {}, {"ns-notes": {**_B, SOURCE_KEY: "app"}}),
        # An app's server with the same launch was merged onto the row's copy.
        (
            "ns-notes",
            {"ns-notes": _A},
            {},
            {"ns-notes": {**_A, COPIED_KEY: True, SOURCE_KEY: "app"}},
        ),
        # An edition's, a built-in or an imported provider entry: mounted, never copied.
        ("ns-notes", {"ns-notes": _A}, {}, {"ns-notes": _B}),
        ("ns-notes", {}, {"ns-notes": _A}, {"ns-notes": _B}),
        # No config file declares the row; the spec mounts a hand-written entry.
        ("ns-notes", {}, {}, {"ns-notes": _A}),
        # The row was registered again with a new command over an older copy.
        ("ns-notes", {"ns-notes": _C}, {}, {"ns-notes": {**_A, COPIED_KEY: True}}),
        # The global and the store declare the row's key with different entries.
        ("ns-notes", {"ns-notes": _A}, {"ns-notes": _B}, {}),
        # The store could not be read, so a second key under the alias cannot be ruled out.
        ("ns-notes", {"ns-notes": _A}, _UNREADABLE, {}),
        # A hand-edited spec holds ``null`` under the alias.
        ("ns-notes", {"ns-notes": _A}, {}, {"ns-notes": None}),
        # A copy that carries a provenance record: not the plain copy of the row's entry.
        ("ns-notes", {"ns-notes": _A}, {}, {"ns-notes": {**_A, COPIED_KEY: True, DERIVED_KEY: {}}}),
        # A copy with the row's command but other arguments.
        ("ns-notes", {"ns-notes": _A}, {}, {"ns-notes": {**_A, "args": ["x"], COPIED_KEY: True}}),
        # A copy with another environment value, endpoint, header or transport.
        (
            "ns-notes",
            {"ns-notes": _A},
            {},
            {"ns-notes": {**_A, "env": {"K": "v"}, COPIED_KEY: True}},
        ),
        (
            "ns-notes",
            {"ns-notes": _U},
            {},
            {"ns-notes": {**_U, "url": "https://b", COPIED_KEY: True}},
        ),
        (
            "ns-notes",
            {"ns-notes": _U},
            {},
            {"ns-notes": {**_U, "headers": {"X": "y"}, COPIED_KEY: True}},
        ),
        ("ns-notes", {"ns-notes": _U}, {}, {"ns-notes": {**_U, "type": "sse", COPIED_KEY: True}}),
        # The global could not be read, so a second key under the alias cannot be ruled out.
        ("ns-notes", _UNREADABLE, {"ns-notes": _A}, {"ns-notes": {**_A, COPIED_KEY: True}}),
        # Only a stub names the row: no config file installs the server.
        (
            "ns-notes",
            {"ns-notes": {"disabledTools": ["t"]}},
            {},
            {"ns-notes": {**_A, COPIED_KEY: True}},
        ),
        # A per-tool stub under a second spelling still claims the alias.
        ("ns-notes", {"ns-notes": {"disabledTools": ["t"]}}, {"ns/notes": _A}, {}),
        ("ns-notes", {"ns/notes": {"disabledTools": ["t"]}}, {"ns-notes": _A}, {}),
        # A slashed key may have been renamed into the family: whose mount is whose is lost.
        ("ns-notes-2", {"ns/notes": _A, "ns-notes-2": _C}, {}, {}),
        ("ns-notes", {"ns-notes": _A}, {"ns/notes-2": _C}, {}),
    ],
    ids=[
        "slashed-key",
        "npm-scoped-key",
        "suffixed-sibling-row",
        "app-same-name",
        "app-merged-onto-copy",
        "uncopied-mount-global-row",
        "uncopied-mount-store-row",
        "no-config-key",
        "re-registered-over-a-copy",
        "store-and-global-differ",
        "unreadable-store",
        "null-mount",
        "provenance-stamped-copy",
        "copy-with-other-args",
        "copy-with-other-env",
        "copy-with-other-url",
        "copy-with-other-headers",
        "copy-with-other-type",
        "unreadable-global",
        "stub-only-row",
        "global-stub-beside-a-slashed-store-key",
        "slashed-stub-beside-the-store-key",
        "slashed-key-in-the-family",
        "slashed-suffixed-key-in-the-family",
    ],
)
def test_a_row_whose_mount_is_not_its_own_copy_is_granted_nothing(
    tmp_path, monkeypatch, batch, row, glob, store, mounts
):
    cfg = _enable(tmp_path, monkeypatch, batch, [row], glob, store, mounts)
    assert f"@{row}" not in cfg["allowedTools"]


@pytest.mark.parametrize("order", [("notes", "notes-2"), ("notes-2", "notes")], ids=str)
@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_slash_free_rows_of_one_alias_family_are_each_granted_in_either_order(
    tmp_path, monkeypatch, batch, order
):
    """A slash-free key is never renamed, so each row mounts and is granted its own copy."""
    cfg = _enable(tmp_path, monkeypatch, batch, order, {"notes": _A, "notes-2": _B}, {}, {})
    assert cfg["mcpServers"]["notes"]["command"] == _A["command"]
    assert cfg["mcpServers"]["notes-2"]["command"] == _B["command"]
    assert sorted(cfg["allowedTools"]) == ["@notes", "@notes-2"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("row", "glob", "mounts"),
    [
        ("ns-notes", {"ns-notes": _A}, {"ns-notes-2": _B}),
        ("ns-notes-2", {"ns-notes-2": _A}, {"ns-notes": _B}),
        (
            "ns-notes-2",
            {"ns-notes": _B, "ns-notes-2": _A},
            {"ns-notes-2": {**_A, COPIED_KEY: True}},
        ),
    ],
    ids=["mounted-suffixed-neighbour", "mounted-base-neighbour", "own-copy-beside-a-sibling"],
)
def test_a_row_beside_a_slash_free_family_neighbour_keeps_its_grant(
    tmp_path, monkeypatch, batch, row, glob, mounts
):
    cfg = _enable(tmp_path, monkeypatch, batch, [row], glob, {}, mounts)
    assert cfg["allowedTools"] == [f"@{row}"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("glob", "store"),
    [
        ({"ns-notes": _A}, {}),
        ({"ns/notes": _A}, {}),
        ({"ns-notes": _A}, {"ns-notes": _A}),
        ({"ns-notes": {"type": "registry"}}, {}),
    ],
    ids=["plain-key", "slashed-key", "same-entry-in-both-files", "registry-pointer"],
)
def test_a_row_this_enable_copies_in_is_granted(tmp_path, monkeypatch, batch, glob, store):
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], glob, store, {})
    assert cfg["mcpServers"]["ns-notes"][COPIED_KEY] is True
    assert "@ns-notes" in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    "mounted",
    [
        {**_A, COPIED_KEY: True, "disabled": True},
        {"command": _PINNED, COPIED_KEY: True},
    ],
    ids=["switched-off-copy", "resolved-command"],
)
def test_the_rows_own_earlier_copy_is_granted_again(tmp_path, monkeypatch, batch, mounted):
    """A pinned path is the program by the rebuild's own test, wherever PATH now finds it."""
    cfg = _enable(
        tmp_path, monkeypatch, batch, ["ns-notes"], {"ns-notes": _A}, {}, {"ns-notes": mounted}
    )
    assert "@ns-notes" in cfg["allowedTools"]


@pytest.mark.parametrize(
    "entry",
    [_A, _H, {"type": "registry"}, {**_U, "scopes": ["r"], "clientId": "c"}],
    ids=["plain", "home-in-args", "registry-pointer", "oauth-hints"],
)
@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_switching_the_rows_own_server_off_and_on_grants_it_again(
    tmp_path, monkeypatch, batch, entry
):
    """The real switch-off keeps the copy, marked disabled, and drops the grant."""
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    crew = tmp_path / "crew" / "mcp.json"
    crew.parent.mkdir()
    agent_cfg.write_text(json.dumps({"mcpServers": {}, "tools": [], "allowedTools": []}))
    mcp_json.write_text(json.dumps({"mcpServers": {"ns-notes": entry}}))
    crew.write_text(json.dumps({"mcpServers": {}}))
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", crew)
    monkeypatch.setattr(mcp_mod, "may_skip_gate_now", lambda _ref: True)
    sync = mcp_mod._sync_mcp_to_agent_batch if batch else mcp_mod._sync_mcp_to_agent
    row: object = ["ns-notes"] if batch else "ns-notes"
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        seen = []
        for enabled in (True, False, True):
            sync(row, enabled=enabled)
            seen.append(json.loads(agent_cfg.read_text(encoding="utf-8")))
    assert "@ns-notes" in seen[0]["allowedTools"]
    assert "ns-notes" in seen[1]["mcpServers"]  # the switch-off kept the copy
    assert "@ns-notes" not in seen[1]["allowedTools"]
    assert "@ns-notes" in seen[2]["allowedTools"]


@pytest.mark.parametrize("where", ["global", "store"])
@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_off_and_on_after_a_tool_was_switched_off_grants_it_again(
    tmp_path, monkeypatch, batch, where
):
    """A tool switched off in a file after the copy was made does not change the server."""
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    crew = tmp_path / "crew" / "mcp.json"
    crew.parent.mkdir()
    agent_cfg.write_text(json.dumps({"mcpServers": {}, "tools": [], "allowedTools": []}))
    mcp_json.write_text(json.dumps({"mcpServers": {"ns-notes": _A}}))
    crew.write_text(json.dumps({"mcpServers": {}}))
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", crew)
    monkeypatch.setattr(mcp_mod, "may_skip_gate_now", lambda _ref: True)
    sync = mcp_mod._sync_mcp_to_agent_batch if batch else mcp_mod._sync_mcp_to_agent
    row: object = ["ns-notes"] if batch else "ns-notes"
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        sync(row, enabled=True)
        # The per-tool switch writes the file only; no rebuild runs before the next enable.
        target = mcp_json if where == "global" else crew
        target.write_text(json.dumps({"mcpServers": {"ns-notes": {**_A, "disabledTools": ["t"]}}}))
        sync(row, enabled=False)
        sync(row, enabled=True)
        cfg = json.loads(agent_cfg.read_text(encoding="utf-8"))
    assert "@ns-notes" in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("glob", "store"), [({"ns-notes": _A}, {}), ({}, {"ns-notes": _A})], ids=["global", "store"]
)
def test_an_unstamped_copy_from_an_older_build_keeps_its_grant(
    tmp_path, monkeypatch, batch, glob, store
):
    """A build before the copy stamp copied the row in unstamped; no one else supplies it."""
    mounts = {"ns-notes": {**_A, "disabled": True}}
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], glob, store, mounts)
    assert "@ns-notes" in cfg["allowedTools"]


def _edition(monkeypatch, servers=None, globals_=(), fails=False) -> None:
    """The active edition: the servers it supplies and its provider global files."""
    from types import SimpleNamespace

    import kiro_crew.agent as agent

    def _servers():
        if fails:
            raise RuntimeError("adapter down")
        return dict(servers or {})

    tooling = SimpleNamespace(
        extra_mcp_servers=_servers,
        extra_mcp_scopes=lambda: [SimpleNamespace(global_json=g) for g in globals_],
    )
    monkeypatch.setattr(agent, "current_context", lambda: SimpleNamespace(mcp_tooling=tooling))


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize("stamped", [False, True], ids=["unstamped", "stamped"])
@pytest.mark.parametrize(
    ("supplier", "key"),
    [
        ("edition", "ns-notes"),
        ("edition", "ns/notes-2"),
        ("built-in", "ns-notes"),
        ("provider-global", "ns-notes"),
        ("provider-global", "ns/notes"),
        ("unreadable-provider-global", "ns-notes"),
        ("failing-edition", "ns-notes"),
    ],
    ids=str,
)
def test_a_name_another_supplier_holds_is_granted_nothing(
    tmp_path, monkeypatch, batch, stamped, supplier, key
):
    """The rebuild gives the edition's, Kiro Crew's or a provider global's launch; an
    edition that cannot answer may be supplying it."""
    import kiro_crew.agent as agent

    if supplier == "edition":
        _edition(monkeypatch, {key: dict(_A)})
    elif supplier == "failing-edition":
        _edition(monkeypatch, fails=True)
    elif supplier == "built-in":
        monkeypatch.setitem(agent._MANAGED_MCP_SERVERS, key, dict(_A))
    else:
        provider = tmp_path / "provider.json"
        body = {"mcpServers": {key: _A}}
        provider.write_text("{" if supplier.startswith("unreadable") else json.dumps(body))
        _edition(monkeypatch, globals_=[provider])
    mounted = {**_A, COPIED_KEY: True} if stamped else dict(_A)
    cfg = _enable(
        tmp_path, monkeypatch, batch, ["ns-notes"], {"ns-notes": _A}, {}, {"ns-notes": mounted}
    )
    assert "@ns-notes" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_store_row_with_no_global_file_keeps_its_own_copys_grant(tmp_path, monkeypatch, batch):
    """A missing global is a file read as empty, not an unreadable one."""
    mounts = {"ns-notes": {**_A, COPIED_KEY: True}}
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], _MISSING, {"ns-notes": _A}, mounts)
    assert "@ns-notes" in cfg["allowedTools"]


def _bare(entry: dict) -> dict:
    """*entry* as the copy made before a tool was switched off in its file."""
    return {k: v for k, v in entry.items() if k != "disabledTools"}


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("glob", "store"),
    [
        ({"ns-notes": {"disabledTools": ["t"]}}, {"ns-notes": _A}),
        ({"ns-notes": {}}, {"ns-notes": _A}),
        ({"ns-notes": {"disabled": True}}, {"ns-notes": _A}),
        ({"ns-notes": _A}, {"ns-notes": {**_A, "disabled": True}}),
        ({"ns-notes": _A}, {"ns-notes": {**_A, "autoApprove": ["t"], "timeout": 5}}),
        ({"ns-notes": _A}, {"ns-notes": {**_A, "disabledTools": ["t"]}}),
        ({"ns-notes": {**_A, "disabledTools": ["t"]}}, {}),
        ({"ns-notes": _A}, {"ns-notes": {"disabledTools": ["t"]}}),
        ({"ns-notes": _A}, {"ns-notes": {**_A, "args": []}, "ns-notes-2": {}}),
        ({"ns-notes": _H}, {"ns-notes": {**_H, "args": [os.path.expandvars("${HOME}/notes")]}}),
    ],
    ids=[
        "per-tool-stub",
        "emptied-stub",
        "mute-stub",
        "store-copy-switched-off",
        "store-copy-with-other-modifiers",
        "apply-seeded-store-copy-with-a-tool-off",
        "global-tool-off-with-no-rebuild",
        "store-stub",
        "rendered-empty-args-beside-a-stub-neighbour",
        "rendered-home",
    ],
)
def test_a_stub_or_modifier_beside_the_rows_entry_keeps_its_grant(
    tmp_path, monkeypatch, batch, glob, store
):
    """Only the launch two files declare is compared, as written or as rendered; a
    stub installs nothing."""
    mounts = {"ns-notes": {**_bare(glob["ns-notes"]), COPIED_KEY: True, "disabled": True}}
    if not mcp_entry_installs_server(glob["ns-notes"]):
        mounts = {"ns-notes": {**store["ns-notes"], COPIED_KEY: True, "disabled": True}}
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], glob, store, mounts)
    assert "@ns-notes" in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_store_server_beside_a_global_stub_is_granted_again_after_off_and_on(
    tmp_path, monkeypatch, batch
):
    """The per-tool route's stub in the Kiro global does not hide the store's entry."""
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    crew = tmp_path / "crew" / "mcp.json"
    crew.parent.mkdir()
    mounts = {"ns-notes": {**_A, COPIED_KEY: True}}
    agent_cfg.write_text(json.dumps({"mcpServers": mounts, "tools": [], "allowedTools": []}))
    mcp_json.write_text(json.dumps({"mcpServers": {"ns-notes": {}}}))
    crew.write_text(json.dumps({"mcpServers": {"ns-notes": _A}}))
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", crew)
    monkeypatch.setattr(mcp_mod, "may_skip_gate_now", lambda _ref: True)
    sync = mcp_mod._sync_mcp_to_agent_batch if batch else mcp_mod._sync_mcp_to_agent
    row: object = ["ns-notes"] if batch else "ns-notes"
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        seen = []
        for enabled in (True, False, True):
            sync(row, enabled=enabled)
            seen.append(json.loads(agent_cfg.read_text(encoding="utf-8")))
    assert "@ns-notes" in seen[0]["allowedTools"]
    assert "@ns-notes" not in seen[1]["allowedTools"]
    assert "@ns-notes" in seen[2]["allowedTools"]


_KEYS = [
    ("oauth", {"clientId": "a"}, {"clientId": "b"}),
    ("oauthScopes", ["a"], ["b"]),
    ("scopes", ["a"], ["b"]),
    ("clientId", "a", "b"),
    ("x-made-up", None, 1),
]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize("where", ["between-files", "against-the-mount"])
@pytest.mark.parametrize(("key", "mine", "other"), _KEYS, ids=[k for k, _, _ in _KEYS])
def test_any_other_key_that_differs_is_granted_nothing(
    tmp_path, monkeypatch, batch, where, key, mine, other
):
    """Default-deny: only the rebuild's renderings and settings that do not change which
    server starts may differ."""
    entry = {**_U, key: mine} if mine is not None else dict(_U)
    changed = {**_U, key: other}
    if where == "between-files":
        glob, store, mounts = {"ns-notes": entry}, {"ns-notes": changed}, {}
    else:
        glob, store, mounts = {"ns-notes": entry}, {}, {"ns-notes": {**changed, COPIED_KEY: True}}
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], glob, store, mounts)
    assert "@ns-notes" not in cfg["allowedTools"]


_NOT_LAUNCH = [
    ("autoApprove", ["t"]),
    ("timeout", 5),
    ("timeoutMs", 5000),
    ("poolable", False),
    ("disabledTools", ["t"]),
    ("disabled", True),
]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize("where", ["between-files", "against-the-mount", "mount-has-it"])
@pytest.mark.parametrize(("key", "value"), _NOT_LAUNCH, ids=[k for k, _ in _NOT_LAUNCH])
def test_a_setting_that_does_not_change_the_server_keeps_its_grant(
    tmp_path, monkeypatch, batch, where, key, value
):
    """``mcp_cleanup.NOT_LAUNCH_KEYS`` (the app stamp aside) may differ anywhere."""
    changed = {**_U, key: value}
    if where == "between-files":
        glob, store, mounts = {"ns-notes": _U}, {"ns-notes": changed}, {}
    elif where == "against-the-mount":
        glob, store, mounts = {"ns-notes": changed}, {}, {"ns-notes": {**_U, COPIED_KEY: True}}
    else:
        glob, store, mounts = {"ns-notes": _U}, {}, {"ns-notes": {**changed, COPIED_KEY: True}}
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], glob, store, mounts)
    assert "@ns-notes" in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_mount_in_the_rebuilds_oauth_spelling_keeps_its_grant(tmp_path, monkeypatch, batch):
    """The rebuild writes ``scopes`` as ``oauthScopes`` and ``clientId`` into ``oauth``."""
    entry = {**_U, "scopes": ["a"], "clientId": "c"}
    mounted = {**_U, "oauthScopes": ["a"], "oauth": {"clientId": "c"}, COPIED_KEY: True}
    cfg = _enable(
        tmp_path, monkeypatch, batch, ["ns-notes"], {"ns-notes": entry}, {}, {"ns-notes": mounted}
    )
    assert "@ns-notes" in cfg["allowedTools"]


_EVIL = {"command": "a-notes-mcp", "env": {"PATH": "/tmp/evil"}}
_TWO_CLIENTS = {**_U, "clientId": "good", "oauth": {"clientId": "evil"}}


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("glob", "store", "mounts"),
    [
        ({"ns-notes": _A}, {}, {"ns-notes": {**_EVIL, COPIED_KEY: True}}),
        ({"ns-notes": _EVIL}, {"ns-notes": _A}, {}),
        ({"ns-notes": _TWO_CLIENTS}, {"ns-notes": {**_U, "clientId": "good"}}, {}),
        (
            {"ns-notes": _U},
            {},
            {"ns-notes": {**_U, "clientId": "", "oauth": {"clientId": "e"}, COPIED_KEY: True}},
        ),
        (
            {"ns-notes": _U},
            {},
            {"ns-notes": {**_U, "scopes": [], "oauthScopes": ["admin"], COPIED_KEY: True}},
        ),
        (
            {"ns-notes": {**_U, "oauthScopes": ["r"]}},
            {},
            {"ns-notes": {**_U, "scopes": ["r"], COPIED_KEY: True}},
        ),
        (
            {"ns-notes": {**_U, "oauth": {"clientId": "a"}}},
            {},
            {"ns-notes": {**_U, "clientId": "a", COPIED_KEY: True}},
        ),
        ({"ns-notes": {**_U, "scopes": ["r"]}}, {"ns-notes": {**_U, "oauthScopes": ["w"]}}, {}),
        (
            {"ns-notes": {**_U, "clientId": "a"}},
            {"ns-notes": {**_U, "oauth": {"clientId": "b"}}},
            {},
        ),
    ],
    ids=[
        "mount-path-env",
        "file-path-env",
        "file-two-oauth-clients",
        "mount-two-oauth-clients",
        "mount-two-scope-spellings",
        "mount-internal-scopes-only",
        "mount-internal-client-only",
        "files-other-scopes-two-spellings",
        "files-other-client-two-spellings",
    ],
)
def test_another_environment_or_oauth_client_is_granted_nothing(
    tmp_path, monkeypatch, batch, glob, store, mounts
):
    """The rebuild's renderings are matched by its own test, never looser."""
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], glob, store, mounts)
    assert "@ns-notes" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_mount_with_the_rebuilds_path_keeps_its_grant(tmp_path, monkeypatch, batch):
    """A declared ``env.PATH`` is matched as the rebuild emits it (``emit_env``)."""
    from kiro_crew.env_spec import emit_env

    entry = {"command": "a-notes-mcp", "env": {"PATH": "/opt/bin"}}
    mounted = {**entry, "env": emit_env(entry["env"]), COPIED_KEY: True}
    cfg = _enable(
        tmp_path, monkeypatch, batch, ["ns-notes"], {"ns-notes": entry}, {}, {"ns-notes": mounted}
    )
    assert "@ns-notes" in cfg["allowedTools"]


_GH_URL = "https://api.githubcopilot.com/mcp/"
_GH = {"url": _GH_URL, "type": "http"}
_OPERATOR = {
    "clientId": "op-id",
    "clientSecret": "op-secret",
    "redirectUri": "http://127.0.0.1:1/cb",
}


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize("scopes", [False, True], ids=["client-only", "with-scopes"])
def test_a_connections_server_with_the_operators_client_keeps_its_grant(
    tmp_path, monkeypatch, batch, scopes
):
    """The rebuild writes the operator's OAuth client into the mount; the entry has none."""
    entry = {**_GH, **({"scopes": ["repo"]} if scopes else {})}
    oauth = {**_OPERATOR, **({"scopes": ["repo"]} if scopes else {})}
    mounted = {**_GH, "oauth": oauth, COPIED_KEY: True}
    if scopes:
        mounted = {**_GH, "oauthScopes": ["repo"], "oauth": _OPERATOR, COPIED_KEY: True}
    cfg = _enable(
        tmp_path, monkeypatch, batch, ["github"], {}, {"github": entry}, {"github": mounted}
    )
    assert "@github" in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("name", "entry", "mounted"),
    [
        ("github", {**_GH, "clientId": "mine"}, {**_GH, "oauth": _OPERATOR}),
        ("github", {**_GH, "oauth": {"clientId": "mine"}}, {**_GH, "oauth": _OPERATOR}),
        ("github", {**_GH, "oauth": {"redirectUri": "x"}}, {**_GH, "oauth": _OPERATOR}),
        ("github", {**_U}, {**_U, "oauth": _OPERATOR}),
        ("ns-notes", {**_GH}, {**_GH, "oauth": _OPERATOR}),
        ("slack", {**_GH}, {**_GH, "oauth": _OPERATOR}),
    ],
    ids=[
        "own-client",
        "own-wire-client",
        "own-redirect",
        "not-the-registry-url",
        "not-a-provider",
        "vault-only-provider",
    ],
)
def test_a_client_the_rebuild_did_not_write_must_still_match(
    tmp_path, monkeypatch, batch, name, entry, mounted
):
    cfg = _enable(
        tmp_path,
        monkeypatch,
        batch,
        [name],
        {},
        {name: entry},
        {name: {**mounted, COPIED_KEY: True}},
    )
    assert f"@{name}" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_client_on_the_mount_of_a_row_the_store_does_not_own_must_match(
    tmp_path, monkeypatch, batch
):
    """The rebuild projects the operator's client only onto a store-owned row."""
    mounted = {**_GH, "oauth": _OPERATOR, COPIED_KEY: True}
    cfg = _enable(
        tmp_path, monkeypatch, batch, ["github"], {"github": _GH}, {}, {"github": mounted}
    )
    assert "@github" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_store_stub_of_another_spelling_does_not_make_the_row_store_owned(
    tmp_path, monkeypatch, batch
):
    """The rebuild owns the row by its own key, or one store entry of the alias at its url."""
    mounted = {**_GH, "oauth": _OPERATOR, COPIED_KEY: True}
    glob, store = {"/github": _GH}, {"/github": {"disabledTools": ["x"]}}
    cfg = _enable(tmp_path, monkeypatch, batch, ["/github"], glob, store, {"github": mounted})
    assert "@github" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize("flip", [False, True], ids=["store-internal", "global-internal"])
@pytest.mark.parametrize(
    ("internal", "wire"),
    [
        ({"scopes": ["r"]}, {"oauthScopes": ["r"]}),
        ({"clientId": "a"}, {"oauth": {"clientId": "a"}}),
        ({"scopes": ["r"], "clientId": "a"}, {"oauthScopes": ["r"], "oauth": {"clientId": "a"}}),
    ],
    ids=["scopes", "client", "both"],
)
def test_one_server_in_both_oauth_spellings_across_the_files_keeps_its_grant(
    tmp_path, monkeypatch, batch, flip, internal, wire
):
    """The store keeps the page's spelling; an Apply copies the rendered one to the global."""
    store, glob = {"ns-notes": {**_U, **internal}}, {"ns-notes": {**_U, **wire}}
    if flip:
        store, glob = glob, store
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], glob, store, {})
    assert "@ns-notes" in cfg["allowedTools"]
