"""Under a real kernel, a sandboxed command cannot reach the user manager or session bus.

A runtime dir is built in a short temp dir with live listeners standing in for the user
manager's ``systemd/private``, the session ``bus``, an accessibility bus and a sibling
socket (a display or sound server). ``XDG_RUNTIME_DIR`` and the bus address variables
point at it, and a child is run under the real namespace sandbox. The child tries every
spelling of a connect; the manager and the buses refuse, the sibling still answers, and
a socket the child itself binds in the runtime dir is reachable from the host.

Needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides; elsewhere these tests skip.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import signal
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import sandbox, sandbox_session_services

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="namespace sandbox only"),
    pytest.mark.xdist_group("session_bus_real_sandbox"),
]

_REAL_ENDPOINTS = sandbox._session_service_endpoints

# argv[1] = runtime dir. Prints READY, waits for a line, then reports every probe.
_CHILD = r"""
import json, os, socket, sys
rt = sys.argv[1]
host_pid = sys.argv[2]
print("READY", flush=True)
sys.stdin.readline()

def probe(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        s.connect(path)
        return "connected"
    except OSError as exc:
        return "refused:%d" % exc.errno
    finally:
        s.close()

seen = {}
seen["bus"] = probe(rt + "/bus")
seen["bus_doubled"] = probe(rt + "//bus")
seen["bus_dot"] = probe(rt + "/./bus")
seen["bus_proc_root"] = probe("/proc/self/root" + rt + "/bus")
# A process outside the sandbox (the test itself): its root is the host mount view.
seen["bus_host_proc_root"] = probe("/proc/" + host_pid + "/root" + rt + "/bus")
seen["manager_host_proc_root"] = probe("/proc/" + host_pid + "/root" + rt + "/systemd/private")
seen["manager"] = probe(rt + "/systemd/private")
seen["manager_recreated"] = None
seen["a11y"] = probe(rt + "/at-spi/bus_0")
seen["named"] = probe(rt + "/other/named.sock")
seen["sibling"] = probe(rt + "/wayland-0")
link = rt + "/child-link"
try:
    os.symlink(rt + "/bus", link)
    seen["bus_link"] = probe(link)
finally:
    if os.path.lexists(link):
        os.unlink(link)
try:
    os.link(rt + "/bus", rt + "/child-hard")
    seen["bus_hardlink"] = probe(rt + "/child-hard")
    os.unlink(rt + "/child-hard")
except OSError as exc:
    seen["bus_hardlink"] = "refused:%d" % exc.errno
seen["env_session"] = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
seen["env_a11y"] = os.environ.get("AT_SPI_BUS_ADDRESS")
mine = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
mine.bind(rt + "/child.sock")
mine.listen(1)
print(json.dumps(seen), flush=True)
sys.stdin.readline()
seen2 = {"manager_recreated": probe(rt + "/systemd/private")}
print(json.dumps(seen2), flush=True)
"""

_LISTENERS: list[socket.socket] = []


def _listen(path: Path) -> socket.socket:
    path.parent.mkdir(parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.listen(8)
    _LISTENERS.append(sock)
    return sock


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A short directory (socket paths are capped near 108 bytes), removed after."""
    with tempfile.TemporaryDirectory(prefix=SHORT_TMP_PREFIX, dir=short_tmp_base()) as d:
        yield Path(d)


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, short_dir: Path) -> Iterator[Path]:
    if not sandbox.userns_available():
        pytest.skip("this host cannot build the namespace sandbox")
    root = short_dir
    for name in ("bus", "systemd/private", "at-spi/bus_0", "wayland-0", "other/named.sock"):
        _listen(root / name)
    env = {
        "XDG_RUNTIME_DIR": str(root),
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={root}/other/named.sock",
        "AT_SPI_BUS_ADDRESS": f"unix:path={root}/at-spi/bus_0",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # The real reader, for this runtime dir and this host's own /run/user/<uid>. It
    # creates a missing service dir only inside this fixture's runtime dir, so the
    # host's real one is read and never written.
    monkeypatch.setattr(sandbox, "_session_service_endpoints", _REAL_ENDPOINTS)
    real_precreate = sandbox._precreate_service_dir

    def precreate_here(runtime_dir: str, path: str, uid: int) -> None:
        if os.path.realpath(runtime_dir) == os.path.realpath(root):
            real_precreate(runtime_dir, path, uid)

    monkeypatch.setattr(sandbox, "_precreate_service_dir", precreate_here)
    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "crew").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    try:
        yield root
    finally:
        while _LISTENERS:
            _LISTENERS.pop().close()
        sandbox.reset_backend()


def _spawn(runtime: Path, tier: str, *, via: str = "direct") -> subprocess.Popen[str]:
    inner = [sys.executable, "-c", _CHILD, str(runtime), str(os.getpid())]
    if via == "env-i":
        inner = ["/usr/bin/env", "-i", *inner]
    elif via == "sh-c":
        inner = ["/bin/sh", "-c", 'exec "$0" "$@"', *inner]
    argv, _cleanup = sandbox.wrap_argv(inner, tier)
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    # Its own process group: the launcher forks the sandboxed child and waits on it,
    # so cleanup must end the whole group, not only the launcher.
    return subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        env=env,
        start_new_session=True,
    )


def _read_line(proc: subprocess.Popen[str], timeout: float = 60.0) -> str:
    """One line of the child's stdout, or a failure once *timeout* passes."""
    assert proc.stdout is not None
    ready, _w, _x = select.select([proc.stdout], [], [], timeout)
    if not ready:
        pytest.fail(f"the sandboxed child sent nothing for {timeout:.0f}s")
    return proc.stdout.readline()


def _end(proc: subprocess.Popen[str]) -> None:
    """End the launcher's whole process group, close its pipes and reap it."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()
    proc.wait(timeout=30)


def _report(proc: subprocess.Popen[str]) -> dict:
    assert proc.stdin is not None
    first = _read_line(proc)
    if first.strip() != "READY":
        pytest.fail(f"sandboxed child did not start: {first!r}")
    proc.stdin.write("\n")
    proc.stdin.flush()
    return json.loads(_read_line(proc))


@pytest.mark.parametrize("tier", ["standard", "strict", "cc"])
@pytest.mark.parametrize("via", ["direct", "env-i", "sh-c"])
def test_the_manager_and_the_buses_refuse_every_spelling(
    runtime: Path, tier: str, via: str
) -> None:
    proc = _spawn(runtime, tier, via=via)
    try:
        seen = _report(proc)
        for name in (
            "bus",
            "bus_doubled",
            "bus_dot",
            "bus_proc_root",
            "bus_host_proc_root",
            "manager_host_proc_root",
            "bus_link",
            "bus_hardlink",
            "manager",
            "a11y",
            "named",
        ):
            assert seen[name].startswith("refused"), (name, seen[name])
        # A display or sound server beside the bus keeps working.
        assert seen["sibling"] == "connected"
        if via != "env-i":
            assert seen["env_session"] == "disabled:"
            assert seen["env_a11y"] == "disabled:"
        # A socket the child binds in the runtime dir is the host's too.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as host_side:
            assert host_side.connect_ex(str(runtime / "child.sock")) == 0
    finally:
        _end(proc)


def test_the_pod_cli_spawn_still_reaches_the_user_manager(runtime: Path) -> None:
    """The gateway's own pod CLI drives pods as user units, so its spawn keeps them."""
    with sandbox_session_services.session_services_kept(True):
        proc = _spawn(runtime, "standard")
    try:
        seen = _report(proc)
        assert seen["manager"] == "connected" and seen["bus"] == "connected", seen
        assert seen["env_session"] == f"unix:path={runtime}/other/named.sock"
    finally:
        _end(proc)


def test_a_manager_socket_made_again_after_spawn_stays_hidden(runtime: Path) -> None:
    """The manager's directory is masked as a whole, so a socket it binds again is too."""
    proc = _spawn(runtime, "standard")
    try:
        _report(proc)
        private = runtime / "systemd" / "private"
        for sock in list(_LISTENERS):
            if sock.getsockname() == str(private):
                sock.close()
                _LISTENERS.remove(sock)
        private.unlink()
        _listen(private)
        assert proc.stdin is not None
        proc.stdin.write("\n")
        proc.stdin.flush()
        again = json.loads(_read_line(proc))
        assert again["manager_recreated"].startswith("refused"), again
    finally:
        _end(proc)
