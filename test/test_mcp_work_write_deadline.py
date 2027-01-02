"""A kirocrew-work write ends under the shared loop's stuck-step bound.

With the runtime fabric on, the call runs on the step pool (``offload_calls``). A
step still running past ``DEFERRED_STEP_STUCK_SECS`` is answered retry while its write
may still land, and a retry is a new call with a new request id. So every post
``post_once`` makes for one write, the pauses between them included, must end before
that bound. Off, the call runs on the one tool thread and a write gets main's
deadline (``test_runtime_fabric_work_waits_off``).
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew import mcp_work, mcp_work_eval, mcp_work_once
from kiro_crew.mcp_shared_calls import DEFERRED_STEP_STUCK_SECS
from kiro_crew.testing.clock import ManualClock

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def test_a_write_whose_replies_are_all_lost_ends_before_the_stuck_step_bound(monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, mcp_work_once)
    clock.install(monkeypatch, mcp_work_eval)
    start = clock.monotonic()
    waits: list[float] = []

    def lost(_body: dict[str, Any], wait: float) -> dict[str, Any]:
        waits.append(wait)
        clock.advance(wait)  # the post waits out its whole timeout
        return {"error": "timed out", "transport_error": True}

    sent = mcp_work_once.post_once(lost, {"x": 1}, mcp_work._write_deadline())

    assert sent.resp.get("transport_error")
    assert len(waits) >= 2, waits  # the reply was lost once, so it was sent again
    assert clock.monotonic() - start < DEFERRED_STEP_STUCK_SECS, waits
