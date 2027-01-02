"""The gateway-run local decision model: fetch, install, serve, stop.

Every seam the runtime reaches the outside through -- the downloader, uv, the
spawn and the health probe -- is replaced here, so nothing is downloaded and no
server starts. What is pinned is the runtime's own logic: what it fetches and
skips, when it rebuilds the environment, what it launches, how it gives up, and
that a stop always reaches the server.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import signal
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from loopback_servers import LoopbackHTTPServer

from conftest import requires_symlinks
from kiro_crew import sandbox, sandbox_plan
from kiro_crew.decisions import local_models
from kiro_crew.decisions import local_runtime as lr
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, default_timeout, wait_until

_LAYA = local_models.get("laya")


def _model(**changes) -> local_models.LocalModel:
    """Laya's launcher and lock, with two tiny files in place of its weights."""
    files = (
        local_models.ModelFile("LICENSE", hashlib.sha256(b"license").hexdigest(), len(b"license")),
        local_models.ModelFile(
            "sub/model.bin", hashlib.sha256(b"weights!").hexdigest(), len(b"weights!")
        ),
    )
    return replace(_LAYA, files=files, **changes)


_CONTENT = {"LICENSE": b"license", "sub/model.bin": b"weights!"}


class _Proc:
    """A server process: alive until its stdin closes or it is told to die."""

    def __init__(self, *, dies_after: float | None = None):
        self._done = threading.Event()
        self.reaping = threading.Event()
        self.returncode: int | None = None
        self.stdin = self
        self.terminated = False
        if dies_after is not None:
            timer = threading.Timer(dies_after, self._exit)
            timer.daemon = True
            timer.start()

    def _exit(self, code: int = 1):
        if self.returncode is None:
            self.returncode = code
        self._done.set()

    def close(self):  # stdin.close(): the launcher exits at end of input
        self._exit(0)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if timeout is None:
            self.reaping.set()
        if not self._done.wait(timeout):
            import subprocess

            raise subprocess.TimeoutExpired("server", timeout)
        return self.returncode

    def terminate(self):
        self.terminated = True
        self._exit(-15)

    def kill(self):
        self._exit(-9)


#: Every runtime a test builds, so teardown can stop its worker before the test's
#: temporary directory goes away -- including when the test failed before its own stop.
_RUNTIMES: list[lr.LocalModelRuntime] = []


@pytest.fixture(autouse=True)
def stop_every_runtime():
    yield
    while _RUNTIMES:
        rt = _RUNTIMES.pop()
        rt.deactivate(wait=True)
        run = rt._run
        assert run is None, "a runtime outlived its deactivate"


class _Harness:
    def __init__(
        self, root: Path, *, healthy: bool = True, proc_factory=None, download_ok: bool = True
    ):
        self.downloads: list[str] = []
        self.commands: list[list[str]] = []
        self.spawns: list[list[str]] = []
        self.spawn_env: list[dict[str, str]] = []
        self.cleanups: list[Path] = []
        self.sleeps: list[float] = []
        self.procs: list[_Proc] = []
        self._healthy = healthy
        self._proc_factory = proc_factory or (lambda: _Proc())
        self._download_ok = download_ok
        self.runtime = lr.LocalModelRuntime(
            root,
            download=self.download,
            run_command=self.run_command,
            spawn=self.spawn,
            health=lambda port, nonce: self._healthy
            and bool(self.procs)
            and self.procs[-1].poll() is None
            and nonce == self.spawn_env[-1][lr.ATTEST_ENV],
            sleep=self.sleep,
        )
        _RUNTIMES.append(self.runtime)

    def download(self, path, url, *, sha256, size, resume, on_progress, label):
        self.downloads.append(url)
        self.download_hook(on_progress)
        if not self._download_ok:
            return False, "kirocrew download: sha256 mismatch"
        name = url.rsplit(f"/{_LAYA.revision}/", 1)[1]
        path.write_bytes(_CONTENT[name])
        on_progress(size, size)
        return True, ""

    def run_command(self, argv, timeout, own_dir, stop=None):
        self.commands.append(argv)
        if argv[1] == "venv":
            env = Path(argv[-1])
            (env / "bin").mkdir(parents=True, exist_ok=True)
            (env / "bin" / "python").write_text("", encoding="utf-8")
        return 0, ""

    def download_hook(self, on_progress):
        """Overridden by a test that needs to act mid-download."""

    def spawn(self, argv, log_path, own_dir, extra_env):
        self.spawns.append(argv)
        self.spawn_env.append(dict(extra_env))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("Traceback: out of memory\n", encoding="utf-8")
        proc = self._proc_factory()
        self.procs.append(proc)
        cleanup = own_dir / f"sandbox-profile-{len(self.spawns)}"
        cleanup.write_text("", encoding="utf-8")
        self.cleanups.append(cleanup)
        return proc, str(cleanup)

    def sleep(self, seconds, stop):
        self.sleeps.append(seconds)
        return stop.wait(0.01)


def _wait_for(runtime, *states, timeout: float | None = None) -> dict:
    def _check() -> dict | None:
        s = runtime.status()
        return s if s["state"] in states else None

    return wait_until(
        _check, timeout=timeout, describe=lambda: f"runtime stayed {runtime.status()}"
    )


@pytest.fixture(autouse=True)
def short_stop_grace(monkeypatch):
    """A stop that does not reach the server falls back to terminate after this; kept
    short so that regression fails a test in a second rather than stalling it."""
    monkeypatch.setattr(lr, "STOP_GRACE_SECS", 0.2)


@pytest.fixture(autouse=True)
def glibc_unread(_floor_monkeypatch):
    """The host's own glibc decides nothing here; a test that needs one sets it."""
    _floor_monkeypatch.setattr("kiro_crew.constants._host_glibc_version", lambda: None)


@pytest.fixture
def free_port(monkeypatch):
    monkeypatch.setattr(lr, "_port_free", lambda port: True)


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(lr.sys, "platform", "linux")
    monkeypatch.setattr("kiro_crew.env.resolve_uv", lambda: "/opt/uv")


class TestHappyPath:
    def test_downloads_installs_and_serves_on_the_given_port(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path)
        m = _model()
        h.runtime.activate(m, 41001)
        s = _wait_for(h.runtime, "running")
        assert s["port"] == 41001 and s["bytes_done"] == s["bytes_total"] == m.download_bytes
        assert h.downloads == [m.file_url(f) for f in m.files]
        assert (
            tmp_path / "laya" / _LAYA.revision / "sub" / "model.bin"
        ).read_bytes() == b"weights!"
        venv, install = h.commands
        assert venv[1:3] == ["venv", "--quiet"] and "3.12" in venv
        assert install[1:3] == ["pip", "install"]
        assert lr.TORCH_CPU_INDEX in install, "Linux takes torch from the CPU-only index"
        (argv,) = h.spawns
        assert argv[1] == "-I"
        assert argv[2].endswith(m.launcher)
        assert argv[argv.index("--port") + 1] == "41001"
        assert argv[argv.index("--weights") + 1] == str(tmp_path / "laya" / _LAYA.revision)
        assert h.runtime.is_installed(m)
        h.runtime.deactivate(wait=True)

    def test_off_linux_torch_comes_from_pypi(self, tmp_path, free_port, monkeypatch):
        monkeypatch.setattr(lr.sys, "platform", "darwin")
        monkeypatch.setattr("kiro_crew.env.resolve_uv", lambda: "/opt/uv")
        h = _Harness(tmp_path)
        h.runtime.activate(_model(), 41002)
        _wait_for(h.runtime, "running")
        assert lr.TORCH_CPU_INDEX not in h.commands[1]
        h.runtime.deactivate(wait=True)

    def test_a_second_start_downloads_and_installs_nothing(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path)
        m = _model()
        h.runtime.activate(m, 41003)
        _wait_for(h.runtime, "running")
        h.runtime.deactivate(wait=True)
        h.downloads.clear()
        h.commands.clear()
        h.runtime.activate(m, 41003)
        _wait_for(h.runtime, "running")
        assert h.downloads == [] and h.commands == []
        h.runtime.deactivate(wait=True)

    def test_reactivating_what_runs_is_a_no_op(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path)
        m = _model()
        h.runtime.activate(m, 41004)
        _wait_for(h.runtime, "running")
        h.runtime.activate(m, 41004)
        assert len(h.spawns) == 1 and h.procs[0].poll() is None
        h.runtime.deactivate(wait=True)


class TestVerification:
    def test_a_file_whose_receipt_does_not_match_its_pin_is_fetched_again(
        self, tmp_path, free_port, linux
    ):
        h = _Harness(tmp_path)
        m = _model()
        h.runtime.activate(m, 41010)
        _wait_for(h.runtime, "running")
        h.runtime.deactivate(wait=True)
        receipt = tmp_path / "laya" / _LAYA.revision / ".verified.json"
        data = json.loads(receipt.read_text(encoding="utf-8"))
        data["sub/model.bin"] = "0" * 64
        receipt.write_text(json.dumps(data), encoding="utf-8")
        assert not h.runtime.is_installed(m)
        h.downloads.clear()
        h.runtime.activate(m, 41010)
        _wait_for(h.runtime, "running")
        assert h.downloads == [m.file_url(m.files[1])]
        h.runtime.deactivate(wait=True)

    def test_a_file_of_the_wrong_size_is_fetched_again(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path)
        m = _model()
        h.runtime.activate(m, 41011)
        _wait_for(h.runtime, "running")
        h.runtime.deactivate(wait=True)
        (tmp_path / "laya" / _LAYA.revision / "LICENSE").write_bytes(b"lic")
        assert not h.runtime.is_installed(m)

    def test_a_failed_download_is_an_error_and_nothing_is_installed_or_run(
        self, tmp_path, free_port, linux
    ):
        h = _Harness(tmp_path, download_ok=False)
        h.runtime.activate(_model(), 41012)
        s = _wait_for(h.runtime, "error")
        assert "sha256 mismatch" in s["error"]
        assert h.commands == [] and h.spawns == []

    def test_a_changed_lock_rebuilds_the_environment(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path)
        m = _model()
        h.runtime.activate(m, 41013)
        _wait_for(h.runtime, "running")
        h.runtime.deactivate(wait=True)
        (tmp_path / "laya" / "env" / ".kirocrew-ready").write_text(
            "an older lock", encoding="utf-8"
        )
        h.commands.clear()
        h.runtime.activate(m, 41013)
        _wait_for(h.runtime, "running")
        assert [c[1] for c in h.commands] == ["venv", "pip"]
        h.runtime.deactivate(wait=True)

    def test_without_uv_it_says_so(self, tmp_path, free_port, monkeypatch):
        monkeypatch.setattr("kiro_crew.env.resolve_uv", lambda: None)
        h = _Harness(tmp_path)
        h.runtime.activate(_model(), 41014)
        assert "uv" in _wait_for(h.runtime, "error")["error"]


class TestHostGlibc:
    """torch's Linux wheels need glibc 2.28: an older host is told so before any download."""

    def test_an_older_glibc_downloads_nothing_and_names_the_floor(
        self, tmp_path, free_port, linux, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.constants._host_glibc_version", lambda: (2, 26))
        h = _Harness(tmp_path)
        h.runtime.activate(_model(), 41015)
        assert _wait_for(h.runtime, "error")["error"] == (
            "local models need glibc 2.28 or newer to install torch; this host has glibc 2.26"
        )
        assert h.downloads == [] and h.commands == [] and h.spawns == []
        assert not (tmp_path / "laya").exists()

    @pytest.mark.parametrize("glibc", [(2, 28), None])
    def test_the_floor_itself_or_an_unread_version_installs_as_before(
        self, tmp_path, free_port, linux, monkeypatch, glibc
    ):
        monkeypatch.setattr("kiro_crew.constants._host_glibc_version", lambda: glibc)
        h = _Harness(tmp_path)
        h.runtime.activate(_model(), 41016)
        _wait_for(h.runtime, "running")
        assert len(h.downloads) == 2
        h.runtime.deactivate(wait=True)

    def test_the_floor_follows_the_torch_pin(self):
        """torch 2.14.1's Linux wheels are manylinux_2_28 only; a bump re-reads the floor."""
        pins = {
            line.strip()
            for m in local_models.LOCAL_MODELS
            for line in (lr.SERVERS_DIR / m.requirements).read_text(encoding="utf-8").splitlines()
            if line.startswith("torch==")
        }
        assert pins == {"torch==2.14.1"}, "check the new torch's manylinux tag, then the floor"
        assert lr.TORCH_GLIBC_FLOOR == (2, 28)


def test_weights_whose_environment_never_built_are_downloaded_not_installed(
    tmp_path, free_port, linux, monkeypatch
):
    m = _model()
    monkeypatch.setattr(local_models, "LOCAL_MODELS", (m,))
    h = _Harness(tmp_path)

    def _install_fails(argv, *args, **kwargs):
        if argv[1] == "pip":
            return 1, "no wheels with a matching platform tag"
        return h.run_command(argv, *args, **kwargs)

    h.runtime._run_command = _install_fails
    h.runtime.activate(m, 41017)
    assert "matching platform tag" in _wait_for(h.runtime, "error")["error"]
    assert h.runtime.downloaded_ids() == ["laya"]
    assert h.runtime.installed_ids() == []


class TestPlantedLinks:
    """A link left in a preset directory never carries a gateway write elsewhere."""

    def test_a_linked_weights_directory_is_refused_and_its_target_untouched(
        self, tmp_path, free_port, linux
    ):
        from kiro_crew import platform_compat

        outside = tmp_path / "outside"
        outside.mkdir()
        root = tmp_path / "root"
        (root / "laya").mkdir(parents=True)
        platform_compat.symlink_or_junction(outside, root / "laya" / _LAYA.revision)
        h = _Harness(root)
        h.runtime.activate(_model(), 41040)
        s = _wait_for(h.runtime, "error")
        assert "is a link" in s["error"]
        assert list(outside.iterdir()) == [], "nothing was written through the link"
        assert h.downloads == []

    @requires_symlinks
    def test_a_linked_file_in_the_environment_is_replaced_not_written_through(self, tmp_path):
        target = tmp_path / "config.json"
        target.write_text("{}", encoding="utf-8")
        env = tmp_path / "work" / "laya" / "env"
        env.mkdir(parents=True)
        (env / "requirements.txt").symlink_to(target)
        lr._write_new(tmp_path / "work", env / "requirements.txt", b"torch==2\n")
        assert target.read_text(encoding="utf-8") == "{}"
        assert not (env / "requirements.txt").is_symlink()
        assert (env / "requirements.txt").read_bytes() == b"torch==2\n"

    def test_the_server_log_is_not_appended_to_through_a_hard_link(self, tmp_path):
        target = tmp_path / "config.json"
        target.write_text("{}", encoding="utf-8")
        own = tmp_path / "work" / "laya"
        own.mkdir(parents=True)
        os.link(target, own / "server.log")
        with pytest.raises(lr._LinkedPath):
            lr._open_log(own, own / "server.log")
        assert target.read_text(encoding="utf-8") == "{}"

    def test_remove_reports_a_file_it_could_not_delete(self, tmp_path, monkeypatch):
        rt = lr.LocalModelRuntime(tmp_path)
        _RUNTIMES.append(rt)
        (tmp_path / "laya" / "env").mkdir(parents=True)

        def _refuse(path, ignore_errors=False, **k):
            # What rmtree does with a file it cannot unlink: raise, or swallow it.
            if not ignore_errors:
                raise PermissionError(13, "in use", str(path))

        monkeypatch.setattr(lr.shutil, "rmtree", _refuse)
        with pytest.raises(PermissionError):
            rt.remove(_model())

    @requires_symlinks
    def test_the_server_log_is_not_opened_through_a_link(self, tmp_path):
        target = tmp_path / "config.json"
        target.write_text("{}", encoding="utf-8")
        own = tmp_path / "work" / "laya"
        own.mkdir(parents=True)
        (own / "server.log").symlink_to(target)
        with pytest.raises(lr._LinkedPath):
            lr._open_log(own, own / "server.log")
        assert target.read_text(encoding="utf-8") == "{}"


class TestSupervision:
    def test_a_server_that_keeps_dying_is_given_up_on_with_its_log(
        self, tmp_path, free_port, linux
    ):
        h = _Harness(tmp_path, healthy=False, proc_factory=lambda: _Proc(dies_after=0.01))
        h.runtime.activate(_model(), 41020)
        s = _wait_for(h.runtime, "error")
        assert len(h.spawns) == lr.MAX_FAILURES
        assert "out of memory" in s["error"], "the card shows why"
        restarts = [d for d in h.sleeps if d in lr.RESTART_BACKOFF_SECS]
        assert restarts == list(lr.RESTART_BACKOFF_SECS[: lr.MAX_FAILURES - 1])

    def test_a_server_that_attests_then_dies_is_still_given_up_on(self, tmp_path, free_port, linux):
        # Becoming ready does not reset the budget, or this would restart forever.
        h = _Harness(tmp_path, proc_factory=lambda: _Proc(dies_after=0.05))
        h.runtime.activate(_model(), 41024)
        _wait_for(h.runtime, "error")
        assert len(h.spawns) == lr.MAX_FAILURES

    def test_every_launch_gets_its_own_secret(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path, proc_factory=lambda: _Proc(dies_after=0.05))
        h.runtime.activate(_model(), 41025)
        _wait_for(h.runtime, "error")
        secrets_seen = [env[lr.ATTEST_ENV] for env in h.spawn_env]
        assert len(set(secrets_seen)) == len(secrets_seen) == lr.MAX_FAILURES

    def test_a_crash_after_running_restarts_it(self, tmp_path, free_port, linux):
        first = _Proc()
        procs = iter([first, _Proc()])
        h = _Harness(tmp_path, proc_factory=lambda: next(procs))
        told: list[str] = []
        h.runtime.on_serving_change = lambda: told.append(h.runtime.status()["state"])
        h.runtime.activate(_model(), 41021)
        wait_until(lambda: told == ["running"], describe=lambda: f"told={told}")
        first._exit()  # only now: a timer could end it before it was seen running
        wait_until(lambda: len(h.spawns) >= 2, describe=lambda: f"spawns={len(h.spawns)}")
        assert len(h.spawns) == 2
        _wait_for(h.runtime, "running")
        # Told when it starts to answer and when it stops, not at the steps between.
        wait_until(lambda: len(told) >= 3, describe=lambda: f"told={told}")
        assert told == ["running", "starting", "running"]
        h.runtime.deactivate(wait=True)

    def test_a_held_port_is_reported_not_fought_over(self, tmp_path, linux, monkeypatch):
        monkeypatch.setattr(lr, "_port_free", lambda port: False)
        h = _Harness(tmp_path)
        h.runtime.activate(_model(), 41022)
        assert "41022" in _wait_for(h.runtime, "error")["error"]
        assert h.spawns == []

    def test_retrying_after_an_error_starts_over(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path, download_ok=False)
        m = _model()
        h.runtime.activate(m, 41023)
        _wait_for(h.runtime, "error")
        h._download_ok = True
        h.runtime.activate(m, 41023)
        running = _wait_for(h.runtime, "running")
        # The retry starts clean: the earlier error is gone and one server was launched.
        assert running["error"] in (None, "")
        assert running["port"] == 41023
        assert len(h.spawns) == 1
        h.runtime.deactivate(wait=True)

    def test_a_server_that_exits_is_not_sent_to_before_the_watcher_looks(
        self, tmp_path, free_port, linux, monkeypatch
    ):
        from kiro_crew.decisions.capability import is_local_preset

        h = _Harness(tmp_path)
        monkeypatch.setattr(lr, "get_runtime", lambda: h.runtime)
        h.runtime.activate(_model(), 41026)
        _wait_for(h.runtime, lr.STATE_RUNNING)
        endpoint = local_models.endpoint_for(41026)
        assert is_local_preset(endpoint, "english")
        held = threading.Event()
        h.runtime._sleep = lambda seconds, stop: held.set() or stop.wait(default_timeout())
        assert held.wait(default_timeout())
        h.procs[0]._exit(1)
        assert h.runtime.status()["state"] == lr.STATE_STARTING
        assert not is_local_preset(endpoint, "english")
        h.runtime.deactivate(wait=True)


_OPEN_ATTEST_SERVERS: list[_AttestServer] = []


def _close_open_attest_servers() -> None:
    errors: list[Exception] = []
    while _OPEN_ATTEST_SERVERS:
        srv = _OPEN_ATTEST_SERVERS.pop()
        try:
            srv.close()
        except Exception as exc:
            errors.append(exc)
    assert not errors, errors


@pytest.fixture(autouse=True)
def close_every_attest_server():
    yield
    _close_open_attest_servers()


class _AttestServer:
    """A real loopback attest route whose behaviour a test switches.

    ``ok`` echoes the launch's secret with the slot headers set on the server,
    ``slow`` echoes it after a delay inside the probe's wait, and ``hang`` reads
    the request and never answers, as a server that accepts but is wedged does.
    """

    def __init__(self, harness: _Harness, *, slow_secs: float = 0.0) -> None:
        from http.server import BaseHTTPRequestHandler

        from loopback_servers import LoopbackThreadingHTTPServer

        self.mode = "ok"
        self.closed = False
        self.release = threading.Event()
        self.probes = 0
        self.hung = 0
        self.overran = False
        self.headers: dict[str, str] = {lr.BUSY_HEADER: "0"}
        server = self

        class _H(BaseHTTPRequestHandler):
            def do_GET(self):
                server.probes += 1
                if server.mode == "hang":
                    server.hung += 1
                    if not server.release.wait(30):
                        server.overran = True
                    return
                if server.mode == "slow":
                    time.sleep(slow_secs)
                body = harness.spawn_env[-1][lr.ATTEST_ENV].encode()
                self.send_response(200)
                for name, value in dict(server.headers).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = LoopbackThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        _OPEN_ATTEST_SERVERS.append(self)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self in _OPEN_ATTEST_SERVERS:
            _OPEN_ATTEST_SERVERS.remove(self)
        self.release.set()
        self.srv.shutdown()
        self.srv.server_close()
        assert not self.overran, "a hung probe was never released"


@pytest.fixture
def quick_probes(monkeypatch):
    monkeypatch.setattr(lr, "PROBE_INTERVAL_SECS", 0)
    monkeypatch.setattr(lr, "PROBE_RETRY_SECS", 0)


def test_the_attest_server_teardown_closes_every_server_when_one_fails():
    closed = []

    class _Fake:
        def __init__(self, fails: bool) -> None:
            self.fails = fails

        def close(self) -> None:
            if self in closed:
                pytest.fail("the teardown closed one server twice")
            closed.append(self)
            if self.fails:
                raise AssertionError("a hung probe was never released")

    good, bad = _Fake(False), _Fake(True)
    _OPEN_ATTEST_SERVERS.extend([good, bad])
    try:
        with pytest.raises(AssertionError, match="never released"):
            _close_open_attest_servers()
        assert closed == [bad, good]
        assert _OPEN_ATTEST_SERVERS == []
    finally:
        _OPEN_ATTEST_SERVERS.clear()


class TestLiveness:
    """A running server is probed on its real attest route."""

    def _start(self, tmp_path, monkeypatch, **server_kwargs):
        h = _Harness(tmp_path)
        srv = _AttestServer(h, **server_kwargs)
        h.runtime._health = lr._health_ok
        h.runtime._probe = lr.attest
        monkeypatch.setattr(lr, "get_runtime", lambda: h.runtime)
        h.runtime.activate(_model(), srv.port)
        state = _wait_for(h.runtime, lr.STATE_RUNNING, lr.STATE_ERROR)
        assert state["state"] == lr.STATE_RUNNING, state
        return h, srv

    def test_a_failed_start_still_closes_its_attest_server(self, tmp_path, linux, monkeypatch):
        asked: list[int] = []
        monkeypatch.setattr(lr, "_port_free", lambda port: asked.append(port) or False)
        with pytest.raises(AssertionError, match="already in use"):
            self._start(tmp_path, monkeypatch)
        assert asked
        [srv] = _OPEN_ATTEST_SERVERS
        _close_open_attest_servers()
        assert srv.srv.socket.fileno() == -1

    def _attested(self, srv) -> bool:
        from kiro_crew.decisions.capability import is_local_preset

        return is_local_preset(local_models.endpoint_for(srv.port), "english")

    def test_a_server_that_stops_answering_leaves_running_and_comes_back(
        self, tmp_path, free_port, linux, quick_probes, monkeypatch
    ):
        h, srv = self._start(tmp_path, monkeypatch)
        try:
            assert self._attested(srv)
            srv.mode = "hang"
            s = _wait_for(h.runtime, lr.STATE_STARTING)
            assert srv.hung >= lr.PROBE_MISSES
            assert s["error"] == "the model server stopped answering"
            assert not self._attested(srv), "the gate sends nothing to it"
            srv.mode = "ok"
            s = _wait_for(h.runtime, lr.STATE_RUNNING)
            assert s["error"] == ""
            assert self._attested(srv)
            assert len(h.spawns) == 1, "the same server came back; nothing restarted"
        finally:
            h.runtime.deactivate(wait=True)
            srv.close()

    def test_a_slow_server_that_answers_stays_running(
        self, tmp_path, free_port, linux, quick_probes, monkeypatch
    ):
        h, srv = self._start(tmp_path, monkeypatch, slow_secs=0.05)
        try:
            srv.mode = "slow"
            seen = srv.probes
            wait_until(lambda: srv.probes >= seen + 6, describe=lambda: "no probes")
            assert h.runtime.status()["state"] == lr.STATE_RUNNING
        finally:
            h.runtime.deactivate(wait=True)
            srv.close()

    def test_a_wedged_decision_is_seen_while_attest_still_answers(
        self, tmp_path, free_port, linux, quick_probes, monkeypatch
    ):
        h, srv = self._start(tmp_path, monkeypatch)
        try:
            srv.headers = {lr.BUSY_HEADER: "34000", lr.TYPICAL_HEADER: "3500"}
            seen = srv.probes
            wait_until(lambda: srv.probes >= seen + 4, describe=lambda: "no probes")
            assert h.runtime.status()["state"] == lr.STATE_RUNNING, "under 10 x 3.5 s"
            srv.headers = {lr.BUSY_HEADER: "36000", lr.TYPICAL_HEADER: "3500"}
            s = _wait_for(h.runtime, lr.STATE_STARTING)
            assert s["error"].startswith("a decision has run for 36 s")
            assert not self._attested(srv), "the gate sends nothing to it"
            srv.headers = {lr.BUSY_HEADER: "50000", lr.TYPICAL_HEADER: "3500"}
            wait_until(
                lambda: h.runtime.status()["error"].startswith("a decision has run for 50 s"),
                describe=lambda: h.runtime.status(),
            )
            srv.headers = {lr.BUSY_HEADER: "0", lr.TYPICAL_HEADER: "3500"}
            assert _wait_for(h.runtime, lr.STATE_RUNNING)["error"] == ""
            assert len(h.spawns) == 1
        finally:
            h.runtime.deactivate(wait=True)
            srv.close()

    def test_a_crash_while_silent_restarts_it(
        self, tmp_path, free_port, linux, quick_probes, monkeypatch
    ):
        h, srv = self._start(tmp_path, monkeypatch)
        try:
            srv.mode = "hang"
            _wait_for(h.runtime, lr.STATE_STARTING)
            h.procs[0]._exit(1)
            srv.mode = "ok"
            wait_until(lambda: len(h.spawns) == 2, describe=lambda: "no restart")
            _wait_for(h.runtime, lr.STATE_RUNNING)
        finally:
            h.runtime.deactivate(wait=True)
            srv.close()


def test_a_probe_wait_ends_at_its_deadline_however_long_each_sleep_runs(tmp_path, monkeypatch):
    from types import SimpleNamespace

    now = [0.0]

    def overrunning_sleep(seconds, stop):
        now[0] += seconds + 0.3
        return False

    monkeypatch.setattr(
        lr, "time", SimpleNamespace(monotonic=lambda: now[0], time=time.time, sleep=time.sleep)
    )
    runtime = lr.LocalModelRuntime(tmp_path, sleep=overrunning_sleep)
    run = lr._Run(model=_model(), port=0)
    proc = SimpleNamespace(poll=lambda: None)
    assert runtime._wait_exit(run, proc, 10.0) is False
    assert 10.0 <= now[0] <= 10.0 + 0.3 + 1e-6


class TestWatch:
    """The probe loop driven by a scripted probe: None is an unanswered probe."""

    def _start(self, tmp_path, monkeypatch, script):
        monkeypatch.setattr(lr, "PROBE_INTERVAL_SECS", 0)
        monkeypatch.setattr(lr, "PROBE_RETRY_SECS", 0)
        h = _Harness(tmp_path)
        answers = iter(script)
        h.states = []
        h.script_done = threading.Event()

        def probe(port, nonce):
            h.states.append(h.runtime.status()["state"])
            try:
                return next(answers)
            except StopIteration:
                h.script_done.set()
                return h.tail

        h.tail = lr.Attested(0.0, 1.0)
        h.runtime._probe = probe
        h.runtime.activate(_model(), 41030)
        _wait_for(h.runtime, lr.STATE_RUNNING)
        return h

    def test_a_good_probe_resets_the_miss_count(self, tmp_path, free_port, linux, monkeypatch):
        well = lr.Attested(0.0, 1.0)
        h = self._start(tmp_path, monkeypatch, [None, None, well, None, None, well])
        assert h.script_done.wait(default_timeout())
        assert set(h.states) == {lr.STATE_RUNNING}
        assert h.runtime.status()["state"] == lr.STATE_RUNNING

    def test_the_third_miss_in_a_row_marks_it_down(self, tmp_path, free_port, linux, monkeypatch):
        h = self._start(tmp_path, monkeypatch, [None, None, None])
        assert h.script_done.wait(default_timeout())
        assert h.states[:4] == [lr.STATE_RUNNING] * 3 + [lr.STATE_STARTING]

    def test_a_stop_while_marked_down_goes_idle_and_ends_the_worker(
        self, tmp_path, free_port, linux, monkeypatch
    ):
        h = self._start(tmp_path, monkeypatch, [])
        h.tail = None
        _wait_for(h.runtime, lr.STATE_STARTING)
        run = h.runtime._run
        h.runtime.deactivate(wait=True)
        assert h.runtime.status()["state"] == lr.STATE_IDLE
        assert not run.thread.is_alive()
        assert h.procs[0].poll() is not None

    def test_a_stopped_worker_keeps_the_preset_until_its_server_is_reaped(
        self, tmp_path, free_port, linux, monkeypatch
    ):
        h = self._start(tmp_path, monkeypatch, [])
        run = h.runtime._run
        run.stop.set()
        wait_until(h.procs[0].reaping.is_set, describe=lambda: "the worker never reaped")
        assert run.thread.is_alive(), "the server has not exited yet"
        assert h.runtime.remove(_model()) is False
        h.procs[0]._exit(0)
        run.thread.join(default_timeout())
        assert not run.thread.is_alive()


class TestWedged:
    @pytest.mark.parametrize(
        ("busy", "typical", "wedged"),
        [
            (None, None, False),
            (0.0, 3.0, False),
            (29.9, 0.5, False),
            (30.0, 0.5, True),
            (49.0, 5.0, False),
            (50.0, 5.0, True),
            (299.0, None, False),
            (300.0, None, True),
            (299.0, 120.0, False),
            (300.0, 120.0, True),
        ],
    )
    def test_a_decision_is_wedged_at_ten_times_its_typical_run_held_to_floor_and_ceiling(
        self, busy, typical, wedged
    ):
        assert bool(lr._wedged(lr.Attested(busy, typical))) is wedged

    def test_attest_reads_the_slot_headers_and_ignores_bad_ones(self, monkeypatch):
        class _Resp:
            status = 200

            def __init__(self, headers):
                self._headers = headers

            def read(self, _n):
                return b"nonce\n"

            def getheader(self, name):
                return self._headers.get(name)

        class _Conn:
            headers: dict = {}

            def __init__(self, *a, **k):
                pass

            def request(self, *a):
                pass

            def getresponse(self):
                return _Resp(_Conn.headers)

            def close(self):
                pass

        monkeypatch.setattr(lr.http.client, "HTTPConnection", _Conn)
        _Conn.headers = {lr.BUSY_HEADER: "1500", lr.TYPICAL_HEADER: "250"}
        assert lr.attest(1, "nonce") == lr.Attested(1.5, 0.25)
        _Conn.headers = {lr.BUSY_HEADER: "soon", lr.TYPICAL_HEADER: "-4"}
        assert lr.attest(1, "nonce") == lr.Attested(None, None)
        _Conn.headers = {lr.BUSY_HEADER: "9" * 400}
        assert lr.attest(1, "nonce") == lr.Attested(None, None)
        assert lr.attest(1, "other") is None


class TestStop:
    def test_deactivate_closes_the_servers_stdin_and_goes_idle(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path)
        h.runtime.activate(_model(), 41030)
        _wait_for(h.runtime, "running")
        h.runtime.deactivate(wait=True)
        (proc,) = h.procs
        assert proc.returncode == 0, "the launcher exited at end of input"
        assert proc.terminated is False, "no signal was needed"
        assert h.runtime.status()["state"] == "idle"

    def test_switching_presets_stops_the_first(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path)
        h.runtime.activate(_model(), 41031)
        _wait_for(h.runtime, "running")
        h.runtime.activate(_model(id="laya-2"), 41032)
        assert h.procs[0].poll() is not None
        assert h.runtime.status()["preset"] == "laya-2"
        h.runtime.deactivate(wait=True)

    def test_a_server_that_ignores_end_of_input_is_terminated(self):
        proc = _Proc()
        proc.close = lambda: None  # a launcher that does not watch stdin
        lr._terminate(proc)
        assert proc.terminated and proc.poll() is not None

    def test_remove_deletes_the_presets_directory_only(self, tmp_path):
        rt = lr.LocalModelRuntime(tmp_path)
        _RUNTIMES.append(rt)
        (tmp_path / "laya" / "env").mkdir(parents=True)
        (tmp_path / "plumb-4b").mkdir()
        assert rt.remove(_model()) is True
        assert not (tmp_path / "laya").exists() and (tmp_path / "plumb-4b").exists()

    def test_remove_also_frees_an_environment_under_models(self, tmp_path, monkeypatch):
        monkeypatch.setattr(lr, "data_home", lambda: tmp_path)
        rt = lr.LocalModelRuntime()
        _RUNTIMES.append(rt)
        stale = tmp_path / lr.STALE_WORK_SUBDIR / "laya" / "env"
        stale.mkdir(parents=True)
        (tmp_path / lr.STALE_WORK_SUBDIR / "plumb-4b").mkdir()
        assert rt.remove(_model()) is True
        assert not stale.parent.exists()
        assert (tmp_path / lr.STALE_WORK_SUBDIR / "plumb-4b").exists()

    def test_a_server_is_ready_only_once_it_echoes_this_launchs_secret(
        self, tmp_path, free_port, linux
    ):
        h = _Harness(tmp_path)
        nonces: list[str] = []
        h.runtime._health = lambda port, nonce: (nonces.append(nonce), False)[1]
        h.runtime.activate(_model(), 8102)
        _wait_for(h.runtime, lr.STATE_STARTING)
        wait_until(lambda: nonces, timeout=2, describe=lambda: "nonces not yet populated")
        # The probe carries the secret the server was launched with, and a listener
        # that does not echo it never reaches RUNNING.
        assert nonces and nonces[0] == h.spawn_env[0][lr.ATTEST_ENV]
        assert len(nonces[0]) >= 32
        assert h.runtime.status()["state"] == lr.STATE_STARTING
        h.runtime.deactivate(wait=True)

    def test_the_sandbox_profile_is_unlinked_once_the_server_is_reaped(
        self, tmp_path, free_port, linux
    ):
        h = _Harness(tmp_path)
        h.runtime.activate(_model(), 8102)
        _wait_for(h.runtime, lr.STATE_RUNNING)
        assert h.cleanups[0].exists(), "the launcher still needs its profile"
        h.runtime.deactivate(wait=True)
        assert not h.cleanups[0].exists()

    def test_a_stop_mid_download_abandons_it_and_frees_the_files(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path)
        rt = h.runtime
        outcome: list[object] = []

        def _stop_then_report(on_progress):
            rt.deactivate()
            # A worker still inside the transfer holds the files: remove refuses.
            outcome.append(rt.remove(_model()))
            try:
                on_progress(1, 2)
            except Exception as exc:  # what the downloader would catch
                outcome.append(type(exc).__name__)
                raise

        h.download_hook = _stop_then_report
        rt.activate(_model(), 8102)
        wait_until(lambda: len(outcome) >= 2, timeout=5, describe=lambda: f"outcome={outcome}")
        assert outcome == [False, "_Cancelled"]
        wait_until(
            lambda: rt.remove(_model()), timeout=5, describe=lambda: "model not yet removable"
        )
        assert not (tmp_path / "laya").exists(), "the worker let go and remove went through"
        assert h.commands == [] and h.spawns == [], "nothing ran after the stop"

    def test_a_replacement_worker_waits_for_the_previous_one(self, tmp_path, free_port, linux):
        h = _Harness(tmp_path)
        rt = h.runtime
        release = threading.Event()
        entered: list[int] = []

        def _slow(on_progress):
            entered.append(1)
            release.wait(5)

        h.download_hook = _slow
        rt.activate(_model(), 8102)
        wait_until(lambda: entered, timeout=5, describe=lambda: "download not yet started")
        rt.deactivate()
        rt.activate(_model(), 8102)
        time.sleep(0.3)
        # The first worker is still inside its (uninterruptible) step, so the second
        # has not touched the files: one download in flight, not two.
        assert len(entered) == 1
        release.set()
        _wait_for(rt, lr.STATE_RUNNING)
        rt.deactivate(wait=True)

    def test_the_log_tail_is_bounded_in_characters(self, tmp_path):
        rt = lr.LocalModelRuntime(tmp_path)
        _RUNTIMES.append(rt)
        log = rt.log_path(_model())
        log.parent.mkdir(parents=True)
        log.write_text("x" * 50_000 + "\n", encoding="utf-8")
        assert len(rt._log_tail(_model())) == lr._LOG_TAIL_CHARS

    def test_free_port_stays_in_a_band_above_the_default(self, monkeypatch):
        taken = {8102, 8103}
        monkeypatch.setattr(lr, "_port_free", lambda port: port not in taken)
        assert lr.free_port(8102) == 8104


class TestLaunchers:
    @pytest.mark.parametrize("m", local_models.LOCAL_MODELS, ids=lambda m: m.id)
    def test_every_launcher_binds_loopback_and_exits_at_end_of_input(self, m):
        source = (lr.SERVERS_DIR / m.launcher).read_text(encoding="utf-8")
        assert f'os.environ.pop("{lr.ATTEST_ENV}"' in source and f'"{lr.ATTEST_PATH}"' in source
        assert '"127.0.0.1"' in source
        assert "0.0.0.0" not in source
        assert "sys.stdin.buffer.read()" in source and "os._exit(0)" in source
        assert 'HF_HUB_OFFLINE", "1"' in source, "the weights are local; nothing is fetched"


class TestResume:
    def _config(self, monkeypatch, endpoint, model):
        from types import SimpleNamespace

        cfg = SimpleNamespace(
            decisions=SimpleNamespace(provider=SimpleNamespace(endpoint=endpoint, model=model))
        )
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)
        monkeypatch.setattr("kiro_crew.decisions.gate.configured_endpoint", lambda c=None: endpoint)

    def _fake(self, monkeypatch):
        calls: list[tuple] = []

        class _RT:
            def activate(self, m, port):
                calls.append((m.id, port))

        monkeypatch.setattr(lr, "get_runtime", lambda: _RT())
        return calls

    def test_the_configured_preset_is_started_on_its_port(self, monkeypatch):
        self._config(monkeypatch, local_models.endpoint_for(40777), "english")
        monkeypatch.setattr(
            "kiro_crew.decisions.capability.is_decisions_denied", lambda *a, **k: False
        )
        calls = self._fake(monkeypatch)
        assert lr.resume_configured() == "laya"
        assert calls == [("laya", 40777)]

    def test_hosted_jev_starts_nothing(self, monkeypatch):
        from kiro_crew.config.sections import (
            DECISION_PROVIDER_ENDPOINT_DEFAULT,
            DECISION_PROVIDER_MODEL_DEFAULT,
        )

        self._config(
            monkeypatch, DECISION_PROVIDER_ENDPOINT_DEFAULT, DECISION_PROVIDER_MODEL_DEFAULT
        )
        calls = self._fake(monkeypatch)
        assert lr.resume_configured() == "" and calls == []

    def test_a_fleet_that_withdrew_local_models_starts_nothing(self, monkeypatch):
        self._config(monkeypatch, local_models.endpoint_for(40777), "english")
        monkeypatch.setattr(
            "kiro_crew.decisions.capability.is_decisions_denied", lambda *a, **k: True
        )
        calls = self._fake(monkeypatch)
        assert lr.resume_configured() == "" and calls == []


class TestHealthProbe:
    """The real probe against a real loopback listener: the secret decides."""

    def _serve(self, body: bytes):
        from http.server import BaseHTTPRequestHandler

        class _H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = LoopbackHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    @pytest.mark.parametrize(("body", "ok"), [(b"s3cret", True), (b"other", False), (b"", False)])
    def test_only_the_launchs_own_secret_attests(self, body, ok):
        srv = self._serve(body)
        try:
            assert lr._health_ok(srv.server_address[1], "s3cret") is ok
        finally:
            srv.shutdown()
            srv.server_close()


class TestSandboxedSeams:
    """The default spawn seams, with the sandbox and the process launch faked."""

    def _fake_sandbox(self, monkeypatch, tmp_path):
        profile = tmp_path / "profile.sb"
        profile.write_text("", encoding="utf-8")
        seen: dict = {}

        def _wrap(argv, mode="standard", **kw):
            seen["mode"] = mode
            seen["kw"] = kw
            return ["sandbox", *argv], {"PATH": "/usr/bin"}, str(profile)

        monkeypatch.setattr(lr, "sandboxed_spawn_argv", _wrap)
        return profile, seen

    def test_run_is_strict_scrubbed_and_cleans_up(self, monkeypatch, tmp_path):
        profile, seen = self._fake_sandbox(monkeypatch, tmp_path)
        calls: list = []

        class _P:
            returncode = 0

            def communicate(self, timeout=None):
                return "ok", None

        def _run(argv, **kw):
            calls.append((argv, kw["env"]))
            return _P()

        monkeypatch.setattr(lr, "popen_limited", _run)
        assert lr._sandboxed_run(["uv", "venv"], 5, tmp_path) == (0, "ok")
        assert calls[0][0] == ["sandbox", "uv", "venv"]
        assert seen["mode"] == "strict" and seen["kw"]["strip_python_env"] is True
        assert not profile.exists()

    @pytest.mark.parametrize("posix", [True, False])
    def test_a_timeout_kills_the_handle_when_no_tree_stop_works(self, monkeypatch, tmp_path, posix):
        """A tree stop that raises (POSIX), or none (Windows), leaves ``kill``.

        The installer here outlives the kill, so its output stays open past the
        grace: the run still ends.
        """
        import subprocess

        self._fake_sandbox(monkeypatch, tmp_path)
        tree_stops: list = []

        def _tree_stop(proc):
            tree_stops.append(proc)
            raise OSError("no process table")

        monkeypatch.setattr(lr.platform_compat, "IS_POSIX", posix)
        monkeypatch.setattr(lr.platform_compat, "terminate_popen_tree_pinned", _tree_stop)
        procs: list = []
        waits: list = []

        class _P:
            returncode = None
            killed = False

            def communicate(self, timeout=None):
                waits.append(timeout)
                raise subprocess.TimeoutExpired("uv", timeout)

            def kill(self):
                self.killed = True

        monkeypatch.setattr(lr, "RUN_POLL_SECS", 0.01)

        def _run(argv, **kw):
            procs.append(_P())
            return procs[-1]

        monkeypatch.setattr(lr, "popen_limited", _run)
        code, out = lr._sandboxed_run(["/x/uv", "pip"], 0, tmp_path)
        assert code == 1 and "timed out after 0s" in out
        assert procs[0].killed and tree_stops == (procs if posix else [])
        assert waits == [lr.RUN_POLL_SECS, lr.STOP_GRACE_SECS]

    def test_spawn_adds_the_secret_after_the_scrub_and_returns_the_profile(
        self, monkeypatch, tmp_path
    ):
        profile, _ = self._fake_sandbox(monkeypatch, tmp_path)
        got: dict = {}

        def _popen(argv, **kw):
            got.update(kw, argv=argv)
            return "proc"

        monkeypatch.setattr(lr, "popen_limited", _popen)
        proc, cleanup = lr._sandboxed_spawn(
            ["python", "l.py"], tmp_path / "m" / "server.log", tmp_path, {lr.ATTEST_ENV: "n"}
        )
        assert proc == "proc" and cleanup == str(profile) and profile.exists()
        assert got["env"] == {"PATH": "/usr/bin", lr.ATTEST_ENV: "n"}
        assert got["argv"] == ["sandbox", "python", "l.py"]

    def test_a_spawn_that_fails_unlinks_the_profile(self, monkeypatch, tmp_path):
        profile, _ = self._fake_sandbox(monkeypatch, tmp_path)

        def _popen(argv, **kw):
            raise OSError("no such file")

        monkeypatch.setattr(lr, "popen_limited", _popen)
        with pytest.raises(OSError):
            lr._sandboxed_spawn(["python"], tmp_path / "server.log", tmp_path, {})
        assert not profile.exists()


#: The Linux sandbox launcher's shape: it forks the command and only waits for it.
_LAUNCHER = ["/bin/sh", "-c", '"$@" & wait $!', "launcher"]
#: An installer in its working directory: it writes to ``log`` whatever the test
#: feeds it. Shell builtins only, so no search path decides whether it runs.
_INSTALLER = [
    "/bin/sh",
    "-c",
    'echo $$ > pid; while read -r x; do echo "$x"; done < feed >> log',
]


def _set_child_subreaper(on: bool) -> None:
    """Make this process the reaper of its subtree's orphans (Linux), or stop being it."""
    pr_set_child_subreaper = 36
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(pr_set_child_subreaper, int(on), 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER)")


class TestInstallStop:
    def test_a_stop_ends_a_running_install(self, tmp_path, monkeypatch):
        """A deactivation mid-install kills the installer instead of waiting it out.

        The stop is set from inside the first poll of the running installer, and
        the installer's own ``communicate`` and the first signal to it (SIGTERM on
        POSIX, ``kill`` on Windows) are recorded: the next collect from it must
        follow a signal and be bounded by the stop grace. A further
        poll of a live installer after the stop, or an unbounded wait on it, is
        refused on the spot.
        """
        import sys

        monkeypatch.setattr(
            lr, "sandboxed_spawn_argv", lambda argv, **kw: (list(argv), dict(os.environ), None)
        )
        monkeypatch.setattr(lr, "STOP_GRACE_SECS", 5)
        stop = threading.Event()
        events: list = []
        procs: list = []
        real_popen = lr.popen_limited

        def _popen(*args, **kwargs):
            proc = real_popen(*args, **kwargs)
            real_communicate, real_kill = proc.communicate, proc.kill
            real_terminate = proc.terminate

            def communicate(*c_args, timeout=None, **c_kwargs):
                signalled = ("signal",) in events
                events.append(("communicate", timeout))
                if not signalled and (timeout is None or stop.is_set()):
                    real_kill()  # the refusal leaves no installer behind
                    raise AssertionError(f"waited on the installer after the stop: {events}")
                stop.set()
                return real_communicate(*c_args, timeout=timeout, **c_kwargs)

            def signalling(send):
                def _send():
                    if ("signal",) not in events:
                        events.append(("signal",))
                    send()

                return _send

            proc.communicate = communicate
            proc.kill, proc.terminate = signalling(real_kill), signalling(real_terminate)
            procs.append(proc)
            return proc

        monkeypatch.setattr(lr, "popen_limited", _popen)
        code, out = lr._sandboxed_run(
            [sys.executable, "-c", "import time; time.sleep(60)"], 120, tmp_path, stop=stop
        )
        assert code != 0 and "stopped" in out
        assert events == [
            ("communicate", lr.RUN_POLL_SECS),
            ("signal",),
            ("communicate", 5),
        ], events
        assert len(procs) == 1 and procs[0].returncode is not None, "the installer was not reaped"

    @pytest.mark.skipif(sys.platform != "linux", reason="the forking launcher is Linux's")
    @pytest.mark.parametrize("ending", ["stopped", "timed out"])
    def test_no_installer_writes_on_behind_its_launcher(self, tmp_path, monkeypatch, ending):
        """The launcher only waits for the installer, so ending it alone is no stop.

        This process is the subreaper of its orphans and collects the installer as
        soon as it ends, so no zombie depends on what init the host runs.
        """
        import subprocess

        # An eighth of the runner's timeout, so a step that hangs fails by name first.
        step_secs = default_timeout() / 4
        log, feed = tmp_path / "log", tmp_path / "feed"
        os.mkfifo(feed)
        # The first end reads and writes, so no open of the feed ever waits.
        feeds = [os.open(feed, os.O_RDWR), os.open(feed, os.O_WRONLY)]
        procs: list = []
        reapers: list = []
        give_up = threading.Event()

        def _collect(pid):
            while not give_up.wait(DEFAULT_INTERVAL_SECS):
                try:
                    if os.waitpid(pid, os.WNOHANG)[0] == pid:
                        return
                except ChildProcessError:
                    continue  # still the launcher's child

        def _group_collected():
            # The launcher's own group, so nothing but this test's orphans is reaped.
            try:
                while os.waitpid(-procs[0].pid, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                return True
            return False

        def _popen(argv, **kwargs):
            proc = subprocess.Popen(argv, cwd=tmp_path, start_new_session=True, **kwargs)
            procs.append(proc)
            os.write(feeds[1], b"one\n")
            wait_until(lambda: log.read_bytes() == b"one\n", ignoring=(FileNotFoundError,))
            os.close(feeds.pop(0))  # the installer is now the feed's only reader
            pid = int((tmp_path / "pid").read_text(encoding="utf-8"))
            reapers.append(threading.Thread(target=_collect, args=(pid,), daemon=True))
            reapers[0].start()
            return proc

        monkeypatch.setattr(
            lr, "sandboxed_spawn_argv", lambda argv, **kw: ([*_LAUNCHER, *argv], {}, None)
        )
        monkeypatch.setattr(lr, "popen_limited", _popen)
        stop = threading.Event()
        if ending == "stopped":
            stop.set()
        _set_child_subreaper(True)
        try:
            limit = step_secs if ending == "stopped" else 0
            code, out = lr._sandboxed_run(_INSTALLER, limit, tmp_path, stop=stop)
            assert code == 1 and ending in out
            # Nothing has the feed open any more, so nothing can write to the log.
            with pytest.raises(BrokenPipeError):
                os.write(feeds[0], b"two\n")
            assert log.read_bytes() == b"one\n"
        finally:
            try:
                for fd in feeds:
                    os.close(fd)  # ends an installer the stop did not reach
                give_up.set()
                for reaper in reapers:
                    reaper.join(timeout=step_secs)
                    assert not reaper.is_alive(), "the reaper thread did not stop"
                for proc in procs:
                    if proc.returncode is None:  # unreaped, so its group is still its own
                        with contextlib.suppress(ProcessLookupError, PermissionError):
                            os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=step_secs)
                    wait_until(_group_collected)
            finally:
                _set_child_subreaper(False)

    def test_an_install_without_a_stop_still_returns_its_output(self, tmp_path, monkeypatch):
        import sys

        monkeypatch.setattr(
            lr, "sandboxed_spawn_argv", lambda argv, **kw: (list(argv), dict(os.environ), None)
        )
        code, out = lr._sandboxed_run([sys.executable, "-c", "print('ok')"], 60, tmp_path)
        assert (code, out) == (0, "ok")


class TestTheWorkRootSurvivesTheRealSandboxGuards:
    """``work_root()`` must be a directory the runtime's own spawns can write.

    Nothing is monkeypatched at the spawn seam here: the sandbox's own profile
    builders are called, so the guard sets are the ones a real spawn is validated
    against. A unit test that fakes ``sandboxed_spawn_argv`` cannot see this: a
    work root under ``models`` would pass it and still give uv and the model
    server a read-only directory on a real host, because ``models`` is a READONLY
    crew-home leaf and ``extra_writable_dirs`` may only punch through the ``run``
    seal.
    """

    def _relocated_home(self, monkeypatch, tmp_path) -> Path:
        """One data home for both the runtime's paths and the sandbox's seals."""
        home = tmp_path / "crew-home"
        home.mkdir()
        monkeypatch.setattr(lr, "data_home", lambda: home)
        monkeypatch.setattr(sandbox, "config_dir", lambda: home)
        return home

    @pytest.mark.skipif(sys.platform == "win32", reason="the namespace plan reads POSIX ids")
    def test_the_decision_work_root_is_writable_under_the_real_launcher_guards(
        self, monkeypatch, tmp_path
    ):
        home = self._relocated_home(monkeypatch, tmp_path)
        own = lr.work_root() / _LAYA.id
        own.mkdir(parents=True)

        approved = sandbox._spawn_plan(
            sandbox_plan.BACKEND_NAMESPACE, "strict", extra_writable_dirs=(str(own),)
        ).writable

        # Fails on any work root outside ``run``: the carve-out may punch through
        # the runtime parent's seal and no other, so the validator skips a
        # candidate it cannot place there and the directory stays read-only.
        assert os.path.normpath(str(own)) in approved
        assert str(own).startswith(str(home / "run") + os.sep)

    @pytest.mark.skipif(sys.platform == "win32", reason="the namespace plan reads POSIX ids")
    def test_a_work_root_under_the_models_seal_would_not_be(self, monkeypatch, tmp_path):
        """The negative control for the test above: a work root under ``models``.

        ``models`` is outside every carveable runtime parent, so the validator
        skips the candidate and the spawn keeps the seal -- an ``EROFS`` the
        runtime reports as a failed install, not as a sandbox refusal.
        """
        self._relocated_home(monkeypatch, tmp_path)
        monkeypatch.setattr(lr, "WORK_SUBDIR", Path("models") / "decisions")
        own = lr.work_root() / _LAYA.id
        own.mkdir(parents=True)

        approved = sandbox._spawn_plan(
            sandbox_plan.BACKEND_NAMESPACE, "strict", extra_writable_dirs=(str(own),)
        ).writable

        assert os.path.normpath(str(own)) not in approved

    def test_both_call_sites_pass_the_dir_as_a_writable_carveout(self):
        """``extra_private_dirs`` is the wrong parameter here and must not return.

        A private window opens only inside a HIDDEN tree; ``run`` is sealed
        READONLY and visible, so the private form is silently inert there.
        """
        import inspect

        for fn in (lr._sandboxed_run, lr._sandboxed_spawn):
            src = inspect.getsource(fn)
            assert "extra_writable_dirs=(str(own_dir),)" in src, fn.__name__
            assert "extra_private_dirs" not in src, fn.__name__

    def test_the_spawn_creates_the_dir_before_it_is_validated(self):
        """The validator refuses a candidate that is not an existing real
        directory, so the ``mkdir`` must precede the wrap call."""
        import inspect

        src = inspect.getsource(lr._sandboxed_spawn)
        assert src.index("log_path.parent.mkdir(") < src.index("sandboxed_spawn_argv(")

    def test_the_run_artifact_sweep_cannot_reclaim_the_work_root(self):
        """``<data home>/run`` is swept for stale launcher and gate artifacts.

        The sweep matches a prefix AND a suffix from a fixed family table, so a
        ``decisions`` directory is never a candidate. Pinned because the work root
        now lives in that swept directory.
        """
        families = sandbox._RUN_DIR_ARTIFACTS
        entry = str(lr.WORK_SUBDIR).split(os.sep)[-1]
        assert entry == "decisions"
        assert not any(entry.startswith(prefix) for prefix in families)
