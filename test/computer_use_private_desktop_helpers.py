"""The fake world the private desktop owner's tests share.

``test_computer_use_private_desktop.py`` and its ``_folders`` sibling import these by name.
The owner runs its real thread, its real generation folders under ``tmp_path`` and its real
peer guard registration; what it reaches outside itself goes through
:class:`private_desktop.Ports`, which :class:`_World` replaces. A fake supervisor is a pid,
a real control pipe (the test keeps the read end, so end of file there is the owner closing
the write end) and a fake pidfd: the read end of a pipe the test writes to when that process
"ends". Programs answer on the descriptors their argv names, as Xvfb's ``-displayfd`` and
dbus-daemon's ``--print-address`` do. The fixtures a test requests by parameter (``world``
and ``owner``) are declared ``name=`` on ``*_fixture`` functions, so no parameter shadows an
import. ``_start``, ``_stop``, ``_wait`` and ``_barrier`` wait on the owner's own condition,
bounded by ``default_timeout()``.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from defusedxml import ElementTree

from kiro_crew.computer_use import private_desktop as pd
from kiro_crew.computer_use import private_desktop_host as host
from kiro_crew.computer_use import private_desktop_spawn as spawn
from kiro_crew.computer_use import x11_wire
from kiro_crew.testing import synthetic_credentials
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout

_DISPLAY = 7
_PROGRAMS = host.Programs(
    xvfb="/usr/bin/Xvfb",
    dbus_daemon="/usr/bin/dbus-daemon",
    launcher="/usr/libexec/at-spi-bus-launcher",
    a11y_config="/usr/share/defaults/at-spi2/accessibility.conf",
)
_SECRET = synthetic_credentials.aws_secret()
_BASE = {
    "PATH": "/home/someone/bin:/usr/bin",
    "HOME": "/home/someone",
    "LANG": "C.UTF-8",
    "DISPLAY": ":0",
    "XAUTHORITY": "/home/someone/.Xauthority",
    "AWS_SECRET_ACCESS_KEY": _SECRET,
}
_APP = "/usr/bin/gedit\0gedit"
_HELPERS = ["xvfb", "dbus", "a11y"]


class _Proc:
    def __init__(self, pid: int, *, stuck: bool) -> None:
        self.pid = pid
        self.code: "int | None" = None
        self.stuck = stuck

    def poll(self) -> "int | None":
        return self.code

    def wait(self, timeout: "float | None" = None) -> int:
        if self.stuck:
            raise subprocess.TimeoutExpired("supervisor", timeout or 0)
        if self.code is None:
            self.code = 0
        return self.code


class _World:
    """Everything the owner reaches outside itself, as fakes the tests steer."""

    def __init__(self, tmp_path: Path) -> None:
        self.leaf = tmp_path / "computer-use-desktop"
        self.proc_root = tmp_path / "proc"
        self.proc_root.mkdir()
        self.next_pid = UNALLOCATABLE_PID
        self.spawned: list[SimpleNamespace] = []
        self.ends: dict[int, int] = {}
        self.fds: list[int] = []
        self.wanted = True
        self.computer_use_on = True
        self.available = host.Availability(True, programs=_PROGRAMS)
        self.live_error = False
        self.stuck = False
        self.alive_sessions: set[int] = set()
        self.unknown: set[int] = set()
        self.strays: set[int] = set()
        self.on_check: "Callable[[], None] | None" = None
        self.audits: list[tuple[str, str, str]] = []
        self.resets = 0
        self.now = 0.0
        self.a11y_in_use = _PROGRAMS.a11y_config

    def _pipe(self) -> tuple[int, int]:
        pair = os.pipe()
        self.fds.extend(pair)
        return pair

    def spawn(self, argv, *, env, pass_fds, exec_path, cwd):
        self.next_pid += 10
        pid = self.next_pid
        proc = _Proc(pid, stuck=self.stuck)
        (self.proc_root / str(pid + 1)).mkdir()
        tail = " ".join(["0"] * 30)
        stat = f"{pid + 1} (main) S {pid} {pid} {pid} {tail}\n"
        (self.proc_root / str(pid + 1) / "stat").write_text(stat)
        control_r, control_w = os.pipe()
        os.set_blocking(control_r, False)
        self.fds.append(control_r)
        argv = list(argv)
        if "-displayfd" in argv:
            os.write(int(argv[argv.index("-displayfd") + 1]), f"{_DISPLAY}\n".encode())
        for arg in argv:
            if arg.startswith("--print-address="):
                conf = next(a for a in argv if a.startswith("--config-file="))
                text = Path(conf.split("=", 1)[1]).read_text()
                (listen,) = [e.text for e in ElementTree.fromstring(text).iter("listen")]
                os.write(int(arg.split("=", 1)[1]), f"{listen},guid=00\n".encode())
        self.spawned.append(
            SimpleNamespace(
                argv=argv,
                env=dict(env),
                pass_fds=pass_fds,
                exec_path=exec_path,
                cwd=cwd,
                proc=proc,
                control=control_r,
            )
        )
        return proc, control_w

    def pidfd_open(self, pid: int) -> int:
        read_end, write_end = self._pipe()
        self.ends[pid] = write_end
        return read_end

    def end(self, pid: int, code: int = 0) -> None:
        """The process *pid* ends: its fake pidfd turns readable."""
        for item in self.spawned:
            if item.proc.pid == pid:
                item.proc.code = code
        os.write(self.ends[pid], b"x")

    def census(self, leader: int, *, proc_root=None) -> "spawn.Census | None":
        if leader in self.unknown:
            return None
        members = (leader,) if leader in self.alive_sessions else ()
        strays = (leader,) if leader in self.strays else ()
        return spawn.Census(members=members, strays=strays)

    def check_display(self, _gen, display: int, _deadline: float) -> None:
        assert display == _DISPLAY
        if self.on_check is not None:
            self.on_check()

    def a11y_ready(self, gen: spawn.Generation, _bus: str, _deadline: float) -> str:
        return f"unix:path={gen.run}/at-spi/bus_{_DISPLAY}"

    def live_pids(self) -> list[int]:
        if self.live_error:
            raise OSError("the ledger cannot be read")
        return []

    def ports(self) -> pd.Ports:
        return pd.Ports(
            spawn_tree=self.spawn,
            pidfd_open=self.pidfd_open,
            availability=lambda **_kw: self.available,
            wanted=lambda: self.wanted,
            computer_use_on=lambda: self.computer_use_on,
            live_pids=self.live_pids,
            check_display=self.check_display,
            a11y_ready=self.a11y_ready,
            start_registry=lambda _bus, _deadline: None,
            a11y_config_in_use=lambda _leader, *, proc_root: self.a11y_in_use,
            census=self.census,
            child_of=lambda parent, *, proc_root: parent + 1,
            audit=lambda outcome, trigger, detail: self.audits.append((outcome, trigger, detail)),
            reset_index=self._reset,
            environ=lambda: _BASE,
            # No desktop session here, whatever session the suite itself runs in.
            no_desktop=lambda: True,
            clock=lambda: self.now,
            proc_root=self.proc_root,
            leaf=lambda: self.leaf,
        )

    def _reset(self) -> None:
        self.resets += 1

    def names(self) -> list[str]:
        out = []
        for item in self.spawned:
            if item.exec_path is not None:
                out.append("app")
            elif item.argv[0] == _PROGRAMS.xvfb:
                out.append("xvfb")
            elif item.argv[0] == _PROGRAMS.dbus_daemon:
                out.append("dbus")
            else:
                out.append("a11y")
        return out

    def every_control_closed(self) -> bool:
        return all(_closed(item.control) for item in self.spawned)

    def close(self) -> None:
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass


def _closed(read_end: int) -> bool:
    """Whether the write end of the control pipe *read_end* belongs to was closed."""
    try:
        return os.read(read_end, 1) == b""
    except BlockingIOError:
        return False


def _memfd(_cookie: bytes) -> int:
    read_end, write_end = os.pipe()
    os.close(write_end)
    return read_end


@pytest.fixture(name="world")
def world_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_World]:
    monkeypatch.setattr(spawn, "secure_chain", lambda _path: True)
    monkeypatch.setattr(spawn, "sealed_cookie_fd", _memfd)
    monkeypatch.setattr(x11_wire, "connect_socket", lambda *_a, **_k: SimpleNamespace(close=_no))
    found = _World(tmp_path)
    yield found
    found.close()


def _no() -> None:
    return None


@pytest.fixture(name="owner")
def owner_fixture(world: _World) -> Iterator[pd.Owner]:
    made = pd.Owner(world.ports())
    made.arm()
    yield made
    made.shutdown()


def _stop(world: _World, owner: pd.Owner) -> None:
    """Stop the desktop as a save that turns the key off does, and wait out its teardown."""
    world.wanted = False
    owner.request_reconcile(pd.TRIGGER_SAVE)
    _barrier(owner)
    world.wanted = True


def _wait(owner: pd.Owner, ready: Callable[[pd.Snapshot], bool]) -> pd.Snapshot:
    with owner._changed:
        assert owner._changed.wait_for(lambda: ready(owner._snapshot), timeout=default_timeout())
        return owner._snapshot


def _start(owner: pd.Owner, trigger: str = pd.TRIGGER_DISPATCH) -> pd.Snapshot:
    return owner.ensure(owner._ports.clock() + default_timeout(), trigger)


def _barrier(owner: pd.Owner) -> None:
    """Returns once the owner thread handled every event posted before it."""
    with pytest.raises(pd.Refused):
        owner.spawn_app(_APP, {})


def _running(owner: pd.Owner) -> spawn.Generation:
    running = owner._running
    assert running is not None
    return running.gen


def _app_env(owner: pd.Owner) -> dict[str, str]:
    return owner.session_env(_BASE)
