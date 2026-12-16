"""A Linux launch finds the window of a program its entry calls by a link.

An entry can name its program by an alternatives link (``gvim`` is
``/usr/bin/vim.gtk3``), and the process then reports the file it runs, not the
link. Each test drives the real :class:`LinuxBackend` through the fakes of
``test_computer_use_linux_driver.py`` (its :class:`Desk`).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from test_computer_use_linux_driver import SYSTEM_PROGRAMS, Desk, make_desk

from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use.types import ERR_LAUNCH_ALREADY_RUNNING

VIM = 0x00C00002
VIM_PID = 3404
VIM_EXE = "/usr/bin/vim.gtk3"
GVIM_TARGET = f"{VIM_EXE}\0gvim\0-f"


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


def gvim_desk(tmp_path: Path, request: pytest.FixtureRequest) -> Desk:
    desk = make_desk(tmp_path, request, calc=False, procs=((VIM_PID, "vim.gtk3", VIM_EXE),))
    trusted = SYSTEM_PROGRAMS | {VIM_EXE}
    desk.backend._exe_trusted = lambda link: os.readlink(link) in trusted
    return desk


def add_gvim(desk: Desk) -> None:
    desk.display.add_window(
        VIM,
        net_wm_name="[No Name] - GVIM",
        wm_class=("gvim", "Gvim"),
        x=0,
        y=0,
        width=300,
        height=200,
    )
    desk.display.set_client_pids(VIM, VIM_PID)


def test_launch_finds_the_window_of_a_program_its_entry_calls_by_a_link(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = gvim_desk(tmp_path, request)
    spawned: list[str] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        spawned.append(target)
        add_gvim(desk)

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (GVIM_TARGET, "GVim"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app("gvim")
    assert result.ok, result.text
    assert result.app is not None
    assert (result.app.pid, result.app.window_id) == (VIM_PID, VIM)
    assert spawned == [GVIM_TARGET]


def test_launch_refuses_a_second_copy_of_a_program_its_entry_calls_by_a_link(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = gvim_desk(tmp_path, request)
    add_gvim(desk)
    spawned: list[str] = []
    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (GVIM_TARGET, "GVim"))
    monkeypatch.setattr(launch_linux, "spawn_detached", lambda t, e: spawned.append(t))
    result = desk.backend.launch_app("gvim")
    assert (result.ok, result.text) == (
        False,
        f"{ERR_LAUNCH_ALREADY_RUNNING.format(app='GVim', title='[No Name] - GVIM')} "
        "Call computer_get_state to read it",
    )
    assert spawned == []


@pytest.mark.parametrize(
    ("target", "name"),
    [
        (GVIM_TARGET, "vim.gtk3"),
        ("/usr/bin/gnome-calculator\0gnome-calculator", "gnome-calculator"),
        ("/usr/bin/env\0env\0GDK_BACKEND=x11\0gvim", ""),
        ("/usr/bin/snap\0snap\0run\0firefox", ""),
        ("/usr/bin/flatpak\0flatpak\0run\0org.gnome.Calculator", ""),
        ("/usr/bin/vim.gtk3", ""),
        ("", ""),
    ],
)
def test_only_a_direct_launch_adds_the_executed_file_name(target: str, name: str) -> None:
    assert launch_linux.executed_name(target) == name
