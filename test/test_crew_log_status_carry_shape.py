"""A ``status`` state carried before the fold stored ``close_by_self`` is still read.

``status`` is a carried fold: a slot's newest unit holds its state over every unit the
slot ran under before, and once retention collects those units the carry is the only
record of their turn counts and last-turn failure. A carry written before the fold
stored ``close_by_self`` has every other key, so it is read with the flag ``False`` (a
build that never wrote it never saw a self-close), not refused as another shape. The
shape check after that is unchanged: an unknown key or a wrong type is still refused,
and no other fold's carried states are read differently.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.crew_log import projection, projection_registry
from kiro_crew.crew_log.schema import Entry

SLOT = "chat-carry"


def _carry(fold: str, state: dict, *, seq: int = 3) -> Entry:
    data = {"fold": fold, "slot": SLOT, "version": 1, "state": json.dumps(state)}
    entry = Entry.from_dict(
        {"type": "session/carried", "seq": seq, "time": 1, "src": "gateway", "data": data}
    )
    assert entry is not None
    return entry


def _status_as_main_wrote_it() -> dict:
    """A carried status state with history, in the shape stored before ``close_by_self``."""
    state = dict(projection.initial("status").state)
    del state["close_by_self"]
    state.update(
        turns_completed=7,
        turns_refused=1,
        last_stop_reason="failed",
        last_error="CancelledError",
        entries=42,
        slot=SLOT,
    )
    return state


def test_a_status_carry_written_before_close_by_self_keeps_its_history():
    older = _status_as_main_wrote_it()

    read = projection.carried_state(_carry("status", older), "status", SLOT)

    assert read is not None, "the older carry was refused, so its units' history is lost"
    assert read == {**older, "close_by_self": False}


def test_a_slot_fold_over_an_older_status_carry_continues_from_its_counts():
    folded = projection.advance(
        projection.initial("status"), [_carry("status", _status_as_main_wrote_it())], slot=SLOT
    )

    assert folded.state["turns_completed"] == 7
    assert folded.state["last_error"] == "CancelledError"
    assert folded.state["close_by_self"] is False


def test_a_status_carry_that_has_the_flag_keeps_it():
    state = {**_status_as_main_wrote_it(), "close_by_self": True}

    assert projection.carried_state(_carry("status", state), "status", SLOT) == state


@pytest.mark.parametrize(
    "change",
    [
        {"unknown_key": 1},
        {"close_by_self": "yes"},
        {"close_by_self": None},
        {"turns_completed": "seven"},
    ],
    ids=["unknown-key", "flag-a-string", "flag-null", "count-a-string"],
)
def test_a_status_carry_of_another_shape_is_still_refused(change):
    state = {**_status_as_main_wrote_it(), **change}

    assert projection.carried_state(_carry("status", state), "status", SLOT) is None


def test_an_older_status_carry_missing_another_key_is_still_refused():
    state = _status_as_main_wrote_it()
    del state["turns_refused"]

    assert projection.carried_state(_carry("status", state), "status", SLOT) is None


def test_another_folds_carry_is_read_as_before():
    ledger = dict(projection.fold_slot_checkpoint("ledger", (), slot=SLOT).state)
    assert projection.carried_state(_carry("ledger", ledger), "ledger", SLOT) == ledger

    missing = dict(ledger)
    missing.pop(sorted(missing)[0])
    assert projection.carried_state(_carry("ledger", missing), "ledger", SLOT) is None


def test_a_ledger_carry_written_before_written_at_keeps_its_record():
    older = dict(projection.fold_slot_checkpoint("ledger", (), slot=SLOT).state)
    del older["written_at"]
    older.update(goal="ship it", phase="implementing")

    read = projection.carried_state(_carry("ledger", older), "ledger", SLOT)

    assert read == {**older, "written_at": {}}


def test_a_fold_over_an_older_ledger_carry_dates_a_new_write_without_sharing_it():
    older = dict(projection.fold_slot_checkpoint("ledger", (), slot=SLOT).state)
    del older["written_at"]
    older.update(goal="ship it")
    record = Entry.from_dict(
        {"type": "ledger/recorded", "seq": 4, "time": 2, "src": "gateway", "data": {"next": "n"}}
    )
    assert record is not None

    folded = projection.advance(
        projection.initial("ledger"), [_carry("ledger", older), record], slot=SLOT
    )

    assert folded.state["goal"] == "ship it"
    assert set(folded.state["written_at"]) == {"next"}
    assert projection_registry._FOLDS["ledger"].carried_defaults == (("written_at", {}),)


def test_a_status_carry_written_now_round_trips():
    closed = Entry.from_dict(
        {
            "type": "session/closed",
            "seq": 1,
            "time": 1,
            "src": "gateway",
            "data": {"reason": "removed", "by": "self"},
        }
    )
    assert closed is not None
    state = projection.advance(projection.initial("status"), [closed]).state
    assert state["close_by_self"] is True

    assert projection.carried_state(_carry("status", state), "status", SLOT) == state


def test_only_a_carried_fold_may_name_carried_defaults():
    from kiro_crew.crew_log.projection_catalogue import _Fold

    usage = projection_registry._FOLDS["usage"]
    with pytest.raises(ValueError, match="not carried"):
        _Fold(
            "usage",
            usage.start,
            usage.step,
            usage.render,
            affects=usage.affects,
            carried_defaults=(("x", 0),),
        )
