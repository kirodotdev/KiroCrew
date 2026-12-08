"""A slot carry that did not land closes no older crew log, so the sweep keeps them all.

``emit_session._write_carries`` queues each older unit's ``superseded`` close only after
the carry's one group commit landed. The two stand-downs between the fold and that
commit -- a state too large for one entry, and a store that refuses the append -- each
return before the closes, so the older units stay the slot's only record of its state
and the sweep keeps them, and a refusal is final rather than a job the writer retries. Each
test drives a reset through the live emitter on an isolated data home and checks the
older unit stays open and the sweep removes nothing.
"""

from __future__ import annotations

import json
import time

import pytest
from crew_log_drain import assert_drained, settle

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog, eager, emit
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store
from kiro_crew.crew_log.errors import CODE_ALREADY_OWNED, CrewLogError
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

SLOT = "chat-stand-down"
SLOT_SESSION_KEY = f"dashboard:{SLOT}"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


@pytest.fixture
def carrying(monkeypatch):
    """The live emitter, the carry's fold inline, a session-key probe that maps nothing."""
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


def _entries(unit_id: str) -> list[dict]:
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit_id) / "log.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _reset_the_slot() -> None:
    """``u1`` records the slot's goal, then the slot resets onto ``u2``."""
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT)
    emit.on_ledger_recorded(
        "u1",
        {
            "slot": SLOT,
            "goal": "ship it",
            "phase": "design",
            "event": "planned",
            "event_kind": "phase",
        },
    )
    assert_drained()
    emit.on_session_opened(
        "u2", agent="kirocrew", slot=SLOT, previous_sid="u1", session_key=SLOT_SESSION_KEY
    )
    assert_drained()


def _assert_nothing_carried_and_nothing_collected() -> None:
    assert not [e for e in _entries("u2") if e["type"] == "session/carried"]
    closes = [e["data"] for e in _entries("u1") if e["type"] == "session/closed"]
    assert closes == [], f"u1 was closed {closes} by a carry that never landed"
    assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS), "the eager folder never settled"
    assert store.sweep_expired(0, now=time.time() + 60) == (0, 0)
    assert CrewLog.exists(lg.KIND_SESSION, "u1")


@pytest.mark.usefixtures("carrying")
def test_a_state_too_large_for_one_entry_closes_no_older_crew_log(monkeypatch):
    real = emit._entry_line_fits
    too_large: "list[str]" = []

    def _carry_never_fits(entry_type: str, data: dict, **kwargs) -> bool:
        if entry_type == "session/carried":
            too_large.append(data["fold"])
            return False
        return real(entry_type, data, **kwargs)

    monkeypatch.setattr(emit, "_entry_line_fits", _carry_never_fits)

    _reset_the_slot()

    assert too_large, "the carry never measured a state, so its size check was not exercised"
    _assert_nothing_carried_and_nothing_collected()


@pytest.mark.usefixtures("carrying")
def test_a_carry_the_store_refuses_closes_no_older_crew_log(monkeypatch):
    real = CrewLog.append_many
    refused: "list[list[str]]" = []

    def _refuses_the_carry(self, items, **kwargs):
        types = [str(item.get("type")) for item in items]
        if "session/carried" in types:
            refused.append(types)
            raise CrewLogError("another process owns this log", code=CODE_ALREADY_OWNED)
        return real(self, items, **kwargs)

    monkeypatch.setattr(CrewLog, "append_many", _refuses_the_carry)

    _reset_the_slot()

    assert len(refused) == 1, f"the store was asked for the carry {len(refused)} times, not once"
    _assert_nothing_carried_and_nothing_collected()
