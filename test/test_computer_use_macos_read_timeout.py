"""Every macOS accessibility read is bounded, and the first timeout ends the call.

The messaging timeout belongs to the element object it is set on. Only the application
element had one, so every element read out of the tree answered on the process default,
and an app that stopped answering cost that default on each of about five reads per
node until the walk's own time limit ran out. What these tests pin:

* every element that enters the process (the window list, children, a parent, the
  focused element) gets ``AX_MESSAGING_TIMEOUT_SECS`` before its first read, the fixed
  value and never the time a walk has left;
* one classifier decides what a timeout is: ``-25204`` that took at least half of it;
* inside one snapshot or one lookup, the first timeout makes every later read answer
  unreadable without an AX call, the walk ends cut by time with the half-read node left
  out, no screenshot is allowed, and no opt-in retry runs; a lookup it cut refuses as
  not responding, not as an element gone from the index;
* a fast ``-25204`` is the app's own answer and stops nothing;
* the scope is per call and per thread.

Time is a manual clock at the modules' own ``time`` bindings: a read that "takes" two
seconds advances it, so nothing sleeps.
"""

from __future__ import annotations

import threading

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _addr, _FakeFn, _Fakes, bound_before_read

from kiro_crew.computer_use import (
    chromium_page_macos,
    macos_ffi,
    macos_ffi_ax,
    scroll_bar_macos,
    snapshot_macos,
    stuck_windows,
    walk_stop,
)
from kiro_crew.computer_use.types import ComputerUseError, ElementRec
from kiro_crew.testing.clock import ManualClock

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_TIMEOUT = macos_ffi.AX_MESSAGING_TIMEOUT_SECS


@pytest.fixture(name="clock")
def clock_fixture(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(monotonic_start=500.0)
    clock.install(monkeypatch, macos_ffi_ax)
    clock.install(monkeypatch, snapshot_macos)
    monkeypatch.setattr(chromium_page_macos, "browser_process", lambda pid: (pid, "start-1"))
    return clock


def _stall(fakes: _Fakes, clock: ManualClock, handle: int, *, secs: float) -> None:
    """Make every read of *handle* take *secs* and answer ``-25204``."""
    real = fakes.ax.AXUIElementCopyAttributeValue

    def copy(elem, key, out):
        if fakes.heap.identity(elem) == handle:
            fakes.ax.calls.append(("stalled read", (handle, fakes.heap.payload(key))))
            clock.advance(secs)
            return macos_ffi.AX_ERR_CANNOT_COMPLETE
        return real(elem, key, out)

    fakes.ax.AXUIElementCopyAttributeValue = _FakeFn(copy)


def _stall_attribute(fakes: _Fakes, clock: ManualClock, handle: int, attribute: str) -> None:
    """Make only *attribute* on *handle* time out."""
    real = fakes.ax.AXUIElementCopyAttributeValue

    def copy(elem, key, out):
        if fakes.heap.identity(elem) == handle and fakes.heap.payload(key) == attribute:
            fakes.ax.calls.append(("stalled read", (handle, attribute)))
            clock.advance(_TIMEOUT)
            return macos_ffi.AX_ERR_CANNOT_COMPLETE
        return real(elem, key, out)

    fakes.ax.AXUIElementCopyAttributeValue = _FakeFn(copy)


def _timeouts(fakes: _Fakes) -> dict[int, list[float]]:
    out: dict[int, list[float]] = {}
    for name, args in fakes.ax.calls:
        if name == "AXUIElementSetMessagingTimeout":
            out.setdefault(args[0], []).append(args[1])
    return out


def _buttons(n: int) -> list[dict]:
    return [{"role": "AXButton", "title": f"b{i}"} for i in range(n)]


class TestTheClassifier:
    def test_a_slow_cannot_complete_is_a_timeout(self):
        assert macos_ffi.ax_timed_out(macos_ffi.AX_ERR_CANNOT_COMPLETE, _TIMEOUT / 2)

    def test_a_fast_cannot_complete_is_the_apps_answer(self):
        assert not macos_ffi.ax_timed_out(macos_ffi.AX_ERR_CANNOT_COMPLETE, _TIMEOUT / 2 - 0.01)

    def test_another_code_is_never_a_timeout(self):
        assert not macos_ffi.ax_timed_out(macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED, _TIMEOUT * 3)


class TestEveryElementIsBounded:
    def test_the_window_and_every_child_get_the_fixed_timeout(
        self, fakes: _Fakes, clock: ManualClock
    ):
        window = _stage_window(fakes, children=_buttons(30))
        kids = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])

        snapshot_macos.build_snapshot(_APP, _req())

        bounded = _timeouts(fakes)
        for handle in [window, *kids]:
            assert bounded.get(handle) == [_TIMEOUT]
        assert {secs for values in bounded.values() for secs in values} == {_TIMEOUT}

    def test_a_parent_gets_the_timeout(self, fakes: _Fakes, clock: ManualClock):
        child = fakes.new_element()
        parent = fakes.new_element()
        fakes.ax.attrs[(child, "AXParent")] = parent

        found = macos_ffi.ax_parent(child)

        assert fakes.heap.identity(found) == parent
        assert _timeouts(fakes).get(_addr(found)) == [_TIMEOUT]
        macos_ffi.release_all([found])

    def test_a_scroll_bar_named_by_its_scroll_area_gets_the_timeout(
        self, fakes: _Fakes, clock: ManualClock
    ):
        area = fakes.new_element()
        bar = fakes.new_element()
        fakes.ax.attrs[(area, "AXRole")] = fakes.new_string("AXScrollArea")
        fakes.ax.attrs[(area, "AXVerticalScrollBar")] = bar

        found = scroll_bar_macos.bar_for(area, "down")

        assert fakes.heap.identity(found) == bar
        assert _timeouts(fakes).get(_addr(found)) == [_TIMEOUT]
        macos_ffi.release_all([found])

    def test_the_focused_element_gets_the_timeout(self, fakes: _Fakes, clock: ManualClock):
        _stage_window(fakes, children=_buttons(30))
        focused = fakes.new_element()
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = focused

        with snapshot_macos._focused_element(_H_ELEMENT) as ref:
            assert fakes.heap.identity(ref) == focused
            assert _timeouts(fakes).get(_addr(ref)) == [_TIMEOUT]

    def test_what_a_hit_test_gives_has_it_before_its_window_is_read(self, fakes: _Fakes):
        element = fakes.hit.stage(10.0, 20.0, 77, window_id=5)
        fakes.hit.enable_window_ids()
        window = fakes.ax.attrs[(element, "AXWindow")]
        found = macos_ffi_ax.ax_app_element_at(_H_ELEMENT, 10.0, 20.0, 5)
        assert fakes.heap.identity(found) == element
        assert bound_before_read(fakes) == {element, window}
        macos_ffi.release_all([found])


class TestTheFirstTimeoutEndsTheSnapshot:
    def _window(self, fakes: _Fakes, clock: ManualClock) -> tuple[int, int]:
        window = _stage_window(fakes, children=_buttons(30))
        kids = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
        _stall(fakes, clock, kids[3], secs=_TIMEOUT)
        return window, kids[3]

    def test_no_read_is_sent_after_it(self, fakes: _Fakes, clock: ManualClock):
        _, stalled = self._window(fakes, clock)

        snapshot_macos.build_snapshot(_APP, _req())

        stalls = [i for i, (name, _) in enumerate(fakes.ax.calls) if name == "stalled read"]
        assert len(stalls) == 1
        rest = fakes.ax.calls[stalls[0] + 1 :]
        later = [name for name, _ in rest]
        read = [args[1] for name, args in rest if name == "AXUIElementCopyAttributeValue"]
        assert read == ["AXRole", "AXTitle"], "only what decides whether the tree may be shown"
        assert "AXUIElementCopyActionNames" not in later
        assert "AXUIElementIsAttributeSettable" not in later

    def test_the_walk_is_cut_by_time_without_the_half_read_node(
        self, fakes: _Fakes, clock: ManualClock
    ):
        self._window(fakes, clock)

        snap = snapshot_macos.build_snapshot(_APP, _req())

        assert [r.title for r in snap.elements if r.role == "AXButton"] == ["b0", "b1", "b2"]
        assert snap.truncated is True
        assert snap.walk_stop == walk_stop.TIME
        # The stalled node and the 26 buttons after it were not read.
        assert snap.walk_pending == 27

    def test_a_row_whose_own_field_timed_out_is_left_out(self, fakes: _Fakes, clock: ManualClock):
        """A read after the record's text (here AXEnabled) still drops the row."""
        window = _stage_window(fakes, children=_buttons(30))
        kids = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
        _stall_attribute(fakes, clock, kids[3], "AXEnabled")

        snap = snapshot_macos.build_snapshot(_APP, _req())

        assert [r.title for r in snap.elements if r.role == "AXButton"] == ["b0", "b1", "b2"]
        assert snap.walk_pending == 27

    def test_a_container_whose_children_timed_out_counts_as_unread(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """A group whose children read timed out has none, so it is not elided."""
        group = _stage_element(fakes, {"role": "AXGroup", "children": _buttons(4)})
        after = [_stage_element(fakes, spec) for spec in _buttons(30)]
        window = _stage_window(fakes)
        fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array([group, *after])
        _stall_attribute(fakes, clock, group, "AXChildren")

        snap = snapshot_macos.build_snapshot(_APP, _req())

        assert [r for r in snap.elements if r.role == "AXButton"] == []
        assert snap.walk_pending == 31

    def test_a_timeout_below_the_depth_budget_still_cuts_the_walk(
        self, fakes: _Fakes, clock: ManualClock
    ):
        """The scan below max_depth records nothing, but a field it could not read
        might be a password field, so the walk must say it is incomplete."""
        window = _stage_window(fakes, children=_buttons(30))
        kids = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
        _stall(fakes, clock, kids[3], secs=_TIMEOUT)

        snap = snapshot_macos.build_snapshot(_APP, _req(max_depth=0))

        assert snap.truncated is True
        assert snap.walk_stop == walk_stop.TIME
        assert len([c for c in fakes.ax.calls if c[0] == "stalled read"]) == 1

    def test_no_opt_in_runs_after_it(self, fakes: _Fakes, clock: ManualClock):
        """A small tree cut by a timeout is not an Electron stub."""
        window = _stage_window(fakes, children=_buttons(3))
        kids = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
        _stall(fakes, clock, kids[1], secs=_TIMEOUT)

        snapshot_macos.build_snapshot(_APP, _req())

        writes = [args for (name, args) in fakes.ax.calls if name == "AXUIElementSetAttributeValue"]
        assert writes == []

    def test_a_timed_out_window_list_refuses_without_an_opt_in(
        self, fakes: _Fakes, clock: ManualClock
    ):
        _stage_window(fakes, children=_buttons(30))
        _stall(fakes, clock, _H_ELEMENT, secs=_TIMEOUT)

        with pytest.raises(ComputerUseError, match="did not answer accessibility within 2 seconds"):
            snapshot_macos.build_snapshot(_APP, _req())

        writes = [args for (name, args) in fakes.ax.calls if name == "AXUIElementSetAttributeValue"]
        assert writes == []

    def test_a_fast_cannot_complete_stops_nothing(self, fakes: _Fakes, clock: ManualClock):
        window = _stage_window(fakes, children=_buttons(30))
        kids = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
        # Short enough that its several reads stay inside the walk's own time limit.
        _stall(fakes, clock, kids[3], secs=0.2)

        snap = snapshot_macos.build_snapshot(_APP, _req())

        assert snap.walk_stop == ""
        assert [r.title for r in snap.elements if r.role == "AXButton"][-1] == "b29"

    def test_the_next_snapshot_reads_again(self, fakes: _Fakes, clock: ManualClock):
        window, stalled = self._window(fakes, clock)
        snapshot_macos.build_snapshot(_APP, _req())
        fakes.ax.AXUIElementCopyAttributeValue = _FakeFn(fakes.ax._copy_attr)

        snap = snapshot_macos.build_snapshot(_APP, _req())

        assert snap.walk_stop == ""
        assert len([r for r in snap.elements if r.role == "AXButton"]) == 30


class TestTheScope:
    @pytest.mark.parametrize("stalled", ["a row before it", "the row's own title"])
    def test_a_lookup_past_the_timeout_refuses_as_not_responding(
        self, stalled: str, fakes: _Fakes, clock: ManualClock
    ):
        """Not "no element at that index": a walk the app stopped answering says nothing.

        Index 10 is ``b9``, after the window row. A read that timed out before the walk
        reached it, or while it read the row itself, leaves the index unknown.
        """
        window = _stage_window(fakes, children=_buttons(30))
        kids = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])
        if stalled == "a row before it":
            _stall(fakes, clock, kids[3], secs=_TIMEOUT)
        else:
            _stall_attribute(fakes, clock, kids[9], "AXTitle")
        rec = ElementRec(index=10, role="AXButton", title="b9")

        with pytest.raises(stuck_windows.WindowNotResponding) as raised:
            with snapshot_macos.resolve_element(_APP, rec, _req()):
                pytest.fail("the lookup yielded after a read timed out")

        assert str(raised.value) == stuck_windows.ERR_NOT_RESPONDING.format(app=_APP.bundle_id)
        assert len([c for c in fakes.ax.calls if c[0] == "stalled read"]) == 1

    def test_actions_and_settable_are_not_asked_after_it(self, fakes: _Fakes, clock: ManualClock):
        element = fakes.new_element()
        _stall(fakes, clock, element, secs=_TIMEOUT)
        other = fakes.new_element()
        fakes.ax.settable[(other, "AXValue")] = True

        with macos_ffi.ax_read_scope():
            macos_ffi.ax_str(element, "AXTitle")
            assert macos_ffi.ax_is_settable(other, "AXValue") is False
            assert macos_ffi.ax_actions(other) == ()

        asked = {name for name, _ in fakes.ax.calls}
        assert "AXUIElementIsAttributeSettable" not in asked
        assert "AXUIElementCopyActionNames" not in asked

    def test_reads_outside_a_scope_are_always_sent(self, fakes: _Fakes, clock: ManualClock):
        element = fakes.new_element()
        _stall(fakes, clock, element, secs=_TIMEOUT)

        macos_ffi.ax_str(element, "AXTitle")
        macos_ffi.ax_str(element, "AXTitle")

        assert len([c for c in fakes.ax.calls if c[0] == "stalled read"]) == 2

    def test_another_thread_does_not_see_a_scope(self, fakes: _Fakes, clock: ManualClock):
        element = fakes.new_element()
        _stall(fakes, clock, element, secs=_TIMEOUT)
        seen: list[bool] = []

        with macos_ffi.ax_read_scope():
            macos_ffi.ax_str(element, "AXTitle")
            assert macos_ffi.ax_read_timed_out() is True
            worker = threading.Thread(target=lambda: seen.append(macos_ffi.ax_read_timed_out()))
            worker.start()
            worker.join(timeout=10)

        assert seen == [False]
        assert macos_ffi.ax_read_timed_out() is False
