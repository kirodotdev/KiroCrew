"""``LinuxBackend.list_windows``: every window of the resolved app's process.

Each test drives the real :class:`LinuxBackend` through the fakes of
``test_computer_use_linux_driver.py`` (its :class:`Desk`).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_computer_use_linux_driver import CALC, CALC_CLASS, Desk, add_fixture, make_desk

from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import linux_wayland
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.types import PLATFORM_LINUX, REFUSAL_UNSUPPORTED, AppRef

ABOUT = 0x00600010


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


def test_on_route_wa_every_showing_frame_of_the_process_is_listed_without_a_rect(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """With no X server the windows are the AT-SPI frames ``list_apps`` reads, so the
    listing reads them too: both browser frames, no editor frame, and no rect, which
    only the X route reports."""
    from test_computer_use_linux_wayland import (
        BROWSER_PID,
        PAGE,
        TAB,
        browser_app,
        make_wl,
        shown,
    )

    browser = browser_app((TAB, "Mozilla Firefox", shown()), (PAGE, "Downloads", shown()))
    wl = make_wl(tmp_path, request, extra=(browser,))
    result = wl.backend.list_windows(wl.app(BROWSER_PID))
    assert result.ok, result.text
    assert [w.title for w in result.windows] == ["Mozilla Firefox", "Downloads"]
    assert all(w.window_id > 0 and w.bounds is None for w in result.windows)
    # Every frame was read, so the listing carries no note.
    assert result.text == ""


def test_on_route_wa_a_process_not_read_in_full_says_windows_may_be_missing(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The frame listing keeps fewer of the process's frames than it shows, so the
    reply says some windows may be missing, as ``list_apps`` says of a cut listing,
    instead of a short list reading as every window the app has."""
    from test_computer_use_linux_wayland import (
        BROWSER_PID,
        PAGE,
        TAB,
        browser_app,
        make_wl,
        shown,
    )

    browser = browser_app((TAB, "Mozilla Firefox", shown()), (PAGE, "Downloads", shown()))
    wl = make_wl(tmp_path, request, extra=(browser,))
    app = wl.app(BROWSER_PID)
    monkeypatch.setattr(linux_wayland, "MAX_FRAMES_PER_APP", 1)
    result = wl.backend.list_windows(app)
    assert result.ok, result.text
    assert len(result.windows) == 1
    assert result.text == ld._NOTE_WINDOWS_CUT.format(count=1)
