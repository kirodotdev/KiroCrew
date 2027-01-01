"""The ``work`` fold's charge: main's 64 KiB per whole-kept value off, its own size on."""

from __future__ import annotations

import pytest

from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log.projection_budget import slot_fold_cell_bytes, slot_fold_row_bytes
from kiro_crew.crew_log.projection_registry import _FOLDS
from kiro_crew.crew_log.schema import KIND_SESSION, MAX_ENTRY_BYTES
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


def test_on_each_value_is_charged_by_its_own_size(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    off = slot_fold_cell_bytes("work", _STATE)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    on = slot_fold_cell_bytes("work", _STATE)
    assert on < 10 * MAX_ENTRY_BYTES < off
    assert on > slot_fold_row_bytes("work")


def _values_weighed_by_one_report(items: int, monkeypatch: pytest.MonkeyPatch) -> int:
    """Values serialized to charge a warm board of *items* after one more report."""
    from kiro_crew.crew_log import work_fold_charge_fabric as charge

    slot, unit = f"dashboard:charge-{items}", f"s-charge-{items}"
    log = CrewLog.create(KIND_SESSION, unit, owner="o", agent="kirocrew", slot=slot)

    def record(actor: str, action: str, item: str, **fields: object) -> None:
        data = {"slot": slot, "actor": actor, "by": slot, "action": action, "item_id": item}
        log.append("work/recorded", {**data, **fields}, src="gateway")

    for n in range(items):
        record("conductor", "create", f"it-{n}", title="t", acceptance={"path": f"/p/{n}"})
        record("worker", "report", f"unseen-{n}", status="progress", artifacts={"a": str(n)})
    crew_log.fold_slot_warm("work", (unit,), slot=slot)

    weighed: list[object] = []
    real = charge._opaque_size
    with monkeypatch.context() as patch:
        patch.setattr(charge, "_opaque_size", lambda value: weighed.append(value) or real(value))
        record("worker", "report", "it-0", status="progress", artifacts={"log": "/new"})
        state = crew_log.fold_slot_warm("work", (unit,), slot=slot).state
        warm = len(weighed)
        # The charge the cell was given is the one a full weighing gives.
        held = [memo for key, memo in crew_log._slot_memos.items() if memo.units == (unit,)]
        assert [memo.weight for memo in held] == [slot_fold_cell_bytes("work", state)]
    assert len(weighed) - warm == 2 * items + 1
    return warm


def test_on_a_report_is_charged_without_weighing_the_rest_of_the_board(
    runtime_fabric_on, monkeypatch
) -> None:
    """MUTATION-SENSITIVE: drop the holder from ``_cell_weight`` and each report weighs
    every item's ``acceptance`` and every parked entry again, under the fold's lock."""
    assert _values_weighed_by_one_report(4, monkeypatch) == 1
    assert _values_weighed_by_one_report(16, monkeypatch) == 1


def test_on_a_holder_keeps_only_the_values_its_state_holds(runtime_fabric_on) -> None:
    from kiro_crew.crew_log import work_fold_charge_fabric as charge

    class Holder:
        pass

    holder = Holder()
    first, second = {"path": "/a"}, {"path": "/b"}
    slot_fold_cell_bytes("work", {"items": {"it": {"acceptance": first}}}, holder)
    slot_fold_cell_bytes("work", {"items": {"it": {"acceptance": second}}}, holder)
    assert [value for value, _size in charge._SIZES[holder].values()] == [second]
