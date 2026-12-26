"""A conversation a permanent delete excluded is in no read of a slot whose ledger joins it.

The shipped shape of ``test_crew_log_retention_joins.py``: a dashboard chat ``chat-x`` resets
once, so its second unit carries the chat's ledger and its first is closed ``superseded``, and
a workflow's fallback tab ``workflow-<run>`` runs under ``dashboard:chat-x``. The tab's ledger
join reads the chat's units, so the tab carries nothing and closes nothing
(``emit_session._joins_another_conversation``), and its read applies the chat's own carry
inside the chat's units. A permanent delete of the chat records its units as excluded under
the slot their headers name, ``chat-x`` (``session_ledger.exclude_units``, which the delete
runs before it unlinks anything).

Every order of the delete against the tab's fold: before it, the fold leaves the chat's units
out; between the fold and where its append would be, and after the tab opened and recorded,
the fold has stood down. Each way the tab's read shows none of the chat's records and all of
its own.

The stand-down judges the exact list the carry folds, not a second listing of the join;
and the tab's warm ledger read ends the chat's leading run at a unit whose header cannot
be proved, where the cold fold of the same list ends it.

Every record goes through ``session_ledger.record_update`` and every unit through the live
emitter, with the session key the dashboard's turn admission states. Unit ids are per test.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from crew_log_drain import assert_drained, settle

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import emit, emit_session, projection, projection_readers
from kiro_crew.crew_log import projection_slot_memo as memo
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import wait_until

CHAT = "chat-x"
CHAT_KEY = "dashboard:chat-x"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Through the floor's own ``MonkeyPatch``, so a test's ``monkeypatch.undo()`` keeps it."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


@pytest.fixture
def carrying(monkeypatch):
    """The live emitter, the carry's fold inline, and a session-key probe that maps nothing."""
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    stp.reset_for_tests()
    monkeypatch.setattr(emit, "_submit_carry_fold", lambda job: job())
    emit.set_session_key_probe(lambda session_id: None)
    try:
        yield
    finally:
        emit.set_session_key_probe(None)
        settle()
        tree = stp.projection()
        stp.reset_for_tests()
        wait_until(
            lambda: not tree._write_scheduled,
            describe=lambda: "the session tree's debounced checkpoint is still sleeping",
        )


def _open(unit_id: str, slot: str, *, previous: str = "") -> None:
    emit.on_session_opened(
        unit_id, agent="kirocrew", slot=slot, previous_sid=previous, session_key=CHAT_KEY
    )
    assert_drained()


def _chat_reset_once(tag: str) -> "tuple[str, str]":
    """``chat-x`` records into ``a1``, moves to ``a2`` (its carry closes ``a1``), records again."""
    a1, a2 = f"{tag}-a1", f"{tag}-a2"
    _open(a1, CHAT)
    session_ledger.record_update(CHAT, session_id=a1, goal="g-chat", event="e1")
    assert_drained()
    _open(a2, CHAT, previous=a1)
    session_ledger.record_update(CHAT, session_id=a2, next_step="n2", event="e2")
    assert_drained()
    assert store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, a1))
    return a1, a2


def _tab_records(unit_id: str) -> None:
    session_ledger.record_update(CHAT, session_id=unit_id, event="e3")
    assert_drained()


def _read(live: str) -> tuple:
    projection.forget_slot_folds()
    state = session_ledger.read_state(CHAT, live)
    return state["goal"], state["next"], [event["text"] for event in state["events"]]


def _ledger_carries(unit_id: str, slot: str) -> int:
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit_id) / "log.jsonl"
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return sum(
        1
        for entry in entries
        if entry.get("type") == "session/carried"
        and entry["data"].get("fold") == "ledger"
        and entry["data"].get("slot") == slot
    )


@pytest.mark.usefixtures("carrying")
def test_a_chat_deleted_before_the_tabs_fold_is_in_no_carry_of_the_tab(monkeypatch):
    """The fold runs after the exclusion, so it reads none of the chat's units."""
    a1, a2 = _chat_reset_once("before")
    tab, w1 = "workflow-before", "before-w1"
    held: "list[Any]" = []
    monkeypatch.setattr(emit, "_submit_carry_fold", held.append)
    _open(w1, tab)
    _tab_records(w1)
    assert len(held) == 1, "the control: the tab's fold was held back"

    session_ledger.exclude_units(CHAT, (a1, a2))
    held[0]()
    assert_drained()

    assert _ledger_carries(w1, tab) == 0
    goal, _next, events = _read(w1)
    assert goal != "g-chat"
    assert events == ["e3"], "the tab still reads the deleted chat's records"


@pytest.mark.usefixtures("carrying")
def test_a_chat_deleted_between_the_tabs_fold_and_its_append_stands_the_carry_down(monkeypatch):
    """The fold reads the chat's units; the exclusion lands where the carry's append would.

    The fold stands down, so nothing reaches the writer: no carry holds the chat's goal
    and events for the tab's read to replace its fold with.
    """
    a1, a2 = _chat_reset_once("between")
    tab, w1 = "workflow-between", "between-w1"
    real_write = emit._write_carries
    handed: "list[bool]" = []

    def _handed_over(*args: Any, **kwargs: Any) -> None:
        handed.append(True)
        real_write(*args, **kwargs)

    monkeypatch.setattr(emit, "_write_carries", _handed_over)
    _open(w1, tab)
    _tab_records(w1)

    assert (
        not handed and _ledger_carries(w1, tab) == 0
    ), "the control: the tab's fold stood down: no hand-over, no ledger carry written"
    session_ledger.exclude_units(CHAT, (a1, a2))
    assert _ledger_carries(w1, tab) == 0, "the carry folded over the deleted chat landed"
    goal, _next, events = _read(w1)
    assert goal != "g-chat"
    assert events == ["e3"], "the tab still reads the deleted chat's records"


@pytest.mark.usefixtures("carrying")
def test_a_chat_deleted_after_the_tab_opened_leaves_the_tabs_read_with_only_its_own():
    """The tab's first unit opens and records over the chat's units; the delete lands after.

    The tab carries nothing over another conversation's units, so once the chat's units are
    excluded its read folds its own unit alone: none of the chat's goal, next step or events,
    and every record of its own.
    """
    a1, a2 = _chat_reset_once("after")
    tab, w1 = "workflow-after", "after-w1"
    _open(w1, tab)
    _tab_records(w1)
    session_ledger.record_update(CHAT, session_id=w1, next_step="n-tab", event="e4")
    assert_drained()

    session_ledger.exclude_units(CHAT, (a1, a2))

    assert _read(w1) == ("", "n-tab", ["e3", "e4"]), "the tab still reads the deleted chat"


@pytest.mark.usefixtures("carrying")
def test_the_tabs_carry_stands_down_on_the_very_list_it_would_fold(monkeypatch):
    """The join's first listing in the tab's carry fold answers empty, every later one in full.

    The stand-down is judged on the list the carry folds, so an empty first listing is a
    carry over nothing: the tab's next crew log holds no ledger carry of the chat's
    records, and once the chat is deleted the tab reads only its own.
    """
    a1, a2 = _chat_reset_once("listing")
    tab, w1, w2 = "workflow-listing", "listing-w1", "listing-w2"
    _open(w1, tab)
    _tab_records(w1)

    real_units = session_ledger.ledger_carry_units
    real_fold = emit_session._fold_held
    in_fold: "list[bool]" = []
    listings: "list[tuple[str, ...]]" = []

    def _listing(slot_key: str, newest: str) -> "tuple[str, ...]":
        units = real_units(slot_key, newest)
        if in_fold and slot_key == tab and newest == w2:
            units = () if not listings else units
            listings.append(units)
        return units

    def _fold(session_id: str, slot: str) -> Any:
        in_fold.append(True)
        try:
            return real_fold(session_id, slot)
        finally:
            in_fold.pop()

    monkeypatch.setattr(session_ledger, "ledger_carry_units", _listing)
    monkeypatch.setattr(emit, "_fold_held", _fold)
    _open(w2, tab, previous=w1)
    session_ledger.record_update(CHAT, session_id=w2, event="e5")
    assert_drained()

    assert listings[:1] == [()], "the control: the fold's first listing answered empty"
    joined = real_units(tab, w2)
    assert a1 in joined and a2 in joined, "the control: the tab's join reads the chat's units"
    assert _ledger_carries(w2, tab) == 0, "the tab carried a fold over the chat's units"
    assert _ledger_carries(w1, tab) == 0
    session_ledger.exclude_units(CHAT, (a1, a2))
    goal, _next, events = _read(w2)
    assert goal != "g-chat"
    assert events == ["e3", "e5"], "the tab still reads the deleted chat's records"


@pytest.mark.usefixtures("carrying")
def test_the_warm_leading_run_ends_at_an_unprovable_header_as_the_cold_fold_does(monkeypatch):
    """A chat unit past the first has a log and no provable header; a later one holds a carry.

    The list leaves out ``c2``, so only ``c4``'s carry of the chat's ledger holds its
    record ``x2``. The warm read's leading run ends at ``c3``, so it does not apply that
    carry, and the cold fold of the same list refuses it too.
    """
    c1, c2, c3, c4 = (f"run-c{n}" for n in range(1, 5))
    _open(c1, CHAT)
    session_ledger.record_update(CHAT, session_id=c1, goal="g-chat", event="x1")
    assert_drained()
    for unit, previous, event in ((c2, c1, "x2"), (c3, c2, "x3"), (c4, c3, "x4")):
        _open(unit, CHAT, previous=previous)
        session_ledger.record_update(CHAT, session_id=unit, event=event)
        assert_drained()
    assert _ledger_carries(c4, CHAT) == 1, "the control: the chat's newest unit holds its carry"
    tab, w1 = "workflow-run", "run-w1"
    _open(w1, tab)
    _tab_records(w1)
    units = (c1, c3, c4, w1)

    real_header = store.unit_header_slot

    def _header(kind: str, unit_id: str) -> "str | None":
        return None if unit_id == c3 else real_header(kind, unit_id)

    monkeypatch.setattr(store, "unit_header_slot", _header)
    monkeypatch.setattr(projection_readers, "unit_header_slot", _header)
    assert store.CrewLog.exists(lg.KIND_SESSION, c3), "the control: c3 has a log"
    name = session_ledger._FOLD_NAME

    assert memo._leading_run((name,), tab, units) == {c1: CHAT}
    projection.forget_slot_folds()
    warm = projection.projection_of(projection.fold_slot_warm(name, units, slot=tab)).value
    cold = projection_readers.fold_joined_checkpoint(name, units, slot=tab)
    warm_events = [event["text"] for event in warm["events"]]
    assert "x2" not in warm_events, "the warm read applied the carry past the unprovable unit"
    assert cold is None, "the cold fold applied the carry past the unprovable unit"
