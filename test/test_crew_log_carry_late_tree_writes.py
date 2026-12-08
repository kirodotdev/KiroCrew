"""A tree record that lands in a slot's older unit keeps that unit through retention.

A slot holding a session-tree or creation record keeps every older unit: its carry stands
down (``emit_session._holds_tree_record``). A record whose writer resolved the older unit
before the reset (``session_handoff._move_tree_edge`` reads the target's id before it
awaits the recipient's) is appended where it was named, as every tree record is, and may
land after the carry read the unit or after the unit was closed ``superseded``. The tree,
the created-session roster and the ownership checks read that record, so the unit holding
it is kept: the carry stands down or the close is withheld when the tail moved, and the
sweep keeps a ``superseded`` unit that holds one (``store_retention._still_expired``).
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from crew_log_drain import assert_drained, settle

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import CrewLog, emit, emit_runtime
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store, store_retention
from kiro_crew.crew_log.session_tree_projection import CHECKPOINT_NAME, SessionTreeProjection
from kiro_crew.testing.wait import wait_until

WORKER = "worker-1"
WORKER_KEY = f"dashboard:{WORKER}"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


@pytest.fixture
def carrying(monkeypatch):
    """The live emitter, the carry's fold inline, and a probe whose map is the yielded dict."""
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    stp.reset_for_tests()
    monkeypatch.setattr(emit, "_submit_carry_fold", lambda job: job())
    mapped: dict[str, str] = {}
    emit.set_session_key_probe(mapped.get)
    try:
        yield mapped
    finally:
        emit.set_session_key_probe(None)
        settle()
        tree = stp.projection()
        stp.reset_for_tests()
        wait_until(
            lambda: not tree._write_scheduled,
            describe=lambda: "the session tree's debounced checkpoint is still sleeping",
        )


def _cold_parent(slot: str) -> "str | None":
    """The parent a fresh process folds from the logs alone, with no checkpoint."""
    checkpoint = lg.crew_log_root(lg.KIND_SESSION) / "projections" / CHECKPOINT_NAME
    checkpoint.unlink(missing_ok=True)
    cold = SessionTreeProjection()
    cold.ensure_seeded()
    node = cold.nodes().get(slot)
    return None if node is None else node.parent_slot


def _adopt_in_place(unit: str) -> None:
    """Append an adoption straight into *unit*, as a writer that resolved it earlier does.

    Through the emitter's own cached handle, on the writer thread the caller runs on, so
    nothing is queued and the record lands exactly where the hook fires.
    """
    log = emit_runtime._handle(unit)
    assert log is not None
    log.append("session/adopted", {"parent": {"slot": "chat-z"}}, src="gateway")
    del log


@pytest.mark.parametrize("where", ["after-the-stand-down-read", "before-the-close"])
def test_an_adoption_landing_in_the_older_unit_mid_carry_keeps_it_open(
    carrying, monkeypatch, where
):
    """A tree record that lands in an older unit after the stand-down read keeps it.

    After the read and before the carry is written, the unit's tail moved, so the carry
    folds again and the second read stands it down; after the carry and before the
    close, the close finds the tail moved and is withheld. Either way the unit is not
    closed ``superseded``. Driven by a hook at each point, no sleeps.
    """
    emit.on_session_opened("w1", agent="kirocrew", slot=WORKER, session_key=WORKER_KEY)
    assert_drained()
    session_ledger.record_update(WORKER, session_id="w1", goal="g", event="e1")
    assert_drained()
    fired: list[str] = []
    if where == "after-the-stand-down-read":
        real_read = emit._holds_tree_record

        def _read_then_adopt(session_id: str, slot: str, older: "tuple[str, ...]") -> bool:
            held = real_read(session_id, slot, older)
            if not fired:
                fired.append(slot)
                _adopt_in_place("w1")
            return held

        monkeypatch.setattr(emit, "_holds_tree_record", _read_then_adopt)
    else:
        real_close = emit._close_superseded

        def _adopt_then_close(unit_id: str, *args: Any) -> None:
            if not fired:
                fired.append(unit_id)
                _adopt_in_place(unit_id)
            real_close(unit_id, *args)

        monkeypatch.setattr(emit, "_close_superseded", _adopt_then_close)
    emit.on_session_opened(
        "w2", agent="kirocrew", slot=WORKER, previous_sid="w1", session_key=WORKER_KEY
    )
    assert_drained()

    assert fired, "the hook never fired"
    assert not store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, "w1"))
    emit.reset_caches()
    store.sweep_expired(0, now=time.time() + 60)
    assert CrewLog.exists(lg.KIND_SESSION, "w1")
    assert _cold_parent(WORKER) == "chat-z"


def test_an_adoption_appended_after_the_superseded_close_keeps_the_unit_through_the_sweep(
    carrying,
):
    """Filed where its writer named, after the close: the sweep keeps the unit that holds it."""
    emit.on_session_opened("w1", agent="kirocrew", slot=WORKER, session_key=WORKER_KEY)
    assert_drained()
    session_ledger.record_update(WORKER, session_id="w1", goal="g", event="e1")
    assert_drained()
    emit.on_session_opened(
        "w2", agent="kirocrew", slot=WORKER, previous_sid="w1", session_key=WORKER_KEY
    )
    assert_drained()
    assert store.closed_for_good(store.unit_dir_for(lg.KIND_SESSION, "w1")), "the control"

    _adopt_in_place("w1")
    emit.reset_caches()
    store_retention.sweep_expired(30, now=time.time() + 31 * 86400)

    assert CrewLog.exists(lg.KIND_SESSION, "w1"), "the unit holding the adoption was collected"
    assert _cold_parent(WORKER) == "chat-z"
