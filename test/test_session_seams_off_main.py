"""With the Runtime Fabric off, the dead-turn bell (``chat_turn/turn_reply_seams``, run in
``chat_runner``'s namespace) and a tab's focus run as on main.

Off, the bell rings without asking the worker recovery whether it carries the turn on
(that asks the work ledger), and a focus event does not reach the quiet-workers module.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import chat_runner, slot_retention


def _no_recovery(monkeypatch) -> None:
    from kiro_crew.dashboard import worker_recovery

    def _asked(*a, **k):
        raise AssertionError("asked the worker recovery")

    monkeypatch.setattr(worker_recovery, "takes_dead_turn", _asked)


def test_off_the_dead_turn_bell_asks_no_worker_recovery(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _no_recovery(monkeypatch)
    rung: list[str] = []
    monkeypatch.setattr(chat_runner, "_ring_turn_died", lambda turn, note: rung.append(note))
    chat_runner._notify_turn_died(SimpleNamespace(session_key="dashboard:w"), "chat_error")
    assert rung == ["chat_error"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_bound_workers_dead_turn_is_the_recoverys(monkeypatch):
    from kiro_crew.dashboard import worker_recovery

    monkeypatch.setattr(worker_recovery, "takes_dead_turn", lambda turn, note: True)
    rung: list[str] = []
    monkeypatch.setattr(chat_runner, "_ring_turn_died", lambda turn, note: rung.append(note))
    chat_runner._notify_turn_died(SimpleNamespace(session_key="dashboard:w"), "chat_error")
    assert rung == []


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("resumes", [True, False])
def test_a_dead_turn_goes_on_only_while_automatic_resume_is_on(monkeypatch, resumes):
    """Off, a person has to carry on, so the notice that says so is written."""
    from kiro_crew.dashboard import worker_recovery

    monkeypatch.setattr(worker_recovery, "takes_dead_turn", lambda turn, note: True)
    monkeypatch.setattr(worker_recovery, "auto_resume_on", lambda: resumes)
    turn = SimpleNamespace(session_key="dashboard:w")
    chat_runner._notify_turn_died(turn, "chat_error")
    assert turn.goes_on_later is resumes


def test_off_a_signed_out_start_files_no_setup_report(monkeypatch):
    """Off, the sign-in arm reports nothing on a worker's item, as on main."""
    import asyncio

    from test_worker_recovery_switch import cold_start_turn, stub_sign_in_arm_helpers

    from kiro_crew.acp.transport_errors import AcpAuthRequired
    from kiro_crew.dashboard import setup_failure_report

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    stub_sign_in_arm_helpers(monkeypatch)

    def _reported(*a, **k):
        raise AssertionError("reached the setup-failure report")

    monkeypatch.setattr(setup_failure_report, "note_turn_failure", _reported)
    turn = cold_start_turn(SimpleNamespace())
    asyncio.run(chat_runner._on_auth_required(turn, AcpAuthRequired("Not signed in.")))
    assert turn.died_notice == "chat_stopped_signed_out"


def test_off_a_focus_event_reaches_no_quiet_workers(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    quiet = sys.modules.get("kiro_crew.dashboard.quiet_workers")
    if quiet is not None:

        def _opened(*a, **k):
            raise AssertionError("reached quiet_workers")

        monkeypatch.setattr(quiet, "note_person_opened", _opened)
    else:
        monkeypatch.setitem(sys.modules, "kiro_crew.dashboard.quiet_workers", None)
    state = SimpleNamespace(_foreground_slots={}, last_focused_slot=None)
    slot_retention.note_foreground(state, 1, "chat-1")
    assert state._foreground_slots == {1: "chat-1"}
    assert state.last_focused_slot == "chat-1"
