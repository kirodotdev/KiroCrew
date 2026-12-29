"""A wake turn that runs keeps its chat where the session list put it.

The session list orders a chat by its row's ``last_turn_ts``
(``slotActivityTs`` in ``website/src/pages/chat/sessionOrder.ts``). At rest that is
the newest durable row; while a turn runs it is the prompt that started the turn,
so the row holds still while tool calls stream. An auto-nudge cycle opens its turn
with a ``nudge`` row and a finished sub-agent wakes its parent with a ``subagent``
row (``chat_turn/queue_drain.py``). Those rows start the turn as a user or
``inject`` prompt does, so the running row is ranked by them, never by an older
prompt that would send the chat down the list until the turn ends.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.state import DashboardState
from kiro_crew.session_map import SessionMap

_PROMPT = "2026-12-09T08:00:00+00:00"
_REPLY = "2026-12-09T08:01:00+00:00"
_WAKE = "2026-12-09T11:00:00+00:00"
_TOOL = "2026-12-09T11:00:05+00:00"


@pytest.fixture(name="state")
def _state(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    sessions = MagicMock(count=0)
    sessions._session_map = SessionMap()
    state = DashboardState(
        sessions=sessions, crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    monkeypatch.setattr(state, "is_yolo_active", lambda: False)
    return state


def _rows_by_key(state: DashboardState) -> dict[str, dict]:
    return {row["key"]: row for row in state.serialize_slots()}


def _settled_chat(state: DashboardState, key: str) -> Any:
    slot = state.get_or_create_slot(key)
    slot.messages.append({"role": "user", "content": "watch the PR", "ts": _PROMPT})
    slot.messages.append({"role": "assistant", "content": "Watching it.", "ts": _REPLY})
    return slot


def _start_wake(slot: Any, role: str) -> None:
    slot.messages.append({"role": role, "content": "[wake] the PR changed", "ts": _WAKE})
    slot.messages.append({"role": "tool_call", "content": "gh pr view", "ts": _TOOL})
    slot.task = SimpleNamespace(done=lambda: False)


@pytest.mark.parametrize("role", ["nudge", "subagent", "inject", "user"])
def test_a_running_wake_turn_is_ranked_by_its_own_prompt(state: DashboardState, role: str) -> None:
    slot = _settled_chat(state, f"chat-{role}")
    at_rest = _rows_by_key(state)[slot.key]["last_turn_ts"]
    assert at_rest == _REPLY
    _start_wake(slot, role)
    running = _rows_by_key(state)[slot.key]
    assert running["running"] is True
    # Ranked by the prompt that started this turn, and never older than at rest.
    assert running["last_turn_ts"] == _WAKE
    assert running["last_turn_ts"] >= at_rest


@pytest.mark.parametrize("n", [5, 20, 100])
def test_no_chat_sinks_below_its_resting_rank_when_its_wake_runs(
    state: DashboardState, n: int
) -> None:
    slots = [_settled_chat(state, f"chat-{i}") for i in range(n)]
    at_rest = {key: row["last_turn_ts"] for key, row in _rows_by_key(state).items()}
    for i, slot in enumerate(slots):
        _start_wake(slot, "nudge" if i % 2 else "subagent")
    rows = _rows_by_key(state)
    # Count the running rows whose ordering key went BACK in time.
    sunk = sum(1 for key, row in rows.items() if row["last_turn_ts"] < at_rest[key])
    assert (len(rows), sunk) == (n, 0)


def test_the_row_and_the_turn_marker_name_the_same_opening_roles() -> None:
    """The row's ``_PROMPT_ROLES`` is the turn marker's ``_LOCAL_TURN_PROMPT_ROLES``
    in value. Binding one to the other closes an import cycle (the marker imports
    ``dashboard.state``), so this pin keeps the two from drifting apart."""
    from kiro_crew.dashboard.slot_persistence.turn_marker import _LOCAL_TURN_PROMPT_ROLES
    from kiro_crew.dashboard.state_parts.slot_transcript import _PROMPT_ROLES

    assert _PROMPT_ROLES == _LOCAL_TURN_PROMPT_ROLES
