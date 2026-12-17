"""The deferred-tool step pool and parked table with the runtime fabric off and on.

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
