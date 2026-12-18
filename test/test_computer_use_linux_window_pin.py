"""``LinuxBackend.resolve_window``: an app narrowed to one of its listed windows.

Each test drives the real :class:`LinuxBackend` through the fakes of
``test_computer_use_linux_driver.py`` (its :class:`Desk`).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_computer_use_linux_driver import (
    CALC_CLASS,
    FIXTURE,
    Desk,
    add_fixture,
    make_desk,
)

from kiro_crew.computer_use import enable_state, launch_linux
from kiro_crew.computer_use.types import TOOL_LIST_WINDOWS
from kiro_crew.computer_use.window_pin import ERR_WINDOW_NOT_FOUND

ABOUT = 0x00600010
DASHBOARD = 0x00600020


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture
def desk(tmp_path: Path, request: pytest.FixtureRequest) -> Desk:
    world = make_desk(tmp_path, request)
    world.display.add_window(ABOUT, net_wm_name="About", wm_class=CALC_CLASS)
    return world


def test_a_listed_window_of_the_process_is_pinned(desk: Desk) -> None:
    result = desk.backend.resolve_window(desk.app, ABOUT)
    assert result.ok, result.text
    assert result.app is not None
    assert (result.app.window_id, result.app.window_title) == (ABOUT, "About")
    assert result.app.pinned_window is True
    assert (result.app.pid, result.app.bundle_id) == (desk.app.pid, desk.app.bundle_id)
    desk.assert_x_closed()


def test_a_window_of_another_process_is_refused(desk: Desk) -> None:
    """X recycles ids, so the id alone is no proof the window is this app's."""
    add_fixture(desk.display)
    result = desk.backend.resolve_window(desk.app, FIXTURE)
    assert not result.ok and result.app is None
    assert result.text == ERR_WINDOW_NOT_FOUND.format(
        window_id=FIXTURE, app=desk.app.name, tool=TOOL_LIST_WINDOWS
    )


def test_a_denied_sibling_stands_for_the_process_unpinned(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in ``list_apps``: the dashboard's window is returned, so the policy refuses."""
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "")
    desk.display.add_window(DASHBOARD, net_wm_name="Kiro Crew", wm_class=CALC_CLASS)
    result = desk.backend.resolve_window(desk.app, ABOUT)
    assert result.ok, result.text
    assert result.app is not None
    assert (result.app.window_id, result.app.pinned_window) == (DASHBOARD, False)
