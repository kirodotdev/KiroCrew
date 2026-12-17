"""The per-test floor puts the fabric's run-time counters and flags back as import left
them. Each is rebound or written by product code, so a count or flag one test leaves
would answer for the next test on the same worker."""

from __future__ import annotations

import pytest

from kiro_crew import agent_scratch_trees_fabric as trees_fabric
from kiro_crew import runtime_spare
from kiro_crew.mcp_gateway import http_front

#: Both tests run on one worker, the first before the second.
pytestmark = pytest.mark.xdist_group("floor_resets_fabric_scalars")


def test_a_test_leaves_the_fabric_counters_and_flags_behind():
    # Written the way product code writes them, with no monkeypatch: this is the leak.
    trees_fabric._ROWS_AT_LAST_PRUNE = 5000
    trees_fabric._LIVE_AT_LAST_SWEEP = 5000
    runtime_spare._state["closing"] = True
    http_front._STATE.update(calls=3, regrant_done=True, held={"k": set()})


def test_the_next_test_sees_them_as_import_left_them():
    assert trees_fabric._ROWS_AT_LAST_PRUNE == 0
    assert trees_fabric._LIVE_AT_LAST_SWEEP == 0
    assert runtime_spare._state == {"closing": False}
    assert http_front._STATE == {"port": 0, "runner": None, "serve": None, "calls": 0}
