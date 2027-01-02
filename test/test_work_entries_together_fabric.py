"""A group of work-board entries is one append: it lands whole and in order, or not at all.

``on_work_recorded_together`` keeps the contract of ``on_work_recorded`` for a list:
``True`` once the writer has appended it, ``False`` for good otherwise, and the group
follows its board to the unit that carries it now. Real writer, real log.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import pytest
from crew_log_drain import assert_drained
from test_crew_log_carry_late_board_writes import (  # noqa: F401 - fixtures by name
    BOARD,
    _board,
    _create_then_reset,
    _isolated_home,
    _probe,
    carrying,
    older,
)

from kiro_crew import session_ledger
from kiro_crew.crew_log import emit, emit_runtime, work_entries_fabric
from kiro_crew.crew_log.work_entries_fabric import on_work_recorded_together
from kiro_crew.crew_log.writer import JobKind
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures("carrying", "runtime_fabric_on")


def _entries(*item_ids: str) -> list[dict[str, Any]]:
    base = {"slot": BOARD, "actor": "conductor", "by": BOARD, "action": "create"}
    return [{**base, "item_id": item_id, "title": f"item {item_id}"} for item_id in item_ids]


def _open() -> None:
    _probe("closed", "c-a", f"dashboard:{BOARD}")
    emit.on_session_opened("c-a", agent="kirocrew", slot=BOARD)
    assert_drained()


def _recorded() -> int:
    """How many entries the board's own fold has read from the log."""
    assert_drained()
    return _board()["conductor"]["entries"]


def test_a_group_lands_in_order_and_the_fold_is_told_of_each_entry(monkeypatch):
    """And only once the board's newest unit is published: the fold reads that order."""
    _open()
    told: list[Any] = []
    publish = session_ledger.note_work_unit_recorded
    monkeypatch.setattr(
        session_ledger,
        "note_work_unit_recorded",
        lambda by, unit: told.append((by, unit)) or publish(by, unit),
    )
    monkeypatch.setattr(
        emit,
        "_note_eager",
        lambda entry, kind, unit, data: told.append((entry.seq, kind, data["item_id"])),
    )
    assert on_work_recorded_together(
        "c-a", _entries("it-1", "it-2", "it-3"), timeout=default_timeout()
    )
    published, *entries = told
    assert published == (BOARD, "c-a")
    first = entries[0][0]
    assert entries == [(first + n, "work/recorded", f"it-{n + 1}") for n in range(3)]
    assert _recorded() == 3


def test_one_entry_the_log_refuses_leaves_none_of_the_group():
    _open()
    entries = _entries("it-1", "it-2", "it-3")
    entries[1]["round"] = "two"
    assert on_work_recorded_together("c-a", entries, timeout=default_timeout()) is False
    assert on_work_recorded_together("c-a", _entries("it-4"), timeout=default_timeout())
    assert _recorded() == 1


def test_a_group_for_the_older_unit_is_read_once_after_the_carry(older):  # noqa: F811
    """A reset gave the board a newer unit after the route chose this one."""
    _create_then_reset(older)
    assert on_work_recorded_together("c-a", _entries("it-2", "it-3"), timeout=default_timeout())
    assert _recorded() == 3
    assert _board()["omitted"] == 0
    assert session_ledger.work_crew_log_units(BOARD)[-1] == "c-b"


def test_a_group_its_waiter_gave_up_on_never_lands(older):  # noqa: F811
    _create_then_reset(older)
    held: list[tuple[str, Any]] = []
    real = emit_runtime._hand_over

    def _hold_follow_ons(unit: str, job: Any) -> None:
        if job.kind is JobKind.FOLLOW_ON:
            held.append((unit, job))
        else:
            real(unit, job)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(emit, "_hand_over", _hold_follow_ons)
        # The handed-on job is held, so nothing can wake this waiter: a 0 s wait gives up.
        answered = on_work_recorded_together("c-a", _entries("it-2", "it-3"), timeout=0.0)
    assert (answered, [unit for unit, _job in held]) == (False, ["c-b"])
    for unit, job in held:
        real(unit, job)
    assert _recorded() == 1


def test_a_group_the_writer_turns_away_is_answered_at_once(monkeypatch):
    """A rejection while a tail repair is owed calls no drop hook: the job's end answers."""
    _open()
    real = emit_runtime._hand_over

    def _turn_away(unit: str, job: Any) -> None:
        if unit == "c-a" and job.kind is JobKind.APPEND:
            job.after()
        else:
            real(unit, job)

    blocked: list[bool] = []

    class _Landed(threading.Event):
        """Answers as it stands, and says whether the waiter would have blocked on it."""

        def wait(self, timeout: float | None = None) -> bool:
            blocked.append(not self.is_set())
            return self.is_set()

    events = SimpleNamespace(Event=_Landed, Lock=threading.Lock)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(emit, "_hand_over", _turn_away)
        patch.setattr(work_entries_fabric, "threading", events)
        answered = on_work_recorded_together("c-a", _entries("it-1"), timeout=default_timeout())
    assert (answered, blocked) == (False, [False])
    assert _recorded() == 0


def test_a_group_asks_the_switch_every_other_append_asks():
    """``emit.enabled`` is patched on the emitter's own modules: a name bound here is missed."""
    _open()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(emit.CREW_LOG_ENV, "0")
        patch.setattr(emit, "enabled", lambda: True)
        assert on_work_recorded_together("c-a", _entries("it-1"), timeout=default_timeout())
    assert _recorded() == 1


def test_a_group_with_the_log_off_is_not_recorded(monkeypatch):
    monkeypatch.setenv(emit.CREW_LOG_ENV, "0")
    emit.reset_caches()
    assert on_work_recorded_together("c-a", _entries("it-1"), timeout=default_timeout()) is False
