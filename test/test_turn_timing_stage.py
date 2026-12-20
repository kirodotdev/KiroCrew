"""Bench timing of the session-start chain outside a turn: the chat create's
``turn_timing stage=slot_create`` line, and the two local parts of
``session_new`` (``session_prep_ms``, ``session_register_ms``).

All of it is written only with ``KIROCREW_TURN_TIMING=1``; with the flag off a
chat create writes no ``kiro_crew.turn_timing`` record at any level.
"""

from __future__ import annotations

import logging

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app_with_agent_routes, _make_state

from kiro_crew import turn_timing, turn_timing_fabric

#: These lines are the runtime fabric's: its timing points run only with the switch on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _records(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "kiro_crew.turn_timing"]


def test_stage_calls_are_no_ops_with_the_flag_off(monkeypatch, caplog):
    monkeypatch.setattr(turn_timing, "ENABLED", False)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.turn_timing")
    rec = turn_timing.stage_open()
    turn_timing.stage_mark(rec, "checks")
    turn_timing.stage_emit(rec, "slot_create", "s")
    assert rec is None
    assert _records(caplog) == []


def test_stage_line_keeps_its_marks_in_the_order_taken(monkeypatch, caplog):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    rec = turn_timing.stage_open()
    for name in ("checks", "minted", "checks", "pushed"):
        turn_timing.stage_mark(rec, name)
    turn_timing.stage_emit(rec, "slot_create", "chat-1")
    (line,) = _records(caplog)
    assert line.startswith("turn_timing stage=slot_create slot=chat-1 total_ms=")
    names = [part.split("=")[0] for part in line.split()[4:]]
    assert names == ["checks_ms", "minted_ms", "pushed_ms"]


def test_the_session_new_parts_are_on_every_turn_line():
    assert turn_timing_fabric.FABRIC_PHASE_FIELDS["session_prep"] == "session_prep_ms"
    assert turn_timing_fabric.FABRIC_PHASE_FIELDS["session_register"] == "session_register_ms"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_a_chat_create_writes_its_line_only_with_the_flag(
    tmp_path, monkeypatch, caplog, enabled
):
    monkeypatch.setattr(turn_timing, "ENABLED", enabled)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.turn_timing")
    state = _make_state(tmp_path)
    async with TestClient(TestServer(_make_app_with_agent_routes(state))) as client:
        response = await client.post("/api/chat/slots", json={"name": "timed-chat"})
        assert response.status == 200, await response.text()
    lines = _records(caplog)
    if not enabled:
        assert lines == []
        return
    (line,) = lines
    assert line.startswith("turn_timing stage=slot_create slot=timed-chat ")
    for name in ("checks_ms", "memory_ready_ms", "minted_ms", "project_ms", "pushed_ms"):
        assert f" {name}=" in line
