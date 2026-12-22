"""The report a conductor reads after a person's Stop on a bound worker.

A person pressed Stop: the gateway's ``blocked`` report says so first, tells nobody to
send the step again or resume it, never says automatic resume is off, and carries
reason ``needs_human`` so the conductor's patrol leaves it to the person. A death no
person caused, with ``work_ledger.auto_resume`` off, keeps the switch-off report.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from test_worker_recovery import _bound_item, _counting_harness, _patch_ring, _turn
from work_ledger_helpers import CONDUCTOR, WORKER

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.worker_recovery import RECOVERY_PERSON_STOPPED
from kiro_crew.ledger_wake_fabric import is_death_report

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: What a conductor must not be told after a person's Stop.
_RESEND = ("send the step again", "resume to continue", "Resume the chat")


def _assert_left_to_the_person(item) -> None:
    assert item.status == "blocked" and item.reason == "needs_human"
    assert item.summary.startswith(RECOVERY_PERSON_STOPPED)
    assert not any(words in item.summary for words in _RESEND), item.summary
    assert "Automatic resume is off" not in item.summary
    assert is_death_report(item.summary)  # told once: the wake never repeats it


@pytest.mark.parametrize("auto_resume", [True, False], ids=["auto_resume on", "off"])
@pytest.mark.parametrize("path", ["stop_in_wait", "stop_then_death"])
def test_a_persons_stop_is_reported_as_theirs_and_left_to_them(
    monkeypatch, path, auto_resume
) -> None:
    """``stop_in_wait``: the Stop lands while the resume waits (``_resume`` with reason
    ``stopped``, the shape a Stop in the wait takes after a restart). ``stop_then_death``: a turn the
    Stop ended dies (``on_dead_turn`` with reason ``stopped``)."""
    from kiro_crew.edition_locks import runtime_fabric_on

    assert runtime_fabric_on()  # the switch is truly on inside this run
    item_id = _bound_item()
    rec, resumed, filed = _counting_harness(monkeypatch)
    _patch_ring(monkeypatch, rung := [])
    monkeypatch.setattr(wr, "auto_resume_on", lambda: auto_resume)
    restart_error = (
        "This turn was interrupted when the app restarted. Review the partial output "
        "above, then resume to continue."
    )
    if path == "stop_in_wait":
        asyncio.run(rec._resume("w", "stopped", restart_error))
    else:
        turn = _turn(WORKER, state=rec.state, slot=rec.state._slots["w"])
        asyncio.run(rec.on_dead_turn(turn, "stopped", restart_error, "chat_stopped_error"))
    item = wl.read_work_item(CONDUCTOR, item_id)
    _assert_left_to_the_person(item)
    assert resumed == [] and len(filed) == 1 and len(rung) == 1
    # A restart after the Stop: the reasoned item is not resumed and not told again.
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    assert resumed == [] and len(filed) == 1
    assert wl.read_work_item(CONDUCTOR, item_id).summary == item.summary


def test_the_persons_stop_is_reported_even_when_its_conductor_is_gone(monkeypatch) -> None:
    """The gone-conductor text says to dispatch it again: wrong after a person's Stop."""
    item_id = _bound_item()
    rec, resumed, _filed = _counting_harness(monkeypatch)
    _patch_ring(monkeypatch, [])
    del rec.state._slots["c"]
    asyncio.run(rec._resume("w", "stopped", ""))
    _assert_left_to_the_person(wl.read_work_item(CONDUCTOR, item_id))
    assert resumed == []


def test_a_death_no_person_caused_keeps_the_switch_off_report(monkeypatch) -> None:
    """Off, a death nobody stopped: main's text, no reason (the conductor's to re-send)."""
    item_id = _bound_item()
    rec, _resumed, filed = _counting_harness(monkeypatch)
    _patch_ring(monkeypatch, [])
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    turn = _turn(WORKER, state=rec.state, slot=rec.state._slots["w"])
    asyncio.run(rec.on_dead_turn(turn, "error", "boom", "chat_stopped_error"))
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.summary.startswith(wr.STOPPED_PREFIX) and item.reason is None
    assert len(filed) == 1


def test_switch_off_a_stopped_workers_death_never_reaches_the_recovery(monkeypatch) -> None:
    """Runtime fabric off: ``takes_dead_turn`` hands nothing over, as on main, so no
    report of this kind is ever filed."""
    from kiro_crew import edition_locks

    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda: False)
    monkeypatch.setattr(wr, "is_bound", lambda _k: True)
    called: list[str] = []
    monkeypatch.setattr(wr, "recovery", lambda _s: called.append("recovery"))
    turn = SimpleNamespace(
        session_key=WORKER,
        state=SimpleNamespace(),
        slot=SimpleNamespace(key="w"),
        client=object(),
        worker_bound=True,
        _session_stop_gen_at_entry=0,
    )
    for note in ("chat_stopped_error", "chat_stopped_signed_out"):
        assert wr.takes_dead_turn(turn, note) is False
    assert called == []


def test_the_setup_failure_writer_refuses_a_bad_reason_and_leaves_the_item(monkeypatch) -> None:
    """Only a ``BLOCKED_REASONS`` value is written; anything else is refused before the
    item is read, so the item keeps its last report."""
    from kiro_crew.work_ledger_records import CODE_INVALID_VALUE

    item_id = _bound_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="working")
    before = wl.read_work_item(CONDUCTOR, item_id).to_dict()
    with pytest.raises(wl.WorkLedgerError) as raised:
        wl.apply_setup_failure_report(CONDUCTOR, item_id, summary="x", reason="bogus")
    assert raised.value.code == CODE_INVALID_VALUE
    assert wl.read_work_item(CONDUCTOR, item_id).to_dict() == before
