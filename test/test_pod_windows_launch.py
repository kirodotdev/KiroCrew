"""Tests for the windowless launcher a Windows pod's scheduled task runs.

They run on every platform: the launcher program is executed against a stand-in
``subprocess``, and the host is faked through ``IS_WINDOWS``, ``sys.executable`` and
``trusted_system_bin``. The real Task Scheduler round trip, which also checks that
the wrapper's console has no visible window, is in ``test_pod_windows_boot.py``.
"""

from __future__ import annotations

import builtins
import html
import logging
import subprocess
import sys
import types
from pathlib import Path

import pytest

from kiro_crew.pod import _windows_launch as launch

_FAKE_CMD = r"C:\Windows\System32\cmd.exe"


def test_the_launcher_program_survives_the_task_command_line():
    """No double quote or backslash (the C runtime's argv rules would change it) and
    no ``%`` (Task Scheduler expands ``%NAME%`` in the arguments)."""
    assert not set('"\\%') & set(launch.LAUNCHER_PROGRAM)


def test_the_launcher_starts_cmd_with_no_window_and_returns_its_exit_code(monkeypatch):
    """``cmd.exe`` by its absolute path, the wrapper path whole inside
    ``/s /c ""...""``, ``CREATE_NO_WINDOW``, and the wrapper's exit code as the
    launcher's own."""
    calls: list[tuple[tuple, dict]] = []

    def call(*args, **kwargs):
        calls.append((args, kwargs))
        return 3

    stand_in = types.SimpleNamespace(call=call)

    def importer(name, *args, **kwargs):
        return stand_in if name == "subprocess" else builtins.__import__(name, *args, **kwargs)

    script = r"C:\Users\A (B)\pods\demo&x!y.cmd"
    monkeypatch.setattr(sys, "argv", ["-c", _FAKE_CMD, script])
    scope = {"__builtins__": {**vars(builtins), "__import__": importer}}
    # The program is the module's own constant, so no outside input reaches it, which
    # is what the audit rule guards against. It cannot run as a real child here:
    # POSIX refuses the ``creationflags`` it passes.
    with pytest.raises(SystemExit) as exited:
        exec(launch.LAUNCHER_PROGRAM, scope)  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected  # fmt: skip
    assert exited.value.code == 3
    assert calls == [
        (
            (f'"{_FAKE_CMD}" /d /v:off /s /c ""{script}""',),
            {"executable": _FAKE_CMD, "creationflags": 0x08000000},
        )
    ]


def _windows_host(monkeypatch, tmp_path, *, pythonw: bool = True, cmd: bool = True) -> Path:
    monkeypatch.setattr(launch, "IS_WINDOWS", True)
    python = tmp_path / "python.exe"
    python.write_bytes(b"")
    if pythonw:
        (tmp_path / "pythonw.exe").write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(
        launch, "trusted_system_bin", lambda name: _FAKE_CMD if cmd and name == "cmd" else None
    )
    return tmp_path / "pythonw.exe"


def test_the_launcher_is_pythonw_beside_this_interpreter(tmp_path, monkeypatch):
    pythonw = _windows_host(monkeypatch, tmp_path)
    assert launch.windowless_launcher() == (str(pythonw), _FAKE_CMD)


def test_the_launcher_is_this_interpreter_when_it_is_pythonw(tmp_path, monkeypatch):
    pythonw = _windows_host(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "executable", str(pythonw))
    assert launch.windowless_launcher() == (str(pythonw), _FAKE_CMD)


@pytest.mark.parametrize("missing", ["pythonw", "cmd"])
def test_no_launcher_without_pythonw_or_a_system_cmd(tmp_path, monkeypatch, missing):
    _windows_host(monkeypatch, tmp_path, **{missing: False})
    assert launch.windowless_launcher() is None


def test_no_launcher_when_the_pythonw_path_holds_a_percent(tmp_path, monkeypatch):
    """Task Scheduler expands ``%NAME%`` in the action and has no escape for it, so a
    venv named ``%TEMP%`` would start a program at another path, or none."""
    venv = tmp_path / "%TEMP%"
    venv.mkdir()
    _windows_host(monkeypatch, venv)
    assert (venv / "pythonw.exe").is_file()
    assert launch.windowless_launcher() is None


def test_no_launcher_when_the_cmd_path_holds_a_percent(tmp_path, monkeypatch):
    _windows_host(monkeypatch, tmp_path)
    monkeypatch.setattr(launch, "trusted_system_bin", lambda _name: r"C:\%SystemRoot%\cmd.exe")
    assert launch.windowless_launcher() is None


def test_a_percent_in_the_pythonw_path_falls_back_to_the_wrapper_with_a_warning(
    tmp_path, monkeypatch, caplog
):
    venv = tmp_path / "%TEMP%"
    venv.mkdir()
    _windows_host(monkeypatch, venv)
    script = tmp_path / "kirocrew-pod.smoke.cmd"
    with caplog.at_level(logging.WARNING, logger=launch.logger.name):
        action = launch.exec_action(script)
    assert action == f"<Command>{script}</Command>"
    ours = [r.getMessage() for r in caplog.records if r.name == launch.logger.name]
    assert any("a % in either path" in message for message in ours)


def test_no_launcher_off_windows(tmp_path, monkeypatch):
    _windows_host(monkeypatch, tmp_path)
    monkeypatch.setattr(launch, "IS_WINDOWS", False)
    assert launch.windowless_launcher() is None


def test_the_action_is_the_launcher_with_its_arguments_escaped(tmp_path, monkeypatch):
    pythonw = _windows_host(monkeypatch, tmp_path)
    script = tmp_path / "a&b (c)" / "kirocrew-pod.smoke.cmd"
    arguments = subprocess.list2cmdline(
        ["-I", "-c", launch.LAUNCHER_PROGRAM, _FAKE_CMD, str(script)]
    )
    assert "&amp;b (c)" in launch.exec_action(script)
    assert launch.exec_action(script) == (
        f"<Command>{html.escape(str(pythonw), quote=False)}</Command>"
        f"<Arguments>{html.escape(arguments, quote=False)}</Arguments>"
    )


def test_a_missing_launcher_on_windows_says_the_pod_will_show_a_window(
    tmp_path, monkeypatch, caplog
):
    _windows_host(monkeypatch, tmp_path, pythonw=False)
    script = tmp_path / "kirocrew-pod.smoke.cmd"
    with caplog.at_level(logging.WARNING, logger=launch.logger.name):
        action = launch.exec_action(script)
    assert action == f"<Command>{script}</Command>"
    ours = [r.getMessage() for r in caplog.records if r.name == launch.logger.name]
    assert any("visible console window" in message for message in ours)


def test_no_warning_off_windows(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(launch, "IS_WINDOWS", False)
    with caplog.at_level(logging.WARNING, logger=launch.logger.name):
        launch.exec_action(tmp_path / "kirocrew-pod.smoke.cmd")
    assert not [r for r in caplog.records if r.name == launch.logger.name]
