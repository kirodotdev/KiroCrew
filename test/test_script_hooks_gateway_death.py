"""A script hook dies with a gateway that dies abruptly.

The hook's timeout is enforced only by the gateway's event loop. A gateway that
is SIGKILLed or calls ``os._exit`` mid-hook cannot enforce it any more, so the spawn
shim's group anchor, which reads end of file on its pipe once no process holds
the write end, kills the hook's group then. A gateway that lives writes the
release line first, so a child a finished hook left running keeps running.

Each case runs a stand-in gateway: a child interpreter that runs the shipped
``run_script_hook`` and then dies (or exits normally) as the case says.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.shell_quoting import shell_quoted
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = pytest.mark.skipif(
    platform.system() == "Windows", reason="POSIX process groups; the anchor is POSIX-only"
)

#: One process from fork to kill, so it is the only member a background payload adds.
_SLEEPER = f"{shell_quoted(sys.executable)} -I -S -c 'import time; time.sleep(3600)'"

#: The stand-in gateway. argv: how it ends, the hook command, the file whose
#: appearance means the hook is running. Its sandbox wrap is the passthrough.
_GATEWAY = r"""
import asyncio, os, signal, sys, threading, time
import kiro_crew.sandbox as sandbox
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, ScriptHook, run_script_hook

sandbox.wrap_argv = lambda argv, **kwargs: (list(argv), None)
ending, command, started = sys.argv[1:4]

def recorded():
    try:
        with open(started) as f:
            return f.read().endswith("\n")
    except OSError:
        return False

def die_once_started():
    end = time.monotonic() + 20
    while not recorded():
        if time.monotonic() > end:
            print("NOT READY", flush=True)
            os._exit(3)
        time.sleep(0.05)
    time.sleep(0.2)
    if ending == "sigkill":
        os.kill(os.getpid(), signal.SIGKILL)
        # kill() can return before the kill lands: macOS may hand a signal sent
        # to the process to another thread (the loop's), so an _exit right here
        # can win and the stand-in ends with 1, not -9. Wait for it instead.
        while True:
            time.sleep(1)
    os._exit(1)

if ending != "clean":
    threading.Thread(target=die_once_started, daemon=True).start()
hook = ScriptHook(id="h", name="h", event=HOOK_EVENT_POST_TOOL_USE, command=command, timeout=60)
result = asyncio.run(run_script_hook(hook, "ctx", cwd=os.getcwd()))
print("RESULT", result.exit_code, result.error, flush=True)
"""


def _running(pid: int) -> bool:
    return platform_compat.pid_exists(pid) and platform_compat.pid_is_zombie(pid) is False


def _live_members(pgid: int) -> list[int] | None:
    """The group's members that have not exited, or None when they cannot be read."""
    if sys.platform == "darwin":
        procs = platform_compat.darwin_pgroup_members(pgid)
        return None if procs is None else [p.pid for p in procs if not p.zombie]
    members = platform_compat.linux_pgroup_members(pgid)
    return None if members is None else list(members)


def _run_gateway(tmp_path: Path, ending: str, command: str, started: Path) -> tuple[int, str]:
    """Run the stand-in to its end; its return code and stdout."""
    env = {**os.environ, "KIROCREW_HOME": str(tmp_path / "home")}
    done = subprocess.run(
        [sys.executable, "-c", _GATEWAY, ending, command, str(started)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        # Half the test's own budget, so a stalled stand-in fails here, by name.
        timeout=default_timeout(),
    )
    return done.returncode, done.stdout


def _kill_recorded(*pidfiles: Path) -> None:
    """SIGKILL each recorded process that still runs, whatever else failed."""
    for pidfile in pidfiles:
        try:
            pid = int(pidfile.read_text())
        except (OSError, ValueError):
            continue
        if _running(pid):
            os.kill(pid, platform_compat.SIGKILL)


#: How each stand-in ends, as its return code shows it.
_ENDINGS = {"sigkill": -platform_compat.SIGKILL, "os_exit": 1}


@pytest.mark.parametrize("ending", sorted(_ENDINGS))
def test_a_running_hook_is_killed_when_its_gateway_dies(tmp_path: Path, ending: str):
    """Shell and its child both end, though the hook's 60 s timeout is far off."""
    shell_pid = tmp_path / "shell.pid"
    child_pid = tmp_path / "child.pid"
    command = (
        f"echo $$ > {shell_quoted(shell_pid)}; {_SLEEPER} & echo $! > {shell_quoted(child_pid)}; "
        "wait"
    )
    try:
        returncode, stdout = _run_gateway(tmp_path, ending, command, child_pid)
        # The gateway died the way the case asks, not by finishing the hook.
        assert (returncode, stdout) == (_ENDINGS[ending], "")
        pids = [int(shell_pid.read_text()), int(child_pid.read_text())]
        wait_until(lambda: not any(_running(pid) for pid in pids))
    finally:
        _kill_recorded(shell_pid, child_pid)


def test_a_child_a_finished_hook_left_running_outlives_a_clean_gateway(tmp_path: Path):
    """The release line keeps today's behaviour: the anchor leaves the group alone."""
    shell_pid = tmp_path / "shell.pid"
    child_pid = tmp_path / "child.pid"
    command = (
        f"echo $$ > {shell_quoted(shell_pid)}; "
        f"{_SLEEPER} > /dev/null 2>&1 & echo $! > {shell_quoted(child_pid)}"
    )
    try:
        returncode, stdout = _run_gateway(tmp_path, "clean", command, child_pid)
        assert (returncode, stdout.startswith("RESULT 0 ")) == (0, True)
        group, child = int(shell_pid.read_text()), int(child_pid.read_text())
        # The anchor has left. Had it killed the group on its way out, the child
        # would have gone with it.
        wait_until(lambda: _live_members(group) == [child])
        assert _running(child)
    finally:
        _kill_recorded(shell_pid, child_pid)
