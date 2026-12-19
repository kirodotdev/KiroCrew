"""Main's own tests for ``test_mcp_shared_listing.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import io
import json
import os
import sys
import threading
from typing import Any

import pytest
from mcp_shared_helpers import _framing_undetected, _tools_call  # noqa: F401 -- autouse fixture

import kiro_crew.mcp_shared as mcp_shared
from kiro_crew import mcp_shared_listing as listing


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
}
_INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
_TOOLS = [{"name": "alpha"}, {"name": "beta"}]


class _Client:
    """A pipe-backed stdin, and every answer written to it, in order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        read_fd, self._write_fd = os.pipe()
        self._stdin = io.TextIOWrapper(io.open(read_fd, "rb"))
        self.answers: list[tuple[Any, Any, Any]] = []
        monkeypatch.setattr(sys, "stdin", self._stdin)
        monkeypatch.setattr(mcp_shared, "respond", self._record)
        monkeypatch.setattr(mcp_shared, "snapshot_stdout_fd", lambda: None)
        monkeypatch.setattr(mcp_shared, "_EARLY", listing._EarlyState())
        monkeypatch.setattr(
            mcp_shared,
            "_resolve_tool_policy",
            lambda *a, **k: mcp_shared.ToolPolicy(frozenset(), ""),
        )
        monkeypatch.setattr(mcp_shared, "serves_managed_tools", lambda _fn: True)

    def _record(self, req_id: Any, result: Any, error: Any = None) -> bool:
        self.answers.append((req_id, result, error))
        return True

    def send(self, *frames: dict[str, Any]) -> None:
        for frame in frames:
            os.write(self._write_fd, (json.dumps(frame) + "\n").encode("utf-8"))

    def hang_up(self) -> None:
        if self._write_fd >= 0:
            os.close(self._write_fd)
            self._write_fd = -1

    def close(self) -> None:
        self.hang_up()
        self._stdin.close()

    def answered(self, req_id: Any) -> list[Any]:
        return [result for rid, result, _error in self.answers if rid == req_id]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    made = _Client(monkeypatch)
    yield made
    made.close()


def _server(**overrides: Any) -> listing.StdioServer:
    values: dict[str, Any] = {
        "name": "kirocrew-test",
        "version": "1.2.3",
        "list_tools": lambda: _TOOLS,
    }
    values.update(overrides)
    return listing.StdioServer(**values)


# ── the two builders ────────────────────────────────────────────────────────


def test_a_server_passes_the_loop_only_the_options_it_sets() -> None:
    assert _server().loop_options() == {}
    declared = _server(advertise_caller_identity=True, reports_inflight=True, instructions="i")
    assert declared.loop_options() == {
        "advertise_caller_identity": True,
        "reports_inflight": True,
        "instructions": "i",
    }
    # The loop takes no ``before_first_request``: the server's own ``run`` owns that step.
    assert "before_first_request" not in _server(before_first_request=lambda: None).loop_options()


# ── the early answers ───────────────────────────────────────────────────────


def test_a_silent_client_does_not_hold_the_handlers_back(
    client: _Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wait for the client's next frame is bounded, and a wait that ends with no
    frame ends the early answers. The read is scripted, so no time passes here."""
    waits: list[float | None] = []
    script = iter([_INITIALIZE, mcp_shared.NO_FRAME])

    def _next(_stdin: Any, _pump: Any, timeout: float | None, _wake: Any = None) -> Any:
        waits.append(timeout)
        return next(script)

    monkeypatch.setattr(mcp_shared, "_frame_within", _next)
    listing.serve_before_handlers(_server())
    assert [rid for rid, _result, _error in client.answers] == [1]
    assert waits == [listing.EARLY_FRAME_WAIT_SECS] * 2
    frames = listing.take_early_frames()
    assert frames is not None and list(frames.pending) == []


# ── the loop that follows ───────────────────────────────────────────────────


def _run_loop(client: _Client, call_tool: Any, **options: Any) -> threading.Thread:
    thread = threading.Thread(
        target=mcp_shared.run_mcp_stdio_loop,
        args=("kirocrew-test", "1.2.3", lambda: _TOOLS, call_tool),
        kwargs=options,
        daemon=True,
    )
    thread.start()
    return thread
