"""The ``work`` board's slot cell: main's fold and its 64 KiB per whole-kept value off; on,
the same states sharing what an entry leaves alone, charged by each value's own size."""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest
from test_crew_log_slot_fold_copy_state import _SMALL_LIMITS, SLOT, _json, _sequence

from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import projection_work
from kiro_crew.crew_log.projection_budget import slot_fold_cell_bytes, slot_fold_row_bytes
from kiro_crew.crew_log.projection_registry import _FOLDS
from kiro_crew.crew_log.projection_slot_memo import _Ordinal, _slot_registry, _SlotFold
from kiro_crew.crew_log.schema import KIND_SESSION, MAX_ENTRY_BYTES, Entry
from kiro_crew.crew_log.store import CrewLog

_STATE = {
    "items": {
        f"it_{n}": {"acceptance": {"kind": "file", "path": f"/p/{n}"}, "artifacts": {}}
        for n in range(10)
    },
}


def test_off_each_whole_kept_value_is_charged_a_whole_entry(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    fold = _FOLDS["work"]
    assert fold.count_rows is not None and fold.count_opaque is not None
    rows, opaque = fold.count_rows(_STATE), fold.count_opaque(_STATE)
    assert opaque == 10
    # Each acceptance map kept whole is charged MAX_ENTRY_BYTES, as on main.
    want = (rows + 1) * slot_fold_row_bytes("work") + opaque * MAX_ENTRY_BYTES
    assert slot_fold_cell_bytes("work", _STATE) == want


def test_off_the_board_runs_the_registrys_own_fold(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _registry, folds = _slot_registry(("work", "ledger"), SLOT)
    assert {name: fold._fold for name, fold in folds.items()} == {
        "work": _FOLDS["work"],
        "ledger": _FOLDS["ledger"],
    }


def test_on_each_value_is_charged_by_its_own_size(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    off = slot_fold_cell_bytes("work", _STATE)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    on = slot_fold_cell_bytes("work", _STATE)
    assert on < 10 * MAX_ENTRY_BYTES < off
    assert on > slot_fold_row_bytes("work")


def _one_report(items: int, monkeypatch: pytest.MonkeyPatch) -> tuple[int, int]:
    """The values weighed and the items copied for one report on a warm board of *items*."""
    from kiro_crew.crew_log import work_board_fabric as board

    slot, unit = f"dashboard:board-{items}", f"s-board-{items}"
    log = CrewLog.create(KIND_SESSION, unit, owner="o", agent="kirocrew", slot=slot)

    def record(actor: str, action: str, item: str, **fields: object) -> None:
        data = {"slot": slot, "actor": actor, "by": slot, "action": action, "item_id": item}
        log.append("work/recorded", {**data, **fields}, src="gateway")

    for n in range(items):
        record("conductor", "create", f"it-{n}", title="t", acceptance={"path": f"/p/{n}"})
        record("worker", "report", f"unseen-{n}", status="progress", artifacts={"a": str(n)})
    earlier = crew_log.fold_slot_warm("work", (unit,), slot=slot).state
    snapshot = copy.deepcopy(earlier)

    weighed: list[object] = []
    real = board._whole_size
    with monkeypatch.context() as patch:
        patch.setattr(board, "_whole_size", lambda value: weighed.append(value) or real(value))
        record("worker", "report", "it-0", status="progress", artifacts={"log": "/new"})
        state = crew_log.fold_slot_warm("work", (unit,), slot=slot).state
    held = [memo for memo in crew_log._slot_memos.values() if memo.units == (unit,)]
    # The charge the cell was given is the one a full weighing gives.
    assert [memo.weight for memo in held] == [slot_fold_cell_bytes("work", dict(state))]
    assert earlier == snapshot
    copied = [key for key, item in state["items"].items() if item is not earlier["items"][key]]
    assert copied == ["it-0"] and state["items"]["it-0"]["artifacts"] == {"log": "/new"}
    return len(weighed), len(copied)


def test_on_a_report_costs_the_item_it_names_whatever_the_board_holds(
    runtime_fabric_on, monkeypatch
) -> None:
    """MUTATION-SENSITIVE: drive the cell with the registry's own ``work`` row and each
    report copies and weighs every item again, under the fold's lock."""
    assert _one_report(4, monkeypatch) == (1, 1)
    assert _one_report(16, monkeypatch) == (1, 1)


@pytest.mark.parametrize("seed", range(8))
def test_on_the_shared_board_is_mains_board_and_its_totals_are_exact(
    seed, runtime_fabric_on, monkeypatch
) -> None:
    """Cold, then tail by tail, over creates, closes, entries parked for an item not made
    yet, and new generations. Each entry names a wake of the owner's."""
    for attr, value in _SMALL_LIMITS["work"][1].items():
        monkeypatch.setattr(projection_work, attr, value)
    events = [
        _Ordinal(n, replace(entry, data={**entry.data, "wake_ref": f"wake-{n % 5}"}))
        for n, entry, _ in _sequence("work", seed, 160)
    ]
    registry, folds = _slot_registry(("work",), SLOT)
    main = _SlotFold(_FOLDS["work"], SLOT).init()
    handed: list[tuple[dict, str]] = []
    parked = 0
    registry.prime(SLOT, events[:40])
    for start, end in [(0, 40), *((n, n + 1) for n in range(40, 100)), (100, 130), (130, 160)]:
        if start:
            registry.drive_tail(SLOT, events[start:end])
        for event in events[start:end]:
            _FOLDS["work"].step(main, event.entry)
        state = registry.cells(SLOT)["work"][0]
        assert _json(state) == _json(main), f"differs from main's at seq {end}"
        assert slot_fold_cell_bytes("work", state) == slot_fold_cell_bytes("work", dict(state))
        for held, snapshot in handed:
            assert _json(held) == snapshot, f"a handed-out board moved at seq {end}"
        handed.append((state, _json(state)))
        parked += bool(main["parked"])
        assert set(main["wake_refs"]) == set(main["items"])
    assert parked


def test_on_an_item_closed_past_the_window_takes_its_weight_along(
    runtime_fabric_on, monkeypatch
) -> None:
    """MUTATION-SENSITIVE: weigh only the item the entry names and every item the window
    lets go stays charged for the life of the cell."""
    monkeypatch.setattr(projection_work, "WORK_CLOSED_WINDOW", 2)
    registry, _folds = _slot_registry(("work",), SLOT)
    registry.prime(SLOT, ())

    def record(seq: int, item: str, action: str, **fields: object) -> None:
        data = {"slot": SLOT, "actor": "conductor", "by": SLOT, "action": action, "item_id": item}
        entry = Entry("work/recorded", seq, 1_700_000_000_000 + seq, "gateway", {**data, **fields})
        registry.drive_tail(SLOT, [_Ordinal(seq, entry)])

    for n in range(1, 5):
        record(
            n, f"it-{n}", "create", acceptance={"path": "/p" * n}, event_kind="create", event="e"
        )
    for n in range(1, 5):
        record(n + 4, f"it-{n}", "close", state="accepted")
    state = registry.cells(SLOT)["work"][0]
    assert list(state["items"]) == ["it-3", "it-4"] and list(state["tombstones"]) == [
        "it-1",
        "it-2",
    ]
    assert slot_fold_cell_bytes("work", state) == slot_fold_cell_bytes("work", dict(state))


def test_on_a_malformed_state_off_disk_is_refused_as_on_main(runtime_fabric_on) -> None:
    from kiro_crew.crew_log.work_board_fabric import board_fold

    state = {**_FOLDS["work"].start(), "items": {"it": {"title": "no event list"}}}
    for fold in (_FOLDS["work"], board_fold()):
        with pytest.raises(KeyError):
            fold.copied(state)


def test_on_a_state_out_of_a_carry_is_stepped_as_main_steps_it(runtime_fabric_on) -> None:
    from kiro_crew.crew_log.work_board_fabric import board_fold

    carried, main = _FOLDS["work"].start(), _FOLDS["work"].start()
    for event in _sequence("work", 3, 60):
        board_fold().step(carried, event.entry)
        _FOLDS["work"].step(main, event.entry)
    assert _json(carried) == _json(main)
    assert slot_fold_cell_bytes("work", carried) == slot_fold_cell_bytes(
        "work", board_fold().copied(carried)
    )
