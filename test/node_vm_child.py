"""The ``node`` a test runs a page's script with, and one child of it a whole test module
runs every case through, each in a fresh ``vm`` context."""

from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
from typing import Any

import pytest

from kiro_crew.testing.wait import default_timeout

#: Runs each case in a NEW ``vm`` context, so every case starts from empty globals as it
#: did in its own process. A caller whose program ran as an ES module puts ``"use strict"``
#: first itself. Only ``console`` is handed in; any other host global the bootstrap
#: reaches is a ReferenceError, so a case cannot quietly depend on one.
_DRIVER = r"""
const vm = require('node:vm');
const rl = require('node:readline').createInterface({ input: process.stdin });
rl.on('line', (line) => {
  const req = JSON.parse(line);
  const out = [];
  const context = vm.createContext({ console: { log: (...a) => out.push(a.join(' ')) } });
  let reply;
  try {
    vm.runInContext(req.program, context, { timeout: req.timeout_ms });
    reply = { id: req.id, ok: true, out };
  } catch (err) {
    reply = { id: req.id, ok: false, err: String((err && err.stack) || err), out };
  }
  process.stdout.write(JSON.stringify(reply) + '\n');
});
"""


def require_node() -> str:
    """The ``node`` on ``PATH``, for a test whose verdict comes from running a script in it.

    On a machine without Node the test skips. On CI it fails: every job that runs these
    tests has Node, and a skip there would drop their assertions and stay green. ``CI`` is
    the switch because every CI runner sets it. ``KIROCREW_E2E_REQUIRE``
    (``real_adapter_gate``) is set by the lanes that install what they demand, and the
    backend shards, where these tests run, set nothing of the kind.
    """
    node = shutil.which("node")
    if node is not None:
        return node
    if "CI" in os.environ:
        pytest.fail("node is not on PATH, and on CI this test must run its script, not skip")
    pytest.skip("node is not on PATH, and this test runs a script in it (install Node.js)")


class NodeVmChild:
    """One ``node`` for the whole module, started on first use; it keeps no state between cases."""

    def __init__(self) -> None:
        self._next_id = 0
        self._proc: subprocess.Popen[str] | None = None

    def _start(self) -> None:
        node = shutil.which("node")
        assert node is not None, "the caller checks node exists before it runs a case"
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        self._proc = subprocess.Popen(
            [node, "-e", _DRIVER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            **kwargs,
        )
        self._lines: queue.Queue[str] = queue.Queue()
        lines, stdout = self._lines, self._proc.stdout
        threading.Thread(target=lambda: [lines.put(x) for x in stdout], daemon=True).start()

    def run(self, program: str) -> Any:
        """Run *program* and return its last ``console.log`` line, parsed as JSON."""
        if self._proc is None:
            self._start()
        assert self._proc is not None
        # Lost-run ceiling: half the test's timeout (``default_timeout``), so a hung case
        # fails here by name. A case takes ~0.03 s once node is warm on a dev host.
        ceiling = default_timeout()
        self._next_id += 1
        req = {"id": self._next_id, "program": program, "timeout_ms": int(ceiling * 500)}
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        try:
            reply = json.loads(self._lines.get(timeout=ceiling))  # flake-ok: default_timeout()
        except queue.Empty:
            self.close()
            self._start()  # the next case gets a child with no stale reply queued
            raise AssertionError(f"node gave no verdict within {ceiling}s") from None
        assert reply["id"] == self._next_id, reply
        assert reply["ok"], reply["err"]
        return json.loads(reply["out"][-1])

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
