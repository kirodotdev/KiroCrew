"""The >= 3.12 floor must not turn a supported host or an upgrade into a dead end.

Raising ``requires-python`` is only half a floor bump. Every host-facing entry point
carries its OWN copy of two decisions -- "is this interpreter good enough" and "is
this venv still reusable" -- and each one fails differently when it is missed:

* A probe that ends in ``die``/``exit`` turns a host that would install into one
  that aborts. The distro ``python3`` does not clear the floor everywhere (Ubuntu
  22.04 ships 3.10), so the package-manager branch alone is not sufficient.
* A venv reused on its executability alone makes ``pip install -e .`` refuse the
  package ("Requires-Python >=3.12"), so a documented ``git pull && bash install.sh``
  upgrade dead-ends with no way forward.

The table these tests enforce, one row per entry point:

===================== ============= ======================== ==================
entry point           floor-gated?  provisions when missing  venv reuse gated
===================== ============= ======================== ==================
``install.sh``        yes           ``_bootstrap_python``    yes
``setup.sh``          yes           ``ensure-python.sh``     yes
``cloud-install.sh``  yes           ``ensure-python.sh``     yes
``cli.sh``            yes           ``uv``                   by construction
``ensure-python.sh``  yes           ``mise``                 n/a
``install.ps1``       yes           winget / choco 3.12      n/a (no venv)
``Makefile``          yes           ``ensure-python.sh``     yes
``make.ps1``          yes           advises (dev build)      yes
``minimal_install``   yes           advises (documented)     n/a
===================== ============= ======================== ==================

The last two advise rather than provision on purpose: ``make.ps1`` is the developer
build path and offers ``-Py <path>`` instead, and ``minimal_install.sh`` declares
"Prerequisites: Python 3.12+" as its contract.

These tests pin each decision at the source, because none is reachable from a unit
test on this host: the shell paths need a distro whose archive lacks python3.12, and
the reuse paths need a pre-3.12 venv.
"""

from __future__ import annotations

import functools
import io
import os
import re
import struct
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest
from installer_test_helpers import run_bounded

from kiro_crew import dep_sync

REPO = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO / "install.sh"
SETUP_SH = REPO / "setup.sh"
CLOUD_INSTALL_SH = REPO / "cloud-install.sh"
INSTALL_PS1 = REPO / "install.ps1"
MAKE_PS1 = REPO / "make.ps1"

# The predicate the shell installers use to decide a venv is still reusable.
_VENV_FLOOR_PROBE = "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"


def _discover_venv_owners() -> list[Path]:
    """Every shell entry point that assigns `_venv=`, found rather than listed.

    A hand-kept list can miss an owner (`minimal_install.sh` owns `$REPO_DIR/.venv`);
    discovery covers a new installer, or one that grows a venv, the moment it lands.
    """
    owners = []
    for script in sorted(REPO.glob("*.sh")):
        body = script.read_text(encoding="utf-8")
        if '_venv="' in body and '"$_venv/bin/pip"' in body:
            owners.append(script)
    assert owners, "no venv-owning shell installer found -- the discovery is broken"
    return owners


# Entry points that own a venv and so must gate its reuse.
_VENV_OWNERS = _discover_venv_owners()
_VENV_OWNER_IDS = [p.name for p in _VENV_OWNERS]


def test_the_venv_owner_discovery_sees_every_known_installer():
    """A floor under the discovery itself, so a broken glob cannot pass vacuously."""
    found = {p.name for p in _VENV_OWNERS}
    assert {
        "install.sh",
        "setup.sh",
        "cloud-install.sh",
        "minimal_install.sh",
    } <= found, f"venv-owner discovery missed a known installer: {sorted(found)}"


# Entry points that run from a clone and so can delegate to the repo's bootstrap,
# paired with the variable each one's own probe assigns the interpreter to. The
# variable is what makes the reachability assertion below meaningful: the bootstrap
# has to be guarded on THAT probe having come up empty.
_CLONE_LOCAL = [(SETUP_SH, "_py"), (CLOUD_INSTALL_SH, "PY")]
_CLONE_LOCAL_IDS = [p.name for p, _ in _CLONE_LOCAL]


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


# install.sh: no probe may end in `die` without trying the bootstrap first


def test_install_sh_defines_a_python_bootstrap():
    """The fallback has to exist before any branch can lean on it."""
    body = INSTALL_SH.read_text(encoding="utf-8")
    assert "_bootstrap_python() {" in body
    # It must provision the version the rest of the script targets, not a literal
    # that can drift away from PYTHON_VERSION.
    bootstrap = body.split("_bootstrap_python() {", 1)[1].split("\n}", 1)[0]
    assert 'mise install "python@$PYTHON_VERSION"' in bootstrap
    assert "_find_python" in bootstrap, "the bootstrap must re-probe, not set _py itself"


def test_every_install_sh_python_probe_tries_the_bootstrap_before_dying():
    """A `_find_python || die` with no bootstrap aborts a supported host.

    On Ubuntu 22.04 `apt install python3` gives 3.10, below the floor.
    """
    offenders = []
    for number, line in enumerate(_lines(INSTALL_SH), start=1):
        if "_find_python ||" not in line:
            continue
        if "_bootstrap_python" in line:
            continue
        offenders.append(f"{number}: {line.strip()}")
    assert not offenders, "these probes abort instead of provisioning Python 3.12:\n" + "\n".join(
        offenders
    )


def test_install_sh_has_no_bare_die_for_a_missing_interpreter():
    """The no-package-manager branch must provision too, not just advise."""
    body = INSTALL_SH.read_text(encoding="utf-8")
    no_pkg_mgr = body.split("no package manager detected", 1)[0].rsplit("else", 1)[1]
    assert "_bootstrap_python" in no_pkg_mgr


# setup.sh / cloud-install.sh: delegate to the repo's own bootstrap


@pytest.mark.parametrize(("script", "var"), _CLONE_LOCAL, ids=_CLONE_LOCAL_IDS)
def test_clone_local_installers_provision_before_giving_up(script, var):
    """Both run from a clone, so `ensure-python.sh` is right there to be used.

    The guard is asserted, not just the call: it must require the probe's own
    variable to be empty, or the fallback is dead code.
    """
    body = script.read_text(encoding="utf-8")
    guard = re.compile(
        r'if \[ -z "\$'
        + re.escape(var)
        + r'" \]\s*&&\s*\[ -f "[^"]*ensure-python\.sh" \]\s*&&\s*_has_provisioner; then'
    )
    assert guard.search(body), (
        f"{script.name} has no reachable `ensure-python.sh` fallback guarded on an "
        f"empty ${var} AND an already-installed provisioner -- it either gives up "
        "instead of provisioning, or can reach ensure-python.sh's fetch-and-run"
    )
    # And it must consume what the bootstrap recorded, not re-guess.
    assert "python-bin" in body


@pytest.mark.parametrize(("script", "var"), _CLONE_LOCAL, ids=_CLONE_LOCAL_IDS)
def test_the_bootstrap_attempt_precedes_the_give_up_branch(script, var):
    """A bootstrap after the exit is unreachable code, not a fallback."""
    body = script.read_text(encoding="utf-8")
    bootstrap_at = body.index("ensure-python.sh")
    # Keyed on the guidance URL, which is steadier than the failure line's wording.
    give_up = body.index("mise.jdx.dev/installing-mise.html")
    assert bootstrap_at < give_up


@pytest.mark.parametrize(("script", "var"), _CLONE_LOCAL, ids=_CLONE_LOCAL_IDS)
def test_the_provisioned_interpreter_is_revalidated_before_use(script, var):
    """`ensure-python.sh` recording a path is not proof the path clears the floor."""
    body = script.read_text(encoding="utf-8")
    tail = body[body.index("ensure-python.sh") :]
    assert (
        "version_info" in tail.split("fi", 1)[0] or "version_info >= (3,12)" in tail
    ), f"{script.name} adopts the recorded interpreter without re-checking the floor"


# Every venv owner: an existing venv is reusable only at >= 3.12


@pytest.mark.parametrize("script", _VENV_OWNERS, ids=_VENV_OWNER_IDS)
def test_venv_reuse_is_gated_on_the_interpreter_version(script):
    """Executable-ness is not enough: a 3.10 venv is executable and unusable."""
    body = script.read_text(encoding="utf-8")
    assert (
        _VENV_FLOOR_PROBE in body
    ), f"{script.name} decides venv reuse without checking the interpreter version"
    assert 'rm -rf "$_venv"' in body


@pytest.mark.parametrize("script", _VENV_OWNERS, ids=_VENV_OWNER_IDS)
def test_the_venv_reuse_probe_appears_before_the_first_pip_install(script):
    """A check that runs after pip has already been handed the venv is no check."""
    body = script.read_text(encoding="utf-8")
    probe_at = body.index(_VENV_FLOOR_PROBE)
    pip_at = body.index('"$_venv/bin/pip"')
    assert probe_at < pip_at


@pytest.mark.parametrize(
    ("reported", "reusable"),
    [("3.10.14", False), ("3.11.9", False), ("3.12.0", True), ("3.13.1", True)],
)
def test_the_reuse_probe_accepts_exactly_the_supported_interpreters(tmp_path, reported, reusable):
    """Run the real predicate against a stub interpreter, not a paraphrase of it.

    The stub reports a version and nothing else, which is all the predicate reads.
    """
    stub = tmp_path / "python"
    major, minor, micro = reported.split(".")
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        f"sys.version_info = ({major}, {minor}, {micro}, 'final', 0)\n"
        "exec(sys.argv[-1])\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    proc = subprocess.run(
        [sys.executable, str(stub), "-c", _VENV_FLOOR_PROBE],
        capture_output=True,
    )
    # The stub is driven through this suite's own interpreter so the test needs no
    # 3.10 build on the host; argv[-1] carries the predicate verbatim.
    assert (proc.returncode == 0) is reusable


# install.ps1: the Windows cloud client gates Python on the floor


def test_install_ps1_gates_python_on_the_floor_not_on_existence():
    """A bare `Have "python"` gate accepts a 3.10 that pip refuses later."""
    body = INSTALL_PS1.read_text(encoding="utf-8")
    assert "function Resolve-Python312" in body
    assert "sys.version_info >= (3, 12)" in body
    assert 'if (Have "python") {' not in body, (
        "install.ps1 still gates Python on existence alone, so a pre-3.12 "
        "interpreter is accepted and refused later by pip"
    )


def test_install_ps1_installs_the_pinned_python_when_none_qualifies():
    """The remedy has to be 3.12 specifically, on both package managers."""
    body = INSTALL_PS1.read_text(encoding="utf-8")
    assert "Python.Python.3.12" in body
    assert "choco install -y python312" in body
    # With no source named, a failing Store source makes winget install nothing.
    (winget,) = (line for line in _lines(INSTALL_PS1) if line.lstrip().startswith("winget install"))
    assert "--source winget" in winget


_POWERSHELL = Path(
    os.environ.get("SystemRoot", ""), "System32/WindowsPowerShell/v1.0/powershell.exe"
)


#: The package manager's exit code, and what install.ps1 then tells the person to do.
_PY_INSTALL_CASES = {
    0: "restart the shell",
    0x8A15002B: "restart the shell",  # winget: already installed and current
    0x8A15005E: "winget could not install Python 3.12 (exit 0x8A15005E)",
    1: "winget could not install Python 3.12 (exit 0x00000001)",
}


@pytest.mark.skipif(not _POWERSHELL.is_file(), reason="needs Windows PowerShell")
@pytest.mark.xdist_group(name="install_ps1_powershell")
@pytest.mark.parametrize(("code", "told"), _PY_INSTALL_CASES.items())
def test_install_ps1_asks_for_a_new_shell_only_when_python_was_installed(tmp_path, code, told):
    """A failed install was reported as a stale PATH, so the person restarted for ever."""
    body = INSTALL_PS1.read_text(encoding="utf-8")
    (succeeded,) = (
        line for line in _lines(INSTALL_PS1) if line.startswith("function Test-InstallerSucceeded(")
    )
    branch = body.split("    $pyInstall = $LASTEXITCODE\n", 1)[1].split("    Write-Ok ", 1)[0]
    script = tmp_path / "branch.ps1"
    script.write_text(
        "function Resolve-Python312 { return $null }\n"
        "function Write-Warn($msg) { Write-Output $msg }\n"
        f'{succeeded}\n$pm = "winget"\n$pyInstall = [int]0x{code:08X}\n{branch}',
        encoding="utf-8",
    )
    ran = run_bounded(
        [str(_POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        os.environ.copy(),
        cwd=str(tmp_path),
    )
    assert told in ran.stdout, ran.stderr
    assert ran.returncode == 1


def test_install_ps1_runs_pip_through_the_resolved_interpreter():
    """A bare `python -m pip` would undo the resolution the probe just did."""
    offenders = [
        f"{number}: {line.strip()}"
        for number, line in enumerate(_lines(INSTALL_PS1), start=1)
        if re.search(r"(?<![&$\w.-])python -m ", line)
    ]
    assert not offenders, "these calls bypass the resolved interpreter:\n" + "\n".join(offenders)


# install.ps1 / make.ps1: pywinpty, required on Windows, ships no 32-bit wheel, so a
# 32-bit interpreter that clears the version floor still sends pip to a source build.


def _windows_probes(script: Path) -> list[str]:
    """The Python one-liners the script runs on a candidate interpreter, verbatim."""
    body = script.read_text(encoding="utf-8")
    if script == INSTALL_PS1:
        fn = body.split("function Resolve-Python312 {", 1)[1].split("\n}", 1)[0]
        probes = re.findall(r'& \$candidate -c "([^"]+)"', fn)
    else:
        fn = body.split("function Test-PythonUsable($path) {", 1)[1].split("\n}", 1)[0]
        probes = [
            code.replace("$MinPyMajor", "3").replace("$MinPyMinor", "12")
            for code in re.findall(r'\$code = "([^"]+)"', fn)
        ]
    assert probes, f"{script.name} runs no probe"
    return probes


def _windows_probe_accepts(script: Path, maxsize: int, version: tuple[int, int, int]) -> bool:
    """Exec each probe in this process against a stand-in `sys`, the only module it imports.

    install.ps1 returns a candidate when every probe exits 0; make.ps1 when its probe prints ok.
    """
    stand_in = types.SimpleNamespace(version_info=version, maxsize=maxsize, exit=sys.exit)
    for code in _windows_probes(script):
        printed = io.StringIO()
        scope = {
            "__builtins__": {
                "__import__": lambda name, *_: {"sys": stand_in}[name],
                "print": functools.partial(print, file=printed),
            }
        }
        try:
            exec(code, scope)  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
        except SystemExit as stop:
            if stop.code != 0:
                return False
        if script == MAKE_PS1 and printed.getvalue().strip() != "ok":
            return False
    return True


@pytest.mark.parametrize("script", [INSTALL_PS1, MAKE_PS1], ids=lambda p: p.name)
@pytest.mark.parametrize(
    ("maxsize", "version", "usable"),
    [(2**63 - 1, (3, 12, 0), True), (2**31 - 1, (3, 12, 0), False), (2**63 - 1, (3, 11, 9), False)],
    ids=["64-bit-3.12", "32-bit-3.12", "64-bit-3.11"],
)
def test_the_windows_probes_accept_only_a_64_bit_interpreter(script, maxsize, version, usable):
    assert _windows_probe_accepts(script, maxsize, version) is usable


def _little_endian_units(fmt: str, buffer: bytes):
    assert fmt.startswith("<"), f"the probe does not ask for little-endian UTF-16: {fmt!r}"
    return struct.iter_unpack(fmt, buffer)


def _make_ps1_path_probe_output(expr: str, executable: str) -> str:
    body = MAKE_PS1.read_text(encoding="utf-8")
    fn = body.split("function Invoke-PathProbe(", 1)[1].split("\n}", 1)[0]
    (template,) = re.findall(r'\$code = "([^"]+)"', fn)
    code = template.replace("$expr", expr)
    stand_in = types.SimpleNamespace(executable=executable)
    real = {
        "os": __import__("os"),
        "struct": types.SimpleNamespace(iter_unpack=_little_endian_units),
    }
    printed = io.StringIO()
    scope = {
        "__builtins__": {
            "__import__": lambda name, *_: {"sys": stand_in, **real}[name],
            "print": functools.partial(print, file=printed),
            "str": str,
        }
    }
    exec(code, scope)  # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    return printed.getvalue().strip()


@pytest.mark.parametrize(
    "executable",
    [
        "C:\\kcrp\\Zo\u00eb\\Python312\\python.exe",
        "C:\\Users\\\u5f20\\py\\python.exe",
        "C:\\\U0001d518\\python.exe",
        "C:\\\ud800x\\python.exe",
    ],
    ids=["latin", "cjk", "astral", "lone-surrogate"],
)
def test_make_ps1_path_probes_survive_any_console_code_page(executable):
    out = _make_ps1_path_probe_output("sys.executable", executable)
    assert out.isascii()
    units = [int(unit) for unit in out.split(" ")]
    expected = executable.encode("utf-16-le", "surrogatepass")
    assert units == [
        int.from_bytes(expected[i : i + 2], "little") for i in range(0, len(expected), 2)
    ]


def test_make_ps1_reads_every_path_probe_through_the_ascii_channel():
    body = MAKE_PS1.read_text(encoding="utf-8")
    assert "print(sys.executable)" not in body
    assert "print(os.path.realpath(sys.executable))" not in body
    exprs = re.findall(r'Invoke-PathProbe \S+ @\([^)]*\) "([^"]+)"', body)
    assert sorted(exprs) == ["os.path.realpath(sys.executable)", "sys.executable"]


def test_make_ps1_reads_its_utf8_markers_as_utf8():
    body = MAKE_PS1.read_text(encoding="utf-8")
    fn = body.split("function Read-Marker($path) {", 1)[1].split("\n}", 1)[0]
    assert "Get-Content $path -First 1 -Encoding UTF8" in fn


# Windows PowerShell 5.1 reads a BOM-less script in the ANSI code page, where a
# UTF-8 em dash ends in a right double quote that closes a string early. The
# .github/ script is left out: Actions runs it under pwsh 7, which reads UTF-8.
_PS1_SCRIPTS = sorted(
    {*REPO.glob("*.ps1"), *(REPO / "scripts").glob("*.ps1"), *(REPO / "skills").glob("**/*.ps1")}
)


@pytest.mark.parametrize("script", _PS1_SCRIPTS, ids=lambda p: str(p.relative_to(REPO)))
def test_ps1_scripts_parse_in_windows_powershell_5_1(script):
    """A .ps1 a user runs is ASCII-only or carries a UTF-8 byte-order mark."""
    raw = script.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return
    offenders = [
        f"{number}: {line.decode('utf-8', 'replace').strip()}"
        for number, line in enumerate(raw.splitlines(), start=1)
        if any(byte > 0x7F for byte in line)
    ]
    assert not offenders, (
        f"{script.name} has non-ASCII bytes and no BOM, so Windows PowerShell 5.1 "
        "misreads it:\n" + "\n".join(offenders)
    )


def test_the_ps1_guard_covers_install_ps1():
    assert INSTALL_PS1 in _PS1_SCRIPTS


# Windows PowerShell 5.1 turns a stderr line from a native command whose output is
# redirected into a terminating error under "Stop" (PowerShell 7 does not), so a pip
# warning would end install.ps1 before the exit-code check that should decide.
_EXIT_CHECKED_NATIVE_CALLS = ("& $candidate -c ", "& $PyExe -m pip install ")


def test_install_ps1_runs_exit_checked_native_calls_under_continue():
    """Each such call sees "Continue"; the script-level "Stop" is restored after."""
    preference, outer = None, None
    calls = []
    for line in _lines(INSTALL_PS1):
        if line.startswith("function ") and not line.rstrip().endswith("}"):
            outer = preference
        elif line == "}" and outer is not None:
            preference, outer = outer, None
        match = re.fullmatch(r'\s*\$ErrorActionPreference = "(\w+)"\s*', line)
        if match:
            preference = match.group(1)
        elif line.lstrip().startswith(_EXIT_CHECKED_NATIVE_CALLS):
            calls.append((line.strip(), preference))
    for prefix in _EXIT_CHECKED_NATIVE_CALLS:
        assert any(call.startswith(prefix) for call, _ in calls), prefix
    offenders = [call for call, seen in calls if seen != "Continue"]
    assert not offenders, "these calls end the script on a stderr line in PS 5.1:\n" + "\n".join(
        offenders
    )
    assert preference == "Stop", "install.ps1 leaves its own preference lowered"


def test_install_ps1_hints_name_the_resolved_python():
    """pip puts ``kirocrew`` in a Scripts folder PATH may not hold; ``-m`` needs no PATH."""
    printed = [line for line in _lines(INSTALL_PS1) if re.match(r"\s*Write-(Warn|Info)\b", line)]
    hints = [line.strip() for line in printed if "cloud launch" in line]
    assert hints, "install.ps1 prints no cloud launch hint"
    offenders = [line for line in hints if "$PyExe -m kiro_crew cloud launch" not in line]
    assert not offenders, "these hints name a launcher PATH may not hold:\n" + "\n".join(offenders)


#: What ``python`` and ``py`` exit with (None: not on PATH), and the name to be found.
_PY_CASES = {
    "only-py": (None, 0, "py"),
    "python-fits": (0, 0, "python"),
    "python-too-old": (1, 0, "py"),
    "py-too-old": (None, 1, ""),
    "neither": (None, None, ""),
}


@pytest.fixture(scope="module")
def install_ps1_looks(tmp_path_factory):
    """One PowerShell runs the installer's own two functions for every case.

    Each stand-in answers both probes with its exit code, 0 fits and 1 does not, and
    notes whether the Python Install Manager would be allowed to install.
    """
    root = tmp_path_factory.mktemp("looks")
    for case, (python, py, _) in _PY_CASES.items():
        (root / case).mkdir()
        for name, code in (("python", python), ("py", py)):
            if code is not None:
                (root / case / f"{name}.cmd").write_text(
                    f'@>>"%~dp0{name}.txt" echo %PYTHON_MANAGER_AUTOMATIC_INSTALL%\n'
                    f"@exit /b {code}\n",
                    encoding="utf-8",
                )
    (have,) = (line for line in _lines(INSTALL_PS1) if line.startswith("function Have("))
    start = "function Resolve-Python312 {"
    resolve = INSTALL_PS1.read_text(encoding="utf-8").split(start, 1)[1].split("\n}", 1)[0]
    cases = ", ".join(f'"{case}"' for case in _PY_CASES)
    look = root / "look.ps1"
    look.write_text(
        # No search through every installed module for a name that is not there: it takes seconds.
        '$PSModuleAutoLoadingPreference = "None"\n'
        f"{have}\n{start}{resolve}\n}}\n"
        f"foreach ($case in @({cases})) {{\n"
        '    $env:PATH = "$PSScriptRoot\\$case"\n'
        '    "$case found [$(Resolve-Python312)] left [$env:PYTHON_MANAGER_AUTOMATIC_INSTALL]"\n'
        "}\n",
        encoding="utf-8",
    )
    ran = run_bounded(
        [str(_POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(look)],
        env={**os.environ, "PATHEXT": ".CMD", "PYTHON_MANAGER_AUTOMATIC_INSTALL": "yes"},
        cwd=str(root),
    )
    return root, ran


@pytest.mark.skipif(not _POWERSHELL.is_file(), reason="needs Windows PowerShell")
@pytest.mark.xdist_group(name="install_ps1_powershell")
@pytest.mark.parametrize("case", _PY_CASES)
def test_install_ps1_takes_py_where_no_python_on_path_fits(install_ps1_looks, case):
    root, ran = install_ps1_looks
    found = _PY_CASES[case][2]
    # "yes" is the caller's own setting, which the look puts back.
    assert f"{case} found [{found}] left [yes]" in ran.stdout.splitlines(), ran.stderr
    asked = root / case / "py.txt"
    if found == "python":
        assert not asked.exists(), "py was asked though python fits"
    elif _PY_CASES[case][1] is not None:
        first = asked.read_text(encoding="utf-8").splitlines()[0]
        assert first == "false", "the first look at py may install a Python"


# dep_sync: the in-process editable reinstall also reuses the venv


def test_editable_reinstall_refuses_a_venv_below_the_declared_floor(tmp_path, capsys):
    """pip would refuse this anyway; refusing first names the reason instead of
    a raw "Requires-Python" error after the git merge has landed."""
    repo = tmp_path
    (repo / "setup.cfg").write_text("[options]\npython_requires = >=3.12\n", encoding="utf-8")

    with (
        patch.object(
            dep_sync,
            "installed_package_origin",
            return_value=str(repo / "src" / "kiro_crew" / "__init__.py"),
        ),
        patch.object(dep_sync, "locked_console_scripts", return_value=[]),
        patch.object(dep_sync, "requires_python", return_value=">=3.12"),
        patch.object(dep_sync, "interpreter_version", return_value=(3, 11, 9)),
        patch.object(dep_sync, "subprocess") as sp,
    ):
        rc = dep_sync.sync_or_reinstall(repo, Path("py"))

    assert rc == dep_sync.REFUSED
    assert not sp.run.called, "pip must not be invoked against a venv below the floor"
    err = capsys.readouterr().err
    assert "3.12" in err
    assert "3.11.9" in err


def test_editable_reinstall_proceeds_when_the_venv_meets_the_floor(tmp_path):
    """The gate must not stand in the way of the normal path."""
    repo = tmp_path
    (repo / "setup.cfg").write_text("[options]\npython_requires = >=3.12\n", encoding="utf-8")

    with (
        patch.object(
            dep_sync,
            "installed_package_origin",
            return_value=str(repo / "src" / "kiro_crew" / "__init__.py"),
        ),
        patch.object(dep_sync, "locked_console_scripts", return_value=[]),
        patch.object(dep_sync, "requires_python", return_value=">=3.12"),
        patch.object(dep_sync, "interpreter_version", return_value=(3, 12, 3)),
        patch.object(dep_sync, "subprocess") as sp,
        # Post-install verification (console script present + package imports)
        # is stubbed green here; it has its own dedicated tests in test_dep_sync.
        patch.object(dep_sync.os, "access", return_value=True),
    ):
        sp.run.return_value.returncode = 0
        rc = dep_sync.sync_or_reinstall(repo, Path("py"))

    assert rc == 0
    assert sp.run.called
    argv = sp.run.call_args_list[0][0][0]  # the pip install call, not the import probe
    assert argv[1:5] == ["-m", "pip", "install", "-e"]


def test_the_floor_gate_is_read_from_the_repo_not_hardcoded(tmp_path):
    """A future floor bump must not need this gate edited again."""
    repo = tmp_path
    (repo / "setup.cfg").write_text("[options]\npython_requires = >=3.14\n", encoding="utf-8")

    with (
        patch.object(
            dep_sync,
            "installed_package_origin",
            return_value=str(repo / "src" / "kiro_crew" / "__init__.py"),
        ),
        patch.object(dep_sync, "locked_console_scripts", return_value=[]),
        patch.object(dep_sync, "interpreter_version", return_value=(3, 12, 3)),
        patch.object(dep_sync, "subprocess") as sp,
    ):
        rc = dep_sync.sync_or_reinstall(repo, Path("py"))

    assert rc == dep_sync.REFUSED
    assert not sp.run.called


def test_no_floor_declared_does_not_block_the_reinstall(tmp_path):
    """`requires_python` returning None means no floor, not an unreadable one."""
    repo = tmp_path
    (repo / "setup.cfg").write_text("[options]\n", encoding="utf-8")

    with (
        patch.object(
            dep_sync,
            "installed_package_origin",
            return_value=str(repo / "src" / "kiro_crew" / "__init__.py"),
        ),
        patch.object(dep_sync, "locked_console_scripts", return_value=[]),
        patch.object(dep_sync, "requires_python", return_value=None),
        patch.object(dep_sync, "subprocess") as sp,
        # Post-install verification stubbed green; covered in test_dep_sync.
        patch.object(dep_sync.os, "access", return_value=True),
    ):
        sp.run.return_value.returncode = 0
        rc = dep_sync.sync_or_reinstall(repo, Path("py"))

    assert rc == 0
    assert sp.run.called


# The floor is declared in more than one place; they must not drift apart


def test_the_declared_floor_agrees_across_the_shell_entry_points():
    """One host-facing floor, spelled the same in every probe that enforces it."""
    floors = set()
    for script in (*_VENV_OWNERS, REPO / "cli.sh", INSTALL_PS1):
        body = script.read_text(encoding="utf-8")
        floors.update(
            (m.group("major"), m.group("minor"))
            for m in re.finditer(
                r"sys\.version_info\s*>=\s*\((?P<major>\d+),\s*(?P<minor>\d+)\)", body
            )
        )
    assert floors == {("3", "12")}, f"probes disagree on the floor: {sorted(floors)}"


# The automatic bootstrap must not execute unverified network content


def test_the_automatic_bootstrap_does_not_pipe_a_remote_script_to_a_shell():
    """`--mise` is an opt-in; the automatic fallback is not, so it must not fetch-and-run.

    `_bootstrap_python` runs on its own when a probe comes up empty, so a downloaded
    installer there would run unverified remote code nobody opted into.
    """
    body = INSTALL_SH.read_text(encoding="utf-8")
    bootstrap = body.split("_bootstrap_python() {", 1)[1].split("\n}", 1)[0]
    assert "curl" not in bootstrap, (
        "_bootstrap_python fetches over the network; it must use an already-installed "
        "provisioner instead"
    )
    assert "mise.run" not in bootstrap


def test_the_bootstrap_requires_an_already_installed_provisioner():
    """It may use mise; it may not install it."""
    body = INSTALL_SH.read_text(encoding="utf-8")
    bootstrap = body.split("_bootstrap_python() {", 1)[1].split("\n}", 1)[0]
    assert "has mise || return 1" in bootstrap


def test_the_give_up_messages_name_a_way_forward():
    """Once the bootstrap cannot self-provision, the exit has to be actionable."""
    body = INSTALL_SH.read_text(encoding="utf-8")
    # Every die that follows a failed bootstrap names mise as the route.
    dies = [
        line
        for line in body.splitlines()
        if "_bootstrap_python" in line and "die" not in line and "||" in line
    ]
    assert dies, "no bootstrap-then-die sites found to check"
    assert body.count("mise.jdx.dev/installing-mise.html") >= 3


@pytest.mark.parametrize(("script", "var"), _CLONE_LOCAL, ids=_CLONE_LOCAL_IDS)
def test_the_fallback_cannot_install_its_own_provisioner(script, var):
    """`ensure-python.sh` installs mise by piping a remote script into sh.

    A fallback that fires by itself may only USE a version manager the host already
    has. The predicate is spelled identically in both scripts so it cannot drift.
    """
    body = script.read_text(encoding="utf-8")
    assert "_has_provisioner() {" in body
    predicate = body.split("_has_provisioner() {", 1)[1].split("\n}", 1)[0]
    assert "command -v mise" in predicate
    assert "curl" not in predicate, "the presence check must not fetch anything"


@pytest.mark.parametrize(("script", "var"), _CLONE_LOCAL, ids=_CLONE_LOCAL_IDS)
def test_the_give_up_branch_names_the_provisioner_route(script, var):
    """Once the fallback can decline to run, the exit has to say how to enable it."""
    body = script.read_text(encoding="utf-8")
    assert "mise.jdx.dev/installing-mise.html" in body


# install.sh: the .install-method=pip record is gated on a verified entry point


def test_install_sh_verifies_the_console_script_before_recording_pip():
    """A pip install that leaves no `kirocrew` entry point must not be recorded.

    An interrupted `pip install -e` can leave an interpreter but no console script;
    recording `.install-method=pip` then makes the gateway die with exit 127. Both
    the entry-point and the `import kiro_crew` checks must pass first.
    """
    body = INSTALL_SH.read_text(encoding="utf-8")

    entry_guard = '[ ! -x "$_venv/bin/kirocrew" ]'
    import_guard = '"$_venv/bin/python" -I -c "import kiro_crew"'
    unsafe_import_guard = '"$_venv/bin/python" -c "import kiro_crew"'
    record = 'echo "pip" > "$KIROCREW_APP_DIR/.install-method"'

    assert entry_guard in body, "missing the entry-point executable guard"
    assert import_guard in body, "the import guard must ignore inherited PYTHONPATH"
    assert unsafe_import_guard not in body, "PYTHONPATH can spoof the venv postcondition"
    assert record in body, "the .install-method=pip record moved or was renamed"

    assert body.index(entry_guard) < body.index(record)
    assert body.index(import_guard) < body.index(record)

    entry_stmt = body.split(entry_guard, 1)[1].split("fi", 1)[0]
    assert "die " in entry_stmt, "the entry-point guard must die, not warn"
    import_stmt = body.split(import_guard, 1)[1].split("fi", 1)[0]
    assert "die " in import_stmt, "the import guard must die, not warn"


def test_install_sh_entry_point_guard_is_not_embedded_in_the_ec2_template():
    """The CFN UserData git-clones and runs install.sh; it must not duplicate it.

    The bootstrap template has a hard 16KB UserData ceiling, and the guard belongs
    in install.sh (which the template invokes), not copied into the template.
    """
    template = REPO / "src" / "kiro_crew" / "cloud" / "templates" / "kirocrew-ec2.yaml"
    body = template.read_text(encoding="utf-8")
    assert "Install incomplete: entry point" not in body
    assert '-c "import kiro_crew"' not in body
