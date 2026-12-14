"""session_stop on a target its automatic compaction holds: the Bot is told the truth.

``stop_slot_turn`` declines a cooperative stop while the session's own compaction
holds it (``{"info": "compacting", "compacting": True}``) and the target's turn goes
on. The tool folded that answer into the "never running" reply,
"compacting — nothing to stop.", so a Bot that stopped a worker mid-compaction read
it as idle. Each case runs the real ``stop_slot_turn`` for the body the route sends,
then one tools/call frame through ``mcp_dashboard.TABLE``.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from mcp_dashboard_folders_helpers import _call
from session_control_helpers import _busy, _slot

from kiro_crew.mcp_tools.table import Caller

VERIFIED = Caller.strict("dashboard:chat-verified")


def _route_body(state: Any, slot: Any, **kwargs: Any) -> dict[str, Any]:
    """The body ``POST /api/session-control/stop`` sends (``stop_target``'s shape)."""
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    result = asyncio.run(stop_slot_turn(state, slot, source="session_control", **kwargs))
    return {"ok": True, "target": "peer", **result}


def _tool_reply(body: dict[str, Any]) -> str:
    out, _ = _call(
        "session_stop",
        {"target": "peer"},
        {"POST /api/session-control/stop": body},
        VERIFIED,
    )
    return out


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: MagicMock())
    return _make_state(tmp_path)


def _compacting(state: Any) -> None:
    state.sessions.is_compacting = MagicMock(return_value=True)
    state.sessions.compaction_waits_for_turn = MagicMock(return_value=False)
    state.sessions.stop_turn = AsyncMock(return_value="compacting")


def test_a_stop_a_compaction_declined_does_not_read_nothing_to_stop(state) -> None:
    slot = _busy(_slot(state, "chat-peer"))
    _compacting(state)

    body = _route_body(state, slot)
    assert body.get("compacting") is True
    # The decline stopped nothing: the turn is still running.
    assert slot.running and slot._stop_state == "idle"

    out = _tool_reply(body)
    assert "nothing to stop" not in out, out
    assert "is compacting its context, so nothing was stopped" in out, out


def test_the_compaction_race_after_the_probe_reads_the_same(state) -> None:
    """The compaction commits between the probe and ``stop_turn``: same answer."""
    slot = _busy(_slot(state, "chat-peer"))
    state.sessions.stop_turn = AsyncMock(return_value="compacting")

    body = _route_body(state, slot)
    assert body.get("compacting") is True and slot._stop_state == "idle"

    out = _tool_reply(body)
    assert "nothing to stop" not in out, out
    assert "is compacting its context, so nothing was stopped" in out, out


def test_a_target_that_was_never_running_still_says_nothing_to_stop(state) -> None:
    slot = _slot(state, "chat-peer")
    out = _tool_reply(_route_body(state, slot))
    assert "not running" in out and "nothing to stop" in out, out


def test_a_stop_still_in_flight_still_says_the_earlier_stop_stands(state) -> None:
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    slot = _busy(_slot(state, "chat-peer"))
    state.sessions.stop_turn = AsyncMock(return_value="cancelled")
    asyncio.run(stop_slot_turn(state, slot))
    out = _tool_reply(_route_body(state, slot, escalate=False))
    assert "the earlier stop still stands" in out and "nothing to stop" not in out, out
