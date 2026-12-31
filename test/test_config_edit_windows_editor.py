"""``kirocrew config edit`` starts the editor on Windows the way the shell would.

Faked: ``IS_WINDOWS``, ``shutil.which``, the system ``cmd.exe`` lookup and a
``CreateProcess``-like ``Popen``; no editor runs.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from test_config_edit_endorses import _edit_bot_name, _run_edit, _set_bot_name

from kiro_crew import cli_config, platform_compat, shell_quoting, windows_programs
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.loader import config_dir, config_path, update_config_locked
from kiro_crew.deploy import engine as deploy_engine

_CMD_EXE = "C:/Windows/System32/cmd.exe"
_CODE_CMD = "C:/tools/VS Code/bin/code.CMD"
_FULL_PATH = "C:/tools/Notepad++/notepad++.exe"
# What ``shutil.which`` finds on the faked Windows PATH, with PATHEXT applied.
_WHICH = {"code": _CODE_CMD, _FULL_PATH: _FULL_PATH}
# A relative EDITOR batch path, which the current folder resolves.
_REL_CMD = "tools/ed.cmd"


def _staged() -> Path:
    (path,) = (config_dir() / lp.RECORD_DIR_LEAF).glob("edit-*/config.json")
    return path


class _CreateProcess:
    """A ``Popen`` stand-in that resolves its program as ``CreateProcess`` does."""

    started: list[str] = []

    def __init__(self, args: list[str] | str, **_kwargs: object) -> None:
        self.path = _staged()
        if isinstance(args, str):
            # A batch file starts through the system cmd.exe, on the line written for it.
            lines = {
                shell_quoting.windows_batch_command_line(_CMD_EXE, [p, str(self.path)]): p
                for p in (_CODE_CMD, _REL_CMD)
            }
            assert args in lines, args
            program = lines[args]
        else:
            program = args[0]
            if program not in _WHICH.values():
                raise FileNotFoundError(2, "The system cannot find the file specified")
            assert args == [program, str(self.path)], args
            # CreateProcess runs a batch argv itself only where no system cmd.exe is found.
            no_cmd = deploy_engine.trusted_system_bin("cmd") is None
            assert no_cmd or not program.lower().endswith(".cmd"), args
        type(self).started.append(program)

    def __enter__(self) -> _CreateProcess:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def wait(self, timeout: float | None = None) -> int:
        _edit_bot_name(self.path, "Beta")
        return 0


# A plain data home, and ones whose paths hold what cmd.exe would read.
_HOMES = ["kc-home", "kc&%TEMP%^home", "kc!home", "kc=;,home", "kc(1)home"]


@pytest.fixture
def windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request: pytest.FixtureRequest
) -> list[str]:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / getattr(request, "param", _HOMES[0])))
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    update_config_locked(config_path(), mutate=_set_bot_name("Alpha"))
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_programs, "shutil", SimpleNamespace(which=_WHICH.get))
    # aws_spawn_command reads the deploy engine's own platform flag and cmd.exe lookup.
    monkeypatch.setattr(deploy_engine, "IS_WINDOWS", True)
    monkeypatch.setattr(deploy_engine, "trusted_system_bin", {"cmd": _CMD_EXE}.get)
    monkeypatch.setattr(cli_config, "subprocess", SimpleNamespace(Popen=_CreateProcess))
    monkeypatch.setattr(_CreateProcess, "started", [])
    return _CreateProcess.started


@pytest.mark.parametrize("windows", _HOMES, indirect=True)
@pytest.mark.parametrize("editor", ["code", _FULL_PATH, _REL_CMD])
def test_a_cmd_launcher_a_full_path_or_a_relative_batch_file_starts_and_saves(
    windows: list[str], monkeypatch: pytest.MonkeyPatch, editor: str
) -> None:
    monkeypatch.setenv("EDITOR", editor)

    try:
        _run_edit()
    except SystemExit as exc:
        assert exc.code in (0, None)

    assert windows == [_WHICH.get(editor, editor)]
    assert KiroCrewConfig.load().agent.bot_name == "Beta"


# "ed.cmd" names a batch file PATH does not resolve: it keeps its argv, with no cmd.exe line.
@pytest.mark.parametrize("editor", [None, "code --wait", "notepad_missing", "ed.cmd"])
def test_an_editor_that_cannot_start_prints_one_line_and_exits_1(
    windows: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    editor: str | None,
) -> None:
    if editor is None:
        monkeypatch.delenv("EDITOR", raising=False)
    else:
        monkeypatch.setenv("EDITOR", editor)
    before = config_path().read_bytes()

    with pytest.raises(SystemExit) as exc:
        _run_edit()

    assert exc.value.code == 1
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1
    assert repr(editor or "vi") in err[0]
    assert "EDITOR" in err[0]
    assert windows == []
    assert config_path().read_bytes() == before
    assert not list((config_dir() / lp.RECORD_DIR_LEAF).glob("edit-*"))


def test_a_batch_editor_keeps_its_argv_with_no_system_cmd_exe(
    windows: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deploy_engine, "trusted_system_bin", lambda _name: None)
    monkeypatch.setenv("EDITOR", "code")

    try:
        _run_edit()
    except SystemExit as exc:
        assert exc.code in (0, None)

    assert windows == [_CODE_CMD]
    assert KiroCrewConfig.load().agent.bot_name == "Beta"


def test_posix_starts_the_name_as_given(
    windows: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    no_lookup = SimpleNamespace(which=lambda _name: pytest.fail("POSIX must not look it up"))
    monkeypatch.setattr(windows_programs, "shutil", no_lookup)
    monkeypatch.setenv("EDITOR", "code")

    # The CreateProcess stand-in cannot find a bare "code", so the edit ends on its
    # one-line start failure.
    with pytest.raises(SystemExit) as exc:
        _run_edit()

    assert exc.value.code == 1

    assert windows == []
