"""A single macOS click by element selects a row or cell instead of opening it.

``MacOSBackend._click_accessibility`` asks ``ax_select_macos.routes`` first: a left
single click on an ``AXRow`` or ``AXCell`` that offers no ``AXPress`` and whose
``AXSelected`` is settable is one ``AXSelected`` write, read back through the element,
where the press ladder's ``AXOpen`` would have opened a Finder row. Everything else
(a double or right click, a row that offers ``AXPress``, a row on a web page) keeps the
ladder. A click the route cannot decide (its settable state or its surface unread) is
refused with nothing sent, and only a list that holds the row alone reads confirmed.
The fake frameworks drive it on every host; the fake's ``AXUIElementSetAttributeValue``
stores nothing unless ``_takes_selection`` makes the row take the write.
"""

from __future__ import annotations

import collections
import importlib
from types import ModuleType
from typing import Callable

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import (
    disabled_target,
    effect,
    macos_driver,
    macos_ffi,
    set_value_macos,
    snapshot_macos,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    MOUSE_BUTTON_RIGHT,
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    ClickRequest,
    DriverResult,
    EffectFact,
    ElementRec,
)
from kiro_crew.testing.clock import ManualClock

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see the helpers module).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_CLICK = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
#: What a Finder list-view row advertises: no AXPress, and an AXOpen that opens the file.
_FINDER_ROW_ACTIONS = ("AXShowMenu", "AXOpen")


@pytest.fixture(name="select")
def select_fixture() -> ModuleType:
    """The route's owner, imported here so a missing module fails one test only."""
    return importlib.import_module("kiro_crew.computer_use.ax_select_macos")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """One manual clock behind the write's timing, the rereads and the read budget.

    The route's owner is reached through the driver that imports it, so a driver
    without the route still runs every click test, on the ladder.
    """
    clock = ManualClock()
    route = getattr(macos_driver, "ax_select_macos", None)
    for module in (macos_ffi, effect, set_value_macos, route):
        if module is not None:
            clock.install(monkeypatch, module)
    return clock


class _Row:
    """A row staged in a container in a window: the handles and the walked record."""

    def __init__(
        self,
        fakes: _Fakes,
        *,
        role: str = "AXRow",
        actions: "tuple[str, ...]" = _FINDER_ROW_ACTIONS,
        selected: "bool | None" = False,
        settable: bool = True,
        container_role: str = "AXOutline",
        web: bool = False,
    ) -> None:
        self.fakes = fakes
        self.handle = fakes.new_element()
        self.container = fakes.new_element()
        spec: dict = {"handle": self.handle, "role": role, "title": "report.pdf"}
        spec["actions"] = list(actions)
        if selected is not None:
            spec["selected"] = selected
        if role == "AXCell":
            # A cell sits in a row, which sits in the container.
            self.row = fakes.new_element()
            holder = {"handle": self.row, "role": "AXRow", "children": [spec]}
            fakes.ax.attrs[(self.handle, "AXParent")] = self.row
            fakes.ax.attrs[(self.row, "AXParent")] = self.container
        else:
            holder = spec
            fakes.ax.attrs[(self.handle, "AXParent")] = self.container
        outer = {"handle": self.container, "role": container_role, "rows": [holder]}
        if web:
            area = fakes.new_element()
            self.window = _stage_window(
                fakes, children=[{"handle": area, "role": "AXWebArea", "children": [outer]}]
            )
            fakes.ax.attrs[(self.container, "AXParent")] = area
            fakes.ax.attrs[(area, "AXParent")] = self.window
        else:
            self.window = _stage_window(fakes, children=[outer])
            fakes.ax.attrs[(self.container, "AXParent")] = self.window
        if settable:
            fakes.ax.settable[(self.handle, "AXSelected")] = True
        snap = snapshot_macos.build_snapshot(_APP, _req())
        self.rec: ElementRec = next(r for r in snap.elements if r.role == role)

    def selection(self, attribute: str, *handles: int) -> None:
        """Stage the container's list of selected items."""
        self.fakes.ax.attrs[(self.container, attribute)] = self.fakes.new_array(list(handles))


def _takes_selection(fakes: _Fakes, handle: int, *, after_reads: int = 0) -> None:
    """Make an ``AXSelected`` write on *handle* land, seen from the next read on or later."""
    ax = fakes.ax
    pending: list[int] = []
    original_set, original_copy = ax._set_attr, ax._copy_attr

    def set_attr(elem, key, value):
        err = original_set(elem, key, value)
        if (ax._id(elem), ax.heap.payload(key)) == (handle, "AXSelected") and err == 0:
            pending[:] = [after_reads]
        return err

    def copy_attr(elem, key, out_ref):
        if pending and (ax._id(elem), ax.heap.payload(key)) == (handle, "AXSelected"):
            if pending[0] == 0:
                ax.attrs[(handle, "AXSelected")] = fakes.new_bool(True)
                pending.clear()
            else:
                pending[0] -= 1
        return original_copy(elem, key, out_ref)

    ax.AXUIElementSetAttributeValue._fn = set_attr
    ax.AXUIElementCopyAttributeValue._fn = copy_attr


def _narrows_on_write(fakes: _Fakes, row: _Row) -> None:
    """Make an ``AXSelected`` write on *row* leave its container listing it alone.

    An outline does this: writing ``AXSelected`` on a row of a multiple selection makes
    that row the whole selection.
    """
    ax = fakes.ax
    original_set = ax.AXUIElementSetAttributeValue._fn

    def set_attr(elem, key, value):
        err = original_set(elem, key, value)
        if (ax._id(elem), ax.heap.payload(key)) == (row.handle, "AXSelected") and err == 0:
            row.selection("AXSelectedRows", row.handle)
        return err

    ax.AXUIElementSetAttributeValue._fn = set_attr


def _performed(fakes: _Fakes) -> list:
    return [args[1] for (name, args) in fakes.ax.calls if name == "AXUIElementPerformAction"]


def _selection_writes(fakes: _Fakes) -> list:
    return [
        args[0]
        for (name, args) in fakes.ax.calls
        if name == "AXUIElementSetAttributeValue" and args[1] == "AXSelected"
    ]


def _click(fakes: _Fakes, rec: ElementRec, request: ClickRequest = _CLICK) -> DriverResult:
    """One click with a leak check: no reference it minted may stay live."""
    live_before = collections.Counter(fakes.heap.live)
    result = macos_driver.MacOSBackend().click(_APP, rec, request)
    staged = {v for v in fakes.ax.attrs.values() if isinstance(v, int) and v > 0}
    leaked = collections.Counter(h for h in fakes.heap.live if h not in staged) - live_before
    assert not leaked, f"references left unreleased: {sorted(leaked)}"
    return result


class TestASingleClickSelects:
    def test_a_finder_row_is_selected_and_not_opened(self, fakes: _Fakes, clock: ManualClock):
        row = _Row(fakes)
        row.selection("AXSelectedRows", row.handle)
        _takes_selection(fakes, row.handle)
        result = _click(fakes, row.rec)
        assert result.ok is True
        assert result.text == f"selected element {row.rec.index}"
        assert result.effect == EffectFact(readback=READBACK_MATCHED, same_handle=True)
        assert effect.resolve(result.effect)[0] == effect.CONFIRMED
        assert _performed(fakes) == [], "AXOpen would have opened the file"
        assert _selection_writes(fakes) == [row.handle]
        assert clock.sleeps == ()

    def test_a_cell_is_selected_and_its_table_lists_it(self, fakes: _Fakes, clock: ManualClock):
        cell = _Row(fakes, role="AXCell", actions=(), container_role="AXTable")
        cell.selection("AXSelectedCells", cell.handle)
        _takes_selection(fakes, cell.handle)
        result = _click(fakes, cell.rec)
        assert result.ok is True
        assert result.text == f"selected element {cell.rec.index}"
        assert _performed(fakes) == []

    def test_a_row_selected_later_is_caught_by_the_rereads(self, fakes: _Fakes, clock: ManualClock):
        row = _Row(fakes)
        row.selection("AXSelectedRows", row.handle)
        _takes_selection(fakes, row.handle, after_reads=2)
        result = _click(fakes, row.rec)
        assert result.effect is not None and result.effect.readback == READBACK_MATCHED
        assert clock.sleeps == (effect.REREAD_INTERVAL_SECS,) * 2

    def test_a_row_already_selected_reads_as_before(self, fakes: _Fakes, clock: ManualClock):
        row = _Row(fakes, selected=True)
        row.selection("AXSelectedRows", row.handle)
        result = _click(fakes, row.rec)
        assert result.ok is True
        assert result.effect == EffectFact(readback=READBACK_UNCHANGED, same_handle=True)
        assert effect.resolve(result.effect)[0] == effect.NO_CHANGE_SEEN
        assert _performed(fakes) == []

    @pytest.mark.parametrize("selected_before", [False, True])
    def test_other_selected_items_are_named_and_never_confirmed(
        self, fakes: _Fakes, clock: ManualClock, selected_before: bool
    ):
        """A write that added the row to a selection did not make it the selection, as
        a pointer click would: a confirmed line there would send the next step (a
        delete, a move) to every item in the list. Nor is it unchanged when the row
        was selected already: two reads of at most two entries cannot show that the
        other items are the same ones."""
        row = _Row(fakes, selected=selected_before)
        other = fakes.new_element()
        row.selection("AXSelectedRows", other, row.handle)
        _takes_selection(fakes, row.handle)
        result = _click(fakes, row.rec)
        assert result.ok is True
        assert result.text == (
            f"selected element {row.rec.index}; other items in its list are selected too"
        )
        assert effect.resolve(result.effect)[0] != effect.CONFIRMED
        assert result.effect == EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True)

    @pytest.mark.parametrize("listed_before", ["with another item", "unreadable"])
    def test_a_selected_row_its_list_narrows_to_is_confirmed_and_not_unchanged(
        self, fakes: _Fakes, clock: ManualClock, listed_before: str
    ):
        """Rows 1 and 2 selected and a click on row 1: the outline makes row 1 the
        whole selection, which is the change a pointer click makes. A list that could
        not be read before the write cannot show that nothing changed either."""
        row = _Row(fakes, selected=True)
        if listed_before == "with another item":
            row.selection("AXSelectedRows", fakes.new_element(), row.handle)
        _narrows_on_write(fakes, row)
        result = _click(fakes, row.rec)
        assert result.ok is True
        assert result.text == f"selected element {row.rec.index}"
        assert result.effect == EffectFact(readback=READBACK_MATCHED, same_handle=True)
        assert effect.resolve(result.effect)[0] == effect.CONFIRMED
        assert _performed(fakes) == []
        assert _selection_writes(fakes) == [row.handle]

    @pytest.mark.parametrize("staged", ["unreadable", "empty", "not an array", "not elements"])
    def test_a_list_that_cannot_show_the_row_alone_is_not_confirmed(
        self, fakes: _Fakes, clock: ManualClock, staged: str
    ):
        """The clause is said only on evidence, and so is the confirm: a list that cannot
        be read, or does not list the row alone, leaves the selection unproven."""
        row = _Row(fakes)
        if staged == "empty":
            row.selection("AXSelectedRows")
        elif staged == "not an array":
            fakes.ax.attrs[(row.container, "AXSelectedRows")] = fakes.new_string("x")
        elif staged == "not elements":
            listed = [row.handle, fakes.new_string("x")]
            fakes.ax.attrs[(row.container, "AXSelectedRows")] = fakes.new_array(listed)
        _takes_selection(fakes, row.handle)
        result = _click(fakes, row.rec)
        assert result.text == f"selected element {row.rec.index}"
        assert result.effect == EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True)

    def test_a_container_past_the_hop_bound_is_not_read(
        self, fakes: _Fakes, clock: ManualClock, select: ModuleType
    ):
        """A row two groups below its outline names no selection list it is not in."""
        row = _Row(fakes, container_role="AXGroup")
        group, outline = fakes.new_element(), fakes.new_element()
        fakes.ax.attrs[(group, "AXRole")] = fakes.new_string("AXGroup")
        fakes.ax.attrs[(outline, "AXRole")] = fakes.new_string("AXOutline")
        fakes.ax.attrs[(row.container, "AXParent")] = group
        fakes.ax.attrs[(group, "AXParent")] = outline
        fakes.ax.attrs[(outline, "AXParent")] = row.window
        fakes.ax.attrs[(outline, "AXSelectedRows")] = fakes.new_array([fakes.new_element()])
        _takes_selection(fakes, row.handle)
        assert select.CONTAINER_HOPS == 2
        result = _click(fakes, row.rec)
        assert result.text == f"selected element {row.rec.index}"
        assert result.effect == EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True)


class TestASelectionThatDoesNotTakeRefuses:
    def test_a_row_that_stays_unselected_refuses(
        self, fakes: _Fakes, clock: ManualClock, select: ModuleType
    ):
        row = _Row(fakes)
        result = _click(fakes, row.rec)
        assert result.ok is False
        assert result.text == select.ERR_SELECT_NOT_APPLIED.format(index=row.rec.index)
        assert _performed(fakes) == [], "nothing is sent in the selection's place"
        assert clock.sleeps == (effect.REREAD_INTERVAL_SECS,) * effect.REREAD_COUNT

    def test_a_write_error_refuses_and_sends_nothing_else(
        self, fakes: _Fakes, clock: ManualClock, select: ModuleType
    ):
        row = _Row(fakes)
        fakes.ax.set_results[(row.handle, "AXSelected")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        result = _click(fakes, row.rec)
        assert result.ok is False
        assert result.text == select.ERR_SELECT_REFUSED.format(
            index=row.rec.index, err=macos_ffi.AX_ERR_CANNOT_COMPLETE
        )
        assert _performed(fakes) == []

    @pytest.mark.parametrize(
        "name", ["ERR_SELECT_NOT_APPLIED", "ERR_SELECT_REFUSED", "ERR_SELECT_UNREAD"]
    )
    def test_each_refusal_names_both_other_routes(self, select: ModuleType, name: str):
        text = getattr(select, name)
        assert "click_count 2" in text and "computer_perform_action" in text

    def test_only_the_refusal_with_a_readback_says_nothing_changed(self, select: ModuleType):
        """A write that came back with an error read nothing back, so it cannot say the
        row is as it was; the one that reread the row still unselected can."""
        assert "nothing changed" in select.ERR_SELECT_NOT_APPLIED
        assert "nothing changed" not in select.ERR_SELECT_REFUSED
        assert "nothing else was sent" in select.ERR_SELECT_REFUSED
        assert "nothing changed" not in select.ERR_SELECT_UNREAD
        assert "nothing was sent" in select.ERR_SELECT_UNREAD

    def test_a_row_that_reports_disabled_now_is_refused_before_the_write(
        self, fakes: _Fakes, clock: ManualClock, select: ModuleType
    ):
        """The walk saw it enabled; the live read before the write says disabled, as it
        does before a press, and nothing is written."""
        row = _Row(fakes)
        _takes_selection(fakes, row.handle)
        fakes.ax.attrs[(row.handle, "AXEnabled")] = fakes.new_bool(False)
        result = _click(fakes, row.rec)
        assert result.ok is False
        assert result.text == disabled_target.refusal(_APP, row.rec, select.SELECT_ACTION).text
        assert _performed(fakes) == [] and _selection_writes(fakes) == []


class TestAnUnprovenSelectionStaysOk:
    def test_a_write_with_no_answer_is_timed_out(self, fakes: _Fakes, clock: ManualClock):
        row = _Row(fakes)
        original = fakes.ax.AXUIElementSetAttributeValue._fn

        def slow_set(elem, key, value):
            original(elem, key, value)
            clock.advance(macos_ffi.AX_TIMED_OUT_AFTER_SECS)
            return macos_ffi.AX_ERR_CANNOT_COMPLETE

        fakes.ax.AXUIElementSetAttributeValue._fn = slow_set
        result = _click(fakes, row.rec)
        assert result.ok is True
        assert result.effect == effect.TIMED_OUT
        assert result.text == f"sent the selection to element {row.rec.index}"
        assert _performed(fakes) == [], "a second action could repeat one the app took"
        assert clock.sleeps == ()

    def test_the_write_goes_out_under_the_rows_own_timeout(self, fakes: _Fakes, clock: ManualClock):
        """The row was read out of the tree, so it does not carry the app element's
        timeout: without its own, a hung app holds the worker for the process default."""
        row = _Row(fakes)
        _takes_selection(fakes, row.handle)
        _click(fakes, row.rec)
        calls = fakes.ax.calls
        write = next(
            i
            for i, (name, args) in enumerate(calls)
            if name == "AXUIElementSetAttributeValue" and args[1] == "AXSelected"
        )
        timeouts = [
            args
            for (name, args) in calls[:write]
            if name == "AXUIElementSetMessagingTimeout"
            and fakes.heap.identity(args[0]) == row.handle
        ]
        assert timeouts and timeouts[-1][1] == pytest.approx(macos_ffi.AX_MESSAGING_TIMEOUT_SECS)

    def test_an_unreadable_state_before_reads_nothing_after(
        self, fakes: _Fakes, clock: ManualClock
    ):
        row = _Row(fakes, selected=None)
        result = _click(fakes, row.rec)
        assert result.ok is True
        assert result.effect == EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True)
        assert result.text == f"sent the selection to element {row.rec.index}"
        assert _selection_writes(fakes) == [row.handle], "the write itself is never skipped"
        assert _reads_after_the_write(fakes, row.handle) == 0

    def test_a_row_that_answers_unselected_after_reading_selected_is_not_refused(
        self, fakes: _Fakes, clock: ManualClock
    ):
        row = _Row(fakes, selected=True)
        original = fakes.ax.AXUIElementSetAttributeValue._fn

        def clearing_set(elem, key, value):
            fakes.ax.attrs[(row.handle, "AXSelected")] = fakes.new_bool(False)
            return original(elem, key, value)

        fakes.ax.AXUIElementSetAttributeValue._fn = clearing_set
        result = _click(fakes, row.rec)
        assert result.ok is True
        assert result.effect == EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True)

    def test_a_hung_app_ends_the_reads_at_the_budget(self, fakes: _Fakes, clock: ManualClock):
        row = _Row(fakes)
        original = fakes.ax.AXUIElementCopyAttributeValue._fn

        def slow_copy(elem, key, out_ref):
            if fakes.heap.payload(key) == "AXSelected":
                clock.advance(set_value_macos.READBACK_BUDGET_SECS)
            return original(elem, key, out_ref)

        fakes.ax.AXUIElementCopyAttributeValue._fn = slow_copy
        result = _click(fakes, row.rec)
        assert result.ok is True
        assert result.effect is not None and result.effect.readback == READBACK_INCONCLUSIVE
        assert _reads_after_the_write(fakes, row.handle) == 0


def _reads_after_the_write(fakes: _Fakes, handle: int) -> int:
    """``AXSelected`` reads of *handle* after its write (the walks read it too)."""
    calls = fakes.ax.calls
    write = next(
        i
        for i, (name, args) in enumerate(calls)
        if name == "AXUIElementSetAttributeValue" and args[:2] == (handle, "AXSelected")
    )
    return sum(
        1
        for name, args in calls[write:]
        if name == "AXUIElementCopyAttributeValue" and args == (handle, "AXSelected")
    )


_LADDER_CASES: dict[str, "Callable[[_Fakes], tuple[_Row, ClickRequest]]"] = {
    "a double click": lambda f: (_Row(f), ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, count=2)),
    "a row that offers AXPress": lambda f: (_Row(f, actions=("AXPress",)), _CLICK),
    "a row whose AXSelected cannot be written": lambda f: (_Row(f, settable=False), _CLICK),
    "a row on a web page": lambda f: (_Row(f, web=True), _CLICK),
    "a button": lambda f: (_Row(f, role="AXButton", actions=("AXOpen",)), _CLICK),
}


class TestEveryOtherClickKeepsTheLadder:
    @pytest.mark.parametrize("case", sorted(_LADDER_CASES))
    def test_the_ladder_runs_and_nothing_is_selected(
        self, fakes: _Fakes, clock: ManualClock, case: str
    ):
        row, request = _LADDER_CASES[case](fakes)
        result = _click(fakes, row.rec, request)
        assert result.ok is True
        assert _performed(fakes), "the press ladder sent an action"
        assert _selection_writes(fakes) == []

    def test_a_right_click_opens_the_menu(self, fakes: _Fakes, clock: ManualClock):
        row = _Row(fakes)
        request = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_RIGHT)
        result = _click(fakes, row.rec, request)
        assert result.ok is True
        assert _performed(fakes) == ["AXShowMenu"]
        assert _selection_writes(fakes) == []

    @pytest.mark.parametrize("unread", ["the surface", "the settable state"])
    def test_a_click_the_route_cannot_decide_refuses_and_sends_nothing(
        self, fakes: _Fakes, clock: ManualClock, select: ModuleType, unread: str
    ):
        """The ladder's AXOpen would open the row, a different action from the click, so
        a click that may be a selection is refused rather than handed to it."""
        row = _Row(fakes)
        if unread == "the surface":
            del fakes.ax.attrs[(row.container, "AXParent")]
        else:
            fakes.ax.settable_errors[(row.handle, "AXSelected")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        result = _click(fakes, row.rec)
        assert result.ok is False
        assert result.text == select.ERR_SELECT_UNREAD.format(index=row.rec.index)
        assert _performed(fakes) == []
        assert _selection_writes(fakes) == []

    def test_a_row_that_does_not_carry_AXSelected_keeps_the_ladder(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """Unsupported is an answer, not a failed read: the row has no selection to write."""
        row = _Row(fakes)
        fakes.ax.settable_errors[(row.handle, "AXSelected")] = (
            macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED
        )
        result = _click(fakes, row.rec)
        assert result.ok is True
        assert _performed(fakes) == ["AXOpen"]
        assert _selection_writes(fakes) == []

    def test_only_a_routed_role_pays_for_the_settable_read(self, fakes: _Fakes):
        row = _Row(fakes, role="AXButton", actions=("AXOpen",))
        _click(fakes, row.rec)
        settable_reads = [
            args
            for (name, args) in fakes.ax.calls
            if name == "AXUIElementIsAttributeSettable" and args[1] == "AXSelected"
        ]
        assert settable_reads == []


def test_the_click_hands_its_count_to_the_route(fakes: _Fakes, clock: ManualClock):
    """``click`` passes ``req.count`` on; a double click on a Finder row opens it."""
    row = _Row(fakes)
    request = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, count=2)
    assert _click(fakes, row.rec, request).ok is True
    assert _performed(fakes) == ["AXOpen"]
