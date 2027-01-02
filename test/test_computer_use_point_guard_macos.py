"""The macOS real-pointer guard (``computer_use/point_guard_macos.py``).

A ``global`` click or drag warps the operator's real cursor and posts to the HID tap,
so the window server hands each event to whatever is under the pixel.
``point_verdict`` decides whether every posted point reaches the authorized app. The
Dock keeps a full-display layer-20 window above every app, so a guard that stops on
the first rectangle containing the point refuses every ``global`` gesture; this one
looks past that window only when it identifies it, and every grant also needs
accessibility to name the target's own layer-0 window at the point.

The window lists below are reduced from window lists recorded on a real Mac
(macOS 26.7.3, one 1728x1117 display): the resting desktop with TextEdit open, Mission
Control, App Exposé, Show Desktop, and a magnified Dock. Points carry what the window
server and accessibility answered there. Each refusal the guard makes is pinned by a
case that fails if its clause is deleted. Everything runs on fakes: the facade stubs
of ``point_facts`` over the fake frameworks, or the fake frameworks alone for the FFI
helpers, so no case loads a native library or moves a pointer, and every case runs on
Linux.
"""

from __future__ import annotations

import ctypes
import dataclasses

import pytest
from computer_use_point_guard_helpers import (  # noqa: F401 -- fixtures are requested by name
    DISPLAY,
    STUBBED_FACTS,
    PointFacts,
    point_facts_fixture,
)
from computer_use_snapshot_macos_helpers import fakes_fixture  # noqa: F401 -- by name
from test_computer_use_apps import DOCK_EXECUTABLE as APPS_SUITE_DOCK_EXECUTABLE
from test_computer_use_apps import SHARING_INDICATOR_SERVICE
from test_computer_use_ffi import _Fakes, bound_before_read

from kiro_crew.computer_use import (
    apps_macos,
    cursor_motion,
    macos_driver,
    macos_ffi,
    point_guard_macos,
)
from kiro_crew.computer_use.point_guard_macos import (
    CORNER_GUARD_PT,
    DOCK_BACKING_TITLE,
    DOCK_EXECUTABLE,
    PointVerdict,
    point_verdict,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_GLOBAL,
    DRAG_PATH_CURVED,
    AppRef,
    ClickRequest,
    DragRequest,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID

# The fake frameworks replace ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

AXHit = macos_ffi.AXHit

DOCK_PID = 888
TEXTEDIT_PID = 4101
KIRO_CREW_PID = 4102
PREVIEW_PID = 4103
MAIL_PID = 4104
FINDER_PID = 4105
WINDOW_SERVER_PID = 4106
CONTROL_CENTER_PID = 4107
TERMINAL_PID = 4108
NOTES_PID = 4109
SPOTLIGHT_PID = 999
NOTIFICATION_PID = 998
#: Read on macOS 26, and compared with the product's own constant below.
NOTIFICATION_CENTER_EXECUTABLE = (
    "/System/Library/CoreServices/NotificationCenter.app/Contents/MacOS/NotificationCenter"
)
#: The process that served the hosted menu extra at (1400, 5).
MENU_EXTRA_PID = 1250
#: The label of a refusal the guard made because a fact raised.
UNREADABLE = "what is under that point could not be read"
#: The label of a refusal the guard made because the window list changed under a point
#: while accessibility was asked.
MOVED = "the window there moved or changed while accessibility was asked"


def _win(window_id, pid, owner, layer, bounds, title=""):
    return macos_ffi.WindowInfo(
        window_id=window_id,
        pid=pid,
        owner_name=owner,
        title=title,
        layer=layer,
        bounds=tuple(float(v) for v in bounds),
    )


BACKING = _win(7, DOCK_PID, "Dock", 20, DISPLAY, title="Dock")
MENU_BAR = _win(30489, WINDOW_SERVER_PID, "Window Server", 24, (0, 0, 1728, 33), "Menubar")
TEXTEDIT = _win(30806, TEXTEDIT_PID, "TextEdit", 0, (185, 83, 656, 422))
KIRO_CREW = _win(25377, KIRO_CREW_PID, "Kiro Crew", 0, (74, 33, 1654, 1084))
PREVIEW = _win(24347, PREVIEW_PID, "Preview", 0, (63, 33, 1410, 1084))
#: Read on macOS 26 with no notification and no panel shown.
NOTIFICATIONS = _win(10, NOTIFICATION_PID, "Notification Center", 21, DISPLAY)
SPOTLIGHT = _win(26, SPOTLIGHT_PID, "Spotlight", 23, (442, 271, 844, 577))


def _desktop():
    """The resting desktop with TextEdit open, front to back."""
    return [
        _win(54, CONTROL_CENTER_PID, "Control Center", 25, (1387, 0, 72, 33)),
        _win(34, CONTROL_CENTER_PID, "Control Center", 25, (1581, 0, 149, 33)),
        MENU_BAR,
        BACKING,
        TEXTEDIT,
        KIRO_CREW,
        _win(396, MAIL_PID, "Mail", 0, (773, 33, 955, 1084)),
        PREVIEW,
        _win(22982, FINDER_PID, "Finder", 0, (131, 113, 1254, 804)),
    ]


def _mission_control():
    """Mission Control: an untitled layer-20 and a layer-18 Dock window join the backing."""
    return [
        BACKING,
        _win(30810, DOCK_PID, "Dock", 20, DISPLAY),
        _win(30809, DOCK_PID, "Dock", 18, DISPLAY),
        _win(30744, TERMINAL_PID, "Terminal", 0, (70, 226, 207, 120)),
        _win(18965, NOTES_PID, "Notes", 0, (797, 561, 398, 261)),
    ]


def _app_expose():
    """App Exposé: a layer-18 Dock window above Terminal's arranged windows."""
    return [
        BACKING,
        _win(30865, DOCK_PID, "Dock", 18, DISPLAY),
        _win(30852, TERMINAL_PID, "Terminal", 0, (630, 579, 526, 305)),
        _win(30794, TERMINAL_PID, "Terminal", 0, (88, 579, 526, 305)),
        _win(30744, TERMINAL_PID, "Terminal", 0, (88, 52, 526, 305)),
    ]


def _show_desktop():
    """Show Desktop: every app pushed off screen but a sliver at x=1716."""
    return [
        BACKING,
        _win(30866, DOCK_PID, "Dock", 18, DISPLAY),
        _win(396, MAIL_PID, "Mail", 0, (1716, 33, 832, 1084)),
        _win(25377, KIRO_CREW_PID, "Kiro Crew", 0, (1716, 33, 1654, 1084)),
    ]


def _magnified():
    """A magnified Dock: the strip reaches past x=70, over Preview, which starts at x=8."""
    return [
        BACKING,
        _win(30860, TERMINAL_PID, "Terminal", 0, (235, 240, 860, 499)),
        _win(396, MAIL_PID, "Mail", 0, (896, 33, 832, 1084)),
        KIRO_CREW,
        _win(24347, PREVIEW_PID, "Preview", 0, (8, 34, 1663, 1084)),
    ]


#: ``(fixture, point, window the window server gave the click to, accessibility's
#: (pid, window id) there or None for an AX error)``. Window 14 is Finder's desktop,
#: which the on-screen window list excludes.
RECORDED = [
    (_desktop, (700.0, 12.0), 30489, (TEXTEDIT_PID, 0)),
    (_desktop, (1650.0, 15.0), 34, (CONTROL_CENTER_PID, 0)),
    (_desktop, (1400.0, 5.0), 54, (MENU_EXTRA_PID, 0)),
    (_desktop, (20.0, 50.0), 14, (FINDER_PID, 0)),
    (_desktop, (30.0, 1100.0), 14, (FINDER_PID, 0)),
    (_desktop, (38.0, 94.0), 7, (DOCK_PID, 7)),
    (_desktop, (38.0, 542.0), 7, (DOCK_PID, 7)),
    (_desktop, (38.0, 1055.0), 7, (DOCK_PID, 7)),
    (_desktop, (5.0, 500.0), 7, None),
    (_desktop, (64.0, 500.0), 24347, (PREVIEW_PID, 24347)),
    (_desktop, (72.0, 500.0), 25377, (KIRO_CREW_PID, 25377)),
    (_desktop, (900.0, 600.0), 25377, (KIRO_CREW_PID, 25377)),
    (_desktop, (300.0, 300.0), 30806, (TEXTEDIT_PID, 30806)),
    (_desktop, (1500.0, 900.0), 25377, (KIRO_CREW_PID, 25377)),
    (_desktop, (1720.0, 1110.0), 25377, (KIRO_CREW_PID, 25377)),
    (_desktop, (513.0, 310.0), 30806, (TEXTEDIT_PID, 30806)),
    (_desktop, (513.0, 95.0), 30806, (TEXTEDIT_PID, 30806)),
    (_mission_control, (900.0, 600.0), 18965, (NOTES_PID, 18965)),
    (_mission_control, (70.0, 300.0), 30744, (TERMINAL_PID, 30744)),
    (_mission_control, (5.0, 600.0), 7, (DOCK_PID, 30810)),
    (_mission_control, (38.0, 94.0), 7, (DOCK_PID, 7)),
    (_app_expose, (900.0, 600.0), 30852, (TERMINAL_PID, 30852)),
    (_app_expose, (70.0, 300.0), 7, (DOCK_PID, 7)),
    (_app_expose, (200.0, 300.0), 30744, (TERMINAL_PID, 30744)),
    (_app_expose, (600.0, 600.0), 30794, (TERMINAL_PID, 30794)),
    (_show_desktop, (900.0, 600.0), 14, (FINDER_PID, 0)),
    (_show_desktop, (1720.0, 300.0), 30866, None),
    (_show_desktop, (1720.0, 600.0), 30866, None),
    (_magnified, (40.0, 300.0), 7, (DOCK_PID, 7)),
    (_magnified, (70.0, 300.0), 7, (DOCK_PID, 7)),
    (_magnified, (70.0, 50.0), 25377, (KIRO_CREW_PID, 25377)),
    (_magnified, (5.0, 50.0), 7, None),
    (_magnified, (900.0, 600.0), 30860, (TERMINAL_PID, 30860)),
]


def _recorded_hit(answer, asking_pid):
    """Accessibility's recorded answer, as ``ax_element_at`` returns it to *asking_pid*."""
    if answer is None:
        return None
    pid, window_id = answer
    return AXHit(pid=pid, window_id=window_id if pid == asking_pid else 0)


@pytest.fixture
def guard(fakes: _Fakes, point_facts: PointFacts) -> PointFacts:
    """The facade stubs, over the fake frameworks so an unstubbed fact never reaches macOS."""
    point_facts.paths[DOCK_PID] = DOCK_EXECUTABLE
    point_facts.paths[NOTIFICATION_PID] = NOTIFICATION_CENTER_EXECUTABLE
    return point_facts


def _desktop_guard(guard: PointFacts, windows=None) -> PointFacts:
    guard.use_windows(windows if windows is not None else _desktop())
    return guard


# ── the headline: the backing window is looked past when accessibility agrees ──


def test_a_click_through_the_backing_window_reaches_textedit(guard):
    # (513, 310) is the point a physical click was posted at: it passed through the
    # backing window to TextEdit, and accessibility named TextEdit's window there.
    _desktop_guard(guard)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict == PointVerdict(
        True, "the topmost window there is 'TextEdit' (layer 0, 656x422)", (513.0, 310.0)
    )
    assert apps_macos.point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]).granted is True


def test_the_walk_looks_past_the_backing_window_only_once_per_point(guard):
    # Two windows in a row that each pass every identification fact: the first is
    # looked past and the second decides, so the point refuses.
    twin = dataclasses.replace(BACKING, window_id=8, pid=DOCK_PID + 1)
    guard.paths[DOCK_PID + 1] = DOCK_EXECUTABLE
    windows = _desktop()
    windows.insert(windows.index(BACKING) + 1, twin)
    _desktop_guard(guard, windows)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict.granted is False
    assert verdict.label == "the topmost window there is 'Dock' (layer 20, 1728x1117)"


# ── each identification fact, alone, refuses ──


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"layer": 19}, "layer 19 is not the Dock's layer"),
        ({"title": ""}, "no readable title, as without Screen Recording"),
        ({"title": "Programmleiste"}, "a localized title"),
        ({"bounds": (0.0, 0.0, 1728.0, 1100.0)}, "bounds that are not the display"),
    ],
)
def test_a_backing_window_missing_one_fact_is_not_looked_past(guard, change, why):
    windows = [dataclasses.replace(BACKING, **change) if w is BACKING else w for w in _desktop()]
    _desktop_guard(guard, windows)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict.granted is False, why
    assert verdict.label.startswith("the topmost window there is 'Dock' (layer "), why


def test_a_dock_window_running_from_anywhere_else_is_not_looked_past(guard):
    guard.paths[DOCK_PID] = "/tmp/Dock.app/Contents/MacOS/Dock"
    _desktop_guard(guard)
    assert point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]).granted is False


def test_a_dock_hover_label_on_screen_stops_the_look_past(guard):
    # The label's own geometry was not recorded; what matters is that it is a second
    # on-screen window of the Dock's pid, away from the point.
    label = _win(31001, DOCK_PID, "Dock", 20, (80, 520, 90, 24))
    windows = _desktop()
    windows.insert(0, label)
    _desktop_guard(guard, windows)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict.granted is False
    assert verdict.label == "the topmost window there is 'Dock' (layer 20, 1728x1117)"


def _with_notifications(window=NOTIFICATIONS):
    windows = _desktop()
    windows.insert(windows.index(BACKING), window)
    return windows


def test_the_resting_notification_center_window_is_looked_past_with_the_docks(guard):
    _desktop_guard(guard, _with_notifications())
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict == PointVerdict(
        True, "the topmost window there is 'TextEdit' (layer 0, 656x422)", (513.0, 310.0)
    )


@pytest.mark.parametrize(
    "change",
    [{"layer": 20}, {"layer": 22}, {"bounds": (0.0, 0.0, 1728.0, 1100.0)}],
    ids=["layer-20", "layer-22", "not-the-display"],
)
def test_a_notification_window_missing_one_fact_decides(guard, change):
    _desktop_guard(guard, _with_notifications(dataclasses.replace(NOTIFICATIONS, **change)))
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict.granted is False
    assert "'Notification Center'" in verdict.label


@pytest.mark.parametrize("path", ["", "/tmp/NotificationCenter", DOCK_EXECUTABLE])
def test_a_notification_window_of_another_program_decides(guard, path):
    guard.paths[NOTIFICATION_PID] = path
    _desktop_guard(guard, _with_notifications())
    assert point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]).granted is False


def test_a_second_notification_center_window_ends_the_look_past(guard):
    banner = _win(11, NOTIFICATION_PID, "Notification Center", 21, (1360, 44, 350, 80))
    _desktop_guard(guard, [banner, *_with_notifications()])
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict.granted is False
    assert "'Notification Center'" in verdict.label


def test_each_backing_window_is_looked_past_only_once(guard):
    twin = dataclasses.replace(NOTIFICATIONS, window_id=12, pid=NOTIFICATION_PID + 100)
    guard.paths[twin.pid] = NOTIFICATION_CENTER_EXECUTABLE
    _desktop_guard(guard, [twin, *_with_notifications()])
    assert point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]).granted is False


def test_an_open_notification_center_refuses_where_accessibility_names_it(guard):
    _desktop_guard(guard, _with_notifications())
    guard.hits[(513.0, 310.0)] = _recorded_hit((NOTIFICATION_PID, 10), TEXTEDIT_PID)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict.granted is False
    assert verdict.label == "accessibility names 'Notification Center' (pid 998) there"


@pytest.mark.parametrize(
    ("windows", "point", "target"),
    [
        (_mission_control, (900.0, 600.0), NOTES_PID),
        (_app_expose, (900.0, 600.0), TERMINAL_PID),
        (_show_desktop, (1720.0, 300.0), MAIL_PID),
    ],
    ids=["mission-control", "app-expose", "show-desktop"],
)
def test_a_dock_mode_refuses_twice(guard, windows, point, target):
    # Accessibility names the app window under a thumbnail in Mission Control and App
    # Exposé, so the walk has to refuse there, and it does twice over. The mode's
    # second full-display Dock window keeps the backing window from being identified,
    # so the backing window decides; were it looked past, that second window would
    # decide and refuse. The assertions hold either way, so this case stays green with
    # the single-window fact deleted, and the hover-label case is the one that pins it.
    listed = windows()
    _desktop_guard(guard, listed)
    verdict = point_verdict(target, [point])
    assert verdict.granted is False
    assert verdict.label.startswith("the topmost window there is 'Dock' (layer ")
    _desktop_guard(guard, [w for w in listed if w is not BACKING])
    assert point_verdict(target, [point]).granted is False


def test_spotlight_above_the_backing_window_refuses_even_when_accessibility_agrees(guard):
    windows = _desktop()
    windows.insert(windows.index(BACKING), SPOTLIGHT)
    _desktop_guard(guard, windows)
    guard.hits[(513.0, 310.0)] = AXHit(pid=TEXTEDIT_PID, window_id=TEXTEDIT.window_id)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict.granted is False
    assert verdict.label == "the topmost window there is 'Spotlight' (layer 23, 844x577)"


def test_another_apps_window_above_the_target_refuses_even_when_accessibility_agrees(guard):
    # A second Mail window, over TextEdit at the point.
    mail = _win(397, MAIL_PID, "Mail", 0, (400, 250, 300, 200))
    windows = _desktop()
    windows.insert(windows.index(TEXTEDIT), mail)
    _desktop_guard(guard, windows)
    guard.hits[(513.0, 310.0)] = AXHit(pid=TEXTEDIT_PID, window_id=TEXTEDIT.window_id)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict.granted is False
    assert verdict.label == "the topmost window there is 'Mail' (layer 0, 300x200)"


def test_the_targets_own_non_normal_window_refuses_even_when_accessibility_agrees(guard):
    # An app's own popover or panel at the point is not where a click is confirmed to
    # land, so the walk refuses it whoever owns it.
    panel = _win(31002, TEXTEDIT_PID, "TextEdit", 3, (400, 250, 300, 200))
    windows = _desktop()
    windows.insert(0, panel)
    _desktop_guard(guard, windows)
    guard.hits[(513.0, 310.0)] = AXHit(pid=TEXTEDIT_PID, window_id=TEXTEDIT.window_id)
    assert point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]).granted is False


# ── accessibility must name the target and one of its layer-0 windows ──


def test_the_dock_strip_refuses_where_accessibility_names_the_dock(guard):
    # The magnified strip reaches over Preview; the walk awards (40, 300) to Preview.
    _desktop_guard(guard, _magnified())
    guard.hits[(40.0, 300.0)] = _recorded_hit((DOCK_PID, 7), PREVIEW_PID)
    verdict = point_verdict(PREVIEW_PID, [(40.0, 300.0)])
    assert verdict == PointVerdict(
        False, "accessibility names 'Dock' (pid 888) there", (40.0, 300.0)
    )


def test_the_dock_edge_band_refuses_where_accessibility_names_nothing(guard):
    # The band at x < 8 answers kAXErrorNoValue; TextEdit is moved under it.
    moved = dataclasses.replace(TEXTEDIT, bounds=(0.0, 83.0, 656.0, 422.0))
    _desktop_guard(guard, [moved if w is TEXTEDIT else w for w in _desktop()])
    guard.hits[(5.0, 300.0)] = None
    verdict = point_verdict(TEXTEDIT_PID, [(5.0, 300.0)])
    assert verdict == PointVerdict(False, "accessibility names no element there", (5.0, 300.0))


def test_a_resize_margin_outside_the_frame_refuses(guard):
    # (72, 500): inside Preview (x from 63) and 2 pt left of Kiro Crew (x from 74). The
    # window server gave the click to Kiro Crew's resize margin, and accessibility
    # named Kiro Crew, so Preview must not be granted the point.
    _desktop_guard(guard)
    guard.hits[(72.0, 500.0)] = _recorded_hit((KIRO_CREW_PID, 25377), PREVIEW_PID)
    verdict = point_verdict(PREVIEW_PID, [(72.0, 500.0)])
    assert verdict.granted is False
    assert verdict.label == "accessibility names 'Kiro Crew' (pid 4102) there"


def test_an_element_of_another_process_in_the_targets_window_refuses(guard):
    # The pid rule on its own: hosted UI can put another process's element inside the
    # target's window, and then a click reaches that process.
    _desktop_guard(guard)
    guard.hits[(513.0, 310.0)] = AXHit(pid=MENU_EXTRA_PID, window_id=TEXTEDIT.window_id)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict.granted is False
    assert verdict.label == "accessibility names pid 1250 there"


@pytest.mark.parametrize(
    ("window_id", "label"),
    [
        (0, "accessibility names none of its layer-0 windows there"),
        (
            MENU_BAR.window_id,
            "accessibility names 'Window Server' (layer 24, 1728x33) there, "
            "not one of its layer-0 windows",
        ),
    ],
    ids=["no-window", "menu-bar-window"],
)
def test_accessibility_naming_the_target_outside_its_windows_refuses(guard, window_id, label):
    # Across the menu bar accessibility names the front app with no window, and a
    # hosted element can report the Window Server's menu-bar window.
    _desktop_guard(guard)
    guard.hits[(513.0, 310.0)] = AXHit(pid=TEXTEDIT_PID, window_id=window_id)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict == PointVerdict(False, label, (513.0, 310.0))


def test_a_target_window_off_layer_zero_does_not_satisfy_accessibility(guard):
    # The walk awards the point to TextEdit's layer-0 window, but accessibility names
    # TextEdit's own floating panel elsewhere on screen: not one of its layer-0 windows.
    panel = _win(31003, TEXTEDIT_PID, "TextEdit", 3, (1200, 700, 200, 100))
    _desktop_guard(guard, [panel, *_desktop()])
    guard.hits[(513.0, 310.0)] = AXHit(pid=TEXTEDIT_PID, window_id=panel.window_id)
    assert point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]).granted is False


def test_accessibility_naming_another_of_the_apps_windows_refuses_a_targeted_gesture(guard):
    # The walk awards the point to the window the call targets, but accessibility names
    # a second TextEdit document whose resize margin reaches past its frame over it.
    sibling = _win(30807, TEXTEDIT_PID, "TextEdit", 0, (845, 83, 400, 300))
    _desktop_guard(guard, [sibling, *_desktop()])
    guard.hits[(513.0, 310.0)] = AXHit(pid=TEXTEDIT_PID, window_id=sibling.window_id)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)], window_id=TEXTEDIT.window_id)
    assert verdict == PointVerdict(
        False,
        "accessibility names 'TextEdit' (layer 0, 400x300) there, "
        "not the window this call targets",
        (513.0, 310.0),
    )


def test_accessibility_naming_another_of_the_apps_windows_grants_an_untargeted_gesture(guard):
    # With no window named, any of the app's layer-0 windows agrees, as before.
    sibling = _win(30807, TEXTEDIT_PID, "TextEdit", 0, (845, 83, 400, 300))
    _desktop_guard(guard, [sibling, *_desktop()])
    guard.hits[(513.0, 310.0)] = AXHit(pid=TEXTEDIT_PID, window_id=sibling.window_id)
    assert point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]).granted is True


def test_an_accessibility_exception_refuses(guard):
    _desktop_guard(guard)
    guard.hits[(513.0, 310.0)] = RuntimeError("AX went away")
    assert point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]) == PointVerdict(
        False, UNREADABLE, (513.0, 310.0)
    )


# ── missing facts refuse ──


@pytest.mark.parametrize(
    "broken",
    ["window_list", "executable_path", "display", "button"],
)
def test_a_fact_that_raises_refuses(guard, monkeypatch, broken):
    _desktop_guard(guard)
    boom = RuntimeError(f"{broken} down")
    if broken == "window_list":
        monkeypatch.setattr(macos_ffi, "window_list", lambda: (_ for _ in ()).throw(boom))
    elif broken == "executable_path":
        guard.paths[DOCK_PID] = boom
    elif broken == "display":
        guard.display = boom
    else:
        guard.button_down = boom
    assert point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]) == PointVerdict(
        False, UNREADABLE, (513.0, 310.0)
    )


def test_a_point_on_no_display_refuses(guard):
    _desktop_guard(guard)
    guard.display = None
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict == PointVerdict(False, "no display contains that point", (513.0, 310.0))


def test_a_held_mouse_button_refuses(guard):
    _desktop_guard(guard)
    guard.button_down = True
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict == PointVerdict(False, "a mouse button is already held down", (513.0, 310.0))


def test_no_points_refuses(guard):
    # Its own label, so the case cannot pass by crashing into the catch-all instead.
    _desktop_guard(guard)
    assert point_verdict(TEXTEDIT_PID, []) == PointVerdict(False, "the gesture posts no points")


def test_points_that_cannot_be_read_refuse_naming_no_point(guard):
    _desktop_guard(guard)
    assert point_verdict(TEXTEDIT_PID, [("left", 310.0)]) == PointVerdict(False, UNREADABLE)


# ── display corners ──


_INSIDE = CORNER_GUARD_PT - 0.5
_OUTSIDE = CORNER_GUARD_PT


@pytest.mark.parametrize(
    ("refused", "granted"),
    [
        ((_INSIDE, _INSIDE), (_OUTSIDE, _OUTSIDE)),
        ((1728.0 - _INSIDE, _INSIDE), (1728.0 - _OUTSIDE - 0.5, _OUTSIDE)),
        ((_INSIDE, 1117.0 - _INSIDE), (_OUTSIDE, 1117.0 - _OUTSIDE - 0.5)),
        ((1728.0 - _INSIDE, 1117.0 - _INSIDE), (1728.0 - _OUTSIDE - 0.5, 1117.0 - _OUTSIDE - 0.5)),
    ],
    ids=["top-left", "top-right", "bottom-left", "bottom-right"],
)
def test_each_display_corner_box_refuses_and_its_edge_is_granted(guard, refused, granted):
    # A full-display app window, so only the corner rule can refuse.
    _desktop_guard(guard, [_win(41, TEXTEDIT_PID, "TextEdit", 0, DISPLAY)])
    verdict = point_verdict(TEXTEDIT_PID, [refused])
    assert verdict == PointVerdict(False, "that point is within 4 pt of a display corner", refused)
    assert point_verdict(TEXTEDIT_PID, [granted]).granted is True


@pytest.mark.parametrize("point", [(_INSIDE, 500.0), (864.0, _INSIDE), (1728.0 - _INSIDE, 500.0)])
def test_a_point_near_one_edge_only_is_granted(guard, point):
    _desktop_guard(guard, [_win(41, TEXTEDIT_PID, "TextEdit", 0, DISPLAY)])
    assert point_verdict(TEXTEDIT_PID, [point]).granted is True


# ── the label names what decided ──


def test_the_label_names_the_window_under_the_backing_window_when_it_is_looked_past(guard):
    _desktop_guard(guard)
    walk = "the topmost window there is "
    other = UNALLOCATABLE_PID
    assert apps_macos.point_verdict(other, [(513.0, 310.0)]).label == (
        walk + "'TextEdit' (layer 0, 656x422)"
    )
    guard.paths[DOCK_PID] = ""
    assert apps_macos.point_verdict(other, [(513.0, 310.0)]).label == (
        walk + "'Dock' (layer 20, 1728x1117)"
    )


@pytest.mark.parametrize(("pid", "owner"), [(4040, "Mystery"), (TEXTEDIT_PID, "TextEdit")])
def test_a_window_with_no_bounds_refuses_and_is_named(guard, pid, owner):
    # A window that cannot be placed could be covering the point, the target's own
    # included, so it refuses wherever it is in the list.
    unplaced = macos_ffi.WindowInfo(
        window_id=5, pid=pid, owner_name=owner, title="", layer=0, bounds=None
    )
    _desktop_guard(guard, [unplaced, *_desktop()])
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)])
    assert verdict == PointVerdict(
        False,
        f"the topmost window there is '{owner}' (layer 0, no readable bounds)",
        (513.0, 310.0),
    )


def test_the_refusal_text_is_the_verdicts_label(guard):
    # The driver renders the verdict, so the text says what refused, at the point that
    # was refused.
    _desktop_guard(guard, _magnified())
    guard.hits[(40.0, 300.0)] = _recorded_hit((DOCK_PID, 7), PREVIEW_PID)
    app = AppRef(name="Preview", pid=PREVIEW_PID, bundle_id="com.apple.Preview", window_id=24347)
    result = macos_driver.MacOSBackend().click(
        app, None, ClickRequest(point=(40.0, 300.0), method=CLICK_METHOD_GLOBAL)
    )
    assert result.ok is False
    assert result.text.startswith(
        "refusing a real-pointer action at (40, 300): a click there is not confirmed to "
        "reach the 'Preview' window; accessibility names 'Dock' (pid 888) there, and"
    )


# ── the recorded points: no unsafe grant, and the label agrees with the verdict ──


def _replay(guard):
    """Every recorded point, asked for every pid on screen there.

    Yields ``(fixture name, point, target, verdict, the target's windows, safe)``, where
    *safe* says the window the window server gave the click to is a layer-0 window of
    the target.
    """
    for windows, point, routed_to, answer in RECORDED:
        listed = windows()
        _desktop_guard(guard, listed)
        for target in sorted({w.pid for w in listed}):
            guard.hits[point] = _recorded_hit(answer, target)
            own = [w for w in listed if w.pid == target]
            safe = any(w.window_id == routed_to and w.layer == 0 for w in own)
            yield windows.__name__, point, target, point_verdict(target, [point]), own, safe


def test_no_recorded_point_is_granted_where_the_window_server_routed_elsewhere(guard):
    outcomes = list(_replay(guard))
    assert [o[:3] for o in outcomes if o[3].granted and not o[5]] == []
    assert {o[:3] for o in outcomes if o[3].granted} == {
        ("_desktop", (300.0, 300.0), TEXTEDIT_PID),
        ("_desktop", (513.0, 310.0), TEXTEDIT_PID),
        ("_desktop", (513.0, 95.0), TEXTEDIT_PID),
        ("_desktop", (64.0, 500.0), PREVIEW_PID),
        ("_desktop", (900.0, 600.0), KIRO_CREW_PID),
        ("_desktop", (1500.0, 900.0), KIRO_CREW_PID),
        ("_desktop", (1720.0, 1110.0), KIRO_CREW_PID),
        ("_magnified", (900.0, 600.0), TERMINAL_PID),
    }


def test_the_label_agrees_with_the_verdict_at_every_recorded_point(guard):
    for name, point, target, verdict, own, _safe in _replay(guard):
        assert verdict.point == point
        if verdict.granted:
            expected = {f"the topmost window there is {_label_of(w)}" for w in own}
            assert verdict.label in expected, (name, point, target, verdict)
        else:
            assert verdict.label, (name, point, target)


def _label_of(info):
    _left, _top, width, height = info.bounds
    return f"'{info.owner_name}' (layer {info.layer}, {int(width)}x{int(height)})"


# ── drags: every posted point, one snapshot ──


_TEXTEDIT_APP = AppRef(
    name="TextEdit", pid=TEXTEDIT_PID, bundle_id="com.apple.TextEdit", window_id=0
)


@pytest.fixture
def posted(monkeypatch):
    """Record ``post_mouse_drag_global`` instead of moving anything."""
    calls: list[tuple] = []
    monkeypatch.setattr(
        macos_ffi, "post_mouse_drag_global", lambda *args, **kwargs: calls.append((args, kwargs))
    )
    return calls


def _wide_textedit(guard):
    """TextEdit reaching x=0 under the Dock strip, from the top of the strip to below it."""
    wide = dataclasses.replace(TEXTEDIT, bounds=(0.0, 33.0, 700.0, 1084.0))
    return _desktop_guard(guard, [wide if w is TEXTEDIT else w for w in _desktop()])


def test_a_default_drag_across_the_strip_refuses_on_an_interpolated_point(guard, posted):
    # (30, 50) and (30, 1100) are above and below the strip; the five interpolated
    # dragged events cross it, where accessibility names the Dock.
    _wide_textedit(guard)
    path = macos_ffi.drag_path((30.0, 50.0), (30.0, 1100.0))
    for point in path[1:-1]:
        guard.hits[point] = AXHit(pid=DOCK_PID)
    assert point_verdict(TEXTEDIT_PID, [path[0], path[-1]]).granted is True
    result = macos_driver.MacOSBackend().drag(
        _TEXTEDIT_APP,
        DragRequest(start=(30.0, 50.0), end=(30.0, 1100.0), method=CLICK_METHOD_GLOBAL),
    )
    assert result.ok is False
    assert "at (30, 225)" in result.text
    assert posted == []


def test_a_curved_drag_refuses_on_a_bowed_point(guard, posted):
    _wide_textedit(guard)
    request = DragRequest(
        start=(300.0, 300.0),
        end=(600.0, 300.0),
        method=CLICK_METHOD_GLOBAL,
        steps=16,
        path=DRAG_PATH_CURVED,
    )
    path = cursor_motion.drag_points(request.start, request.end, steps=16, path=request.path)
    bowed = path[len(path) // 2]
    guard.hits[bowed] = AXHit(pid=MAIL_PID)
    result = macos_driver.MacOSBackend().drag(_TEXTEDIT_APP, request)
    assert result.ok is False
    assert f"at ({int(bowed[0])}, {int(bowed[1])})" in result.text
    assert posted == []


#: A layer-0 TextEdit window covering the whole display, so a drag across it is
#: refused only by what a test puts in its way.
_FULL_TEXTEDIT = _win(41, TEXTEDIT_PID, "TextEdit", 0, DISPLAY)
#: Another process's layer-18 window over the middle of the chord (100, 500) to
#: (900, 500), where accessibility still names TextEdit's window: what accessibility
#: answers under a Dock-mode thumbnail, which only the walk refuses.
_OVER_THE_CHORD = _win(31010, 4242, "Other", 18, (400, 400, 200, 200))


@pytest.mark.parametrize(
    ("windows", "start", "end", "displays_at", "refused", "label"),
    [
        pytest.param(
            [_OVER_THE_CHORD, _FULL_TEXTEDIT],
            (100.0, 500.0),
            (900.0, 500.0),
            {},
            (500.0, 500.0),
            "the topmost window there is 'Other' (layer 18, 200x200)",
            id="walk",
        ),
        pytest.param(
            [_FULL_TEXTEDIT],
            (1.0, 6.0),
            (6.0, 1.0),
            {},
            (3.5, 3.5),
            "that point is within 4 pt of a display corner",
            id="corner",
        ),
        pytest.param(
            [_FULL_TEXTEDIT],
            (100.0, 500.0),
            (900.0, 500.0),
            {(500.0, 500.0): None},
            (500.0, 500.0),
            "no display contains that point",
            id="display",
        ),
    ],
)
def test_each_point_rule_refuses_a_drag_on_an_interpolated_point(
    guard, posted, windows, start, end, displays_at, refused, label
):
    # Accessibility agrees at every point and every other point is granted, so the
    # walk, the corner box or the display lookup at the interpolated point is the only
    # thing that refuses: each rule runs at every posted point, not at the press only.
    _desktop_guard(guard, windows)
    guard.displays_at.update(displays_at)
    path = macos_ffi.drag_path(start, end)
    assert refused in path[1:-1]
    assert point_verdict(TEXTEDIT_PID, [p for p in path if p != refused]).granted is True
    assert point_verdict(TEXTEDIT_PID, path) == PointVerdict(False, label, refused)
    result = macos_driver.MacOSBackend().drag(
        _TEXTEDIT_APP, DragRequest(start=start, end=end, method=CLICK_METHOD_GLOBAL)
    )
    assert result.ok is False
    assert f"at ({int(refused[0])}, {int(refused[1])}): " in result.text
    assert f"; {label}, and" in result.text
    assert posted == []


@pytest.mark.parametrize("fact", ["accessibility", "display"])
def test_a_fact_that_raises_mid_drag_refuses_at_the_point_it_raised(guard, posted, fact):
    # The press and the first motion points are granted; the fact raises at the third
    # posted point, so that point is the one named, not the press.
    _wide_textedit(guard)
    start, end = (300.0, 150.0), (600.0, 450.0)
    path = macos_ffi.drag_path(start, end)
    failing = path[3]
    boom = RuntimeError(f"{fact} went away")
    if fact == "accessibility":
        guard.hits[failing] = boom
    else:
        guard.displays_at[failing] = boom
    assert point_verdict(TEXTEDIT_PID, path[:3]).granted is True
    assert point_verdict(TEXTEDIT_PID, path) == PointVerdict(False, UNREADABLE, failing)
    result = macos_driver.MacOSBackend().drag(
        _TEXTEDIT_APP, DragRequest(start=start, end=end, method=CLICK_METHOD_GLOBAL)
    )
    assert result.ok is False
    assert result.text.startswith(
        f"refusing a real-pointer action at ({int(failing[0])}, {int(failing[1])}): a click "
        f"there is not confirmed to reach the 'TextEdit' window; {UNREADABLE}, and"
    )
    assert posted == []


def test_a_granted_drag_reads_the_window_list_twice_and_posts_the_points_it_checked(guard, posted):
    _wide_textedit(guard)
    result = macos_driver.MacOSBackend().drag(
        _TEXTEDIT_APP,
        DragRequest(start=(300.0, 150.0), end=(600.0, 450.0), method=CLICK_METHOD_GLOBAL),
    )
    assert result.ok is True, result.text
    expected = macos_ffi.drag_path((300.0, 150.0), (600.0, 450.0))
    assert len(expected) == macos_ffi.DRAG_STEPS + 1
    assert guard.window_list_reads == 2
    assert guard.system_wide_opened == 1
    assert [(x, y) for x, y, _pid in guard.asked] == expected
    ((args, kwargs),) = posted
    assert args == ((300.0, 150.0), (600.0, 450.0))
    assert kwargs["points"] == expected


# ── the window list is read again after accessibility answers, right before the post ──


_GRANTED = (300.0, 300.0)


def _changed_during_hit_test(guard, monkeypatch, change, *, at_call=1):
    """Apply *change* to the window list inside the *at_call*-th hit test, after it answers.

    Each hit test calls into the app under the point, so the window can move while the
    app answers: the answer names the window where it was, and the list changes after.
    *change* takes and returns the list; it may also set ``guard.button_down``.
    """
    answer = macos_ffi.ax_element_at
    calls: list[tuple[float, float]] = []

    def hit(system_wide, x, y, pid):
        found = answer(system_wide, x, y, pid)
        calls.append((float(x), float(y)))
        if len(calls) == at_call:
            guard.windows = change(list(guard.windows))
        return found

    monkeypatch.setattr(macos_ffi, "ax_element_at", hit)
    return calls


def _with_textedit_at(left, top, width=656.0, height=422.0):
    moved = dataclasses.replace(TEXTEDIT, bounds=(left, top, width, height))
    return lambda windows: [moved if w.window_id == TEXTEDIT.window_id else w for w in windows]


@pytest.fixture
def clicked(monkeypatch):
    """Record ``post_mouse_global`` instead of moving anything."""
    sent: list[tuple] = []
    monkeypatch.setattr(macos_ffi, "post_mouse_global", lambda *a, **k: sent.append(a))
    return sent


def _global_click(point=_GRANTED):
    return macos_driver.MacOSBackend().click(
        _TEXTEDIT_APP, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=point)
    )


def test_a_window_that_moves_off_the_point_while_accessibility_answers_refuses(
    guard, monkeypatch, clicked
):
    # TextEdit moves right, and the point is then over the Kiro Crew window behind it.
    _desktop_guard(guard)
    _changed_during_hit_test(guard, monkeypatch, _with_textedit_at(400.0, 83.0))
    result = _global_click()
    assert result.ok is False
    assert "the topmost window there is 'Kiro Crew'" in result.text
    assert clicked == []


def test_a_window_that_moves_under_the_point_while_accessibility_answers_refuses(
    guard, monkeypatch, clicked
):
    # The point is still inside TextEdit, at another place in it.
    _desktop_guard(guard)
    _changed_during_hit_test(guard, monkeypatch, _with_textedit_at(195.0, 83.0))
    assert point_verdict(TEXTEDIT_PID, [_GRANTED]) == PointVerdict(False, MOVED, _GRANTED)
    _desktop_guard(guard)
    _changed_during_hit_test(guard, monkeypatch, _with_textedit_at(195.0, 83.0))
    result = _global_click()
    assert result.ok is False
    assert MOVED in result.text
    assert clicked == []


def test_a_window_that_comes_over_the_point_while_accessibility_answers_refuses(
    guard, monkeypatch, clicked
):
    terminal = _win(30744, TERMINAL_PID, "Terminal", 0, (250, 250, 200, 200))
    _desktop_guard(guard)
    _changed_during_hit_test(guard, monkeypatch, lambda windows: [terminal, *windows])
    result = _global_click()
    assert result.ok is False
    assert "the topmost window there is 'Terminal'" in result.text
    assert clicked == []


def test_a_button_pressed_while_accessibility_answers_refuses(guard, monkeypatch, clicked):
    _desktop_guard(guard)

    def press(windows):
        guard.button_down = True
        return windows

    _changed_during_hit_test(guard, monkeypatch, press)
    result = _global_click()
    assert result.ok is False
    assert "a mouse button is already held down" in result.text
    assert clicked == []


def test_a_window_elsewhere_that_moves_meanwhile_does_not_refuse(guard, monkeypatch, clicked):
    # Finder is behind TextEdit and nowhere near deciding the point.
    _desktop_guard(guard)

    def move_finder(windows):
        return [
            (
                dataclasses.replace(w, bounds=(900.0, 600.0, 300.0, 200.0))
                if w.pid == FINDER_PID
                else w
            )
            for w in windows
        ]

    _changed_during_hit_test(guard, monkeypatch, move_finder)
    assert _global_click().ok is True
    assert clicked == [_GRANTED]
    assert guard.window_list_reads == 2


def test_a_drag_whose_window_moves_during_a_middle_hit_test_posts_nothing(
    guard, monkeypatch, posted
):
    _wide_textedit(guard)
    request = DragRequest(
        start=(300.0, 150.0), end=(600.0, 450.0), method=CLICK_METHOD_GLOBAL, steps=40
    )
    wide = dataclasses.replace(TEXTEDIT, bounds=(10.0, 33.0, 700.0, 1084.0))
    calls = _changed_during_hit_test(
        guard,
        monkeypatch,
        lambda windows: [wide if w.window_id == TEXTEDIT.window_id else w for w in windows],
        at_call=20,
    )
    result = macos_driver.MacOSBackend().drag(_TEXTEDIT_APP, request)
    assert len(calls) == 41, "every posted point was asked about before the second read"
    assert result.ok is False
    assert MOVED in result.text
    assert posted == []


def _spelled_out_drag_plan(start, end, down_type, up_type, dragged_type, steps, points):
    """The default drag plan, spelled out here independently of ``drag_path``."""
    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(end[0]), float(end[1])
    if points:
        motion = [(float(px), float(py)) for px, py in points[1:-1]]
    else:
        total = max(1, int(steps))
        motion = [
            (x0 + (x1 - x0) * (index / total), y0 + (y1 - y0) * (index / total))
            for index in range(1, total)
        ]
    plan = [(down_type, x0, y0)]
    plan.extend((dragged_type, px, py) for px, py in motion)
    plan.append((up_type, x1, y1))
    return plan


@pytest.mark.parametrize(
    ("start", "end", "steps"),
    [
        ((100.0, 100.0), (700.0, 400.0), 6),
        ((0.0, 0.0), (60.0, 60.0), 6),
        ((5.5, 7.25), (5.5, 1100.0), 3),
    ],
)
def test_the_drag_plan_keeps_its_formula(start, end, steps):
    assert macos_ffi._drag_plan(start, end, 1, 2, 6, steps, None) == _spelled_out_drag_plan(
        start, end, 1, 2, 6, steps, None
    )
    curved = cursor_motion.drag_points(start, end, steps=16, path=DRAG_PATH_CURVED)
    assert macos_ffi._drag_plan(start, end, 1, 2, 6, steps, curved) == _spelled_out_drag_plan(
        start, end, 1, 2, 6, steps, curved
    )


def test_the_global_drag_posts_the_default_plan_through_the_checked_list(
    fakes: _Fakes, guard, monkeypatch
):
    # The driver hands the FFI the list the guard checked; the events it posts are the
    # default plan event for event, so a default drag is the gesture it always was.
    monkeypatch.setattr(macos_ffi, "DRAG_STEP_DELAY_SECS", 0.0)
    _wide_textedit(guard)
    result = macos_driver.MacOSBackend().drag(
        _TEXTEDIT_APP,
        DragRequest(start=(300.0, 150.0), end=(600.0, 450.0), method=CLICK_METHOD_GLOBAL),
    )
    assert result.ok is True, result.text
    created = [
        (args[1], *args[2]) for args in fakes.calls_named(fakes.cg, "CGEventCreateMouseEvent")
    ]
    assert created == _spelled_out_drag_plan(
        (300.0, 150.0), (600.0, 450.0), 1, 2, 6, macos_ffi.DRAG_STEPS, None
    )


# ── the app's own windows: a popup above the window the call targets ──

#: A browser window and the address-bar dropdown it opened over it: both are layer-0
#: windows of the same pid, and the dropdown sits above the browser window.
BROWSER_PID = 5150
BROWSER = _win(40100, BROWSER_PID, "Browser", 0, (200, 120, 900, 700), "Start page")
DROPDOWN = _win(40101, BROWSER_PID, "Browser", 0, (260, 170, 600, 300))
#: Inside the dropdown, and inside the browser window but outside the dropdown.
UNDER_DROPDOWN = (400.0, 250.0)
CLEAR_OF_DROPDOWN = (400.0, 700.0)
_COVERED_BY_DROPDOWN = "another window of the app is above it there, 'Browser' (layer 0, 600x300)"


def _browser_guard(guard: PointFacts, *extra) -> PointFacts:
    """The resting desktop with the browser and its dropdown in front of TextEdit."""
    windows = _desktop()
    at = windows.index(TEXTEDIT)
    windows[at:at] = [*extra, DROPDOWN, BROWSER]
    return _desktop_guard(guard, windows)


def test_without_a_window_id_the_pid_accepts_the_dropdown(guard):
    # What the guard decided before it was told the target window: accessibility and
    # the walk both name a layer-0 window of the pid, so the click acts on the dropdown.
    _browser_guard(guard)
    assert point_verdict(BROWSER_PID, [UNDER_DROPDOWN]).granted is True


def test_a_global_point_under_the_apps_own_popup_refuses_and_names_it(guard):
    _browser_guard(guard)
    verdict = point_verdict(BROWSER_PID, [UNDER_DROPDOWN], BROWSER.window_id)
    assert verdict == PointVerdict(
        False,
        "the topmost window there is 'Browser' (layer 0, 600x300), another window of "
        "the app above the one this call targets",
        UNDER_DROPDOWN,
    )


def test_a_global_point_clear_of_the_popup_still_reaches_the_target(guard):
    _browser_guard(guard)
    verdict = point_verdict(BROWSER_PID, [CLEAR_OF_DROPDOWN], BROWSER.window_id)
    assert verdict == PointVerdict(
        True, "the topmost window there is 'Browser' (layer 0, 900x700)", CLEAR_OF_DROPDOWN
    )


def test_the_dock_look_past_still_holds_with_the_target_window_named(guard):
    _desktop_guard(guard)
    verdict = point_verdict(TEXTEDIT_PID, [(513.0, 310.0)], TEXTEDIT.window_id)
    assert verdict.granted is True


def test_a_global_drag_into_the_popup_refuses_at_its_first_covered_point(guard):
    _browser_guard(guard)
    path = macos_ffi.drag_path(CLEAR_OF_DROPDOWN, UNDER_DROPDOWN)
    verdict = point_verdict(BROWSER_PID, path, BROWSER.window_id)
    covered = next(p for p in path if point_guard_macos._contains(DROPDOWN.bounds, *p))
    assert (verdict.granted, verdict.point) == (False, covered)


def test_the_global_click_names_the_target_window_to_the_guard(guard, monkeypatch):
    _browser_guard(guard)
    sent: list[tuple] = []
    monkeypatch.setattr(macos_ffi, "post_mouse_global", lambda *a, **k: sent.append(a))
    app = AppRef(name="Browser", pid=BROWSER_PID, window_id=BROWSER.window_id)
    click = ClickRequest(method=CLICK_METHOD_GLOBAL, point=UNDER_DROPDOWN)
    result = macos_driver.MacOSBackend().click(app, None, click)
    assert result.ok is False
    assert "another window of the app above the one this call targets" in result.text
    assert sent == []
    clear = ClickRequest(method=CLICK_METHOD_GLOBAL, point=CLEAR_OF_DROPDOWN)
    assert macos_driver.MacOSBackend().click(app, None, clear).ok is True
    assert sent == [CLEAR_OF_DROPDOWN]


def test_the_global_drag_names_the_target_window_to_the_guard(guard, posted):
    _browser_guard(guard)
    app = AppRef(name="Browser", pid=BROWSER_PID, window_id=BROWSER.window_id)
    request = DragRequest(start=CLEAR_OF_DROPDOWN, end=UNDER_DROPDOWN, method=CLICK_METHOD_GLOBAL)
    result = macos_driver.MacOSBackend().drag(app, request)
    assert result.ok is False
    assert "another window of the app above the one this call targets" in result.text
    assert posted == []


class TestWindowAboveTarget:
    """``window_above_target``: the question for a click posted to the pid."""

    def test_a_point_under_the_popup_refuses_and_names_it(self, guard):
        _browser_guard(guard)
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [UNDER_DROPDOWN]
        )
        assert verdict == PointVerdict(False, _COVERED_BY_DROPDOWN, UNDER_DROPDOWN)

    def test_a_point_clear_of_the_popup_is_granted(self, guard):
        _browser_guard(guard)
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [CLEAR_OF_DROPDOWN]
        )
        assert verdict == PointVerdict(True, "", CLEAR_OF_DROPDOWN)

    def test_the_first_covered_point_of_several_is_named(self, guard):
        _browser_guard(guard)
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [CLEAR_OF_DROPDOWN, UNDER_DROPDOWN, (300.0, 200.0)]
        )
        assert (verdict.granted, verdict.point) == (False, UNDER_DROPDOWN)

    def test_another_apps_window_above_the_target_is_passed_over(self, guard):
        # The event goes to the pid, so a window of another app never receives it.
        mail = _win(397, MAIL_PID, "Mail", 0, (300, 600, 400, 200))
        _browser_guard(guard, mail)
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [CLEAR_OF_DROPDOWN]
        )
        assert verdict.granted is True

    def test_a_window_of_the_app_below_the_target_is_passed_over(self, guard):
        below = _win(40102, BROWSER_PID, "Browser", 0, (200, 120, 900, 700), "Other tab")
        windows = _desktop()
        at = windows.index(TEXTEDIT)
        windows[at:at] = [BROWSER, below]
        _desktop_guard(guard, windows)
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [UNDER_DROPDOWN]
        )
        assert verdict.granted is True

    def test_a_popup_menu_of_the_app_on_a_higher_layer_refuses(self, guard):
        menu = _win(40103, BROWSER_PID, "Browser", 101, (350, 650, 200, 120))
        _browser_guard(guard, menu)
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [CLEAR_OF_DROPDOWN]
        )
        assert verdict == PointVerdict(
            False,
            "another window of the app is above it there, 'Browser' (layer 101, 200x120)",
            CLEAR_OF_DROPDOWN,
        )

    def test_a_window_of_the_app_with_no_readable_bounds_above_refuses(self, guard):
        unbounded = dataclasses.replace(DROPDOWN, window_id=40104, bounds=None)
        _browser_guard(guard, unbounded)
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [CLEAR_OF_DROPDOWN]
        )
        assert verdict.granted is False
        assert verdict.label.endswith("'Browser' (layer 0, no readable bounds)")

    def test_a_target_window_missing_from_the_list_refuses(self, guard):
        _desktop_guard(guard)
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [CLEAR_OF_DROPDOWN]
        )
        assert verdict == PointVerdict(
            False,
            "the window this call targets is not in the on-screen window list",
            CLEAR_OF_DROPDOWN,
        )

    def test_the_same_window_id_under_another_pid_is_not_the_target(self, guard):
        recycled = dataclasses.replace(BROWSER, pid=MAIL_PID)
        _desktop_guard(guard, [recycled, *_desktop()])
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [CLEAR_OF_DROPDOWN]
        )
        assert verdict.granted is False

    def test_no_points_refuse(self, guard):
        _browser_guard(guard)
        verdict = point_guard_macos.window_above_target(BROWSER_PID, BROWSER.window_id, [])
        assert verdict == PointVerdict(False, "the gesture posts no points")

    def test_an_unreadable_window_list_refuses_at_the_first_point(self, guard, monkeypatch):
        def boom():
            raise OSError("window list")

        monkeypatch.setattr(macos_ffi, "window_list", boom)
        verdict = point_guard_macos.window_above_target(
            BROWSER_PID, BROWSER.window_id, [CLEAR_OF_DROPDOWN]
        )
        assert verdict == PointVerdict(False, UNREADABLE, CLEAR_OF_DROPDOWN)


# ── the window-sharing indicator ──

SERVICE_PID = 1777
#: TextEdit's indicator over its document while one of its windows is captured, and the
#: service's window inside it. The point is on the indicator, clear of the service window.
INDICATOR = _win(30900, TEXTEDIT_PID, "TextEdit", 0, (400, 90, 66, 20), "Window")
SERVICE = _win(30901, SERVICE_PID, "ThemeWidgetControlViewService", 0, (430, 96, 20, 8))
ON_INDICATOR = (405.0, 100.0)


def _indicator_guard(guard: PointFacts, indicator=INDICATOR, service=SERVICE) -> PointFacts:
    windows = _desktop()
    at = windows.index(TEXTEDIT)
    windows[at:at] = [service, indicator]
    guard.paths[SERVICE_PID] = SHARING_INDICATOR_SERVICE
    return _desktop_guard(guard, windows)


def _indicators(guard: PointFacts):
    return point_guard_macos.sharing_indicator_ids(guard.windows)


def test_the_indicator_is_identified_by_its_size_and_the_service_inside_it(guard):
    # An unbounded window of another app in front is passed over, not a failed read.
    unbounded = dataclasses.replace(SPOTLIGHT, layer=0, bounds=None)
    windows = [unbounded, *_indicator_guard(guard).windows]
    assert point_guard_macos.sharing_indicator_ids(windows) == {INDICATOR.window_id}


@pytest.mark.parametrize("bounds", [(434.0, 96.0, 32.0, 12.0), (400.0, 90.0, 200.0, 40.0)])
def test_an_indicator_at_a_size_bound_holding_the_service_edge_to_edge_counts(guard, bounds):
    indicator = dataclasses.replace(INDICATOR, bounds=bounds)
    service = dataclasses.replace(SERVICE, bounds=bounds)
    assert _indicators(_indicator_guard(guard, indicator, service)) == {INDICATOR.window_id}


@pytest.mark.parametrize(
    "indicator, service, path",
    [
        pytest.param((420, 90, 31.9, 20), None, None, id="narrower-than-32"),
        pytest.param((400, 90, 200.1, 20), None, None, id="wider-than-200"),
        pytest.param((400, 94, 66, 11.9), None, None, id="shorter-than-12"),
        pytest.param((400, 80, 66, 40.1), None, None, id="taller-than-40"),
        pytest.param(None, (450, 96, 20, 8), None, id="service-partly-outside"),
        pytest.param(None, (430, 89, 20, 8), None, id="service-above-the-top"),
        pytest.param(None, (399, 96, 20, 8), None, id="service-left-of-it"),
        pytest.param(None, (430, 103, 20, 8), None, id="service-below-it"),
        pytest.param(None, "no-bounds", None, id="service-unbounded"),
        pytest.param(None, None, "/Applications/Panel.app/Contents/MacOS/Panel", id="elsewhere"),
        pytest.param(None, None, "", id="path-unreadable"),
    ],
)
def test_a_window_missing_one_fact_is_not_the_indicator(guard, indicator, service, path):
    indicator_info = (
        INDICATOR
        if indicator is None
        else dataclasses.replace(INDICATOR, bounds=tuple(float(v) for v in indicator))
    )
    if service == "no-bounds":
        service_info = dataclasses.replace(SERVICE, bounds=None)
    elif service is None:
        service_info = SERVICE
    else:
        service_info = dataclasses.replace(SERVICE, bounds=tuple(float(v) for v in service))
    _indicator_guard(guard, indicator_info, service_info)
    if path is not None:
        guard.paths[SERVICE_PID] = path
    assert _indicators(guard) == frozenset()


def test_an_indicator_off_layer_zero_or_holding_its_own_window_is_not_one(guard):
    _indicator_guard(guard, dataclasses.replace(INDICATOR, layer=3))
    assert _indicators(guard) == frozenset()
    _indicator_guard(guard, service=dataclasses.replace(SERVICE, pid=TEXTEDIT_PID))
    guard.paths[TEXTEDIT_PID] = SHARING_INDICATOR_SERVICE
    assert _indicators(guard) == frozenset()


def test_a_path_is_read_only_for_a_window_enclosed_by_one_of_the_indicators_size(guard):
    reads: list = []

    def read(pid):
        reads.append(pid)
        return SHARING_INDICATOR_SERVICE

    assert point_guard_macos.sharing_indicator_ids(_desktop(), read) == frozenset()
    assert reads == []
    assert point_guard_macos.sharing_indicator_ids([SERVICE, INDICATOR, TEXTEDIT], read) == {
        INDICATOR.window_id
    }
    assert reads == [SERVICE_PID]


def test_a_path_read_that_raises_identifies_no_indicator(guard):
    _indicator_guard(guard)
    guard.paths[SERVICE_PID] = OSError("gone")
    assert _indicators(guard) == frozenset()


def test_a_global_point_on_the_indicator_refuses_and_names_it(guard):
    _indicator_guard(guard)
    expected = PointVerdict(
        False,
        "the topmost window there is 'TextEdit' (layer 0, 66x20), the window-sharing "
        "indicator macOS shows while the app is captured",
        ON_INDICATOR,
    )
    assert point_verdict(TEXTEDIT_PID, [ON_INDICATOR]) == expected
    assert point_verdict(TEXTEDIT_PID, [ON_INDICATOR], TEXTEDIT.window_id) == expected


def test_beside_the_indicator_the_document_still_takes_a_global_point(guard):
    _indicator_guard(guard)
    assert point_verdict(TEXTEDIT_PID, [(513.0, 310.0)], TEXTEDIT.window_id).granted is True
    guard.paths[SERVICE_PID] = ""
    assert point_verdict(TEXTEDIT_PID, [ON_INDICATOR]).granted is True


# ── the FFI helpers, through the fake frameworks ──


def test_the_bindings_are_declared_as_the_headers_declare_them():
    rows = {row[1]: (row[0], row[2], row[3]) for row in macos_ffi._FN_SPECS}
    c_void_p, c_int32, c_uint32, c_float = (
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.c_uint32,
        ctypes.c_float,
    )
    assert rows["AXUIElementCreateSystemWide"] == (macos_ffi.LIB_AX, c_void_p, [])
    assert rows["AXUIElementCopyElementAtPosition"] == (
        macos_ffi.LIB_AX,
        c_int32,
        [c_void_p, c_float, c_float, ctypes.POINTER(c_void_p)],
    )
    assert rows["AXUIElementGetPid"] == (
        macos_ffi.LIB_AX,
        c_int32,
        [c_void_p, ctypes.POINTER(c_int32)],
    )
    assert rows["CGGetDisplaysWithPoint"] == (
        macos_ffi.LIB_CG,
        c_int32,
        [macos_ffi.CGPoint, c_uint32, ctypes.POINTER(c_uint32), ctypes.POINTER(c_uint32)],
    )
    assert rows["CGDisplayBounds"] == (macos_ffi.LIB_CG, macos_ffi.CGRect, [c_uint32])
    assert rows["CGEventSourceButtonState"] == (
        macos_ffi.LIB_CG,
        ctypes.c_bool,
        [c_int32, c_uint32],
    )


def test_the_constants_are_the_values_the_platform_uses():
    assert macos_ffi.CG_WINDOW_LAYER_DOCK == 20
    assert macos_ffi.CG_WINDOW_LAYER_NOTIFICATION_CENTER == 21
    assert point_guard_macos.NOTIFICATION_CENTER_EXECUTABLE == NOTIFICATION_CENTER_EXECUTABLE
    assert macos_ffi.INPUT_SOURCE_STATES == (1, 0)
    assert DOCK_EXECUTABLE == "/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock"
    assert DOCK_EXECUTABLE == APPS_SUITE_DOCK_EXECUTABLE
    assert DOCK_BACKING_TITLE == "Dock"
    assert CORNER_GUARD_PT == 4.0
    assert point_guard_macos.SHARING_INDICATOR_SERVICE == SHARING_INDICATOR_SERVICE
    assert point_guard_macos.SHARING_INDICATOR_WIDTH == (32.0, 200.0)
    assert point_guard_macos.SHARING_INDICATOR_HEIGHT == (12.0, 40.0)


def test_every_stubbed_fact_is_a_facade_name():
    # The stubs install with raising=False, so a misspelt name would silently stub
    # nothing; this keeps each one real.
    for name in STUBBED_FACTS:
        assert callable(getattr(macos_ffi, name)), name


def test_apps_macos_stays_the_import_path():
    reexported = [n for n in point_guard_macos.__all__ if not n.isupper()]
    assert reexported
    for name in reexported:
        assert getattr(apps_macos, name) is getattr(point_guard_macos, name)
        assert name in apps_macos.__all__


def _fake_desktop(fakes: _Fakes, monkeypatch) -> None:
    """The real FFI bodies, with only the window list stubbed."""
    monkeypatch.setattr(macos_ffi, "window_list", _desktop)
    fakes.proc.paths[DOCK_PID] = DOCK_EXECUTABLE
    fakes.hit.displays = [(1, DISPLAY)]
    fakes.hit.enable_window_ids()


def test_the_hit_test_runs_end_to_end_on_the_fake_frameworks(fakes: _Fakes, monkeypatch):
    _fake_desktop(fakes, monkeypatch)
    fakes.hit.stage(513.0, 310.0, TEXTEDIT_PID, window_id=TEXTEDIT.window_id)
    assert apps_macos.point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]).granted is True
    (system_wide,) = fakes.hit.system_wide
    timeouts = fakes.calls_named(fakes.ax, "AXUIElementSetMessagingTimeout")
    assert all(elem != system_wide for elem, _seconds in timeouts)
    # The element at the point and its window have the timeout of every other read.
    hit = {fakes.heap.identity(copy) for copy in fakes.hit.copies}
    assert hit and hit < bound_before_read(fakes)
    # The system-wide element and the copied hit are both released.
    assert system_wide in fakes.heap.released
    assert all(copy in fakes.heap.released for copy in fakes.hit.copies)
    # Each button is read before the hit test and again after it.
    buttons = [args for name, args in fakes.hit.calls if name == "CGEventSourceButtonState"]
    assert buttons == [(1, 0), (0, 0), (1, 1), (0, 1), (1, 2), (0, 2)] * 2


def test_a_missing_window_symbol_refuses_every_grant(fakes: _Fakes, monkeypatch):
    # Without ``_AXUIElementGetWindow`` no element names a window, so nothing can be
    # matched to the target's layer-0 windows.
    _fake_desktop(fakes, monkeypatch)
    del fakes.ax._AXUIElementGetWindow
    fakes.hit.stage(513.0, 310.0, TEXTEDIT_PID, window_id=TEXTEDIT.window_id)
    assert apps_macos.point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]) == PointVerdict(
        False, "accessibility names none of its layer-0 windows there", (513.0, 310.0)
    )


def test_the_hit_test_refuses_end_to_end_where_accessibility_names_the_dock(
    fakes: _Fakes, monkeypatch
):
    _fake_desktop(fakes, monkeypatch)
    fakes.hit.stage(513.0, 310.0, DOCK_PID, window_id=7)
    assert apps_macos.point_verdict(TEXTEDIT_PID, [(513.0, 310.0)]).granted is False
    # Another pid's element: its window is never read.
    assert not any(
        key[1] == "AXWindow" for key in fakes.calls_named(fakes.ax, "AXUIElementCopyAttributeValue")
    )


def test_ax_element_at_returns_none_on_an_ax_error(fakes: _Fakes):
    with macos_ffi.ax_system_wide() as system_wide:
        assert macos_ffi.ax_element_at(system_wide, 5.0, 500.0, TEXTEDIT_PID) is None
    assert fakes.hit.calls[1] == (
        "AXUIElementCopyElementAtPosition",
        (fakes.hit.system_wide[0], (5.0, 500.0)),
    )


def test_ax_element_at_reads_no_window_without_the_private_symbol(fakes: _Fakes):
    fakes.hit.stage(513.0, 310.0, TEXTEDIT_PID, window_id=TEXTEDIT.window_id)
    with macos_ffi.ax_system_wide() as system_wide:
        hit = macos_ffi.ax_element_at(system_wide, 513.0, 310.0, TEXTEDIT_PID)
    assert hit == AXHit(pid=TEXTEDIT_PID, window_id=0)


def test_ax_element_at_falls_back_to_the_elements_own_window(fakes: _Fakes):
    fakes.hit.enable_window_ids()
    element = fakes.hit.stage(513.0, 95.0, TEXTEDIT_PID)
    fakes.hit.window_ids[element] = TEXTEDIT.window_id
    with macos_ffi.ax_system_wide() as system_wide:
        hit = macos_ffi.ax_element_at(system_wide, 513.0, 95.0, TEXTEDIT_PID)
    assert hit == AXHit(pid=TEXTEDIT_PID, window_id=TEXTEDIT.window_id)


def test_ax_element_at_refuses_an_ax_window_that_is_not_an_element(fakes: _Fakes):
    fakes.hit.enable_window_ids()
    element = fakes.hit.stage(513.0, 310.0, TEXTEDIT_PID)
    fakes.hit.window_ids[element] = TEXTEDIT.window_id
    # A value of another type, which the fake would even resolve to a window id: it is
    # never handed to ``_AXUIElementGetWindow``.
    not_a_window = fakes.new_string("not a window")
    fakes.hit.window_ids[not_a_window] = 999
    fakes.ax.attrs[(element, "AXWindow")] = not_a_window
    with macos_ffi.ax_system_wide() as system_wide:
        hit = macos_ffi.ax_element_at(system_wide, 513.0, 310.0, TEXTEDIT_PID)
    assert hit == AXHit(pid=TEXTEDIT_PID, window_id=0)


def test_display_bounds_at_reads_the_display_under_the_point(fakes: _Fakes):
    fakes.hit.displays = [(1, DISPLAY), (2, (1728.0, 0.0, 1920.0, 1080.0))]
    assert macos_ffi.display_bounds_at(2000.0, 10.0) == (1728.0, 0.0, 1920.0, 1080.0)
    assert macos_ffi.display_bounds_at(-5.0, 10.0) is None
    fakes.hit.display_error = 1001
    assert macos_ffi.display_bounds_at(10.0, 10.0) is None


@pytest.mark.parametrize("held", ["held", "held_remotely"])
def test_mouse_button_down_reads_each_posted_button_here_and_over_screen_sharing(
    fakes: _Fakes, held: str
):
    assert macos_ffi.mouse_button_down() is False
    setattr(fakes.hit, held, {2})
    assert macos_ffi.mouse_button_down() is True


# ── a later press of a click whose first one went out ──


@pytest.mark.parametrize(
    ("above", "granted"),
    [
        pytest.param((), True, id="nothing new"),
        pytest.param(
            (_win(1, TEXTEDIT_PID, "TextEdit", 101, (500, 300, 90, 90)),), True, id="its menu"
        ),
        pytest.param(
            (_win(1, TEXTEDIT_PID, "TextEdit", 0, (500, 300, 90, 90)),), True, id="its window"
        ),
        pytest.param((_win(1, MAIL_PID, "Mail", 0, (500, 300, 90, 90)),), False, id="another app"),
        pytest.param(
            (_win(1, MAIL_PID, "Mail", 0, (900, 300, 90, 90)),), True, id="beside the point"
        ),
        pytest.param((SPOTLIGHT,), False, id="Spotlight"),
    ],
)
def test_a_later_press_is_held_back_by_another_app_alone(guard, above, granted):
    _desktop_guard(guard, [*above, *_desktop()])
    verdict = point_guard_macos.no_other_app_at(TEXTEDIT_PID, (513.0, 310.0))
    assert verdict.granted is granted, verdict.label


def test_a_later_press_follows_when_the_window_there_is_not_known(guard, monkeypatch):
    nameless = dataclasses.replace(_win(1, MAIL_PID, "Mail", 0, (0, 0, 1, 1)), bounds=None)
    _desktop_guard(guard, [nameless, *_desktop()])
    assert point_guard_macos.no_other_app_at(TEXTEDIT_PID, (513.0, 310.0)).granted

    def unread(**_how):
        raise RuntimeError("no list")

    monkeypatch.setattr(point_guard_macos, "on_screen_windows", unread)
    assert point_guard_macos.no_other_app_at(TEXTEDIT_PID, (513.0, 310.0)).granted
