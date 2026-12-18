"""With the runtime fabric on, a frame the stdin pump read before the dispatch loop
existed (the Windows early pump, started while the server answered its first list) is
charged its wire bytes like any later frame: past the 128 MiB held-bytes bound such a
call gets the busy answer. Each case runs in a fresh process, started with the switch
on, because the reader that sizes those frames is the one the process starts with.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent

#: Four calls, all read by the real pump before the loop is built: a slow one the loop
#: runs first, then three of 45 MiB, then a ping. Two fit under 128 MiB; the third is
#: refused busy, at once: before the ping is answered and before any call is released.
_SCRIPT = r"""
import io, json, os, sys, threading
import pytest
from mcp_shared_helpers import _LoopHarness
from kiro_crew import mcp_shared, mcp_shared_wire, mcp_shared_listing as listing
from kiro_crew.testing.wait import wait_until

offload = sys.argv[1] == "parked"
rfd, wfd = os.pipe()
pump = mcp_shared_wire._start_stdin_pump(io.TextIOWrapper(io.open(rfd, "rb")))
blob = "x" * (45 * 1024 * 1024)
frames = [{"jsonrpc": "2.0", "id": i, "method": "tools/call",
           "params": {"name": "slow", "arguments": {"blob": blob if i > 1 else ""}}}
          for i in (1, 2, 3, 4)]
frames.append({"jsonrpc": "2.0", "id": "b", "method": "ping"})  # answered after call 4
data = b"".join((json.dumps(f) + "\n").encode() for f in frames)
del frames, blob


def write():
    view = memoryview(data)
    while view:
        view = view[os.write(wfd, view):]


writer = threading.Thread(target=write, daemon=True)
writer.start()
wait_until(lambda: pump.qsize() == 5, timeout=60.0, describe=lambda: f"queued {pump.qsize()}")
del data
early = listing.EarlyFrames()
early.pump = pump
state = listing._EarlyState()
state.served, state.frames = True, early
mp = pytest.MonkeyPatch()
mp.setattr(mcp_shared, "_EARLY", state)
started, release = threading.Event(), threading.Event()


def call_tool(name, args):
    started.set()
    assert release.wait(timeout=60.0)
    return "done"


harness = _LoopHarness(mp, call_tool, loop_kwargs={"offload_calls": True} if offload else {})
try:
    harness.wait_for(lambda: any(r[0] == "b" for r in harness.responses), timeout=60.0)
    refused_first = [r[0] for r in harness.responses if r[0] != "b"]
finally:
    release.set()
harness.wait_for(lambda: {1, 2, 3, 4} <= {r[0] for r in harness.responses}, timeout=60.0)
os.close(wfd)
harness.close()
answers = {str(r[0]): (r[2] or {}).get("message", "done") for r in harness.responses}
answers["answered before the release"] = refused_first
print("ANSWERS " + json.dumps(answers, sort_keys=True))
"""

_BUSY = {
    "pending": "Server busy: pending tool-call queue is full; retry",
    "parked": "Server busy: parked-call table is full; retry",
}


def _run(switch: str, script: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, KIROCREW_RUNTIME_FABRIC=switch)
    env["PYTHONPATH"] = os.pathsep.join([str(_ROOT / "src"), str(_ROOT / "test")])
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        env=env,
        cwd=_ROOT,
        capture_output=True,
        encoding="utf-8",
        timeout=180,
    )


@pytest.mark.parametrize("where", ["pending", "parked"])
def test_frames_the_early_pump_read_count_toward_the_bytes_bound(where):
    done = _run("1", _SCRIPT, where)
    lines = [x for x in done.stdout.splitlines() if x.startswith("ANSWERS ")]
    assert done.returncode == 0 and lines, done.stdout + done.stderr
    answers = json.loads(lines[-1][len("ANSWERS ") :])
    assert answers == {
        "1": "done",
        "2": "done",
        "3": "done",
        "4": _BUSY[where],
        "b": "done",
        "answered before the release": [4],
    }


_IMPORT = (
    "import sys; from kiro_crew import mcp_shared_wire as w; "
    "f = w._read_message; print(getattr(getattr(f, 'func', f), '__module__', None), "
    "'kiro_crew.mcp_shared_wire_sized' in sys.modules)"
)


@pytest.mark.parametrize(
    ("switch", "reader"),
    [("0", "kiro_crew.mcp_shared_wire False"), ("1", "kiro_crew.mcp_shared_wire_sized True")],
    ids=["off", "on"],
)
def test_the_wire_reader_is_sized_from_import_only_with_the_switch_on(switch, reader):
    """Off, the reader is main's and the sizing module is never loaded."""
    done = _run(switch, _IMPORT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == reader
