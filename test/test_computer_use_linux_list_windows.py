"""``LinuxBackend.list_windows``: every window of the resolved app's process on the
user's screen on route ``x``, and the refusal on a Wayland desktop.

Each test drives the real :class:`LinuxBackend` through the fakes of
``test_computer_use_linux_driver.py`` (its :class:`Desk`), or of
``test_computer_use_linux_wayland.py`` for route ``wa``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_computer_use_linux_driver import CALC, CALC_CLASS, Desk, add_fixture, make_desk

from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.types import PLATFORM_LINUX, REFUSAL_UNSUPPORTED, AppRef

ABOUT = 0x00600010
PREFS = 0x00600020


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture
def desk(tmp_path: Path, request: pytest.FixtureRequest) -> Desk:
    return make_desk(tmp_path, request)


def test_list_windows_lists_every_window_of_the_process_topmost_first(desk: Desk) -> None:
    """The windows ``list_apps`` collapses to one entry, each with its xid and rect,
    and no window of another process."""
    add_fixture(desk.display)
    desk.display.add_window(ABOUT, net_wm_name="About", wm_class=CALC_CLASS)
    result = desk.backend.list_windows(desk.app)
    assert result.ok, result.text
    assert [(w.window_id, w.title) for w in result.windows] == [
        (ABOUT, "About"),
        (CALC, "Calculator"),
    ]
    assert result.windows[1].bounds == (100.0, 50.0, 400.0, 300.0)
    desk.assert_x_closed()


def test_on_route_x_a_minimized_window_and_an_unmapped_one_are_not_listed(desk: Desk) -> None:
    """A window manager's list holds every window it manages, a minimized one
    (``_NET_WM_STATE_HIDDEN``) and an unmapped one included. A window is left out when it
    is not viewable, when it is marked ``_NET_WM_STATE_HIDDEN``, when its
    ``_NET_WM_DESKTOP`` names a workspace other than the root window's
    ``_NET_CURRENT_DESKTOP``, or when its bounds lie wholly outside the root window. This
    test holds the first two, as ``x11_capture`` reads them; the two tests after it hold
    the others."""
    from kiro_crew.computer_use import x11_wire as xw

    d = desk.display
    d.add_window(ABOUT, net_wm_name="About", wm_class=CALC_CLASS)
    d.set_property(ABOUT, "_NET_WM_STATE", "ATOM", 32, [d.atom("_NET_WM_STATE_HIDDEN")])
    d.add_window(PREFS, net_wm_name="Preferences", wm_class=CALC_CLASS, map_state=xw.MAP_UNMAPPED)
    d.set_property(d.root, "_NET_CLIENT_LIST_STACKING", "WINDOW", 32, [CALC, ABOUT, PREFS])
    result = desk.backend.list_windows(desk.app)
    assert result.ok, result.text
    assert [w.window_id for w in result.windows] == [CALC]


def _on_workspace(desk: Desk, current: "list[int] | None", own: "dict[int, object]") -> None:
    """Stage the root's ``_NET_CURRENT_DESKTOP`` (``None``: absent) and each window's
    ``_NET_WM_DESKTOP``: a list of CARDINALs, or a ``(type, format, value)`` triple."""
    d = desk.display
    if current is not None:
        d.set_property(d.root, "_NET_CURRENT_DESKTOP", "CARDINAL", 32, current)
    for xid, value in own.items():
        if isinstance(value, tuple):
            d.set_property(xid, "_NET_WM_DESKTOP", *value)
        else:
            d.set_property(xid, "_NET_WM_DESKTOP", "CARDINAL", 32, value)


@pytest.mark.parametrize(
    ("current", "value", "listed"),
    [
        ([0], [1], False),
        ([0], [0xFFFFFFFF], True),
        ([0], None, True),
        (None, [1], True),
        ([0], [1, 1], True),
        ([0], ("STRING", 8, b"1"), True),
        ([0, 0], [1], True),
    ],
    ids=[
        "another-workspace",
        "every-workspace",
        "no-net-wm-desktop",
        "no-current-desktop",
        "two-cardinals",
        "not-a-cardinal",
        "current-not-one-cardinal",
    ],
)
def test_on_route_x_a_window_on_another_workspace_is_not_listed(
    desk: Desk, current: "list[int] | None", value: object, listed: bool
) -> None:
    """A window whose ``_NET_WM_DESKTOP`` names a workspace other than the root's
    ``_NET_CURRENT_DESKTOP`` is left out. One with no ``_NET_WM_DESKTOP``, with the value
    for every workspace, or with a value that is not one CARDINAL is kept, and so is every
    window when the root has no ``_NET_CURRENT_DESKTOP``, or one that is not one CARDINAL."""
    d = desk.display
    d.add_window(ABOUT, net_wm_name="About", wm_class=CALC_CLASS)
    _on_workspace(desk, current, {} if value is None else {ABOUT: value})
    result = desk.backend.list_windows(desk.app)
    assert result.ok, result.text
    assert [w.window_id for w in result.windows] == ([ABOUT, CALC] if listed else [CALC])


@pytest.mark.parametrize(
    ("x", "y", "listed"),
    [(1600, 0, False), (-100, 0, False), (0, 1000, False), (0, -100, False), (1599, 999, True)],
    ids=["right-of-it", "left-of-it", "below-it", "above-it", "one-pixel-inside"],
)
def test_on_route_x_a_window_wholly_outside_the_root_window_is_not_listed(
    desk: Desk, x: int, y: int, listed: bool
) -> None:
    """A window manager with viewports keeps a window of another viewport mapped at bounds
    wholly outside the root window, so such a window is left out; one that reaches into
    the root window by one pixel is kept."""
    d = desk.display
    root = d.windows[d.root]
    assert (root.width, root.height) == (1600, 1000)
    d.add_window(ABOUT, net_wm_name="About", wm_class=CALC_CLASS, x=x, y=y, width=100, height=100)
    result = desk.backend.list_windows(desk.app)
    assert result.ok, result.text
    assert [w.window_id for w in result.windows] == ([ABOUT, CALC] if listed else [CALC])


def test_each_window_is_judged_by_its_own_class(desk: Desk) -> None:
    """One process can own windows of different ``WM_CLASS`` values (Chromium app
    windows do), so each listed window carries its own identity and the target policy
    leaves out the one whose class the operator blocks, though the resolved one passes."""
    from kiro_crew.computer_use import tools
    from kiro_crew.computer_use.types import PolicyConfig

    desk.display.add_window(ABOUT, net_wm_name="Inbox", wm_class=("mail", "Mail"))
    result = desk.backend.list_windows(desk.app)
    assert result.ok, result.text
    assert [w.app.name for w in result.windows if w.app] == ["Mail", CALC_CLASS[1]]
    cfg = PolicyConfig(extra_denied_apps=("Mail",))
    shown = tools._permitted_windows(result.windows, desk.app, cfg, verify_anchor=None)
    assert [w.window_id for w in shown] == [CALC]


def test_list_windows_on_a_refused_session_is_the_refusal() -> None:
    # A DISPLAY over the network is refused from the environment alone, Wayland or not.
    env = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": "remote:0"}
    result = LinuxBackend(env=env).list_windows(AppRef(name="x", pid=1))
    assert not result.ok and result.windows == ()
    assert result.text == REFUSAL_UNSUPPORTED.format(
        platform=PLATFORM_LINUX, reason=ls.R_TCP.format(display="remote:0")
    )


def test_on_route_wa_the_listing_is_refused_and_nothing_is_read(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """With no X server nothing tells the driver which frames are on the user's screen,
    so the listing is refused before any connection, and no AT-SPI call is made."""
    from test_computer_use_linux_wayland import EDITOR_PID, make_wl

    wl = make_wl(tmp_path, request)
    wl.bus.calls.clear()
    result = wl.backend.list_windows(AppRef(name="editor", pid=EDITOR_PID))
    assert (result.ok, result.text, result.windows) == (False, ld._ERR_LIST_WINDOWS_WAYLAND, ())
    assert "computer_list_apps" in result.text and "computer_get_state" in result.text
    assert (wl.bus.calls, wl.x_opens) == ([], [])


def test_on_route_x_a_window_whose_title_could_not_be_read_is_not_listed(desk: Desk) -> None:
    """A name that gives no text is unknown, not untitled, and the target policy judges a
    listed window by its title, so the window is left out; one with no name is listed."""
    desk.display.add_window(ABOUT, wm_class=CALC_CLASS)
    desk.display.set_property(ABOUT, "_NET_WM_NAME", "UTF8_STRING", 8, b"\0Payroll")
    desk.display.add_window(ABOUT + 2, wm_class=CALC_CLASS)
    result = desk.backend.list_windows(desk.app)
    assert result.ok, result.text
    assert [(w.window_id, w.title) for w in result.windows] == [
        (ABOUT + 2, ""),
        (CALC, "Calculator"),
    ]


@pytest.mark.parametrize(
    "net",
    [
        ("UTF8_STRING", 8, b"\0Payroll"),
        ("STRING", 8, b"Payroll"),
        ("UTF8_STRING", 16, b"P\0a\0y\0r\0"),
        ("UTF8_STRING", 32, b"Payr"),
    ],
    ids=["nul-first", "type-string", "format-16", "format-32"],
)
def test_on_route_x_a_net_wm_name_that_gives_no_text_is_not_listed_by_its_wm_name(
    desk: Desk, net: tuple[str, int, bytes]
) -> None:
    """``WM_NAME`` reads "Safe" in full, but the policy would judge "Safe" and never the
    word ``_NET_WM_NAME`` holds, so the window is left out; with ``WM_NAME`` alone it is
    listed as "Safe"."""
    desk.display.add_window(ABOUT, wm_class=CALC_CLASS)
    desk.display.set_property(ABOUT, "_NET_WM_NAME", *net)
    desk.display.set_property(ABOUT, "WM_NAME", "STRING", 8, b"Safe")
    desk.display.add_window(ABOUT + 2, wm_class=CALC_CLASS)
    desk.display.set_property(ABOUT + 2, "WM_NAME", "STRING", 8, b"Safe")
    result = desk.backend.list_windows(desk.app)
    assert result.ok, result.text
    assert [(w.window_id, w.title) for w in result.windows] == [
        (ABOUT + 2, "Safe"),
        (CALC, "Calculator"),
    ]
