"""A staged start as a process: the page and the chats first, then READY, then a stop that
leaves nothing.

Each test runs a real ``kirocrew gateway`` in a child with a home of its own. There is no
boot image in a checkout, so the child says itself in which order the rest is imported: what
a saved chat takes, and then nothing until the test lets it go on. What is asked before that
is asked of the first stage for sure.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from first_stage_helpers import BUILD, SHELL, is_bound
from restore_window_helpers import write_chat
from spawn_test_helpers import unblocked_signals
from test_mcp_slim_entry import SRC

from kiro_crew import platform_compat
from kiro_crew.kept_grants import USER_STOP_FILE, kept_dir
from kiro_crew.testing.fake_kas_engine import fake_kas_engine_env
from kiro_crew.testing.harness import READY_PREFIX, harness_environment, parse_ready_line
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = [pytest.mark.xdist_group(name="staged_start_process"), pytest.mark.timeout(300)]

OPEN, OTHER = "chat-1-1700000001", "chat-2-1700000002"

_CHILD = """
import pathlib, sys

go_on, dist = map(pathlib.Path, sys.argv[1:])
from kiro_crew import boot_image


def the_rest():
    yield "kiro_crew.dashboard.first_stage_chat"
    while not go_on.exists():
        yield "sys"  # loaded, so this only gives the loop its turns
    yield from ("kiro_crew.cli_server", "kiro_crew.slack.gateway", "kiro_crew.dashboard.server")


boot_image.knows_the_order = lambda: True
boot_image.modules_until_ready = the_rest
from kiro_crew.dashboard import page_files

exec(FIRST)
page_files._DIST_DIR, page_files._DIST_INDEX = dist, dist / "index.html"
sys.argv = "kirocrew gateway --port auto --json-ready --no-open --no-tunnel --no-crons".split()
from kiro_crew.gateway_entry import slim_gateway

slim_gateway(sys.argv[1:])()
"""


class _Gateway:
    """The child, and a client on its listener. *first* runs in it ahead of the start."""

    def __init__(self, top: Path, first: str = "") -> None:
        self.home, self.go_on = top / "home", top / "go-on"
        # Apart: each stream is written by a thread of its own (``console_streams``), so in
        # one file a log record can land between a printed line and its newline.
        self.said, self.logged = top / "out.txt", top / "err.txt"
        self.dist = dist = top / "dist"
        for name, text in BUILD.items():
            (dist / name).parent.mkdir(parents=True, exist_ok=True)
            (dist / name).write_text(text, encoding="utf-8")
        self.home.mkdir()
        for key in (OPEN, OTHER):
            write_chat(self.home, key)
        registry = {"keys": [OPEN, OTHER], "focus": OPEN, "visible": [OPEN]}
        (self.home / "open_slots.json").write_text(json.dumps(registry), encoding="utf-8")
        env = harness_environment(self.home, Path(SRC))
        env.update(fake_kas_engine_env(top / "engine"), HOME=str(top), USERPROFILE=str(top))
        self.out, self.err = self.said.open("wb"), self.logged.open("wb")
        with unblocked_signals():
            self.process = subprocess.Popen(
                [sys.executable, "-c", f"FIRST = {first!r}\n{_CHILD}", str(self.go_on), str(dist)],
                env=env,
                cwd=str(top),
                stdin=subprocess.DEVNULL,
                stdout=self.out,
                stderr=self.err,
            )
        try:
            self.port, self.secret = self._published()
        except BaseException:
            self.close()  # nobody else has the child yet
            raise

    def _published(self) -> tuple[int, str]:
        def found() -> Any:
            assert self.process.poll() is None, self.output()[-4000:]
            for path in (self.home / "run").glob("gateway-*.secret"):
                port, secret = path.stem.rpartition("-")[2], path.read_text("utf-8").strip()
                if port.isdigit() and secret:
                    return int(port), secret
            return None

        return wait_until(found, describe=self.output, ignoring=(OSError,))

    def output(self) -> str:
        """What the child printed, then what it logged."""
        return "".join(
            path.read_text(encoding="utf-8", errors="replace") for path in (self.said, self.logged)
        )

    def ready(self) -> dict[str, Any] | None:
        """The ready line's payload, once all of the line is printed."""
        printed = self.said.read_text(encoding="utf-8", errors="replace")
        for line in printed.splitlines(keepends=True):
            if line.startswith(READY_PREFIX) and line.endswith("\n"):
                return parse_ready_line(line)
        return None

    def ask(self, path: str, *, method: str = "GET", **headers: str) -> tuple[int, Any, bytes]:
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=FALLBACK_TIMEOUT_SECS
        )
        try:
            named = {name.replace("_", "-"): value for name, value in headers.items()}
            connection.request(method, path, headers={"Host": f"localhost:{self.port}", **named})
            answer = connection.getresponse()
            return answer.status, answer.headers, answer.read()
        finally:
            connection.close()

    def signed_in(self) -> str:
        """A browser's cookie, by way of the desktop app's mint and its link."""
        _, _, minted = self.ask("/api/token/local", X_Local_Secret=self.secret)
        _, headers, _ = self.ask("/?token=" + json.loads(minted)["token"])
        return "; ".join(c.partition(";")[0] for c in headers.get_all("Set-Cookie"))

    def stop(self) -> int:
        status, _, _ = self.ask("/api/shutdown", method="POST", X_Local_Secret=self.secret)
        assert status == 200
        return self.process.wait(timeout=FALLBACK_TIMEOUT_SECS)

    def close(self) -> None:
        if self.process.poll() is None:
            with contextlib.suppress(OSError):
                platform_compat.kill_process_tree(self.process.pid, platform_compat.SIGKILL)
            self.process.kill()
            self.process.wait(timeout=FALLBACK_TIMEOUT_SECS)
        self.out.close()
        self.err.close()


@pytest.fixture
def gateway(tmp_path: Path) -> Iterator[_Gateway]:
    started = _Gateway(tmp_path)
    try:
        yield started
    finally:
        started.close()


@pytest.fixture
def started(tmp_path: Path) -> Iterator[Callable[[str], _Gateway]]:
    """Starts a gateway that is given something to run first."""
    made: list[_Gateway] = []

    def _start(first: str) -> _Gateway:
        made.append(_Gateway(tmp_path, first))
        return made[-1]

    yield _start
    for gateway in made:
        gateway.close()


def _page_of(key: str) -> str:
    return f"/api/chat/slots/{key}?limit=100&cursor=1&page_bytes=1&prompt_above=1"


def _nothing_is_left(gateway: _Gateway) -> None:
    assert not is_bound(gateway.port)
    assert list((gateway.home / "run").glob(f"gateway-{gateway.port}*.secret")) == []


def test_the_page_comes_first_and_the_gateway_takes_over(gateway: _Gateway) -> None:
    cookie = gateway.signed_in()
    status, _, page = gateway.ask("/")
    assert (status, page) == (200, SHELL.encode())
    status, headers, _ = gateway.ask("/api/chat/short-list", Cookie=cookie)
    assert (status, headers["X-Crew-Start"]) == (200, "1")
    assert gateway.ask("/api/ready")[0] == 503
    # The chat that was open, and one a person clicks, while nothing else is loaded.
    pages = {key: gateway.ask(_page_of(key), Cookie=cookie) for key in (OPEN, OTHER)}
    assert [(status, json.loads(body)["total"]) for status, _, body in pages.values()] == [
        (200, 2),
        (200, 2),
    ]
    assert "KIROCREW_READY" not in gateway.output()

    # Asked of the start, answered by the gateway.
    waited: list[int] = []
    waits = threading.Thread(
        target=lambda: waited.append(gateway.ask("/api/chat/slots", Cookie=cookie)[0])
    )
    waits.start()
    gateway.go_on.touch()
    ready = wait_until(gateway.ready, describe=lambda: gateway.output()[-4000:])
    waits.join(timeout=FALLBACK_TIMEOUT_SECS)
    assert waited == [200]
    assert ready["port"] == gateway.port
    assert gateway.ask("/api/ready")[0] == 200
    status, headers, _ = gateway.ask("/api/chat/short-list", Cookie=cookie)
    assert (status, headers.get("X-Crew-Start")) == (200, None)
    for key, (_, before, _body) in pages.items():
        tag = {"If_None_Match": before["ETag"], "Cookie": cookie}
        assert gateway.ask(_page_of(key), **tag)[0] == 304
    assert gateway.stop() == 0
    _nothing_is_left(gateway)
    # Both are open at the next start too.
    registry = json.loads((gateway.home / "open_slots.json").read_text(encoding="utf-8"))
    assert sorted(registry["keys"]) == [OPEN, OTHER]


def test_a_stop_before_the_rest_is_loaded_ends_the_process(gateway: _Gateway) -> None:
    assert gateway.stop() == 0
    assert "KIROCREW_READY" not in gateway.output()
    _nothing_is_left(gateway)


@pytest.mark.skipif(sys.platform == "win32", reason="no signal reaches one Windows process alone")
@pytest.mark.parametrize("name", ["SIGINT", "SIGHUP"])
def test_ctrl_c_and_a_closed_terminal_leave_nothing_behind(gateway: _Gateway, name: str) -> None:
    """The first is the person's own stop, so the modes they gave a chat end with it."""
    gateway.process.send_signal(getattr(signal, name))
    assert gateway.process.wait(timeout=FALLBACK_TIMEOUT_SECS) == 0, gateway.output()[-4000:]
    _nothing_is_left(gateway)
    assert (kept_dir(gateway.home) / USER_STOP_FILE).exists() is (name == "SIGINT")


#: A worker thread that never comes back, as one on a disk that is away.
_BLOCKED_THREAD = """
import threading
from kiro_crew.dashboard import first_stage_list

first_stage_list.read = lambda: threading.Event().wait()
"""


def test_a_stop_waits_for_no_worker_thread(started: Callable[[str], _Gateway]) -> None:
    gateway = started(_BLOCKED_THREAD)
    assert gateway.stop() == 0
    _nothing_is_left(gateway)


def test_a_stop_waits_for_no_client_that_does_not_read(
    started: Callable[[str], _Gateway],
) -> None:
    gateway = started(
        "from kiro_crew import gateway_shutdown_budget as budget\n"
        "budget.GRACEFUL_SHUTDOWN_SECS = 1\n"
    )
    # More than the buffers of both ends hold, so the answer is never all sent.
    with (gateway.dist / "assets" / "big-1a2b3c4d.js").open("wb") as big:
        big.truncate(256 * 1024 * 1024)
    address = ("127.0.0.1", gateway.port)
    with socket.create_connection(address, timeout=FALLBACK_TIMEOUT_SECS) as unread:
        host = f"localhost:{gateway.port}"
        unread.sendall(f"GET /assets/big-1a2b3c4d.js HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        assert unread.recv(12) == b"HTTP/1.1 200"
        assert gateway.stop() == 0
    _nothing_is_left(gateway)


def test_a_start_that_fails_behind_the_page_says_why_and_ends(
    started: Callable[[str], _Gateway],
) -> None:
    gateway = started(
        _BLOCKED_THREAD
        + "import sys\n"
        + "sys.modules['kiro_crew.cli_server'] = None  # as with a file of the package gone\n"
    )
    gateway.go_on.touch()
    assert gateway.process.wait(timeout=FALLBACK_TIMEOUT_SECS) == 1
    assert "ModuleNotFoundError" in gateway.output()
    _nothing_is_left(gateway)
