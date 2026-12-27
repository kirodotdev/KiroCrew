"""Window listing on Windows: ``apps_windows.list_windows`` and the dispatcher over it.

The cases pinned below: each listing holds only the windows of the resolved
application, also behind one broker process; the driver returns them; a listed title
passed as ``app`` can reach that window, or another window or application when names
and titles overlap; and Kiro Crew's own dashboard window is refused by name and left
out of its browser's listing.

Zero native calls: ``windows_ffi`` is monkeypatched.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from computer_use_identity_helpers import FRAME_HOST, stage_program_files
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable
from test_computer_use_window_list_macos import DASHBOARD_TITLES, route_through

from kiro_crew.computer_use import apps_windows, enable_state, windows_driver
from kiro_crew.computer_use import windows_ffi as win_ffi
from kiro_crew.computer_use.types import ERROR_PREFIX, TOOL_LIST_WINDOWS


@contextmanager
def _null_scope():
    yield


def _w(
    hwnd: int,
    pid: int,
    title: str,
    exe: str = "notepad.exe",
    cls: str = "Notepad",
    root: "int | None" = None,
    image: str = "",
) -> win_ffi.WindowInfo:
    return win_ffi.WindowInfo(
        hwnd=hwnd,
        root_hwnd=hwnd if root is None else root,
        pid=pid,
        title=title,
        class_name=cls,
        exe_name=exe,
        bounds=(0.0, 0.0, 100.0, 100.0),
        image_path=image,
    )


@pytest.fixture
def win_windows(monkeypatch: pytest.MonkeyPatch):
    infos = [
        _w(0x10, 42, "a.txt - Notepad"),
        _w(0x20, 42, "b.txt - Notepad"),
        _w(0x30, 43, "c.txt - Notepad"),
        # Two packaged apps behind one broker pid: each is its own application. The
        # broker is the system window host only at its system folder path.
        _w(0x40, 7, "Settings", exe="ApplicationFrameHost.exe", image=FRAME_HOST),
        _w(0x50, 7, "HP Audio Control", exe="ApplicationFrameHost.exe", image=FRAME_HOST),
    ]
    stage_program_files(monkeypatch)
    monkeypatch.setattr(win_ffi, "window_list", lambda: list(infos))
    monkeypatch.setattr(win_ffi, "dpi_awareness_scope", _null_scope)
    monkeypatch.setattr(win_ffi, "window_bounds", lambda h: (1.0, 2.0, 3.0, 4.0))
    monkeypatch.setattr(win_ffi, "window_is_live", lambda h: True)
    return infos


def test_windows_lists_the_windows_of_the_same_process_only(win_windows):
    notepad = apps_windows.resolve_app("notepad")
    listed = apps_windows.list_windows(notepad)
    assert [w.window_id for w in listed] == [0x10, 0x20]
    assert listed[0].bounds == (1.0, 2.0, 3.0, 4.0)


def test_windows_lists_no_window_whose_title_was_cut_at_a_nul(win_windows):
    """A title cut at a NUL would be judged as the text before it, so the listing
    leaves the window out; ``list_apps`` keeps it with the title it reads."""
    win_windows[1] = replace(win_windows[1], title="b.txt", title_read=False)
    notepad = apps_windows.resolve_app("notepad")
    assert [w.window_id for w in apps_windows.list_windows(notepad)] == [0x10]
    apps = [(a.window_id, a.window_title) for a in apps_windows.list_apps() if a.pid == 42]
    assert apps == [(0x10, "a.txt - Notepad"), (0x20, "b.txt")]


def test_windows_leaves_out_the_handle_a_cut_title_was_published_under(win_windows):
    """``list_apps`` publishes a window under its top-level handle (``root_hwnd``), which
    can be another window's, so a title cut there leaves out that handle, not only the
    window's own one."""
    win_windows[1] = replace(
        win_windows[1], hwnd=0x21, root_hwnd=0x20, title="b.txt", title_read=False
    )
    notepad = apps_windows.resolve_app("notepad")
    assert [w.window_id for w in apps_windows.list_windows(notepad)] == [0x10]
    apps = [(a.window_id, a.window_title) for a in apps_windows.list_apps() if a.pid == 42]
    assert apps == [(0x10, "a.txt - Notepad"), (0x20, "b.txt")]


def test_windows_lists_a_title_with_a_lone_surrogate_by_its_text(win_windows):
    """A lone UTF-16 surrogate is one unit of the title, read in full: listed as is."""
    win_windows[1] = replace(win_windows[1], title="b.txt \ud83d - Notepad")
    notepad = apps_windows.resolve_app("notepad")
    listed = apps_windows.list_windows(notepad)
    assert [(w.window_id, w.title) for w in listed] == [
        (0x10, "a.txt - Notepad"),
        (0x20, "b.txt \ud83d - Notepad"),
    ]


def test_the_windows_driver_returns_the_app_windows(win_windows):
    notepad = apps_windows.resolve_app("notepad")
    result = windows_driver.WindowsBackend().list_windows(notepad)
    assert result.ok is True, result.text
    assert [w.window_id for w in result.windows] == [0x10, 0x20]


def test_windows_lists_one_window_per_app_behind_one_broker(win_windows):
    """Settings and HP Audio Control share a pid; neither is a window of the other."""
    settings = apps_windows.resolve_app("Settings")
    assert [w.window_id for w in apps_windows.list_windows(settings)] == [0x40]


def test_windows_an_unreadable_image_name_keeps_each_window_its_own_app(
    monkeypatch: pytest.MonkeyPatch,
):
    """A window whose process the gateway cannot open has no image name, so its title
    is its name and its bundle id is empty. Two such windows under one pid are told
    apart by that name, not merged by the shared pid and the shared empty bundle id."""
    _win_desktop(
        monkeypatch,
        _w(0x40, 7, "Settings", exe=""),
        _w(0x50, 7, "HP Audio Control", exe=""),
    )
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    settings = apps_windows.resolve_app("Settings")
    assert (settings.name, settings.bundle_id) == ("Settings", "")
    assert [w.window_id for w in apps_windows.list_windows(settings)] == [0x40]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("mspaint", [(0x80, "Untitled - Paint")]),
        ("explorer", [(0x90, "Documents")]),
        ("chrome", [(0xA0, "Kiro Crew - Google Chrome")]),
    ],
    ids=["transient-popup", "shell-window", "denied-handle"],
)
def test_windows_lists_only_the_windows_list_apps_publishes(
    monkeypatch: pytest.MonkeyPatch, query: str, expected: list
):
    """The listing narrows ``list_apps``' entries, so it keeps its filters: Paint's
    97x52 ``PopupHost`` and Explorer's taskbar are not windows of those apps, and a
    window whose title is denied keeps its handle against a later frame under the
    same top-level handle. Enumerating the raw window list would list all three."""
    _win_desktop(
        monkeypatch,
        _w(
            0x81,
            50,
            "PopupHost",
            exe="mspaint.exe",
            cls="Microsoft.UI.Content.PopupWindowSiteBridge",
        ),
        _w(0x80, 50, "Untitled - Paint", exe="mspaint.exe", cls="MSPaintApp"),
        _w(0x91, 9, "", exe="explorer.exe", cls="Shell_TrayWnd"),
        _w(0x90, 9, "Documents", exe="explorer.exe", cls="CabinetWClass"),
        _w(0xA0, 77, "Kiro Crew - Google Chrome", exe="chrome.exe", cls="Chrome_WidgetWin_1"),
        _w(0xA1, 77, "Hacker News", exe="chrome.exe", cls="Chrome_WidgetWin_1", root=0xA0),
    )
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    app = apps_windows.resolve_app(query)
    assert [(w.window_id, w.title) for w in apps_windows.list_windows(app)] == expected


def test_windows_a_listed_title_reaches_that_window(win_windows):
    """On Windows ``app`` matches a title fragment, so a title from the listing
    resolves to that window rather than the app's first one."""
    assert apps_windows.resolve_app("b.txt - Notepad").window_id == 0x20


def test_windows_a_title_inside_another_or_shared_can_reach_the_other_window(
    monkeypatch: pytest.MonkeyPatch,
):
    """The documented limit of passing a listed title as ``app``: the fragment tier
    returns the frontmost window whose title CONTAINS the query. So a title inside a
    window title in front of it, and the second of two identical titles, resolve to
    the front window; the skill tells the model to check the ``Window:`` line."""
    _win_desktop(
        monkeypatch,
        _w(0x10, 42, "data.txt - Notepad"),
        _w(0x20, 42, "a.txt - Notepad"),
        _w(0x30, 42, "Untitled - Notepad"),
        _w(0x40, 42, "Untitled - Notepad"),
    )
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    listed = apps_windows.list_windows(apps_windows.resolve_app("notepad"))
    assert [w.window_id for w in listed] == [0x10, 0x20, 0x30, 0x40]
    assert apps_windows.resolve_app("a.txt - Notepad").window_id == 0x10
    assert apps_windows.resolve_app("Untitled - Notepad").window_id == 0x30


def test_windows_a_short_title_can_resolve_to_another_application(
    monkeypatch: pytest.MonkeyPatch,
):
    """The documented limit across applications: ``resolve_app`` tries names and
    bundle ids (exact, the ``.exe`` stem, then a substring) before any window title.
    So the listed title "Window" resolves to ``WindowsTerminal.exe``, whose name
    contains it, though the terminal is the last window on screen; the skill tells
    the model to check both the ``App=`` and the ``Window:`` line before acting."""
    _win_desktop(
        monkeypatch,
        _w(0x31, 31, "Helper App", exe="helperapp.exe"),
        _w(0x32, 31, "Window", exe="helperapp.exe"),
        _w(0x10, 20, "Windows PowerShell", exe="WindowsTerminal.exe"),
    )
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    listed = apps_windows.list_windows(apps_windows.resolve_app("helperapp"))
    assert [(w.window_id, w.title) for w in listed] == [(0x31, "Helper App"), (0x32, "Window")]
    reached = apps_windows.resolve_app("Window")
    assert (reached.bundle_id, reached.window_id) == ("WindowsTerminal.exe", 0x10)


def _win_desktop(monkeypatch: pytest.MonkeyPatch, *infos: win_ffi.WindowInfo) -> None:
    monkeypatch.setattr(win_ffi, "window_list", lambda: list(infos))
    monkeypatch.setattr(win_ffi, "dpi_awareness_scope", _null_scope)
    monkeypatch.setattr(win_ffi, "window_bounds", lambda h: (1.0, 2.0, 3.0, 4.0))
    monkeypatch.setattr(win_ffi, "window_is_live", lambda h: True)


@pytest.mark.parametrize("dashboard", DASHBOARD_TITLES)
def test_windows_naming_the_dashboard_window_is_refused(
    keystone: Path, fake_backend, monkeypatch, dashboard: str
):
    """On Windows ``app`` also matches a window title, so the dashboard's own title, or
    the browser's name when the dashboard is its first window, resolves to that window."""
    _enable(keystone)
    listed = route_through(monkeypatch, fake_backend, apps_windows)
    _win_desktop(
        monkeypatch,
        _w(0x60, 77, dashboard, exe="chrome.exe"),
        _w(0x61, 77, "Hacker News - Google Chrome", exe="chrome.exe"),
    )
    for query in (dashboard, "chrome"):
        out = _dispatch(TOOL_LIST_WINDOWS, app=query)
        assert out.startswith(ERROR_PREFIX), (query, out)
    assert listed == []


@pytest.mark.parametrize("dashboard", DASHBOARD_TITLES)
def test_windows_lists_a_browser_without_its_dashboard_window(
    keystone: Path, fake_backend, monkeypatch, dashboard: str
):
    """Windows identity and input are per top-level window, so the browser's other
    window stays listed, as ``computer_list_apps`` lists it, and the dashboard window
    is left out."""
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_windows)
    _win_desktop(
        monkeypatch,
        _w(0x61, 77, "Hacker News - Google Chrome", exe="chrome.exe"),
        _w(0x60, 77, dashboard, exe="chrome.exe"),
    )
    out = _dispatch(TOOL_LIST_WINDOWS, app="chrome")
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {0x61}" in out
    assert f"window_id {0x60}" not in out
    assert "Atlas" not in out and "Kiro Crew" not in out


def test_windows_a_window_that_only_mentions_the_bot_name_is_listed(
    keystone: Path, fake_backend, monkeypatch
):
    _enable(keystone)
    route_through(monkeypatch, fake_backend, apps_windows)
    _win_desktop(monkeypatch, _w(0x70, 88, "Atlas notes - Notepad"))
    out = _dispatch(TOOL_LIST_WINDOWS, app="notepad")
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {0x70}" in out
