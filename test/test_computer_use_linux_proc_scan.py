"""The /proc scan for an Xwayland process: names first, a deadline, and no verdict
from a scan that did not finish.

A process's command line is read only when its kernel name is ``Xwayland`` or
cannot be read, because reading another process's command line waits on that
process's memory lock. A scan that reaches its deadline or its entry cap proves
nothing, so ``connect`` refuses the display instead of treating it as plain X11.
The /proc trees are written under ``tmp_path`` and every clock is a counter.
"""

from __future__ import annotations

import ntpath
import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.computer_use import desktop_session
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import x11_discovery as xd


def _proc(tmp_path: Path, *entries: tuple[str, bytes | None, bytes]) -> str:
    """A /proc tree of ``(pid, comm, cmdline)`` entries. A None comm writes no file."""
    root = tmp_path / "proc"
    root.mkdir(exist_ok=True)
    for name, comm, cmdline in entries:
        d = root / name
        d.mkdir()
        if comm is not None:
            (d / "comm").write_bytes(comm + b"\n")
        (d / "cmdline").write_bytes(cmdline)
    return str(root)


class _Ticks:
    """A clock that moves one second each time it is read."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 1.0
        return self.now


@pytest.fixture
def read_cmdlines(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The /proc/<pid> directories whose command line the scan read."""
    seen: list[str] = []
    real = ls._cmdline

    def spy(proc_dir: str) -> list[bytes]:
        seen.append(Path(proc_dir).name)
        return real(proc_dir)

    monkeypatch.setattr(ls, "_cmdline", spy)
    return seen


def test_a_process_named_otherwise_is_never_asked_its_command_line(
    tmp_path: Path, read_cmdlines: list[str]
) -> None:
    root = _proc(
        tmp_path,
        ("1", b"systemd", b"/sbin/init\0"),
        ("700", b"bash", b"bash\0"),
        ("812", b"Xwayland", b"/usr/bin/Xwayland\0:0\0-rootless\0"),
    )
    assert ls.xwayland_names_display(0, proc_root=root, uid=None)
    assert read_cmdlines == ["812"]


def test_a_process_whose_name_cannot_be_read_is_still_checked(
    tmp_path: Path, read_cmdlines: list[str]
) -> None:
    root = _proc(tmp_path, ("812", None, b"/usr/bin/Xwayland\0:0\0"))
    assert ls.xwayland_names_display(0, proc_root=root, uid=None)
    assert read_cmdlines == ["812"]


def test_an_xwayland_on_another_display_is_not_this_one(tmp_path: Path) -> None:
    root = _proc(tmp_path, ("812", b"Xwayland", b"/usr/bin/Xwayland\0:1\0"))
    assert not ls.xwayland_names_display(0, proc_root=root, uid=None)


class _WindowsPathsOs:
    """This host's ``os`` as a module reads it on Windows, where ``os.path`` is ``ntpath``."""

    path = ntpath

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)


def test_a_program_whose_file_name_holds_a_backslash_is_not_xwayland_on_any_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Linux keeps a backslash inside a file name: /opt/kc\Xwayland runs the program
    # "kc\Xwayland", and a host whose own path rules split there reads it the same.
    root = _proc(
        tmp_path,
        ("812", None, b"/opt/kc\\Xwayland\0:0\0"),
        ("813", None, b"/usr/bin/Xwayland\0:1\0"),
    )
    monkeypatch.setattr(ls, "os", _WindowsPathsOs())
    # The command line is read from this host's tree; only the name is cut Linux's way.
    monkeypatch.setattr(
        ls, "_cmdline", lambda proc_dir: (Path(proc_dir) / "cmdline").read_bytes().split(b"\0")
    )
    assert not ls.xwayland_names_display(0, proc_root=root, uid=None)
    assert ls.xwayland_names_display(1, proc_root=root, uid=None)


def test_a_scan_that_reaches_its_deadline_has_no_verdict(tmp_path: Path) -> None:
    root = _proc(
        tmp_path,
        ("1", b"systemd", b"/sbin/init\0"),
        ("2", b"kthreadd", b""),
        ("3", b"bash", b"bash\0"),
    )
    with pytest.raises(ls.ProcScanIncomplete):
        ls.xwayland_names_display(
            0,
            proc_root=root,
            uid=None,
            deadline=2.5,  # flake-ok: a deadline on the counting clock, never a real wait
            clock=_Ticks(),
        )


def test_a_deadline_already_passed_reads_nothing(tmp_path: Path, read_cmdlines: list[str]) -> None:
    root = _proc(tmp_path, ("812", None, b"/usr/bin/Xwayland\0:0\0"))
    with pytest.raises(ls.ProcScanIncomplete):
        ls.xwayland_names_display(0, proc_root=root, uid=None, deadline=0.0, clock=lambda: 0.0)
    assert read_cmdlines == []


def test_connect_refuses_a_display_whose_scan_did_not_finish(tmp_path: Path) -> None:
    root = _proc(tmp_path, ("1", b"systemd", b"/sbin/init\0"), ("2", b"bash", b"bash\0"))
    opened: list[Any] = []

    def opener(env: Any, **_kw: Any) -> Any:
        opened.append(env)
        raise AssertionError("the display must not be opened")

    with pytest.raises(ls.SessionRefused) as caught:
        ls.connect(
            {"DISPLAY": ":97"},
            deadline=1.5,  # flake-ok: a deadline on the counting clock, never a real wait
            clock=_Ticks(),
            proc_root=root,
            uid=None,
            open_display=opener,
        )
    refused = caught.value
    assert refused.code == ls.CODE_UNSUPPORTED_SESSION
    assert refused.verdict.kind == desktop_session.KIND_X11
    assert refused.verdict.reason == ls.R_PROC_SCAN.format(display=":97")
    assert opened == []


@pytest.mark.parametrize(
    ("cap", "deadline"),
    [
        # The counting clock moves a second per read: the cap row never reaches
        # its deadline, and the deadline row passes it at the second entry.
        pytest.param(1, 1e9, id="cap"),
        pytest.param(ls.MAX_PROC_SCAN, 1.5, id="deadline"),
    ],
)
def test_a_scan_that_did_not_finish_gives_no_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: int, deadline: float
) -> None:
    # Neither "plain X11" nor "Xwayland": the classifier claims no route and
    # nothing at all, and never opens the display it could not check.
    root = _proc(tmp_path, ("1", b"systemd", b"/sbin/init\0"), ("2", b"bash", b"bash\0"))
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", cap)

    def opener(env: Any, **_kw: Any) -> Any:
        pytest.fail("the display must not be opened")

    def bus(env: Any, **_kw: Any) -> Any:
        pytest.fail("the bus must not be asked")

    inject: dict[str, Any] = dict(proc_root=root, uid=None, open_display=opener, bus_state=bus)
    verdict = ls.classify({"DISPLAY": ":97"}, deadline=deadline, clock=_Ticks(), **inject)
    assert (verdict.route, verdict.supported, verdict.code, verdict.reason) == (
        ls.ROUTE_NONE,
        False,
        ls.CODE_UNSUPPORTED_SESSION,
        ls.R_PROC_SCAN.format(display=":97"),
    )
    assert ls.capabilities(verdict) == dict(desktop_session.NO_CAPS)


#: The uid the desktop's processes belong to below, and another user's.
_ME, _OTHER = 4001, 4002


@pytest.fixture
def owners(monkeypatch: pytest.MonkeyPatch) -> dict[str, int | None]:
    """The owner of each entry by pid; one not listed is another user's."""
    by_pid: dict[str, int | None] = {}
    monkeypatch.setattr(ls, "_process_uid", lambda entry: by_pid.get(entry.name, _OTHER))
    return by_pid


def _crowded(tmp_path: Path, server: bytes) -> str:
    """This user's X *server* on ``:1`` beside three processes of another user."""
    others = [(str(pid), b"sleep", b"sleep\0") for pid in (11, 12, 13)]
    return _proc(tmp_path, *others, ("900", server, b"/usr/bin/" + server + b"\0:1\0"))


def test_other_users_processes_do_not_use_up_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owners: dict[str, int | None]
) -> None:
    owners["900"] = _ME
    root = _crowded(tmp_path, b"Xwayland")
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 1)
    assert ls.xwayland_names_display(1, proc_root=root, uid=_ME)
    assert not ls.xwayland_names_display(2, proc_root=root, uid=_ME)
    # An entry that ended before its owner was read is nobody's, so it does not count.
    owners["13"] = None
    assert not ls.xwayland_names_display(2, proc_root=root, uid=_ME)
    # One more process of this user is past the cap.
    owners["13"] = _ME
    with pytest.raises(ls.ProcScanIncomplete):
        ls.xwayland_names_display(2, proc_root=root, uid=_ME)


def test_a_plain_x11_display_opens_on_a_host_full_of_other_users_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owners: dict[str, int | None]
) -> None:
    owners["900"] = _ME
    root = _crowded(tmp_path, b"Xvnc")
    monkeypatch.setattr(ls, "MAX_PROC_SCAN", 1)
    found = xd.user_x_servers(
        proc_root=root,
        uid=_ME,
        deadline=1e9,  # flake-ok: a deadline on the counting clock, never a real wait
        clock=_Ticks(),
    )
    assert found == {1: ""}

    class Opened(Exception):
        pass

    def opener(env: Any, **_kw: Any) -> Any:
        raise Opened

    with pytest.raises(Opened):
        ls.connect(
            {"DISPLAY": ":1"},
            deadline=1e9,  # flake-ok: a deadline on the counting clock, never a real wait
            clock=_Ticks(),
            proc_root=root,
            uid=_ME,
            open_display=opener,
        )


def test_the_deadline_covers_other_users_processes(
    tmp_path: Path, owners: dict[str, int | None]
) -> None:
    owners["900"] = _ME
    root = _crowded(tmp_path, b"Xwayland")
    with pytest.raises(ls.ProcScanIncomplete):
        ls.xwayland_names_display(
            2,
            proc_root=root,
            uid=_ME,
            deadline=2.5,  # flake-ok: a deadline on the counting clock, never a real wait
            clock=_Ticks(),
        )
