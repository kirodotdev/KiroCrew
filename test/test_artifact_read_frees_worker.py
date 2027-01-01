"""A slow artifact body read must not hold the stdio loop's only worker.

The gateway can take many seconds to mask a large body, and ``artifact_get`` and
``artifact_revert`` wait for it. Held on the worker, that wait made every other tool
of the same server wait too. Ordering here is observed through the loop and through
events the stand-in read sets, never through a sleep.
"""

from __future__ import annotations

import gc
import threading
import weakref
from typing import Any

from test_mcp_shared import _LoopHarness, _tools_call

from kiro_crew.artifact_body_read import BodyRead
from kiro_crew.mcp_shared import drive_deferred
from kiro_crew.mcp_shared_calls import _StepPool
from kiro_crew.mcp_tools import artifacts
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_BOUND_SECS = 30.0


def _call(req_id: Any, tool: str, arguments: dict[str, Any]) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }


def _cancel(req_id: Any) -> dict:
    return {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": req_id}}


def _call_tool(name: str, args: dict[str, Any]) -> Any:
    handler = artifacts.HANDLERS.get(name)
    return handler(name, args) if handler else f"done:{name}"


def _text(harness: _LoopHarness, req_id: Any) -> str:
    return next(r for r in harness.responses if r[0] == req_id)[1]["content"][0]["text"]


class _HeldRead:
    """Stands in for the gateway read: answers once ``release`` is set."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.returned = threading.Event()

    def __call__(self, path: str, **_kwargs: Any) -> dict[str, Any]:
        self.started.set()
        assert self.release.wait(_BOUND_SECS), "the test never released the read"
        self.returned.set()
        return {"slug": "big", "name": "Big", "kind": "document", "version": 2, "content": "body"}


def test_another_tool_answers_while_a_body_read_is_open(monkeypatch) -> None:
    read = _HeldRead()
    monkeypatch.setattr(artifacts.mcp_core, "_get", read)
    harness = _LoopHarness(monkeypatch, _call_tool)
    try:
        harness.send(_call(1, "artifact_get", {"slug": "big"}))
        assert read.started.wait(_BOUND_SECS)
        harness.send(_tools_call(2, "fast"))
        assert harness.wait_for(lambda: any(r[0] == 2 for r in harness.responses))
        assert not any(r[0] == 1 for r in harness.responses)
        read.release.set()
        assert harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
        assert "body" in _text(harness, 1)
        assert _text(harness, 2) == "done:fast"
        # A server that exits does not wait for a read.
        readers = [t for t in threading.enumerate() if t.name.startswith("artifact-read")]
        assert readers and all(t.daemon for t in readers)
    finally:
        read.release.set()
        harness.close()


def test_a_revert_cancelled_during_its_read_writes_nothing(monkeypatch) -> None:
    read = _HeldRead()
    writes: list[Any] = []
    monkeypatch.setattr(artifacts.mcp_core, "_get", read)
    monkeypatch.setattr(artifacts.mcp_core, "_patch", lambda *a, **k: writes.append(a) or {})
    harness = _LoopHarness(monkeypatch, _call_tool)
    try:
        harness.send(_call(1, "artifact_revert", {"slug": "big", "target_version": 2}))
        assert read.started.wait(_BOUND_SECS)
        harness.send(_cancel(1))
        # A later call is answered only after the loop consumed the cancel.
        harness.send(_tools_call(2, "fast"))
        assert harness.wait_for(lambda: any(r[0] == 2 for r in harness.responses))
        read.release.set()
        assert read.returned.wait(_BOUND_SECS)
        harness.send(_tools_call(3, "fast"))
        assert harness.wait_for(lambda: any(r[0] == 3 for r in harness.responses))
        assert writes == []
        assert not any(r[0] == 1 for r in harness.responses)
    finally:
        read.release.set()
        harness.close()


class _Gate:
    """Holds the step at one point: ``reached`` once there, goes on at ``go``."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.go = threading.Event()

    def hold(self) -> None:
        self.reached.set()
        assert self.go.wait(_BOUND_SECS), "the test never let the step go on"


def _revert_cancelled_while_held(monkeypatch, gate: _Gate, writes: list[Any]) -> _LoopHarness:
    """Start a revert, cancel it while ``gate`` holds its step, then let it go on."""
    monkeypatch.setattr(
        artifacts.mcp_core, "_get", lambda *a, **k: {"version": 2, "content": "old"}
    )
    harness = _LoopHarness(monkeypatch, _call_tool)
    harness.send(_call(1, "artifact_revert", {"slug": "big", "target_version": 2}))
    assert gate.reached.wait(_BOUND_SECS)
    harness.send(_cancel(1))
    # A later call is answered only after the loop consumed the cancel.
    harness.send(_tools_call(2, "fast"))
    assert harness.wait_for(lambda: any(r[0] == 2 for r in harness.responses))
    gate.go.set()
    assert harness.wait_for(
        lambda: any(r[0] == 1 for r in harness.responses) or _cancelled_rows(harness, 1)
    )
    assert len(writes) == 1
    return harness


def _cancelled_rows(harness: _LoopHarness, req_id: Any) -> list:
    return [
        c
        for c in harness.sel_mock.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == "cancelled" and c.kwargs.get("request_id") == str(req_id)
    ]


def test_a_revert_cancelled_as_its_read_ends_is_answered_as_it_ran(monkeypatch) -> None:
    # The cancel lands while the step that saw the read done is running, before
    # its write: too late to stop the write, so the log must not say cancelled.
    gate, writes = _Gate(), []
    real_revert = artifacts._revert_to

    def held_revert(*args: Any) -> str:
        gate.hold()
        return real_revert(*args)

    monkeypatch.setattr(artifacts, "_revert_to", held_revert)
    monkeypatch.setattr(
        artifacts.mcp_core, "_patch", lambda *a, **k: writes.append(a) or {"version": 3}
    )
    harness = None
    try:
        harness = _revert_cancelled_while_held(monkeypatch, gate, writes)
        assert "Reverted big" in _text(harness, 1)
        assert _cancelled_rows(harness, 1) == []
    finally:
        gate.go.set()
        if harness is not None:
            harness.close()


def test_a_revert_cancelled_during_its_write_is_answered_as_it_ran(monkeypatch) -> None:
    gate, writes = _Gate(), []

    def held_patch(*args: Any, **_kwargs: Any) -> dict[str, Any]:
        gate.hold()
        writes.append(args)
        return {"version": 3}

    monkeypatch.setattr(artifacts.mcp_core, "_patch", held_patch)
    harness = None
    try:
        harness = _revert_cancelled_while_held(monkeypatch, gate, writes)
        assert any(r[0] == 1 for r in harness.responses)
        assert _cancelled_rows(harness, 1) == []
    finally:
        gate.go.set()
        if harness is not None:
            harness.close()


def test_a_revert_whose_write_raises_after_a_cancel_is_audited_failed(monkeypatch) -> None:
    gate, writes = _Gate(), []

    def held_patch(*args: Any, **_kwargs: Any) -> Any:
        gate.hold()
        writes.append(args)
        return None  # not a dict: the revert raises once the write is sent

    monkeypatch.setattr(artifacts.mcp_core, "_patch", held_patch)
    harness = None
    try:
        harness = _revert_cancelled_while_held(monkeypatch, gate, writes)
        assert any(r[0] == 1 for r in harness.responses)
        assert _cancelled_rows(harness, 1) == []
        outcomes = [
            c.kwargs.get("outcome")
            for c in harness.sel_mock.log_tool_invocation.call_args_list
            if c.kwargs.get("request_id") == "1"
        ]
        assert outcomes == ["failed"]
    finally:
        gate.go.set()
        if harness is not None:
            harness.close()


def test_a_read_only_call_cancelled_as_its_read_ends_is_dropped(monkeypatch) -> None:
    # artifact_get writes nothing, so a cancel that lands in its last step still
    # drops the answer and is audited as cancelled.
    gate = _Gate()
    parked = BodyRead(lambda: "text", lambda text: gate.hold() or text)
    monkeypatch.setitem(artifacts.HANDLERS, "artifact_get", lambda name, args: parked)
    harness = _LoopHarness(monkeypatch, _call_tool)
    try:
        harness.send(_call(1, "artifact_get", {"slug": "big"}))
        assert gate.reached.wait(_BOUND_SECS)
        harness.send(_cancel(1))
        harness.send(_tools_call(2, "fast"))
        assert harness.wait_for(lambda: any(r[0] == 2 for r in harness.responses))
        gate.go.set()
        assert harness.wait_for(lambda: bool(_cancelled_rows(harness, 1)))
        assert not any(r[0] == 1 for r in harness.responses)
    finally:
        gate.go.set()
        harness.close()


def test_a_read_starts_only_when_the_call_is_first_stepped() -> None:
    # A call the loop refuses (its parked table full) is never stepped, so it
    # never holds a reader.
    reads: list[str] = []
    parked = BodyRead(lambda: reads.append("read") or "text", lambda text: text)
    assert parked._future is None
    parked.cancel()
    assert reads == []
    assert drive_deferred(BodyRead(lambda: reads.append("read") or "text", str)) == "text"
    assert reads == ["read"]


def test_an_idle_pool_worker_keeps_no_finished_result() -> None:
    class _Body:
        pass

    pool = _StepPool(1, "idle-test")
    try:
        future = pool.submit(_Body)
        kept = weakref.ref(future.result(timeout=FALLBACK_TIMEOUT_SECS))
        del future
        # Freed by reference counting alone, not only by a cycle collection.
        gc.disable()
        try:
            wait_until(lambda: kept() is None, timeout=FALLBACK_TIMEOUT_SECS)
        finally:
            gc.enable()
    finally:
        pool.shutdown()
