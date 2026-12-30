"""A gateway start made while a headless Windows desktop update installs.

The installer ends every program that runs from the install directory, and its helper
first waits for them all to exit. So a gateway started in that time would hold the update
up, or be ended without a word, and nothing would start it again: the helper of a
``kirocrew stop`` or ``kirocrew update`` starts no gateway.

Such a start leaves its place to a small detached PowerShell script, which waits for the
helper to end and then runs this start's own command line. The script lives outside the
install directory, so the installer leaves it alone.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

from kiro_crew import platform_compat, update_next_start
from kiro_crew.platform import desktop_installer_update as desktop

logger = logging.getLogger(__name__)

#: Longest the script waits for the helper: the helper's own two bounds and a margin.
_WAIT_SECS = desktop.HELPER_WAIT_EXIT_SECS + desktop.HELPER_INSTALL_SECS + 60

#: Clock slack between a process's creation time and the record that names it.
_RECORD_SLACK_SECS = 2.0

#: What a script that gave up on the installer leaves for the next ``kirocrew`` command.
LEFT_STOPPED_FILE = "desktop_start_left_stopped.txt"

#: A supervisor that starts the gateway as the parent of the process it starts: the
#: Service Control Manager, and Task Scheduler (its service, or the older engine).
_SUPERVISOR_IMAGES = frozenset({"services.exe", "svchost.exe", "taskeng.exe", "taskhostw.exe"})

#: Programs that only pass a start on, so the program that started them is asked.
_LAUNCHER_IMAGES = frozenset(
    {"cmd.exe", "conhost.exe", "kirocrew.exe", "powershell.exe", "pwsh.exe", "py.exe"}
    | {"python.exe", "pythonw.exe"}
)

#: Ancestors looked at before the answer is "not supervised".
_ANCESTOR_LIMIT = 6

_WAIT_BODY = r"""
Log "a gateway start waits for the update to finish (pids $($WaitPids -join ','))"
$deadline = (Get-Date).AddSeconds($WaitSecs)
function Wait-Install { while ((Get-Date) -lt $deadline -and (Get-Process -Id $WaitPids -ErrorAction SilentlyContinue)) { Start-Sleep -Seconds 1 } }
Wait-Install
# A helper that ended while its installer still runs names that installer.
try { $r = Get-Content -Raw -LiteralPath $ResultPath | ConvertFrom-Json; if ($r.installer) { $WaitPids += [int]$r.installer } } catch {}
Wait-Install
if (Get-Process -Id $WaitPids -ErrorAction SilentlyContinue) {
  Log 'the installer is still running; the gateway is not started'
  try { Set-Content -LiteralPath $LeftStoppedPath -Value $LeftStoppedText -Encoding UTF8 } catch { Log "notice not written: $_" }
} else { Restart-Gateway }
"""


def _runs_since(pid: object, recorded_at: float) -> bool:
    """Whether *pid* is still the process a record written at *recorded_at* names.

    A process created after the record has only taken over the number, for example after
    a restart of the computer in the middle of an install. The helper and the installer
    run as this account, so a process whose age this account cannot read is neither.
    """
    from kiro_crew.session_pid import _pid_age_seconds

    if not isinstance(pid, int) or not platform_compat.pid_exists(pid):
        return False
    age = _pid_age_seconds(pid)
    return age is not None and time.time() - age <= recorded_at + _RECORD_SLACK_SECS


def installing_pids() -> tuple[int, ...]:
    """The helper and the installer that work on this install now, ``()`` when none does."""
    record = desktop.read_result()
    if not record:
        return ()
    try:
        recorded_at = desktop._result_path().stat().st_mtime
    except OSError:
        return ()
    # Only a start record names the helper; an ended helper names an installer it left running.
    pids = (record.get("pid"), record.get("installer"))
    return tuple(int(pid) for pid in pids if pid is not None and _runs_since(pid, recorded_at))


def _left_stopped_path() -> Path:
    from kiro_crew.config.paths import data_home

    return data_home() / LEFT_STOPPED_FILE


def _left_stopped_text() -> str:
    return (
        "A gateway start waited for an update of Kiro Crew that did not finish in time, "
        f"so the gateway was not started. Installer log: {desktop.helper_log_path()}"
    )


def left_stopped_notice() -> str | None:
    """What the last script that gave up on the installer left, or ``None``."""
    try:
        text = _left_stopped_path().read_text(encoding="utf-8-sig").strip()
    except (OSError, ValueError):
        return None
    return text or None


def clear_left_stopped_notice() -> None:
    """Forget that notice: the next start has shown it."""
    try:
        _left_stopped_path().unlink()
    except OSError:
        pass


def _supervised() -> bool:
    """Whether a service or a scheduled task started this process and watches it.

    A service runs in session 0, as does a task that runs while nobody is signed in. A
    task that runs in a signed-in session is the child of Task Scheduler, through the
    launchers that only pass the start on. A process whose parent is gone is nobody's.
    """
    from kiro_crew.computer_use.windows_desktop import session_id

    if not platform_compat.IS_WINDOWS:
        return False
    if session_id() == 0:
        return True
    pid = os.getpid()
    for _ in range(_ANCESTOR_LIMIT):
        pid = platform_compat.get_ppid(pid)
        if pid <= 0:
            return False
        image = platform_compat.process_image_name(pid).lower()
        if image in _SUPERVISOR_IMAGES:
            return True
        if image not in _LAUNCHER_IMAGES:
            return False
    return False


def _script(wait_pids: tuple[int, ...]) -> str:
    argv = desktop.restart_argv()
    desktop.require_safe_restart_argv(argv)
    header = "\n".join(
        [
            f"$WaitPids = @({','.join(str(pid) for pid in wait_pids)})",
            f"$WaitSecs = {_WAIT_SECS}",
            f"$ResultPath = {desktop._ps_literal(str(desktop._result_path()))}",
            f"$LogPath = {desktop._ps_literal(desktop.helper_log_path())}",
            f"$RestartArgv = {desktop._ps_array(argv)}",
            f"$RestartCwd = {desktop._ps_literal(os.getcwd())}",
            f"$GatewayOutput = {desktop._ps_literal(desktop._gateway_output())}",
            f"$LeftStoppedPath = {desktop._ps_literal(str(_left_stopped_path()))}",
            f"$LeftStoppedText = {desktop._ps_literal(_left_stopped_text())}",
        ]
    )
    return header + "\n" + desktop.START_GATEWAY_BODY + _WAIT_BODY


def leave_start_to_install(*, spawn: Callable[..., int] = desktop._spawn_detached) -> int | None:
    """While an install runs, see to it that the gateway starts after it.

    Returns the pid of the process that will start it, and the caller exits; ``None``
    when no install runs or the script could not be started. A process an earlier start
    left for this, or a helper that starts the gateway itself, is kept: a supervisor that
    starts the gateway again and again does not pile them up. The hand-off record tells a
    ``kirocrew restart`` that waits for this start that it is over.
    """
    busy = installing_pids()
    # Another Kiro Crew on this data home is not what the installer replaces.
    if not busy or not desktop.headless_desktop_install():
        return None
    left = update_next_start.handed_off_helper()
    if left is not None and _runs_since(*left):
        starter = left[0]
    else:
        try:
            starter = spawn(desktop.encoded_script_argv(_script(busy)), env=desktop.successor_env())
        except (OSError, ValueError, desktop.DesktopUpdateError):
            logger.warning("Could not leave this start to the running install", exc_info=True)
            return None
    update_next_start.mark_handed_off(starter)
    return starter


def end_start_during_install(args: argparse.Namespace) -> None:
    """End this gateway start when an install runs, and say when the gateway starts.

    A start whose launcher reads the ready line fails instead: the gateway the script
    starts writes its output to a file, so the launcher would never get that line, and
    the sign-in token in it would stay in the file. So does a start a service or a
    scheduled task made: the gateway the script starts would run outside of it, where
    it can neither watch nor end it, so it is left to start again by its own rules.
    """
    notice = left_stopped_notice()
    if notice:
        print(f"⚠ {notice}", file=sys.stderr, flush=True)
        clear_left_stopped_notice()
    if not installing_pids() or not desktop.headless_desktop_install():
        return
    if getattr(args, "json_ready", False) or getattr(args, "test_mode", False) or _supervised():
        print(
            "❌ An update of Kiro Crew is installing. Start the gateway again in a minute.",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(1)
    if leave_start_to_install() is None:
        return
    print(
        "⏳ An update of Kiro Crew is installing. The gateway starts by itself, in the "
        "background, when that is done (about a minute).\n"
        f"   Installer log: {desktop.helper_log_path()}",
        flush=True,
    )
    raise SystemExit(0)
