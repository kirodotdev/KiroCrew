"""A list's columns hold the cells that its rows hold, and the macOS walk reads each cell once.

The trees here have the shape that macOS gave for a table and for an outline view of an AppKit
window, and for a table of a web page: the rows, then the columns with the same cells once more,
then the header. Read under both, a button in a row was never the only one of its name, and the
walk took the time and the rows for two lists. So a column is read for what no row before it had.
That is all of it in a list that gives no row, and nothing in the 24 lists that were looked at; were
it ever something, a password field say, it would be in the column alone.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from computer_use_several_attributes_fake import requests
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _TID_ELEMENT, _Fakes

from kiro_crew.computer_use import floors, snapshot_macos, walk_stop
from kiro_crew.computer_use.types import AX_CHILD_ATTRIBUTES, Snapshot

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see the helpers module).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_WHO = ("AXRole", "AXSubrole")
_PASSWORD = {"role": "AXTextField", "subrole": "AXSecureTextField"}
_SORT = {"role": "AXButton", "subrole": "AXSortButton", "actions": ["AXPress"]}
#: Where a column gives its cells: in an AppKit window, and on a page in Chrome.
_APPKIT, _PAGE = ("AXRows",), AX_CHILD_ATTRIBUTES
#: Nothing cut, past the number of rows that were asked for, and past the depth.
_BUDGETS: "list[dict[str, int]]" = [{}, {"max_nodes": 9}, {"max_depth": 1}]


@pytest.fixture(autouse=True)
def no_electron(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """One that may be has a small window walked a second time, and a page in it."""
    _floor_monkeypatch.setattr(snapshot_macos, "_may_be_electron", lambda _pid: False)


def _holds(
    fakes: _Fakes, role: str, *children: int, given: "tuple[str, ...]" = ("AXChildren",)
) -> int:
    """An element of *role* that lists *children*, which can be in another element too, in each
    of the collections *given*: every time by another reference to the same element."""
    element = _stage_element(fakes, {"role": role})
    for name in given:
        again = [fakes.heap.new(_TID_ELEMENT, None, origin=child) for child in children]
        fakes.ax.attrs[(element, name)] = fakes.new_array(again)
    return element


def _text(words: str) -> "dict[str, Any]":
    return {"role": "AXStaticText", "value": words}


def _delete(name: str) -> "dict[str, Any]":
    return {"role": "AXButton", "title": f"Delete {name}", "actions": ["AXPress"]}


class _List:
    """A list of *names*: for each a row with two cells, its name and a button. *last* is in the
    one cell of a last row, which both columns have, and *only* in a cell that is in no row."""

    def __init__(
        self,
        fakes: _Fakes,
        role: str,
        *names: str,
        last: "dict[str, Any] | None" = None,
        only: "dict[str, Any] | None" = None,
        given: "tuple[str, ...]" = _APPKIT,
    ) -> None:
        def cell(inside: "dict[str, Any]") -> int:
            return _stage_element(fakes, {"role": "AXCell", "children": [inside]})

        cells = [[cell(_text(name)), cell(_delete(name))] for name in names]
        if last:
            cells.append([cell(last)] * 2)
        self.rows = [_holds(fakes, "AXRow", *dict.fromkeys(row)) for row in cells]
        self.only = cell(only) if only else 0
        first, second = zip(*cells)
        second += (self.only,) if only else ()
        self.columns = [
            _holds(fakes, "AXColumn", *column, given=given) for column in (first, second)
        ]
        self.header = _holds(
            fakes,
            "AXGroup",
            *(_stage_element(fakes, {**_SORT, "title": title}) for title in ("Name", "Action")),
        )
        self.element = _holds(fakes, role, *self.rows, *self.columns, self.header)
        fakes.ax.attrs[(self.element, "AXRows")] = fakes.new_array(self.rows)
        self.cells = [cell for row in cells for cell in row]


def _window(fakes: _Fakes, *children: int) -> int:
    window = _stage_window(fakes, children=[])
    fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array(list(children))
    return window


def _read(**budget: int) -> Snapshot:
    return snapshot_macos.build_snapshot(_APP, _req(**budget))


def _tree(snap: Snapshot) -> "list[tuple[int, str]]":
    return [(rec.depth, rec.title or rec.value or rec.role) for rec in snap.elements]


def _visits(fakes: _Fakes) -> "Counter[int]":
    """How many times each element was asked who it is."""
    return Counter(element for element, asked in requests(fakes.ax.calls) if asked == _WHO)


def _held(fakes: _Fakes) -> "dict[int, int]":
    """How many references there are to each thing that is held, and below 0 to an element that was
    let go of too often. The fake app gives the list of an element's actions away each time."""
    held, kind = Counter(fakes.heap.created), fakes.heap.type_of
    held.subtract(fakes.heap.released)
    return {ref: n for ref, n in held.items() if n > 0 or (n < 0 and kind(ref) == _TID_ELEMENT)}


def _asked_of(fakes: _Fakes, element: int) -> "list[tuple[str, ...]]":
    return [asked for one, asked in requests(fakes.ax.calls) if one == element]


def _rows(*names: str, depth: int = 2) -> "list[tuple[int, str]]":
    return [
        line
        for name in names
        for line in (
            (depth, "AXRow"),
            (depth + 1, "AXCell"),
            (depth + 2, name),
            (depth + 1, "AXCell"),
            (depth + 2, f"Delete {name}"),
        )
    ]


class TestACellIsReadInItsRow:
    @pytest.mark.parametrize("given", [_APPKIT, _PAGE])
    @pytest.mark.parametrize("role", ["AXTable", "AXOutline"])
    def test_a_name_in_a_row_is_the_only_one(
        self, fakes: _Fakes, role: str, given: "tuple[str, ...]"
    ):
        people = _List(fakes, role, "Ada", "Bo", "Cy", given=given)
        _window(fakes, people.element)

        snap = _read()

        header = [(2, "Name"), (2, "Action")]
        assert _tree(snap) == [
            (0, "Fixture Window"),
            (1, role),
            *_rows("Ada", "Bo", "Cy"),
            (2, "AXColumn"),
            (2, "AXColumn"),
            *header,
        ]
        assert snap.truncated is False

    def test_a_table_of_a_web_page(self, fakes: _Fakes):
        """Its header is a row and a group, and the group holds the cells of that row."""
        table = _List(fakes, "AXTable", "Ada", "Bo")
        header = _holds(fakes, "AXGroup", *table.cells[:2])
        fakes.ax.attrs[(table.element, "AXChildren")] = fakes.new_array(
            [*table.rows, *table.columns, header]
        )
        _window(fakes, _holds(fakes, "AXWebArea", table.element))

        columns = [(3, "AXColumn"), (3, "AXColumn")]
        assert _tree(_read())[3:] == [
            *_rows("Ada", "Bo", depth=3),
            *columns,
            *[(depth, text) for depth, text in _rows("Ada", depth=2)[1:]],
        ]

    def test_a_column_takes_no_request_more_than_any_other_element(self, fakes: _Fakes):
        people = _List(fakes, "AXTable", "Ada", "Bo", "Cy")
        _window(fakes, people.element)
        _read()

        assert set(_visits(fakes).values()) == {1}
        who, rest, *single = _asked_of(fakes, people.columns[0])
        assert who == _WHO and single == [("actions",), ("settable",)]
        assert rest[:2] == _WHO and set(AX_CHILD_ATTRIBUTES) < set(rest)

    @pytest.mark.parametrize("budget", _BUDGETS[1:])
    def test_the_search_for_a_password_field_past_a_limit(
        self, fakes: _Fakes, budget: "dict[str, int]"
    ):
        """What is not listed is still looked through, each cell of it once."""
        people = _List(fakes, "AXTable", "Ada", "Bo", "Cy", last=_PASSWORD)
        _window(fakes, people.element)

        snap = _read(**budget)

        assert snap.has_secure is True
        assert snap.truncated or snap.depth_truncated
        assert set(_visits(fakes).values()) == {1}
        assert _asked_of(fakes, people.columns[0]) == [_WHO, AX_CHILD_ATTRIBUTES]

    def test_a_row_that_gives_its_cells_in_two_collections(self, fakes: _Fakes):
        """The first row of a Finder folder: one cell is a child, and all of them are in view."""
        people = _List(fakes, "AXTable", "Ada", "Bo")
        first, cells = people.rows[0], people.cells[:2]
        fakes.ax.attrs[(first, "AXChildren")] = fakes.new_array(cells[:1])
        fakes.ax.attrs[(first, "AXVisibleChildren")] = fakes.new_array(cells)
        _window(fakes, people.element)

        assert _tree(_read())[2:14] == [*_rows("Ada", "Bo"), (2, "AXColumn"), (2, "AXColumn")]
        assert set(_visits(fakes).values()) == {1}

    def test_a_cell_that_two_rows_have_stays_in_both(self, fakes: _Fakes):
        people = _List(fakes, "AXTable", "Ada", "Bo")
        shared = people.cells[0]
        fakes.ax.attrs[(people.rows[1], "AXChildren")] = fakes.new_array([shared])
        _window(fakes, people.element)

        assert _tree(_read())[2:10] == [
            *_rows("Ada"),
            *[(2, "AXRow"), (3, "AXCell"), (4, "Ada")],
        ]


class TestWhatOnlyAColumnHas:
    """It is read in the column: it can be nowhere else."""

    @pytest.mark.parametrize("given", [_APPKIT, _PAGE])
    def test_a_button_is_listed_there_once(self, fakes: _Fakes, given: "tuple[str, ...]"):
        people = _List(fakes, "AXTable", "Ada", "Bo", only=_delete("all"), given=given)
        _window(fakes, people.element)

        snap = _read()

        assert _tree(snap)[2:] == [
            *_rows("Ada", "Bo"),
            *[(2, "AXColumn"), (2, "AXColumn"), (3, "AXCell"), (4, "Delete all")],
            *[(2, "Name"), (2, "Action")],
        ]
        assert set(_visits(fakes).values()) == {1}
        assert floors.screenshot_withheld_reason(snap) is None

    @pytest.mark.parametrize("budget", _BUDGETS)
    def test_no_picture_is_taken_of_a_password_field(self, fakes: _Fakes, budget: "dict[str, int]"):
        people = _List(fakes, "AXTable", "Ada", "Bo", only=_PASSWORD)
        _window(fakes, people.element)

        snap = _read(**budget)

        assert snap.has_secure is True
        assert floors.screenshot_withheld_reason(snap) == floors.WITHHELD_SECURE
        assert set(_visits(fakes).values()) == {1}

    def test_two_cells_with_the_same_hash_are_two(self, fakes: _Fakes):
        fakes.cf.CFHash._fn = lambda _element: 7
        people = _List(fakes, "AXTable", "Ada", "Bo", only=_PASSWORD)
        _window(fakes, people.element)

        assert _read().has_secure is True
        assert set(_visits(fakes).values()) == {1}

    def test_a_column_that_can_hold_more_than_is_read_of_it(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        """All that came of it was in rows. What did not come can be a password field."""
        people = _List(fakes, "AXTable", "Ada", "Bo", "Cy", only=_PASSWORD)
        fakes.ax.attrs[(people.columns[1], "AXRows")] = fakes.new_array(
            [*people.cells, people.only]
        )
        _window(fakes, people.element)
        most = len(people.cells) + 1
        for limit, whole in ((most + 1, True), (most, False), (most - 1, False)):
            monkeypatch.setattr(snapshot_macos, "MAX_CHILDREN_PER_NODE", limit)
            snap = _read()
            assert (snap.truncated, snap.has_secure) == (not whole, limit >= most), limit
            assert snap.walk_stop == ("" if whole else walk_stop.CHILDREN)

    def test_an_index_names_the_element_that_the_tree_showed(self, fakes: _Fakes):
        people = _List(fakes, "AXTable", "Ada", "Bo", only=_delete("all"))
        window = _window(fakes, people.element)
        save = _stage_element(fakes, {"role": "AXButton", "title": "Save"})
        fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array([people.element, save])
        shown = {rec.title: rec for rec in _read().elements}
        inside = fakes.heap.payload(fakes.ax.attrs[(people.only, "AXChildren")])

        for title, handle in (("Delete all", *inside), ("Save", save)):
            with snapshot_macos.resolve_element(_APP, shown[title], _req()) as (element, found):
                assert fakes.heap.identity(element) == handle
                assert found == shown[title]

    @pytest.mark.parametrize("budget", _BUDGETS)
    def test_nothing_of_the_list_is_kept(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, budget: "dict[str, int]"
    ):
        """Neither by a whole walk nor by one that breaks off at the column."""
        people = _List(fakes, "AXTable", "Ada", "Bo", only=_delete("all"))
        window = _window(fakes, people.element)
        snapshot_macos._walk(window, _req())  # the lists of actions are gone after it
        before, who = _held(fakes), snapshot_macos._who

        snapshot_macos._walk(window, _req(**budget))
        assert _held(fakes) == before

        def breaks(element: Any) -> "tuple[str, str, bool]":
            if fakes.heap.identity(element) == people.columns[1]:
                raise RuntimeError("broke off")
            return who(element)

        monkeypatch.setattr(snapshot_macos, "_who", breaks)
        with pytest.raises(RuntimeError, match="broke off"):
            snapshot_macos._walk(window, _req(**budget))
        assert _held(fakes) == before


class TestAColumnWithNoRowBeforeIt:
    """Its cells are read in it: nothing that was listed before goes missing."""

    _CELLS = [(3, "AXCell"), (4, "Ada"), (3, "AXCell"), (4, "Bo")]

    def test_a_list_that_gives_no_row(self, fakes: _Fakes):
        people = _List(fakes, "AXTable", "Ada", "Bo")
        del fakes.ax.attrs[(people.element, "AXRows")]
        fakes.ax.attrs[(people.element, "AXChildren")] = fakes.new_array(people.columns)
        _window(fakes, people.element)

        tree = _tree(_read())

        assert tree[1:7] == [(1, "AXTable"), (2, "AXColumn"), *self._CELLS]
        assert tree[7:] == [
            (2, "AXColumn"),
            *[(3, "AXCell"), (4, "Delete Ada"), (3, "AXCell"), (4, "Delete Bo")],
        ]

    def test_a_cell_that_two_columns_have_is_read_in_the_first(self, fakes: _Fakes):
        people = _List(fakes, "AXTable", "Ada", last=_delete("all"))
        del fakes.ax.attrs[(people.element, "AXRows")]
        fakes.ax.attrs[(people.element, "AXChildren")] = fakes.new_array(people.columns)
        _window(fakes, people.element)

        assert _tree(_read())[2:] == [
            *[(2, "AXColumn"), (3, "AXCell"), (4, "Ada"), (3, "AXCell"), (4, "Delete all")],
            *[(2, "AXColumn"), (3, "AXCell"), (4, "Delete Ada")],
        ]

    def test_a_list_around_or_in_another_one(self, fakes: _Fakes):
        """Whether rows were given is told for each list by itself."""
        inner, outer = _List(fakes, "AXTable", "Cy"), _List(fakes, "AXTable", "Ada", "Bo")
        del fakes.ax.attrs[(outer.element, "AXRows")]
        around = _holds(fakes, "AXCell", inner.element)
        fakes.ax.attrs[(outer.element, "AXChildren")] = fakes.new_array([around, outer.columns[0]])
        # And one without rows in a row of this one.
        bare = _List(fakes, "AXTable", "Di")
        del fakes.ax.attrs[(bare.element, "AXRows")]
        fakes.ax.attrs[(bare.element, "AXChildren")] = fakes.new_array(bare.columns[:1])
        fakes.ax.attrs[(inner.cells[0], "AXChildren")] = fakes.new_array([bare.element])
        _window(fakes, outer.element)

        assert _tree(_read())[1:] == [
            (1, "AXTable"),
            (2, "AXCell"),
            (3, "AXTable"),
            (4, "AXRow"),
            (5, "AXCell"),
            *[(6, "AXTable"), (7, "AXColumn"), (8, "AXCell"), (9, "Di")],
            (5, "AXCell"),
            (6, "Delete Cy"),
            *[(4, "AXColumn"), (4, "AXColumn"), (4, "Name"), (4, "Action")],
            (2, "AXColumn"),
            *self._CELLS,
        ]

    def test_a_password_field_in_it(self, fakes: _Fakes):
        people = _List(fakes, "AXTable", "Ada", last=_PASSWORD)
        fakes.ax.attrs[(people.element, "AXRows")] = fakes.new_array([])
        fakes.ax.attrs[(people.element, "AXChildren")] = fakes.new_array(people.columns)
        _window(fakes, people.element)

        assert _read().has_secure is True
        assert _read(max_nodes=3).has_secure is True
