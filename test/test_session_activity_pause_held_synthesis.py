"""A fan-out synthesis held by a conductor mode "Pause all" is not current execution.

``session_activity`` already leaves out an armed synthesis while a person's Stop holds
the tab, because it starts nothing until the next turn. A Pause all holds an armed
synthesis the same way (``queue_cycle._run_pending_synthesis``: "A Pause all ...
holds it too, armed"), so the session must not read as executing for the whole pause.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from chat_runner_coverage_helpers import _slot, _state
from crew_pause_store import isolate_pause_store

from kiro_crew import crew_pause
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.handlers.crew_worker_status import _status
from kiro_crew.dashboard.session_activity import (
    session_activity,
    session_execution_active,
    session_work_pending,
)


@pytest.fixture
def paused_member(tmp_path, monkeypatch):
    isolate_pause_store(monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
    state, slot = _state(tmp_path), _slot("chat-worker-1")
    state._slots[slot.key] = slot
    state.subagents = None
    # Every child reported while the member was idle: the synthesis is armed.
    slot._pending_synthesis = True
    slot._synthesis_completion_turns = 2
    crew_pause.pause("chat-conductor", ["chat-worker-1"], [])
    assert crew_pause.holds_slot(slot)
    return state, slot


@pytest.mark.asyncio
async def test_a_paused_members_armed_synthesis_starts_nothing_and_reads_as_idle(paused_member):
    state, slot = paused_member

    with patch.object(chat_runner, "_launch_synthesis") as launch:
        await chat_runner._finish_queue_cycle(state, slot)
    # The pause holds it: nothing is launched, and it stays armed for the resume.
    launch.assert_not_called()
    assert slot._pending_synthesis is True

    activity = session_activity(state, slot)
    assert "synthesis" not in activity
    assert session_execution_active(activity) is False
    assert session_work_pending(activity) is False
    # The Crew side panel's worker status reads the same snapshot.
    assert _status({}, activity) == "idle"


def test_after_resume_all_the_still_armed_synthesis_reads_again(paused_member):
    state, slot = paused_member
    crew_pause.resume("chat-conductor")
    assert not crew_pause.holds_slot(slot)

    assert "synthesis" in session_activity(state, slot)
