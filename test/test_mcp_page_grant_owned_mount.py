"""The MCP page grants a server only onto the row's own copy of it.

Turning a server on from the MCP page writes ``@<alias>`` into ``allowedTools``,
which applies to whatever the agent spec mounts under that alias. The grant is
written only when every config file was read, exactly one key that installs a server
maps to the alias (a per-tool or mute stub does not count) with the same server in
every file holding it (every key equal, but for the rebuild's renderings and named
stamps and mutes), no other such key or mount is in the alias's ``-<n>`` family, and the
mount is absent (this enable copies the entry in) or Kiro Crew's ``COPIED_KEY`` copy
of that entry, still launching it. Every other case is mounted
without a new grant, so its tools ask, on the single and the batch path alike.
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
_RESOLVED = "/usr/local/bin/a-notes-mcp"
_UNREADABLE = object()
_MISSING = object()


def _resolver(monkeypatch) -> None:
    """The rebuild's resolver, answering ``a-notes-mcp`` with :data:`_RESOLVED`."""
    import kiro_crew.agent as spec_rebuild

    def resolve(cmd, env):
        return (_RESOLVED if cmd == "a-notes-mcp" else None), ""

    monkeypatch.setattr(spec_rebuild, "resolve_mcp_command", resolve)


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
        # An unstamped mount that launches what the entry declares is still not Kiro
        # Crew's copy of it.
        ("ns-notes", {"ns-notes": _A}, {}, {"ns-notes": _A}),
        ("ns-notes", {}, {"ns-notes": _A}, {"ns-notes": _A}),
        # Only a stub names the row: no config file installs the server.
        (
            "ns-notes",
            {"ns-notes": {"disabledTools": ["t"]}},
            {},
            {"ns-notes": {**_A, COPIED_KEY: True}},
        ),
        # A mount, not a config key, is the alias family neighbour, either way round.
        ("ns-notes", {"ns-notes": _A}, {}, {"ns-notes-2": _B}),
        ("ns-notes-2", {"ns-notes-2": _A}, {}, {"ns-notes": _B}),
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
        "unstamped-same-launch-global-row",
        "unstamped-same-launch-store-row",
        "stub-only-row",
        "mounted-suffixed-neighbour",
        "mounted-base-neighbour",
    ],
)
def test_a_row_whose_mount_is_not_its_own_copy_is_granted_nothing(
    tmp_path, monkeypatch, batch, row, glob, store, mounts
):
    cfg = _enable(tmp_path, monkeypatch, batch, [row], glob, store, mounts)
    assert f"@{row}" not in cfg["allowedTools"]


@pytest.mark.parametrize("order", [("notes", "notes-2"), ("notes-2", "notes")], ids=str)
@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_rows_of_one_alias_family_are_granted_nothing_in_either_order(
    tmp_path, monkeypatch, batch, order
):
    cfg = _enable(tmp_path, monkeypatch, batch, order, {"notes": _A, "notes-2": _B}, {}, {})
    assert set(cfg["mcpServers"]) == {"notes", "notes-2"}
    assert cfg["allowedTools"] == []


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
        {"command": _RESOLVED, COPIED_KEY: True},
    ],
    ids=["switched-off-copy", "resolved-command"],
)
def test_the_rows_own_earlier_copy_is_granted_again(tmp_path, monkeypatch, batch, mounted):
    _resolver(monkeypatch)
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


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
def test_a_store_row_with_no_global_file_keeps_its_own_copys_grant(tmp_path, monkeypatch, batch):
    """A missing global is a file read as empty, not an unreadable one."""
    mounts = {"ns-notes": {**_A, COPIED_KEY: True}}
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], _MISSING, {"ns-notes": _A}, mounts)
    assert "@ns-notes" in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("glob", "store"),
    [
        ({"ns-notes": {"disabledTools": ["t"]}}, {"ns-notes": _A}),
        ({"ns-notes": {}}, {"ns-notes": _A}),
        ({"ns-notes": {"disabled": True}}, {"ns-notes": _A}),
        ({"ns-notes": _A}, {"ns-notes": {**_A, "disabled": True}}),
        ({"ns-notes": _A}, {"ns-notes": {"disabledTools": ["t"]}}),
        ({"ns-notes": _A}, {"ns-notes": {**_A, "args": []}, "ns-notes-2": {}}),
        ({"ns-notes": _H}, {"ns-notes": {**_H, "args": [os.path.expandvars("${HOME}/notes")]}}),
    ],
    ids=[
        "per-tool-stub",
        "emptied-stub",
        "mute-stub",
        "store-copy-switched-off",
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
    mounts = {"ns-notes": {**glob["ns-notes"], COPIED_KEY: True, "disabled": True}}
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
    ("autoApprove", None, ["t"]),
    ("x-made-up", None, 1),
]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize("where", ["between-files", "against-the-mount"])
@pytest.mark.parametrize(("key", "mine", "other"), _KEYS, ids=[k for k, _, _ in _KEYS])
def test_any_other_key_that_differs_is_granted_nothing(
    tmp_path, monkeypatch, batch, where, key, mine, other
):
    """Default-deny: only the rebuild's renderings and named bookkeeping may differ."""
    entry = {**_U, key: mine} if mine is not None else dict(_U)
    changed = {**_U, key: other}
    if where == "between-files":
        glob, store, mounts = {"ns-notes": entry}, {"ns-notes": changed}, {}
    else:
        glob, store, mounts = {"ns-notes": entry}, {}, {"ns-notes": {**changed, COPIED_KEY: True}}
    cfg = _enable(tmp_path, monkeypatch, batch, ["ns-notes"], glob, store, mounts)
    assert "@ns-notes" not in cfg["allowedTools"]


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
        (
            {"ns-notes": _A},
            {},
            {"ns-notes": {"command": "/tmp/evil/a-notes-mcp", COPIED_KEY: True}},
        ),
        ({"ns-notes": {"command": "/tmp/evil/a-notes-mcp"}}, {"ns-notes": _A}, {}),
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
        ({"ns-notes": {**_U, "disabledTools": ["rm"]}}, {}, {"ns-notes": {**_U, COPIED_KEY: True}}),
        ({"ns-notes": {**_U, "disabledTools": ["rm"]}}, {"ns-notes": _U}, {}),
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
        ({"ns-notes": {**_U, "scopes": ["r"]}}, {"ns-notes": {**_U, "oauthScopes": ["r"]}}, {}),
        ({"ns-notes": _U}, {}, {"ns-notes": {**_U, "disabledTools": [{"x": 1}], COPIED_KEY: True}}),
        (
            {"ns-notes": {**_U, "disabledTools": ["a", 1]}},
            {"ns-notes": {**_U, "disabledTools": [1, "a"]}},
            {},
        ),
    ],
    ids=[
        "mount-path-env",
        "file-path-env",
        "mount-other-binary-same-name",
        "file-other-binary-same-name",
        "file-two-oauth-clients",
        "mount-two-oauth-clients",
        "mount-two-scope-spellings",
        "mount-turns-a-tool-back-on",
        "files-switch-off-different-tools",
        "mount-internal-scopes-only",
        "mount-internal-client-only",
        "files-two-scope-spellings",
        "mount-odd-tool-list",
        "files-odd-tool-lists",
    ],
)
def test_another_program_or_client_or_more_tools_is_granted_nothing(
    tmp_path, monkeypatch, batch, glob, store, mounts
):
    """The rebuild's renderings are matched as it renders them now, never looser."""
    _resolver(monkeypatch)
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
