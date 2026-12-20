"""With the Runtime Fabric off, the parked-call table holds main's 64 calls.

Main at MAIN_BASE refuses the 65th parked call with "Server busy: parked-call table is
full; retry": off there is no ask watch, so each parked call holds its own whole-slice
wait, which main sized the table for. On, the fabric's ``DEFERRED_PARKED_MAX`` admits it.
"""

from __future__ import annotations

import threading

import pytest
from test_mcp_shared_deferred_tools import _LoopHarness, _Parked, _text, _tools_call_named

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

MAINS_REFUSAL = {"code": -32000, "message": "Server busy: parked-call table is full; retry"}


def _close(harness) -> None:
    """Close the harness and wait for its loop thread to end: the loop reads the
    module-global ``sys.stdin``, so a loop still running when the next test patches in
    its own pipe reads that test's requests (``mcp_shared_helpers._LoopHarness.close``
    gives it five seconds and does not check)."""
    harness.close()
    harness._thread.join(FALLBACK_TIMEOUT_SECS)
    assert not harness._thread.is_alive(), "the loop thread outlived its test"


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


def test_the_65th_parked_call_is_refused_off_as_main_refuses_it(fabric, monkeypatch):
    release = threading.Event()
    parked = {f"wait-{i}": _Parked(f"slept-{i}", release=release) for i in range(65)}
    harness = _LoopHarness(monkeypatch, lambda n, a: parked.get(n, "ok"))
    try:
        for i in range(65):
            harness.send(_tools_call_named(i + 1, f"wait-{i}"))
        last = parked["wait-64"]
        if fabric:
            assert harness.wait_for(lambda: last.steps >= 1)
        else:
            assert harness.wait_for(lambda: any(r[0] == 65 for r in harness.responses))
            refusal = next(r for r in harness.responses if r[0] == 65)
            assert refusal[1] is None and refusal[2] == MAINS_REFUSAL
            assert last.cancelled and last.steps == 0
        release.set()
        assert harness.wait_for(lambda: set(range(1, 65)) <= {r[0] for r in harness.responses})
        assert _text(harness, 64) == "slept-63"
        if fabric:
            assert harness.wait_for(lambda: any(r[0] == 65 for r in harness.responses))
            assert _text(harness, 65) == "slept-64"
    finally:
        release.set()
        _close(harness)
