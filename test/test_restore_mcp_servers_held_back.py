"""A restored or imported data-home ``mcp.json`` arrives with its servers switched off.

A server with a ``command`` starts that command at the next agent session, and one
with a ``url`` is connected to then. The bundle's author chose both, so `kirocrew
restore` and the dashboard import switch each one off (``disabled: true``, the MCP
Servers page's switch) and name it, as they already do for script hooks and command
crons. A placeholder entry that starts nothing is left as it is.
"""

from __future__ import annotations

import contextlib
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
from kiro_crew import snapshot as snap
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


def _live(tmp_path: Path, servers: dict, **other: object) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    doc = {"mcpServers": servers, **other}
    (home / "mcp.json").write_text(json.dumps(doc), encoding="utf-8")
    return home


def test_replace_keeps_a_server_that_is_already_here_unchanged_as_it_is(
    tmp_path, monkeypatch, capsys
):
    """This install's on or off state wins for a server with equal settings; one with any
    other setting is switched off and named, whatever its name says."""
    npx = {"command": "npx", "args": ["notes"], "env": {"TOKEN": "made-up"}}
    mine = {
        "same-on": npx,
        "same-off": {**npx, "disabled": True},
        "app-off": {"disabled": True},
        "changed": npx,
        "gone": npx,
    }
    archive = {
        "same-on": {**npx, "disabled": True},
        "same-off": npx,
        "app-off": {},
        "changed": {**npx, "env": {"TOKEN": "another"}},
        "new": npx,
    }
    home = _live(tmp_path, mine)
    text = json.dumps({"mcpServers": archive})
    for _ in range(2):  # what the first restore switched off stays off in the second
        assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
        assert _servers(home) == {
            "same-on": npx,
            "same-off": {**npx, "disabled": True},
            "app-off": {"disabled": True},
            "changed": {**archive["changed"], "disabled": True},
            "new": {**npx, "disabled": True},
        }
        out = capsys.readouterr().out
        assert _left_on(out) == ["same-on"]
        if "Restored DISABLED" in out:
            named = out.split("Restored DISABLED", 1)[1].split("Check each one", 1)[0]
            names = [line.strip() for line in named.splitlines() if line.startswith("     ")]
            assert names == ["changed", "new"]
    assert "Restored DISABLED" not in out, "the second restore switches nothing off"


def test_replace_of_an_unchanged_commented_mcp_json_is_not_refused(tmp_path, monkeypatch):
    home = _live(tmp_path, {"notes": {"command": "npx"}})
    text = '// mine\n{"mcpServers": {"notes": {"command": "npx"}}}\n'
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert (home / "mcp.json").read_bytes() == text.encode("utf-8")


def test_the_record_all_on_reads_stays_this_installs(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers.mcp_config_entries import _SWITCHED_OFF_KEY

    text = json.dumps({"mcpServers": {}, _SWITCHED_OFF_KEY: {"theirs": "digest"}})
    home = _live(tmp_path, {}, **{_SWITCHED_OFF_KEY: {"mine": "digest"}})
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert json.loads((home / "mcp.json").read_text())[_SWITCHED_OFF_KEY] == {"mine": "digest"}
    (home / "mcp.json").unlink()
    assert _restore(tmp_path, home, monkeypatch, "merge", text) == 0
    assert _SWITCHED_OFF_KEY not in json.loads((home / "mcp.json").read_text())


def test_a_commented_mcp_json_is_not_refused_for_its_own_record(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers.mcp_config_entries import _SWITCHED_OFF_KEY

    entry = {"notes": {"command": "npx", "disabled": True}}
    home = _live(tmp_path, entry)
    text = "// mine\n" + json.dumps({"mcpServers": entry, _SWITCHED_OFF_KEY: {"notes": "digest"}})
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert (home / "mcp.json").read_bytes() == text.encode("utf-8")


def test_a_server_off_in_a_commented_backup_and_on_here_stays_off_and_is_named(
    tmp_path, monkeypatch, capsys
):
    home = _live(tmp_path, {"notes": {"command": "npx"}})
    text = '// mine\n{"mcpServers": {"notes": {"command": "npx", "disabled": true}}}\n'
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert (home / "mcp.json").read_bytes() == text.encode("utf-8")
    assert "     notes\n" in capsys.readouterr().out


def test_a_server_the_backup_turns_off_is_named_though_it_has_other_settings(
    tmp_path, monkeypatch, capsys
):
    home = _live(tmp_path, {"on": {"command": "a"}, "off": {"command": "a", "disabled": True}})
    theirs = {"command": "b", "disabled": True}
    text = json.dumps({"mcpServers": {"on": theirs, "off": theirs}})
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert _servers(home) == {"on": theirs, "off": theirs}
    out = capsys.readouterr().out
    assert "     on\n" in out and "     off\n" not in out


def test_a_server_on_in_a_commented_backup_and_off_here_refuses_the_restore(tmp_path, monkeypatch):
    home = _live(tmp_path, {"notes": {"command": "npx", "disabled": True}})
    before = (home / "mcp.json").read_bytes()
    text = '// mine\n{"mcpServers": {"notes": {"command": "npx"}}}\n'
    assert _restore(tmp_path, home, monkeypatch, "replace", text) != 0
    assert (home / "mcp.json").read_bytes() == before


@pytest.mark.parametrize("off", [0, "false", None])
def test_an_odd_off_value_here_keeps_the_server_off(tmp_path, monkeypatch, off):
    """The launch reads anything but false as off, and Python calls 0 and False equal."""
    home = _live(tmp_path, {"notes": {"command": "npx", "disabled": off}})
    text = json.dumps({"mcpServers": {"notes": {"command": "npx", "disabled": False}}})
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert _servers(home)["notes"]["disabled"] is True


def test_a_live_file_nested_too_deeply_does_not_stop_the_restore(tmp_path, monkeypatch):
    home = _live(tmp_path, {})
    (home / "mcp.json").write_text("[" * 20000 + "]" * 20000, encoding="utf-8")
    text = json.dumps({"mcpServers": {"notes": {"command": "npx"}}})
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert _servers(home)["notes"]["disabled"] is True


def _left_on(out: str) -> list[str]:
    """The names the restore printed as still on."""
    if "Still ON" not in out:
        return []
    lines = out.split("Still ON", 1)[1].splitlines()[1:]
    return [line.strip() for line in lines if line.startswith("     ")]


def test_a_server_that_stays_on_is_named_with_the_risk_of_a_replaced_file(
    tmp_path, monkeypatch, capsys
):
    """Equal settings keep the switch also for a server that runs a file the restore
    replaces, so the result says that. One that is off or starts nothing is not named."""
    script = {"command": "python3", "args": [(tmp_path / "home" / "workspace" / "t.py").as_posix()]}
    mine = {
        "script": script,
        "off-in-backup": {"url": "https://example.com/mcp"},
        "off": {**script, "disabled": True},
        "timeout-only": {"timeout": 5, "disabled": False},
    }
    archive = {**mine, "off-in-backup": {**mine["off-in-backup"], "disabled": True}, "new": script}
    home = _live(tmp_path, mine)
    text = json.dumps({"mcpServers": archive})
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert _servers(home) == {**mine, "new": {**script, "disabled": True}}
    out = capsys.readouterr().out
    assert _left_on(out) == ["script", "off-in-backup"]
    assert "may have replaced a file" in out


def test_a_commented_backup_names_only_the_servers_that_are_on_after_it(
    tmp_path, monkeypatch, capsys
):
    home = _live(tmp_path, {"on": {"command": "npx"}, "off-in-backup": {"command": "npx"}})
    text = (
        '// mine\n{"mcpServers": {"on": {"command": "npx"}, '
        '"off-in-backup": {"command": "npx", "disabled": true}}}\n'
    )
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert _left_on(capsys.readouterr().out) == ["on"]


def test_a_server_that_is_off_under_another_spelling_of_its_name_stays_off(
    tmp_path, monkeypatch, capsys
):
    """The runtime reads both spellings as one server, and the backup lacks the second."""
    launch = {"command": "npx", "args": ["@playwright/mcp"]}
    home = _live(tmp_path, {"npm:@playwright/mcp": launch, "playwright-mcp": {"disabled": True}})
    text = json.dumps({"mcpServers": {"npm:@playwright/mcp": launch}})
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert _servers(home) == {"npm:@playwright/mcp": {**launch, "disabled": True}}
    assert _left_on(capsys.readouterr().out) == []


@pytest.fixture
def mcp_lock(monkeypatch):
    """The MCP writers' lock, as a list that is not empty while it is held."""
    import kiro_crew.dashboard.handlers.mcp as mcp_handlers

    held: list[bool] = []

    @contextlib.contextmanager
    def lock():
        held.append(True)
        yield
        held.pop()

    monkeypatch.setattr(mcp_handlers, "_get_mcp_lock_sync", lock)
    return held


def _watch(monkeypatch, held: list[bool], owner, name: str, seen: list[tuple[str, bool]]) -> None:
    real = getattr(owner, name)

    def call(*args, **kwargs):
        seen.append((name, bool(held)))
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, call)


@pytest.mark.parametrize("dashboard", [True, False])
def test_a_replace_holds_the_mcp_lock_from_the_comparison_to_the_swap(
    tmp_path, monkeypatch, mcp_lock, dashboard
):
    """A server that somebody switches off in between would come back on."""
    import kiro_crew.portability as port

    npx = {"command": "npx"}
    home = _live(tmp_path, {"on": npx})
    seen: list[tuple[str, bool]] = []
    _watch(monkeypatch, mcp_lock, port, "_disable_imported_mcp_servers", seen)
    _watch(monkeypatch, mcp_lock, port if dashboard else snap, "_do_replace", seen)
    text = json.dumps({"mcpServers": {"on": npx}})
    if dashboard:
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setattr(port, "config_dir", lambda: home)
        archive = tmp_path / "import.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("snap/MANIFEST.json", json.dumps({"version": 3}))
            zf.writestr("snap/config.json", "{}")
            zf.writestr("snap/mcp.json", text)
        port.apply_import_zip(archive, mode="replace")
    else:
        assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert seen == [("_disable_imported_mcp_servers", True), ("_do_replace", True)]
    assert mcp_lock == []


def test_a_bundle_without_mcp_servers_needs_no_lock(tmp_path, mcp_lock):
    from kiro_crew.portability_vetting import _hold_mcp_writers

    with contextlib.ExitStack() as guard:
        _hold_mcp_writers(guard, tmp_path / "mcp.json")
        assert mcp_lock == []


def test_a_server_that_another_entry_of_the_backup_mutes_is_not_named_as_on(
    tmp_path, monkeypatch, capsys
):
    launch = {"command": "npx", "args": ["@playwright/mcp"]}
    home = _live(tmp_path, {"npm:@playwright/mcp": launch, "other": launch})
    archive = {"npm:@playwright/mcp": launch, "other": launch, "playwright-mcp": launch}
    text = json.dumps({"mcpServers": archive})
    assert _restore(tmp_path, home, monkeypatch, "replace", text) == 0
    assert _left_on(capsys.readouterr().out) == ["other"]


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


def test_dashboard_replace_import_keeps_a_server_that_is_already_here_unchanged(
    tmp_path, monkeypatch
):
    import kiro_crew.portability as port

    npx = {"command": "npx"}
    home = _live(tmp_path, {"on": npx, "off": {**npx, "disabled": True}})
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(port, "config_dir", lambda: home)
    archive = tmp_path / "import.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 3}))
        zf.writestr("snap/config.json", "{}")
        zf.writestr(
            "snap/mcp.json", json.dumps({"mcpServers": {n: npx for n in ("on", "off", "new")}})
        )
    summary = port.apply_import_zip(archive, mode="replace")
    off = {**npx, "disabled": True}
    assert _servers(home) == {"on": npx, "off": off, "new": off}
    assert summary["disabled_mcp_servers"] == ["new"]
    assert summary["mcp_servers_left_on"] == ["on"]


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
