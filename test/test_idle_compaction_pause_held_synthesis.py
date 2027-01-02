"""``session.idle_compaction``: a synthesis a conductor mode "Pause all" holds is not live work.

The dashboard half of the idle check (``chat_utils_completion.idle_compaction_blocker``)
leaves out an armed synthesis a person's Stop holds, because it starts nothing until the
next turn. A Pause all holds one the same way, until Resume all or the member's own
Continue, so a paused member whose sub-agents finished during the pause is compacted like
its idle siblings. The session activity snapshot reads the same hold
(``test_session_activity_pause_held_synthesis.py``).
"""

from __future__ import annotations

import pytest
from chat_runner_coverage_helpers import _slot, _state
from crew_pause_store import isolate_pause_store

from kiro_crew import crew_pause
from kiro_crew.dashboard.chat_utils_completion import idle_compaction_blocker

KEY = "dashboard:chat-worker-1"


@pytest.fixture
def paused_member(tmp_path, monkeypatch):
    isolate_pause_store(monkeypatch, tmp_path / "work-ledger" / "crew-pause.json")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    state, slot = _state(tmp_path), _slot("chat-worker-1")
    state._slots[slot.key] = slot
    # Every child reported while the member was idle: the synthesis is armed.
    slot._pending_synthesis = True
    crew_pause.pause("chat-conductor", ["chat-worker-1"], [])
    assert crew_pause.holds_slot(slot)
    return state, slot


def test_a_paused_members_held_synthesis_does_not_refuse_an_idle_compaction(paused_member):
    state, _ = paused_member
    assert idle_compaction_blocker(state, KEY) is None


def test_after_resume_all_the_still_armed_synthesis_refuses_again(paused_member):
    state, slot = paused_member
    crew_pause.resume("chat-conductor")
    assert not crew_pause.holds_slot(slot)

    assert idle_compaction_blocker(state, KEY) == "slot_activity"
