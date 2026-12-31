"""Windows program lookup: Kiro Crew's own starts skip the current directory.

``ensure_utf8_console()`` puts the lookup setting in the real process environment
only, so ``os.environ``, and every environment built from it for a program the
user chose, keeps the user's own lookup. See platform-compat.md, "Windows program
lookup".
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import types
import webbrowser
from pathlib import Path

import pytest

from kiro_crew import cli_config, cli_open
from kiro_crew import platform_compat as pc
from kiro_crew import platform_compat_runtime as pc_runtime
from kiro_crew.cloud import connect as cloud_connect
from kiro_crew.cloud import login as cloud_login
from kiro_crew.computer_use import launch_windows, windows_desktop
from kiro_crew.testing.wait import default_timeout

NAME = "NoDefaultCurrentDirectoryInExePath"
OURS = pc._NO_CWD_LOOKUP_OURS


class _module_with:  # noqa: N801 -- read as a call at the patch site
    """*module* with *overrides* in front, so one importer's name can be faked alone."""

    def __init__(self, module: types.ModuleType, **overrides: object) -> None:
        self._module = module
        self.__dict__.update(overrides)

    def __getattr__(self, name: str) -> object:
        return getattr(self._module, name)


def _env_value(env: dict[str, str]) -> str | None:
    """*env*'s value for the setting, matched in any letter case as Windows does."""
    return next((v for k, v in env.items() if k.upper() == NAME.upper()), None)


def _record_puts(monkeypatch) -> list[tuple[str, str]]:
    """From here on, record the setting's ``os.putenv`` calls instead of making them.

    ``os.environ`` writes go through ``os.putenv`` too, so other names pass through;
    install it after the test has arranged the environment.
    """
    calls: list[tuple[str, str]] = []
    real = os.putenv

    def putenv(name: str, value: str) -> None:
        if name.upper() == NAME.upper():
            calls.append((name, value))
        else:
            real(name, value)

    monkeypatch.setattr(os, "putenv", putenv)
    return calls


def _console(monkeypatch, *, windows: bool) -> None:
    monkeypatch.setattr(pc, "IS_WINDOWS", windows)
    monkeypatch.setattr(pc.sys, "stdout", None)
    monkeypatch.setattr(pc.sys, "stderr", None)


def test_windows_sets_the_lookup_in_the_real_environment_only(monkeypatch):
    _console(monkeypatch, windows=True)
    monkeypatch.delenv(NAME, raising=False)
    pc._ensure_utf8_process_environment()
    before = dict(os.environ)

    puts = _record_puts(monkeypatch)
    pc.ensure_utf8_console()

    assert dict(os.environ) == before
    assert puts == [(NAME, OURS)]


def test_a_value_inherited_from_a_kiro_crew_parent_moves_out_of_environ(monkeypatch):
    _console(monkeypatch, windows=True)
    monkeypatch.setenv(NAME, OURS)

    puts = _record_puts(monkeypatch)
    pc.ensure_utf8_console()

    assert NAME not in os.environ
    assert puts == [(NAME, OURS)]


@pytest.mark.parametrize(
    "spelling",
    [
        NAME,
        pytest.param(
            NAME.upper(),
            marks=pytest.mark.skipif(
                sys.platform != "win32", reason="os.environ ignores letter case on Windows only"
            ),
        ),
    ],
)
def test_a_users_own_value_is_kept_and_nothing_is_written(monkeypatch, spelling):
    _console(monkeypatch, windows=True)
    monkeypatch.delenv(NAME, raising=False)
    monkeypatch.setenv(spelling, "1")

    puts = _record_puts(monkeypatch)
    pc.ensure_utf8_console()

    assert _env_value(dict(os.environ)) == "1"
    assert puts == []


def test_posix_writes_nothing(monkeypatch):
    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    monkeypatch.delenv(NAME, raising=False)

    puts = _record_puts(monkeypatch)
    pc.ensure_utf8_console()

    assert NAME not in os.environ
    assert puts == []


def test_a_users_own_value_survives_the_child_env_scrubs():
    from kiro_crew.sandbox_spawn import (
        scrub_agent_subprocess_env,
        scrub_env,
        without_python_env,
    )

    env = {NAME: "1", "PATH": "/usr/bin"}
    assert scrub_env(env)[NAME] == "1"
    assert without_python_env(env)[NAME] == "1"
    assert scrub_agent_subprocess_env(env)[NAME] == "1"


def test_config_edit_starts_the_editor_with_the_users_environment(monkeypatch, tmp_path):
    seen: dict[str, object] = {}

    class _Editor:
        def __init__(self, args, **kwargs):
            seen.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def wait(self):
            return 0

    monkeypatch.setattr(cli_config, "subprocess", _module_with(subprocess, Popen=_Editor))

    assert cli_config._run_editor("fake-editor", tmp_path / "config.json") == 0
    assert seen["env"] == dict(os.environ)


@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize("kind", ["unresolved", "with-arguments", "folder", "not-executable"])
def test_an_editor_that_cannot_start_prints_one_line_and_exits_1(
    monkeypatch, tmp_path, capsys, windows, kind
):
    folder = tmp_path / "an-editor-folder"
    folder.mkdir()
    plain = tmp_path / "not-executable"
    plain.write_text("")
    editor = {
        "unresolved": "qrnoexist",
        "with-arguments": "qrnoexist --wait",
        "folder": str(folder),
        "not-executable": str(plain),
    }[kind]
    # An empty PATH, so a bare name resolves nowhere whatever this host has installed.
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    monkeypatch.setattr(pc, "IS_WINDOWS", windows)

    with pytest.raises(SystemExit) as exc:
        cli_config._run_editor(editor, tmp_path / "config.json")

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1
    assert repr(editor) in err
    assert "Set EDITOR to one program on PATH with no arguments" in err
    assert err.rstrip().endswith("e.g. notepad" if windows else "e.g. vi")


def _record_writes(monkeypatch, events: list[tuple[str, ...]]) -> None:
    """From here on, record the setting's ``os.unsetenv``/``os.putenv`` calls instead.

    ``os.environ`` writes go through both, so other names pass through; install it
    after the test has arranged the environment.
    """
    real_unset, real_put = os.unsetenv, os.putenv

    def unsetenv(name: str) -> None:
        if name.upper() == NAME.upper():
            events.append(("unsetenv",))
        else:
            real_unset(name)

    def putenv(name: str, value: str) -> None:
        if name.upper() == NAME.upper():
            events.append(("putenv", value))
        else:
            real_put(name, value)

    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(os, "unsetenv", unsetenv)
    monkeypatch.setattr(os, "putenv", putenv)


#: Kiro Crew's starts of a program the user chose through an OS opener that takes
#: no environment: the desktop app ``kirocrew open`` starts, and the browser.
OPENERS = ["kirocrew open", "cloud login", "cloud connect"]
TARGET = "kirocrew://chat?sid=probe-39483"


def _open_with(monkeypatch, opener: str, events: list[tuple[str, ...]]) -> None:
    def launched(target: str, **_kwargs: object) -> bool:
        events.append(("launch", target))
        return True

    if opener == "kirocrew open":
        monkeypatch.setattr(windows_desktop, "session_id", lambda: 1)
        monkeypatch.setattr(cli_open, "os", _module_with(os, startfile=launched))
        assert cli_open.open_url(TARGET, platform="win32") == (True, "os.startfile")
        return
    module = cloud_login if opener == "cloud login" else cloud_connect
    monkeypatch.setattr(module, "_browser_open_supported", lambda: True)
    monkeypatch.setattr(module, "webbrowser", _module_with(webbrowser, open=launched))
    assert module._open_browser(TARGET) is True


def _record_children(
    monkeypatch, *, returncode: int = 0, stderr: bytes = b""
) -> list[dict[str, object]]:
    """Fake the opener child's spawn, recording its argv and keyword arguments."""
    children: list[dict[str, object]] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        children.append({"argv": argv, **kwargs})
        return subprocess.CompletedProcess(argv, returncode, b"", stderr)

    monkeypatch.setattr(pc, "subprocess", _module_with(subprocess, run=run))
    return children


@pytest.mark.parametrize("opener", OPENERS)
def test_an_os_opener_runs_in_a_child_with_the_users_environment(monkeypatch, opener):
    monkeypatch.delenv(NAME, raising=False)
    events: list[tuple[str, ...]] = []
    _record_writes(monkeypatch, events)
    children = _record_children(monkeypatch)

    _open_with(monkeypatch, opener, events)

    assert events == []  # never unset or put, and the in-process opener never ran
    [child] = children
    argv = child["argv"]
    assert argv[:3] == [sys.executable, "-I", "-c"]
    if opener == "kirocrew open":
        assert argv[3:] == [pc_runtime._STARTFILE_CHILD_SOURCE]
    else:
        assert argv[3:] == [pc_runtime._BROWSER_CHILD_SOURCE, "2"]
    assert not child.get("shell")
    assert child["env"] == dict(os.environ)
    assert _env_value(child["env"]) is None
    assert child["input"] == TARGET.encode("utf-8")
    assert not any(TARGET in arg for arg in argv)


@pytest.mark.parametrize("opener", OPENERS)
def test_an_os_opener_runs_in_process_with_a_users_own_value(monkeypatch, opener):
    monkeypatch.setenv(NAME, "1")
    events: list[tuple[str, ...]] = []
    _record_writes(monkeypatch, events)
    children = _record_children(monkeypatch)

    _open_with(monkeypatch, opener, events)

    assert events == [("launch", TARGET)]
    assert children == []


def test_a_failed_opener_child_reads_as_the_opener_failing(monkeypatch):
    monkeypatch.delenv(NAME, raising=False)
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    error = "[WinError 1155] No application is associated with the specified file"
    children = _record_children(monkeypatch, returncode=1, stderr=f"first line\n{error}\n".encode())

    def in_process(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("the opener runs in the child")

    monkeypatch.setattr(cloud_login, "_browser_open_supported", lambda: True)
    monkeypatch.setattr(cloud_login, "webbrowser", _module_with(webbrowser, open=in_process))
    monkeypatch.setattr(windows_desktop, "session_id", lambda: 1)
    monkeypatch.setattr(cli_open, "os", _module_with(os, startfile=in_process))

    assert cloud_login._open_browser(TARGET) is False
    assert cli_open.open_url(TARGET, platform="win32") == (False, error)
    assert [child["argv"][3] for child in children] == [
        pc_runtime._BROWSER_CHILD_SOURCE,
        pc_runtime._STARTFILE_CHILD_SOURCE,
    ]


def test_a_computer_use_launch_gets_the_users_lookup_and_no_other_gateway_variable(monkeypatch):
    seen: dict[str, object] = {}
    monkeypatch.setattr(
        launch_windows,
        "subprocess",
        _module_with(subprocess, Popen=lambda argv, **kwargs: seen.update(kwargs)),
    )
    monkeypatch.setattr(
        launch_windows,
        "platform_compat",
        _module_with(launch_windows.platform_compat, CREATE_NEW_PROCESS_GROUP=0),
    )
    monkeypatch.delenv(NAME, raising=False)

    launch_windows.spawn_detached(str(Path("C:/Apps/app.exe")))

    assert NAME not in seen["env"]
    assert "PYTEST_CURRENT_TEST" in os.environ
    assert "PYTEST_CURRENT_TEST" not in seen["env"]


@pytest.mark.parametrize(("value", "kept"), [("1", True), (pc_runtime._NO_CWD_LOOKUP_OURS, False)])
def test_a_computer_use_launch_keeps_the_users_own_lookup_switch(monkeypatch, value, kept):
    seen: dict[str, object] = {}
    monkeypatch.setattr(
        launch_windows,
        "subprocess",
        _module_with(subprocess, Popen=lambda argv, **kwargs: seen.update(kwargs)),
    )
    monkeypatch.setattr(
        launch_windows,
        "platform_compat",
        _module_with(launch_windows.platform_compat, CREATE_NEW_PROCESS_GROUP=0),
    )
    monkeypatch.setenv(NAME, value)

    launch_windows.spawn_detached(str(Path("C:/Apps/app.exe")))

    env = {k.upper(): v for k, v in seen["env"].items()}  # type: ignore[union-attr]
    assert (env.get(NAME.upper()) == value) is kept
    assert kept or NAME.upper() not in env


@pytest.mark.skipif(sys.platform != "win32", reason="Windows program lookup only")
def test_windows_own_lookups_skip_the_current_directory_and_user_envs_do_not(monkeypatch, tmp_path):
    whoami = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"
    shutil.copyfile(whoami, tmp_path / "kc_probe_39483.exe")
    (tmp_path / "lint.bat").write_text("@echo LINT-BAT-RAN\r\n", encoding="ascii")
    on_path = tmp_path / "bin"
    on_path.mkdir()
    shutil.copyfile(whoami, on_path / "kc_onpath_39483.exe")
    cmd = shutil.which("cmd")  # before PATH and the working folder change
    assert cmd is not None
    monkeypatch.setenv("PATH", str(on_path))
    monkeypatch.setenv("PATHEXT", ".EXE")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(NAME, raising=False)
    monkeypatch.setattr(pc.sys, "stdout", None)
    monkeypatch.setattr(pc.sys, "stderr", None)

    try:
        pc.ensure_utf8_console()

        assert shutil.which("kc_probe_39483") is None
        with pytest.raises(FileNotFoundError):
            subprocess.run(["kc_probe_39483"], capture_output=True, timeout=default_timeout())
        # A program on PATH still runs by bare name.
        assert shutil.which("kc_onpath_39483") is not None
        assert (
            subprocess.run(
                ["kc_onpath_39483"], capture_output=True, timeout=default_timeout()
            ).returncode
            == 0
        )
        # An environment built from os.environ keeps the user's own lookup.
        user = subprocess.run(
            [cmd, "/d", "/c", "lint.bat"],
            env=dict(os.environ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=default_timeout(),
        )
        assert "LINT-BAT-RAN" in user.stdout
    finally:
        os.unsetenv(NAME)
