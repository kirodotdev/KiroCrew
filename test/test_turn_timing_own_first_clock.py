"""``mcp_own_first`` and ``mcp_ready`` are timed on the clock their start was read on.

The required-server wait reads its start from ``platform_compat.awake_now()``, which
a host sleep does not advance; on Windows ``time.monotonic()`` counts the sleep. The
two clocks are scripted apart here: the phases must show the awake gap.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat, turn_timing

#: These lines are the runtime fabric's: its timing points run only with the switch on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

START = 1000.0
AWAKE_GAP_SECS = 3.0
SLEPT_SECS = 4000.0


@pytest.mark.asyncio
async def test_the_own_server_phases_use_the_awake_clock_of_their_start(monkeypatch):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    monkeypatch.setattr(platform_compat, "awake_now", lambda: START + AWAKE_GAP_SECS)
    monotonic = SimpleNamespace(monotonic=lambda: START + AWAKE_GAP_SECS + SLEPT_SECS)
    turn_timing.ensure("chat-clock", "runner")
    rec = turn_timing._current.get()
    monkeypatch.setattr(turn_timing, "time", monotonic)
    readiness = SimpleNamespace(required=("kirocrew-core",), pending_names=())
    turn_timing.own_first_ready(readiness, START)
    assert rec["phases"]["mcp_own_first"] == AWAKE_GAP_SECS * 1000.0
    assert rec["mcp_ready"] == {"kirocrew-core": AWAKE_GAP_SECS * 1000.0}
