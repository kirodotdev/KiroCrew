"""The desktop update's PowerShell children, run for real on Windows.

The plumbing tests replace PowerShell with recorders. These start System32
Windows PowerShell 5.1 the way the update does, with the ``PSModulePath`` a
PowerShell 7 window hands its children set in this process's environment.
"""

from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from spawn_test_helpers import unblocked_signals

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


def test_a_process_left_in_the_install_dir_is_named_by_image_and_pid(tmp_path):
    # A Python child stands in for a shell left open on the install directory.
    install_dir = Path(sys.executable).parent
    with unblocked_signals():
        blocker = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL
        )
    try:
        plan = desktop.HelperPlan(
            wait_pids=(),
            installer=str(tmp_path / "KiroCrew-Setup.exe"),
            sha512="A" * 86 + "==",
            size=1,
            publishers=("Example Publisher",),
            version="0.13.1",
            scope=desktop.SCOPE_CURRENT_USER,
            install_dir=str(install_dir),
            result_path=str(tmp_path / desktop.RESULT_FILE),
            log_path=str(tmp_path / desktop.HELPER_LOG),
        )
        bound = f"$WaitSecs = {desktop.HELPER_WAIT_EXIT_SECS}\n"
        script = desktop.helper_script(plan)
        assert script.count(bound) == 1
        script = script.replace(bound, "$WaitSecs = 3\n")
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
            env=platform_compat.windows_powershell_env(os.environ),
            stdin=subprocess.DEVNULL,
        )
        assert proc.returncode == 0, proc.stderr
        result = json.loads((tmp_path / desktop.RESULT_FILE).read_text(encoding="utf-8-sig"))
    finally:
        blocker.kill()
        blocker.wait(timeout=default_timeout())
    named = f"{Path(sys.executable).name} (pid {blocker.pid})"
    assert result["ok"] is False
    # Its result replaced the start record: a helper that finished leaves none.
    assert "phase" not in result, result
    assert named in result["error"], result["error"]
    assert "still runs from the install directory" in result["error"]
    log = (tmp_path / desktop.HELPER_LOG).read_text(encoding="utf-8-sig")
    assert named in log, log


def test_the_locked_copy_of_the_installer_goes_with_the_helper(tmp_path):
    # The sha512 is wrong, so the helper stops after it has locked its copy. An account
    # without administrator rights could not delete that copy (400 MB) through Set-Acl.
    installer = tmp_path / "KiroCrew-Setup.exe"
    installer.write_bytes(b"MZ not an installer")
    script = desktop.helper_script(
        desktop.HelperPlan(
            wait_pids=(),
            installer=str(installer),
            sha512="A" * 86 + "==",
            size=installer.stat().st_size,
            publishers=("Example Publisher",),
            version="0.13.1",
            scope=desktop.SCOPE_CURRENT_USER,
            install_dir=str(tmp_path / "app"),
            result_path=str(tmp_path / desktop.RESULT_FILE),
            log_path=str(tmp_path / desktop.HELPER_LOG),
        )
    )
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
        cwd=tmp_path,
        timeout=default_timeout(),
        env=platform_compat.windows_powershell_env(os.environ),
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    log = (tmp_path / desktop.HELPER_LOG).read_text(encoding="utf-8-sig")
    assert "does not match the sha512" in log, log
    assert "run copy not removed" not in log, log
    assert not list(tmp_path.glob(desktop.RUN_COPY_PREFIX + "*"))


def test_a_helper_ended_while_it_waits_is_named_as_ended(tmp_path):
    # A Python child stands in for the gateway the helper waits for; the helper
    # is the real one, started by the hand-off's own detached spawn.
    with unblocked_signals():
        gateway = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL
        )
    helper = None
    try:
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
        log = desktop._result_path().parent / desktop.HELPER_LOG
        helper = desktop.hand_off(prepared, wait_pids=(gateway.pid,), restart=False)
        started = wait_until(
            desktop.read_result,
            describe=lambda: log.read_text(encoding="utf-8-sig") if log.is_file() else "no log",
        )
        assert started == {"version": "0.13.1", "phase": "started", "pid": helper}
        # Still waiting: not an ended helper yet.
        assert desktop.ended_helper_error("0.13.1") is None
        os.kill(helper, signal.SIGTERM)
        wait_until(lambda: not platform_compat.pid_exists(helper))
    finally:
        if helper is not None and platform_compat.pid_exists(helper):
            os.kill(helper, signal.SIGTERM)
        gateway.kill()
        gateway.wait(timeout=default_timeout())
    ended = f"The installer helper (pid {helper}) ended without a result for the update to 0.13.1."
    assert desktop.ended_helper_error("0.13.1") == ended
    assert desktop.result_error_for("0.13.1") == ended
