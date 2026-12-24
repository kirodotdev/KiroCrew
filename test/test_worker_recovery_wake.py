"""The gateway's report of a worker death wakes the conductor each time (check R3).

A ``blocked`` that follows a ``blocked`` is normally no news (``ledger_wake.repeats_wait``
and ``repeats_status``). The gateway's report of one death (the switch-off report and
the give-up, ``ledger_wake_fabric.is_death_report``) is filed once per death, so each one
wakes, even when the worker's own last report was ``blocked``. Read on the real probe
(``WorkLedgerProbe._item_observations``), through the probe tests' own helpers.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from test_probe_work_ledger import (
    CONDUCTOR,
    _create,
    _open_ledger,
    _report,
    _store_clock,
    _waking,
)
from test_worker_recovery import _patch_ring, _Slot

from kiro_crew import work_ledger
from kiro_crew.dashboard import worker_recovery as wr

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

OFF = f"{wr.STOPPED_PREFIX} Cause: {wr.WHY['restart']}."
GIVE_UP = (
    f"Cause: {wr.WHY['error']}. {wr.GAVE_UP_PREFIX} 6 tries; sending the step again "
    "resumes it. Last error: boom"
)


_isolated_home = work_ledger_helpers._isolated_home  # the floor's monkeypatch (D11)


def _gateway_report(item: str, summary: str) -> None:
    """The writer both death reports go through (``_give_up``)."""
    assert work_ledger.apply_setup_failure_report(CONDUCTOR, item, summary=summary) is not None


@pytest.mark.parametrize("death", [OFF, GIVE_UP], ids=["off report", "give-up"])
def test_a_death_report_after_the_workers_own_blocked_wakes(death) -> None:
    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="waiting on the build")
    assert len(_waking(item)) == 1
    _gateway_report(item, death)
    assert len(_waking(item)) == 1, "a death after the worker's own blocked is news"


def test_a_second_death_after_the_conductors_decide_wakes_again(monkeypatch) -> None:
    clock = _store_clock(monkeypatch)
    _open_ledger()
    item = _create()
    _gateway_report(item, OFF)
    assert len(_waking(item)) == 1
    clock.advance(30)
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item, decision="resend")
    clock.advance(60)
    _gateway_report(item, OFF)
    assert len(_waking(item)) == 1, "the second death is news"


def test_two_byte_identical_death_reports_back_to_back_wake_twice(monkeypatch) -> None:
    """The event id hashes the report's second-grain stamp with its text: two deaths a
    turn apart get two ids. Two writes in the SAME second are one line by the store's
    design (a retried write collapses on read), so they are one event and one wake."""
    clock = _store_clock(monkeypatch)
    _open_ledger()
    item = _create()
    _gateway_report(item, OFF)
    assert len(_waking(item)) == 1
    clock.advance(60)
    _gateway_report(item, OFF)
    assert len(_waking(item)) == 1, "the event id keeps the two deaths apart"
    _gateway_report(item, OFF)  # the same second as the one before
    assert _waking(item) == []
    texts = [e.text for e in work_ledger.read_events(CONDUCTOR, item) if e.kind == "report"]
    assert texts == [OFF, OFF]


@pytest.mark.parametrize("decide", [False, True], ids=["back to back", "across a decide"])
def test_a_workers_own_blocked_after_its_blocked_still_does_not_wake(decide) -> None:
    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    assert len(_waking(item)) == 1
    if decide:
        work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item, decision="wait")
    _report(item, "blocked", summary=wr.STOPPED_PREFIX[:-1] + " (my own words)")
    assert _waking(item) == [], "a worker's re-worded wait is no news, as on main"


def test_two_restarts_over_one_death_file_one_report_and_wake_once(monkeypatch) -> None:
    """The real recovery, switched off, replayed by two gateway starts."""
    import kiro_crew.dashboard.memory_guard_report as mgr
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard import state as dstate

    async def record(state, worker_key, conductor_key, item, summary, *, apply, operation, **_kw):
        return item if apply(conductor_key, item, summary=summary) is not None else ""

    async def window(_slot: Any) -> None:
        return None

    monkeypatch.setattr(mgr, "record_gateway_report", record)
    monkeypatch.setattr(dstate, "load_window_off_loop", window)
    monkeypatch.setattr(ch, "_is_interrupted", lambda _slot: True)
    monkeypatch.setattr(wr, "_session_key", lambda s: s.key)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    _patch_ring(monkeypatch, [])
    _open_ledger()
    item = _create()
    work_ledger.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="w-1")
    state = SimpleNamespace(_slots={"c": _Slot(CONDUCTOR), "w": _Slot("w-1")})
    wakes = []
    for _restart in range(2):
        asyncio.run(wr._Recovery(state)._resume("w", "restart", ""))
        wakes.append(len(_waking(item)))
    events = work_ledger.read_events(CONDUCTOR, item)
    assert [e.text for e in events if (e.kind or "") == "report"] == [OFF]
    assert wakes == [1, 0]


# -- R6: the push path reads the same rule ------------------------------------------------

WORKER_TEXT = "CI is red. Automatic resume gave up after 3 tries, so I stopped."


def _pushes(*events: tuple[str, str | None, str]) -> bool:
    """Whether ``conductor_wake._board_items`` pushes the newest report of this tail."""
    from kiro_crew import conductor_wake

    rows = [
        {"id": f"ev{n}", "kind": k, "status": s, "text": x} for n, (k, s, x) in enumerate(events)
    ]
    status = next(s for k, s, _x in reversed(events) if k == "report")
    item = {"item_id": "it_a", "last_report_at": "2026-12-07T12:00:00-08:00", "status": status}
    return conductor_wake._board_items({"items": [{**item, "events": rows}]})[0][2] != ""


@pytest.mark.parametrize(
    ("tail", "wakes"),
    [
        ((("report", "blocked", "waiting on the build"), ("report", "blocked", OFF)), True),
        ((("report", "blocked", OFF), ("report", "blocked", OFF)), True),
        (
            (("report", "blocked", OFF), ("decision", None, "resend"), ("report", "blocked", OFF)),
            True,
        ),
        ((("report", "progress", "on it"), ("report", "blocked", OFF)), True),
        ((("report", "blocked", "waiting"), ("report", "blocked", GIVE_UP)), True),
        ((("report", "blocked", "stuck"), ("report", "blocked", "still stuck")), False),
        ((("report", "blocked", "stuck"), ("report", "blocked", WORKER_TEXT)), False),
    ],
    ids=[
        "worker blocked, off",
        "off, off",
        "off, decide, off",
        "progress, off",
        "worker blocked, give-up",
        "worker blocked twice",
        "worker text with the prefix second",
    ],
)
def test_the_push_path_wakes_as_the_probe_does(tail, wakes) -> None:
    assert _pushes(*tail) is wakes


def test_a_workers_own_text_with_the_prefix_second_is_no_death_report() -> None:
    """N2: only the gateway's own shape ("Cause: <why>. Automatic resume gave up ...")
    counts; a worker's sentence naming the words second is the worker's."""
    from kiro_crew.ledger_wake_fabric import is_death_report

    assert wr.tries_spent(WORKER_TEXT, blocked=True) == 0
    assert not is_death_report(WORKER_TEXT) and is_death_report(GIVE_UP)
    assert wr.tries_spent(GIVE_UP, blocked=True) == wr.MAX_TRIES
    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    assert len(_waking(item)) == 1
    _report(item, "blocked", summary=WORKER_TEXT)
    assert _waking(item) == [], "the worker's own words wake nobody, as on main"


# -- X1: the whole table, so no cell is left to a later round -------------------------------

STATUSES = ("blocked", "question", "done", "progress")


#: main's answers for a worker report after the worker's own report of the same status:
#: (probe wakes, push pushes). Produced once on this tree by running _cell with main's
#: repeats_status and repeats_wait (src/kiro_crew/ledger_wake.py read with
#: ``git show MAIN_BASE:src/kiro_crew/ledger_wake.py``) in place of this tree's;
#: checked in because CI's checkout (fetch-depth 2) does not hold MAIN_BASE.
MAIN_WORKER_AFTER_WORKER = {
    "blocked": (False, False),
    "question": (True, True),
    "done": (False, False),
    "progress": (False, False),
}


def _write(item: str, writer: str, status: str, n: int) -> bool:
    if writer == "gateway":  # the gateway files only its blocked death report
        return work_ledger.apply_setup_failure_report(CONDUCTOR, item, summary=OFF) is not None
    _report(item, status, summary=f"worker says {status} ({n})")
    return True


def _cell(clock: Any, previous: str, current: str, status: str) -> tuple[bool, bool]:
    """(probe wakes, push pushes) for the CURRENT report after the previous one."""
    from kiro_crew import conductor_wake, ledger_wake

    _open_ledger()
    item = _create(f"{previous}-{current}-{status}")
    _write(item, previous, status, 1)
    _waking(item)  # the previous report's own wake is spent
    clock.advance(60)  # two deaths a turn apart, not one write retried in the same second
    if not _write(item, current, status, 2):
        return False, False  # nothing filed (a done item takes no gateway report)
    probe = bool(_waking(item))
    rows = [e.to_dict() for e in work_ledger.read_events(CONDUCTOR, item)]
    stored = work_ledger.read_work_item(CONDUCTOR, item)
    board = {"item_id": item, "last_report_at": stored.last_report_at, "status": stored.status}
    pushed = conductor_wake._board_items({"items": [{**board, "events": rows}]})[0][2]
    push = pushed in ledger_wake.wake_statuses(True)
    return probe, push


#: The expected wake for every cell with a gateway death report in it, written out:
#: a death report always wakes; what follows one is news (progress never wakes); a done
#: item takes no gateway report, so nothing is filed.
GATEWAY_CELLS = {
    ("gateway", "worker", "blocked"): True,
    ("gateway", "worker", "question"): True,
    ("gateway", "worker", "done"): True,
    ("gateway", "worker", "progress"): False,
    ("worker", "gateway", "blocked"): True,
    ("worker", "gateway", "question"): True,
    ("worker", "gateway", "done"): False,
    ("worker", "gateway", "progress"): True,
    ("gateway", "gateway", "blocked"): True,
    ("gateway", "gateway", "question"): True,
    ("gateway", "gateway", "done"): True,
    ("gateway", "gateway", "progress"): True,
}


def test_every_cell_of_writer_writer_status_on_both_paths(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.work_preview.remote_dispatch", lambda: True)
    clock = _store_clock(monkeypatch)
    got = {
        (p, c, s): _cell(clock, p, c, s)
        for p in ("worker", "gateway")
        for c in ("worker", "gateway")
        for s in STATUSES
        if (p, c) != ("worker", "worker")
    }
    assert got == {cell: (want, want) for cell, want in GATEWAY_CELLS.items()}
    # Worker after worker: this branch's answer equals main's, on both paths.
    assert {s: _cell(clock, "worker", "worker", s) for s in STATUSES} == MAIN_WORKER_AFTER_WORKER
