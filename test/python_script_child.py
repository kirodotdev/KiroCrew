"""One Python child a test module runs every case of a script through, each as a fresh ``__main__``."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
from typing import IO, Any

from kiro_crew import platform_compat
from kiro_crew.testing.wait import default_timeout

#: Runs each case as the script's own ``__main__`` with that case's argv, working
#: directory and environment, the way ``python script.py`` would, and answers with one
#: JSON line. Requests and replies travel on private copies of the pipes, and fds 0 and 1
#: point at the null device, so nothing the script starts can read a request or write
#: into a reply.
_DRIVER = r"""
import contextlib, io, json, os, runpy, sys, tempfile, traceback

script = sys.argv[1]
requests = os.fdopen(os.dup(0), "r", encoding="utf-8")
replies = os.fdopen(os.dup(1), "w", encoding="utf-8")
null = os.open(os.devnull, os.O_RDWR)
os.dup2(null, 0)
os.dup2(null, 1)
home_env, home_cwd, home_path = dict(os.environ), os.getcwd(), list(sys.path)
for line in requests:
    req = json.loads(line)
    os.environ.clear()
    os.environ.update(req["env"])
    os.chdir(req["cwd"])
    sys.argv = [script, *req["argv"]]
    sys.path[:] = [os.path.dirname(script), *home_path[1:]]
    tempfile.tempdir = None
    out, err, code = io.StringIO(), io.StringIO(), 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            runpy.run_path(script, run_name="__main__")
        except SystemExit as exc:
            if isinstance(exc.code, int):
                code = exc.code
            elif exc.code is not None:
                print(exc.code, file=sys.stderr)
                code = 1
        except BaseException:
            traceback.print_exc()
            code = 1
    os.environ.clear()
    os.environ.update(home_env)
    os.chdir(home_cwd)
    sys.path[:] = home_path
    reply = {"id": req["id"], "returncode": code, "stdout": out.getvalue(), "stderr": err.getvalue()}
    replies.write(json.dumps(reply) + "\n")
    replies.flush()
"""


class PythonScriptChild:
    """One interpreter for the whole module, started on first use; it keeps no state between cases."""

    def __init__(self, script: str) -> None:
        self._script = script
        self._next_id = 0
        self._proc: subprocess.Popen[str] | None = None
        self._stderr: IO[bytes] | None = None
        self._lines: queue.Queue[str] = queue.Queue()

    def _start(self) -> None:
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        self._stderr = tempfile.TemporaryFile()
        self._proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-B", "-c", _DRIVER, self._script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            text=True,
            encoding="utf-8",
            **kwargs,
        )
        self._lines = queue.Queue()
        lines, stdout = self._lines, self._proc.stdout
        assert stdout is not None

        def pump() -> None:
            for line in stdout:
                lines.put(line)
            lines.put("")  # end of file: the child is gone

        threading.Thread(target=pump, daemon=True).start()

    def run(self, argv: list[str], *, cwd: str) -> subprocess.CompletedProcess[str]:
        """Run the script with *argv* in *cwd* and this process's environment, as its own process would."""
        if self._proc is None:
            self._start()
        assert self._proc is not None and self._proc.stdin is not None
        # Lost-run ceiling: half the test's timeout (``default_timeout``), so a hung case
        # fails here by name. The slowest prove.py case takes about 2 s on a dev host.
        ceiling = default_timeout()
        self._next_id += 1
        request = {"id": self._next_id, "argv": argv, "cwd": cwd, "env": dict(os.environ)}
        payload, stdin = json.dumps(request) + "\n", self._proc.stdin

        # The request can outgrow the pipe buffer, so a child stuck before it reads would
        # hold this write forever; on its own thread, the bounded wait below covers it.
        def send() -> None:
            try:
                stdin.write(payload)
                stdin.flush()
            except OSError:
                pass  # a child that is gone ends the pump, and the wait reads that

        threading.Thread(target=send, daemon=True).start()
        try:
            line = self._lines.get(timeout=ceiling)  # flake-ok: default_timeout()
        except queue.Empty:
            self._stop(kill=True)
            raise AssertionError(f"{self._script} gave no verdict within {ceiling}s") from None
        if not line:
            returncode, stderr = self._stop()
            raise AssertionError(
                f"the child running {self._script} exited with {returncode}: {stderr}"
            )
        reply = json.loads(line)
        assert reply["id"] == self._next_id, reply
        return subprocess.CompletedProcess(
            [self._script, *argv], reply["returncode"], reply["stdout"], reply["stderr"]
        )

    def close(self) -> None:
        self._stop()

    def _stop(self, *, kill: bool = False) -> tuple[int | None, str]:
        """End the child and return its exit code and what it wrote to stderr.

        *kill* ends a child that gave no verdict at once, with what it started: closing
        its stdin would not reach a case that is still running.
        """
        proc, self._proc = self._proc, None
        errfile, self._stderr = self._stderr, None
        if proc is None:
            return None, ""
        if kill:
            _kill_tree(proc)
        else:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass  # a child that already exited leaves nothing to flush
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.wait(timeout=10)
        stderr = ""
        if errfile is not None:
            errfile.seek(0)
            stderr = errfile.read().decode("utf-8", "replace")
            errfile.close()
        return proc.returncode, stderr


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    """SIGKILL the child and everything it started; one that already exited is no error."""
    try:
        platform_compat.kill_process_tree(proc.pid, platform_compat.SIGKILL)
    except ProcessLookupError:
        pass  # the child exited between the decision and the signal
