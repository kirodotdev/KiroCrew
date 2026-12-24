"""With the runtime fabric on, a frame the stdin pump read before the dispatch loop
existed (the Windows early pump, started while the server answered its first list) is
charged its wire bytes like any later frame: past the 128 MiB held-bytes bound such a
call gets the busy answer. Each case runs in a fresh process started with the switch on,
as a shared backend starts; the bound there is lowered to 1 MiB, so the frames are small.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The children start one after the other, on one worker.
pytestmark = pytest.mark.xdist_group("mcp_shared_early_frame_bytes")

_ROOT = Path(__file__).resolve().parent.parent

#: Four calls, all read by the real pump before the loop is built: a slow one the loop
#: runs first, then three of 360 KiB, then a ping. Two fit under 1 MiB; the third is
#: refused busy, at once: before the ping is answered and before any call is released.
_SCRIPT = r"""
import io, json, os, sys, threading
import pytest
from mcp_shared_helpers import _LoopHarness
from kiro_crew import mcp_shared, mcp_shared_dispatch_fabric as fab
from kiro_crew import mcp_shared_wire, mcp_shared_listing as listing
from kiro_crew.testing.wait import wait_until

WAIT_SECS = float(sys.argv[2])
offload = sys.argv[1] == "parked"
rfd, wfd = os.pipe()
pump = mcp_shared_wire._start_stdin_pump(io.TextIOWrapper(io.open(rfd, "rb")))
blob = "x" * (360 * 1024)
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
wait_until(lambda: pump.qsize() == 5, timeout=WAIT_SECS, describe=lambda: f"queued {pump.qsize()}")
del data
early = listing.EarlyFrames()
early.pump = pump
state = listing._EarlyState()
state.served, state.frames = True, early
mp = pytest.MonkeyPatch()
assert fab.FABRIC_HELD_ARGS_BYTES_MAX == 128 * 1024 * 1024
mp.setattr(fab, "FABRIC_HELD_ARGS_BYTES_MAX", 1024 * 1024)
mp.setattr(mcp_shared, "_EARLY", state)
started, release = threading.Event(), threading.Event()


def call_tool(name, args):
    started.set()
    assert release.wait(timeout=WAIT_SECS)
    return "done"


harness = _LoopHarness(mp, call_tool, loop_kwargs={"offload_calls": True} if offload else {})
try:
    harness.wait_for(lambda: any(r[0] == "b" for r in harness.responses), timeout=WAIT_SECS)
    refused_first = [r[0] for r in harness.responses if r[0] != "b"]
finally:
    release.set()
harness.wait_for(lambda: {1, 2, 3, 4} <= {r[0] for r in harness.responses}, timeout=WAIT_SECS)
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
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.mark.parametrize("where", ["pending", "parked"])
def test_frames_the_early_pump_read_count_toward_the_bytes_bound(where):
    done = _run("1", _SCRIPT, where, str(FALLBACK_TIMEOUT_SECS / 4))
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
    "'kiro_crew.mcp_frame_bytes' in sys.modules)"
)


@pytest.mark.parametrize(
    ("switch", "reader"),
    [("0", "kiro_crew.mcp_shared_wire False"), ("1", "kiro_crew.mcp_shared_wire False")],
    ids=["off", "on"],
)
def test_importing_the_wire_reads_no_switch_and_wraps_no_reader(switch, reader):
    """Either way the import leaves main's reader in place and loads no sizing module:
    the switch is read at each read."""
    done = _run(switch, _IMPORT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == reader


#: One start-up path per mode, in a process started with the switch on; stdin holds
#: ``initialize`` and a ``tools/call`` that spells the size key itself, which the early
#: reader leaves for the loop.
_EDGES = r"""
import json, sys
import pytest
from kiro_crew import mcp_shared, mcp_shared_wire, mcp_frame_bytes as ws

mode = sys.argv[1]
mp = pytest.MonkeyPatch()
made = []
real = ws._Counted
mp.setattr(ws, "_Counted", lambda s: made.append(1) or real(s))
before = mcp_shared_wire._read_message
if mode == "once":
    from kiro_crew import mcp_shared_dispatch_fabric as fab
    loop = fab.LoopFabric("t", step_workers=None, pending_wait_max_secs=None,
                          offload_calls=False, deferred={})
    same = mcp_shared_wire._read_message is before
    frame = mcp_shared_wire._frame_within(sys.stdin, None, None)
    loop.shutdown()
    print("RESULT " + json.dumps([same, len(made), frame[ws.WIRE_BYTES],
                                  mcp_shared_wire._read_message is before]))
elif mode == "early":
    from kiro_crew import mcp_shared_listing as listing
    server = listing.StdioServer("t", "0", lambda: [{"name": "t", "inputSchema": {}}])
    listing.serve_before_handlers(server, wait_secs=5.0)
    call = [f for f in listing.take_early_frames().pending if f is not None][-1]
    print("RESULT " + json.dumps([call[ws.WIRE_BYTES], call["params"]["arguments"][ws.WIRE_BYTES]]))
elif mode == "relay":
    from kiro_crew import mcp_listing_relay as relay
    answers = relay.Listing({"protocolVersion": "2024-11-05", "capabilities": {}}, [])
    mp.setattr(relay, "fetch_listing", lambda _c: (answers, ""))
    frames = relay.relay_before_boot("mcp-work", wait_secs=5.0)
    call = [f for f in frames.pending if f is not None][-1]
    print("RESULT " + json.dumps([call[ws.WIRE_BYTES], call["params"]["arguments"][ws.WIRE_BYTES]]))
elif mode == "facade":
    mp.setattr(mcp_shared, "_read_message", lambda _s: {"patched": True})
    print("RESULT " + json.dumps([mcp_shared_wire._frame_within(sys.stdin, None, None)]))
"""

_KEY = json.loads('"\\u0000kirocrew-wire-bytes"')
_FRAMES = [
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2024-11-05"},
    },
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        _KEY: 0,
        "params": {"name": "t", "arguments": {"x": 1, _KEY: 0}},
    },
]


#: Each frame as the client writes it: the child reads these bytes as they are, because
#: they go in as bytes (a text ``input`` is sent with "\r\n" line ends on Windows).
_LINES = [(json.dumps(f) + "\n").encode("utf-8") for f in _FRAMES]


def _edge(mode: str, switch: str = "1") -> tuple[list, str]:
    env = dict(os.environ, KIROCREW_RUNTIME_FABRIC=switch)
    env["PYTHONPATH"] = os.pathsep.join([str(_ROOT / "src"), str(_ROOT / "test")])
    done = subprocess.run(
        [sys.executable, "-c", _EDGES, mode],
        env=env,
        cwd=_ROOT,
        input=b"".join(_LINES[3:] if mode == "once" else _LINES[:2] + _LINES[3:]),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    stdout, stderr = done.stdout.decode("utf-8"), done.stderr.decode("utf-8")
    out = [x for x in stdout.splitlines() if x.startswith("RESULT ")]
    assert done.returncode == 0 and out, stdout + stderr
    answers = "\n".join(x for x in stdout.splitlines() if not x.startswith("RESULT "))
    return json.loads(out[-1][len("RESULT ") :]), answers + stderr


_CALL_BYTES = len(_LINES[3])


def test_on_at_import_the_loop_keeps_the_sized_reader_and_counts_once():
    assert _edge("once")[0] == [True, 1, _CALL_BYTES, True]


@pytest.mark.parametrize("mode", ["early", "relay"])
def test_the_early_answers_send_no_size_and_overwrite_the_clients(mode):
    """Both early readers size the call they leave for the loop, the client's own 0
    overwritten; nothing they answered or logged carries the key."""
    result, answers = _edge(mode)
    assert result == [_CALL_BYTES, _CALL_BYTES]
    assert '"id": 1' in answers.replace('"id":1', '"id": 1') and "wire-bytes" not in answers


@pytest.mark.parametrize("switch", ["0", "1"], ids=["off", "on"])
def test_a_patch_of_the_facade_reader_still_takes_effect(switch):
    sized = {_KEY: 0} if switch == "1" else {}
    assert _edge("facade", switch)[0] == [{"patched": True, **sized}]


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
def test_the_stdin_pump_reads_mains_way_off_and_the_sized_way_on(fabric, monkeypatch):
    """Off, the pump reads each frame with main's ``_read_message`` and never calls a
    replaced ``_frame_within`` (main's tests script that seam for the loop alone); on,
    it reads through ``_frame_within``, the read that sizes the frame."""
    from kiro_crew import mcp_shared
    from kiro_crew import mcp_shared_wire as wire

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    seen: list[str] = []
    monkeypatch.setattr(mcp_shared, "_frame_within", lambda *a, **k: seen.append("frame_within"))
    monkeypatch.setattr(mcp_shared, "_read_message", lambda stdin: seen.append("read_message"))

    frames = wire._start_stdin_pump(object())

    assert frames.get(timeout=FALLBACK_TIMEOUT_SECS) is None
    assert seen == (["frame_within"] if fabric == "1" else ["read_message"])
