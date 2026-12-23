"""At stdin EOF a server that runs calls on the step pool still finishes them.

The loop waits ``_EOF_JOIN_SECS`` for the call on its one tool thread. With
``offload_calls`` that thread only hands the call to the pool, so the wait covers the
calls running there too: one that ends inside it is answered, one that does not is
named in the log.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import pytest
from mcp_shared_helpers import _framing_undetected, _LoopHarness  # noqa: F401
from test_mcp_shared_stdio_loop import _abandoned_lines, _ReadSpy, _tools_call

from kiro_crew import mcp_shared
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def test_pooled_calls_that_finish_inside_the_join_are_answered(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="kiro_crew.mcp_shared")
    monkeypatch.setattr(mcp_shared, "_EOF_JOIN_SECS", FALLBACK_TIMEOUT_SECS)
    spy = _ReadSpy(monkeypatch)
    started = threading.Event()

    def call_tool(name: str, args: dict[str, Any]) -> str:
        started.set()
        wait_until(lambda: spy.saw(lambda v: v is None))  # returns once EOF was read
        return f"done:{name}"

    harness = _LoopHarness(monkeypatch, call_tool, loop_kwargs={"offload_calls": True})
    try:
        harness.send(_tools_call(702, "slow"))
        assert started.wait(FALLBACK_TIMEOUT_SECS)
    finally:
        harness.close()
    harness._thread.join(FALLBACK_TIMEOUT_SECS)
    assert not harness._thread.is_alive(), "the loop did not exit at EOF"
    assert [r[0] for r in harness.responses] == [702]
    assert _abandoned_lines(caplog) == []


def test_a_pooled_call_that_outlives_the_join_is_named(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="kiro_crew.mcp_shared")
    monkeypatch.setattr(mcp_shared, "_EOF_JOIN_SECS", 0)
    started, release = threading.Event(), threading.Event()

    def call_tool(name: str, args: dict[str, Any]) -> str:
        started.set()
        assert release.wait(FALLBACK_TIMEOUT_SECS), "release was never set"
        return name

    harness = _LoopHarness(monkeypatch, call_tool, loop_kwargs={"offload_calls": True})
    try:
        harness.send(_tools_call(701, "slow"))
        assert started.wait(FALLBACK_TIMEOUT_SECS)
    finally:
        harness.close()
        release.set()
    assert harness.responses == []
    [line] = _abandoned_lines(caplog)
    assert line.startswith("stdio EOF: tool call abandoned; tool=slow age_s=")
    assert line.endswith(" join_s=0.0")
