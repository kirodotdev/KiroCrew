"""The ``work`` fold's charge: main's 64 KiB per whole-kept value off, its own size on."""

from __future__ import annotations

from kiro_crew.crew_log.projection_budget import slot_fold_cell_bytes, slot_fold_row_bytes
from kiro_crew.crew_log.projection_registry import _FOLDS
from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES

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
