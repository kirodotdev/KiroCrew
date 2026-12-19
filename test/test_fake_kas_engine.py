"""``kiro_crew.testing.fake_kas_engine``: the engine root offline tests hand a gateway.

The root must be one ``acp.kas_bundle.installed_bundle`` accepts, its launcher must
name the packaged fake backend, and the ``.cmd`` launcher must refuse a path cmd.exe
cannot quote rather than write a line that runs something else.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.agent_sdk.kas_bundle import pinned_version
from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
from kiro_crew.testing import fake_kas_engine as fke


def test_the_posix_root_names_a_runnable_launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(fke.sys, "platform", "linux")
    root = fke.fake_kas_engine_root(tmp_path / "engine")
    version_dir = root / pinned_version()
    record = json.loads((version_dir / "install.json").read_text(encoding="utf-8"))
    assert record["acp_server"] == fke.FAKE_ACP_SERVER_NAME
    launcher = version_dir / record["node_bin"]
    assert launcher.name == "node"
    assert "fake_acp_backend" in launcher.read_text(encoding="utf-8")
    assert (version_dir / fke.FAKE_ACP_SERVER_NAME).is_file()


def test_the_windows_root_writes_a_cmd_launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(fke.sys, "platform", "win32")
    root = fke.fake_kas_engine_root(tmp_path / "engine")
    version_dir = root / pinned_version()
    record = json.loads((version_dir / "install.json").read_text(encoding="utf-8"))
    launcher = version_dir / record["node_bin"]
    assert launcher.name == "node.cmd"
    text = launcher.read_bytes().decode("utf-8")
    assert text.startswith("@echo off\r\n") and text.rstrip().endswith("%*")


@pytest.mark.parametrize("value", ['C:\\a"b', "a\rb", "a\nb"])
def test_a_value_cmd_cannot_quote_is_refused(value):
    with pytest.raises(ValueError, match="cannot quote"):
        fke._cmd_literal(value)


def test_a_percent_is_doubled_for_cmd():
    assert fke._cmd_literal(r"C:\100%\py.exe") == r'"C:\100%%\py.exe"'


def test_the_env_names_the_root_through_the_existing_variable(tmp_path):
    env = fke.fake_kas_engine_env(tmp_path / "engine")
    assert set(env) == {BUNDLED_KAS_DIR_ENV}
    assert (tmp_path / "engine" / pinned_version() / "install.json").is_file()


def test_main_prints_the_root_for_one_directory(tmp_path, capsys):
    assert fke.main([str(tmp_path / "engine")]) == 0
    printed = capsys.readouterr().out.strip()
    assert printed == str((tmp_path / "engine").resolve())


@pytest.mark.parametrize("argv", [[], ["a", "b"]])
def test_main_refuses_any_other_argument_count(argv, capsys):
    assert fke.main(argv) == 2
    assert "usage:" in capsys.readouterr().err
