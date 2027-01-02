"""The hook-path character class on each platform, checked on every host.

The class is chosen at import from ``platform_compat.IS_WINDOWS``, so the Windows
branch is read off the module source here: a Linux shard checks it too.
"""

from __future__ import annotations

import ast
import logging
import re
import shlex
import shutil
import string
import subprocess
import sys
from pathlib import Path

import pytest
from hook_root_helpers import admitted_tmp_path_fixture, hook_plant_root_fixture  # noqa: F401

from kiro_crew.agent_materialization import kiro_hooks
from kiro_crew.testing.wait import default_timeout

_SHELL_METACHARACTERS = [
    ";",
    "|",
    "&",
    "$",
    "`",
    '"',
    "'",
    "(",
    ")",
    "<",
    ">",
    "%",
    "!",
    "^",
    "\n",
    "\t",
]


def _branch_patterns() -> tuple[re.Pattern[str], re.Pattern[str]]:
    """(windows, posix) as written in the module, whatever host runs the test."""
    source = Path(kiro_hooks.__file__).read_text(encoding="utf-8")
    (choice,) = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.If)
        and ast.unparse(node.test).endswith("IS_WINDOWS")
        and "_SAFE_PATH_RE" in ast.unparse(node)
    ]

    def compiled(body: list[ast.stmt]) -> re.Pattern[str]:
        (assign,) = body
        assert isinstance(assign, ast.Assign)
        assert isinstance(assign.value, ast.Call)
        (pattern,) = assign.value.args
        assert isinstance(pattern, ast.Constant) and isinstance(pattern.value, str)
        return re.compile(pattern.value)

    return compiled(choice.body), compiled(choice.orelse)


WINDOWS, POSIX = _branch_patterns()


@pytest.mark.parametrize(
    "folder",
    [
        pytest.param("Jos\u00e9", id="latin-accent"),
        pytest.param("\u7530\u4e2d", id="cjk"),
        pytest.param("\u0418\u0432\u0430\u043d", id="cyrillic"),
        pytest.param("user\u0663", id="arabic-indic-digit"),
        pytest.param("Jane_Doe", id="ascii-control"),
        pytest.param("Jane Doe", id="ascii-space"),
    ],
)
def test_windows_class_admits_a_profile_folder_of_letters_digits_and_spaces(folder: str) -> None:
    assert WINDOWS.match(f"D:\\Profiles\\{folder}\\.kiro\\hooks\\preToolUse.sh")


@pytest.mark.parametrize(
    "char",
    [
        pytest.param("\u00a0", id="no-break-space"),
        pytest.param("\uff1b", id="fullwidth-semicolon"),
        pytest.param("\uff02", id="fullwidth-quote"),
        pytest.param("\u202e", id="bidi-override"),
        *(pytest.param(c, id=f"U+{ord(c):04X}") for c in _SHELL_METACHARACTERS),
    ],
)
def test_windows_class_still_refuses_other_spaces_and_shell_metacharacters(char: str) -> None:
    assert not WINDOWS.match(f"D:\\Profiles\\Jos\u00e9{char}x\\.kiro\\hooks\\preToolUse.sh")


def test_posix_class_is_still_ascii_only() -> None:
    assert POSIX.match("/srv/jane_doe/.kiro/hooks/preToolUse.sh")
    assert not POSIX.match("/srv/Jos\u00e9/.kiro/hooks/preToolUse.sh")
    assert not POSIX.match("D:\\Profiles\\Jane_Doe\\hook.sh")


_ASCII = [chr(code) for code in range(0x20, 0x7F)] + ["\t", "\n"]
_LETTERS_AND_DIGITS = set(string.ascii_letters + string.digits)
#: Characters cmd or PowerShell read as syntax somewhere in a command line.
_CMD_OR_POWERSHELL_SYNTAX = set("&|<>^%!\"'()`$;,{}@# \t\n")


def _admitted(pattern: re.Pattern[str], template: str) -> set[str]:
    return {char for char in _ASCII if pattern.match(template.format(char))}


def test_each_class_admits_exactly_its_listed_ascii_characters() -> None:
    """A character the class starts or stops admitting has to be added to this list."""
    assert _admitted(POSIX, "/srv/a{}b/hook.sh") == _LETTERS_AND_DIGITS | set("/_.-+")
    assert _admitted(WINDOWS, "D:\\x\\a{}b\\hook.cmd") == _LETTERS_AND_DIGITS | set("/_.-+\\: ")


def test_every_character_the_classes_admit_is_literal_to_the_shell_that_runs_the_hook() -> None:
    """kiro-cli runs a hook's command through ``$SHELL -c``, or ``cmd /C`` or PowerShell
    ``-Command`` on Windows, so an admitted character must mean nothing to them. The one
    exception is the Windows space, which ``_spec_hook_command`` writes quoted."""
    for char in _admitted(POSIX, "/srv/a{}b/hook.sh"):
        assert shlex.quote(char) == char, char
    assert (_admitted(WINDOWS, "D:\\x\\a{}b\\hook.cmd") & _CMD_OR_POWERSHELL_SYNTAX) == {" "}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shells")
def test_a_hook_in_a_plus_folder_loads_and_runs_in_each_posix_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kiro_hooks, "_SAFE_PATH_RE", POSIX)
    root = tmp_path.resolve()
    ran = root / "ran"
    hook = root / "g++" / "hook.sh"
    hook.parent.mkdir()
    hook.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(ran))}\n")
    hook.chmod(0o755)
    command = kiro_hooks._validate_hook_command(str(hook), "test")
    assert command == str(hook)
    shells = [shell for shell in ("sh", "bash", "zsh", "ksh") if shutil.which(shell)]
    assert "sh" in shells
    for shell in shells:
        ran.unlink(missing_ok=True)
        subprocess.run(
            [shell, "-c", command],
            cwd=root,
            check=True,
            timeout=default_timeout(),
            stdin=subprocess.DEVNULL,
        )
        assert ran.exists(), shell


@pytest.mark.skipif(sys.platform != "win32", reason="cmd and PowerShell")
def test_a_hook_in_a_plus_folder_loads_and_runs_in_cmd_and_powershell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kiro_hooks, "_SAFE_PATH_RE", WINDOWS)
    root = tmp_path.resolve()
    ran = root / "ran"
    hook = root / "g++" / "hook.cmd"
    hook.parent.mkdir()
    hook.write_text(f'@echo ran> "{ran}"\r\n')
    assert kiro_hooks._validate_hook_command(str(hook), "test") == str(hook)
    command = kiro_hooks._spec_hook_command(str(hook))
    runs: list[tuple[str, str | list[str]]] = [("cmd", f'cmd.exe /d /s /c "{command}"')] + [
        (shell, [shell, "-NoProfile", "-NonInteractive", "-Command", command])
        for shell in ("powershell", "pwsh")
        if shutil.which(shell)
    ]
    for name, args in runs:
        ran.unlink(missing_ok=True)
        subprocess.run(
            args,
            cwd=root,
            check=True,
            timeout=default_timeout(),
            stdin=subprocess.DEVNULL,
        )
        assert ran.exists(), name


def _hook_in(folder: Path) -> str:
    hook = folder / "preToolUse.sh"
    hook.parent.mkdir(parents=True)
    hook.write_text("#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    return str(hook)


def test_validator_under_the_windows_class_loads_an_accented_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kiro_hooks, "_SAFE_PATH_RE", WINDOWS)
    hook = _hook_in(tmp_path / "Jos\u00e9")
    assert kiro_hooks._validate_hook_command(hook, "test") == str(Path(hook).resolve())


def test_refusal_warning_names_the_first_refused_character(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(kiro_hooks, "_SAFE_PATH_RE", WINDOWS)
    hook = _hook_in(tmp_path / "Jane\u00a0Doe")
    with caplog.at_level(logging.WARNING):
        assert kiro_hooks._validate_hook_command(hook, "test") is None
    (record,) = [r for r in caplog.records if "disallowed characters" in r.getMessage()]
    assert "first refused: '\\xa0' (U+00A0)" in record.getMessage()
