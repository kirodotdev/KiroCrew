"""The diagnostics pickers find kiro-cli logs in the Windows ``kiro-log/logs/`` layout.

kiro-cli on Windows writes ``kiro-chat.log``, ``mcp.log`` and ``lsp.log`` under
``<TEMP>/kiro-log/logs/``, one level below the flat ``kiro-log/`` layout Linux
and macOS use, and Windows sets ``TEMP``/``TMP`` rather than ``TMPDIR``. kiro-cli
3.x also writes each process's logs to ``<kiro home>/logs/<stamp>-<pid>/``. The
pickers are pure path logic, so every case runs on every OS.
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from conftest import make_dir_link
from kiro_crew import agent_scratch, diagnostics, platform_compat, release_channel
from kiro_crew.config.paths import kiro_home

_NESTED = ("kiro-log", "logs")
_FOLDER = "20261114T000000000-1234"


def _write(path: Path, body: str = "kiro-cli trace line\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _windows_env(monkeypatch, temp: Path) -> None:
    """A Windows-shaped environment: ``TEMP``/``TMP`` set, ``TMPDIR`` unset.

    The Kiro home is a path beside ``temp`` that holds nothing until a case writes
    there, so the host's own kiro-cli 3.x logs under ``~/.kiro/logs`` never feed a case.
    """
    for key in ("XDG_RUNTIME_DIR", "TMPDIR", "KIRO_CHAT_LOG_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setenv("TMP", str(temp))
    monkeypatch.setenv("KIRO_HOME", str(temp.parent / "kiro-home"))
    # Keep the env-driven candidates real, but drop the fixed /tmp/kiro-log one so
    # a kiro-cli running on the test host never feeds its own logs into a case.
    host_tmp = Path("/tmp") / "kiro-log"
    real_dirs = diagnostics._kiro_log_dirs
    monkeypatch.setattr(
        diagnostics, "_kiro_log_dirs", lambda: [d for d in real_dirs() if d != host_tmp]
    )


def _isolate_bundle(monkeypatch, home: Path) -> None:
    """Point ``collect_bundle`` at a temp home, keeping the real log pickers."""
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("kiro_crew.diagnostics.config_dir", lambda: home)
    monkeypatch.setattr(agent_scratch, "config_dir", lambda: home)
    monkeypatch.setattr(diagnostics.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(diagnostics, "_macos_crash_reports", lambda: [])
    # memory.txt reads the real /proc and the real process family; keep it off the host.
    monkeypatch.setattr("kiro_crew.diag.memory_snapshot.render", lambda *a, **k: "")
    monkeypatch.setattr(diagnostics, "_kiro_cli_version", lambda: "kiro-cli 2.37.1")
    monkeypatch.setattr(release_channel, "distribution_version", lambda: None, raising=False)
    monkeypatch.setattr(release_channel, "recorded_channel", lambda: None, raising=False)


def _home_log(folder: str, name: str, body: str, mtime: int = 1_700_000_000) -> Path:
    """A log in kiro-cli 3.x's per-process folder under the pinned Kiro home."""
    log = _write(kiro_home() / "logs" / folder / name, body)
    os.utime(log, (mtime, mtime))
    return log


def test_host_chat_log_is_found_under_temp_logs(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    log = _write(temp.joinpath(*_NESTED, "kiro-chat.log"))

    assert diagnostics._kiro_cli_chat_log() == log


def test_flat_layout_wins_over_nested(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    flat = _write(temp / "kiro-log" / "kiro-chat.log")
    _write(temp.joinpath(*_NESTED, "kiro-chat.log"))

    assert diagnostics._kiro_cli_chat_log() == flat


def test_linked_logs_level_is_never_walked(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    off_tree = tmp_path / "off-tree"
    _write(off_tree / "kiro-chat.log", "OFFTREE\n")
    _write(off_tree / "mcp.log", "OFFTREE\n")
    (temp / "kiro-log").mkdir(parents=True)
    make_dir_link(temp.joinpath(*_NESTED), off_tree)

    assert diagnostics._kiro_log_levels(temp / "kiro-log") == [temp / "kiro-log"]
    # With the host /tmp candidate removed, the linked level is the only place a
    # log exists, so any picker that walked it would return a path.
    assert diagnostics._kiro_cli_chat_log() is None
    assert diagnostics._kiro_cli_extra_logs() == []
    assert "OFFTREE" not in diagnostics.read_kiro_cli_logs()


def test_linked_scratch_logs_level_is_never_walked(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _windows_env(monkeypatch, tmp_path / "temp")
    _isolate_bundle(monkeypatch, home)
    root = agent_scratch.scratch_root()
    off_tree = tmp_path / "off-tree"
    _write(off_tree / "kiro-chat.log", "OFFTREEscratch\n")
    (root / "agent-x" / "kiro-log").mkdir(parents=True)
    make_dir_link(root.joinpath("agent-x", *_NESTED), off_tree)

    assert diagnostics._scratch_kiro_chat_logs() == []
    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")
    with zipfile.ZipFile(r.zip_path) as z:
        assert not [n for n in z.namelist() if n.startswith("kiro-chat/")]
        assert b"OFFTREE" not in b"".join(z.read(n) for n in z.namelist())


def test_one_level_wins_for_mcp_and_lsp(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    flat_mcp = _write(temp / "kiro-log" / "mcp.log", "flat mcp\n")
    _write(temp.joinpath(*_NESTED, "lsp.log"), "nested lsp\n")
    _write(tmp_path / "second" / "kiro-log" / "mcp.log", "second base mcp\n")
    monkeypatch.setenv("TMP", str(tmp_path / "second"))

    assert diagnostics._kiro_cli_extra_logs() == [flat_mcp]


@pytest.mark.parametrize("windows, probed", [(True, False), (False, True)])
def test_fixed_tmp_candidate_is_probed_off_windows_only(tmp_path, monkeypatch, windows, probed):
    temp = tmp_path / "temp"
    for key in ("XDG_RUNTIME_DIR", "TMPDIR", "KIRO_CHAT_LOG_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setenv("TMP", str(temp))
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    # Every candidate counts as present, so the list is what gets probed whatever
    # the test host's /tmp holds.
    monkeypatch.setattr(diagnostics, "_usable_dir", lambda p: True)

    dirs = diagnostics._kiro_log_dirs()

    assert temp / "kiro-log" in dirs
    assert (Path("/tmp") / "kiro-log" in dirs) is probed


def test_nested_chat_log_never_reaches_the_protocol_log_reader(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    _write(temp.joinpath(*_NESTED, "kiro-chat.log"), "PRIVATEconversation\n")
    _write(temp.joinpath(*_NESTED, "mcp.log"), "initialize ok\n")

    out = diagnostics.read_kiro_cli_logs()
    assert "=== mcp.log" in out
    assert "PRIVATEconversation" not in out


def test_nested_mcp_log_reaches_the_protocol_log_reader(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    _write(temp.joinpath(*_NESTED, "mcp.log"), "initialize ok\n")

    assert diagnostics._kiro_cli_extra_logs() == [temp.joinpath(*_NESTED, "mcp.log")]
    assert "=== mcp.log" in diagnostics.read_kiro_cli_logs()


def test_bundle_carries_nested_host_and_scratch_chat_logs(tmp_path, monkeypatch):
    home = tmp_path / "home"
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    _isolate_bundle(monkeypatch, home)
    _write(temp.joinpath(*_NESTED, "kiro-chat.log"), "host log line\n")
    root = agent_scratch.scratch_root()
    _write(root.joinpath("agent-w", *_NESTED, "kiro-chat.log"), "scratch log line\n")

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")

    with zipfile.ZipFile(r.zip_path) as z:
        names = z.namelist()
        assert "kiro-chat.log" in names
        assert "kiro-chat/agent-w.log" in names
        assert "host log line" in z.read("kiro-chat.log").decode()
        assert "scratch log line" in z.read("kiro-chat/agent-w.log").decode()


def test_scratch_member_name_is_the_scratch_dir_for_both_layouts(tmp_path):
    flat = tmp_path / "agent-a" / "kiro-log" / "kiro-chat.log"
    nested = tmp_path.joinpath("agent-b", *_NESTED, "kiro-chat.log")
    named_logs = tmp_path / "logs" / "kiro-log" / "kiro-chat.log"

    assert diagnostics._scratch_log_dir_name(flat) == "agent-a"
    assert diagnostics._scratch_log_dir_name(nested) == "agent-b"
    assert diagnostics._scratch_log_dir_name(named_logs) == "logs"


def test_kiro_home_mcp_log_reaches_the_reader_and_the_bundle(tmp_path, monkeypatch):
    """The report's harness: marker A in the ``kiro-log`` copy, marker B in the home one."""
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    _isolate_bundle(monkeypatch, tmp_path / "home")
    _write(temp.joinpath(*_NESTED, "mcp.log"), "marker A\n")
    _home_log(_FOLDER, "mcp.log", "marker B\n")
    _home_log(_FOLDER, "kiro.log", "PRIVATEagentlog\n")

    out = diagnostics.read_kiro_cli_logs()
    assert "=== mcp.log" in out and "marker A" in out
    assert f"=== {_FOLDER}/mcp.log" in out and "marker B" in out
    assert "PRIVATEagentlog" not in out

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")
    with zipfile.ZipFile(r.zip_path) as z:
        assert "marker A" in z.read("kiro-cli-mcp.log").decode()
        assert "marker B" in z.read(f"kiro-cli-mcp/{_FOLDER}.log").decode()
        assert b"PRIVATEagentlog" not in b"".join(z.read(n) for n in z.namelist())


def test_only_the_three_newest_kiro_home_folders_are_read(tmp_path, monkeypatch):
    _windows_env(monkeypatch, tmp_path / "temp")
    logs = [_home_log(f"f{i}", "mcp.log", f"run {i}\n", 1_700_000_000 + i) for i in range(4)]
    _home_log("f9-empty", "mcp.log", "")
    off_tree = tmp_path / "off-tree"
    _write(off_tree / "mcp.log", "OFFTREE\n")
    make_dir_link(kiro_home() / "logs" / "f9-linked", off_tree)

    assert diagnostics._kiro_cli_extra_logs() == [logs[3], logs[2], logs[1]]
    assert "OFFTREE" not in diagnostics.read_kiro_cli_logs()


def test_a_linked_kiro_home_logs_root_is_never_walked(tmp_path, monkeypatch):
    _windows_env(monkeypatch, tmp_path / "temp")
    off_tree = tmp_path / "off-tree"
    _write(off_tree / _FOLDER / "mcp.log", "OFFTREE\n")
    kiro_home().mkdir(parents=True)
    make_dir_link(kiro_home() / "logs", off_tree)

    assert diagnostics._kiro_cli_extra_logs() == []
    out = diagnostics.read_kiro_cli_logs()
    assert "OFFTREE" not in out
    assert "No kiro-cli protocol logs found" in out and "~/.kiro/logs/" in out


def test_the_refused_chat_log_override_is_the_one_the_picker_skips(tmp_path, monkeypatch):
    """`refused_chat_log_override` names exactly the override the chat-log picker refuses."""
    netrc = Path.home() / ".netrc"
    monkeypatch.setenv("KIRO_CHAT_LOG_FILE", str(netrc))
    # Only the refusal may make the picker answer None, not a missing file.
    monkeypatch.setattr(diagnostics, "_usable_log", lambda p: True)
    assert diagnostics.refused_chat_log_override() == netrc
    assert diagnostics._kiro_cli_chat_log() is None

    ordinary = tmp_path / "kiro-chat.log"
    monkeypatch.setenv("KIRO_CHAT_LOG_FILE", str(ordinary))
    assert diagnostics.refused_chat_log_override() is None
    assert diagnostics._kiro_cli_chat_log() == ordinary
