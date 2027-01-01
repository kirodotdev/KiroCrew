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

from kiro_crew.mcp_shared import drive_deferred
from kiro_crew.mcp_shared_calls import _StepPool
from kiro_crew.mcp_tools import artifacts
from kiro_crew.mcp_tools.artifact_body_read import BodyRead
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
