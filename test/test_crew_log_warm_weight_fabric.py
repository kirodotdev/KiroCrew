"""The warm fold tables keep their weight as a running total with the fabric on.

A store evicts until its table fits its byte ceiling. Which cells stay must be what adding
up every cell keeps, whatever took cells out between two stores.
"""

from __future__ import annotations

import random
from typing import Any, NamedTuple

import pytest

from kiro_crew.config.paths import data_home
from kiro_crew.crew_log import projection_session_memo as sessions
from kiro_crew.crew_log import projection_slot_memo as slots


class _Cell(NamedTuple):
    """A cell of one weight that notes each time it is weighed."""

    size: int
    weighed: "list[int]"

    @property
    def weight(self) -> int:
        self.weighed.append(self.size)
        return self.size


class _Sessions:
    ceiling = sessions.SESSION_FOLD_CACHE_BYTES_ENV
    held = sessions._session_memos
    place = (sessions, "_session_memos")
    guard = sessions._session_memo_guard
    forget = staticmethod(sessions.forget_session_folds)

    @staticmethod
    def keep(name: str, cell: Any) -> None:
        sessions._remember_session_fold((str(data_home()), name), cell)


class _Slots:
    ceiling = slots.SLOT_FOLD_CACHE_BYTES_ENV
    held = slots._slot_memos
    place = (slots, "_slot_memos")
    guard = slots._slot_memo_guard
    forget = staticmethod(slots.forget_slot_folds)

    @staticmethod
    def keep(name: str, cell: Any) -> None:
        slots._remember_slot_fold((str(data_home()), name, "work"), cell)


@pytest.fixture(params=[_Sessions, _Slots], ids=["sessions", "slots"])
def table(request) -> Any:
    return request.param


def _held_after_each_step(table: Any, seed: int, monkeypatch) -> "list[list[str]]":
    """The names one random sequence holds after each step, oldest first."""
    rng, held = random.Random(seed), []
    monkeypatch.setenv(table.ceiling, "100")
    for _ in range(300):
        act, name = rng.random(), f"c-{rng.randrange(12)}"
        if act < 0.75:
            table.keep(name, _Cell(rng.randrange(1, 45), []))
        elif act < 0.80:
            table.keep(name, _Cell(1000, []))  # above every ceiling here: refused
        elif act < 0.93:
            table.forget(name)
        elif act < 0.96:
            table.forget()
        else:
            monkeypatch.setenv(table.ceiling, str(rng.choice((50, 100, 180))))
        held.append([key[1] for key in table.held])
    table.forget()
    return held


@pytest.mark.parametrize("seed", range(6))
def test_the_same_cells_stay_as_with_the_switch_off(
    table, seed, monkeypatch, runtime_fabric_off, request
):
    off = _held_after_each_step(table, seed, monkeypatch)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert _held_after_each_step(table, seed, monkeypatch) == off
    assert max(map(len, off)) > 3


def test_a_store_weighs_only_the_cells_it_moves(table, runtime_fabric_on):
    weighed: "list[int]" = []
    for number in range(200):
        table.keep(f"c-{number}", _Cell(1, weighed))
    weighed.clear()
    table.keep("c-7", _Cell(1, weighed))
    table.keep("c-new", _Cell(1, weighed))
    assert len(table.held) == 201
    assert len(weighed) < 10


def test_a_store_holds_the_guard_of_its_own_table(table, runtime_fabric_on, monkeypatch):
    """Other threads read that table and drop cells from it under that guard."""
    guarded: "list[bool]" = []

    class Table(dict):
        def __setitem__(self, key: Any, cell: Any) -> None:
            guarded.append(table.guard.locked())
            super().__setitem__(key, cell)

    monkeypatch.setattr(*table.place, Table())
    table.keep("a", _Cell(1, []))
    assert guarded == [True]


def test_the_room_a_dropped_cell_leaves_is_free_again(table, runtime_fabric_on, monkeypatch):
    monkeypatch.setenv(table.ceiling, "10")
    table.keep("a", _Cell(4, []))
    table.keep("b", _Cell(4, []))
    table.forget("a")
    table.keep("c", _Cell(4, []))
    assert [key[1] for key in table.held] == ["b", "c"]
    table.keep("d", _Cell(4, []))
    assert [key[1] for key in table.held] == ["c", "d"]


def test_a_slot_cell_that_fits_again_is_kept_up_to_date_again(runtime_fabric_on, monkeypatch):
    monkeypatch.setenv(_Slots.ceiling, "10")
    _Slots.keep("a", _Cell(11, []))
    assert slots.slot_fold_over_ceiling("a", "work")
    _Slots.keep("a", _Cell(9, []))
    assert not slots.slot_fold_over_ceiling("a", "work")
