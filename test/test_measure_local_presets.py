from __future__ import annotations

import http.server
import importlib.util
import io
import socket
import socketserver
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "measure_local_presets.py"


@pytest.fixture(scope="module")
def measure() -> Iterator[ModuleType]:
    spec = importlib.util.spec_from_file_location("measure_local_presets", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def test_every_point_is_built_by_the_code_that_sends_it(measure: ModuleType) -> None:
    bodies = measure.requests_for("m")

    expected = {
        "model.route": len(measure.ROUTE_MESSAGES),
        "skills.select": len(measure.MENU_MESSAGES),
        "memory.recall": len(measure.RECALL_CASES),
        "message.steer": len(measure.STEER_MESSAGES),
        "browser.step pick": len(measure.PICKS),
        "browser.step verify": len(measure.VERIFIES),
    }
    assert all(expected.values()), expected
    assert Counter(point for point, _ in bodies) == expected
    for point, body in bodies:
        assert body["model"] == "m", point
        assert body["state"] and body["questions"], point


def test_a_run_off_linux_stops_before_it_starts_a_server(
    measure: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_server(*args: object, **kwargs: object) -> None:
        raise AssertionError("a server was started")

    monkeypatch.setattr(measure.sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "Popen", no_server)
    monkeypatch.setattr(
        measure.sys, "argv", ["measure", "laya", "--python", "py", "--weights", "w"]
    )

    assert measure.main() == 2


_NONCE = "nonce-of-this-launch"


class _Server(http.server.ThreadingHTTPServer):
    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class _Answer(http.server.BaseHTTPRequestHandler):
    def _reply(self) -> None:
        body = _NONCE.encode() if self.path == "/kirocrew-attest" else b'{"ok": true}'
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _reply

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length", "0")))
        self._reply()

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def launcher_port() -> Iterator[int]:
    server = _Server(("127.0.0.1", 0), _Answer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(FALLBACK_TIMEOUT_SECS)


def test_a_proxy_in_the_environment_does_not_carry_the_launcher_requests(
    measure: ModuleType, monkeypatch: pytest.MonkeyPatch, launcher_port: int
) -> None:
    monkeypatch.setattr(measure, "HEALTH_WAIT_S", FALLBACK_TIMEOUT_SECS)
    running = SimpleNamespace(poll=lambda: None)
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        proxy = f"http://127.0.0.1:{closed.getsockname()[1]}"
        for name in ("http_proxy", "HTTP_PROXY"):
            monkeypatch.setenv(name, proxy)
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)

        assert measure._wait_up(running, launcher_port, _NONCE) is True
        status, _secs = measure._send(f"http://127.0.0.1:{launcher_port}/answer", {"q": 1})
        assert status == 200


def test_each_run_writes_its_own_server_log(
    measure: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    nonces: list[str] = []

    class ExitedLauncher:
        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            nonces.append(kwargs["env"][measure.local_runtime.ATTEST_ENV])
            self.pid = UNALLOCATABLE_PID
            self.stdin = io.BytesIO()
            kwargs["stdout"].write(b"launcher failed\n")

        def poll(self) -> int:
            return 1

        def wait(self, timeout: float | None = None) -> int:
            return 1

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(measure.sys, "platform", "linux")
    monkeypatch.setattr(
        measure,
        "subprocess",
        SimpleNamespace(
            Popen=ExitedLauncher,
            PIPE=subprocess.PIPE,
            STDOUT=subprocess.STDOUT,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    monkeypatch.setattr(
        measure.sys, "argv", ["measure", "laya", "--python", "py", "--weights", "w"]
    )

    assert measure.main() == 1
    assert measure.main() == 1

    logs = sorted(tmp_path.glob("measure-laya-*.server.log"))
    assert len(logs) == 2
    err = capsys.readouterr().err.splitlines()
    for prefix in ("server log: ", "the server did not come up; see "):
        named = [Path(line.rsplit(" ", 1)[-1]).name for line in err if line.startswith(prefix)]
        assert sorted(named) == [log.name for log in logs], prefix
    for log in logs:
        assert log.read_bytes() == b"launcher failed\n"
    assert len(set(nonces)) == 2 and all(nonces)


def test_a_server_that_does_not_answer_the_launch_nonce_is_not_taken_as_up(
    measure: ModuleType, launcher_port: int
) -> None:
    states = iter([None, 1])
    running = SimpleNamespace(poll=lambda: next(states))

    assert measure._wait_up(running, launcher_port, "another-launch") is False
    assert next(states, "drained") == "drained"
