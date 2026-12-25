"""The per-test floor puts the fabric's run-time counts, the HTTP front's state and the
per-chat records back as import left them. Product code writes each, so a value one
test leaves would answer for the next test on the same worker."""

from __future__ import annotations

import pytest

from kiro_crew import agent_scratch_trees_fabric as trees_fabric
from kiro_crew import cpu_lane, start_pause
from kiro_crew.mcp_gateway import http_front, per_chat_record

#: Both tests run on one worker, the first before the second.
pytestmark = pytest.mark.xdist_group("floor_resets_fabric_scalars")


def test_a_test_leaves_the_fabric_counts_and_state_behind(runtime_fabric_on):
    # Written the way product code writes them, with no monkeypatch: this is the leak.
    trees_fabric._ROWS_AT_LAST_PRUNE = 5000
    trees_fabric._LIVE_AT_LAST_SWEEP = 5000
    cpu_lane.THREAD_GATE.person_started()
    start_pause.note_paging()
    assert start_pause.paused()
    http_front._STATE.update(calls=3, regrant_done=True, held={"k": set()})
    per_chat_record._HELD[("/left/by/a/test", "rk")] = {"init": {}}
    per_chat_record._SIZES[("/left/by/a/test", "rk")] = 2


def test_the_next_test_sees_them_as_import_left_them(runtime_fabric_on):
    assert trees_fabric._ROWS_AT_LAST_PRUNE == 0
    assert trees_fabric._LIVE_AT_LAST_SWEEP == 0
    assert cpu_lane.THREAD_GATE.people == 0
    assert not start_pause.paused()
    assert http_front._STATE == {"port": 0, "runner": None, "serve": None, "calls": 0}
    assert per_chat_record._HELD == {}
    assert per_chat_record._SIZES == {}
