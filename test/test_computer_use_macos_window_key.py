"""The macOS walk reads only the window its cache key names.

``AppRef.window_key`` names one CoreGraphics window, and the snapshot cache files a
walk under it. When ``AXWindows`` reports window ids and none of them is the window
the window list named (the window is closing, minimized or on another Space), the
title-prefix, ``AXMain`` and ``AXWindows[0]`` fallbacks would walk ANOTHER window and
file its tree under the first window's key: after ``cmd+w`` on "Untitled", the stem
``"Untitled"`` is a prefix of "Untitled 2". These tests pin the refusal, keep the
fallback for a macOS whose windows report no ids, and check that the element lookup
an action makes refuses the same way instead of resolving in the other window.

They run against the fake frameworks from ``test_computer_use_ffi.py``, so no native
library is loaded.
"""

from __future__ import annotations

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _req,
    _stage_element,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes

from kiro_crew.computer_use import macos_driver, snapshot_macos
from kiro_crew.computer_use.types import AppRef, ComputerUseError, ElementRec

# This file installs the fake frameworks through the ``fakes`` fixture, which replaces
# ctypes.CDLL and find_library, so the shared macOS handle caches are put back after
# each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_CLOSED_ID = 77
_OTHER_ID = 78
_TEXTEDIT = AppRef(
    name="TextEdit",
    pid=4242,
    bundle_id="com.apple.TextEdit",
    window_id=_CLOSED_ID,
    window_title="Untitled",
)


def _stage_windows(fakes: _Fakes, windows: list[tuple[str, int, bool]]) -> list[int]:
    """Stage ``AXWindows`` as ``(title, cg_window_id, is_main)`` entries, in order.

    Each window holds one button named after it, so a test can tell from the tree
    which window was walked. ``_AXUIElementGetWindow`` answers each window's id the
    way the private symbol does: success and the id, or an error for id ``0``.
    """
    handles: list[int] = []
    ids: dict[int, int] = {}
    for title, window_id, is_main in windows:
        handle = fakes.new_element()
        fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXWindow")
        fakes.ax.attrs[(handle, "AXTitle")] = fakes.new_string(title)
        fakes.ax.attrs[(handle, "AXMain")] = fakes.new_bool(is_main)
        button = _stage_element(fakes, {"role": "AXButton", "title": f"in {title}"})
        fakes.ax.attrs[(handle, "AXChildren")] = fakes.new_array([button])
        handles.append(handle)
        ids[handle] = window_id
    fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array(handles)

    def get_window(elem, out_ref) -> int:
        found = ids.get(fakes.ax._id(elem), 0)
        if not found:
            return -25201
        out_ref._obj.value = found
        return 0

    fakes.ax._AXUIElementGetWindow = _FakeFn(get_window)
    return handles


def _walked(snap) -> list[str]:
    return [rec.title for rec in snap.elements if rec.role == "AXButton"]


class TestTheWalkStaysOnTheNamedWindow:
    def test_a_window_accessibility_no_longer_lists_is_refused(self, fakes: _Fakes):
        """After "Untitled" closed, AX lists only "Untitled 2", which reports its own id.

        The title stem "Untitled" is a prefix of "Untitled 2", so the title fallback
        would walk it and file it under the closed window's key."""
        _stage_windows(fakes, [("Untitled 2", _OTHER_ID, True)])
        with pytest.raises(ComputerUseError) as excinfo:
            snapshot_macos.build_snapshot(_TEXTEDIT, _req())
        message = str(excinfo.value)
        assert "not among the windows accessibility lists" in message
        assert "Call computer_list_apps again" in message

    def test_the_refusal_does_not_pay_the_electron_wait(self, fakes: _Fakes):
        """A window AX does not list is not an Electron app warming up: no
        ``AXManualAccessibility`` write, no poll."""
        _stage_windows(fakes, [("Untitled 2", _OTHER_ID, True)])
        with pytest.raises(ComputerUseError):
            snapshot_macos.build_snapshot(_TEXTEDIT, _req())
        writes = [args for name, args in fakes.ax.calls if name == "AXUIElementSetAttributeValue"]
        assert writes == []

    def test_the_driver_reports_the_refusal_without_raising(self, fakes: _Fakes):
        _stage_windows(fakes, [("Untitled 2", _OTHER_ID, True)])
        result = macos_driver.MacOSBackend().snapshot(_TEXTEDIT, _req())
        assert result.ok is False
        assert result.snapshot is None
        assert "not among the windows accessibility lists" in result.text

    def test_the_named_window_is_walked_behind_the_main_one(self, fakes: _Fakes):
        _stage_windows(fakes, [("Untitled 2", _OTHER_ID, True), ("Untitled", _CLOSED_ID, False)])
        snap = snapshot_macos.build_snapshot(_TEXTEDIT, _req())
        assert _walked(snap) == ["in Untitled"]
        assert snap.window_title == "Untitled"

    def test_windows_that_report_no_id_keep_the_title_fallback(self, fakes: _Fakes):
        """With no id to correlate (the private symbol answers nothing), the title
        prefix is still the best evidence of which window the list named."""
        _stage_windows(fakes, [("Notes", 0, True), ("Untitled", 0, False)])
        snap = snapshot_macos.build_snapshot(_TEXTEDIT, _req())
        assert _walked(snap) == ["in Untitled"]

    def test_a_ref_with_no_window_id_keeps_the_main_window_fallback(self, fakes: _Fakes):
        _stage_windows(fakes, [("Palette", _OTHER_ID, False), ("Document", _CLOSED_ID, True)])
        snap = snapshot_macos.build_snapshot(AppRef(name="TextEdit", pid=4242), _req())
        assert _walked(snap) == ["in Document"]


class TestTheLookupStaysOnTheNamedWindow:
    def test_an_action_never_resolves_its_index_in_another_window(self, fakes: _Fakes):
        """The lookup an action makes after "Untitled" closed: index 1 is the
        button in "Untitled 2" by the same numbering, and must not be returned. The
        lookup refuses as a snapshot of the closed window does."""
        _stage_windows(fakes, [("Untitled 2", _OTHER_ID, True)])
        rec = ElementRec(index=1, role="AXButton", title="in Untitled")
        with pytest.raises(ComputerUseError, match="is not among the windows"):
            with snapshot_macos.resolve_element(_TEXTEDIT, rec):
                pytest.fail("the lookup yielded an element of another window")
