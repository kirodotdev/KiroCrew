"""Help for tests that stand in for the Bot's wake turn. Plain module, never collected."""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard import mate_limited_reports as limited
from kiro_crew.dashboard import mate_pending_writer as writer


def wakes_reach_the_model(monkeypatch: Any) -> None:
    """Each started wake turn has sent its prompt at once, as ``before_send`` leaves it.

    A test that replaces ``dispatch_hidden_turn`` runs no turn, so without this the reports
    stay on the record as those of a turn still being prepared.
    """
    note_wake = limited.note_wake

    def sent(state: Any, slot: Any, *args: Any) -> None:
        note_wake(state, slot, *args)
        del limited._unsent(state)[slot]
        writer.changed(state)

    monkeypatch.setattr(limited, "note_wake", sent)
