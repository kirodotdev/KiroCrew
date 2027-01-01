"""The command a validated hook path is written into a kiro-cli spec with.

kiro-cli runs a hook's command through ``$SHELL -c`` (``cmd /C`` or PowerShell on
Windows), so on POSIX the path is written shell-quoted: a path made of the characters
the hook-path class admits comes out byte for byte, and a path holding shell syntax
would still run as the one script it names if the class ever admitted it. On Windows a
``.sh`` script is handed to Git for Windows' bash through ``cmd.exe /d /c call``, a
path with a space is handed to ``cmd.exe /d /c`` double-quoted, and any other path is
written as it is. Each Windows form ends with a second line, an ``exit`` that hands
back ``$LASTEXITCODE`` (or 1 when no program started), that only PowerShell runs.
"""

from __future__ import annotations

import ast
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

import pytest
from hook_root_helpers import admitted_tmp_path_fixture, hook_plant_root_fixture  # noqa: F401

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


def _line(hook: Path) -> str:
    """What cmd.exe runs of the command written for *hook*; on Windows the written
    command is that line and then the PowerShell exit line."""
    command = _written(hook)
    if platform_compat.IS_WINDOWS:
        assert command.endswith(kiro_hooks._WINDOWS_EXIT_CODE_LINE)
    return kiro_hooks._spec_hook_line(command)


def _script(path: Path, sentinel: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(sentinel))}\n")
    path.chmod(0o755)


def test_a_path_the_class_admits_is_written_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kiro_hooks, "_windows_bash_prefix", lambda: None)
    root = tmp_path.resolve()
    hook = root / "hooks" / "guard.sh"
    _script(hook, root / "ran")
    assert _line(hook) == str(hook)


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


def test_the_command_is_quoted_on_posix_and_handed_to_cmd_quoted_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kiro_hooks, "_SAFE_PATH_RE", re.compile(r"^[^\x00]+$"))
    spaced = tmp_path.resolve() / "a b" / "hook.sh"
    plain = r"C:\hooks\ab\hook.cmd"
    _script(spaced, tmp_path / "ran")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert _written(spaced) == shlex.quote(str(spaced))
    assert kiro_hooks._spec_hook_script(_written(spaced)) == _written(spaced)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(kiro_hooks, "_windows_bash_prefix", lambda: None)
    cmd = r"C:\Windows\system32\cmd.exe"
    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", {"cmd": cmd}.get)
    assert _line(spaced) == f'{cmd} /d /c "{spaced}"'
    assert kiro_hooks._spec_hook_command(plain) == plain + kiro_hooks._WINDOWS_EXIT_CODE_LINE
    # Read back to the path a hook file or a Hooks-page hook names; any other
    # spelling stays literal, as the recorded decision on a script that is both a
    # saved hook and a spec hook says.
    assert kiro_hooks._spec_hook_script(_line(spaced)) == str(spaced)
    assert kiro_hooks._spec_hook_script(_written(spaced)) == str(spaced)
    assert kiro_hooks._spec_hook_script(plain) == plain
    assert kiro_hooks._spec_hook_script(f'"{spaced}"') == f'"{spaced}"'
    assert (
        kiro_hooks._spec_hook_script(f'{cmd} /d /c "type guide.txt"')
        == f'{cmd} /d /c "type guide.txt"'
    )
    show = f'{cmd} /d /c "{tmp_path.resolve() / "show.cmd"} guide.txt"'
    assert kiro_hooks._spec_hook_script(show) == show
    # The writer never wraps a space-free path, so that spelling is not its form either.
    assert kiro_hooks._spec_hook_script(f'{cmd} /d /c "{plain}"') == f'{cmd} /d /c "{plain}"'
    # A share is never stat-ed to judge it: that stat would be an SMB probe of the host.
    share = "//host/share/a b/x.cmd"
    probed: list[str] = []
    monkeypatch.setattr(kiro_hooks.os.path, "isfile", lambda p: probed.append(p) or True)
    assert kiro_hooks._spec_hook_script(f'{cmd} /d /c "{share}"') == f'{cmd} /d /c "{share}"'
    assert share not in probed


def _windows_runs(command: str) -> list[tuple[str, str | list[str], bool]]:
    """How each Windows hook shell runs a spec's *command*: kiro-cli v3 through
    ``cmd.exe /d /s /c``, kiro-cli v2 through PowerShell ``-Command`` (``pwsh`` too
    when the host has it), and Kiro Crew through ``%ComSpec% /c``, which is handed the
    line it reads out of the spec (``spec_hooks._hook``)."""
    runs: list[tuple[str, str | list[str], bool]] = [
        ("kiro-cli v3", f'cmd.exe /d /s /c "{command}"', False),
        (
            "kiro-cli v2",
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            False,
        ),
        ("Kiro Crew", kiro_hooks._spec_hook_line(command), True),
    ]
    if shutil.which("pwsh"):
        runs.append(("pwsh", ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command], False))
    return runs


@pytest.mark.skipif(sys.platform != "win32", reason="cmd and PowerShell")
@pytest.mark.xdist_group("kiro_hooks_windows_shells")
@pytest.mark.parametrize("folder", ["plain", "a b"])
@pytest.mark.parametrize("code", [0, 2])
def test_a_hook_returns_its_exit_code_in_each_windows_hook_shell(
    folder: str, code: int, tmp_path: Path
) -> None:
    """A deny hook's exit 2 reaches every Windows hook shell as 2: PowerShell
    ``-Command`` alone reports 1 for it, which kiro-cli v2 reads as a warning."""
    hook = tmp_path.resolve() / folder / "hook.cmd"
    hook.parent.mkdir()
    hook.write_text(f"@echo hook ran 1>&2\r\n@exit /b {code}\r\n", newline="")
    for name, args, shell in _windows_runs(_written(hook)):
        done = subprocess.run(
            args,
            shell=shell,
            cwd=tmp_path,
            capture_output=True,
            timeout=default_timeout(),
            stdin=subprocess.DEVNULL,
        )
        assert done.returncode == code, (name, done)
        assert b"hook ran" in done.stderr, (name, done)


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell")
@pytest.mark.xdist_group("kiro_hooks_windows_shells")
def test_a_missing_hook_still_fails_under_powershell(tmp_path: Path) -> None:
    """A hook file that is gone starts no program, so ``$LASTEXITCODE`` is unset:
    the exit line must still report a failure (1), never 0, so kiro-cli v2 warns."""
    hook = tmp_path.resolve() / "gone.cmd"
    hook.write_text("@exit /b 0\r\n", newline="")
    command = _written(hook)  # the writer only admits a hook file that exists
    hook.unlink()
    for name, args, shell in _windows_runs(command):
        if not isinstance(args, list):
            continue
        done = subprocess.run(
            args,
            shell=shell,
            cwd=tmp_path,
            capture_output=True,
            timeout=default_timeout(),
            stdin=subprocess.DEVNULL,
        )
        assert done.returncode == 1, (name, done)


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell")
@pytest.mark.xdist_group("kiro_hooks_windows_shells")
@pytest.mark.parametrize(
    ("body", "want"),
    [
        ("Write-Output 'hook ran'", 0),
        ("Write-Output 'warn'\r\nexit 1", 1),
        # A native program inside the hook failed, then the hook went on and ended
        # well: its leftover $LASTEXITCODE must not turn the allow into a deny.
        ("cmd.exe /d /c exit 2\r\nWrite-Output 'handled'", 0),
    ],
)
def test_a_powershell_hook_exits_by_its_own_result(body: str, want: int, tmp_path: Path) -> None:
    """A ``.ps1`` hook runs inside PowerShell, so ``$LASTEXITCODE`` is unset or left by
    a program the hook ran: the exit line decides by ``$?``, so a hook that ended well
    exits 0 (as on main) and one that asks for a warning with ``exit 1`` exits 1. The
    hook is named ``.\\hook.ps1`` from its own folder, so PowerShell runs it itself
    whatever the test root holds, with a process-scoped execution policy so the host's
    policy cannot refuse the file."""
    (tmp_path / "hook.ps1").write_text(body + "\r\n", newline="")
    command = ".\\hook.ps1" + kiro_hooks._WINDOWS_EXIT_CODE_LINE
    for name, args, shell in _windows_runs(command):
        if not isinstance(args, list) or args[0] not in ("powershell", "pwsh"):
            continue
        args = [args[0], "-ExecutionPolicy", "Bypass", *args[1:]]
        done = subprocess.run(
            args,
            shell=shell,
            cwd=tmp_path,
            capture_output=True,
            timeout=default_timeout(),
            stdin=subprocess.DEVNULL,
        )
        assert done.returncode == want, (name, done)


def test_the_overlong_notice_measures_the_line_cmd_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The startup notice measures what :func:`spec_hooks._hook` runs: a command
    at the cmd.exe limit is not named just because the writer added the exit line."""
    from kiro_crew.agent_sdk import spec_hooks

    limit = 100
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(spec_hooks, "_windows_command_limit", lambda: limit)
    at_limit = "C:\\h\\" + "x" * (limit - 5)
    assert len(at_limit) == limit
    written = at_limit + kiro_hooks._WINDOWS_EXIT_CODE_LINE
    spec = {"hooks": {"preToolUse": [{"command": written}]}}
    assert spec_hooks._overlong_commands(spec) == []
    spec = {
        "hooks": {"preToolUse": [{"command": at_limit + "x" + kiro_hooks._WINDOWS_EXIT_CODE_LINE}]}
    }
    (found,) = spec_hooks._overlong_commands(spec)
    assert (found.length, found.limit, found.windows) == (limit + 1, limit, True)


def test_crew_reads_a_windows_spec_hook_as_the_line_cmd_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kiro Crew runs a spec hook through cmd.exe, so it vets, matches and runs the
    line cmd.exe runs, never PowerShell's exit line. A spec written on Windows and
    read elsewhere is cut the same way, so ``/bin/sh`` never sees that line."""
    from kiro_crew.agent_sdk import spec_hooks

    written = r"C:\hooks\deny.cmd" + kiro_hooks._WINDOWS_EXIT_CODE_LINE
    spec = {"hooks": {"preToolUse": [{"command": written}]}}
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    (hook,) = spec_hooks.spec_script_hooks("kc-52040-windows", spec)
    assert hook.command == r"C:\hooks\deny.cmd"
    assert kiro_hooks._spec_hook_line("a\nexit 3") == "a\nexit 3"
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    (hook,) = spec_hooks.spec_script_hooks("kc-52040-posix", spec)
    assert hook.command == r"C:\hooks\deny.cmd"


def test_a_worker_base_rebuilt_on_windows_keeps_one_copy_of_a_held_hook() -> None:
    """A saved crewmate spec holds a hook without the exit line; the rebuilt worker
    base writes it with the line. Layering and the held-hook filter read them as one
    hook, so the worker fires it once."""
    from kiro_crew import mate_spec_policy

    plain = {"command": r"C:\hooks\audit.cmd", "matcher": "*"}
    written = {**plain, "command": plain["command"] + kiro_hooks._WINDOWS_EXIT_CODE_LINE}
    target = {"hooks": {"postToolUse": [written]}}
    lost: list[str] = []
    mate_spec_policy._layer_hooks(target, {"postToolUse": [plain]}, lost, None)
    assert target["hooks"]["postToolUse"] == [written] and lost == []
    kept = mate_spec_policy.without_held(
        {"hooks": {"postToolUse": [plain]}}, {"hooks": {"postToolUse": [written]}}
    )
    assert "hooks" not in kept
    other = {**plain, "command": plain["command"] + "\nexit 3"}
    assert mate_spec_policy.hook_entry_key(other) != mate_spec_policy.hook_entry_key(plain)


@pytest.mark.skipif(sys.platform != "win32", reason="cmd and PowerShell")
@pytest.mark.xdist_group("kiro_hooks_windows_shells")
def test_a_hook_in_a_folder_with_a_space_runs_alone_in_each_windows_hook_shell(
    tmp_path: Path,
) -> None:
    """kiro-cli v3 (``cmd.exe /d /s /c``), kiro-cli v2 (PowerShell ``-Command``) and Kiro
    Crew's own runner (``%ComSpec% /c``) each run the written command as the one hook,
    never the program a split at the space names, nor a ``cmd`` planted in the cwd."""
    root = tmp_path.resolve()
    if " " in str(root):
        pytest.skip(f"this run's temp root cannot hold the split decoy: {root}")
    ran, decoy_ran = root / "ran", root / "decoy-ran"
    hook = root / "a b" / "hook.cmd"
    hook.parent.mkdir()
    hook.write_text(f'@echo ran> "{ran}"\r\n')
    for decoy in (root / "a.cmd", root / "cmd.bat", root / "cmd.cmd"):
        decoy.write_text(f'@echo ran> "{decoy_ran}"\r\n')
    command = _written(hook)
    assert _line(hook) != str(hook)
    for name, args, shell in _windows_runs(command):
        ran.unlink(missing_ok=True)
        subprocess.run(
            args,
            shell=shell,
            cwd=root,
            check=True,
            timeout=default_timeout(),
            stdin=subprocess.DEVNULL,
        )
        assert ran.exists(), name
        assert not decoy_ran.exists(), name


def test_on_windows_a_shell_script_is_handed_to_git_for_windows_bash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Git for Windows' bash comes from its fixed install roots only, after System32's
    cmd.exe; without either one the script is written as before, with a warning."""
    monkeypatch.setattr(kiro_hooks, "_SAFE_PATH_RE", re.compile(r"^[^\x00]+$"))
    root = tmp_path.resolve()
    plain, spaced, other = root / "hooks" / "guard.sh", root / "a b" / "guard.sh", root / "x.cmd"
    for hook in (plain, spaced, other):
        _script(hook, root / "ran")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    cmd = r"C:\Windows\system32\cmd.exe"
    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", {"cmd": cmd}.get)
    # Roots no host has, so the lookup finds exactly what ``installed`` holds.
    roots = (r"C:\kc test\Git\cmd", r"C:\kc test (x86)\Git\cmd")
    monkeypatch.setattr(platform_compat, "_WINDOWS_GIT_DIRS", roots)
    installed: set[str] = set()
    isfile, access = kiro_hooks.os.path.isfile, kiro_hooks.os.access
    monkeypatch.setattr(kiro_hooks.os.path, "isfile", lambda p: p in installed or isfile(p))
    monkeypatch.setattr(kiro_hooks.os, "access", lambda p, m: p in installed or access(p, m))

    for bash in (r"C:\kc test (x86)\Git\bin\bash.exe", r"C:\kc test\Git\bin\bash.exe"):
        installed.add(bash)
        for hook in (plain, spaced):
            command = _line(hook)
            assert command == f'{cmd} /d /c call "{bash}" "{hook}"'
            assert kiro_hooks._spec_hook_script(command) == str(hook)
        assert _line(other) == str(other)
        # Only a script the writer hands to bash reads back to its path.
        assert kiro_hooks._spec_hook_script(f'{cmd} /d /c call "{bash}" "{other}"') == (
            f'{cmd} /d /c call "{bash}" "{other}"'
        )

    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", {}.get)
    assert _line(plain) == str(plain)
    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", {"cmd": cmd}.get)
    installed.clear()
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert _line(plain) == str(plain)
        assert _line(spaced) == f'{cmd} /d /c "{spaced}"'
        assert _line(other) == str(other)

    def warned(hook: Path) -> int:
        return sum(
            r.name == kiro_hooks.agent_mod.logger.name
            and "file association" in r.getMessage()
            and repr(str(hook)) in r.getMessage()
            for r in caplog.records
        )

    assert (warned(plain), warned(spaced), warned(other)) == (1, 1, 0)
    # It names the folders searched, and says what a per-user install is: not used.
    assert r"under C:\kc test\Git or C:\kc test (x86)\Git" in caplog.text
    assert "a Git installed for the current user only is not used" in caplog.text


@pytest.mark.skipif(sys.platform != "win32", reason="cmd, PowerShell and Git for Windows")
@pytest.mark.xdist_group("kiro_hooks_windows_shells")
@pytest.mark.parametrize("code", [0, 2])
def test_a_shell_script_hook_reads_its_event_and_returns_its_exit_code_in_each_windows_shell(
    code: int, tmp_path: Path
) -> None:
    """Each Windows hook shell runs the written ``.sh`` command with the event on stdin;
    each returns the script's exit code."""
    installs = [
        PureWindowsPath(d).parent / "bin" / "bash.exe" for d in platform_compat._WINDOWS_GIT_DIRS
    ]
    if not any(Path(bash).is_file() for bash in installs):
        pytest.skip("Git for Windows is not in its install folder on this host")
    root = tmp_path.resolve()
    event = '{"hook_event_name": "preToolUse", "tool_name": "execute_bash"}'
    for folder in ("plain", "a b"):
        marker = root / folder / "event.json"
        hook = root / folder / "guard.sh"
        hook.parent.mkdir()
        hook.write_text(f"cat > '{marker.as_posix()}'\nexit {code}\n", newline="\n")
        for name, args, shell in _windows_runs(_written(hook)):
            marker.unlink(missing_ok=True)
            done = subprocess.run(
                args,
                shell=shell,
                cwd=root,
                input=event.encode(),
                capture_output=True,
                timeout=default_timeout(),
            )
            assert marker.read_text(encoding="utf-8") == event, (folder, name, done)
            assert done.returncode == code, (folder, name, done)


#: Every function in the module that builds an entry with a ``command`` key, and why
#: its value may be what it is. A new one must be added here, after deciding whether
#: what it builds reaches a kiro-cli spec.
_COMMAND_ENTRY_BUILDERS = {
    "_merge_kiro_hooks": "the one writer of user hooks into the spec, quoted by _spec_hook_command",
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
