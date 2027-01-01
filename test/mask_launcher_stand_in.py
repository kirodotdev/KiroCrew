"""A stand-in for the Windows harness mask's launcher, runnable on every platform.

It "labels" for a given time, writes the launcher's started line, then acts as the
child. In ``walks-again`` it then labels once more before it exits, as the keeper's
walk does when it runs while the child exits. :func:`install` points ``sandbox_windows.launches_mask`` at it,
and :func:`install_double` plays it behind a ``Popen`` double instead of a real child.
"""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
import threading
import types

from kiro_crew import platform_compat, sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.acp import mask_child_run
from kiro_crew.sandbox_argv import _LAUNCHER_INTERPRETER_FLAGS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The launcher's started line as it reaches the gateway's reader.
STARTED_LINE = launcher.REFUSAL_PREFIX + "the harness started"

_REFUSAL = launcher.REFUSAL_PREFIX + "1 hidden path(s) could not be protected\n"

_SCRIPT = f"""
import sys, time
mode, labelling, output = sys.argv[1], float(sys.argv[2]), sys.argv[3]
time.sleep(labelling)
if mode == "refuse":
    sys.stderr.write({_REFUSAL!r})
    sys.exit({launcher.EXIT_REFUSED})
if mode == "never-starts":
    time.sleep(300)
sys.stderr.write({STARTED_LINE!r} + "\\n")
sys.stderr.flush()
if mode == "hang":
    sys.stderr.write("child warning\\n")
    sys.stderr.flush()
    time.sleep(300)
sys.stderr.write("child warning\\n")
sys.stdout.write(output)
sys.stdout.flush()
if mode == "walks-again":
    time.sleep(labelling)
"""

_PIDS = itertools.count(1_000_000)


class FakeLauncher:
    def __init__(self, args, *, encoding="utf-8", errors="strict", **_kwargs) -> None:
        self.args = list(args)
        self.pid = next(_PIDS)
        self.returncode: int | None = None
        self._stopped = threading.Event()
        self._done = threading.Event()
        self._released = threading.Event()
        out_r, self._out = os.pipe()
        err_r, self._err = os.pipe()
        self.stdout = open(out_r, encoding=encoding, errors=errors)
        self.stderr = open(err_r, encoding=encoding, errors=errors)
        mode, labelling, output = self.args[-3], float(self.args[-2]), self.args[-1]
        self._player = threading.Thread(
            target=self._play, args=(mode, labelling, output), daemon=True
        )
        self._player.start()

    def _write(self, fd: int, text: str) -> None:
        if not self._stopped.is_set():
            os.write(fd, text.encode("utf-8"))

    def _play(self, mode: str, labelling: float, output: str) -> None:
        code = -9
        try:
            code = self._script(mode, labelling, output)
        finally:
            os.close(self._out)
            os.close(self._err)
            self.returncode = -9 if self._stopped.is_set() else code
            self._done.set()

    def _script(self, mode: str, labelling: float, output: str) -> int:
        if self._stopped.wait(labelling):
            return -9
        if mode == "refuse":
            self._write(self._err, _REFUSAL)
            return launcher.EXIT_REFUSED
        if mode == "never-starts":
            self._stopped.wait()
            return -9
        self._write(self._err, STARTED_LINE + "\n")
        self._write(self._err, "child warning\n")
        if mode == "hang":
            self._stopped.wait()
            return -9
        if mode == "holds-output":
            self._write(self._out, "1.19.6")
            self.returncode = 0
            self._done.set()
            self._released.wait()
            return 0
        if mode == "noisy":
            for _ in range(int(output)):
                self._write(self._err, "noise\n")
            self._write(self._out, "x" * int(output))
        else:
            self._write(self._out, output)
        if mode == "walks-again" and self._stopped.wait(labelling):
            return -9
        return 0

    def poll(self) -> int | None:
        return self.returncode if self._done.is_set() else None

    def wait(self, timeout: float | None = None) -> int | None:
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.returncode

    def kill(self) -> None:
        self._stopped.set()

    def release(self) -> None:
        self._released.set()
        self._player.join(FALLBACK_TIMEOUT_SECS)


def _argv_builder(script: str):
    def build(mode: str, *, output: str = "", labelling: float) -> list[str]:
        return [
            sys.executable,
            *_LAUNCHER_INTERPRETER_FLAGS,
            script,
            mode,
            str(labelling),
            output,
        ]

    return build


def install(monkeypatch, folder):
    """Write the stand-in under *folder*; return a builder of its argv."""
    script = folder / "fake_launcher.py"
    script.write_text(_SCRIPT, encoding="utf-8")
    monkeypatch.setattr(sandbox_windows, "_launcher_path", lambda: str(script))
    monkeypatch.setattr(mask_child_run, "WINDOWS_MASK_PREPARE_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
    return _argv_builder(str(script))


def install_double(monkeypatch, folder):
    build = install(monkeypatch, folder)
    fake = types.SimpleNamespace(
        **{name: getattr(subprocess, name) for name in dir(subprocess) if not name.startswith("__")}
    )
    fake.Popen = FakeLauncher
    monkeypatch.setattr(mask_child_run, "subprocess", fake)
    killed: list[FakeLauncher] = []

    def kill_popen_tree(proc) -> None:
        killed.append(proc)
        proc.kill()

    monkeypatch.setattr(platform_compat, "kill_popen_tree", kill_popen_tree)
    return build, killed
