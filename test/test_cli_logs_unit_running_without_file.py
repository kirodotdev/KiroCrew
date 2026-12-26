"""``kirocrew logs`` reads the journal of a unit of ours that still runs after its
unit file was removed and the manager reloaded (``LoadState=not-found``), as it
does while the file is in place: the system unit through the unprivileged
``journalctl`` read with the ``sudo journalctl`` fallback behind it, the per-user
unit through ``journalctl --user``.

``subprocess.run`` answers ``systemctl show`` the way systemd prints such a unit
and each ``journalctl`` probe with the given text; ``os.execvp`` is stubbed, so
nothing is spawned or exec'd.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import types

import pytest

from kiro_crew import cli_server
from kiro_crew.service import linux as svc_linux
from kiro_crew.service.common import SERVICE_NAME, Platform

_UNIT = f"{SERVICE_NAME}.service"
_RUNNING_WITHOUT_FILE = (
    f"Id={_UNIT}\nLoadState=not-found\nActiveState=active\nSubState=running\n"
    "FragmentPath=\nResult=success\n"
)
_NO_UNIT = (
    f"Id={_UNIT}\nLoadState=not-found\nActiveState=inactive\nSubState=dead\n"
    "FragmentPath=\nResult=success\n"
)
_STOPPED = (
    f"Id={_UNIT}\nLoadState=loaded\nActiveState=inactive\nSubState=dead\n"
    "FragmentPath=\nResult=success\n"
)
_ENTRY_LINE = "Dec 17 02:00:00 host systemd[1]: Started kirocrew.service - Kiro Crew gateway.\n"


class _Exec(Exception):
    """Raised by the ``os.execvp`` stub: the real call never returns."""

    def __init__(self, argv: list[str]) -> None:
        super().__init__(argv[0])
        self.argv = argv


def _execvp(_file, argv):
    raise _Exec(list(argv))


@pytest.fixture
def systemd_host(monkeypatch, tmp_path):
    """A systemd host with no system unit file and a ``gateway.log`` (the source
    the bug falls back to), read by a non-root caller so the user scope is
    reachable; no audit row is written and nothing is exec'd."""
    monkeypatch.setattr(cli_server, "current_platform", lambda: Platform.SYSTEMD)
    monkeypatch.setattr(svc_linux, "UNIT_PATH", tmp_path / "absent" / _UNIT)
    monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.delenv("SUDO_USER", raising=False)
    (tmp_path / "gateway.log").write_text("file line\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(cli_server, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        cli_server, "sel", lambda: types.SimpleNamespace(log_api_access=lambda **_kw: None)
    )
    monkeypatch.setattr(os, "execvp", _execvp)
    return tmp_path


def _manager(monkeypatch, *, system, user, journal=_ENTRY_LINE):
    """Answer ``systemctl show`` per scope and every ``journalctl`` probe with
    *journal*; record each argv on ``run.calls``."""

    def run(argv, *_a, **_k):
        argv = list(argv)
        run.calls.append(argv)
        if argv[0] == "journalctl":
            return subprocess.CompletedProcess(argv, 0, journal, "")
        return subprocess.CompletedProcess(argv, 0, user if "--user" in argv else system, "")

    run.calls = []
    monkeypatch.setattr(subprocess, "run", run)
    return run


def _logs():
    with pytest.raises(_Exec) as exc:
        cli_server._logs_cmd(argparse.Namespace(follow=False, lines=20))
    return exc.value.argv


def test_a_system_unit_running_without_its_file_execs_its_journal(systemd_host, monkeypatch):
    run = _manager(monkeypatch, system=_RUNNING_WITHOUT_FILE, user=_NO_UNIT)

    assert _logs() == ["journalctl", "--no-pager", "-u", _UNIT, "-n", "20"]
    assert all("sudo" not in c for c in run.calls), run.calls


def test_a_system_unit_running_without_its_file_keeps_the_sudo_fallback(systemd_host, monkeypatch):
    """An unprivileged probe that prints nothing takes the same TTY-guarded
    ``sudo journalctl`` rung an installed unit takes."""
    _manager(monkeypatch, system=_RUNNING_WITHOUT_FILE, user=_NO_UNIT, journal="")
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(isatty=lambda: True))

    assert _logs() == ["sudo", "journalctl", "--no-pager", "-u", _UNIT, "-n", "20"]


@pytest.mark.parametrize("system_file_left", [False, True], ids=["alone", "beside-system-file"])
def test_a_user_unit_running_without_its_file_execs_the_user_journal(
    systemd_host, monkeypatch, system_file_left
):
    """Also when a stopped system unit's file is still on the host: the journal
    shown is the running user unit's, not the stopped unit's."""
    if system_file_left:
        svc_linux.UNIT_PATH.parent.mkdir()
        svc_linux.UNIT_PATH.write_text("[Unit]\n", encoding="utf-8", newline="\n")
    run = _manager(
        monkeypatch,
        system=_STOPPED if system_file_left else _NO_UNIT,
        user=_RUNNING_WITHOUT_FILE,
    )

    assert _logs() == ["journalctl", "--user", "--no-pager", "-u", _UNIT, "-n", "20"]
    assert all("sudo" not in c for c in run.calls), run.calls
