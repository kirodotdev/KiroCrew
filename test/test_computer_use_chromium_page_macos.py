"""A press on a web page in Chrome or an Electron app reaches the page, or is not claimed.

In Chromium's basic accessibility mode a press answers success and the page never hears of
it. The page is staged on the fake frameworks of ``test_computer_use_ffi`` with that
behaviour: it counts what it hears, and hears nothing until the complete mode is on, a set
time after ``AXEnhancedUserInterface`` was written. The write itself answers an error, as
Chrome's does, and reads back. Page elements have a language in the complete mode only.
Chrome lists ``AXPress`` in the complete mode only, Electron in both.
"""

from __future__ import annotations

import contextlib
import importlib
import threading
from dataclasses import replace
from typing import Any

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes

from kiro_crew.computer_use import lookup_drift, macos_driver, macos_ffi, snapshot_macos
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    MOUSE_BUTTON_RIGHT,
    AppRef,
    ClickRequest,
    ElementRec,
)
from kiro_crew.testing.clock import ManualClock

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS handle
# caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_CHROME = replace(_APP, name="Google Chrome", bundle_id="com.google.Chrome")
_ELECTRON = replace(_APP, name="Slack", bundle_id="com.tinyspeck.slackmacgap")
_SWITCH = "AXEnhancedUserInterface"
_PRESS = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
_BOTH = pytest.mark.parametrize("app", [_CHROME, _ELECTRON], ids=["Chrome", "Electron"])
#: Chromium's own delay before it switches.
_DELAY = 2.0


class _Page:
    """A window with one native button and a page of a button and a line of text in it."""

    def __init__(self, fakes: _Fakes, clock: ManualClock, *, lists_always: bool) -> None:
        self.fakes, self.clock, self.lists_always = fakes, clock, lists_always
        self.heard: "list[int]" = []
        self.pressed: "list[int]" = []
        self.switched_at: "float | None" = None
        self.switches = 0
        self.works = True
        self.on_switch = lambda: None
        window = _stage_window(fakes, bounds=(0.0, 0.0, 400.0, 300.0))
        frame = (0.0, 0.0, 80.0, 20.0)
        self.text = _stage_element(
            fakes, {"role": "AXStaticText", "title": "Go", "frame": frame, "actions": []}
        )
        self.button = _stage_element(
            fakes, {"role": "AXButton", "title": "Send", "frame": frame, "actions": []}
        )
        self.lone = _stage_element(
            fakes, {"role": "AXStaticText", "title": "x", "frame": frame, "actions": []}
        )
        self.web = _stage_element(
            fakes, {"role": "AXWebArea", "title": "Page", "frame": frame, "actions": []}
        )
        self.tool = _stage_element(
            fakes, {"role": "AXButton", "title": "Reload", "actions": ["AXPress"]}
        )
        attrs = fakes.ax.attrs
        attrs[(self.button, "AXChildren")] = fakes.new_array([self.text])
        attrs[(self.web, "AXChildren")] = fakes.new_array([self.button, self.lone])
        attrs[(window, "AXChildren")] = fakes.new_array([self.tool, self.web])
        for child, parent in (
            (self.text, self.button),
            (self.button, self.web),
            (self.lone, self.web),
        ):
            attrs[(child, "AXParent")] = parent
        self.page = (self.text, self.button, self.lone, self.web)
        for element in self.page:
            attrs[(element, "ChromeAXNodeId")] = fakes.new_number(element)
        self.copy_attr = fakes.ax.AXUIElementCopyAttributeValue
        fakes.ax.AXUIElementCopyAttributeValue = _FakeFn(self._attr)
        self.copy_actions = fakes.ax.AXUIElementCopyActionNames
        fakes.ax.AXUIElementCopyActionNames = _FakeFn(self._actions)
        fakes.ax.AXUIElementSetAttributeValue = _FakeFn(self._write)
        fakes.ax.AXUIElementPerformAction = _FakeFn(self._perform)

    @property
    def on(self) -> bool:
        return (
            self.works
            and self.switched_at is not None
            and self.clock.monotonic() >= self.switched_at + _DELAY
        )

    def _actions(self, elem: Any, out: Any) -> int:
        names = ["AXPress", "AXShowMenu"] if self.on or self.lists_always else ["AXShowMenu"]
        self.fakes.ax.actions[self.button] = self.fakes.new_array(
            [self.fakes.new_string(name) for name in names]
        )
        return self.copy_actions(elem, out)

    def _attr(self, elem: Any, key: Any, out: Any) -> int:
        """The two answers that follow the mode, right before they are read."""
        attrs, new = self.fakes.ax.attrs, self.fakes
        for element in self.page:
            if self.on:
                attrs[(element, "AXLanguage")] = new.new_string("en-US")
            else:
                attrs.pop((element, "AXLanguage"), None)
        attrs[(_H_ELEMENT, _SWITCH)] = new.new_bool(self.switched_at is not None)
        return self.copy_attr(elem, key, out)

    def _write(self, elem: Any, key: Any, value: Any) -> int:
        if self.fakes.heap.payload(key) == _SWITCH:
            self.switches += 1
            self.switched_at = self.clock.monotonic()
            self.on_switch()
            return -25208
        return 0

    def _perform(self, elem: Any, name: Any) -> int:
        target = self.fakes.ax._id(elem)
        self.pressed.append(target)
        if target == self.tool or self.on:
            self.heard.append(target)
        return 0


class _Reporting:
    """A lock that says when someone comes to it."""

    def __init__(self, lock: Any, asked: threading.Event) -> None:
        self.lock, self.asked = lock, asked

    def __enter__(self) -> None:
        self.asked.set()
        self.lock.acquire()

    def __exit__(self, *_exc: object) -> None:
        self.lock.release()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock()
    with contextlib.suppress(ModuleNotFoundError):  # a tree without the fix has no wait
        page = importlib.import_module("kiro_crew.computer_use.chromium_page_macos")
        clock.install(monkeypatch, page)
    monkeypatch.setattr(snapshot_macos, "_browser_process", lambda pid: (pid, "start"))
    return clock


def _stage(fakes: _Fakes, clock: ManualClock, app: AppRef) -> _Page:
    return _Page(fakes, clock, lists_always=app is _ELECTRON)


def _rec(app: AppRef, title: str) -> ElementRec:
    snap = snapshot_macos.build_snapshot(app, _req())
    return next(rec for rec in snap.elements if rec.title == title)


def _click(app: AppRef, title: str, request: ClickRequest = _PRESS):
    return macos_driver.MacOSBackend().click(app, _rec(app, title), request)


@_BOTH
def test_a_press_reaches_the_page_once(fakes: _Fakes, clock: ManualClock, app: AppRef):
    page = _stage(fakes, clock, app)
    result = _click(app, "Send")
    assert result.ok is True, result.text
    assert page.pressed == page.heard == [page.button]


@_BOTH
def test_the_app_is_switched_and_waited_for_once(fakes: _Fakes, clock: ManualClock, app: AppRef):
    page = _stage(fakes, clock, app)
    first = _click(app, "Send")
    started = clock.monotonic()
    second = _click(app, "Send")
    assert (page.switches, clock.monotonic()) == (1, started)
    assert first.text == second.text == "pressed element " + str(_rec(app, "Send").index)
    assert len(page.heard) == 2


@_BOTH
def test_two_presses_at_once_both_reach_the_page(
    fakes: _Fakes, clock: ManualClock, app: AppRef, monkeypatch: pytest.MonkeyPatch
):
    """The second one comes while the first one waits for the switch."""
    page = _stage(fakes, clock, app)
    pages = importlib.import_module("kiro_crew.computer_use.chromium_page_macos")
    second: "list[threading.Thread]" = []

    def meanwhile() -> None:
        second.append(threading.Thread(target=_click, args=(app, "Send")))
        waits = threading.Event()
        process = pages._process_of(app)
        monkeypatch.setattr(process, "switching", _Reporting(process.switching, waits))
        second[0].start()
        assert waits.wait(10), "the second press did not wait for the switch"

    page.on_switch = meanwhile
    _click(app, "Send")
    second[0].join(10)
    assert page.switches == 1
    assert page.pressed == page.heard == [page.button] * 2


@_BOTH
@pytest.mark.parametrize("how", ["click", "perform"])
@pytest.mark.parametrize("change", ["another label", "disabled"])
def test_a_control_that_changed_during_the_wait_is_not_pressed(
    fakes: _Fakes, clock: ManualClock, app: AppRef, how: str, change: str
):
    page = _stage(fakes, clock, app)
    rec = _rec(app, "Send")

    def changes() -> None:
        if change == "disabled":
            fakes.ax.attrs[(page.button, "AXEnabled")] = fakes.new_bool(False)
        else:
            fakes.ax.attrs[(page.button, "AXTitle")] = fakes.new_string("Pause")

    page.on_switch = changes
    driver = macos_driver.MacOSBackend()
    result = (
        driver.click(app, rec, _PRESS)
        if how == "click"
        else driver.perform_action(app, rec, "AXPress")
    )
    assert result.ok is False
    assert page.pressed == []


@_BOTH
@pytest.mark.parametrize("how", ["click", "perform"])
def test_the_same_button_of_the_next_row_is_not_pressed(
    fakes: _Fakes, clock: ManualClock, app: AppRef, how: str
):
    """The page takes the first row out meanwhile, and the next row's button looks the same."""
    page = _stage(fakes, clock, app)
    twin = _stage_element(fakes, {"role": "AXButton", "title": "Send", "actions": []})
    fakes.ax.actions[twin] = fakes.new_array([fakes.new_string("AXPress")])
    fakes.ax.attrs[(twin, "ChromeAXNodeId")] = fakes.new_number(twin)
    page.page = (*page.page, twin)
    rec = _rec(app, "Send")

    def moves_up() -> None:
        fakes.ax.attrs[(page.web, "AXChildren")] = fakes.new_array([twin, page.lone])

    page.on_switch = moves_up
    driver = macos_driver.MacOSBackend()
    result = (
        driver.click(app, rec, _PRESS)
        if how == "click"
        else driver.perform_action(app, rec, "AXPress")
    )
    assert result.ok is False
    assert isinstance(result, lookup_drift.DriftResult)
    assert page.pressed == []


@_BOTH
@pytest.mark.parametrize("how", ["click", "perform"])
def test_a_page_on_another_desktop_is_refused_at_once_until_it_was_drawn(
    fakes: _Fakes, clock: ManualClock, app: AppRef, how: str
):
    """It keeps its basic tree there although the mode is on, so a wait is for nothing."""
    page = _stage(fakes, clock, app)
    page.works = False
    there = replace(app, other_space=True)
    rec, driver = _rec(app, "Send"), macos_driver.MacOSBackend()

    def press():
        if how == "click":
            return driver.click(there, rec, _PRESS)
        return driver.perform_action(there, rec, "AXPress")

    started = clock.monotonic()
    first, second = press(), press()
    assert (first.ok, second.ok, clock.monotonic()) == (False, False, started)
    assert 'click_method "sky_click"' in first.text and "another desktop" in first.text
    assert page.switches >= 1 and page.pressed == []
    page.works = True
    clock.sleep(_DELAY)
    assert press().ok is True
    assert page.heard == [page.button]


@_BOTH
@pytest.mark.parametrize("other_space", [False, True])
@pytest.mark.parametrize("how", ["click", "perform"])
def test_a_disabled_control_is_refused_before_the_app_is_switched(
    fakes: _Fakes, clock: ManualClock, app: AppRef, how: str, other_space: bool
):
    page = _stage(fakes, clock, app)
    app = replace(app, other_space=other_space)
    fakes.ax.attrs[(page.button, "AXEnabled")] = fakes.new_bool(False)
    page.on_switch = lambda: fakes.ax.attrs.pop((page.button, "AXEnabled"))
    rec, driver = _rec(app, "Send"), macos_driver.MacOSBackend()
    result = (
        driver.click(app, rec, _PRESS)
        if how == "click"
        else driver.perform_action(app, rec, "AXPress")
    )
    assert result.ok is False and "disabled" in result.text
    assert "sky_click" not in result.text
    assert (page.switches, page.pressed) == (0, [])


def test_a_control_that_is_gone_is_a_drift_and_no_stuck_app(fakes: _Fakes, clock: ManualClock):
    page = _stage(fakes, clock, _CHROME)
    rec = _rec(_CHROME, "Send")
    fakes.ax.attrs[(page.button, "ChromeAXNodeId")] = -25202
    result = macos_driver.MacOSBackend().click(_CHROME, rec, _PRESS)
    assert isinstance(result, lookup_drift.DriftResult)
    assert page.pressed == []


@_BOTH
def test_actions_that_do_not_come_in_time_are_no_missing_press(
    fakes: _Fakes, clock: ManualClock, app: AppRef, monkeypatch: pytest.MonkeyPatch
):
    page = _stage(fakes, clock, app)
    _click(app, "Send")
    rec = _rec(app, "Send")
    page.pressed.clear()
    monkeypatch.setattr(
        importlib.import_module("kiro_crew.computer_use.macos_ffi_ax"),
        "ax_timed_out",
        lambda *_: True,
    )
    fakes.ax.AXUIElementCopyActionNames = _FakeFn(lambda *_: macos_ffi.AX_ERR_CANNOT_COMPLETE)
    driver = macos_driver.MacOSBackend()
    clicked, performed = driver.click(app, rec, _PRESS), driver.perform_action(app, rec, "AXPress")
    assert "not responding" in clicked.text and "not responding" in performed.text
    assert page.pressed == []


def test_one_app_does_not_wait_for_another_and_old_ones_are_forgotten(
    fakes: _Fakes, clock: ManualClock
):
    pages = importlib.import_module("kiro_crew.computer_use.chromium_page_macos")
    page = _stage(fakes, clock, _CHROME)
    with pages._process_of(replace(_ELECTRON, pid=_ELECTRON.pid + 1)).switching:
        assert _click(_CHROME, "Send").ok is True
    assert page.heard == [page.button]
    for pid in range(3 * pages.MAX_PROCESSES):
        pages._process_of(replace(_ELECTRON, pid=pid + 10))
    assert len(pages._processes) == pages.MAX_PROCESSES


@pytest.mark.parametrize("how", ["Send", "Go", "perform"])
def test_a_press_that_nothing_confirms_says_so(fakes: _Fakes, clock: ManualClock, how: str):
    """A page that takes the press may still look the same, so a second one is not advised."""
    page = _stage(fakes, clock, _ELECTRON)
    page.works = False
    if how == "perform":
        rec = _rec(_ELECTRON, "Send")
        result = macos_driver.MacOSBackend().perform_action(_ELECTRON, rec, "AXPress")
    else:
        result = _click(_ELECTRON, how)
    assert result.ok is True
    assert "is not confirmed" in result.text and "do not press again" in result.text
    started = clock.monotonic()
    assert "is not confirmed" in _click(_ELECTRON, "Send").text
    assert clock.monotonic() == started, "the wait that confirmed nothing is not repeated"


@_BOTH
def test_an_app_that_does_not_answer_gets_no_press(fakes: _Fakes, clock: ManualClock, app: AppRef):
    page = _stage(fakes, clock, app)
    rec = _rec(app, "Send")
    fakes.ax.attrs[(page.button, "ChromeAXNodeId")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
    driver = macos_driver.MacOSBackend()
    clicked, performed = driver.click(app, rec, _PRESS), driver.perform_action(app, rec, "AXPress")
    assert (clicked.ok, performed.ok) == (False, False)
    assert "not responding" in clicked.text and "not responding" in performed.text
    assert page.pressed == []


def test_reading_a_page_does_not_switch_the_app(fakes: _Fakes, clock: ManualClock):
    """The complete mode costs the browser work for as long as it runs."""
    page = _stage(fakes, clock, _CHROME)
    _rec(_CHROME, "Send")
    assert _click(_CHROME, "Reload").ok is True, "the browser's own button is no page"
    assert page.switched_at is None


def test_text_in_a_control_presses_that_control(fakes: _Fakes, clock: ManualClock):
    page = _stage(fakes, clock, _CHROME)
    assert _click(_CHROME, "Go").ok is True
    assert page.heard == [page.button]


@pytest.mark.parametrize("title", ["x", "Send"], ids=["plain text", "a page that stays asleep"])
def test_a_press_the_page_would_drop_is_not_claimed(fakes: _Fakes, clock: ManualClock, title: str):
    page = _stage(fakes, clock, _CHROME)
    page.works = title == "x"
    result = _click(_CHROME, title)
    rec = _rec(_CHROME, title)
    performed = macos_driver.MacOSBackend().perform_action(_CHROME, rec, "AXPress")
    assert (result.ok, performed.ok) == (False, False)
    assert 'click_method "sky_click"' in result.text
    assert page.pressed == []


@_BOTH
def test_an_app_that_was_switched_off_again_is_switched_again(
    fakes: _Fakes, clock: ManualClock, app: AppRef
):
    page = _stage(fakes, clock, app)
    _click(app, "Send")
    page.switched_at = None
    assert _click(app, "Send").ok is True
    assert (page.switches, len(page.heard)) == (2, 2)


def test_a_menu_press_waits_for_nothing(fakes: _Fakes, clock: ManualClock):
    page = _stage(fakes, clock, _CHROME)
    result = _click(_CHROME, "Send", replace(_PRESS, button=MOUSE_BUTTON_RIGHT))
    assert result.ok is True
    assert page.switched_at is None


def test_another_engine_is_pressed_as_before(fakes: _Fakes, clock: ManualClock):
    page = _stage(fakes, clock, _CHROME)
    for element in page.page:
        fakes.ax.attrs[(element, "ChromeAXNodeId")] = macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED
    assert _click(_CHROME, "Send").ok is True
    assert page.switched_at is None and page.pressed == [page.button]
