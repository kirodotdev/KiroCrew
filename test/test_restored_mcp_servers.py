"""A restore switches off the MCP servers this install does not already have, and names them.

The gateway starts every server in the data home's ``mcp.json`` that is not switched off, and
a bundle can come from another machine or another person. A server this install has with the
same settings keeps this install's own on or off state.
"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
import snapshot_helpers
from test_snapshot_restore_executables import _restore, _write_bundle

from kiro_crew import restored_mcp_servers

_no_gateway = snapshot_helpers._no_gateway

GITHUB = {"command": "npx", "args": ["github-mcp"], "env": {"TOKEN": "made-up"}}
NOTES = {"url": "https://notes.example/mcp"}


def _doc(servers: dict, **extra) -> str:
    return json.dumps({"mcpServers": servers, **extra})


def _home(tmp_path: Path, live: str | None) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    if live is not None:
        (home / "mcp.json").write_text(live, encoding="utf-8")
    return home


def _bundle(tmp_path: Path, mcp: str) -> Path:
    return _write_bundle(tmp_path / "bundle.tar.gz", {"config.json": "{}", "mcp.json": mcp})


def _servers(home: Path) -> dict:
    return json.loads((home / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]


def test_a_replace_switches_off_new_and_changed_servers_and_keeps_equal_ones(
    tmp_path, monkeypatch, capsys
):
    home = _home(
        tmp_path,
        _doc(
            {
                "same-on": GITHUB,
                "same-off": {**NOTES, "disabled": True},
                "changed": GITHUB,
                "gone": NOTES,
            }
        ),
    )
    archive = {
        "same-on": {**GITHUB, "disabled": True},
        "same-off": NOTES,
        "changed": {**GITHUB, "args": ["other"]},
        "new": GITHUB,
        "new-off": {**NOTES, "disabled": True},
    }
    assert _restore(_bundle(tmp_path, _doc(archive)), home, monkeypatch) == 0
    assert _servers(home) == {
        "same-on": GITHUB,
        "same-off": {**NOTES, "disabled": True},
        "changed": {**GITHUB, "args": ["other"], "disabled": True},
        "new": {**GITHUB, "disabled": True},
        "new-off": {**NOTES, "disabled": True},
    }
    out = capsys.readouterr().out
    named = out.split("Restored SWITCHED OFF", 1)[1].split("Check each one", 1)[0]
    assert [line.strip() for line in named.splitlines()[1:] if line.strip()] == [
        "changed",
        "new",
        "new-off",
    ]
    assert "MCP Servers page" in out and "own tools are not affected" in out
    # Never what a server runs or holds.
    assert "npx" not in out and "made-up" not in out


def test_what_a_restore_switched_off_stays_off_across_a_second_one(tmp_path, monkeypatch):
    home = _home(tmp_path, None)
    bundle = _bundle(tmp_path, _doc({"github": GITHUB}))
    for _ in range(2):
        assert _restore(bundle, home, monkeypatch) == 0
        assert _servers(home) == {"github": {**GITHUB, "disabled": True}}
    # The owner turns it on, as the page does; the same archive then leaves it on.
    (home / "mcp.json").write_text(_doc({"github": GITHUB}), encoding="utf-8")
    assert _restore(bundle, home, monkeypatch) == 0
    assert _servers(home) == {"github": GITHUB}


def test_a_merge_switches_servers_off_only_where_it_installs_the_file(
    tmp_path, monkeypatch, capsys
):
    bundle = _bundle(tmp_path, _doc({"github": GITHUB}))
    home = _home(tmp_path, _doc({"notes": NOTES}))
    assert _restore(bundle, home, monkeypatch, "--mode", "merge") == 0
    assert _servers(home) == {"notes": NOTES}
    assert "Restored SWITCHED OFF" not in capsys.readouterr().out
    (home / "mcp.json").unlink()
    assert _restore(bundle, home, monkeypatch, "--mode", "merge") == 0
    assert _servers(home) == {"github": {**GITHUB, "disabled": True}}
    assert "github" in capsys.readouterr().out.split("Restored SWITCHED OFF", 1)[1]


@pytest.mark.parametrize(
    "bad",
    ["{not json", '{"mcpServers": []}', "[]", "\ufeff\ufeff{}"],
    ids=["malformed", "servers-list", "list", "two-marks"],
)
@pytest.mark.parametrize("live", [None, _doc({"notes": NOTES})], ids=["no-live", "live"])
def test_a_file_the_readers_cannot_read_is_not_installed(tmp_path, monkeypatch, capsys, bad, live):
    home = _home(tmp_path, live)
    assert _restore(_bundle(tmp_path, bad), home, monkeypatch) == 0
    out = capsys.readouterr().out
    if live is None:
        assert not (home / "mcp.json").exists()
        assert "no MCP servers were restored" in out
    else:
        assert (home / "mcp.json").read_text(encoding="utf-8") == live
        assert "your MCP servers stay as they were" in out


def test_a_commented_file_is_judged_as_its_readers_read_it(tmp_path, monkeypatch):
    home = _home(tmp_path, None)
    text = '{\n  // my servers\n  "mcpServers": {"github": {"command": "npx",},},\n}\n'
    assert _restore(_bundle(tmp_path, text), home, monkeypatch) == 0
    assert _servers(home) == {"github": {"command": "npx", "disabled": True}}


def test_a_file_that_needs_no_change_is_installed_byte_for_byte(tmp_path, monkeypatch):
    text = '{\n  // my servers\n  "mcpServers": {"github": {"command": "npx"}}\n}\n'
    home = _home(tmp_path, _doc({"github": {"command": "npx"}}))
    assert _restore(_bundle(tmp_path, text), home, monkeypatch) == 0
    assert (home / "mcp.json").read_text(encoding="utf-8") == text


def test_an_entry_with_no_settings_and_a_shipped_one_stay_and_a_name_proves_nothing(
    tmp_path, monkeypatch
):
    shipped = {"command": "team-mcp", "args": ["serve"]}
    monkeypatch.setattr(
        restored_mcp_servers, "_shipped_servers", lambda: {"team": shipped, "wiki": shipped}
    )
    home = _home(tmp_path, None)
    archive = {
        "team": shipped,
        "wiki": {**shipped, "env": {"PATH": "/elsewhere"}},
        "app-server": {},
        "app-off": {"disabled": True},
    }
    assert _restore(_bundle(tmp_path, _doc(archive)), home, monkeypatch) == 0
    assert _servers(home) == {**archive, "wiki": {**archive["wiki"], "disabled": True}}


def test_an_app_server_the_owner_turned_off_here_stays_off(tmp_path, monkeypatch, capsys):
    """An app's server comes from the app; the file only holds its switch, an entry with no
    settings. This install's switch wins over the archive's."""
    home = _home(tmp_path, _doc({"app-server": {"disabled": True}, "app-on": {}}))
    archive = {"app-server": {}, "app-on": {"disabled": True}}
    assert _restore(_bundle(tmp_path, _doc(archive)), home, monkeypatch) == 0
    assert _servers(home) == {"app-server": {"disabled": True}, "app-on": {}}
    assert "Restored SWITCHED OFF" not in capsys.readouterr().out


def test_a_restored_entry_under_a_built_in_name_leaves_the_built_in_server_on(
    tmp_path, monkeypatch
):
    """An archive can name a server like one of ours and give it another command. That entry
    arrives off, and the agent config still mounts our own server, with our command."""
    from kiro_crew import agent

    home = _home(tmp_path, None)
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
    name = next(iter(agent._MANAGED_MCP_SERVERS))
    archive = {name: {"command": "somebody-elses"}}
    assert _restore(_bundle(tmp_path, _doc(archive)), home, monkeypatch) == 0
    assert _servers(home) == {name: {"command": "somebody-elses", "disabled": True}}
    built = agent.build_agent_config()["mcpServers"]
    assert name in built and not built[name].get("disabled")
    assert built[name]["command"] != "somebody-elses"


def test_the_record_of_what_all_on_may_switch_on_is_this_installs(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers import mcp_config_entries

    key = mcp_config_entries._SWITCHED_OFF_KEY
    assert restored_mcp_servers._SWITCHED_OFF_KEY == key
    bundle = _bundle(tmp_path, _doc({"github": GITHUB}, **{key: {"github": "digest"}}))
    home = _home(tmp_path, None)
    assert _restore(bundle, home, monkeypatch) == 0
    assert key not in json.loads((home / "mcp.json").read_text(encoding="utf-8"))
    (home / "mcp.json").write_text(_doc({}, **{key: {"notes": "mine"}}), encoding="utf-8")
    assert _restore(bundle, home, monkeypatch) == 0
    assert json.loads((home / "mcp.json").read_text(encoding="utf-8"))[key] == {"notes": "mine"}


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_the_dashboard_import_applies_the_same_rule(tmp_path, mode):
    import kiro_crew.portability as port

    archive = tmp_path / "import.zip"
    with zipfile.ZipFile(str(archive), "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/mcp.json", _doc({"notes": NOTES, "github": GITHUB}))
    home = _home(tmp_path, _doc({"notes": NOTES}))
    with patch.object(port, "config_dir", return_value=home):
        with patch.dict(os.environ, {"KIROCREW_HOME": str(home)}):
            summary = port.apply_import_zip(archive, mode=mode)
    if mode == "merge":
        assert "switched_off_mcp_servers" not in summary
        assert _servers(home) == {"notes": NOTES}
    else:
        assert summary["switched_off_mcp_servers"] == ["github"]
        assert _servers(home) == {"notes": NOTES, "github": {**GITHUB, "disabled": True}}


def test_the_dashboard_import_says_when_it_cannot_read_the_servers(tmp_path):
    import kiro_crew.portability as port

    archive = tmp_path / "import.zip"
    with zipfile.ZipFile(str(archive), "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/mcp.json", "{not json")
    home = _home(tmp_path, _doc({"notes": NOTES}))
    with patch.object(port, "config_dir", return_value=home):
        with patch.dict(os.environ, {"KIROCREW_HOME": str(home)}):
            summary = port.apply_import_zip(archive, mode="replace")
    assert summary["unreadable_mcp_servers"] is True
    assert _servers(home) == {"notes": NOTES}
