"""With the runtime fabric on, one shared backend's pending queue and parked table hold at
most ``FABRIC_HELD_ARGS_BYTES_MAX`` bytes of request args beside their count bounds; over
it a call gets the count bound's own refusal. With it off, main's counts alone hold.
"""

from __future__ import annotations

import collections
import io
import json
import os
import random
import threading
import types

import pytest
from mcp_shared_helpers import _framing_undetected  # noqa: F401 - autouse fixture
from mcp_shared_helpers import _LoopHarness

from kiro_crew import mcp_frame_bytes as wire_sized
from kiro_crew import mcp_shared
from kiro_crew import mcp_shared_dispatch_fabric as fab
from kiro_crew import mcp_shared_listing as listing
from kiro_crew import mcp_shared_wire
from kiro_crew.mcp_shared_calls_fabric import OnStepPool
from kiro_crew.mcp_shared_wire import MAX_CONTENT_LENGTH_BYTES
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

MIB = 1024 * 1024


def _call(req_id, name: str, blob: str = "") -> dict:
    params = {"name": name, "arguments": {"blob": blob}}
    return {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params}


@pytest.fixture
def f():
    before = mcp_shared_wire._read_message
    fabric = fab.LoopFabric(
        "t", step_workers=None, pending_wait_max_secs=None, offload_calls=True, deferred={}
    )
    yield fabric
    fabric.shutdown()
    assert mcp_shared_wire._read_message is before, "the fabric must not replace the reader"


def _read(fabric, frame) -> dict:
    """*frame* (a dict, or raw JSON text) read off a stdin as the loop reads it."""
    line = frame if isinstance(frame, str) else json.dumps(frame)
    stdin = types.SimpleNamespace(buffer=io.BytesIO((line + "\n").encode()))
    msg = wire_sized.read_frame(stdin)  # what both reads call with the switch on
    assert isinstance(msg, dict)
    return msg


def _wire(frame) -> int:
    return len(json.dumps(frame)) + 1


def _parked(size: int) -> types.SimpleNamespace:
    return types.SimpleNamespace(deferred=OnStepPool(lambda: "x", size))


def test_the_bound_is_128_mib_of_wire_bytes():
    assert fab.FABRIC_HELD_ARGS_BYTES_MAX == 128 * MIB
    assert MAX_CONTENT_LENGTH_BYTES <= fab.FABRIC_HELD_ARGS_BYTES_MAX
    assert 1000 * 100_000 <= fab.FABRIC_HELD_ARGS_BYTES_MAX


@pytest.mark.parametrize("unit", ["0", '""', "{}", "[]", '"a"'])
def test_a_frame_counts_its_wire_length_whatever_it_holds(f, unit):
    """Empty containers and empty strings count as the bytes they took on the wire."""
    text = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"t","arguments":{"a":[%s]}}}'
    line = text % ",".join([unit] * 2000)
    req = _read(f, line)
    assert req[fab.WIRE_BYTES] == len(line) + 1
    assert req["params"]["arguments"].wire_bytes == len(line) + 1


class _NoWalk:
    """A payload the cap must not walk: any read of it fails the test."""

    def _walked(self, *_a):
        pytest.fail("the payload was walked")

    __len__ = __iter__ = __getitem__ = __contains__ = __str__ = __repr__ = _walked
    keys = items = values = get = _walked


def test_taking_the_size_reads_the_frame_once_and_the_cap_reads_no_payload(f, monkeypatch):
    """The size is the bytes the one parse read, not a second pass over a 16 MiB frame,
    and the pending cap reads only that size."""
    line = json.dumps(_call(1, "t", "x" * (16 * MIB)))
    reads = []
    real = mcp_shared_wire._read_message
    stdin = types.SimpleNamespace(buffer=io.BytesIO((line + "\n").encode()))
    with monkeypatch.context() as spy:  # undone before ``f`` gives its reader back
        spy.setattr(json, "dumps", lambda *a, **k: pytest.fail("the frame was re-encoded"))
        msg = wire_sized.read_sized(lambda stdin: reads.append(1) or real(stdin), stdin)
    assert reads == [1]
    assert msg[fab.WIRE_BYTES] == len(line) + 1
    req = {"jsonrpc": "2.0", "id": 2, "params": _NoWalk(), fab.WIRE_BYTES: len(line) + 1}
    assert f.pending_max(req) == fab.FABRIC_PENDING_CALLS_MAX


def test_many_tiny_calls_are_admitted_up_to_the_count(f):
    for i in range(2000):
        req = _read(f, _call(i, "t"))
        assert f.pending_max(req) == fab.FABRIC_PENDING_CALLS_MAX
        f.note_pending(req)
    assert f.pending_total == sum(_wire(_call(i, "t")) for i in range(2000))


def test_one_frame_sized_call_alone_is_admitted_pending_and_parked(f):
    big = _read(f, _call(1, "t", "x" * (MAX_CONTENT_LENGTH_BYTES - 200)))
    assert f.pending_max(big) == fab.FABRIC_PENDING_CALLS_MAX
    pool = OnStepPool(lambda: "x", big["params"]["arguments"].wire_bytes)
    assert f.parked_max(pool) == fab.FABRIC_DEFERRED_PARKED_MAX


def test_a_fleet_of_1000_calls_of_100_kb_is_never_refused(f):
    blob = "x" * 100_000
    for i in range(500):
        req = _read(f, _call(i, "t", blob))
        assert f.pending_max(req) == fab.FABRIC_PENDING_CALLS_MAX
        f.note_pending(req)
    for i in range(500):
        boxed = OnStepPool(lambda: "x", _wire(_call(i, "t", blob)))
        assert f.parked_max(boxed) == fab.FABRIC_DEFERRED_PARKED_MAX
        f.deferred[str(i)] = types.SimpleNamespace(deferred=boxed)


def test_a_mix_at_the_bound_admits_the_last_byte_and_refuses_the_next(f, monkeypatch):
    f.deferred["p"] = _parked(400)
    f.note_pending(_read(f, _call(1, "t", "x" * 100)))
    size = _wire(_call(2, "t", "y" * 200))
    monkeypatch.setattr(fab, "FABRIC_HELD_ARGS_BYTES_MAX", 400 + f.pending_total + size)
    assert f.pending_max(_read(f, _call(2, "t", "y" * 200))) == fab.FABRIC_PENDING_CALLS_MAX
    assert f.pending_max(_read(f, _call(2, "t", "y" * 201))) == 0
    assert f.parked_max(OnStepPool(lambda: "x", size)) == fab.FABRIC_DEFERRED_PARKED_MAX
    assert f.parked_max(OnStepPool(lambda: "x", size + 1)) == 0


def test_a_call_leaving_the_queue_frees_its_bytes_once_and_never_below_zero(f):
    a, b = _read(f, _call(1, "t", "x" * 500)), _read(f, _call(2, "t", "y" * 50))
    f.note_pending(a)
    f.note_pending(b)
    f.forget_pending(a)  # a cancelled call settled out of the queue
    assert f.pending_total == _wire(_call(2, "t", "y" * 50))
    f.forget_pending(a)  # an abandon or a second settle frees nothing more
    assert f.pending_total == _wire(_call(2, "t", "y" * 50))
    assert (
        f.take_next(collections.deque([b]), lambda _p: None, set(), lambda *a: None, lambda _p: "")
        is b
    )
    assert f.pending_total == 0 and f.pending_since == {}


def test_a_parked_call_that_ends_frees_its_bytes(f, monkeypatch):
    monkeypatch.setattr(fab, "FABRIC_HELD_ARGS_BYTES_MAX", 1000)
    f.deferred["p"] = _parked(900)
    assert f.parked_max(OnStepPool(lambda: "x", 200)) == 0
    del f.deferred["p"]  # settled, cancelled or abandoned: it leaves the table
    assert f.parked_max(OnStepPool(lambda: "x", 200)) == fab.FABRIC_DEFERRED_PARKED_MAX


def _offloaded(f) -> list:
    """``wrap_call`` over a tool that records the args it was handed."""
    seen: list = []
    return seen, f.wrap_call(lambda name, args: seen.append(dict(args)) or "ok")


def test_a_parked_call_keeps_its_size_through_any_number_of_later_frames(f):
    """The checker's shape: a 4 MiB call waits while 8,200 small calls are read; its size
    rides on its own request, so nothing later can take it away."""
    big = _read(f, _call(1, "t", "x" * (4 * MIB)))
    f.note_pending(big)
    for i in range(8200):
        f.note_pending(_read(f, _call(1000 + i, "t")))
    queue = collections.deque([big])
    assert f.take_next(queue, lambda _p: None, set(), lambda *a: None, lambda _p: "") is big
    seen, call = _offloaded(f)
    pool = call("t", big["params"]["arguments"])
    assert pool.held_bytes == _wire(_call(1, "t", "x" * (4 * MIB))) > 4 * MIB
    pool.step()
    assert fab.WIRE_BYTES not in seen[0]


def test_no_phantom_bytes_after_a_dispatched_call(f):
    """The checker's shape: a 100 KB call dispatched at once, then 2,000 calls with no
    arguments: each counts its own small frame, never the big one."""
    _seen, call = _offloaded(f)
    big = _read(f, _call(1, "t", "x" * 100_000))
    call("t", big["params"]["arguments"])
    for i in range(2000):
        req = _read(f, {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "t"}})
        frame = {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "t"}}
        assert req[fab.WIRE_BYTES] == _wire(frame)
        assert call("t", req["params"]["arguments"]).held_bytes == _wire(frame)


def test_held_bytes_equal_the_frames_really_held_in_any_sequence(f):
    rng = random.Random(32)
    _seen, call = _offloaded(f)
    pending: list = []
    for step in range(3000):
        kind = rng.choice(["pend", "pend", "park", "take", "settle", "cancel"])
        if kind == "pend":
            req = _read(f, _call(step, "t", "x" * rng.randrange(0, 5000)))
            f.note_pending(req)
            pending.append(req)
        elif kind == "park":
            req = _read(f, _call(step, "t", "y" * rng.randrange(0, 5000)))
            f.deferred[str(step)] = types.SimpleNamespace(
                deferred=call("t", req["params"]["arguments"])
            )
        elif kind == "take" and pending:
            req = pending.pop(0)
            assert (
                f.take_next(
                    collections.deque([req]), lambda _p: None, set(), lambda *a: None, lambda _p: ""
                )
                is req
            )
            f.deferred[f"t{step}"] = types.SimpleNamespace(
                deferred=call("t", req["params"]["arguments"])
            )
        elif kind == "settle" and f.deferred:
            del f.deferred[rng.choice(list(f.deferred))]
        elif kind == "cancel" and pending:
            f.forget_pending(pending.pop(rng.randrange(len(pending))))
        held = sum(r[fab.WIRE_BYTES] for r in pending)
        held += sum(e.deferred.held_bytes for e in f.deferred.values())
        assert f.pending_total + sum(e.deferred.held_bytes for e in f.deferred.values()) == held


# -- the real loop -------------------------------------------------------------------


def _barrier(harness, name: str) -> None:
    harness.send({"jsonrpc": "2.0", "id": name, "method": "ping"})
    harness.wait_for(lambda: any(r[0] == name for r in harness.responses))


def _outcomes(harness, outcome: str) -> list:
    calls = harness.sel_mock.log_tool_invocation.call_args_list
    return sorted(str(c.kwargs["request_id"]) for c in calls if c.kwargs.get("outcome") == outcome)


def _error(harness, req_id):
    return next(r[2] for r in harness.responses if r[0] == req_id)


def _held_loop(monkeypatch, request, fabric: bool, **loop_kwargs):
    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
        # Off, the loop reads no byte count: a read would raise here.
        monkeypatch.setattr(wire_sized, "_Counted", lambda _s: pytest.fail("counted off"))
    # Two 600-byte calls do not fit together; one does (raising=False: a tree without the
    # cap fails the asserts below, not this patch).
    monkeypatch.setattr(fab, "FABRIC_HELD_ARGS_BYTES_MAX", 1000, raising=False)
    started, release = threading.Event(), threading.Event()

    def call_tool(name, args):
        if name == "slow":
            started.set()
            assert release.wait(timeout=30.0), "the test never released the slow call"
        return f"done:{name}"

    harness = _LoopHarness(monkeypatch, call_tool, loop_kwargs=loop_kwargs)
    return harness, started, release


def _done(harness, req_id, name: str) -> None:
    """*req_id* was answered with its tool's own text, not a tool error turned into text."""
    result = next(r[1] for r in harness.responses if r[0] == req_id)
    assert [c["text"] for c in result["content"]] == [f"done:{name}"], result


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_pending_queue_refuses_past_the_bytes_only_with_it_on(monkeypatch, request, fabric):
    harness, started, release = _held_loop(monkeypatch, request, fabric)
    try:
        harness.send(_call(1, "slow"))
        assert started.wait(30.0)
        harness.send(_call(2, "a", "x" * 600))
        harness.send(_call(3, "b", "x" * 600))  # on: past the bytes, refused busy
        harness.send(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}}
        )
        harness.send(_call(4, "c", "x" * 600))  # on: fits once the cancelled call is settled
        _barrier(harness, "b1")
        refused = sorted(r[0] for r in harness.responses if r[2] is not None)
        assert refused == ([3] if fabric else [])
        if fabric:
            assert _error(harness, 3) == {
                "code": -32000,
                "message": "Server busy: pending tool-call queue is full; retry",
            }
            assert _outcomes(harness, "rejected_busy") == ["3"]
        release.set()
        harness.wait_for(lambda: {1, 4} <= {r[0] for r in harness.responses})
        _done(harness, 1, "slow")
        assert 2 not in {r[0] for r in harness.responses}
    finally:
        release.set()
        harness.close()


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_parked_table_refuses_past_the_bytes_and_frees_them(monkeypatch, request):
    harness, started, release = _held_loop(monkeypatch, request, True, offload_calls=True)
    try:
        harness.send(_call(1, "slow", "x" * 600))  # parked, running on the step pool
        assert started.wait(30.0)
        harness.send(_call(2, "b", "x" * 600))  # past the bytes: the full-table refusal
        harness.wait_for(lambda: any(r[0] == 2 for r in harness.responses))
        assert _error(harness, 2) == {
            "code": -32000,
            "message": "Server busy: parked-call table is full; retry",
        }
        assert _outcomes(harness, "failed") == ["2"]
        release.set()
        harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
        _done(harness, 1, "slow")
        harness.send(_call(3, "c", "x" * 600))  # call 1's bytes are free again
        harness.wait_for(lambda: any(r[0] == 3 for r in harness.responses))
        assert _error(harness, 3) is None
    finally:
        release.set()
        harness.close()


def test_a_client_cannot_send_its_own_size(f):
    frame = _call(1, "t", "x" * 1000)
    frame[fab.WIRE_BYTES] = 0
    frame["params"]["arguments"][fab.WIRE_BYTES] = 0
    req = _read(f, frame)
    assert req[fab.WIRE_BYTES] == req["params"]["arguments"].wire_bytes == _wire(frame) > 1000


@pytest.mark.parametrize("offload", [True, False])
def test_a_tool_gets_its_arguments_as_the_client_sent_them(offload):
    """Whatever the client names one: none of its keys is the reader's to use."""
    loop = fab.LoopFabric(
        "t", step_workers=None, pending_wait_max_secs=None, offload_calls=offload, deferred={}
    )
    try:
        frame = _call(1, "t", "x")
        frame["params"]["arguments"][fab.WIRE_BYTES] = "mine"
        seen: list[dict] = []
        call = loop.wrap_call(lambda _name, args: seen.append(args) or "x")
        ran = call("t", _read(loop, frame)["params"]["arguments"])
        if offload:
            ran.step()
        assert seen == [frame["params"]["arguments"]]
    finally:
        loop.shutdown()


def test_a_content_length_frame_counts_header_and_body(f):
    """The body of a Content-Length frame is read with ``read``, not ``readline``."""
    body = json.dumps(_call(1, "t", "x" * (3 * MIB))).encode()
    data = b"Content-Length: %d\r\n\r\n" % len(body) + body
    stdin = types.SimpleNamespace(buffer=io.BytesIO(data))
    req = wire_sized.read_frame(stdin)
    assert isinstance(req, dict)
    assert req[fab.WIRE_BYTES] == req["params"]["arguments"].wire_bytes == len(data)


#: A size a client spelled under the reader's key, and what the fabric counts for it.
_SPELLED = [
    ("12", 0),
    (-(10**6), 0),
    (True, 0),
    (10**30, MAX_CONTENT_LENGTH_BYTES + 1024),
    (MAX_CONTENT_LENGTH_BYTES + 28, MAX_CONTENT_LENGTH_BYTES + 28),  # a full body's own header
    (600, 600),
]


@pytest.mark.parametrize(
    ("spelled", "counted"), _SPELLED, ids=["str", "neg", "bool", "huge", "full", "int"]
)
def test_a_size_the_client_spelled_counts_as_a_bounded_int(f, spelled, counted):
    """A frame the reader never sized (one carried from before the loop) keeps the
    client's own value under the key: every read takes only a real int, 0 up to a frame."""
    assert f.pending_max({"id": 2, fab.WIRE_BYTES: spelled}) == fab.FABRIC_PENDING_CALLS_MAX
    f.note_pending({"id": 1, fab.WIRE_BYTES: spelled})
    assert f.pending_total == counted
    boxed = f.wrap_call(lambda _n, _a: "x")("t", {fab.WIRE_BYTES: spelled})
    assert boxed.held_bytes == 0  # an argument, never a size


def _carried(monkeypatch, *frames) -> None:
    """*frames* as the loop's carried frames: read before the fabric's reader existed."""
    early = listing.EarlyFrames()
    early.pending.extend(frames)
    state = listing._EarlyState()
    state.served, state.frames = True, early
    monkeypatch.setattr(mcp_shared, "_EARLY", state)


def _spelled_call(req_id, name: str, spelled) -> dict:
    frame = _call(req_id, name)
    frame[fab.WIRE_BYTES] = spelled
    frame["params"]["arguments"][fab.WIRE_BYTES] = spelled
    return frame


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("spelled", ["12", -(10**6)], ids=["str", "neg"])
def test_a_carried_frame_cannot_spell_its_size(monkeypatch, request, spelled):
    """A string must not end the backend; a negative size must not open room under the bound."""
    _carried(monkeypatch, _spelled_call(1, "slow", spelled))
    sized, real = [], fab.LoopFabric.parked_max
    # The loop thread parks a call, then reads the next frame: a call it sized is parked.
    monkeypatch.setattr(fab.LoopFabric, "parked_max", lambda s, b: sized.append(1) or real(s, b))
    harness, started, release = _held_loop(monkeypatch, request, True, offload_calls=True)
    try:
        assert started.wait(30.0)
        harness.send(_call(2, "slow", "x" * 600))  # fits: call 1 counts 0
        harness.wait_for(lambda: len(sized) == 2)  # call 2 is parked
        harness.send(_call(3, "b", "x" * 600))  # past the bytes: the full-table refusal
        harness.wait_for(lambda: any(r[0] == 3 for r in harness.responses))
        assert _error(harness, 3) == {
            "code": -32000,
            "message": "Server busy: parked-call table is full; retry",
        }
        release.set()
        harness.wait_for(lambda: {1, 2} <= {r[0] for r in harness.responses})
        _done(harness, 1, "slow")
        _done(harness, 2, "slow")
    finally:
        release.set()
        harness.close()


@pytest.mark.usefixtures("runtime_fabric_on")
def test_with_the_switch_on_the_direct_read_and_the_pump_size_each_frame_once(monkeypatch):
    """The switch is read at each read, so a process that turned it on after import
    sizes every later frame, once, on both reads; the facade's reader is the one read."""
    made, real = [], wire_sized._Counted
    monkeypatch.setattr(wire_sized, "_Counted", lambda s: made.append(1) or real(s))
    line = json.dumps(_call(1, "t", "x" * 100)) + "\n"
    stdin = types.SimpleNamespace(buffer=io.BytesIO(line.encode()))
    direct = mcp_shared_wire._frame_within(stdin, None, None)
    rfd, wfd = os.pipe()
    with os.fdopen(wfd, "wb") as w:
        w.write(line.encode())
    with io.TextIOWrapper(io.open(rfd, "rb")) as piped:
        pump = mcp_shared_wire._start_stdin_pump(piped)
        pumped, end = pump.get(timeout=FALLBACK_TIMEOUT_SECS), pump.get(
            timeout=FALLBACK_TIMEOUT_SECS
        )
    assert made == [1, 1, 1] and end is None  # one per read, the end of the stream's too
    assert direct[fab.WIRE_BYTES] == pumped[fab.WIRE_BYTES] == len(line)


def test_with_the_switch_off_the_reads_call_mains_reader_unwrapped(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    seen = []
    monkeypatch.setattr(mcp_shared, "_read_message", lambda s: seen.append(s) or {"id": 1})
    stdin = types.SimpleNamespace(buffer=io.BytesIO(b""))
    assert mcp_shared_wire._frame_within(stdin, None, None) == {"id": 1} and seen == [stdin]
