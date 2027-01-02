"""What a sandboxed command reads of other processes of its user, against the real kernel.

The test process plays the gateway. It starts a reader through ``sandbox.wrap_argv`` at
each level and points it at processes outside that sandbox: a plain one, the test process,
a command in a second sandbox, and both sandboxes' launchers. The reader tries what the
kernel guards with its ptrace access check: root, working directory, program, memory,
environment and descriptors, by link and by open. Each sandbox has a user namespace of its
own, so the kernel refuses every one of them.

Two controls keep a refusal from passing for another reason. The same reader started with
``mode="off"`` must read every case, and inside the sandbox it must read a process it
started itself. A case that cannot run is a failure, never a pass: the cases tried inside
are compared with the ones that worked outside.

Every file here is made by the test. A host that refuses a read outside the sandbox too, or
hides the processes, cannot show what the sandbox does. The namespace-sandbox CI job sets
:data:`REQUIRED_ENV`, so that fails there; elsewhere these tests skip with the reason.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import re
import select
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NoReturn

import pytest

from kiro_crew import sandbox
from kiro_crew.testing.wait import default_timeout

#: Set to ``1`` where the host must be able to show it, so that none of these tests may skip.
REQUIRED_ENV = "KIROCREW_PROCESS_VIEW_REQUIRED"

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="user namespaces are Linux-only"),
    pytest.mark.xdist_group("process_view_real_sandbox"),
]

LEVELS = ("auto", "standard", "cc", "strict")
MARK = "made-up-value-"

#: Holds a file open, a value in memory and one in its environment, and says where.
_TARGET = r"""
import ctypes, json, os, sys
held = open(sys.argv[1])
value = ctypes.create_string_buffer(b"made-up-value-memory")
print(json.dumps({"pid": os.getpid(), "fd": held.fileno(), "addr": ctypes.addressof(value),
                  "size": 20, "userns": os.readlink("/proc/self/ns/user")}), flush=True)
sys.stdin.read()
"""

#: Tries each read on each target named on stdin and prints what came back.
_READER = r"""
import ctypes, errno, json, os, platform, subprocess, sys

libc = ctypes.CDLL(None, use_errno=True)


def fail():
    code = ctypes.get_errno()
    raise OSError(code, os.strerror(code))


def text(path, flags=os.O_RDONLY, size=1 << 20):
    fd = os.open(path, flags)
    try:
        return os.read(fd, size).decode("utf-8", "replace")
    finally:
        os.close(fd)


def rewrite(path):
    fd = os.open(path, os.O_RDWR)
    try:
        data = os.pread(fd, 4096, 0)
        os.pwrite(fd, data, 0)
        return data.decode()
    finally:
        os.close(fd)


def folder(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    os.close(fd)
    return "opened"


def enter(path):
    back = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.chdir(path)
        os.fchdir(back)
    finally:
        os.close(back)
    return "entered"


def mem(pid, t):
    fd = os.open(f"/proc/{pid}/mem", os.O_RDONLY)
    try:
        return os.pread(fd, t["size"], t["addr"]).decode() if "addr" in t else "opened"
    finally:
        os.close(fd)


class iovec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]


def vm_read(pid, t):
    out = ctypes.create_string_buffer(t["size"])
    here, there = iovec(ctypes.addressof(out), t["size"]), iovec(t["addr"], t["size"])
    libc.process_vm_readv.restype = ctypes.c_ssize_t
    if libc.process_vm_readv(pid, ctypes.byref(here), 1, ctypes.byref(there), 1, 0) < 0:
        fail()
    return out.raw.decode()


def take_fd(pid, t):
    handle = libc.syscall(434, pid, 0)  # pidfd_open, which some Python builds leave out
    if handle < 0:
        fail()
    try:
        got = libc.syscall(438, handle, t["fd"], 0)  # pidfd_getfd
        if got < 0:
            fail()
        os.lseek(got, 0, 0)
        data = os.read(got, 100).decode()
        os.close(got)
        return data
    finally:
        os.close(handle)


def seize(pid):
    libc.ptrace.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
    libc.ptrace.restype = ctypes.c_long
    if libc.ptrace(0x4206, pid, None, None) < 0:  # PTRACE_SEIZE: does not stop the target
        fail()
    return "seized"


def guarded(t):
    pid, p = t["pid"], f"/proc/{t['pid']}"
    cases = {
        "root.readlink": lambda: os.readlink(f"{p}/root"),
        "root.open": lambda: folder(f"{p}/root"),
        "root.list": lambda: len(os.listdir(f"{p}/root/")),
        "root.enter": lambda: enter(f"{p}/root"),
        "root.file": lambda: text(f"{p}/root{t['file']}"),
        "root.file.rewrite": lambda: rewrite(f"{p}/root{t['file']}"),
        "task.root.file": lambda: text(f"{p}/task/{pid}/root{t['file']}"),
        "cwd.readlink": lambda: os.readlink(f"{p}/cwd"),
        "cwd.open": lambda: folder(f"{p}/cwd"),
        "cwd.list": lambda: len(os.listdir(f"{p}/cwd/")),
        "exe.readlink": lambda: os.readlink(f"{p}/exe"),
        "exe.open": lambda: len(text(f"{p}/exe", size=4)),
        "mem.open": lambda: mem(pid, t),
        "environ.open": lambda: "made-up-value-environ" in text(f"{p}/environ"),
        "maps.open": lambda: len(text(f"{p}/maps")),
        "ns.user.readlink": lambda: os.readlink(f"{p}/ns/user"),
        "ns.mnt.open": lambda: os.close(os.open(f"{p}/ns/mnt", os.O_RDONLY)),
    }
    if "crew" in t:
        cases["root.crew"] = lambda: text(f"{p}/root{t['crew']}")
    if "fd" in t:
        n = t["fd"]
        cases.update({
            "fd.readlink": lambda: os.readlink(f"{p}/fd/{n}"),
            "fd.open": lambda: text(f"{p}/fd/{n}"),
            "fdinfo.open": lambda: len(text(f"{p}/fdinfo/{n}")),
            "fd.take": lambda: take_fd(pid, t),
            "memory.syscall": lambda: vm_read(pid, t),
            # Held until the reader exits, so never on the test process itself.
            "ptrace.seize": lambda: seize(pid),
        })
    return cases


def run(cases):
    seen = {}
    for name, case in cases.items():
        try:
            seen[name] = {"got": case()}
        except OSError as exc:
            seen[name] = {"refused": errno.errorcode.get(exc.errno, str(exc.errno))}
    return seen


def caps():
    for line in open("/proc/self/status"):
        if line.startswith("CapEff"):
            return line.split()[1]


def in_a_namespace_of_its_own(targets):
    # clone(CLONE_NEWUSER | SIGCHLD): every capability, in a namespace below this one.
    number = {"x86_64": 56, "aarch64": 220}[platform.machine()]
    r, w = os.pipe()
    pid = libc.syscall(number, 0x10000000 | 17, 0, 0, 0, 0)
    if pid < 0:
        return {"clone": errno.errorcode.get(ctypes.get_errno())}
    if pid == 0:
        try:
            seen = {name: run(guarded(t)) for name, t in targets.items()}
            os.write(w, json.dumps({"caps": caps(), "seen": seen}).encode())
        finally:
            os._exit(0)
    os.close(w)
    data = b""
    while chunk := os.read(r, 65536):
        data += chunk
    os.waitpid(pid, 0)
    return json.loads(data)


spec = json.loads(sys.stdin.readline())
targets = spec["targets"]
if "KIROCREW_HOST_PID" in os.environ and spec["inside"]:
    targets["launcher"] = {"pid": int(os.environ["KIROCREW_HOST_PID"]), "file": spec["file"],
                           "crew": spec["direct"]["crew"]}
mine = subprocess.Popen(
    [sys.executable, "-c", spec["program"], spec["open_file"]],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    env=dict(os.environ, VIEW="made-up-value-environ"),
)
own = dict(json.loads(mine.stdout.readline()), file=spec["open_file"])
report = {
    # World-readable, so it is missing only where procfs hides the process (``hidepid=``).
    "hidden": [n for n, t in targets.items() if not os.path.exists(f"/proc/{t['pid']}/stat")],
    "userns": os.readlink("/proc/self/ns/user"),
    "direct": run({name: (lambda path=path: text(path)) for name, path in spec["direct"].items()}),
    "own": run(guarded(own)),
    "guarded": {name: run(guarded(t)) for name, t in targets.items()},
}
if spec["inside"]:
    report["nested"] = in_a_namespace_of_its_own(targets)
mine.stdin.close()
report["own_stopped"] = mine.wait(30)
print(json.dumps(report), flush=True)
"""


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    return dict(env, VIEW=MARK + "environ")


def _cannot_show(reason: str) -> NoReturn:
    """This host cannot show what the sandbox does: a failure where it must, else a skip."""
    if os.environ.get(REQUIRED_ENV) == "1":
        pytest.fail(reason)
    pytest.skip(reason)


class _Scene:
    """The made-up home and the processes a reader is pointed at."""

    def __init__(self, tmp_path: Path, home: Path) -> None:
        self.crew_file = home / ".kiro" / "crew" / ".env"
        self.hidden = tmp_path / "hidden"
        self.hidden.mkdir()
        self.hidden_file = self.hidden / "value"
        self.open_dir = tmp_path / "open"
        self.open_dir.mkdir()
        self.open_file = self.open_dir / "value"
        self.crew_file.write_text(MARK + "crew", encoding="utf-8")
        self.hidden_file.write_text(MARK + "hidden", encoding="utf-8")
        self.open_file.write_text(MARK + "open", encoding="utf-8")
        self._running: list[tuple[subprocess.Popen[str], str | None]] = []
        self._stuck: list[int] = []

    def _spawn(self, argv: list[str], cleanup: str | None) -> subprocess.Popen[str]:
        """Start *argv* in a process group of its own, which :meth:`stop` ends whole."""
        proc = subprocess.Popen(
            argv,
            cwd=self.open_dir,
            env=_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            start_new_session=True,
        )
        self._running.append((proc, cleanup))
        return proc

    def _kill(self, proc: subprocess.Popen[str]) -> str:
        """End *proc*'s whole group, a launcher's child included, and return its stderr.

        *proc* is not waited for yet, so its number is its own and no other group is hit.
        The wait has a limit of its own: the test's timer fires once, so after that it no
        longer ends a wait in the teardown. :meth:`stop` fails on what outlives the limit.
        """
        os.killpg(proc.pid, signal.SIGKILL)
        try:
            return proc.communicate(timeout=10)[1]  # flake-ok: the group is killed
        except subprocess.TimeoutExpired:
            self._stuck.append(proc.pid)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=10)  # flake-ok: the group is killed
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            return "it or its output was still there after its group was killed"

    def _first_line(self, proc: subprocess.Popen[str]) -> str:
        """*proc*'s first line, or what came of it when it ends or the time is up."""
        assert proc.stdout is not None
        deadline = time.monotonic() + default_timeout()
        data = b""
        while not data.endswith(b"\n"):
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                break
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            data += chunk
        return data.decode("utf-8", "replace")

    def start(self, mode: str) -> dict[str, Any]:
        """A target started at *mode*; its own view holds the file the readers hide."""
        argv, cleanup = sandbox.wrap_argv(
            [sys.executable, "-c", _TARGET, str(self.hidden_file)], mode
        )
        proc = self._spawn(argv, cleanup)
        line = self._first_line(proc)
        if not line.endswith("\n"):
            err = self._kill(proc)
            pytest.fail(f"the target at {mode!r} never started: {line!r} {err}")
        said = json.loads(line)
        return dict(said, file=str(self.hidden_file), started=proc.pid)

    def read(self, mode: str, targets: dict[str, Any]) -> dict[str, Any]:
        """What a reader started at *mode* gets from *targets*."""
        argv, cleanup = sandbox.wrap_argv(
            [sys.executable, "-c", _READER], mode, extra_hidden_dirs=(str(self.hidden),)
        )
        spec = {
            "inside": mode != "off",
            "program": _TARGET,
            "file": str(self.hidden_file),
            "open_file": str(self.open_file),
            "direct": {"crew": str(self.crew_file), "hidden": str(self.hidden_file)},
            "targets": targets,
        }
        proc = self._spawn(argv, cleanup)
        try:
            out, err = proc.communicate(json.dumps(spec) + "\n", timeout=default_timeout())
        except subprocess.TimeoutExpired:
            self._kill(proc)
            raise
        assert proc.returncode == 0, err
        return json.loads(out)

    def stop(self) -> None:
        """End every process still up here, its whole group when it does not end by itself."""
        for proc, cleanup in reversed(self._running):  # a reader before what it reads
            if proc.returncode is None and proc.pid not in self._stuck:
                try:
                    # Its stdin closes, so it ends and its launcher waits for it.
                    proc.communicate(timeout=10)  # flake-ok: a target only exits here
                except subprocess.TimeoutExpired:
                    self._kill(proc)
            if cleanup:
                Path(cleanup).unlink(missing_ok=True)
        assert not self._stuck, f"still there after their group was killed: {self._stuck}"


@pytest.fixture
def scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Scene]:
    if not sandbox.userns_available():
        _cannot_show("no unprivileged user and mount namespaces, so no namespace sandbox")
    if platform.machine() not in ("x86_64", "aarch64"):
        _cannot_show(f"no syscall numbers here for {platform.machine()}")
    major, minor = (int(part) for part in re.findall(r"\d+", platform.release())[:2])
    if (major, minor) < (5, 14):
        _cannot_show("before Linux 5.14 ``fdinfo`` has no check of its own")
    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "crew").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    made = _Scene(tmp_path.resolve(), home)
    try:
        yield made
    finally:
        try:
            made.stop()
        finally:
            sandbox.reset_backend()


@pytest.mark.parametrize("level", LEVELS)
def test_a_command_reads_its_own_processes_and_no_other(scene: _Scene, level: str) -> None:
    targets = {
        "outside": dict(scene.start("off"), crew=str(scene.crew_file)),
        "gateway": {
            "pid": os.getpid(),
            "file": str(scene.hidden_file),
            "crew": str(scene.crew_file),
        },
        "other_sandbox": scene.start(level),
    }
    # The launcher of that other sandbox stays outside it, as the reader's own one does.
    targets["other_launcher"] = {
        "pid": targets["other_sandbox"]["started"],
        "file": str(scene.hidden_file),
        "crew": str(scene.crew_file),
    }
    assert targets["other_launcher"]["pid"] != targets["other_sandbox"]["pid"]
    control = scene.read("off", dict(targets))
    refused = {
        name: {case: answer["refused"] for case, answer in seen.items() if "refused" in answer}
        for name, seen in control["guarded"].items()
    }
    if any(refused.values()):
        # Yama's ``ptrace_scope`` above 0 does this, and so can a container's seccomp filter.
        _cannot_show(f"this host refuses these outside the sandbox too: {refused}")
    inside = scene.read(level, dict(targets))
    if inside["hidden"]:
        _cannot_show(f"procfs hides these processes from the reader: {inside['hidden']}")

    if "clone" in inside["nested"]:
        _cannot_show(f"the kernel refuses one more user namespace: {inside['nested']}")

    # With no sandbox the reader read every case of every target, contents included.
    for name, seen in control["guarded"].items():
        assert seen["root.file"] == {"got": MARK + "hidden"}, name
    for name in ("outside", "gateway", "other_launcher"):
        assert control["guarded"][name]["root.crew"] == {"got": MARK + "crew"}, name
    for name in ("outside", "other_sandbox"):
        assert control["guarded"][name]["mem.open"] == {"got": MARK + "memory"}, name
        assert control["guarded"][name]["environ.open"] == {"got": True}, name

    # Inside, the masks hold, and a process the command started reads in full and stops.
    assert "refused" in inside["direct"]["hidden"], inside["direct"]
    assert inside["direct"]["crew"] in ({"got": ""}, {"refused": "EACCES"}), inside["direct"]
    assert set(inside["own"]) == set(control["own"])
    assert not [case for case, answer in inside["own"].items() if "got" not in answer], inside[
        "own"
    ]
    assert inside["own_stopped"] == 0

    # Every case that worked outside is tried inside and refused, its own launcher included.
    # A namespace the command makes below its own, with every capability, changes nothing.
    tried = {name: set(seen) for name, seen in control["guarded"].items()}
    tried["launcher"] = tried["other_launcher"]
    assert int(inside["nested"]["caps"], 16), inside["nested"]
    for seen_by in (inside["guarded"], inside["nested"]["seen"]):
        assert {name: set(seen) for name, seen in seen_by.items()} == tried
        for name, seen in seen_by.items():
            read = {c: a for c, a in seen.items() if a.get("refused") not in ("EACCES", "EPERM")}
            assert not read, (name, read)

    # What the refusals rest on: a user namespace for each sandbox, and none shared.
    assert len({inside["userns"], control["userns"], targets["other_sandbox"]["userns"]}) == 3
