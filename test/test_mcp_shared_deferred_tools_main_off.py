"""Main's own tests for ``test_mcp_shared_deferred_tools.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Any

from test_mcp_shared import _initialize
from test_mcp_shared import _LoopHarness as _PlainLoopHarness
from test_mcp_shared import _tools_call, _tools_call_with_caller

import kiro_crew.mcp_shared as mcp_shared
from kiro_crew.mcp_caller import (
    INFLIGHT_CAPABILITY_KEY,
    build_tenant_meta,
    current_caller,
    current_tenant_nonce,
)
from kiro_crew.mcp_shared import DeferredTool


class _Parked(DeferredTool):
    """A deferred call that settles when ``release`` is set, stepping on each tick."""

    def __init__(
        self, text: str, *, release: threading.Event, hold_step: threading.Event | None = None
    ):
        self.text = text
        self.release = release
        self.hold_step = hold_step
        self.steps = 0
        self.cancelled = False
        self.settled: list[str] = []

    def on_settled(self, text: str) -> None:
        self.settled.append(text)

    def due_at(self) -> float:
        return 0.0  # always due

    def step(self) -> str | None:
        self.steps += 1
        if self.hold_step is not None:
            self.hold_step.wait(timeout=5.0)
        return self.text if self.release.is_set() else None

    def cancel(self) -> None:
        self.cancelled = True


class _IdentityParked(_Parked):
    """Record the identity cleanup receives, including a hook that raises."""

    def __init__(self, *args, cancel_raises: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.cancel_identity: list = []
        self.cancel_raises = cancel_raises

    def cancel(self) -> None:
        self.cancel_identity.append((current_caller(), current_tenant_nonce()))
        super().cancel()
        if self.cancel_raises:
            raise RuntimeError("cleanup failed")


def _identity_call(req_id: Any, tool_name: str, session_key: str, nonce: str) -> dict:
    msg = _tools_call_with_caller(req_id, tool_name, session_key)
    msg["params"]["_meta"].update(build_tenant_meta(nonce))
    return msg


def _tools_call_named(req_id: Any, tool_name: str) -> dict:
    return _tools_call(req_id, tool_name)


def contextlib_suppress():
    """The harness's close writes to a loop that may already be gone."""
    return contextlib.suppress(Exception)


def _ping(req_id: Any) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "method": "ping"}


def _cancel(req_id: Any) -> dict:
    return {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": req_id}}


def _audits(harness: _LoopHarness, req_id: Any, outcome: str) -> list:
    return [
        c
        for c in harness.sel_mock.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == outcome and c.kwargs.get("request_id") == str(req_id)
    ]


def _text(harness: _LoopHarness, req_id: Any) -> str:
    return next(r for r in harness.responses if r[0] == req_id)[1]["content"][0]["text"]


class _LoopHarness(_PlainLoopHarness):
    """The shared harness, started the way ``kirocrew-core`` starts its loop:
    with the in-flight report opted in, so these tests exercise that path."""

    def __init__(self, monkeypatch, call_tool_fn, loop_kwargs=None, list_tools_fn=None):
        super().__init__(
            monkeypatch,
            call_tool_fn,
            {"reports_inflight": True, **(loop_kwargs or {})},
            list_tools_fn,
        )


def _initialize_asking_for_inflight(req_id: Any) -> dict:
    msg = _initialize(req_id)
    msg["params"] = {"capabilities": {"experimental": {INFLIGHT_CAPABILITY_KEY: {}}}}
    return msg


class _Abandoning(_Parked):
    """Parked and never stepped; its ``abandon`` answers, returns None, or raises."""

    def __init__(
        self, abandon_text: str | None, *, raises: bool = False, due: float = float("inf")
    ):
        super().__init__("never", release=threading.Event())
        self.abandon_text = abandon_text
        self.raises = raises
        self.due = due
        self.abandon_identity: list = []
        self.settled: list[str] = []

    def due_at(self) -> float:
        return self.due

    def abandon(self) -> str | None:
        self.abandon_identity.append((current_caller(), current_tenant_nonce()))
        if self.raises:
            raise RuntimeError("abandon failed")
        return self.abandon_text

    def on_settled(self, text: str) -> None:
        self.settled.append(text)


def test_ask_queue_budget_is_inside_the_outcome_retention_grace():
    """Every parked card is polled again before the dashboard drops its answer:
    a full step pool serializes the cards, one server-fixed slice each."""
    import math

    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.validation import ASK_WAIT_SLICE_SECS

    queue_budget = (
        math.ceil(mcp_shared.DEFERRED_PARKED_MAX / mcp_shared.DEFERRED_STEP_WORKERS)
        * ASK_WAIT_SLICE_SECS
    )
    assert queue_budget < DashboardState._AGENT_ASK_STALE_SECS
