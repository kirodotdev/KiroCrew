"""A display the agent's sandbox started, against the real kernel.

The test process plays the gateway. A listener started inside the product's own
sandbox (``sandbox.namespace_argv``) runs as this uid in a user namespace the launcher
nests below this one, and must be refused: by its socket's credentials
(``desktop_peer``), as the X display the user manager names, and as one the ``/proc``
scan finds (``x11_discovery``). The same listener in this process is used. Children
that make user namespaces of their own show the rest against the kernel's own rules: a
namespace two levels down is still below ours, and from inside a namespace of its own a
process cannot open ours or a sibling's. The kernel opens another process's user
namespace only for a caller allowed to ptrace it, so such a listener is placed by its uid
map instead, as the uid-map paragraph below says.

A listener's pid number outlives it, so a gateway run as pid 1 of a pid namespace of
its own hands an ended listener's number to a process in its own namespace and shows
the listener is still refused, through the kernel's ``SO_PEERPIDFD`` and through the
read a kernel without it makes; a launcher that hands its listening socket to a child
in its namespace is still used.

A listener the kernel will not open is placed by its uid map. One of this namespace
that is not dumpable reads as ours and is used, through the socket where the kernel
has ``SO_PEERPIDFD`` (Linux 6.5), and on any kernel when it handed the socket to a
dumpable child here, as Mutter and KWin hand the Xwayland sockets to the X server
with ``-listenfd``. From inside a namespace of its own with one uid, as a rootless
container's backend, ours reads as the initial namespace and is used, and so does a
sibling's, which maps that uid as the asker does. One below ours that is not
dumpable is still opened, and refused, when its memory belongs to the namespace it
runs in, as a sandboxed process's does; one whose memory stayed in ours is refused
by its map. A backend in a one-uid namespace reads such a listener below it as its
own map, the shape the map cannot tell apart that no privilege made, and uses it.

Each sandboxed child reports its user namespace, and each listener that is not
dumpable says so, so a run that never left this one fails instead of passing.
Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI
job provides and the shard runners do not, so there these tests skip with that
reason.
"""

from __future__ import annotations

import errno
import json
import os
import select
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import kiro_crew
from kiro_crew import platform_compat, platform_compat_identity, sandbox
from kiro_crew.computer_use import desktop_peer
from kiro_crew.computer_use import x11_discovery as xd
from kiro_crew.platform_compat import UserNamespaceRelation
from kiro_crew.sandbox import userns_available
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="user namespaces are Linux-only"),
    pytest.mark.skipif(
        not userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
    pytest.mark.xdist_group("desktop_peer_real_userns"),
]

#: Listens on the abstract socket ``argv[1]`` after nesting ``argv[2]`` user namespaces
#: of its own below the one it starts in, each mapping this uid and gid to themselves
#: as the sandbox does: a level needs both mapped before the next can be made below it.
#: With ``argv[3]`` ``undumpable`` it stops being dumpable before it listens, and with
#: ``hand`` as well it then starts a dumpable child here that keeps the listening
#: socket, as a compositor hands its X server the sockets with ``-listenfd``. Its
#: memory stays in the namespace it started in: it nests with no exec.
_LISTENER = r"""
import ctypes, os, socket, subprocess, sys

uid, gid = os.geteuid(), os.getegid()
libc = ctypes.CDLL(None, use_errno=True)
for _ in range(int(sys.argv[2])):
    if libc.unshare(0x10000000) != 0:  # CLONE_NEWUSER
        raise OSError(ctypes.get_errno(), "unshare")
    for name, text in (("uid_map", f"{uid} {uid} 1"), ("setgroups", "deny"),
                       ("gid_map", f"{gid} {gid} 1")):
        with open(f"/proc/self/{name}", "w") as fh:
            fh.write(text)
options = sys.argv[3:]
if "undumpable" in options and libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
    raise OSError(ctypes.get_errno(), "prctl")
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind("\0" + sys.argv[1])
server.listen(4)
held = None
if "hand" in options:
    held = subprocess.Popen(
        [sys.executable, "-I", "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE, pass_fds=(server.fileno(),),
    )
dumpable = libc.prctl(3, 0, 0, 0, 0)  # PR_GET_DUMPABLE
print("READY " + os.readlink("/proc/self/ns/user") + " " + str(os.getpid()) + " "
      + str(dumpable), flush=True)
sys.stdin.read()
if held is not None:
    held.stdin.close()
    held.wait()
"""

#: Makes a user namespace of its own mapping one uid, as a rootless container's backend
#: runs in one. The scripts below start with it.
_ONE_UID = r"""
import ctypes, errno, json, os, socket, sys

libc = ctypes.CDLL(None, use_errno=True)


def nest():
    uid, gid = os.geteuid(), os.getegid()
    if libc.unshare(0x10000000) != 0:  # CLONE_NEWUSER
        raise OSError(ctypes.get_errno(), "unshare")
    for name, text in (("uid_map", f"{uid} {uid} 1"), ("setgroups", "deny"),
                       ("gid_map", f"{gid} {gid} 1")):
        with open(f"/proc/self/{name}", "w") as fh:
            fh.write(text)


def opened(pid):
    from kiro_crew import platform_compat_identity
    try:
        os.close(platform_compat_identity._open_user_namespace(pid))
        return "opened"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))


def judged(pid, name):
    from kiro_crew import platform_compat
    from kiro_crew.computer_use import desktop_peer
    relation = platform_compat.user_namespace_relation(pid)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect("\0" + name)
        fd = platform_compat.unix_socket_peer_pidfd(client)
        if fd is not None and fd >= 0:
            os.close(fd)
        return {
            "open": opened(pid),
            "relation": None if relation is None else relation.name,
            "refusal": desktop_peer.socket_refusal(client, uid=None),
            "peer_pidfd": fd is not None and fd >= 0,
        }
"""

#: From a user namespace of its own, reports whether pid ``argv[2]``'s namespace opens, its
#: relation, and the refusal of the listener on abstract socket ``argv[3]``, with the
#: package at ``argv[1]``.
_ASKER = _ONE_UID + r"""
nest()
sys.path.insert(0, sys.argv[1])
report = judged(int(sys.argv[2]), sys.argv[3])
report["ns"] = os.readlink("/proc/self/ns/user")
print(json.dumps(report), flush=True)
"""

#: A backend in a user namespace of its own with one uid, judging a listener it forks
#: one namespace further down that maps the uid the same way, once dumpable and once
#: not. The listener nests with no exec, so its memory stays in the namespace the
#: backend started in, above both. ``argv``: the package root and a short directory.
_ONE_UID_BACKEND = _ONE_UID + r"""
nest()
sys.path.insert(0, sys.argv[1])
report = {"ns": os.readlink("/proc/self/ns/user")}
for dumpable in (1, 0):
    name = f"{sys.argv[2]}/below{dumpable}"
    ready_r, ready_w = os.pipe()
    done_r, done_w = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(ready_r)
        os.close(done_w)
        nest()
        if not dumpable and libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
            os._exit(3)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind("\0" + name)
        server.listen(4)
        state = libc.prctl(3, 0, 0, 0, 0)  # PR_GET_DUMPABLE
        os.write(ready_w, (os.readlink("/proc/self/ns/user") + " " + str(state)).encode())
        os.close(ready_w)
        os.read(done_r, 1)
        os._exit(0)
    os.close(ready_w)
    os.close(done_r)
    ns, state = os.read(ready_r, 256).decode().split()
    os.close(ready_r)
    try:
        report[f"dumpable{dumpable}"] = dict(judged(child, name), ns=ns, dumpable=int(state))
    finally:
        os.close(done_w)
        os.waitpid(child, 0)
print(json.dumps(report), flush=True)
"""

#: Listens on abstract ``argv[1]`` after nesting ``argv[2]`` user namespaces, then forks
#: a child that nests ``argv[3]`` more, keeps the listening socket and accepts until
#: its stdin closes. The listener closes its own copy, says so, and with ``argv[4]``
#: ``exit`` ends at once, as a launcher that hands its socket to the server it starts.
_HOLDER = r"""
import ctypes, os, select, socket, sys

libc = ctypes.CDLL(None, use_errno=True)


def nest(levels):
    uid, gid = os.geteuid(), os.getegid()
    for _ in range(levels):
        if libc.unshare(0x10000000) != 0:  # CLONE_NEWUSER
            raise OSError(ctypes.get_errno(), "unshare")
        for name, text in (("uid_map", f"{uid} {uid} 1"), ("setgroups", "deny"),
                           ("gid_map", f"{gid} {gid} 1")):
            with open(f"/proc/self/{name}", "w") as fh:
                fh.write(text)


nest(int(sys.argv[2]))
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind("\0" + sys.argv[1])
server.listen(8)
ready_r, ready_w = os.pipe()
child = os.fork()
if child == 0:
    os.close(ready_r)
    nest(int(sys.argv[3]))
    os.write(ready_w, os.readlink("/proc/self/ns/user").encode())
    os.close(ready_w)
    kept = []
    while True:
        ready, _, _ = select.select([server, sys.stdin], [], [], 60)
        if not ready or sys.stdin in ready:
            os._exit(0)
        kept.append(server.accept()[0])
os.close(ready_w)
child_ns = os.read(ready_r, 256).decode()
os.close(ready_r)
server.close()
print("HANDED", os.getpid(), child, os.readlink("/proc/self/ns/user"), child_ns, flush=True)
if sys.argv[4] == "exit":
    os._exit(0)
sys.stdin.read()
"""

#: The gateway, as pid 1 of a pid namespace of its own, so it may give an ended
#: listener's pid number to the next process it starts (``ns_last_pid``) as pid churn
#: does on a host. It makes a user, pid and mount namespace (this uid mapped to root
#: there), mounts that pid namespace's ``/proc``, starts each :data:`_HOLDER` case and
#: reports ``desktop_peer``'s answers, with the kernel's ``SO_PEERPIDFD`` and with
#: the read a kernel without it makes. ``argv``: the package root, a short directory,
#: and :data:`_HOLDER`.
_SCENE = r"""
import ctypes, json, os, select, socket, subprocess, sys

libc = ctypes.CDLL(None, use_errno=True)
uid, gid = os.geteuid(), os.getegid()
if libc.unshare(0x10000000 | 0x20000000 | 0x00020000) != 0:  # user, pid, mount
    raise OSError(ctypes.get_errno(), "unshare")
for name, text in (("uid_map", f"0 {uid} 1"), ("setgroups", "deny"), ("gid_map", f"0 {gid} 1")):
    with open(f"/proc/self/{name}", "w") as fh:
        fh.write(text)
first = os.fork()
if first:
    _pid, status = os.waitpid(first, 0)
    sys.exit(os.waitstatus_to_exitcode(status))
MS_NOSUID, MS_NODEV, MS_NOEXEC, MS_REC, MS_PRIVATE = 0x2, 0x4, 0x8, 0x4000, 0x40000
if libc.mount(None, b"/", None, MS_REC | MS_PRIVATE, None) != 0 or libc.mount(
    b"proc", b"/proc", b"proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, None
) != 0:
    print(json.dumps({"skip": os.strerror(ctypes.get_errno())}), flush=True)
    os._exit(0)
sys.path.insert(0, sys.argv[1])
from kiro_crew import platform_compat
from kiro_crew.computer_use import desktop_peer
from kiro_crew.computer_use import x11_discovery as xd

work, holder = sys.argv[2], sys.argv[3]
report = {"pid": os.getpid(), "ns": os.readlink("/proc/self/ns/user")}
started = []


def start(name, levels, child_levels, launcher):
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", holder, name, str(levels), str(child_levels), launcher],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    started.append(proc)
    ready, _, _ = select.select([proc.stdout], [], [], 60)
    line = proc.stdout.readline() if ready else ""
    _tag, pid, child, ns, child_ns = line.split()
    return proc, {"pid": int(pid), "child": int(child), "ns": ns, "child_ns": child_ns}


def judge(name):
    found = {}
    # Read where it exists, so the same scene runs against a tree without the read.
    kernel_pidfd = getattr(platform_compat, "unix_socket_peer_pidfd", None)
    for mode in ("kernel", "no-peer-pidfd"):
        if mode == "no-peer-pidfd" and kernel_pidfd is not None:
            platform_compat.unix_socket_peer_pidfd = lambda _sock: -1
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.connect("\0" + name)
                if mode == "kernel" and kernel_pidfd is not None:
                    fd = kernel_pidfd(client)
                    report.setdefault("peer_pidfd", "none" if fd == -1 else "pidfd")
                    if fd is not None and fd >= 0:
                        os.close(fd)
                found[mode] = desktop_peer.socket_refusal(client, uid=None)
        finally:
            if kernel_pidfd is not None:
                platform_compat.unix_socket_peer_pidfd = kernel_pidfd
    return found


# A listener below this namespace hands its socket to its child and ends.
stale = f"{work}/X7"
proc, report["stale"] = start(stale, 1, 0, "exit")
proc.wait(timeout=60)
report["gone"] = judge(stale)
with open("/proc/sys/kernel/ns_last_pid", "w") as fh:
    fh.write(str(report["stale"]["pid"] - 1))
reuser = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"],
                          stdin=subprocess.PIPE)
started.append(reuser)
report["reuser"] = {"pid": reuser.pid, "ns": os.readlink(f"/proc/{reuser.pid}/ns/user")}
report["reused"] = judge(stale)
open(os.path.join(work, "X7"), "wb").close()
report["x"] = desktop_peer.x_display_refusal(
    7, uid=None, deadline=60.0, clock=lambda: 0.0, socket_dir=work
)
report["discover"] = xd.discover(
    {}, deadline=60.0, clock=lambda: 0.0, proc_root=os.path.join(work, "proc"), home=work,
    socket_dir=work, dcv_dir=os.path.join(work, "dcv"),
    user_manager=lambda: {"DISPLAY": ":7"},
)
# A launcher in this namespace that stays, its socket handed to a child here, and
# the same with the child moved below this namespace first.
_proc, report["handed"] = start(f"{work}/h", 0, 0, "stay")
report["handed_answers"] = judge(f"{work}/h")
_proc, report["sandboxed_child"] = start(f"{work}/c", 0, 1, "stay")
report["sandboxed_child_answers"] = judge(f"{work}/c")
print(json.dumps(report), flush=True)
for proc in started:
    proc.stdin.close()
os._exit(0)
"""

OWN_NS = os.readlink("/proc/self/ns/user") if sys.platform == "linux" else ""
SOURCE_ROOT = str(Path(kiro_crew.__file__).resolve().parents[1])


def _frozen() -> float:
    return 0.0


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # The sandbox plans its masks from the data home; ``$HOME`` is pinned too, so no
    # step of a launch touches the developer's real one.
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@pytest.fixture
def short_dir(short_sock_dir: Path) -> str:
    """A directory whose socket names fit ``sun_path`` on any runner."""
    return str(short_sock_dir)


class Children:
    """Every child a test starts, each reaped when the test ends."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd
        self.started: list[subprocess.Popen[str]] = []

    def start(self, argv: list[str], *, stdin: bool = True) -> subprocess.Popen[str]:
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.Popen(
            argv,
            cwd=self.cwd,
            env=env,
            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.started.append(proc)
        return proc

    def listening(self, argv: list[str], *, here: bool = False, dumpable: bool = True) -> int:
        """Start *argv*, a listener, and return the pid that listens once it says it
        listens in a user namespace other than this one (in this one with *here*),
        dumpable or not as *dumpable* says."""
        proc = self.start(argv)
        assert proc.stdout is not None
        ready, _, _ = select.select([proc.stdout], [], [], default_timeout())
        line = proc.stdout.readline() if ready else ""
        if not line.startswith("READY "):
            proc.kill()
            _, err = proc.communicate(timeout=default_timeout())
            pytest.fail(f"the listener never listened: {line!r} {err!r}")
        _ready, ns, pid, state = line.split()
        if here:
            assert ns == OWN_NS, "the listener left this user namespace"
        else:
            assert ns != OWN_NS, "the listener never left this user namespace"
        assert (state != "0") is dumpable, f"the listener's dumpable state is {state}"
        return int(pid)

    def nested(self, name: str, levels: int, *options: str) -> int:
        """A listener on abstract *name* in user namespaces *levels* deep below this one
        (this one at 0), with :data:`_LISTENER`'s *options*."""
        return self.listening(
            [sys.executable, "-c", _LISTENER, name, str(levels), *options],
            here=levels == 0,
            dumpable="undumpable" not in options,
        )

    def sandboxed(self, name: str, *options: str) -> int:
        """A listener on abstract *name* inside the product's own sandbox.

        The pid is the listener's own, not the launcher's: the launcher stays in this
        namespace and forks the process that enters the sandbox, and that process's
        exec puts its memory in the sandbox's namespace.
        """
        argv = [sys.executable, "-c", _LISTENER, name, "0", *options]
        return self.listening(
            sandbox.namespace_argv(argv, "standard"), dumpable="undumpable" not in options
        )

    def scene(self, work: str) -> dict[str, object]:
        """What :data:`_SCENE` reports, run as pid 1 of a pid namespace of its own."""
        proc = self.start([sys.executable, "-c", _SCENE, SOURCE_ROOT, work, _HOLDER], stdin=False)
        try:
            out, err = proc.communicate(timeout=default_timeout())
        finally:
            self.reap(proc)
        assert proc.returncode == 0, err
        report: dict[str, object] = json.loads(out)
        if "skip" in report:
            pytest.skip(f"this host cannot mount a pid namespace's /proc: {report['skip']}")
        assert report["pid"] == 1 and report["ns"] != OWN_NS, "the scene never left"
        return report

    def ask(self, pid: int, name: str) -> dict[str, Any]:
        """What a process in a user namespace of its own reads of *pid* and *name*."""
        return self.report([sys.executable, "-c", _ASKER, SOURCE_ROOT, str(pid), name])

    def report(self, argv: list[str]) -> dict[str, Any]:
        """The one JSON line *argv*, a script that leaves this user namespace, prints."""
        proc = self.start(argv, stdin=False)
        try:
            out, err = proc.communicate(timeout=default_timeout())
        finally:
            self.reap(proc)
        assert proc.returncode == 0, err
        found: dict[str, Any] = json.loads(out)
        assert found["ns"] != OWN_NS, "the script never left this user namespace"
        return found

    @staticmethod
    def reap(proc: subprocess.Popen[str]) -> None:
        """End *proc*: its stdin closed, which ends each listener and the child it
        holds a socket for, and killed only if it does not end by itself in time."""
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
        try:
            proc.wait(timeout=default_timeout() / 2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=default_timeout() / 2)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()

    def reap_all(self) -> None:
        for proc in self.started:
            self.reap(proc)


@pytest.fixture
def children(tmp_path: Path) -> Iterator[Children]:
    found = Children(tmp_path)
    try:
        yield found
    finally:
        found.reap_all()


def _listen(name: str) -> socket.socket:
    """A listener of this process on abstract *name*."""
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind("\0" + name)
    server.listen(4)
    return server


def _refusal_of(name: str) -> str:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with client:
        client.connect("\0" + name)
        return desktop_peer.socket_refusal(client, uid=os.geteuid())


def _x_refusal(number: int, short_dir: str) -> str:
    return desktop_peer.x_display_refusal(
        number, uid=os.geteuid(), deadline=default_timeout(), clock=_frozen, socket_dir=short_dir
    )


def _discover(
    short_dir: str, tmp_path: Path, manager: Callable[[], dict[str, str]]
) -> dict[str, str]:
    return xd.discover(
        {},
        deadline=default_timeout(),
        clock=_frozen,
        proc_root=str(tmp_path / "proc"),
        uid=os.geteuid(),
        home=str(tmp_path),
        socket_dir=short_dir,
        dcv_dir=str(tmp_path / "dcv"),
        user_manager=manager,
    )


def _x_server(tmp_path: Path, pid: int, number: int, short_dir: str) -> None:
    """A ``/proc`` entry of this uid running ``Xvfb :number``, and its socket's path.

    The scan only names the display; the listener on its abstract name is the one
    judged, so the entry's pid is any number.
    """
    entry = tmp_path / "proc" / str(pid)
    entry.mkdir(parents=True)
    (entry / "comm").write_bytes(b"Xvfb\n")
    (entry / "cmdline").write_bytes(b"Xvfb\0:%d\0" % number)
    Path(short_dir, f"X{number}").write_bytes(b"")


# ---------------------------------------------------------------------------
# The sandbox's own namespace
# ---------------------------------------------------------------------------


def test_a_listener_inside_the_sandbox_is_refused_and_ours_is_used(
    home: Path, children: Children, short_dir: str
) -> None:
    listener = children.sandboxed(f"{short_dir}/X7")
    assert platform_compat.user_namespace_relation(listener) is UserNamespaceRelation.DESCENDANT
    assert _refusal_of(f"{short_dir}/X7") == desktop_peer.REFUSED_SANDBOXED
    assert _x_refusal(7, short_dir) == desktop_peer.REFUSED_SANDBOXED
    with _listen(f"{short_dir}/X8"):
        assert platform_compat.user_namespace_relation(os.getpid()) is UserNamespaceRelation.SAME
        assert _refusal_of(f"{short_dir}/X8") == ""
        assert _x_refusal(8, short_dir) == ""


def test_the_user_managers_display_is_not_used_when_the_sandbox_listens_on_it(
    home: Path, children: Children, short_dir: str, tmp_path: Path
) -> None:
    children.sandboxed(f"{short_dir}/X7")
    assert _discover(short_dir, tmp_path, lambda: {"DISPLAY": ":7"}) == {}
    with _listen(f"{short_dir}/X8"):
        assert _discover(short_dir, tmp_path, lambda: {"DISPLAY": ":8"}) == {"DISPLAY": ":8"}


def test_the_proc_scan_passes_over_the_display_the_sandbox_listens_on(
    home: Path, children: Children, short_dir: str, tmp_path: Path
) -> None:
    children.sandboxed(f"{short_dir}/X7")
    _x_server(tmp_path, 4100, 7, short_dir)
    assert _discover(short_dir, tmp_path, dict) == {}
    _x_server(tmp_path, 4200, 8, short_dir)
    with _listen(f"{short_dir}/X8"):
        assert _discover(short_dir, tmp_path, dict) == {"DISPLAY": ":8"}


# ---------------------------------------------------------------------------
# The walk, against the kernel's
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("levels", [1, 2])
def test_a_namespace_any_depth_below_ours_is_refused(
    children: Children, short_dir: str, levels: int
) -> None:
    listener = children.nested(f"{short_dir}/n{levels}", levels)
    assert platform_compat.user_namespace_relation(listener) is UserNamespaceRelation.DESCENDANT
    assert _refusal_of(f"{short_dir}/n{levels}") == desktop_peer.REFUSED_SANDBOXED


def _initial_namespace_only() -> None:
    """Skip unless this process runs in the initial user namespace, whose map the
    expectations below spell out."""
    with open("/proc/self/uid_map", "rb") as fh:
        own = fh.read().split()
    if own != [b"0", b"0", b"4294967295"]:
        pytest.skip(f"this process runs in a user namespace of its own (uid map {own})")


def _through_the_socket(peer_pidfd: bool) -> str:
    """What the socket check answers for a listener the kernel will not open, placed
    by its map: used through the kernel's pidfd, unknown by its number, where the
    proof reads descriptors the kernel shows only to a reader that may ptrace it."""
    return "" if peer_pidfd else desktop_peer.REFUSED_UNKNOWN


def test_from_a_namespace_of_its_own_ours_reads_as_the_initial_one_and_is_used(
    children: Children, short_dir: str
) -> None:
    # A rootless container's backend, and the host's server. Ours is the asker's
    # parent, so the kernel refuses the open, and its map is every uid.
    _initial_namespace_only()
    with _listen(f"{short_dir}/up"):
        report = children.ask(os.getpid(), f"{short_dir}/up")
    assert report["open"] in ("EACCES", "EPERM")
    assert report["relation"] == UserNamespaceRelation.OUTSIDE.name
    assert report["refusal"] == _through_the_socket(report["peer_pidfd"])


def test_from_a_namespace_of_its_own_a_siblings_reads_as_its_own_map_and_is_used(
    children: Children, short_dir: str
) -> None:
    # Another branch, which the rule uses: it maps the one uid as the asker does.
    sibling = children.nested(f"{short_dir}/side", 1)
    report = children.ask(sibling, f"{short_dir}/side")
    assert report["open"] in ("EACCES", "EPERM")
    assert report["relation"] == UserNamespaceRelation.SAME_MAP.name
    assert report["refusal"] == _through_the_socket(report["peer_pidfd"])


# ---------------------------------------------------------------------------
# A listener the kernel will not open
# ---------------------------------------------------------------------------


def _open_refused(pid: int) -> None:
    """Skip when this process may open *pid*'s namespace though it is not dumpable."""
    try:
        os.close(platform_compat_identity._open_user_namespace(pid))
    except OSError as exc:
        assert exc.errno in (errno.EACCES, errno.EPERM), exc
        return
    pytest.skip("this process holds CAP_SYS_PTRACE over a process that is not dumpable")


def _peer_pidfd() -> bool:
    """Whether this kernel hands out a listener's pidfd (``SO_PEERPIDFD``, Linux 6.5)."""
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with left, right:
        fd = platform_compat.unix_socket_peer_pidfd(left)
    if fd is None or fd < 0:
        return False
    os.close(fd)
    return True


def test_a_listener_of_ours_that_is_not_dumpable_reads_as_our_map_and_is_used(
    children: Children, short_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A compositor installed with cap_sys_nice is not dumpable either.
    listener = children.nested(f"{short_dir}/nd", 0, "undumpable")
    _open_refused(listener)
    relation = platform_compat.user_namespace_relation(listener)
    assert relation is not None, "a listener of ours the kernel will not open reads as unknown"
    assert relation is UserNamespaceRelation.SAME_MAP
    assert _refusal_of(f"{short_dir}/nd") == _through_the_socket(_peer_pidfd())
    monkeypatch.setattr(platform_compat, "unix_socket_peer_pidfd", lambda _sock: -1)
    assert _refusal_of(f"{short_dir}/nd") == desktop_peer.REFUSED_UNKNOWN


@pytest.mark.parametrize("kernel", ["peer-pidfd", "no-peer-pidfd"])
def test_a_socket_one_that_is_not_dumpable_hands_a_child_here_is_used_on_any_kernel(
    children: Children, short_dir: str, monkeypatch: pytest.MonkeyPatch, kernel: str
) -> None:
    # Mutter and KWin listen on the Xwayland sockets and hand them to the X server
    # with -listenfd: by its number, the dumpable child here shows it holds the socket.
    listener = children.nested(f"{short_dir}/xw", 0, "undumpable", "hand")
    _open_refused(listener)
    if kernel == "no-peer-pidfd":
        monkeypatch.setattr(platform_compat, "unix_socket_peer_pidfd", lambda _sock: -1)
    assert _refusal_of(f"{short_dir}/xw") == ""
    assert platform_compat.user_namespace_relation(listener) is UserNamespaceRelation.SAME_MAP


def test_a_sandboxed_listener_that_is_not_dumpable_is_still_read_and_refused(
    home: Path, children: Children, short_dir: str
) -> None:
    # Its exec put its memory in the sandbox's namespace, which this uid made.
    listener = children.sandboxed(f"{short_dir}/X7", "undumpable")
    assert platform_compat.user_namespace_relation(listener) is UserNamespaceRelation.DESCENDANT
    # By its number, its descriptors are root's, as every /proc entry of a process that
    # is not dumpable is, so without the kernel's pidfd it is refused as unknown.
    refused = desktop_peer.REFUSED_SANDBOXED if _peer_pidfd() else desktop_peer.REFUSED_UNKNOWN
    assert _refusal_of(f"{short_dir}/X7") == refused
    assert _x_refusal(7, short_dir) == refused


def test_a_listener_below_ours_whose_memory_stayed_here_is_refused_by_its_map(
    children: Children, short_dir: str
) -> None:
    # The kernel will not open it, as it will not open one of ours that is not
    # dumpable, yet it runs below ours: its one-uid map is what refuses it.
    _initial_namespace_only()
    listener = children.nested(f"{short_dir}/low", 1, "undumpable")
    _open_refused(listener)
    assert platform_compat.user_namespace_relation(listener) is None
    assert _refusal_of(f"{short_dir}/low") == desktop_peer.REFUSED_UNKNOWN


def test_a_backend_in_a_one_uid_namespace_reads_such_a_listener_below_it_as_its_own_map(
    children: Children, short_dir: str
) -> None:
    # The shape a uid map cannot tell apart that no privilege made, which the spec
    # records: the listener below maps the uid as the backend's own namespace does.
    report = children.report([sys.executable, "-c", _ONE_UID_BACKEND, SOURCE_ROOT, short_dir])
    readable, unopened = report["dumpable1"], report["dumpable0"]
    assert (readable["dumpable"], unopened["dumpable"]) == (1, 0)
    assert readable["ns"] != report["ns"] and unopened["ns"] != report["ns"]
    assert readable["open"] == "opened"
    assert readable["relation"] == UserNamespaceRelation.DESCENDANT.name
    assert readable["refusal"] == desktop_peer.REFUSED_SANDBOXED
    assert unopened["open"] in ("EACCES", "EPERM")
    assert unopened["relation"] == UserNamespaceRelation.SAME_MAP.name
    assert unopened["refusal"] == _through_the_socket(unopened["peer_pidfd"])


# ---------------------------------------------------------------------------
# A listener's pid number, ended and taken by another process
# ---------------------------------------------------------------------------


@pytest.fixture
def scene(children: Children, short_dir: str) -> dict[str, Any]:
    return children.scene(short_dir)


def test_a_listener_that_ended_is_refused_while_its_number_is_free_and_once_taken(
    scene: dict[str, Any],
) -> None:
    stale, reuser = scene["stale"], scene["reuser"]
    # The listener ran below the scene's namespace; the process that took its
    # number runs in the scene's own, which an answer by number alone would use.
    assert stale["ns"] != scene["ns"] and stale["child_ns"] == stale["ns"]
    assert reuser["pid"] == stale["pid"] and reuser["ns"] == scene["ns"]
    for when in ("gone", "reused"):
        assert scene[when] == {
            "kernel": desktop_peer.REFUSED_UNKNOWN,
            "no-peer-pidfd": desktop_peer.REFUSED_UNKNOWN,
        }, (when, scene.get("peer_pidfd"))
    assert scene["x"] == desktop_peer.REFUSED_UNKNOWN
    assert scene["discover"] == {}


def test_a_socket_handed_to_a_child_in_this_namespace_is_used(scene: dict[str, Any]) -> None:
    handed = scene["handed"]
    assert handed["ns"] == scene["ns"] and handed["child_ns"] == scene["ns"]
    assert scene["handed_answers"] == {"kernel": "", "no-peer-pidfd": ""}


def test_a_socket_handed_to_a_child_below_this_namespace_proves_nothing_by_number(
    scene: dict[str, Any],
) -> None:
    child = scene["sandboxed_child"]
    assert child["ns"] == scene["ns"] and child["child_ns"] != scene["ns"]
    answers = scene["sandboxed_child_answers"]
    # Read through the socket the listener is the launcher in this namespace; read by
    # its number, only a child here holding the socket shows it is the listener.
    assert answers["no-peer-pidfd"] == desktop_peer.REFUSED_UNKNOWN
    expected = "" if scene.get("peer_pidfd") == "pidfd" else desktop_peer.REFUSED_UNKNOWN
    assert answers["kernel"] == expected
