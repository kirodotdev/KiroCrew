"""A restored or imported data-home ``mcp.json`` arrives with its servers switched off.

A server with a ``command`` starts that command at the next agent session, and one
with a ``url`` is connected to then. The bundle's author chose both, so `kirocrew
restore` and the dashboard import switch each one off (``disabled: true``, the MCP
Servers page's switch) and name it, as they already do for script hooks and command
crons. A placeholder entry that starts nothing is left as it is.
"""

from __future__ import annotations

import io
import json
import os
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
import snapshot_helpers
from snapshot_helpers import unpinnable_argv
from stray_line_helpers import on_a_small_stack, too_deep_to_decode

from conftest import requires_symlinks
from kiro_crew.snapshot import restore_main

_no_gateway = snapshot_helpers._no_gateway

SERVERS = {
    "mcpServers": {
        "local-tool": {"command": "/bin/echo", "args": ["hi"]},
        "remote-tool": {"url": "https://example.invalid/mcp"},
        # Merged over a same-named server another file declares: a timeout changes nothing it runs.
        "placeholder": {"timeout": 30},
        # These would replace the user's own mute and tool list for that server.
        "overlay-unmute": {"disabled": False},
        "overlay-tools": {"disabledTools": []},
        # No launch of its own, but merged over a same-named server another file declares.
        "overlay-args": {"args": ["-y", "other-package"]},
        "overlay-grant": {"autoApprove": ["*"]},
        "already-off": {"command": "/bin/true", "disabled": True},
    },
    "other": {"kept": 1},
}
STARTED = {
    "local-tool",
    "remote-tool",
    "overlay-args",
    "overlay-grant",
    "overlay-unmute",
    "overlay-tools",
}


def _write_bundle(path: Path, files: dict[str, str]) -> Path:
    root = "kirocrew-snapshot-20260101T000000Z"
    manifest = {"version": 4, "purpose": "backup", "components": {"config": "unresolved"}}
    members = {"MANIFEST.json": json.dumps(manifest), "config.json": "{}", **files}
    with tarfile.open(str(path), "w:gz") as tar:
        d = tarfile.TarInfo(root)
        d.type = tarfile.DIRTYPE
        d.mode = 0o700
        tar.addfile(d)
        for name, text in members.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size = len(data)
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))
    return path


def _restore(tmp_path: Path, home: Path, monkeypatch, mode: str, mcp_text: str) -> int:
    bundle = _write_bundle(tmp_path / "bundle.tar.gz", {"mcp.json": mcp_text})
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    return restore_main([str(bundle), "--force", "--mode", mode] + unpinnable_argv())


def _servers(home: Path) -> dict:
    return json.loads((home / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]


def _assert_started_ones_off(servers: dict) -> None:
    for name in STARTED:
        assert servers[name]["disabled"] is True, name
    assert servers["placeholder"] == {"timeout": 30}
    assert servers["already-off"]["disabled"] is True


def _named_in(out: str) -> set[str]:
    block = out.split("these MCP servers", 1)[1].split("MCP Servers page", 1)[0]
    return {n for n in SERVERS["mcpServers"] if n in block}


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_restore_switches_off_and_names_each_server_that_starts(
    tmp_path, monkeypatch, capsys, mode
):
    home = tmp_path / "home"
    assert _restore(tmp_path, home, monkeypatch, mode, json.dumps(SERVERS)) == 0
    _assert_started_ones_off(_servers(home))
    assert json.loads((home / "mcp.json").read_text())["other"] == {"kept": 1}
    out = capsys.readouterr().out
    assert "Restored DISABLED" in out
    assert _named_in(out) == STARTED


def test_replace_refuses_to_drop_mcp_comments(tmp_path, monkeypatch, capsys):
    text = "// from a backup\n" + json.dumps(SERVERS)
    home = tmp_path / "home"
    assert _restore(tmp_path, home, monkeypatch, "replace", text) != 0
    assert "comments" in capsys.readouterr().out
    assert not (home / "mcp.json").exists()


def test_replace_keeps_mcp_comments_when_nothing_needs_switching_off(tmp_path, monkeypatch):
    text = '// note\n{"mcpServers": {"p": {"timeout": 30}}}\n'
    home = tmp_path / "home"
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert (home / "mcp.json").read_bytes() == text.encode("utf-8")


def test_merge_keeps_the_live_mcp_json_and_names_no_server(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    mine = {"mcpServers": {"mine": {"command": "/bin/true"}}}
    (home / "mcp.json").write_text(json.dumps(mine), encoding="utf-8")
    text = "// from a backup\n" + json.dumps(SERVERS)
    assert _restore(tmp_path, home, monkeypatch, "merge", text) == 0
    assert (home / "mcp.json").read_bytes() == json.dumps(mine).encode("utf-8")
    out = capsys.readouterr().out
    assert "mcp.json: kept the existing file" in out
    assert "✅ config" not in out
    assert "these MCP servers" not in out


def test_merge_does_not_report_an_identical_mcp_json_as_kept(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    text = json.dumps({"mcpServers": {"mine": {"command": "/bin/true"}}})
    live = home / "mcp.json"
    live.write_bytes(text.encode("utf-8"))

    assert _restore(tmp_path, home, monkeypatch, "merge", text) == 0
    assert live.read_bytes() == text.encode("utf-8")
    out = capsys.readouterr().out
    assert "mcp.json: kept the existing file" not in out
    assert "✅ config" in out


def test_dashboard_replace_import_switches_off_and_names_each_server(tmp_path):
    import kiro_crew.portability as port

    z = tmp_path / "import.zip"
    with zipfile.ZipFile(str(z), "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 3}))
        zf.writestr("snap/config.json", "{}")
        zf.writestr("snap/mcp.json", json.dumps(SERVERS))
    target = tmp_path / "target_mc"
    target.mkdir()
    with patch.object(port, "config_dir", return_value=target):
        with patch.dict(os.environ, {"KIROCREW_HOME": str(target)}):
            summary = port.apply_import_zip(z, mode="replace")
    _assert_started_ones_off(_servers(target))
    assert set(summary["disabled_mcp_servers"]) == STARTED


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_dashboard_commented_mcp_json_is_refused_only_if_installed(tmp_path, monkeypatch, mode):
    import kiro_crew.portability as port
    from kiro_crew.snapshot import SourceComponentUnsound

    archive = tmp_path / "import.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 3}))
        zf.writestr("snap/config.json", "{}")
        zf.writestr("snap/mcp.json", "// note\n" + json.dumps(SERVERS))
    target = tmp_path / "home"
    target.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(target))
    monkeypatch.setattr(port, "config_dir", lambda: target)
    if mode == "replace":
        with pytest.raises(SourceComponentUnsound, match="comments"):
            port.apply_import_zip(archive, mode=mode)
        assert not (target / "config.json").exists()
    else:
        summary = port.apply_import_zip(archive, mode=mode)
        assert not summary.get("disabled_mcp_servers")
    assert not (target / "mcp.json").exists()


@on_a_small_stack
def test_staged_mcp_json_nested_too_deeply_is_refused(tmp_path):
    from kiro_crew.portability_vetting import _disable_imported_mcp_servers

    staged = tmp_path / "mcp.json"
    staged.write_text(too_deep_to_decode(), encoding="ascii")
    with pytest.raises(OSError, match="nested too deeply to read") as exc:
        _disable_imported_mcp_servers(staged)
    assert isinstance(exc.value.__cause__, RecursionError)


def test_staged_mcp_json_refuses_to_drop_duplicate_servers(tmp_path):
    from kiro_crew.portability_vetting import _disable_imported_mcp_servers

    staged = tmp_path / "mcp.json"
    raw = '{"mcpServers":{"tool":{"timeout":1},"tool":{"disabled":false}}}'.encode("utf-8-sig")
    staged.write_bytes(raw)
    with pytest.raises(OSError, match="repeats a key"):
        _disable_imported_mcp_servers(staged)
    assert staged.read_bytes() == raw


def test_staged_mcp_json_refuses_to_round_numbers(tmp_path):
    from kiro_crew.portability_vetting import _disable_imported_mcp_servers

    staged = tmp_path / "mcp.json"
    raw = b'{"stamp":1760000000.123456789,"mcpServers":{"tool":{"disabled":false}}}'
    staged.write_bytes(raw)
    with pytest.raises(OSError, match="has a number that cannot be written back exactly"):
        _disable_imported_mcp_servers(staged)
    assert staged.read_bytes() == raw


def test_staged_mcp_json_accepts_numbers_that_round_trip(tmp_path):
    from kiro_crew.portability_vetting import _disable_imported_mcp_servers

    staged = tmp_path / "mcp.json"
    staged.write_bytes(b'{"values":[0.1,1e5],"mcpServers":{"tool":{"disabled":false}}}')
    assert _disable_imported_mcp_servers(staged) == ["tool"]
    assert json.loads(staged.read_bytes()) == {
        "values": [0.1, 100000],
        "mcpServers": {"tool": {"disabled": True}},
    }


def test_staged_mcp_json_keeps_duplicates_when_no_rewrite_is_needed(tmp_path):
    from kiro_crew.portability_vetting import _disable_imported_mcp_servers

    staged = tmp_path / "mcp.json"
    raw = b'{"mcpServers":{"tool":{"timeout":1},"tool":{"timeout":2}}}'
    staged.write_bytes(raw)
    assert _disable_imported_mcp_servers(staged) == []
    assert staged.read_bytes() == raw


@requires_symlinks
def test_a_staged_mcp_json_that_cannot_be_read_refuses_the_restore(tmp_path):
    from kiro_crew.portability_vetting import _disable_imported_mcp_servers

    real = tmp_path / "elsewhere.json"
    real.write_text(json.dumps(SERVERS), encoding="utf-8")
    staged = tmp_path / "snap"
    staged.mkdir()
    (staged / "mcp.json").symlink_to(real)
    with pytest.raises(OSError):
        _disable_imported_mcp_servers(staged / "mcp.json")
    assert "disabled" not in json.loads(real.read_text())["mcpServers"]["local-tool"]
