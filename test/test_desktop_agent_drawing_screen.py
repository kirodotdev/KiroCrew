"""``computer_use.drawing_screen_macos``: which windows and prompts a reading of the screen has,
and what makes it no reading. The calls into macOS are fakes."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from test_desktop_agent_drawing import MAIN, SIDE, _mark

from kiro_crew.computer_use import drawing_screen_macos as ds
from kiro_crew.computer_use import macos_ffi, macos_keyboard_layout, point_guard_macos


def _row(
    number: int, pid: int, layer: int = 0, bounds: Any = (0, 0, 10, 10), alpha: Any = 1.0
) -> Any:
    return macos_ffi.WindowInfo(number, pid, f"owner{pid}", "", layer, bounds, alpha)


def _unread(pid: int) -> Any:
    return replace(_row(1, pid, bounds=None), unread=True)


@pytest.fixture
def mac(monkeypatch) -> Any:
    facts = SimpleNamespace(
        rows=[_row(1, 9, 25), _row(2, 10), _row(3, 11, alpha=0.0)],
        displays={7: MAIN},
        paths={9: "/System/x/WindowServer", 10: "/Applications/Editor.app/Contents/MacOS/Editor"},
        sharing=frozenset(),
        secure=lambda: False,
    )
    monkeypatch.setattr(macos_keyboard_layout, "secure_entry", lambda: facts.secure())
    monkeypatch.setattr(macos_ffi, "active_displays", lambda: facts.displays)
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: facts.paths.get(pid, ""))
    monkeypatch.setattr(
        point_guard_macos,
        "on_screen_windows",
        lambda *, titles: tuple(facts.rows) if titles is False else 1 / 0,
    )
    monkeypatch.setattr(point_guard_macos, "sharing_indicator_ids", lambda rows: facts.sharing)
    return facts


def test_the_screen_has_the_normal_windows_that_can_be_seen(mac) -> None:
    screen = ds.read()
    assert (screen.displays, screen.ids) == ((MAIN,), (7,))
    assert not (screen.prompt or screen.settings)
    assert screen.windows == (ds.WindowAt(2, 10, (0, 0, 10, 10)),)
    mac.sharing = frozenset({2})
    assert ds.read().windows == ()


PROMPTS = [
    # The lock screen.
    "CoreServices/loginwindow.app/Contents/MacOS/loginwindow",
    "CoreServices/UserNotificationCenter.app/Contents/MacOS/UserNotificationCenter",
    "CoreServices/NetAuthAgent.app/Contents/MacOS/NetAuthAgent",
    "CoreServices/CoreServicesUIAgent.app/Contents/MacOS/CoreServicesUIAgent",
    "Frameworks/Security.framework/Versions/A/MachServices/SecurityAgent.bundle/SecurityAgent",
    "CoreServices/SomethingNew.app/Contents/MacOS/SomethingNew",
    "CoreServices/AirPlayUIAgent.app/Contents/MacOS/AirPlayUIAgent",
    "Frameworks/QuickLookUI.framework/Versions/A/XPCServices/QuickLookUIService.xpc/QuickLookUIService",
    "CoreServices/Applications/Keychain Access.app/Contents/MacOS/Keychain Access",
    "/System/Applications/Utilities/Keychain Access.app/Contents/MacOS/Keychain Access",
    "/System/Applications/Passwords.app/Contents/MacOS/Passwords",
    "/System/Applications/Passwords.app/Contents/PlugIns/Fill.appex/Contents/MacOS/Fill",
    "/System/Volumes/Preboot/Cryptexes/App/System/Applications/Passwords.app/Contents/MacOS/Passwords",
    "/System/Applications/Utilities/Migration Assistant.app/Contents/MacOS/Migration Assistant",
    "/System/Applications/Siri.app/Contents/MacOS/Siri",
    "CoreServices/Applications/Ticket Viewer.app/Contents/MacOS/Ticket Viewer",
    "CoreServices/Applications/Directory Utility.app/Contents/MacOS/Directory Utility",
]
BIG = (0, 0, 420, 200)


@pytest.mark.parametrize("name", PROMPTS)
@pytest.mark.parametrize("layer", [0, 8, 1000])
def test_a_prompt_is_known_by_its_program_on_any_layer(mac, name, layer) -> None:
    mac.rows.append(_row(4, 12, layer, BIG))
    mac.paths[12] = name if name.startswith("/") else f"/System/Library/{name}"
    assert ds.read().prompt
    # One that shows nothing, or has no room for a question.
    for hidden in (_row(4, 12, layer, BIG, alpha=0.0), _row(4, 12, layer, (0, 0, 30, 30))):
        mac.rows[-1] = hidden
        assert not ds.read().prompt


@pytest.mark.parametrize(
    "path",
    [
        "/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder",
        "/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock",
        "/System/Library/CoreServices/ControlCenter.app/Contents/MacOS/ControlCenter",
        "/System/Applications/Notes.app/Contents/MacOS/Notes",
        "/System/Applications/Utilities/Screen Sharing.app/Contents/MacOS/Screen Sharing",
        "/System/Volumes/Preboot/Cryptexes/App/System/Applications/Safari.app/Contents/MacOS/Safari",
        "/System/Library/Input Methods/SCIM.app/Contents/MacOS/SCIM",
        "/Applications/Some.app/Contents/MacOS/SecurityAgent",
        *[f"{path}Contents/MacOS/x" for path in ds.UTILITIES],
    ],
)
def test_an_ordinary_program_is_no_prompt(mac, path) -> None:
    mac.rows.append(_row(4, 12, 0, BIG))
    mac.paths[12] = path
    assert not ds.read().prompt


def test_every_window_covers_but_the_desktops_own_and_kiro_crews(mac) -> None:
    import os

    mac.paths[12] = "/Applications/Editor.app/Contents/MacOS/Editor"
    mac.paths[os.getppid()] = "/Applications/Kiro Crew.app/Contents/MacOS/Kiro Crew"
    mac.rows = [
        _row(5, os.getppid(), 3, BIG),
        _row(6, 12, 8, BIG),
        _row(1, 9, 25, BIG),
        _row(7, os.getppid(), 0, BIG),
        _row(2, 10, 0, BIG),
    ]
    assert [(w.window_id, w.layer) for w in ds.read().windows] == [(6, 8), (7, 0), (2, 0)]


def test_a_window_whose_place_cannot_be_read_covers_all_below_it(mac) -> None:
    mac.rows = [_row(2, 10, bounds=(0, 0, 90, 90)), _unread(10), _row(5, 10, bounds=(0, 0, 50, 50))]
    screen = ds.read()
    front, unread, below = screen.windows
    mark = _mark((10.0, 10.0, 20.0, 5.0))
    assert ds.why_not(mark, front, screen) == ""
    assert ds.why_not(mark, below, screen) == ds.WHY_COVERED
    # And nothing is known to be on it.
    assert unread.bounds == ds.EVERYWHERE


def test_a_window_whose_program_cannot_be_read_counts_as_a_prompt(mac) -> None:
    # Its shown name does not help: macOS translates it.
    mac.rows.append(macos_ffi.WindowInfo(4, 12, "Notes", "", 0, BIG))
    assert ds.read().prompt


def test_system_settings_is_known_by_its_place_on_the_system_volume(mac) -> None:
    mac.rows += [_row(5, 13, 0, (1, 2, 3, 4)), _row(6, 14, 0, (5, 6, 7, 8))]
    mac.paths[13] = "/System/Applications/System Settings.app/Contents/MacOS/System Settings"
    mac.paths[14] = "/Users/x/System Settings.app/Contents/MacOS/System Settings"
    assert ds.read().settings == ((1, 2, 3, 4),)


@pytest.mark.parametrize(
    "change",
    [
        {"displays": {}},
        {"rows": []},
        {"rows": [_unread(13)]},
        {"rows": [_unread(14)]},
        {"rows": None},
    ],
)
def test_a_screen_that_cannot_be_read_whole_is_no_screen(mac, change) -> None:
    mac.paths[13] = "/System/Applications/System Settings.app/Contents/MacOS/System Settings"
    mac.paths[14] = "/System/Library/CoreServices/Asks.app/Contents/MacOS/Asks"
    vars(mac).update(change)
    with pytest.raises(ds.ScreenUnreadable):
        ds.read()


def test_a_window_of_no_size_does_not_stop_a_drawing(mac) -> None:
    mac.paths[14] = "/System/Library/CoreServices/Asks.app/Contents/MacOS/Asks"
    mac.rows += [_row(4, 10, bounds=None), _row(5, 14, bounds=None)]
    assert len(ds.read().windows) == 1


def test_a_rectangle_is_on_the_display_that_holds_its_middle() -> None:
    assert ds.display_of((1300, 10, 400, 10), (MAIN, SIDE)) == SIDE
    assert ds.display_of((1300, 10, 200, 10), (MAIN, SIDE)) == MAIN
    assert ds.display_of((-500, 10, 520, 10), (MAIN, SIDE)) == MAIN
    assert ds.display_of((9000, 10, 5, 5), (MAIN, SIDE)) is None


@pytest.mark.parametrize(
    "error, sizes, answer",
    [
        (0, [(0, 0, 9, 9), (9, -5, 8, 6)], {0: (0, 0, 9, 9), 1: (9, -5, 8, 6)}),
        (1001, [(0, 0, 1440, 900)], {}),
        (0, [(0, 0, 1440, 900), (0, 0, 0, 0)], {}),
        (0, [], {}),
    ],
)
def test_the_displays_are_all_read_or_none(monkeypatch, error, sizes, answer) -> None:
    def listed(_most: int, ids: Any, count: Any) -> int:
        for index in range(len(sizes)):
            ids[index] = index
        count._obj.value = len(sizes)
        return error

    def bounds(display: int) -> Any:
        x, y, width, height = sizes[display]
        return macos_ffi.CGRect(macos_ffi.CGPoint(x, y), macos_ffi.CGSize(width, height))

    cg = SimpleNamespace(CGGetActiveDisplayList=listed, CGDisplayBounds=bounds)
    monkeypatch.setattr(macos_ffi, "_frameworks", lambda: SimpleNamespace(cg=cg))
    assert macos_ffi.active_displays() == answer


@pytest.mark.parametrize("on", [True, False])
def test_the_screen_says_whether_secure_entry_is_on(mac, on) -> None:
    mac.secure = lambda: on
    assert ds.read().secure is on


def test_secure_entry_that_cannot_be_read_is_no_screen(mac) -> None:
    mac.secure = None
    with pytest.raises(ds.ScreenUnreadable):
        ds.read()
