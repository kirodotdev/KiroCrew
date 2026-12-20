"""The deferred-tool step pool, parked table and ask queue with the runtime fabric off and on.

Split from ``test_mcp_shared_deferred_tools``, whose harness and parked step these tests use.
"""

from __future__ import annotations

import threading

import pytest
from test_mcp_shared import _tools_call_with_caller
from test_mcp_shared_deferred_tools import _LoopHarness, _Parked, _tools_call_named

import kiro_crew.mcp_shared as mcp_shared


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_with_the_fabric_off_a_parked_step_is_queued_with_no_rank(monkeypatch, request, fabric):
    """Off, main's submit: every parked step goes to the step pool with no rank, so the
    pool runs them in arrival order. On, each carries its caller's origin rank."""
    from kiro_crew import mcp_shared_calls, mcp_shared_calls_fabric

    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    seen: list = []
    # On, the loop's pool is the fabric's ranked subclass (``mcp_shared_calls_fabric``).
    pool = mcp_shared_calls_fabric.RankedStepPool if fabric else mcp_shared_calls._StepPool
    real = pool.submit

    def submit(self, fn, *args, **kwargs):
        seen.append(kwargs)
        return real(self, fn, *args, **kwargs)

    monkeypatch.setattr(pool, "submit", submit)
    release = threading.Event()
    release.set()
    harness = _LoopHarness(monkeypatch, lambda n, a: _Parked("done", release=release))
    try:
        harness.send(_tools_call_with_caller(1, "wait", "dashboard:a"))
        assert harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
    finally:
        harness.close()
    assert seen and all(("rank" in kwargs) is fabric for kwargs in seen), seen


def test_with_the_fabric_off_the_parked_table_holds_a_lower_patched_bound(monkeypatch):
    """With the runtime fabric off the parked table's bound is main's 64 or a lower one
    patched in: at 2 the third parked call is refused busy and the first two settle."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(mcp_shared, "DEFERRED_PARKED_MAX", 2)
    release = threading.Event()
    parked = [_Parked(f"slept-{i}", release=release) for i in range(3)]
    harness = _LoopHarness(
        monkeypatch,
        lambda n, a: parked[int(n.split("-")[1])] if n.startswith("wait-") else "ok",
    )
    try:
        for i in range(3):
            harness.send(_tools_call_named(i + 1, f"wait-{i}"))
        assert harness.wait_for(lambda: any(r[0] == 3 for r in harness.responses))
        overflow = next(r for r in harness.responses if r[0] == 3)
        assert overflow[1] is None and overflow[2] == {
            "code": -32000,
            "message": "Server busy: parked-call table is full; retry",
        }
        release.set()
        assert harness.wait_for(lambda: {1, 2} <= {r[0] for r in harness.responses})
        assert [r[2] for r in harness.responses if r[0] in (1, 2)] == [None, None]
    finally:
        release.set()
        harness.close()


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "failing_watches", [0, float("inf")], ids=["watching", "watch-route-failing"]
)
def test_ask_queue_budget_is_inside_the_outcome_retention_grace(monkeypatch, failing_watches):
    """Every parked card is polled again before the dashboard drops its answer, at the
    dashboard's bound of live asks, with the watch working and with every watch
    request failing: the real gap on the real loop, and how long an answer waits."""
    from test_mcp_ask_watch import SLICE, measure

    from kiro_crew.dashboard.interaction_coordinator import _AGENT_ASK_RETENTION_LIMIT
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.validation import ASK_WAIT_SLICE_SECS

    r = measure(monkeypatch, _AGENT_ASK_RETENTION_LIMIT, failing_watches=failing_watches)
    # Counted in slices, not timed (``test_mcp_ask_watch.Reading``).
    assert r.gap_slices < DashboardState._AGENT_ASK_STALE_SECS / ASK_WAIT_SLICE_SECS, r
    assert r.answer_polls <= 2 and r.answer_slices <= 1, r
    assert r.ahead <= SLICE * (1 + 1e-9), r
