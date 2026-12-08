"""A work-board savepoint written before the retry-done verdict rule is not resumed.

A worker's board-copy ``done`` report now clears a ``fail`` verdict
(``work_vocab.verdict_after_report``) in both the ``work`` and ``workstreams`` folds. A
slot savepoint written by a build without that rule holds ``fail`` on such an item; if
this build admits it, it keeps serving ``fail`` where a fold from empty serves no
verdict, for the life of the unit. ``crew-log-projection.md`` section 7: "any change to
what a fold's ``start`` or ``step`` stores moves that fold's version".

The older build is reproduced in-process: its fold rule (the verdict kept) and the
version it stamped on its files. Counted: items whose verdict after a restart differs
from the cold fold's. Real store, real read path, no clocks.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import checkpoint as savepoints
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log.projection_catalogue import _FOLD_STATE_VERSION_BASE
from kiro_crew.crew_log.projection_readers import _slot_units_for_fold

SLOT = "member-retry-board"
UNIT = "acp-retry-board"
#: The ``state_version`` each fold's savepoints carried on every build before the rule.
_OLDER_BUILD = {"work": _FOLD_STATE_VERSION_BASE + 3, "workstreams": _FOLD_STATE_VERSION_BASE + 4}
ITEMS = 3


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    _floor_monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    from kiro_crew.crew_log import store as crew_log_store

    ticks = itertools.count(1_700_000_000_000, 1_000)
    _floor_monkeypatch.setattr(
        crew_log_store, "now_ms", lambda: next(ticks)  # flake-ok: a fixed clock pin
    )
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    yield
    for handle in _handles.values():
        handle.release_ownership()
    _handles.clear()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    crew_log_emit.reset_caches()


_handles: "dict[str, CrewLog]" = {}


def _record(actor: str, action: str, item_id: str, **fields: Any) -> None:
    data: dict[str, Any] = {"slot": SLOT, "actor": actor, "by": SLOT, "action": action}
    data.update(item_id=item_id, **fields)
    _handles[UNIT].append("work/recorded", data, src="gateway")
    session_ledger.note_work_unit_recorded(SLOT, UNIT)


def _failed_then_retried(item_id: str) -> None:
    """Done, ruled ``fail``, retried and reported done again: the conductor's move."""
    _record("conductor", "create", item_id, title=f"item {item_id}")
    _record("worker", "report", item_id, status="done", summary="first try", board_copy=True)
    _record("conductor", "verdict", item_id, verdict="fail", fails=1)
    _record("worker", "report", item_id, status="done", summary="retry", board_copy=True)


def _read(name: str) -> Any:
    units = _slot_units_for_fold(SLOT, name)
    return crew_log.fold_slot_warm(name, units, slot=SLOT).state


def _cold(name: str) -> Any:
    return crew_log.fold_slot_checkpoint(name, (UNIT,), slot=SLOT).state


def _verdicts(state: Any, name: str) -> "dict[str, Any]":
    if name == "work":
        return {key: item.get("verdict") for key, item in state["items"].items()}
    found: dict[str, Any] = {}
    for board in state.get("boards", {}).values():
        for key, item in (board.get("items") or {}).items():
            found[key] = item.get("verdict")
    return found


@pytest.mark.parametrize("name", ["work", "workstreams"])
def test_a_savepoint_from_before_the_retry_done_rule_is_not_resumed(name, _floor_monkeypatch):
    """Red on the old version: every retried item keeps the ``fail`` the old build folded."""
    _floor_monkeypatch.setattr(savepoints, "MIN_ADVANCE_ENTRIES", 2)
    _handles[UNIT] = CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="lead", slot=SLOT)
    real_version = savepoints.fold_state_version

    with pytest.MonkeyPatch.context() as older_build:
        older_build.setattr(crew_log, "verdict_after_report", lambda _s, verdict: verdict)
        older_build.setattr(
            savepoints,
            "fold_state_version",
            lambda fold: _OLDER_BUILD.get(fold, real_version(fold)),
        )
        for n in range(ITEMS):
            _failed_then_retried(f"it_0000aa{n:02d}")
        assert set(_verdicts(_read(name), name).values()) == {"fail"}, "the older build's rule"
    assert savepoints.slot_checkpoint_path(lg.KIND_SESSION, UNIT, name).is_file()

    crew_log.forget_slot_folds()  # the restart into this build
    served = _verdicts(_read(name), name)
    cold = _verdicts(_cold(name), name)

    assert len(cold) == ITEMS and set(cold.values()) == {None}, cold
    wrong = sorted(key for key in cold if served.get(key) != cold[key])
    assert wrong == [], f"{len(wrong)} of {ITEMS} items still read the old build's fail: {served}"
