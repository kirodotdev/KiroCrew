"""The runtime's process code against a real child, on whichever OS runs the suite.

``test_decisions_local_runtime.py`` fakes the spawn, health and stop seams; these
tests drive the real ones -- the spawn below the sandbox wrapper, the attest probe, the port probe,
the stdin tether and the terminate fallback -- with a stand-in server that keeps
the launcher protocol and needs nothing but the standard library. CI runs the
backend suite on Linux, macOS and Windows, so each platform branch in
``local_runtime`` is exercised where it applies. Weights and the uv environment are
out of scope here: the stand-in replaces the model, and ``sys.executable`` the env.
"""

from __future__ import annotations

import ast
import hashlib
import os
import socket
import subprocess
import sys
import textwrap
from dataclasses import replace
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.decisions import local_models
from kiro_crew.decisions import local_runtime as lr
from kiro_crew.testing.wait import wait_until

pytestmark = pytest.mark.timeout(120)

_LAUNCHERS = ("plumb_cpu.py", "strands_decider_cpu.py", "laya_cpu.py")
_TETHER = ("_wait_for_end_of_input", "_exit_when_gateway_lets_go")


def launcher_tether(name: str) -> str:
    """The stdin tether functions of launcher *name*, as source.

    Each launcher is copied into the model's environment alone, so each carries
    its own copy of the tether; the stand-in runs that same code.
    """
    source = (lr.SERVERS_DIR / name).read_text(encoding="utf-8")
    found = {
        node.name: ast.get_source_segment(source, node)
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name in _TETHER
    }
    assert set(found) == set(_TETHER), f"{name} defines {sorted(found)}"
    return "\n\n".join(str(found[fn]) for fn in _TETHER)


#: The stand-in server: the launcher contract of ``local_servers/*.py`` -- bind
#: 127.0.0.1 on ``--port``, answer ``/kirocrew-attest`` with the secret, exit at
#: end of stdin through the launchers' own tether -- and nothing else.
_STUB_HEAD = textwrap.dedent("""
    import argparse, os, socketserver, sys, threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    ATTEST = os.environ.pop("KIROCREW_LOCAL_ATTEST", "")

    """)
_STUB_BODY = textwrap.dedent("""


    threading.Thread(target=_exit_when_gateway_lets_go, daemon=True).start()
    if sys.platform == "win32":
        # A launcher's native imports run while the tether waits. On Windows
        # numpy's OpenBLAS DLL queries the stdin pipe as it loads, and such a
        # query waits behind any read left pending on that pipe. PeekNamedPipe
        # is one; the pause gives a blocking read time to become pending first.
        import _winapi, msvcrt, time
        time.sleep(1.0)
        _winapi.PeekNamedPipe(msvcrt.get_osfhandle(sys.stdin.fileno()), 0)
    p = argparse.ArgumentParser()
    p.add_argument("--weights")
    p.add_argument("--port", type=int)
    args = p.parse_args()
    print(f"pid={os.getpid()}", flush=True)

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = ATTEST.encode() if self.path == "/kirocrew-attest" else b""
            self.send_response(200 if body else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    class S(ThreadingHTTPServer):
        def server_bind(self):
            # http.server resolves socket.getfqdn(host) on bind. The stand-in
            # needs no name, and that lookup goes through the system resolver,
            # which on a macOS runner can stall far past the attest wait with
            # the socket bound but not yet listening.
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    S(("127.0.0.1", args.port), H).serve_forever()
    """)
_STUB = _STUB_HEAD + launcher_tether(_LAUNCHERS[0]) + _STUB_BODY


def test_every_launcher_carries_the_same_stdin_tether():
    """The stand-in runs the first launcher's tether, so it must be every launcher's."""
    tethers = {name: launcher_tether(name) for name in _LAUNCHERS}
    assert sorted(p.name for p in lr.SERVERS_DIR.glob("*.py")) == sorted(_LAUNCHERS)
    assert len(set(tethers.values())) == 1, "the launchers' stdin tethers differ"


_WEIGHT = b"stand-in"


def _free_port() -> int:
    """A port the OS hands out: the preset's default band is shared by every worker."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


#: Ports to try before the run is a failure rather than a lost race.
_PORT_ATTEMPTS = 5


def activate_on_a_free_port(rt: lr.LocalModelRuntime, before=None) -> int:
    """Activate the stand-in on a port the OS hands out, wait until it runs; the port.

    The runtime needs a number before the server can listen, so the port is picked,
    released and handed on. On a shared runner another process -- an outgoing connect
    given it as its ephemeral source port, say -- can hold it by the time the runtime
    probes it, and the runtime then reports it in use, correctly. That is a lost race,
    not the subject, so a fresh port is picked (testing-conventions D9). *before* runs
    on each picked port ahead of the activation.
    """
    errors = []
    for _ in range(_PORT_ATTEMPTS):
        port = _free_port()
        if before is not None:
            before(port)
        rt.activate(_model(), port)
        s = _wait(rt, lr.STATE_RUNNING, lr.STATE_ERROR)
        if s["state"] == lr.STATE_RUNNING:
            return port
        assert "already in use" in s["error"], s["error"]
        errors.append(s["error"])
    raise AssertionError(f"every picked port was taken: {errors}")


def _model() -> local_models.LocalModel:
    base = local_models.get("laya")
    assert base is not None
    files = (local_models.ModelFile("w.bin", hashlib.sha256(_WEIGHT).hexdigest(), len(_WEIGHT)),)
    return replace(base, files=files, launcher="stub_server.py")


def make_runtime(tmp_path: Path, setattr) -> lr.LocalModelRuntime:
    """A runtime with the real spawn, health and stop seams; *setattr* patches modules."""
    servers = tmp_path / "servers"
    servers.mkdir()
    (servers / "stub_server.py").write_text(_STUB, encoding="utf-8")
    (servers / _model().requirements).write_text("", encoding="utf-8")
    setattr(lr, "SERVERS_DIR", servers)
    setattr(lr, "STOP_GRACE_SECS", 5)
    # The suite host's glibc is not the subject: one older than the presets' torch
    # needs would end every activation before the weights step.
    setattr(lr, "host_glibc_too_old", lambda: None)
    # The OS sandbox wrapper is shared infrastructure with its own per-platform suite;
    # everything after it -- the Popen flags, the stdin pipe, the log -- is this module's.
    setattr(lr, "sandboxed_spawn_argv", lambda argv, **_: (list(argv), dict(os.environ), None))

    def download(path, url, *, sha256, size, resume, on_progress, label):
        path.write_bytes(_WEIGHT)
        on_progress(size, size)
        return True, ""

    def run_command(argv, timeout, own_dir, stop=None):
        # uv's two steps, as far as the runtime can observe them: ``venv`` makes the
        # environment directory, ``pip install`` from an empty lock adds nothing.
        if argv[1] == "venv":
            Path(argv[-1]).mkdir(parents=True, exist_ok=True)
        return 0, ""

    rt = lr.LocalModelRuntime(tmp_path / "models", download=download, run_command=run_command)
    # The interpreter running the suite stands in for the preset's uv environment.
    rt._env_python = lambda m: Path(sys.executable)  # type: ignore[method-assign]
    import kiro_crew.env

    setattr(kiro_crew.env, "resolve_uv", lambda: sys.executable)
    return rt


def server_pid(rt: lr.LocalModelRuntime) -> int:
    """The stand-in's own pid, which it logs; the Popen pid may be a sandbox wrapper."""

    def logged_pid() -> int | None:
        log = rt.log_path(_model())
        text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
        for line in text.splitlines():
            if line.startswith("pid="):
                return int(line[4:])
        return None

    return wait_until(logged_pid, describe=lambda: "the stand-in never logged its pid")


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    rt = make_runtime(tmp_path, monkeypatch.setattr)
    yield rt
    rt.deactivate(wait=True)


def _wait(rt, *states) -> dict:
    def reached() -> dict | None:
        s = rt.status()
        return s if s["state"] in states else None

    def stalled() -> str:
        # Say which half stalled: a server that never listened reads as a free port,
        # one that listens but does not attest reads as a taken port with a failed
        # probe. The log tail alone cannot tell the two apart.
        status = rt.status()
        port = int(status.get("port") or 0)
        run = getattr(rt, "_run", None)
        nonce = getattr(run, "nonce", "") if run is not None else ""
        return (
            f"runtime stayed {status}; port free={lr._port_free(port) if port else 'n/a'} "
            f"attest ok={lr._health_ok(port, nonce) if port else 'n/a'}; "
            f"log: {rt._log_tail(_model())}"
        )

    return wait_until(reached, describe=stalled)


def test_a_real_server_is_attested_running_and_stopped_by_its_stdin(runtime):
    port = activate_on_a_free_port(runtime)
    assert not lr._port_free(port), "the server holds its port"
    pid = server_pid(runtime)
    runtime.deactivate(wait=True)
    wait_until(
        lambda: not platform_compat.pid_exists(pid),
        describe=lambda: f"deactivate did not end the server (pid {pid})",
    )
    assert runtime.status()["state"] == lr.STATE_IDLE
    wait_until(lambda: lr._port_free(port), describe=lambda: f"port {port} is not free again")


def _nothing_attests(port: int) -> None:
    assert lr._health_ok(port, "wrong") is False, "nothing listens yet"


def test_a_listener_that_does_not_know_the_secret_is_not_attested(runtime):
    port = activate_on_a_free_port(runtime, before=_nothing_attests)
    assert lr._health_ok(port, "not-the-secret") is False
    assert lr._health_ok(port, runtime._run.nonce) is True


_PARENT = textwrap.dedent("""
    import sys, time
    sys.path[:0] = {paths!r}
    import test_decisions_local_runtime_real_spawn as t
    from kiro_crew.decisions import local_runtime as lr

    from pathlib import Path
    rt = t.make_runtime(Path({tmp!r}), setattr)
    t.activate_on_a_free_port(rt)
    print(t.server_pid(rt), flush=True)
    time.sleep(600)
    """)


def test_the_server_does_not_outlive_a_gateway_that_dies(tmp_path):
    """The stdin tether is what ends the server when the gateway is killed outright."""
    here = str(Path(__file__).resolve().parent)
    src = str(Path(lr.__file__).resolve().parents[2])
    script = _PARENT.format(paths=[here, src], tmp=str(tmp_path))
    parent = subprocess.Popen(  # noqa: S603 - fixed argv
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        cwd=str(tmp_path),
        start_new_session=platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
        encoding="utf-8",
        errors="replace",
    )
    child = 0
    try:
        line = parent.stdout.readline() if parent.stdout else ""
        assert line.strip().isdigit(), parent.stderr.read() if parent.stderr else line
        child = int(line)
        parent.kill()  # no cleanup runs: the gateway is gone, not stopped
        parent.wait(timeout=30)
        wait_until(
            lambda: not platform_compat.pid_exists(child),
            describe=lambda: f"the server (pid {child}) outlived its gateway",
        )
    finally:
        # Every exit path reaps both trees: the parent's group, and the server, which
        # the runtime starts in a session of its own.
        for pid, alive in ((parent.pid, parent.poll() is None), (child, bool(child))):
            if alive and platform_compat.pid_exists(pid):
                try:
                    platform_compat.kill_process_tree(pid)
                except (ProcessLookupError, OSError):
                    pass
        try:
            parent.wait(timeout=10)
        except subprocess.TimeoutExpired:
            parent.kill()
            parent.wait(timeout=10)


def test_a_picked_port_taken_before_the_server_binds_it_is_picked_again(runtime, monkeypatch):
    """The picked port held elsewhere by the time the runtime probes it.

    The holder is bound and not listening, the way an outgoing connect's source port
    is: the runtime's probe reads it taken while a connect to it is refused.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        held.bind(("127.0.0.1", 0))
        taken = int(held.getsockname()[1])
        picks = iter([taken])
        real = _free_port
        monkeypatch.setitem(globals(), "_free_port", lambda: next(picks, None) or real())
        test_a_listener_that_does_not_know_the_secret_is_not_attested(runtime)
        assert runtime.status()["port"] != taken
