"""Regression guard for the bundled Windows ``kirocrew.cmd`` launcher's Python env.

Background
----------
``packaging/build-desktop.sh`` writes the Windows backend bundle's launcher,
``<bundle>\\bin\\kirocrew.cmd``, with a single ``printf``.  Like the POSIX
launcher it must clear an inherited ``PYTHONPATH``/``PYTHONHOME`` before the
bundled ``python.exe`` starts: forwarded as-is, ``kirocrew token`` or ``kirocrew
stop`` run from a development shell imports checkout code mixed into the
shipped backend.  The desktop shell's own scrub
(``website/electron/gateway-env.js``) never runs for these direct invocations,
and on Windows the shell unwraps the ``.cmd`` to ``python.exe`` anyway, so the
``.cmd`` is the one place a direct caller is covered.

Why this test exists
--------------------
There is no Windows interpreter to run the shim against in the Linux suite, and
``cmd.exe`` is not available either, so this renders the ``printf`` format the
build script uses (the real one, extracted; a revert is what runs here) and
asserts the shim's line sequence: the deletions come before the interpreter
line, inside ``setlocal`` so a user's interactive ``cmd`` window keeps its own
variables.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
import venv
import zipfile
from pathlib import Path

import pytest

from kiro_crew.testing.wait import default_timeout

SCRIPT = Path(__file__).parent.parent / "packaging" / "build-desktop.sh"
BUILD_WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "build.yml"
RELOCATE = Path(__file__).parent.parent / "packaging" / "relocate_windows_scripts.py"


def _render_cmd_launcher(subdir: str = "bin") -> list[str]:
    """Extract the ``printf`` format for ``<subdir>/kirocrew.cmd`` and render its lines.

    Rendering mirrors what the shell does with a single-quoted ``printf`` format
    and no arguments: ``%%`` -> ``%``, ``\\\\`` -> ``\\``, ``\\r\\n`` -> CRLF.  The
    shell itself is not invoked so the check runs on every platform.
    """
    # The build script holds non-ASCII text, so the Windows code page cannot
    # decode it: pin the encoding.
    text = SCRIPT.read_text(encoding="utf-8")
    m = re.search(
        rf"printf '([^']*)' > \"\$out/{subdir}/kirocrew\.cmd\"",
        text,
    )
    assert m, f"{subdir}/kirocrew.cmd printf not found in packaging/build-desktop.sh"
    fmt = m.group(1)
    rendered = fmt.replace("%%", "%").replace("\\\\", "\\").replace("\\r\\n", "\r\n")
    assert rendered.endswith("\r\n"), "every .cmd line must end in CRLF"
    lines = rendered.split("\r\n")[:-1]
    assert all("\n" not in line and "\r" not in line for line in lines), lines
    return lines


def _workflow_cmd_launcher(subdir: str = "bin") -> list[str]:
    """The Windows installer workflow writes its own copy of the shim.

    ``build.yml`` builds the Windows backend in PowerShell and writes
    ``kirocrew.cmd`` with ``Set-Content -Value @('line', ...)``; that copy is
    what the installer smoke actually boots, so it has to carry the same lines
    as the ``printf`` in ``build-desktop.sh``.  Pull the array's single-quoted
    elements out (PowerShell single quotes have no escapes to undo here).
    """
    text = BUILD_WORKFLOW.read_text(encoding="utf-8")
    m = re.search(
        rf"\(Join-Path \$out \"{subdir}\\kirocrew\.cmd\"\) `\s*\n\s*-Value @\(([^\n]*)\)",
        text,
    )
    assert m, f"{subdir}\\kirocrew.cmd Set-Content not found in .github/workflows/build.yml"
    return re.findall(r"'([^']*)'", m.group(1))


def test_bundle_replaces_the_pip_scripts_launcher_in_both_writers():
    """Neither bundle writer may ship pip's ``Scripts\\kirocrew.exe``.

    pip writes that ``.exe`` with the BUILD machine's absolute ``python.exe``
    path in its shebang, so on any installed copy it fails with "Fatal error in
    launcher". Both writers must delete it (and any ``kirocrew-script.py``) and
    put the relocatable shim in its place, with the same lines as ``bin\\``'s:
    ``Scripts\\`` is one level below the bundle root too, so ``%~dp0..`` names
    the same interpreter.
    """
    script = SCRIPT.read_text(encoding="utf-8")
    assert re.search(
        r'rm -f "\$out/Scripts/kirocrew\.exe" "\$out/Scripts/kirocrew-script\.py"', script
    ), "build-desktop.sh must delete pip's Scripts/kirocrew.exe from the bundle"
    workflow = BUILD_WORKFLOW.read_text(encoding="utf-8")
    assert re.search(
        r'Remove-Item [^\n]*`\s*\n\s*-LiteralPath \(Join-Path \$out "Scripts\\kirocrew\.exe"\), '
        r'\(Join-Path \$out "Scripts\\kirocrew-script\.py"\)',
        workflow,
    ), "build.yml must delete pip's Scripts\\kirocrew.exe from the bundle"

    assert _render_cmd_launcher("Scripts") == _render_cmd_launcher("bin")
    assert _workflow_cmd_launcher("Scripts") == _render_cmd_launcher("bin")

    # The shim is written AFTER the deletion, so the removal cannot take it.
    assert script.index('rm -f "$out/Scripts/kirocrew.exe"') < script.index(
        '> "$out/Scripts/kirocrew.cmd"'
    )
    assert workflow.index('"Scripts\\kirocrew-script.py")') < workflow.index(
        '(Join-Path $out "Scripts\\kirocrew.cmd")'
    )


def test_build_workflow_writes_the_same_cmd_launcher():
    """The installer workflow's copy of the shim matches the packaging script's.

    Two writers of one file drift silently: the Windows smoke would keep booting
    the workflow's copy while the packaging script's copy is the one tested
    here.  Holding them to identical lines means a change to either fails until
    the other follows.
    """
    assert _workflow_cmd_launcher() == _render_cmd_launcher()


def test_cmd_launcher_clears_pythonpath_and_pythonhome_before_python_runs():
    """The deletions must precede the interpreter line."""
    lines = _render_cmd_launcher()

    python_idx = next(i for i, line in enumerate(lines) if '"%~dp0..\\python.exe"' in line)
    assert (
        'set "PYTHONPATH="' in lines[:python_idx]
    ), f"kirocrew.cmd still forwards PYTHONPATH to the bundled python.exe: {lines}"
    assert (
        'set "PYTHONHOME="' in lines[:python_idx]
    ), f"kirocrew.cmd still forwards PYTHONHOME to the bundled python.exe: {lines}"


def test_cmd_launcher_scopes_the_deletion_with_setlocal():
    """``setlocal`` keeps the scrub inside the shim.

    Without it, a batch file's ``set`` lands in the calling interactive
    ``cmd.exe``'s environment, so running ``kirocrew`` once would wipe the
    developer's own PYTHONPATH for the rest of their session.
    """
    lines = _render_cmd_launcher()

    assert lines[0] == "@echo off", lines
    first_set = next(i for i, line in enumerate(lines) if line.startswith("set "))
    assert (
        "setlocal" in lines[:first_set]
    ), f"setlocal must come before the first `set` so the scrub does not leak: {lines}"


def test_cmd_launcher_keeps_the_module_invocation_contract():
    """The interpreter line is unchanged: ``-s -P -m kiro_crew %*``.

    ``gateway-recovery.js`` unwraps this shim to the same argv for the desktop
    shell's own spawn, so the two must keep agreeing; and no ``-E`` here either,
    since that would also drop PYTHONUTF8 and the bytecode knobs the shell hands
    down.
    """
    lines = _render_cmd_launcher()

    assert lines[-1] == '"%~dp0..\\python.exe" -s -P -m kiro_crew %*', lines


# --- every other pip console-script launcher in Scripts\ --------------------
#
# pip writes each ``Scripts\<name>.exe`` as distlib's launcher stub, then
# ``#!<interpreter>`` with no newline before it, then a zip holding
# ``__main__.py``. At bundle build time ``<interpreter>`` is the build machine's
# absolute ``python.exe``, so on a user's host the launcher exits 1 silently.

_STUB = b"MZ\x90\x00" + bytes(range(256)) * 4 + b"PAPADDINGXXPAD\x00\x00"
_FROZEN = "D:\\a\\KiroCrew\\KiroCrew\\website\\electron\\backend-dist\\kirocrew-backend\\python.exe"
_MAIN = (
    "# -*- coding: utf-8 -*-\nimport re\nimport sys\nfrom httpx import main\n"
    "if __name__ == '__main__':\n"
    "    sys.argv[0] = re.sub(r'(-script\\.pyw|\\.exe)?$', '', sys.argv[0])\n"
    "    sys.exit(main())\n"
)


def _load_relocate():
    spec = importlib.util.spec_from_file_location("relocate_windows_scripts", RELOCATE)
    assert spec is not None and spec.loader is not None, f"{RELOCATE} is missing"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _launcher(shebang: str, members: dict[str, str], stub: bytes = _STUB) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in members.items():
            zf.writestr(name, body)
    return stub + b"#!" + shebang.encode() + b"\n" + buf.getvalue()


def test_relocates_every_frozen_pip_launcher_and_leaves_native_exes(tmp_path: Path) -> None:
    relocate = _load_relocate()
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (scripts / "httpx.exe").write_bytes(_launcher(_FROZEN, {"__main__.py": _MAIN}))
    quoted = '"C:\\Program Files\\build\\python.exe"'
    (scripts / "pwcpp-cli.exe").write_bytes(_launcher(quoted, {"__main__.py": _MAIN}))
    native = _STUB + b"native uv binary, no shebang, no zip"
    (scripts / "uv.exe").write_bytes(native)
    (scripts / "kirocrew.cmd").write_bytes(b"left alone\r\n")

    replaced = relocate.relocate_scripts(tmp_path)

    assert replaced == ["httpx", "pwcpp-cli"]
    assert sorted(p.name for p in scripts.iterdir()) == [
        "httpx-script.py",
        "httpx.exe",
        "kirocrew.cmd",
        "pwcpp-cli-script.py",
        "pwcpp-cli.exe",
        "uv.exe",
    ]
    assert (scripts / "uv.exe").read_bytes() == native
    assert (scripts / "kirocrew.cmd").read_bytes() == b"left alone\r\n"
    assert (scripts / "httpx-script.py").read_text(encoding="utf-8") == _MAIN

    # The same stub, now naming the interpreter one level up from Scripts\,
    # and a zip whose only member is the bootstrap.
    raw = (scripts / "httpx.exe").read_bytes()
    assert raw.startswith(_STUB + b'#!"<launcher_dir>\\..\\python.exe" -I -S -B\n')
    with zipfile.ZipFile(scripts / "httpx.exe") as zf:
        assert zf.namelist() == ["__main__.py"]

    assert relocate.frozen_launchers(scripts) == []


_ARGV_MAIN = (
    "import json, os, sys\n"
    "print(json.dumps([sys.argv[1:], 'PYTHONPATH' in os.environ, 'PYTHONHOME' in os.environ,"
    " sys.flags.no_user_site, sys.flags.safe_path, sys.flags.dont_write_bytecode]))\n"
    "sys.exit(int(os.environ.get('KC_EXIT', '0')))\n"
)

#: The filer's cases in one argument list: a control, then each character
#: cmd.exe reads in an argument.
_ARGUMENTS = ["a b", "c", "a&type<nul>marker", "x|y", "x^y", "50% of %KCVAR%"]


def _child_env(**pins: str) -> dict[str, str]:
    # Drop every host PYTHON* setting (the suite's pycache redirect too), so write no bytecode.
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    return {**env, "PYTHONDONTWRITEBYTECODE": "1", **pins}


def test_a_relocated_launcher_runs_the_script_with_the_callers_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pip's stub on Windows if found, else what it starts: ``python -I -S -B <launcher>``."""
    stub = Path(sys.prefix, "Lib", "site-packages", "pip", "_vendor", "distlib", "t64.exe")
    native = os.name == "nt" and stub.is_file()
    relocate = _load_relocate()
    # The bundle's layout, under a folder with a space: python.exe at the root.
    root = tmp_path / "Kiro Crew"
    scripts = root / "Scripts"
    if native:
        venv.create(root, with_pip=False)
        shutil.copy(scripts / "python.exe", root / "python.exe")
    else:
        scripts.mkdir(parents=True)
    launcher = _launcher(
        _FROZEN, {"__main__.py": _ARGV_MAIN}, stub.read_bytes() if native else _STUB
    )
    (scripts / "show.exe").write_bytes(launcher)
    assert relocate.relocate_scripts(root) == ["show"]
    work = tmp_path / "work"
    work.mkdir()
    command = [sys.executable, "-I", "-S", "-B", str(scripts / "show.exe")]
    if native:
        # A caller's lookup: Windows' default extensions, from an empty folder.
        monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        monkeypatch.chdir(work)
        found = shutil.which("show", path=str(scripts))
        assert found is not None
        command = [found]
    # Host PYTHON* settings are dropped; the scrub's subjects and UTF-8 output are pinned.
    env = _child_env(
        PYTHONPATH=str(tmp_path),
        PYTHONHOME=str(tmp_path / "none"),
        KC_EXIT="3",
        KCVAR="EXPANDED",
        PYTHONIOENCODING="utf-8",
    )

    result = subprocess.run(
        [*command, *_ARGUMENTS],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        check=False,
    )

    assert json.loads(result.stdout) == [_ARGUMENTS, False, False, 1, True, 1], result.stderr
    assert result.returncode == 3
    assert not (work / "marker").exists()


def test_a_frozen_launcher_without_a_payload_fails_the_build(tmp_path: Path) -> None:
    relocate = _load_relocate()
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (scripts / "odd.exe").write_bytes(_launcher(_FROZEN, {"other.py": "pass\n"}))

    with pytest.raises(SystemExit) as exc:
        relocate.main(["--root", str(tmp_path)])

    assert exc.value.code != 0
    assert (scripts / "odd.exe").exists()


def test_both_writers_relocate_the_remaining_launchers_after_the_kirocrew_shim() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    call = '"$out/python.exe" -B -s "$ROOT/packaging/relocate_windows_scripts.py" --root "$out"'
    assert call in script, "build-desktop.sh must relocate every Scripts\\*.exe launcher"
    assert script.index('> "$out/Scripts/kirocrew.cmd"') < script.index(call)

    workflow = BUILD_WORKFLOW.read_text(encoding="utf-8")
    call = "& $python -B -s packaging/relocate_windows_scripts.py --root $out"
    assert call in workflow, "build.yml must relocate every Scripts\\*.exe launcher"
    assert workflow.index('(Join-Path $out "Scripts\\kirocrew.cmd")') < workflow.index(call)
    after = workflow[workflow.index(call) + len(call) :].lstrip().splitlines()[0]
    assert after.startswith("if ($LASTEXITCODE -ne 0)"), after


# --- bin\kirocrew.exe: the CLI entry no shell parses ------------------------

windows_only = pytest.mark.skipif(os.name != "nt", reason="runs the bundle's Windows launchers")

_FAKE_CLI = """\
import json, os, sys, time
if os.environ.get("KC_WAIT"):
    try:
        open(os.environ["KC_WAIT"], "w").close()
        time.sleep(60)
    except KeyboardInterrupt:
        sys.exit(42)
print(json.dumps({"argv": sys.argv[1:], "PYTHONPATH": os.environ.get("PYTHONPATH"),
    "PYTHONHOME": os.environ.get("PYTHONHOME"), "kept": os.environ.get("KC_KEEP"),
    "flags": [sys.flags.no_user_site, sys.flags.safe_path], "orig": sys.orig_argv}))
code = int(os.environ.get("KC_EXIT", "0"))
sys.exit(code - (1 << 32) if code >= 1 << 31 else code)
"""

_THREE_LINES = "line one\nline two\nline three"


def _distlib_stub() -> bytes:
    for wheel in Path(sys.base_prefix, "Lib", "ensurepip", "_bundled").glob("pip-*.whl"):
        with zipfile.ZipFile(wheel) as zf:
            return zf.read("pip/_vendor/distlib/t64.exe")
    return Path(sys.prefix, "Lib/site-packages/pip/_vendor/distlib/t64.exe").read_bytes()


def _cli_bundle(root: Path, stub: bytes) -> None:
    """A bundle tree with pip's stub, run through the real build step."""
    distlib = root / "Lib" / "site-packages" / "pip" / "_vendor" / "distlib"
    distlib.mkdir(parents=True, exist_ok=True)
    (distlib / "t64.exe").write_bytes(stub)
    assert _load_relocate().main(["--root", str(root)]) == 0


def _windows_bundle(tmp_path: Path) -> Path:
    """A runnable bundle, both launchers in ``bin\\``, under a non-ASCII folder."""
    root = tmp_path / "Kiro Crew \u00e9\u4e2d"
    venv.create(root, with_pip=False)
    shutil.copy(root / "Scripts" / "python.exe", root / "python.exe")
    package = root / "Lib" / "site-packages" / "kiro_crew"
    package.mkdir(parents=True)
    (package / "__init__.py").write_bytes(b"")
    (package / "__main__.py").write_text(_FAKE_CLI, encoding="utf-8")
    _cli_bundle(root, _distlib_stub())
    shim = "".join(f"{line}\r\n" for line in _render_cmd_launcher())
    (root / "bin" / "kirocrew.cmd").write_bytes(shim.encode("ascii"))
    return root


def _run_cli(command: list[str], cwd: Path, **options: object) -> subprocess.CompletedProcess[str]:
    env = _child_env(
        PYTHONPATH=str(cwd),
        PYTHONHOME=str(cwd / "none"),
        KC_KEEP="kept",
        KC_EXIT=str(options.pop("exit_code", 0)),
        KCVAR="EXPANDED",
    )
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=default_timeout(),
        check=False,
        **options,
    )


def test_the_build_step_writes_one_cli_launcher_into_bin(tmp_path: Path) -> None:
    _cli_bundle(tmp_path, _STUB)

    raw = (tmp_path / "bin" / "kirocrew.exe").read_bytes()
    assert raw.startswith(_STUB + b'#!"<launcher_dir>\\..\\python.exe" -I -S -B\n')
    assert sorted(path.name for path in (tmp_path / "bin").iterdir()) == ["kirocrew.exe"]


def _exe_child_argv(root: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> list[str]:
    """What ``bin\\kirocrew.exe``'s ``__main__.py`` starts, run without the stub."""
    calls: list[list[str]] = []
    launcher = root / "bin" / "kirocrew.exe"
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "call", lambda argv: calls.append(argv) or 0)
        patch.setattr(signal, "signal", lambda *_: None)
        patch.setattr(sys, "argv", [str(launcher), *args])
        patch.setenv("PYTHONPATH", "dropped")
        patch.delenv("PYTHONHOME", raising=False)  # restored after the bootstrap's pop
        with pytest.raises(SystemExit) as stopped:
            runpy.run_path(str(launcher), run_name="__main__")
        assert "PYTHONPATH" not in os.environ
    assert stopped.value.code == 0
    (argv,) = calls
    return argv


@pytest.mark.parametrize(
    ("content", "module"),
    [
        (None, "kiro_crew"),
        (b"kiro_crew", "kiro_crew"),
        (b"kirocrew_amazon", "kirocrew_amazon"),
        (b"kirocrew_amazon\n", "kirocrew_amazon"),
        (b"kirocrew_amazon\r\n", "kirocrew_amazon"),
        (b"", "kiro_crew"),
        (b"os", "kiro_crew"),
        (b"kirocrew_", "kiro_crew"),
        (b"kirocrew_Amazon", "kiro_crew"),
        (b"kirocrew_amazon.sub", "kiro_crew"),
        (b" kirocrew_amazon", "kiro_crew"),
        (b"kirocrew_amazon \n", "kiro_crew"),
        (b"kirocrew_amazon\n\n", "kiro_crew"),
        (b"kirocrew_amazon\nkirocrew_other", "kiro_crew"),
        (b"\xef\xbb\xbfkirocrew_amazon", "kiro_crew"),
        (b"kirocrew_" + b"a" * 56, "kiro_crew"),
        (b"kirocrew_" + b"a" * 500, "kiro_crew"),
    ],
)
def test_the_module_file_beside_the_exe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes | None, module: str
) -> None:
    _cli_bundle(tmp_path, _STUB)
    if content is not None:
        (tmp_path / "bin" / "kirocrew-module.txt").write_bytes(content)

    argv = _exe_child_argv(tmp_path, monkeypatch, "gateway")

    assert argv == [sys.executable, "-s", "-P", "-m", module, "gateway"]


def test_only_the_launchers_own_folder_names_the_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file in the current folder or on ``PATH`` is not read; a folder is ignored."""
    _cli_bundle(tmp_path / "bundle", _STUB)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kirocrew-module.txt").write_bytes(b"kirocrew_planted")
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("PATH", str(elsewhere))

    assert _exe_child_argv(tmp_path / "bundle", monkeypatch)[-1] == "kiro_crew"
    (tmp_path / "bundle" / "bin" / "kirocrew-module.txt").mkdir()
    assert _exe_child_argv(tmp_path / "bundle", monkeypatch)[-1] == "kiro_crew"


def test_python_callers_get_the_bundle_exe_and_unwrap_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Callers that pass free text get the ``.exe``; MCP spawns skip both launchers."""
    from kiro_crew import agent, env_own_kirocrew, platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "kirocrew.cmd").write_bytes(b"@echo off\r\n")
    assert agent._kirocrew_bin_subpath(tmp_path) == tmp_path / "bin" / "kirocrew.cmd"

    _cli_bundle(tmp_path, _STUB)
    launcher = tmp_path / "bin" / "kirocrew.exe"
    assert agent._kirocrew_bin_subpath(tmp_path) == launcher
    monkeypatch.setattr(agent, "_resolve_kirocrew_bin", lambda: str(launcher))
    monkeypatch.setattr(agent, "_interpreter_runnable", lambda path: True)
    command, args = agent._kirocrew_mcp_invocation("mcp-core")
    assert Path(command) == tmp_path / "python.exe"
    assert args[-3:] == ["-m", "kiro_crew", "mcp-core"]
    # Not one of the agent shells' own launchers, which doctor treats differently.
    assert env_own_kirocrew.exe_interpreter(str(launcher)) is None


# --- A gateway started by either launcher is known as ours -------------------

_BUNDLE = "C:\\Program Files\\Kiro Crew\\resources\\backend"

#: The gateway's command line, with the interpreter as the ``.cmd`` spells it and
#: as Python may resolve it for the ``.exe``'s child.
#: ``website/electron/test/gateway-stop.test.js`` holds the desktop app's check to
#: the same two.
_CMD_LINE = f'"{_BUNDLE}\\bin\\..\\python.exe" -s -P -m kiro_crew gateway'
_RESOLVED_LINE = f'"{_BUNDLE}\\python.exe" -s -P -m kiro_crew gateway'


@pytest.fixture(params=["cmd", "exe", "exe-resolved"])
def launched(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str]:
    """The command line a launcher gives a gateway, and the launcher's path."""
    if request.param == "cmd":
        (shim,) = [row for row in _render_cmd_launcher() if "python.exe" in row]
        line = shim.replace("%~dp0", f"{_BUNDLE}\\bin\\").replace("%*", "gateway")
        assert line == _CMD_LINE
        return line, f"{_BUNDLE}\\bin\\kirocrew.cmd"
    _cli_bundle(tmp_path, _STUB)
    argv = _exe_child_argv(tmp_path, monkeypatch, "gateway")
    resolved = request.param == "exe-resolved"
    python = f"{_BUNDLE}\\python.exe" if resolved else f"{_BUNDLE}\\bin\\..\\python.exe"
    line = subprocess.list2cmdline([python, *argv[1:]])
    assert line == (_RESOLVED_LINE if resolved else _CMD_LINE)
    return line, f"{_BUNDLE}\\bin\\kirocrew.exe"


def _as_windows_process(monkeypatch: pytest.MonkeyPatch, line: str) -> None:
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "process_command_line", lambda pid: line)


def test_stop_knows_the_gateway(launched: tuple[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import port_resolution

    _as_windows_process(monkeypatch, launched[0])

    assert port_resolution._is_kirocrew_process(4321)


def test_the_gateway_lock_knows_the_gateway(
    launched: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import gateway_lock

    _as_windows_process(monkeypatch, launched[0])

    assert not gateway_lock._command_line_is_not_a_gateway(4321)


def test_the_deny_floor_protects_the_gateway(launched: tuple[str, str]) -> None:
    from kiro_crew.security.deny_gate import is_denied

    line, launcher = launched
    verb = "st" "op"
    for command in (
        f'"{launcher}" {verb}',
        line.replace("gateway", verb),
        "taskkill /f /im kirocrew.exe",
    ):
        assert is_denied(command) is not None, command


@windows_only
def test_both_launchers_start_the_same_gateway_command(tmp_path: Path) -> None:
    root = _windows_bundle(tmp_path)

    lines = [
        json.loads(_run_cli([str(root / "bin" / name), "gateway"], tmp_path).stdout)["orig"]
        for name in ("kirocrew.cmd", "kirocrew.exe")
    ]

    assert lines[0][1:] == lines[1][1:] == ["-s", "-P", "-m", "kiro_crew", "gateway"]
    first, second = (os.path.normcase(os.path.normpath(line[0])) for line in lines)
    assert first == second


@windows_only
def test_the_exe_keeps_a_multi_line_argument_that_the_cmd_cuts(tmp_path: Path) -> None:
    """Before and after, one bundle: the ``.cmd`` still exits 0 after losing text."""
    root = _windows_bundle(tmp_path)
    arguments = [_THREE_LINES, "--later"]

    before = _run_cli([str(root / "bin" / "kirocrew.cmd"), *arguments], tmp_path)
    after = _run_cli([str(root / "bin" / "kirocrew.exe"), *arguments], tmp_path)

    assert before.returncode == 0, before.stderr
    assert "--later" not in json.loads(before.stdout)["argv"], before.stdout
    assert json.loads(after.stdout)["argv"] == arguments, after.stderr


@windows_only
@pytest.mark.parametrize("exit_code", [0, 3, 0xC000013A])
def test_the_exe_passes_arguments_environment_and_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int
) -> None:
    root = _windows_bundle(tmp_path)
    work = tmp_path / "work"
    (work / "kiro_crew").mkdir(parents=True)  # -P: the caller's folder is not imported
    (work / "kiro_crew" / "__main__.py").write_text("raise SystemExit(9)\n", encoding="utf-8")
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    monkeypatch.chdir(work)
    found = shutil.which("kirocrew", path=str(root / "bin"))
    assert found is not None and found.lower().endswith(".exe"), found
    arguments = [
        _THREE_LINES,
        'say "hi" now',
        '{"a": "b c"}',
        "",
        "a&type<nul>marker",
        "x|y",
        "x^y",
        "50% of %KCVAR%",
        "\u4e2d\u6587 \U0001f98b",
        "x" * 12000,
        "--later",
    ]

    result = _run_cli(
        [found, *arguments],
        work,
        exit_code=exit_code,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )

    assert result.returncode == exit_code, result.stderr
    report = json.loads(result.stdout)
    del report["orig"]
    assert report == {
        "argv": arguments,
        "PYTHONPATH": None,
        "PYTHONHOME": None,
        "kept": "kept",
        "flags": [1, True],
    }
    assert not (work / "marker").exists()


#: Runs in a console of its own, so its Ctrl+C reaches only the launcher's tree.
_CTRL_C_DRIVER = """\
import ctypes, os, signal, subprocess, sys, time
ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)  # undo an inherited ignore
ready = sys.argv[2]
child = subprocess.Popen([sys.argv[1]], env={**os.environ, "KC_WAIT": ready})
deadline = time.monotonic() + 40
while not os.path.exists(ready):
    if time.monotonic() > deadline or child.poll() is not None:
        sys.exit(98)
    time.sleep(0.05)
signal.signal(signal.SIGINT, signal.SIG_IGN)
ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0)
sys.exit(child.wait(timeout=40))
"""


@windows_only
def test_ctrl_c_reaches_the_cli_and_its_exit_code_returns(tmp_path: Path) -> None:
    root = _windows_bundle(tmp_path)

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            _CTRL_C_DRIVER,
            str(root / "bin" / "kirocrew.exe"),
            str(tmp_path / "ready"),
        ],
        env=_child_env(),
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        timeout=default_timeout(),
        check=False,
    )

    assert result.returncode == 42
