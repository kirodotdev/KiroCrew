"""The desktop update's PowerShell children, run for real on Windows.

The plumbing tests replace PowerShell with recorders. These start System32
Windows PowerShell 5.1 the way the update does, with the ``PSModulePath`` a
PowerShell 7 window hands its children set in this process's environment.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.platform import desktop_installer_update as desktop
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="runs the real Windows PowerShell 5.1"),
    # The module fixture starts pwsh once; one worker runs every case after it.
    pytest.mark.xdist_group(name="desktop_update_windows_powershell"),
]

_SUCCESSOR_PROBE = (
    "import json, os, sys\n"
    "keys = ('PSModulePath', sys.argv[2])\n"
    "seen = {key: os.environ.get(key) for key in keys}\n"
    "tmp = sys.argv[1] + '.tmp'\n"
    "with open(tmp, 'w', encoding='utf-8') as handle:\n"
    "    json.dump(seen, handle)\n"
    "os.replace(tmp, sys.argv[1])\n"
)


@pytest.fixture(scope="module")
def ps7_module_path() -> str:
    """The ``PSModulePath`` a PowerShell 7 session hands the processes it starts."""
    pwsh = Path(r"C:\Program Files\PowerShell\7\pwsh.exe")
    if not pwsh.is_file():
        pytest.skip(f"PowerShell 7 is not installed at {pwsh}")
    proc = subprocess.run(
        [str(pwsh), "-NoProfile", "-NonInteractive", "-Command", "$env:PSModulePath"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=default_timeout(),
        env=dict(os.environ, POWERSHELL_TELEMETRY_OPTOUT="1"),
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    value = proc.stdout.strip()
    assert str(pwsh.parent / "Modules").lower() in value.lower(), value
    return value


def test_the_signature_read_of_a_signed_system_file_is_valid(ps7_module_path, monkeypatch):
    monkeypatch.setenv("PSModulePath", ps7_module_path)
    signed = Path(desktop._powershell())
    assert desktop.read_signature(signed)["status"] == "Valid"


def _restart_only(helper_script: str) -> str:
    """*helper_script*'s header and its ``Log`` and ``Restart-Gateway``, then a restart."""
    header = helper_script[: helper_script.index("function Log(")]
    log_start = helper_script.index("function Log(")
    log = helper_script[log_start : helper_script.index("\n", log_start) + 1]
    start = helper_script.index("function Restart-Gateway {")
    restart = helper_script[start : helper_script.index("\n}\n", start) + 3]
    # The helper logs before anything else, so its modules are loaded before
    # Restart-Gateway puts PowerShell 7's path back; the cut keeps that order.
    return header + log + restart + 'Log "restarting"\nRestart-Gateway\n'


def test_the_successor_gets_the_gateways_own_module_path(ps7_module_path, monkeypatch, tmp_path):
    monkeypatch.setenv("PSModulePath", ps7_module_path)
    monkeypatch.chdir(tmp_path)
    probe = tmp_path / "probe.py"
    probe.write_text(_SUCCESSOR_PROBE, encoding="utf-8")
    seen = tmp_path / "seen.json"
    successor = (sys.executable, str(probe), str(seen), desktop.SUCCESSOR_MODULE_PATH_ENV)
    monkeypatch.setattr(desktop, "restart_argv", lambda: successor)
    desktop._result_path().parent.mkdir(parents=True, exist_ok=True)
    release = desktop.FeedRelease(
        version="0.13.1",
        url="https://example.invalid/KiroCrew-Setup.exe",
        sha512="A" * 86 + "==",
        size=1,
        channel="stable",
    )
    prepared = desktop.Prepared(
        release=release,
        installer=tmp_path / "KiroCrew-Setup.exe",
        publishers=("Example Publisher",),
        scope=desktop.SCOPE_CURRENT_USER,
        root=tmp_path,
    )
    spawned: list[tuple[list[str], dict[str, str]]] = []
    desktop.hand_off(
        prepared,
        wait_pids=(os.getpid(),),
        restart=True,
        spawn=lambda argv, env=None: spawned.append((argv, env)) or 1,
    )
    argv, env = spawned[0]
    script = _restart_only(base64.b64decode(argv[-1]).decode("utf-16-le"))
    proc = subprocess.run(
        [
            desktop._powershell(),
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            base64.b64encode(script.encode("utf-16-le")).decode("ascii"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=default_timeout(),
        env=platform_compat.windows_powershell_env(env),
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    log = desktop._result_path().parent / desktop.HELPER_LOG
    written = wait_until(
        lambda: seen.read_text(encoding="utf-8"),
        ignoring=(FileNotFoundError, PermissionError),
        describe=lambda: log.read_text(encoding="utf-8-sig") if log.is_file() else proc.stderr,
    )
    assert json.loads(written) == {
        "PSModulePath": ps7_module_path,
        desktop.SUCCESSOR_MODULE_PATH_ENV: None,
    }
