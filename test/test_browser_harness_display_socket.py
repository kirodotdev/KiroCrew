"""A display name with no socket behind it is not a display."""

from __future__ import annotations

import pytest

from kiro_crew import platform_compat
from kiro_crew.browser_harness import desktop_session, discover


@pytest.fixture(autouse=True)
def _probes(_floor_monkeypatch):
    """No user manager, and only the endpoints a test lists are live."""
    live: set[str] = set()
    session: dict[str, str] = {}
    _floor_monkeypatch.setattr(
        platform_compat, "_user_manager_desktop_session", lambda **_: session
    )
    _floor_monkeypatch.setattr(platform_compat, "_x11_display_is_live", lambda n: f":{n}" in live)
    _floor_monkeypatch.setattr(platform_compat, "_wayland_display_is_live", lambda n: n in live)
    return live, session


def test_stale_names_are_no_display() -> None:
    env = {"DISPLAY": ":9", "WAYLAND_DISPLAY": "wayland-9"}
    assert discover._has_display("linux", env) is False


def test_a_live_wayland_name_counts(_probes) -> None:
    _probes[0].add("wayland-9")
    assert discover._has_display("linux", {"WAYLAND_DISPLAY": "wayland-9"}) is True


def test_a_live_x_name_counts_beside_a_stale_wayland_name(_probes) -> None:
    _probes[0].add(":1")
    env = {"DISPLAY": ":1.0", "WAYLAND_DISPLAY": "wayland-9"}
    assert discover._has_display("linux", env) is True


def test_a_remote_x_name_is_trusted() -> None:
    assert discover._has_display("linux", {"DISPLAY": "host:0"}) is True


def test_no_names_is_no_display() -> None:
    assert discover._has_display("linux", {}) is False


def test_a_missing_absolute_wayland_path_is_no_display(tmp_path) -> None:
    assert discover._has_display("linux", {"WAYLAND_DISPLAY": str(tmp_path / "gone")}) is False


def test_a_stale_name_lets_the_login_session_answer(_probes) -> None:
    _probes[1].update({"DISPLAY": ":1"})
    assert discover._has_display("linux", {"DISPLAY": ":0"}) is True


def test_a_launch_drops_the_stale_name_for_the_session_one(_probes) -> None:
    _probes[1].update({"DISPLAY": ":1"})
    got = desktop_session.with_session({"DISPLAY": ":0", "HOME": "/h"})
    assert got["DISPLAY"] == ":1"


def test_a_directory_at_the_wayland_path_is_no_display(tmp_path) -> None:
    assert discover._has_display("linux", {"WAYLAND_DISPLAY": str(tmp_path)}) is False


def test_a_stale_x_name_takes_its_cookie_with_it(_probes) -> None:
    _probes[1].update({"DISPLAY": ":1", "XAUTHORITY": "/new"})
    got = desktop_session.with_session({"DISPLAY": ":0", "XAUTHORITY": "/old"})
    assert (got["DISPLAY"], got["XAUTHORITY"]) == (":1", "/new")
