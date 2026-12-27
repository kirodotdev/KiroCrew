"""The MCP page grants a server only when the mount under its name is that row's own.

Turning a server on from the MCP page writes ``@<alias>`` into ``allowedTools``. The
grant goes to whatever the agent spec mounts under that alias, so it is written only
when that mount provably came from the row's own config entry: exactly one config key
maps to the alias, no ``-<n>`` sibling shares the alias family, and the mount is
absent (the enable path copies the row's entry in) or an unstamped copy of a config
file (``COPIED_KEY``). Every other way two servers can share a name mounts the row
without the grant, on the single and the batch path alike.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.dashboard.handlers.mcp as mcp_mod
from kiro_crew.mcp_provenance import COPIED_KEY, SOURCE_KEY

_A = {"command": "a-notes-mcp"}
_B = {"command": "b-notes-mcp"}
_C = {"command": "c-notes-mcp"}


def _enable(tmp_path: Path, monkeypatch, batch: bool, row: str, glob, store, mounts) -> dict:
    agent_cfg = tmp_path / "kirocrew.json"
    mcp_json = tmp_path / "mcp.json"
    crew = tmp_path / "crew" / "mcp.json"
    crew.parent.mkdir()
    agent_cfg.write_text(json.dumps({"mcpServers": mounts, "tools": [], "allowedTools": []}))
    mcp_json.write_text(json.dumps({"mcpServers": glob}))
    crew.write_text(json.dumps({"mcpServers": store}))
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", crew)
    monkeypatch.setattr(mcp_mod, "may_skip_gate_now", lambda _ref: True)
    with (
        patch("kiro_crew.dashboard.handlers.mcp._GLOBAL_MCP_JSON", mcp_json),
        patch(
            "kiro_crew.dashboard.handlers.agents._installed_agent_config", return_value=agent_cfg
        ),
    ):
        if batch:
            mcp_mod._sync_mcp_to_agent_batch([row], enabled=True)
        else:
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
    ],
)
def test_a_row_whose_mount_is_not_provably_its_own_is_granted_nothing(
    tmp_path, monkeypatch, batch, row, glob, store, mounts
):
    cfg = _enable(tmp_path, monkeypatch, batch, row, glob, store, mounts)
    assert f"@{row}" in cfg["tools"]
    assert f"@{row}" not in cfg["allowedTools"]


@pytest.mark.parametrize("batch", [False, True], ids=["one", "all"])
@pytest.mark.parametrize(
    ("glob", "store", "mounts"),
    [
        ({"ns-notes": _A}, {}, {}),
        ({"ns/notes": _A}, {}, {}),
        ({"ns-notes": _A}, {}, {"ns-notes": {"command": "/usr/bin/a-notes-mcp", COPIED_KEY: True}}),
        ({"ns/notes": _A}, {}, {"ns-notes": {**_A, COPIED_KEY: True}}),
        ({}, {"ns-notes": _A}, {"ns-notes": {**_A, COPIED_KEY: True}}),
    ],
    ids=["copied-in-now", "slashed-copied-in-now", "global-copy", "slashed-copy", "store-copy"],
)
def test_a_row_whose_mount_is_its_own_copy_is_granted(
    tmp_path, monkeypatch, batch, glob, store, mounts
):
    cfg = _enable(tmp_path, monkeypatch, batch, "ns-notes", glob, store, mounts)
    assert "@ns-notes" in cfg["allowedTools"]
