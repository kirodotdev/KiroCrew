"""Tests for Windows PATH mismatch advice in _doctor_path_launcher."""

from __future__ import annotations

from kiro_crew import agent, env_own_kirocrew, platform_compat
from kiro_crew.doctor_checks import install


def _simulate_mismatch(monkeypatch, *, is_windows: bool) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", is_windows)
    monkeypatch.setattr(install.shutil, "which", lambda _name: r"C:\other\Scripts\kirocrew.exe")
    monkeypatch.setattr(env_own_kirocrew, "exe_interpreter", lambda _path: None)
    monkeypatch.setattr(env_own_kirocrew, "forwarder_target", lambda _path: None)
    monkeypatch.setattr(agent, "_resolve_kirocrew_bin", lambda: r"C:\this\Scripts\kirocrew.exe")
    monkeypatch.setattr(install, "_toolbox_launcher_runs_this_version", lambda _path: False)
    monkeypatch.setattr(install.os.path, "isabs", lambda _path: True)
    monkeypatch.setattr(install.os.path, "isfile", lambda _path: False)
    monkeypatch.setattr(install.os.path, "realpath", lambda path: path)


def test_windows_mismatch_does_not_advise_setup(monkeypatch, capsys):
    _simulate_mismatch(monkeypatch, is_windows=True)
    install._doctor_path_launcher()
    out = " ".join(capsys.readouterr().out.split())

    assert "does not change PATH" in out
    assert "earlier on PATH" in out
    assert "Run `kirocrew setup` from the install you want to own the name." not in out


def test_non_windows_mismatch_advises_setup(monkeypatch, capsys):
    _simulate_mismatch(monkeypatch, is_windows=False)
    install._doctor_path_launcher()
    out = " ".join(capsys.readouterr().out.split())

    assert "Run `kirocrew setup` from the install you want to own the name." in out
