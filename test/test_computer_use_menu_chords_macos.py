"""On macOS a Cmd chord that is a menu shortcut of a background native app goes into its window.

An app looks a chord up in its menus while it has a key window, and one posted to a
background app without one can do nothing while the driver says it was sent.
``macos_driver.press_key`` reads the frontmost probe before a Cmd chord is sent and asks
``menu_bar_macos.background_item``: a browser, an Electron app and the frontmost app keep
the key route; otherwise the app's menu bar is read, skipping the Apple menu, and a chord
that matches an item's shortcut is posted while the named window is the key window. Quit,
Close, Hide and Minimize are refused, and so is any chord whose window cannot be borrowed.
No item is pressed. Every reference the walk reads is released, it stops at its item,
depth and time bounds, and it never raises.

The menu bar is staged on the fake frameworks from ``test_computer_use_ffi.py``, so the
real ctypes paths run on every platform. The module under test is imported when a test
runs rather than at collection.
"""

from __future__ import annotations

import importlib
import plistlib
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from computer_use_fake_carbon import us_table
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_element,
    _stage_window,
    fakes_fixture,
    keys_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _Fakes

from kiro_crew.computer_use import (
    apps_macos,
    keymap,
    macos_driver,
    macos_ffi,
    macos_skylight,
    served_call,
    snapshot_macos,
)
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import ComputerUseError, ElementRec
from kiro_crew.testing.clock import ManualClock

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_ROOT = Path(__file__).resolve().parents[1]
_SHIFT = 1
_OPTION = 2
_CONTROL = 4
_NO_COMMAND = 8


def _menus() -> Any:
    """The module under test, imported when a test runs rather than at collection."""
    return importlib.import_module("kiro_crew.computer_use.menu_bar_macos")


# ── staging a menu bar on the fake frameworks ──


def _item(fakes: _Fakes, spec: dict) -> int:
    """One ``AXMenuItem``: ``title``, and optionally ``char``, ``mods``, ``enabled``, ``submenu``."""
    handle = fakes.new_element()
    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXMenuItem")
    fakes.ax.attrs[(handle, "AXTitle")] = fakes.new_string(spec["title"])
    if "char" in spec:
        fakes.ax.attrs[(handle, "AXMenuItemCmdChar")] = fakes.new_string(spec["char"])
    if "mods" in spec:
        fakes.ax.attrs[(handle, "AXMenuItemCmdModifiers")] = fakes.new_number(spec["mods"])
    if "id" in spec:
        fakes.ax.attrs[(handle, "AXIdentifier")] = fakes.new_string(spec["id"])
    if "enabled" in spec:
        fakes.ax.attrs[(handle, "AXEnabled")] = fakes.new_bool(spec["enabled"])
    if "submenu" in spec:
        fakes.ax.attrs[(handle, "AXChildren")] = fakes.new_array([_menu(fakes, spec["submenu"])])
    return handle


def _menu(fakes: _Fakes, items: list) -> int:
    menu = fakes.new_element()
    fakes.ax.attrs[(menu, "AXRole")] = fakes.new_string("AXMenu")
    fakes.ax.attrs[(menu, "AXChildren")] = fakes.new_array([_item(fakes, s) for s in items])
    return menu


def _stage_bar(fakes: _Fakes, *heads: "tuple[str, list]") -> None:
    """Stage the app element's ``AXMenuBar``: one bar item per ``(title, items)``."""
    bar = fakes.new_element()
    handles = []
    for title, items in heads:
        head = fakes.new_element()
        fakes.ax.attrs[(head, "AXRole")] = fakes.new_string("AXMenuBarItem")
        fakes.ax.attrs[(head, "AXTitle")] = fakes.new_string(title)
        fakes.ax.attrs[(head, "AXChildren")] = fakes.new_array([_menu(fakes, items)])
        handles.append(head)
    fakes.ax.attrs[(bar, "AXChildren")] = fakes.new_array(handles)
    fakes.ax.attrs[(_H_ELEMENT, "AXMenuBar")] = bar


_APPLE = ("Apple", [{"title": "Log Out", "char": "Q", "mods": _SHIFT}])
_FILE = (
    "File",
    [
        {"title": "New", "char": "N"},
        {"title": "Save", "char": "S"},
        {"title": "Duplicate", "char": "S", "mods": _SHIFT},
        {"title": "Print", "char": "P", "enabled": False},
        {"title": "Close", "char": "W"},
    ],
)
_EDIT = (
    "Edit",
    [
        {"title": "Undo", "char": "Z"},
        {"title": "Select All", "char": "A"},
        {"title": "Find", "submenu": [{"title": "Find Next", "char": "G"}]},
        {"title": "Help Search", "char": "?"},
    ],
)


def _stage_textedit(fakes: _Fakes) -> None:
    _stage_bar(fakes, _APPLE, _FILE, _EDIT)


def _find(spec: str, **kwargs: Any) -> Any:
    keycode, flags = keymap.parse_key(spec)
    return _menus().find_menu_item(_APP.pid, keycode, flags, us_table(), **kwargs)


def _reads(fakes: _Fakes, name: str) -> list:
    return [a for a in fakes.calls_named(fakes.ax, "AXUIElementCopyAttributeValue") if a[1] == name]


def _active(fakes: _Fakes, active: bool) -> None:
    fakes.ax.attrs[(_H_ELEMENT, "AXFrontmost")] = fakes.new_bool(active)


def _posted(fakes: _Fakes) -> list:
    return [a for (n, a) in fakes.cg.calls if n == "CGEventPostToPid"]


class _Clock:
    """A monotonic clock that answers from a script, then repeats its last answer."""

    def __init__(self, *readings: float) -> None:
        self.readings = list(readings)

    def __call__(self) -> float:
        return self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]


# ── one shortcut, one form ──


class TestAnItemsShortcut:
    @pytest.mark.parametrize(
        ("char", "mods", "chord"),
        [
            ("S", None, "cmd+s"),
            ("s", 0, "cmd+s"),
            ("S", _SHIFT, "cmd+shift+s"),
            ("Z", _SHIFT | _OPTION, "cmd+shift+option+z"),
            ("F", _CONTROL, "ctrl+cmd+f"),
            (",", 0, "cmd+comma"),
            ("?", 0, "cmd+shift+/"),
            ("1", 0, "cmd+1"),
        ],
    )
    def test_it_is_the_pair_parse_key_gives_its_chord(self, char, mods, chord) -> None:
        assert _menus().item_chord(char, mods, us_table()) == keymap.parse_key(chord)

    def test_a_capital_letter_adds_no_shift(self) -> None:
        assert _menus().item_chord("S", 0, us_table()) != keymap.parse_key("cmd+S")

    @pytest.mark.parametrize(
        ("char", "mods"),
        [("A", _NO_COMMAND), ("", 0), ("ab", 0), ("", 0), ("é", 0)],
        ids=["no-command", "empty", "two-chars", "arrow", "not-on-the-keymap"],
    )
    def test_a_shortcut_without_cmd_or_a_typable_character_is_none(self, char, mods) -> None:
        assert _menus().item_chord(char, mods, us_table()) is None


# ── the walk ──


class TestTheWalk:
    def test_a_chord_finds_its_item_and_path(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        assert _find("cmd+s") == _menus().MenuItem(("File", "Save"), "")
        assert _find("cmd+a").label == "Edit > Select All"

    def test_the_modifiers_pick_the_item(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        assert _find("cmd+shift+s").path == ("File", "Duplicate")
        assert _find("cmd+?").path == ("Edit", "Help Search")
        assert _find("cmd+option+s") is None

    def test_a_disabled_item_is_found(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        assert _find("cmd+p") == _menus().MenuItem(("File", "Print"))

    def test_a_submenu_is_searched_and_named(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        assert _find("cmd+g").path == ("Edit", "Find", "Find Next")

    def test_the_apple_menu_is_skipped(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        assert _find("cmd+shift+q") is None

    def test_the_first_match_in_menu_order_wins(self, fakes: _Fakes) -> None:
        _stage_bar(
            fakes,
            _APPLE,
            ("One", [{"title": "First", "char": "K"}]),
            ("Two", [{"title": "Second", "char": "K"}]),
        )
        assert _find("cmd+k").path == ("One", "First")

    def test_fn_and_caps_lock_are_left_out(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        assert _find("fn+cmd+s").path == ("File", "Save")
        assert _find("capslock+cmd+s").path == ("File", "Save")

    def test_a_title_is_flattened_and_clipped(self, fakes: _Fakes) -> None:
        long = "Save\nas " + "x" * 200
        _stage_bar(fakes, _APPLE, ("", [{"title": long, "char": "S"}]))
        item = _find("cmd+s")
        assert item.path[0] == _menus().UNTITLED_MENU
        assert "\n" not in item.path[1]
        assert len(item.path[1]) <= _menus().MENU_TITLE_LIMIT + 1

    def test_a_chord_without_cmd_reads_nothing(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        assert _find("ctrl+s") is None
        assert _reads(fakes, "AXMenuBar") == []

    def test_no_menu_bar_is_none(self, fakes: _Fakes) -> None:
        assert _find("cmd+s") is None

    def test_a_menu_bar_that_is_not_an_element_is_none(self, fakes: _Fakes) -> None:
        fakes.ax.attrs[(_H_ELEMENT, "AXMenuBar")] = fakes.new_string("not an element")
        assert _find("cmd+s") is None

    def test_a_read_that_raises_is_none(self, fakes: _Fakes, monkeypatch) -> None:
        _stage_textedit(fakes)

        def boom(*_args: Any, **_kwargs: Any) -> str:
            raise OSError("the app went away")

        monkeypatch.setattr(macos_ffi, "ax_str", boom)
        assert _find("cmd+s") is None


class TestTheBounds:
    @staticmethod
    def _wide(fakes: _Fakes, at: int) -> None:
        items = [{"title": f"Item {n}"} for n in range(at)] + [{"title": "Target", "char": "K"}]
        _stage_bar(fakes, _APPLE, ("Wide", items))

    def test_the_item_bound_stops_the_walk(self, fakes: _Fakes, monkeypatch) -> None:
        monkeypatch.setattr(_menus(), "MAX_MENU_ITEMS", 3)
        self._wide(fakes, 2)
        assert _find("cmd+k").path == ("Wide", "Target")

    def test_an_item_past_the_bound_names_nothing(self, fakes: _Fakes, monkeypatch) -> None:
        monkeypatch.setattr(_menus(), "MAX_MENU_ITEMS", 3)
        self._wide(fakes, 3)
        assert _find("cmd+k") is None

    def test_the_time_budget_stops_the_walk(self, fakes: _Fakes) -> None:
        self._wide(fakes, 2)
        assert _find("cmd+k", clock=_Clock(0.0)).path == ("Wide", "Target")
        budget = _menus().MENU_READ_BUDGET_SECS
        assert _find("cmd+k", clock=_Clock(0.0, 0.0, budget * 2)) is None

    def test_the_depth_bound_stops_the_walk(self, fakes: _Fakes, monkeypatch) -> None:
        monkeypatch.setattr(_menus(), "MAX_MENU_DEPTH", 2)
        deep = {"title": "Two", "submenu": [{"title": "Deep", "char": "J"}]}
        _stage_bar(
            fakes,
            _APPLE,
            ("Menu", [{"title": "One", "submenu": [{"title": "Near", "char": "K"}, deep]}]),
        )
        assert _find("cmd+k").path == ("Menu", "One", "Near")
        assert _find("cmd+j") is None

    @pytest.mark.parametrize("chord", ["cmd+s", "cmd+g", "cmd+k"], ids=["match", "submenu", "none"])
    def test_every_reference_is_released(self, fakes: _Fakes, chord: str) -> None:
        _stage_textedit(fakes)
        before = sorted(fakes.heap.live)
        _find(chord)
        assert sorted(fakes.heap.live) == before

    def test_a_stopped_walk_releases_every_reference(self, fakes: _Fakes, monkeypatch) -> None:
        monkeypatch.setattr(_menus(), "MAX_MENU_ITEMS", 3)
        self._wide(fakes, 5)
        before = sorted(fakes.heap.live)
        assert _find("cmd+k") is None
        assert sorted(fakes.heap.live) == before


# ── what keeps the key route ──


def _bundle(tmp_path: Path, bundle_id: str, *, electron: bool = False) -> str:
    bundle = tmp_path / "Target.app"
    (bundle / "Contents").mkdir(parents=True)
    with (bundle / "Contents" / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleIdentifier": bundle_id, "CFBundleName": "Target"}, handle)
    if electron:
        (bundle / "Contents" / "Frameworks" / "Electron Framework.framework").mkdir(parents=True)
    return str(bundle)


class TestTheKeyRoute:
    @pytest.mark.parametrize(
        "bundle_id", ["com.apple.Safari", "com.google.Chrome", "org.mozilla.firefox"]
    )
    def test_a_browser_keeps_it(self, tmp_path: Path, monkeypatch, bundle_id: str) -> None:
        bundle = _bundle(tmp_path, bundle_id)
        monkeypatch.setattr(apps_macos, "bundle_of", lambda pid: bundle)
        assert _menus().keeps_key_route(_APP.pid) is True

    def test_an_electron_app_keeps_it(self, tmp_path: Path, monkeypatch) -> None:
        bundle = _bundle(tmp_path, "dev.kirocrew.notes", electron=True)
        monkeypatch.setattr(apps_macos, "bundle_of", lambda pid: bundle)
        assert _menus().keeps_key_route(_APP.pid) is True

    def test_a_native_app_does_not(self, tmp_path: Path, monkeypatch) -> None:
        bundle = _bundle(tmp_path, "com.apple.TextEdit")
        monkeypatch.setattr(apps_macos, "bundle_of", lambda pid: bundle)
        assert _menus().keeps_key_route(_APP.pid) is False

    def test_no_bundle_does_not(self, monkeypatch) -> None:
        monkeypatch.setattr(apps_macos, "bundle_of", lambda pid: "")
        assert _menus().keeps_key_route(_APP.pid) is False

    def test_a_check_that_raises_does_not(self, monkeypatch) -> None:
        def boom(pid: int) -> str:
            raise OSError("no such process")

        monkeypatch.setattr(apps_macos, "bundle_of", boom)
        assert _menus().keeps_key_route(_APP.pid) is False

    def test_the_bundle_is_read_fresh_from_the_pid(self, fakes: _Fakes, monkeypatch) -> None:
        fakes.proc.paths[_APP.pid] = "/Applications/TextEdit.app/Contents/MacOS/TextEdit"
        assert apps_macos.bundle_of(_APP.pid) == "/Applications/TextEdit.app"
        assert apps_macos.bundle_of(_APP.pid + 1) == ""

        def boom(pid: int) -> str:
            raise OSError("proc_pidpath failed")

        monkeypatch.setattr(macos_ffi, "executable_path", boom)
        assert apps_macos.bundle_of(_APP.pid) == ""


# ── which chords are a background app's shortcuts ──


class TestTheItem:
    @staticmethod
    def _ask(spec: str, frontmost: "bool | None") -> "str | None":
        keycode, flags = keymap.parse_key(spec)
        item = _menus().background_item(_APP, keycode, flags, frontmost, us_table())
        return item and item.label

    def test_a_background_menu_shortcut_is_found(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        assert self._ask("cmd+s", False) == "File > Save"
        assert self._ask("cmd+s", None) == "File > Save", "it may not be in front"

    def test_a_disabled_item_counts(self, fakes: _Fakes) -> None:
        """Items stay as they were when the menu was last open: measured, a Copy that
        worked read as disabled."""
        _stage_textedit(fakes)
        assert self._ask("cmd+p", False) == "File > Print"

    def test_the_frontmost_app_reads_no_menu(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        assert self._ask("cmd+s", True) is None
        assert _reads(fakes, "AXMenuBar") == []

    def test_a_browser_or_electron_app_reads_no_menu(self, fakes: _Fakes, monkeypatch) -> None:
        _stage_textedit(fakes)
        monkeypatch.setattr(_menus(), "keeps_key_route", lambda pid: True)
        assert self._ask("cmd+s", False) is None
        assert _reads(fakes, "AXMenuBar") == []

    @pytest.mark.parametrize("spec", ["cmd+k", "s"], ids=["no item", "no Cmd"])
    def test_any_other_key_is_none(self, fakes: _Fakes, spec: str) -> None:
        _stage_textedit(fakes)
        assert self._ask(spec, False) is None

    @pytest.mark.parametrize(
        ("spec", "identifier", "why"),
        [
            ("cmd+shift+k", "performClose:", "WHY_LEAVES"),
            ("ctrl+cmd+k", "QuitApplication_MenuItem", "WHY_LEAVES"),
            ("cmd+alt+m", "miniaturizeAll:", "WHY_LEAVES"),
            ("cmd+z", "hide:", "WHY_LEAVES"),
            ("cmd+shift+k", "_NS:430", "WHY_UNNAMED"),
            ("cmd+q", "_NS:522", "WHY_UNNAMED"),
            ("cmd+w", "", "WHY_UNNAMED"),
            ("cmd+shift+h", "_NS:196", "WHY_UNNAMED"),
            ("cmd+shift+s", "", "WHY_UNNAMED"),
            ("cmd+alt+m", "oui_performOfficeSpaceMenuAction:", None),
            ("cmd+k", "insertLink:", None),
            *((f"cmd+{key}", "_NS:1", None) for key in "nszacxvfbiu"),
            ("cmd+shift+n", "_NS:1", "WHY_UNNAMED"),
            ("cmd+shift+z", "", None),
            ("fn+cmd+s", "", None),
        ],
    )
    def test_an_item_goes_by_what_it_does_and_an_unnamed_one_by_an_editing_chord(
        self, spec, identifier, why
    ) -> None:
        _keycode, flags = keymap.parse_key(spec)
        item = _menus().MenuItem(("Menu", "Item"), identifier)
        assert _menus().why_not(item, spec, flags) == (getattr(_menus(), why) if why else "")


# ── through the driver and the service ──


def _staged_field(fakes: _Fakes) -> ElementRec:
    _stage_window(fakes, children=[{"role": "AXTextField", "title": "Name"}])
    snap = snapshot_macos.build_snapshot(_APP, _req())
    return next(r for r in snap.elements if r.role == "AXTextField")


def _focus_writes(fakes: _Fakes) -> list:
    writes = fakes.calls_named(fakes.ax, "AXUIElementSetAttributeValue")
    return [args for args in writes if args[1] == "AXFocused"]


class _Borrow:
    """The key-window borrow, recording what was posted while it was open."""

    def __init__(self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, *, works: bool) -> None:
        self.windows: "list[tuple[int, int]]" = []
        self.inside: "list[int]" = []
        #: The window that the app says has its keys.
        self.keys = _APP.window_id

        @contextmanager
        def key_window(pid: int, window_id: int):
            self.windows.append((pid, window_id))
            before = len(_posted(fakes))
            yield works
            self.inside.append(len(_posted(fakes)) - before)

        # What the app answers for its own focus: a plain field, in the window it was given.
        field = _stage_element(fakes, {"role": "AXTextField"})
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = field
        if (_H_ELEMENT, "AXWindows") not in fakes.ax.attrs:
            _stage_window(fakes)
        (window,) = fakes.heap.payload(fakes.ax.attrs[(_H_ELEMENT, "AXWindows")])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = window
        ids = macos_ffi.ax_window_id

        def window_id(element: Any) -> int:
            return self.keys if fakes.ax._id(element) == window else ids(element)

        monkeypatch.setattr(macos_ffi, "ax_window_id", window_id)
        monkeypatch.setattr(macos_skylight, "key_window", key_window)
        ManualClock().install(monkeypatch, macos_driver.type_text_macos)


@pytest.mark.usefixtures("keys")
class TestThroughTheDriver:
    @pytest.mark.parametrize("element", [False, True], ids=["the window", "an element"])
    def test_a_background_menu_shortcut_goes_into_the_named_window(
        self, fakes: _Fakes, monkeypatch, element: bool
    ) -> None:
        field = _staged_field(fakes)
        rec = field if element else None
        _stage_textedit(fakes)
        _active(fakes, False)
        borrow = _Borrow(fakes, monkeypatch, works=True)
        result = macos_driver.MacOSBackend().press_key(_APP, rec, "cmd+a")
        assert result.ok is True, result.text
        assert borrow.windows == [(_APP.pid, _APP.window_id)]
        assert borrow.inside == [len(_posted(fakes))] and _posted(fakes)
        assert 'the shortcut for "Edit > Select All"' in result.text
        assert "What it did there is not checked" in result.text
        assert "macOS may ignore" not in result.text
        assert len(_focus_writes(fakes)) == int(element)
        assert fakes.calls_named(fakes.ax, "AXUIElementPerformAction") == []

    @pytest.mark.parametrize("sent", [True, False], ids=["sent", "stopped after the focus"])
    @pytest.mark.parametrize("front", [True, False, None])
    def test_a_focus_written_as_the_app_came_to_the_front_is_reported(
        self, fakes: _Fakes, monkeypatch, front: "bool | None", sent: bool
    ) -> None:
        """The person's next key goes there, whatever was read before the borrow."""
        rec = _staged_field(fakes)
        _stage_textedit(fakes)
        _active(fakes, False)
        _Borrow(fakes, monkeypatch, works=True)
        typing = macos_driver.type_text_macos
        focus, stopped = typing.focus, []

        def comes_forward(app: Any, element: Any) -> Any:
            _active(fakes, bool(front))
            if front is None:
                fakes.ax.attrs[(_H_ELEMENT, "AXFrontmost")] = macos_ffi.AX_ERR_API_DISABLED
            written = focus(app, element)
            stopped.append(not sent)
            return written

        monkeypatch.setattr(typing, "focus", comes_forward)
        call = served_call.ServedCall(refusal=lambda: "stopped" if any(stopped) else None)
        with served_call.serving(call):
            result = macos_driver.MacOSBackend().press_key(_APP, rec, "cmd+a")
        assert (result.ok, bool(_posted(fakes))) == (sent, sent), result.text
        assert len(_focus_writes(fakes)) == 1
        assert result.took_focus is front

    @pytest.mark.parametrize("panel", [True, False], ids=["a panel", "the app names none"])
    def test_a_window_without_the_keys_gets_no_shortcut(
        self, fakes: _Fakes, monkeypatch, panel: bool
    ) -> None:
        """An Undo would change what the person turned to. The main window is no answer."""
        rec = _staged_field(fakes)
        _stage_textedit(fakes)
        _active(fakes, False)
        borrow = _Borrow(fakes, monkeypatch, works=True)
        window = fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")]
        if panel:
            fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = fakes.new_element()
        else:
            fakes.ax.attrs.pop((_H_ELEMENT, "AXFocusedWindow"))
        fakes.ax.attrs[(_H_ELEMENT, "AXMainWindow")] = window
        result = macos_driver.MacOSBackend().press_key(_APP, rec, "cmd+z")
        assert (result.ok, _posted(fakes), len(borrow.windows)) == (False, [], 1)
        assert "it is not confirmed that the keys" in result.text

    def test_a_stop_while_the_window_was_asked_for_sends_no_shortcut(
        self, fakes: _Fakes, monkeypatch
    ) -> None:
        _stage_textedit(fakes)
        _active(fakes, False)
        _Borrow(fakes, monkeypatch, works=True)
        check, stopped = macos_driver.type_text_macos.check_keys, []

        def slow(app: Any) -> None:
            check(app)
            stopped.append(True)

        monkeypatch.setattr(macos_driver.type_text_macos, "check_keys", slow)
        call = served_call.ServedCall(refusal=lambda: "stopped" if stopped else None)
        with served_call.serving(call):
            result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+z")
        assert (result.ok, result.text, _posted(fakes)) == (False, "stopped", [])

    def test_new_goes_into_the_window_of_an_app_that_numbers_its_items(
        self, fakes: _Fakes, monkeypatch
    ) -> None:
        """TextEdit: a document that is open is left alone, and the new one gets the text."""
        rec = _staged_field(fakes)
        _stage_bar(fakes, _APPLE, ("File", [{"title": "New", "char": "N", "id": "_NS:27"}]))
        _active(fakes, False)
        borrow = _Borrow(fakes, monkeypatch, works=True)
        result = macos_driver.MacOSBackend().press_key(_APP, rec, "cmd+n")
        assert result.ok and 'the shortcut for "File > New"' in result.text
        assert len(_posted(fakes)) == 2 and borrow.windows == [(_APP.pid, _APP.window_id)]

    @pytest.mark.parametrize("identifier", ["performClose:", "_NS:430"])
    def test_a_close_on_another_chord_is_refused(
        self, fakes: _Fakes, monkeypatch, identifier: str
    ) -> None:
        close = {"title": "Schließen", "char": "K", "mods": _SHIFT, "id": identifier}
        _stage_bar(fakes, _APPLE, ("Ablage", [close]))
        _active(fakes, False)
        borrow = _Borrow(fakes, monkeypatch, works=True)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+shift+k")
        assert (result.ok, _posted(fakes), borrow.windows) == (False, [], [])
        assert "bring the app to the front" in result.text

    @pytest.mark.parametrize("spec", ["cmd+w", "cmd+s"])
    def test_a_shortcut_that_closes_or_has_no_window_sends_nothing(
        self, fakes: _Fakes, monkeypatch, spec: str
    ) -> None:
        rec = _staged_field(fakes)
        _stage_textedit(fakes)
        _active(fakes, False)
        borrow = _Borrow(fakes, monkeypatch, works=spec == "cmd+w")
        result = macos_driver.MacOSBackend().press_key(_APP, rec, spec)
        assert result.ok is False
        assert result.took_focus is False
        assert "nothing was sent" in result.text
        assert _posted(fakes) == []
        assert _focus_writes(fakes) == [], "the person's next key would go there"
        assert len(borrow.windows) == (0 if spec == "cmd+w" else 1)

    def test_the_same_call_in_front_goes_as_before(self, fakes: _Fakes) -> None:
        rec = _staged_field(fakes)
        _stage_textedit(fakes)
        _active(fakes, True)
        sent = macos_driver.MacOSBackend().press_key(_APP, rec, "cmd+a")
        assert sent.ok is True and sent.took_focus is True
        assert len(_focus_writes(fakes)) == 1, "the same call in front writes the focus"

    def test_the_frontmost_app_gets_the_key(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        _active(fakes, True)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+a")
        assert result.ok is True
        assert result.text == "sent cmd+a"
        assert _posted(fakes)
        assert _reads(fakes, "AXMenuBar") == []

    def test_a_chord_no_item_carries_is_sent_with_the_caveat(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        _active(fakes, False)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+k")
        assert result.ok is True
        assert _posted(fakes)
        assert "was not the frontmost app when the shortcut was sent" in result.text
        assert "arrow keys" in result.text and 'click_method "sky_click"' in result.text
        assert "to the front" not in result.text
        assert len(_reads(fakes, "AXFrontmost")) == 1

    def test_the_caveat_says_when_the_app_was_behind(self, fakes: _Fakes) -> None:
        """The caveat is the probe read before the post, so it is said in the past: the
        same reply can then say, true as well, that the app came to the front after."""
        _stage_textedit(fakes)
        _active(fakes, False)
        svc = ComputerUseService(backend=macos_driver.MacOSBackend(), idx=SnapshotIndex())
        sent = svc.press_key(_APP, None, "cmd+k")
        _active(fakes, True)
        reply = svc.front_take(_APP, False, sent)
        assert "came to the front during the call" in reply
        assert f"'{_APP.name}' was not the frontmost app when the shortcut was sent" in reply
        assert "is not the frontmost app" not in reply

    def test_a_browser_gets_the_key_with_the_caveat(self, fakes: _Fakes, monkeypatch) -> None:
        _stage_textedit(fakes)
        _active(fakes, False)
        monkeypatch.setattr(_menus(), "keeps_key_route", lambda pid: True)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+a")
        assert result.ok is True
        assert _posted(fakes)
        assert "was not the frontmost app when the shortcut was sent" in result.text

    def test_a_plain_key_reads_no_menu(self, fakes: _Fakes) -> None:
        _stage_textedit(fakes)
        _active(fakes, False)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "s")
        assert result.ok is True
        assert _reads(fakes, "AXMenuBar") == []

    def test_the_service_raises_the_refusal(self, fakes: _Fakes, monkeypatch) -> None:
        _stage_textedit(fakes)
        _active(fakes, False)
        _Borrow(fakes, monkeypatch, works=False)
        svc = ComputerUseService(backend=macos_driver.MacOSBackend(), idx=SnapshotIndex())
        with pytest.raises(ComputerUseError, match='"File > Save"'):
            svc.press_key(_APP, None, "cmd+s")
        assert _posted(fakes) == []


# ── what each reader is told ──


def _flat(path: str) -> str:
    return " ".join((_ROOT / path).read_text(encoding="utf-8").replace("**", "").split())


def test_every_reader_is_told() -> None:
    spec = _flat("docs/system-specs/modules/computer-use.md")
    assert (
        "A background Cmd chord that is a menu shortcut goes into the named window on macOS" in spec
    )
    assert "| A macOS Cmd chord that is a menu shortcut of a background native app |" in spec
    assert "| `computer_use/menu_bar_macos.py` |" in spec
    assert "A Cmd chord asks before anything is sent" in spec
    guide = _flat("src/kiro_crew/docs/computer-use.md")
    assert "Browsers, Electron apps and the app you have in front still get the shortcut" in guide
    refusals = _flat("src/kiro_crew/builtin_skills/computer-use/references/refusals.md")
    assert "it is the shortcut for the menu item" in refusals
    assert "it is the shortcut for the menu item" in _menus().REFUSAL_BACKGROUND_MENU_CHORD
