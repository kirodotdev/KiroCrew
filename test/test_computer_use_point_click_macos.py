"""A coordinate ``auto`` click on macOS presses the control that the app has at the point.

An event posted to an app's process often does nothing there, while a press of the control
arrives (measured with Chrome and TextEdit). So the driver asks the app which control is at
the point and presses that one, and posts the click only where there is none. Pinned here on
the real driver over the fake frameworks:

* the hit test is asked of the app itself, and an element of another window is no answer;
* the climb goes from a label to its control, and ends at a role where the point itself is
  the input, at a password field and after a bounded number of levels;
* the control is answered in the snapshot's terms, so it matches the record of a walk;
* right before the press the app is asked again, and another control there stops it;
* a click that was posted after all says so and names ``sky_click``.

What the dispatcher does with the answer is pinned in ``test_computer_use_point_click.py``.
"""

from __future__ import annotations

from typing import Any, NamedTuple

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _Fakes

from kiro_crew.computer_use import (
    apps_macos,
    macos_driver,
    macos_driver_texts,
    macos_ffi,
    point_click,
    point_hit_macos,
    pointer_toolkit_macos,
    snapshot_macos,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    ClickRequest,
    DriverResult,
    Snapshot,
)

# The ``fakes`` fixture replaces ctypes.CDLL and find_library for a test, so the shared
# macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_WINDOW = (100.0, 200.0, 300.0, 300.0)
_POINT = (150.0, 250.0)
_SAVE_AT = (120.0, 230.0, 80.0, 40.0)
#: The window as the on-screen window list has it.
_SHOWN = macos_ffi.WindowInfo(
    window_id=_APP.window_id,
    pid=_APP.pid,
    owner_name=_APP.name,
    title="Doc",
    layer=0,
    bounds=_WINDOW,
)


class _Page(NamedTuple):
    """A window with the buttons Save and Close, and a label inside Save."""

    fakes: _Fakes
    window: int
    save: int
    close: int
    label: int

    def put(self, element: int, *, window: "int | None" = None) -> None:
        """The app's hit test answers *element* at :data:`_POINT`."""
        self.fakes.hit.elements[_POINT] = element
        self.fakes.ax.attrs[(element, "AXWindow")] = self.window if window is None else window

    def inside(self, child: int, parent: int) -> None:
        self.fakes.ax.attrs[(child, "AXParent")] = parent

    def element(self, role: str, subrole: str = "") -> int:
        handle = self.fakes.new_element()
        self.fakes.ax.attrs[(handle, "AXRole")] = self.fakes.new_string(role)
        if subrole:
            self.fakes.ax.attrs[(handle, "AXSubrole")] = self.fakes.new_string(subrole)
        return handle

    def pressed(self) -> "list[tuple[Any, ...]]":
        return self.fakes.calls_named(self.fakes.ax, "AXUIElementPerformAction")


@pytest.fixture(name="page")
def page_fixture(fakes: _Fakes) -> _Page:
    save, close = fakes.new_element(), fakes.new_element()
    button: dict[str, Any] = {"role": "AXButton", "actions": ["AXPress"]}
    window = _stage_window(
        fakes,
        bounds=_WINDOW,
        children=[
            {**button, "handle": save, "title": "Save", "frame": _SAVE_AT},
            {**button, "handle": close, "title": "Close", "frame": (220.0, 230.0, 80.0, 40.0)},
        ],
    )
    page = _Page(fakes, window, save, close, label=0)
    page = page._replace(label=page.element("AXStaticText"))
    page.inside(page.label, save)
    page.inside(save, window)
    page.put(page.label)
    return page


def _hit() -> "point_click.PointHit | None":
    return point_hit_macos.hit(_APP, _POINT, origin=_WINDOW)


class TestTheControlAtThePoint:
    def test_a_label_leads_to_its_button_in_the_words_of_the_walk(self, page: _Page) -> None:
        found = _hit()
        assert found is not None
        assert (found.role, found.title, found.enabled) == ("AXButton", "Save", True)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        assert [rec.title for rec in point_click.matches(snap.elements, found)] == ["Save"]

    def test_the_app_itself_is_asked(self, page: _Page) -> None:
        _hit()
        ((root, point),) = [
            args
            for name, args in page.fakes.hit.calls
            if name == "AXUIElementCopyElementAtPosition"
        ]
        assert (root, point) == (_H_ELEMENT, _POINT)

    def test_a_disabled_control_is_answered_as_one(self, page: _Page) -> None:
        page.fakes.ax.attrs[(page.save, "AXEnabled")] = page.fakes.new_bool(False)
        found = _hit()
        assert found is not None and not found.enabled

    def test_an_element_of_another_window_is_no_answer(self, page: _Page) -> None:
        page.put(page.label, window=page.fakes.new_element())
        assert _hit() is None

    @pytest.mark.parametrize("role", ["AXSlider", "AXRow", "AXCell", "AXTextArea", "AXWebArea"])
    def test_the_climb_ends_where_the_point_is_the_input(self, page: _Page, role: str) -> None:
        between = page.element(role)
        page.inside(page.label, between)
        page.inside(between, page.save)
        assert _hit() is None

    def test_a_password_field_is_no_control_to_press(self, page: _Page) -> None:
        field = page.element("AXButton", "AXSecureTextField")
        page.put(field)
        assert _hit() is None

    def test_the_climb_is_bounded(self, page: _Page) -> None:
        inner = page.label
        for _ in range(point_hit_macos.MAX_LEVELS - 2):
            group = page.element("AXGroup")
            page.inside(inner, group)
            inner = group
        page.inside(inner, page.save)
        assert _hit() is not None
        group = page.element("AXGroup")
        page.inside(inner, group)
        page.inside(group, page.save)
        assert _hit() is None

    def test_nothing_that_was_read_is_kept(self, page: _Page) -> None:
        elsewhere = page.fakes.new_element()
        assert _hit() is not None  # What is read once and kept for good, is by now.
        before = page.fakes.heap.live
        assert _hit() is not None
        page.put(page.label, window=elsewhere)
        assert _hit() is None
        assert page.fakes.heap.live == before

    def test_the_driver_says_it_when_there_is_none(self, page: _Page) -> None:
        del page.fakes.hit.elements[_POINT]
        answer = macos_driver.MacOSBackend().point_target(_APP, _POINT, origin=_WINDOW)
        assert answer == point_click.ERR_NO_CONTROL_AT_POINT.format(
            app=_APP.bundle_id, x=int(_POINT[0]), y=int(_POINT[1])
        )


class TestThePressAtThePoint:
    @staticmethod
    def _press(page: _Page) -> DriverResult:
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(rec for rec in snap.elements if rec.title == "Save")
        req = ClickRequest(
            method=CLICK_METHOD_ACCESSIBILITY,
            requested_method=CLICK_METHOD_AUTO,
            resolved_from=_POINT,
        )
        return macos_driver.MacOSBackend().click(_APP, rec, req)

    def test_the_result_names_the_control_and_the_point(self, page: _Page) -> None:
        result = self._press(page)
        assert result.ok, result.text
        assert [args for args in page.pressed()] == [(page.save, "AXPress")]
        assert "(AXButton 'Save')" in result.text
        assert result.text.endswith("the control under (150, 250)")

    @pytest.mark.parametrize("there", ["close", ""], ids=["another control", "none"])
    def test_another_control_there_by_now_stops_it(self, page: _Page, there: str) -> None:
        page.put(page.close if there else page.element("AXTextArea"))
        result = self._press(page)
        assert not result.ok
        assert page.pressed() == []
        now = "AXButton" if there else point_hit_macos.NO_CONTROL
        assert f"is now {now}, not element" in result.text


class TestAClickThatWasPosted:
    @staticmethod
    def _post(monkeypatch: pytest.MonkeyPatch, **asked: Any) -> str:
        monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)
        monkeypatch.setattr(apps_macos, "window_bounds", lambda *_: _WINDOW)
        monkeypatch.setattr(apps_macos, "is_frontmost", lambda pid: True)
        monkeypatch.setattr(macos_ffi, "window_list", lambda *_, **__: [_SHOWN])
        monkeypatch.setattr(macos_ffi, "post_mouse_click", lambda *_, **__: None)
        req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT, **asked)
        result = macos_driver.MacOSBackend().click(_APP, None, req)
        assert result.ok, result.text
        return result.text

    def test_auto_says_that_no_control_was_found_and_names_sky_click(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        said = self._post(monkeypatch, requested_method=CLICK_METHOD_AUTO)
        assert said.endswith(macos_driver_texts._POSTED_NO_CONTROL)
        assert 'click_method "sky_click"' in said
        # Nothing of the last state: these words also follow an app that did not answer in time.
        assert "computer_get_state" not in said

    def test_a_control_that_changed_since_is_to_be_read_first(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        said = self._post(monkeypatch, requested_method=CLICK_METHOD_AUTO, another_there=True)
        assert said.endswith(macos_driver_texts._POSTED_ANOTHER)
        assert "sky_click" not in said and "computer_get_state" in said

    @pytest.mark.parametrize(
        "asked",
        [
            {"requested_method": CLICK_METHOD_APP_POST},
            {"requested_method": CLICK_METHOD_AUTO, "count": 2},
            {"requested_method": CLICK_METHOD_AUTO, "button": "right"},
        ],
        ids=["named", "double", "right"],
    )
    def test_a_click_for_which_none_was_looked_for_does_not(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, asked: "dict[str, Any]"
    ) -> None:
        assert macos_driver_texts._POSTED_NO_CONTROL not in self._post(monkeypatch, **asked)


class TestTheCaret:
    """The snapshot says where the caret of the focused element is (``what_changed`` compares)."""

    @staticmethod
    def _walk(page: _Page, at: "tuple[int, int]", subrole: str = "", window: int = 0) -> Snapshot:
        text = page.element("AXTextArea", subrole)
        attrs = page.fakes.ax.attrs
        attrs[(_H_ELEMENT, "AXFocusedUIElement")] = text
        attrs[(text, "AXWindow")] = window or page.window
        attrs[(text, "AXSelectedTextRange")] = page.fakes.ax.ax_value(
            macos_ffi.K_AX_VALUE_CF_RANGE, *at
        )
        return snapshot_macos.build_snapshot(_APP, _req())

    def test_it_is_read_from_the_focused_element(self, page: _Page) -> None:
        assert self._walk(page, (12, 0)).caret == (12, 0)

    def test_never_from_a_password_field(self, page: _Page) -> None:
        assert self._walk(page, (12, 0), "AXSecureTextField").caret is None

    def test_never_from_another_window_of_the_app(self, page: _Page) -> None:
        other = page.element("AXWindow")
        page.fakes.ax.attrs[(other, "AXTitle")] = page.fakes.new_string("Notes")
        assert self._walk(page, (12, 0), window=other).caret is None
