"""The command a validated hook path is written into a kiro-cli spec with.

kiro-cli runs a hook's command through ``$SHELL -c`` (``cmd /C`` or PowerShell on
Windows), so on POSIX the path is written shell-quoted: a path made of the characters
the hook-path class admits comes out byte for byte, and a path holding shell syntax
would still run as the one script it names if the class ever admitted it.
"""

from __future__ import annotations

import ast
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.agent_materialization import kiro_hooks
from kiro_crew.testing.wait import default_timeout

_POSIX_SHELLS = [shell for shell in ("sh", "bash", "zsh", "ksh") if shutil.which(shell)]

#: Characters a POSIX shell reads as syntax, or splits a word at, inside a path.
_SHELL_SYNTAX = {
    "space": " ",
    "tab": "\t",
    "newline": "\n",
    "semicolon": ";",
    "ampersand": "&",
    "pipe": "|",
    "dollar": "$",
    "backtick": "`",
    "single-quote": "'",
    "double-quote": '"',
    "backslash": "\\",
    "open-paren": "(",
    "close-paren": ")",
    "less-than": "<",
    "greater-than": ">",
    "asterisk": "*",
    "question": "?",
    "open-bracket": "[",
    "hash": "#",
    "tilde": "~",
    "bang": "!",
}


def _written(hook: Path) -> str:
    """The command ``_merge_kiro_hooks`` writes for a user hook at *hook*."""
    merged = kiro_hooks._merge_kiro_hooks({}, {"preToolUse": [{"command": str(hook)}]})
    (entry,) = merged["preToolUse"]
    return entry["command"]


def _script(path: Path, sentinel: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(sentinel))}\n")
    path.chmod(0o755)


def test_a_path_the_class_admits_is_written_unchanged(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    if not kiro_hooks._SAFE_PATH_RE.match(str(root)):
        pytest.skip(f"this run's temp root holds a character the hook-path class refuses: {root}")
    hook = root / "hooks" / "guard.sh"
    _script(hook, root / "ran")
    assert _written(hook) == str(hook)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shells")
@pytest.mark.parametrize("char", list(_SHELL_SYNTAX.values()), ids=list(_SHELL_SYNTAX))
def test_the_written_command_runs_only_the_hook_whatever_its_path_holds(
    char: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the class widened to admit *char*, every POSIX shell on the host still runs
    the one planted hook, and none of the programs a misread path would name."""
    monkeypatch.setattr(kiro_hooks, "_SAFE_PATH_RE", re.compile(r"^[^\x00]+$"))
    root = tmp_path.resolve()
    ran, decoy_ran = root / "ran", root / "decoy-ran"
    hook = root / f"a{char}b" / "hook.sh"
    _script(hook, ran)
    # Where a shell that misread the path would look instead: the word before a split,
    # the path with ``$b`` expanded away, the path with the backslash dropped.
    for decoy in (root / "a", root / "a" / "hook.sh", root / "ab" / "hook.sh"):
        if not decoy.parent.is_file() and not decoy.exists():
            _script(decoy, decoy_ran)
    command = _written(hook)
    assert "sh" in _POSIX_SHELLS
    for shell in _POSIX_SHELLS:
        ran.unlink(missing_ok=True)
        subprocess.run(
            [shell, "-c", command],
            cwd=root,
            check=True,
            timeout=default_timeout(),
            stdin=subprocess.DEVNULL,
        )
        assert ran.exists(), shell
        assert not decoy_ran.exists(), shell


def test_the_command_is_quoted_on_posix_and_left_for_cmd_or_powershell_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kiro_hooks, "_SAFE_PATH_RE", re.compile(r"^[^\x00]+$"))
    hook = tmp_path.resolve() / "a b" / "hook.sh"
    _script(hook, tmp_path / "ran")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert _written(hook) == shlex.quote(str(hook))
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _written(hook) == str(hook)


#: Every function in the module that builds an entry with a ``command`` key, and why
#: its value may be what it is. A new one must be added here, after deciding whether
#: what it builds reaches a kiro-cli spec.
_COMMAND_ENTRY_BUILDERS = {
    "_merge_kiro_hooks": "the one writer of user hooks into the spec, shell-quoted on POSIX",
    "hook_documents_to_object_form": "a projection that _merge_kiro_hooks validates and writes",
    "_autoimport_kiro_hooks": "found scripts that _merge_kiro_hooks validates and writes",
    "unsent_kiro_hook_rows": "Hooks page rows, never written into a spec",
}


def test_every_entry_with_a_command_is_built_by_a_listed_function() -> None:
    tree = ast.parse(Path(kiro_hooks.__file__).read_text(encoding="utf-8"))
    builders: set[str] = set()
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            command_keys = [
                key
                for key in getattr(node, "keys", [])
                if isinstance(key, ast.Constant) and key.value == "command"
            ]
            subscript_store = isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Subscript)
                and isinstance(target.slice, ast.Constant)
                and target.slice.value == "command"
                for target in node.targets
            )
            if command_keys or subscript_store:
                builders.add(function.name)
    assert builders == set(_COMMAND_ENTRY_BUILDERS)
