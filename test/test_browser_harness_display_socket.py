"""A display name with no socket behind it is not a display (#60478)."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from kiro_crew.browser_harness import desktop_session, discover


@pytest.fixture(autouse=True)
def _no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop_session, "with_session", lambda env: dict(env))


def _bind(path: Path) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(path))
    return sock


def test_stale_names_are_no_display(tmp_path: Path) -> None:
    env = {
        "DISPLAY": ":9",
        "WAYLAND_DISPLAY": "wayland-9",
        "XDG_RUNTIME_DIR": str(tmp_path),
    }
    assert discover._has_display("linux", env) is False


def test_a_wayland_socket_counts(tmp_path: Path) -> None:
    sock = _bind(tmp_path / "wayland-9")
    try:
        env = {"WAYLAND_DISPLAY": "wayland-9", "XDG_RUNTIME_DIR": str(tmp_path)}
        assert discover._has_display("linux", env) is True
    finally:
        sock.close()


def test_a_plain_file_is_not_a_socket(tmp_path: Path) -> None:
    (tmp_path / "wayland-9").write_text("")
    env = {"WAYLAND_DISPLAY": "wayland-9", "XDG_RUNTIME_DIR": str(tmp_path)}
    assert discover._has_display("linux", env) is False


def test_a_remote_x_name_is_trusted() -> None:
    assert discover._has_display("linux", {"DISPLAY": "host:0"}) is True


def test_an_unset_display_is_none() -> None:
    assert discover._has_display("linux", {}) is False


def test_an_unlive_x_number_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discover.Path, "is_socket", lambda self: False)
    assert discover._has_display("linux", {"DISPLAY": ":9.0"}) is False
