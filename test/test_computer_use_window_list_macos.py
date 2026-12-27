"""Window listing on macOS: ``apps_macos.list_windows`` and the dispatcher over it.

The cases pinned below: every layer-0 window of the resolved process is listed, an
app-modal dialog first; the driver returns them, and a failure in the enumeration is
its guard's refusal; and a browser showing Kiro Crew's own dashboard in any window
lists none, while a window that only mentions the bot's name is listed.

Zero native calls: ``macos_ffi`` is monkeypatched, except in the one test that builds
window names with the real CoreFoundation, on macOS only.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import (
    apps_macos,
    enable_state,
    macos_driver,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    render,
)
from kiro_crew.computer_use.render import UNLISTED_WINDOWS_NOTE
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    TOOL_LIST_WINDOWS,
    AppRef,
    DriverResult,
)

#: Tab titles of the dashboard: the default name, and a bot renamed "Atlas" in the
#: shapes the target policy recognises (a page label, the unread badge, Edge's tab
#: count, a right-to-left browser's direction marks).
DASHBOARD_TITLES = [
    "Kiro Crew - Google Chrome",
    "Settings — Atlas - Google Chrome",
    "(2) Atlas - Google Chrome",
    "Atlas and 2 more pages - Personal - Microsoft Edge",
    "\u202aSettings — Atlas\u202c - Google Chrome",
]


def route_through(monkeypatch: pytest.MonkeyPatch, fake, module) -> list:
    """Make the dispatcher resolve and list windows with *module*'s own code.

    Returns the list of apps ``list_windows`` was asked about, so a test can show the
    listing was never reached.
    """
    listed: list = []
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "Atlas")
    monkeypatch.setattr(
        fake, "resolve_app", lambda query: DriverResult(ok=True, app=module.resolve_app(query))
    )

    def list_windows(app):
        listed.append(app)
        return DriverResult(ok=True, windows=module.list_windows(app))

    monkeypatch.setattr(fake, "list_windows", list_windows)
    return listed


def _mac_win(window_id: int, pid: int, title: str, bounds=(0.0, 0.0, 800.0, 600.0)):
    return macos_ffi.WindowInfo(
        window_id=window_id, pid=pid, owner_name="Notes", title=title, layer=0, bounds=bounds
    )


@pytest.fixture
def mac_windows(monkeypatch: pytest.MonkeyPatch):
    """A Notes process with a 66x20 helper in front of its main window."""
    windows = [
        _mac_win(71, 500, "Window", bounds=(10.0, 10.0, 66.0, 20.0)),
        _mac_win(72, 500, "All on My Mac", bounds=(0.0, 25.0, 1200.0, 800.0)),
        _mac_win(80, 501, "Other app"),
        macos_ffi.WindowInfo(
            window_id=90, pid=500, owner_name="Notes", title="menu", layer=25, bounds=None
        ),
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
    return windows


_NOTES = AppRef(name="Notes", pid=500, bundle_id="com.apple.Notes", window_id=71)


def test_macos_lists_every_layer_zero_window_of_the_process(mac_windows):
    listed = apps_macos.list_windows(_NOTES)
    assert [w.window_id for w in listed] == [71, 72]
    assert listed[0].bounds == (10.0, 10.0, 66.0, 20.0)


def test_macos_lists_no_window_for_a_ref_with_no_process(mac_windows):
    """A ref with no pid names no process, so no window of the window list is its,
    even one the window server reports with pid 0."""
    mac_windows.append(
        macos_ffi.WindowInfo(window_id=96, pid=0, owner_name="", title="stray", layer=0)
    )
    assert apps_macos.list_windows(replace(_NOTES, pid=0)) == ()


def test_macos_lists_an_app_modal_dialog_first(mac_windows, monkeypatch: pytest.MonkeyPatch):
    """An app-modal alert sits on the modal-panel layer over the document, which takes
    no input while it shows. ``list_apps`` keeps it as the app's window, so the listing
    shows it too, in front; a modal panel of a process with no layer-0 window (one
    another process draws for the app) is listed for nobody."""
    alert = macos_ffi.WindowInfo(
        window_id=70,
        pid=500,
        owner_name="Notes",
        title="",
        layer=macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL,
        bounds=(300.0, 200.0, 420.0, 160.0),
        alpha=1.0,
    )
    service_panel = replace(alert, window_id=95, pid=502, owner_name="Open and Save Panel")
    mac_windows[:0] = [alert, service_panel]
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    assert [w.window_id for w in apps_macos.list_windows(_NOTES)] == [70, 71, 72]
    assert apps_macos.list_windows(replace(_NOTES, pid=502)) == ()
    assert [app.window_id for app in apps_macos.list_apps() if app.pid == 500] == [70]


@pytest.mark.parametrize("dialog_read", [True, False])
def test_macos_lists_no_window_whose_title_it_could_not_read(mac_windows, dialog_read: bool):
    """A title macOS withheld reads as "", which is unknown, not untitled, and the
    target policy judges a listed window by its title, so that window is not listed.
    A window whose name reads back "" is, an untitled app-modal dialog included."""
    dialog = macos_ffi.WindowInfo(
        window_id=70,
        pid=500,
        owner_name="Notes",
        title="",
        layer=macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL,
        bounds=(300.0, 200.0, 420.0, 160.0),
        alpha=1.0,
        title_read=dialog_read,
    )
    mac_windows[1] = replace(mac_windows[1], title="", title_read=False)
    mac_windows[:0] = [dialog]
    mac_windows.append(_mac_win(73, 500, ""))
    listed = [w.window_id for w in apps_macos.list_windows(_NOTES)]
    assert listed == ([70] if dialog_read else []) + [71, 73]
    mac_windows[:] = [replace(w, title="", title_read=False) for w in mac_windows]
    assert apps_macos.list_windows(_NOTES) == ()


def test_the_macos_driver_returns_the_process_windows(mac_windows):
    result = macos_driver.MacOSBackend().list_windows(_NOTES)
    assert result.ok is True, result.text
    assert [w.window_id for w in result.windows] == [71, 72]


def test_a_macos_enumeration_failure_is_the_driver_guards_refusal(monkeypatch):
    """The enumeration runs inside the driver's guard, so a failure in it is a refusal
    in the guard's wording, not an exception out of the driver."""

    def broken(app: AppRef):
        raise RuntimeError("window server gone")

    monkeypatch.setattr(apps_macos, "list_windows", broken)
    result = macos_driver.MacOSBackend().list_windows(_NOTES)
    assert (result.ok, result.text) == (False, "list_windows failed unexpectedly (RuntimeError)")


def test_the_macos_drivers_listing_verb_is_the_mixins():
    """``MacOSBackend`` has ``list_windows`` from ``apps_macos.MacOSWindows``, named in its
    bases ahead of ``ComputerUseBackend``, so the refusing default never answers on macOS."""
    assert macos_driver.MacOSBackend.list_windows is apps_macos.MacOSWindows.list_windows


def _slides(window_id: int, title: str) -> "macos_ffi.WindowInfo":
    return macos_ffi.WindowInfo(
        window_id=window_id,
        pid=4242,
        owner_name="Slides",
        title=title,
        layer=0,
        bounds=(100.0, 200.0, 300.0, 300.0),
        alpha=1.0,
    )


def _stage_spaces(monkeypatch: pytest.MonkeyPatch, *, shown: list, elsewhere: list) -> None:
    """*shown* on the screen and *elsewhere* on another Space, staged at the three reads
    the windows of another Space are found by: the on-screen list, the list of every
    window and the Space read."""
    ids = frozenset(info.window_id for info in elsewhere)
    monkeypatch.setattr(macos_ffi, "window_list", lambda titles=True: list(shown))
    monkeypatch.setattr(macos_ffi, "all_windows", lambda titles=True: [*elsewhere, *shown])
    monkeypatch.setattr(macos_skylight, "on_other_spaces", lambda found: frozenset(found) & ids)


def test_macos_an_app_whose_windows_are_all_on_another_space_gets_an_empty_listing(
    monkeypatch: pytest.MonkeyPatch,
):
    """The listing reads the on-screen window list. An app whose only window is on another
    Space has none there, so its listing is empty and ends with the note, which says such
    a window is not listed."""
    parked = _slides(20, "Plan")
    _stage_spaces(monkeypatch, shown=[_mac_win(10, 99, "Inbox")], elsewhere=[parked])
    assert [w.window_id for w in other_space_macos.windows()] == [20]
    app = AppRef(name="Slides", pid=4242, window_id=20, window_title="Plan", other_space=True)
    result = macos_driver.MacOSBackend().list_windows(app)
    assert result.ok and result.windows == ()
    out = render.render_windows(app, result.windows)
    assert out.startswith("0 on-screen window(s) of 'Slides'")
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE)
    assert "window_id" not in out


def test_macos_an_app_with_windows_in_both_places_lists_the_on_screen_ones_only(
    monkeypatch: pytest.MonkeyPatch,
):
    """Of an app with one window on the screen and one on another Space, the listing
    holds the first only."""
    here, there = _slides(10, "Plan A"), _slides(20, "Plan B")
    _stage_spaces(monkeypatch, shown=[here], elsewhere=[there])
    assert [w.window_id for w in other_space_macos.windows()] == [20]
    app = AppRef(name="Slides", pid=4242, window_id=10, window_title="Plan A")
    assert [w.window_id for w in apps_macos.list_windows(app)] == [10]
    out = render.render_windows(app, apps_macos.list_windows(app))
    assert '- window_id 10 "Plan A"' in out and "Plan B" not in out


def _mac_browser(monkeypatch: pytest.MonkeyPatch, *titles: "str | None") -> None:
    """Browser windows 300, 301, ... front to back; ``None`` is a title not read."""
    windows = [
        macos_ffi.WindowInfo(
            window_id=300 + i,
            pid=600,
            owner_name="Google Chrome",
            title=title or "",
            layer=0,
            bounds=(0.0, 0.0, 800.0, 600.0),
            title_read=title is not None,
        )
        for i, title in enumerate(titles)
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())


@pytest.mark.parametrize("dashboard", DASHBOARD_TITLES)
@pytest.mark.parametrize("front", [True, False])
def test_macos_a_browser_showing_the_dashboard_lists_no_window(
    keystone: Path, fake_backend, monkeypatch, dashboard: str, front: bool
):
    """macOS delivers input per process, so a browser with the dashboard in any window
    is refused as a whole: in front, or behind an ordinary window of the same browser."""
    _enable(keystone)
    listed = route_through(monkeypatch, fake_backend, apps_macos)
    titles = (dashboard, "Hacker News") if front else ("Hacker News", dashboard)
    _mac_browser(monkeypatch, *titles)
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert out.startswith(ERROR_PREFIX), out
    assert listed == []


def test_macos_a_window_that_only_mentions_the_bot_name_is_listed(
    keystone: Path, fake_backend, monkeypatch
):
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, "Atlas notes", "Jira — Atlassian - Google Chrome")
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 300" in out and "window_id 301" in out


@pytest.mark.parametrize("others", [("Hacker News",), ()])
def test_macos_a_dashboard_window_whose_title_was_not_read_is_not_listed(
    keystone: Path, fake_backend, monkeypatch, others: "tuple[str, ...]"
):
    """The dashboard's window with its title withheld would pass the per-window check
    as untitled, so it is not listed, and the reply says in general terms that such
    windows never are, with no count; an app whose every title was withheld lists none."""
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_macos)
    _mac_browser(monkeypatch, None, *others)
    out = _dispatch(TOOL_LIST_WINDOWS, app="Google Chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 300" not in out and "(untitled)" not in out
    assert ("window_id 301" in out) == bool(others)
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE) and "title could not be read" in out


def _units(text: str) -> "list[int]":
    raw = text.encode("utf-16-le", "surrogatepass")
    return [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]


@pytest.mark.skipif(sys.platform != "darwin", reason="builds real CoreFoundation strings")
@pytest.mark.parametrize(
    ("name", "title", "read"),
    [
        ("Agenda\x00Payroll", "Agenda", False),
        ("Agenda\x00", "Agenda", False),
        ("Agenda\x00\x00Payroll", "Agenda", False),
        ("\x00Payroll", "", False),
        ("\U0001f600 Payroll", "\U0001f600 Payroll", True),
        ("Cafe\u0301 menu", "Cafe\u0301 menu", True),
        ("", "", True),
        (None, "", False),
        ("Payroll \ud83d", "", False),
    ],
    ids=[
        "nul-after-prefix",
        "nul-last",
        "two-nuls",
        "nul-first",
        "surrogate-pair",
        "combining-mark",
        "empty",
        "absent",
        "unpaired-surrogate",
    ],
)
def test_a_real_window_name_is_read_only_when_all_of_it_decodes(name, title, read):
    """The real CoreFoundation decode ends at a NUL and fails on an unpaired surrogate,
    so only a text with every UTF-16 unit of the name is read; ``title`` keeps what the
    decode gives, as the other tools read it."""
    cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    cf.CFStringCreateWithCharacters.restype = ctypes.c_void_p
    cf.CFStringCreateWithCharacters.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.c_long,
    ]
    cf.CFDictionaryCreateMutable.restype = ctypes.c_void_p
    cf.CFDictionaryCreateMutable.argtypes = [ctypes.c_void_p, ctypes.c_long] + [ctypes.c_void_p] * 2
    cf.CFDictionarySetValue.argtypes = [ctypes.c_void_p] * 3
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    callbacks = [
        ctypes.addressof(ctypes.c_void_p.in_dll(cf, f"kCFTypeDictionary{kind}CallBacks"))
        for kind in ("Key", "Value")
    ]
    entry = cf.CFDictionaryCreateMutable(None, 0, *callbacks)
    if name is not None:
        units = _units(name)
        value = cf.CFStringCreateWithCharacters(
            None, (ctypes.c_uint16 * len(units))(*units), len(units)
        )
        with macos_ffi.cf_string(macos_ffi.CG_WINDOW_NAME) as key:
            cf.CFDictionarySetValue(entry, key, value)
        cf.CFRelease(value)
    try:
        read_back = macos_ffi._dict_text(ctypes.c_void_p(entry), macos_ffi.CG_WINDOW_NAME)
        assert read_back == (title, read)
    finally:
        cf.CFRelease(entry)
