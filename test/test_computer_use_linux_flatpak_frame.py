"""A Flatpak app's window on the native Linux driver.

A Flatpak app reaches the accessibility bus through ``xdg-dbus-proxy``, so the
bus reports the proxy's pid and the app's tree is never paired with its window.
The snapshot then says why, instead of claiming the app publishes no tree. The
Flatpak id is read through the driver's own ``proc_root``, never the host's
``/proc``, so these tests see only the tree they build.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from computer_use_atspi_fake import FakeAtspiBus
from test_computer_use_linux_driver import CALC_PID, NO_IMAGE, Desk

from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use.atspi_tree import AtspiNoFrame
from kiro_crew.computer_use.driver_runtime import linux_apps

APP_ID = "org.gnome.Calculator"
LABEL = "gnome-calculator"


def _flatpak_info(proc_root: str, pid: int, app_id: str) -> None:
    root = Path(proc_root) / str(pid) / "root"
    root.mkdir(parents=True, exist_ok=True)
    (root / ".flatpak-info").write_text(f"[Application]\nname={app_id}\n", encoding="utf-8")


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    world = Desk(tmp_path)
    yield world
    world.close()


def test_the_flatpak_id_is_read_under_the_given_proc_root(tmp_path: Path) -> None:
    proc_root = str(tmp_path / "proc")
    _flatpak_info(proc_root, 4242, APP_ID)
    assert linux_apps.flatpak_app_id(4242, proc_root=proc_root) == APP_ID
    assert linux_apps.flatpak_app_id(4243, proc_root=proc_root) == ""


def test_a_flatpak_window_with_no_frame_says_the_proxy_hides_it(desk: Desk) -> None:
    _flatpak_info(desk.proc_root, CALC_PID, APP_ID)
    # The bus knows no application with the window's pid, as through the proxy.
    desk.bus = FakeAtspiBus([], clock=desk.clock)
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert not result.ok
    assert result.text == ld._ERR_FLATPAK_NO_FRAME.format(app=LABEL)


def test_a_window_outside_flatpak_with_no_frame_keeps_the_tree_refusal(desk: Desk) -> None:
    desk.bus = FakeAtspiBus([], clock=desk.clock)
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert not result.ok
    assert result.text == str(AtspiNoFrame(LABEL))
