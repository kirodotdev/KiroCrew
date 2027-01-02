"""The macOS walk keeps rows for a container's later children.

The walk is depth-first and stops recording at ``max_nodes``. A window whose first
child is a deep subtree (a long sidebar, a table) would spend every row on it, leaving
the toolbar buttons and the status label after it with no row to address. The walk
holds a row for each of the next :data:`snapshot_macos.SIBLING_ROWS_HELD` children
while it lists an earlier child's subtree.

The ``fakes`` fixture and the staging helpers live in
``computer_use_snapshot_macos_helpers.py``.
"""

from __future__ import annotations

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)

# The fake-framework harness is shared with ``test_computer_use_ffi`` and imported by
# module name, because ``test/`` is not a package (see the helpers module).
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import snapshot_macos

# This file installs the fake frameworks, which replace ctypes.CDLL and find_library,
# so the shared macOS handle caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_HELD = snapshot_macos.SIBLING_ROWS_HELD


def _button(title: str) -> dict:
    return {"role": "AXButton", "title": title, "actions": ["AXPress"]}


def _panel(title: str, items: int) -> dict:
    """A titled group holding *items* buttons: a subtree deeper than the budget."""
    return {
        "role": "AXGroup",
        "title": title,
        "children": [_button(f"{title} {n}") for n in range(1, items + 1)],
    }


def _titles(snap) -> list[str]:
    return [rec.title for rec in snap.elements]


def _unheld(fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, **kw):
    """The same window walked with no row held, as the walk read it before."""
    monkeypatch.setattr(snapshot_macos, "SIBLING_ROWS_HELD", 0)
    try:
        return snapshot_macos.build_snapshot(_APP, _req(**kw))
    finally:
        monkeypatch.setattr(snapshot_macos, "SIBLING_ROWS_HELD", _HELD)


class TestLaterSiblingsKeepTheirRows:
    def _stage(self, fakes: _Fakes) -> None:
        later = [_button("Save")] + [_button(f"Delete {n}") for n in range(1, 6)]
        later.append({"role": "AXStaticText", "title": "status"})
        sidebar = _panel("Item", 300)
        # A password field past the cut: the walk must still see it.
        sidebar["children"].append({"role": "AXTextField", "subrole": "AXSecureTextField"})
        _stage_window(fakes, children=[sidebar, *later])

    def test_the_controls_after_a_deep_first_subtree_are_listed(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        self._stage(fakes)
        before = _unheld(fakes, monkeypatch, max_nodes=200)
        assert "Save" not in _titles(before), "the fixture no longer fills the budget"

        snap = snapshot_macos.build_snapshot(_APP, _req(max_nodes=200))

        titles = _titles(snap)
        later = ["Save"] + [f"Delete {n}" for n in range(1, 6)] + ["status"]
        assert titles[-len(later) :] == later
        assert len(titles) == 200
        assert titles[:3] == ["Fixture Window", "Item", "Item 1"]
        assert snap.truncated is True
        assert snap.has_secure is True

    def test_the_lookup_numbers_with_the_same_holds(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ):
        self._stage(fakes)
        req = _req(max_nodes=200)
        snap = snapshot_macos.build_snapshot(_APP, req)
        shown = next(rec for rec in snap.elements if rec.title == "Delete 3")
        unheld = _unheld(fakes, monkeypatch, max_nodes=200)
        assert _titles(unheld)[shown.index] != "Delete 3", "the index would name another row unheld"

        with snapshot_macos.resolve_element(_APP, shown, req) as (element, found):
            assert element is not None
            assert found is not None and found.title == "Delete 3" and found.index == shown.index

    @pytest.mark.parametrize("past", [0, 3, 40])
    @pytest.mark.parametrize("title", ["Item", "Item 190", "Save", "status"])
    def test_the_lookup_meets_the_rows_that_the_reading_has(
        self, fakes: _Fakes, title: str, past: int
    ):
        """Up to *past* behind the element, also those held for what follows a spent budget."""
        self._stage(fakes)
        req, met = _req(max_nodes=200), []
        snap = snapshot_macos.build_snapshot(_APP, req)
        shown = next(rec for rec in snap.elements if rec.title == title)

        with snapshot_macos.resolve_element(_APP, shown, req, past=past, met=met) as (element, _):
            assert element is not None

        assert [rec.title for rec in met] == _titles(snap)[: shown.index + past + 1]

    def test_the_lookup_ends_with_the_report(self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch):
        """It visits nothing behind the last row, however many it may go past the element."""
        later = [_button(f"C{n}") for n in range(1, _HELD + 9)]
        _stage_window(fakes, children=[_panel("Panel", 300), *later])
        req, walk = _req(max_nodes=60), snapshot_macos._walk
        last = snapshot_macos.build_snapshot(_APP, req).elements[-1]
        visited: list[int] = []

        def counted(*args, **kwargs):
            out = walk(*args, **kwargs)
            visited.append(out[1].visited)
            return out

        monkeypatch.setattr(snapshot_macos, "_walk", counted)
        for past in (0, 40):
            with snapshot_macos.resolve_element(_APP, last, req, past=past) as (element, _):
                assert element is not None
        assert last.title == f"C{_HELD}" and visited[0] == visited[1]


class TestTheHoldRollsForward:
    """Each listed child holds rows for the next ``SIBLING_ROWS_HELD`` children."""

    @pytest.mark.parametrize(
        "container",
        [
            _panel("Panel", 300),
            {"role": "AXGroup", "children": [_button(f"Inner {n}") for n in range(1, 301)]},
        ],
        ids=["listed", "elided"],
    )
    def test_the_children_after_a_deep_container_at_position_5(
        self, fakes: _Fakes, container: dict
    ):
        before = [_button(f"B{n}") for n in range(1, 6)]
        after = [_button(f"C{n}") for n in range(1, 26)]
        _stage_window(fakes, children=[*before, container, *after])

        snap = snapshot_macos.build_snapshot(_APP, _req(max_nodes=60))

        titles = _titles(snap)
        assert titles[:6] == ["Fixture Window"] + [f"B{n}" for n in range(1, 6)]
        assert [t for t in titles if t.startswith("C")] == [f"C{n}" for n in range(1, _HELD + 1)]
        assert len(titles) == 60

    def test_the_first_child_is_listed_before_rows_are_held(self, fakes: _Fakes):
        """With less room than the hold, the first child still takes its row."""
        _stage_window(fakes, children=[_panel("A", 2), *[_button(f"B{n}") for n in range(1, 21)]])

        snap = snapshot_macos.build_snapshot(_APP, _req(max_nodes=5))

        assert _titles(snap) == ["Fixture Window", "A", "B1", "B2", "B3"]


class TestATreeThatFitsReadsAsBefore:
    def test_at_exactly_the_budget(self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch):
        """A tight fit, with an elided wrapper among the held children and a list past the depth."""
        deep = {"role": "AXGroup", "title": "Deep", "children": [_panel("Past", 20)]}
        wrapper = {"role": "AXGroup", "children": [_button("Wrapped 1"), _button("Wrapped 2")]}
        _stage_window(
            fakes,
            children=[
                _panel("Panel", 30),
                deep,
                wrapper,
                *[_button(f"C{n}") for n in range(1, 21)],
            ],
        )
        before = _unheld(fakes, monkeypatch, max_nodes=10_000, max_depth=2)
        fits = len(before.elements)
        assert not before.truncated and "Past 1" not in _titles(before)

        snap = snapshot_macos.build_snapshot(_APP, _req(max_nodes=fits, max_depth=2))
        unheld = _unheld(fakes, monkeypatch, max_nodes=fits, max_depth=2)

        assert snap.elements == unheld.elements == before.elements
        assert snap.truncated is False and snap.depth_truncated is True


class TestATablesRowsAreNotHeldForEachOther:
    def test_every_listed_row_has_its_cell(self, fakes: _Fakes):
        rows = [
            {"role": "AXRow", "children": [{"role": "AXCell", "title": f"cell {n}"}]}
            for n in range(1, 51)
        ]
        _stage_window(
            fakes, children=[{"role": "AXTable", "title": "Files", "rows": rows}, _button("Save")]
        )

        snap = snapshot_macos.build_snapshot(_APP, _req(max_nodes=31))

        roles = [rec.role for rec in snap.elements]
        assert roles.count("AXRow") == roles.count("AXCell") == 14
        assert _titles(snap)[-1] == "Save"
