"""A relayed server answers its first two requests from the package's ``__init__``.

``kiro_crew.mcp_relay_first`` asks the gateway as ``mcp_listing_relay.fetch_listing``
does and answers with the bytes the entry's relay writes, before ``asyncio`` and the
platform facade load; then the server waits in ``mcp_light_wait`` and boots on its first
real request. What is held here: the names it repeats are its owners'; it reads the
gateway credential ``read_local_secret`` reads; a real ``python -m kiro_crew`` server
answers both requests, in either framing, from the gateway's list and with that path's
request, then answers a ping light and boots for a request; a gateway with no list
leaves the server to its entry, which answers as it always has.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_mcp_listing_import_budget import _LoopbackServer
from test_mcp_slim_entry import _child_env

from kiro_crew import agent_ipc_wire, mcp_entry
from kiro_crew import mcp_listing_relay as relay
from kiro_crew import mcp_relay_first
from kiro_crew.config.loader_locations import read_local_secret
from kiro_crew.instances import run_marker
from kiro_crew.platform import tree_liveness
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

linux_only = pytest.mark.skipif(
    sys.platform != "linux" or getattr(os, "geteuid", lambda: 0)() == 0,
    reason="the relay-first path requires a non-root Linux process",
)
#: Interpreter cold starts on one worker, beside one module-scoped gateway.
pytestmark = pytest.mark.xdist_group(name="mcp_relay_first")


def test_the_repeated_names_are_their_owners() -> None:
    assert mcp_relay_first.COMMANDS == frozenset(mcp_entry.EARLY_ANSWERS)
    assert mcp_relay_first.PICKUP_ENV == agent_ipc_wire.PICKUP_ENV
    assert mcp_relay_first.TREE_MARKER == tree_liveness.TREE_MARKER
    assert mcp_relay_first.LIVENESS_LOCK == tree_liveness.LIVENESS_LOCK
    families = run_marker._LOOPBACK_FAMILY_BINDS
    assert mcp_relay_first._FAMILY_BINDS == {"127.0.0.1": families["v4"], "::1": families["v6"]}
    assert run_marker._dial_families("127.0.0.1") == ("v4",)
    assert run_marker._dial_families("::1") == ("v6",)


@pytest.mark.parametrize(
    ("bound_host", "bound_port", "port"),
    [
        ("::1", "4321", 4321),
        ("::1", "4322", 4321),
        ("0.0.0.0", "4321", 4321),
        ("", "", 4321),
        ("::1", "", 4321),
    ],
)
def test_it_dials_the_host_loopback_dial_host_names(
    bound_host: str, bound_port: str, port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.loopback_http import loopback_dial_host

    monkeypatch.setenv("KIROCREW_BOUND_HOST", bound_host)
    monkeypatch.setenv("KIROCREW_BOUND_PORT", bound_port)
    assert mcp_relay_first.dial_host(port) == loopback_dial_host(port)


#: name -> the files a data home holds: (path under the home, contents).
_HOMES: dict[str, list[tuple[str, str]]] = {
    "nothing": [],
    "shared only": [(".local_secret", "shared\n")],
    "port entry": [(".local_secret", "shared"), ("run/gateway-{port}.secret", "port")],
    "v4 listener": [
        ("run/gateway-{port}.secret", "port"),
        ("run/gateway-{port}-127.0.0.1.secret", "v4"),
    ],
    "wildcard listener": [("run/gateway-{port}-0.0.0.0.secret", "any")],
    "two v4 listeners": [
        ("run/gateway-{port}-127.0.0.1.secret", "b"),
        ("run/gateway-{port}-0.0.0.0.secret", "a"),
    ],
    "only another family": [(".local_secret", "shared"), ("run/gateway-{port}-__1.secret", "v6")],
    "v6 wildcard listener": [(".local_secret", "shared"), ("run/gateway-{port}-__.secret", "any6")],
    "another port's listener": [
        (".local_secret", "shared"),
        ("run/gateway-1-127.0.0.1.secret", "x"),
    ],
    "empty run dir": [("run/.keep", ""), (".local_secret", "shared")],
}


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
@pytest.mark.parametrize("case", sorted(_HOMES))
def test_it_reads_the_credential_read_local_secret_reads(
    case: str, host: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    port = 4321
    for name, text in _HOMES[case]:
        path = home / name.format(port=port)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    expected = read_local_secret(port, dial_host=host)
    assert mcp_relay_first.local_secret(port, str(home), host) == expected


_INIT = {
    "protocolVersion": "2024-11-05",
    "capabilities": {"tools": {}},
    "serverInfo": {"name": "kirocrew-work", "version": "rig"},
}
_TOOLS = [
    {"name": "relayed_tool", "description": "from the gateway", "inputSchema": {"type": "object"}}
]
_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}
_INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
_PING = {"jsonrpc": "2.0", "id": 3, "method": "ping"}
_UNKNOWN = {"jsonrpc": "2.0", "id": 4, "method": "prompts/list", "params": {}}


#: session -> (status, body) for the answers that carry no usable list.
_ODD_ANSWERS: dict[str, tuple[int, Any]] = {
    "dashboard:refused": (409, {"code": "member_identity_unavailable"}),
    "dashboard:bare": (200, {}),
    "dashboard:malformed": (200, {"listing": {"initialize": "not a dict", "tools": []}}),
}


class _Gateway(http.server.BaseHTTPRequestHandler):
    """The policy route: a list for session ``dashboard:list``, "build locally" else."""

    seen: list[dict[str, Any]] = []

    def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
        session = self.headers.get("X-Session-Key", "")
        type(self).seen.append(
            {
                "path": self.path,
                "session": session,
                "secret": self.headers.get("X-Internal-Secret"),
                "token": self.headers.get("X-Session-Token"),
                "agent": self.headers.get("User-Agent"),
            }
        )
        if "listing=" not in self.path:
            body: dict[str, Any] = {}
        elif session == "dashboard:list":
            body = {"listing": {"initialize": _INIT, "tools": _TOOLS}}
        elif session in _ODD_ANSWERS:
            status, body = _ODD_ANSWERS[session]
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        else:
            body = {"listing": {"local": "rig: build it yourself"}}
        raw = json.dumps(body).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args: Any) -> None:
        pass


@pytest.fixture(scope="module")
def gateway_port() -> Iterator[int]:
    server = _LoopbackServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=FALLBACK_TIMEOUT_SECS)


def _bare(*frames: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(f).encode("utf-8") + b"\n" for f in frames)


def _sized(*frames: dict[str, Any]) -> bytes:
    out = b""
    for frame in frames:
        body = json.dumps(frame).encode("utf-8")
        out += b"Content-Length: %d\r\n\r\n" % len(body) + body
    return out


def _serve(
    tmp_path: Path, port: int, session: str, stdin: bytes
) -> subprocess.CompletedProcess[bytes]:
    """``python -m kiro_crew mcp-work`` as its gateway starts it, fed *stdin* whole."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / ".local_secret").write_text("s3cret", encoding="utf-8")
    _Gateway.seen.clear()
    return subprocess.run(
        [sys.executable, "-m", "kiro_crew", "mcp-work"],
        input=stdin,
        env=_child_env(
            tmp_path,
            KIROCREW_PROJECT_DIR=str(tmp_path),
            KIROCREW_PORT=str(port),
            KIROCREW_SESSION_KEY=session,
            KIROCREW_STUB_SESSION_TOKEN="tok",
        ),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )


def _answer(result: Any, req_id: int) -> bytes:
    """The bytes ``mcp_shared_wire.respond`` writes for *result*, bare framing."""
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}).encode("utf-8") + b"\n"


@linux_only
def test_a_server_answers_both_from_the_gateways_list_before_it_boots(
    tmp_path: Path, gateway_port: int
) -> None:
    done = _serve(
        tmp_path, gateway_port, "dashboard:list", _bare(_INITIALIZE, _INITIALIZED, _LIST, _PING)
    )
    assert done.returncode == 0, done.stderr.decode()[-3000:]
    assert done.stdout == _answer(_INIT, 1) + _answer({"tools": _TOOLS}, 2) + _answer({}, 3)
    # One request, this path's (http.client sends no User-Agent; urllib's says so).
    (asked,) = _Gateway.seen
    assert asked["agent"] is None
    assert asked["session"] == "dashboard:list" and asked["token"] == "tok"
    assert asked["secret"] == "s3cret" and "listing=mcp-work" in asked["path"]


@linux_only
def test_it_answers_in_the_framing_the_client_chose(tmp_path: Path, gateway_port: int) -> None:
    done = _serve(
        tmp_path, gateway_port, "dashboard:list", _sized(_INITIALIZE, _INITIALIZED, _LIST)
    )
    assert done.returncode == 0, done.stderr.decode()[-3000:]
    expected = b""
    for req_id, result in ((1, _INIT), (2, {"tools": _TOOLS})):
        body = json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}).encode("utf-8")
        expected += b"Content-Length: %d\r\n\r\n" % len(body) + body
    assert done.stdout == expected


@linux_only
def test_the_first_request_boots_the_server_past_the_relayed_answers(
    tmp_path: Path, gateway_port: int
) -> None:
    done = _serve(
        tmp_path, gateway_port, "dashboard:list", _bare(_INITIALIZE, _INITIALIZED, _LIST, _UNKNOWN)
    )
    assert done.returncode == 0, done.stderr.decode()[-3000:]
    frames = [json.loads(line) for line in done.stdout.splitlines()]
    assert [f["id"] for f in frames] == [1, 2, 4]
    assert frames[1]["result"]["tools"] == _TOOLS  # relayed, not built
    assert "result" in frames[2] or "error" in frames[2]  # the booted loop's own answer


@linux_only
def test_a_gateway_with_no_list_leaves_the_server_to_its_entry(
    tmp_path: Path, gateway_port: int
) -> None:
    done = _serve(
        tmp_path, gateway_port, "dashboard:local", _bare(_INITIALIZE, _INITIALIZED, _LIST)
    )
    assert done.returncode == 0, done.stderr.decode()[-3000:]
    frames = [json.loads(line) for line in done.stdout.splitlines()]
    assert [f["id"] for f in frames] == [1, 2]
    names = [tool["name"] for tool in frames[1]["result"]["tools"]]
    assert "work_brief" in names and "relayed_tool" not in names  # the server built it
    # One request, this path's: the entry's relay finds the attempt made and asks no more.
    asked = [s for s in _Gateway.seen if "listing=" in s["path"]]
    assert [s["agent"] for s in asked] == [None]


def _in_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, port: int) -> list[str]:
    """``run`` in this process, as a server launch with a home holding a credential.

    Returns the list the entry's ``fetch_listing`` appends each command it is asked for.
    """
    home = tmp_path / "home"
    home.mkdir()
    (home / ".local_secret").write_text("s3cret", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:local")
    monkeypatch.setenv(relay.SESSION_TOKEN_ENV, "tok")
    monkeypatch.setenv("KIROCREW_PORT", str(port))
    monkeypatch.delenv("KIROCREW_BOUND_PORT", raising=False)
    monkeypatch.setattr(mcp_relay_first, "_command", lambda: "mcp-work")
    monkeypatch.setattr(relay, "_OUTCOME", relay._Outcome())
    fetched: list[str] = []

    def fetch_listing(command: str) -> tuple[None, str]:
        fetched.append(command)
        return None, "the gateway answered 500"

    monkeypatch.setattr(relay, "fetch_listing", fetch_listing)
    return fetched


def test_a_no_list_answer_is_the_one_attempt_the_entry_finds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gateway_port: int
) -> None:
    fetched = _in_process(tmp_path, monkeypatch, gateway_port)
    mcp_relay_first.run()
    outcome = relay._OUTCOME
    assert outcome.made and outcome.frames is None and outcome.command == "mcp-work"
    assert outcome.fallback == "gateway: rig: build it yourself"
    assert relay.relay_before_boot("mcp-work") is None and fetched == []


def test_a_return_before_any_request_leaves_the_attempt_to_the_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gateway_port: int
) -> None:
    fetched = _in_process(tmp_path, monkeypatch, gateway_port)
    monkeypatch.delenv(relay.SESSION_TOKEN_ENV)
    mcp_relay_first.run()
    assert not relay._OUTCOME.made
    assert relay.relay_before_boot("mcp-work") is None and fetched == ["mcp-work"]


def test_a_list_comes_back_as_the_two_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gateway_port: int
) -> None:
    _in_process(tmp_path, monkeypatch, gateway_port)
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:list")
    got = mcp_relay_first._fetch("mcp-work")
    assert got is not None and got[:2] == (_INIT, _TOOLS) and got[2] >= 0
    assert not relay._OUTCOME.made  # a list: the answers are made from it, not recorded


@pytest.mark.parametrize(
    ("session", "why"),
    [
        ("dashboard:refused", "the gateway answered 409"),
        ("dashboard:bare", "the gateway answered no listing"),
        ("dashboard:malformed", "a malformed listing"),
    ],
)
def test_each_answer_without_a_list_is_recorded_in_fetch_listings_words(
    session: str, why: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gateway_port: int
) -> None:
    _in_process(tmp_path, monkeypatch, gateway_port)
    monkeypatch.setenv("KIROCREW_SESSION_KEY", session)
    assert mcp_relay_first._fetch("mcp-work") is None
    assert relay._OUTCOME.made and relay._OUTCOME.fallback == why


@pytest.mark.parametrize(
    ("error", "why"),
    [(ConnectionRefusedError, "ConnectionRefusedError"), (TimeoutError, relay._TIMED_OUT)],
)
def test_a_request_that_fails_is_recorded_as_the_failure(
    error: type[OSError],
    why: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    gateway_port: int,
) -> None:
    """Raised from the request itself, not from a real closed port: on Windows a closed
    loopback port times out rather than refusing, so the outcome would be host-shaped."""
    import http.client

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise error

    _in_process(tmp_path, monkeypatch, gateway_port)
    monkeypatch.setattr(http.client.HTTPConnection, "request", fail)
    assert mcp_relay_first._fetch("mcp-work") is None
    assert relay._OUTCOME.made and relay._OUTCOME.fallback == why


def test_no_credential_or_a_detached_server_asks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gateway_port: int
) -> None:
    _in_process(tmp_path, monkeypatch, gateway_port)
    home = tmp_path / "home"
    (home / ".local_secret").unlink()
    assert mcp_relay_first._fetch("mcp-work") is None and not relay._OUTCOME.made
    (home / ".local_secret").write_text("s3cret", encoding="utf-8")
    monkeypatch.setattr(mcp_relay_first, "_stderr_is", lambda path: True)
    assert mcp_relay_first._fetch("mcp-work") is None and not relay._OUTCOME.made


@linux_only
def test_stderr_is_compares_the_open_file_with_the_path() -> None:
    assert mcp_relay_first._stderr_is("/proc/self/fd/2")
    assert not mcp_relay_first._stderr_is(Path(__file__).with_name("no-such-file"))


def test_run_answers_only_with_a_list(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(mcp_relay_first, "_command", lambda: "mcp-work")
    monkeypatch.setattr(mcp_relay_first, "_answer_and_wait", lambda *a: calls.append(a))
    monkeypatch.setattr(mcp_relay_first, "_fetch", lambda command: (_INIT, _TOOLS, 1.0))
    mcp_relay_first.run()
    assert calls == [("mcp-work", _INIT, _TOOLS, 1.0)]
    monkeypatch.setattr(mcp_relay_first, "_fetch", lambda command: None)
    mcp_relay_first.run()

    def boom(command: str) -> None:
        raise OSError("no route")

    monkeypatch.setattr(mcp_relay_first, "_fetch", boom)
    mcp_relay_first.run()  # never raises
    assert len(calls) == 1


class _Stdio:
    """A stdio stream that names fd *fd* (0 for stdin, 1 for stdout); its buffer is a
    real pipe holding *data*."""

    def __init__(self, data: bytes, *, close: bool = True, fd: int = 0) -> None:
        import io

        self._fd = fd
        read_fd, self.write_fd = os.pipe()
        os.write(self.write_fd, data)
        if close:
            os.close(self.write_fd)
            self.write_fd = -1
        self.buffer = io.BufferedReader(io.FileIO(read_fd, "rb"))

    def fileno(self) -> int:
        return self._fd

    @staticmethod
    def flush() -> None:
        pass

    def close(self) -> None:
        self.buffer.close()
        if self.write_fd >= 0:
            os.close(self.write_fd)


@pytest.fixture
def answered(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """``_answer_and_wait`` in this process: what it wrote, whether it tried to exec or
    waited in place, and the state it handed the light wait."""
    from kiro_crew import mcp_light_wait as light

    seen: dict[str, Any] = {"written": [], "execs": 0, "waited": 0, "state": None}
    monkeypatch.setattr(
        mcp_relay_first,
        "_write",
        lambda body, framing: seen["written"].append((json.loads(body), framing)),
    )

    def execve(*_args: Any) -> None:
        seen["execs"] += 1
        raise OSError("rig: no exec")

    def wait_in_place() -> None:
        seen["waited"] += 1
        seen["state"] = json.loads(os.environ.pop(light.ENV))

    monkeypatch.setattr(os, "execve", execve)
    monkeypatch.setattr(light, "run_from_package", wait_in_place)
    monkeypatch.setattr(mcp_relay_first, "_hold_tree_lock", lambda: -1)
    monkeypatch.delenv(light.ENV, raising=False)
    yield seen
    monkeypatch.delenv(light.ENV, raising=False)


def _feed(monkeypatch: pytest.MonkeyPatch, data: bytes, **kw: bool) -> _Stdio:
    """Set stdin and stdout from inside the test body: pytest's capture swaps
    ``sys.stdout`` back in after fixture setup."""

    class Stdout:
        @staticmethod
        def fileno() -> int:
            return 1

        @staticmethod
        def flush() -> None:
            pass

    stdin = _Stdio(data, **kw)
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", Stdout())
    monkeypatch.setattr(mcp_relay_first, "_buffer_empty", lambda buffer: not buffer.peek(1))
    return stdin


@pytest.mark.parametrize("framing", ["bare", "content-length"])
def test_it_answers_both_then_hands_the_wait_its_state(
    framing: str, answered: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = (_INITIALIZE, _INITIALIZED, _LIST)
    stdin = _feed(monkeypatch, _bare(*frames) if framing == "bare" else _sized(*frames))
    try:
        mcp_relay_first._answer_and_wait("mcp-work", _INIT, _TOOLS, 2.5)
    finally:
        stdin.close()
    assert answered["written"] == [
        ({"jsonrpc": "2.0", "id": 1, "result": _INIT}, framing),
        ({"jsonrpc": "2.0", "id": 2, "result": {"tools": _TOOLS}}, framing),
    ]
    assert answered["execs"] == 1 and answered["waited"] == 1  # the exec failed: in place
    state = answered["state"]
    assert state["listed"] is True and state["framing"] == framing
    assert state["init"] == _INITIALIZE["params"] and state["fetch_ms"] == 2.5
    assert state["command"] == "mcp-work" and state["pid"] == os.getpid()


def test_a_request_after_initialize_is_left_for_the_server(
    answered: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    stdin = _feed(monkeypatch, _bare(_INITIALIZE, _UNKNOWN))
    try:
        mcp_relay_first._answer_and_wait("mcp-work", _INIT, _TOOLS, 1.0)
        assert stdin.buffer.read() == _bare(_UNKNOWN)  # still unread
    finally:
        stdin.close()
    assert len(answered["written"]) == 1 and answered["state"]["listed"] is False
    assert answered["execs"] == 0 and answered["waited"] == 1  # a byte held: in place


@pytest.mark.parametrize("data", [_bare(_LIST), b"garbage\n", b""])
def test_a_first_frame_it_does_not_read_leaves_everything_to_the_entry(
    data: bytes, answered: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    stdin = _feed(monkeypatch, data)
    try:
        mcp_relay_first._answer_and_wait("mcp-work", _INIT, _TOOLS, 1.0)
        assert stdin.buffer.read() == data
    finally:
        stdin.close()
    assert answered == {"written": [], "execs": 0, "waited": 0, "state": None}


def test_a_client_gone_mid_answer_still_hands_over_the_read_initialize(
    answered: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(body: str, framing: str) -> None:
        raise BrokenPipeError

    monkeypatch.setattr(mcp_relay_first, "_write", broken)
    stdin = _feed(monkeypatch, _bare(_INITIALIZE, _INITIALIZED, _LIST))
    try:
        mcp_relay_first._answer_and_wait("mcp-work", _INIT, _TOOLS, 1.0)
    finally:
        stdin.close()
    assert answered["state"]["init"] == _INITIALIZE["params"]
    assert answered["state"]["listed"] is False


def test_stdio_that_is_not_fds_0_and_1_is_left_alone(
    answered: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    stdin = _Stdio(_bare(_INITIALIZE), fd=7)
    monkeypatch.setattr(sys, "stdin", stdin)
    try:
        mcp_relay_first._answer_and_wait("mcp-work", _INIT, _TOOLS, 1.0)
    finally:
        stdin.close()
    assert answered["written"] == [] and answered["state"] is None


@pytest.mark.parametrize("framing", ["bare", "content-length"])
def test_it_writes_the_frame_the_loop_writes(
    framing: str, capfd: pytest.CaptureFixture[str]
) -> None:
    mcp_relay_first._write('{"a": "é"}', framing)
    out = capfd.readouterr().out.encode("utf-8")
    body = '{"a": "é"}'.encode("utf-8")
    assert out == (
        body + b"\n" if framing == "bare" else b"Content-Length: %d\r\n\r\n" % len(body) + body
    )


@pytest.mark.parametrize(
    ("held", "framing"),
    [
        (b'{"a":1}\n', "bare"),
        (b'  {"a":1}\n', "bare"),
        (b"Content-Length: 7\r\n\r\n", "content-length"),
        (b"x", None),
    ],
)
def test_the_framing_is_the_first_frames(held: bytes, framing: str | None) -> None:
    assert mcp_relay_first._framing_of(held) == framing


@pytest.mark.skipif(sys.platform == "win32", reason="the tree hold is a POSIX flock")
def test_the_tree_hold_is_taken_only_in_an_engine_built_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    assert mcp_relay_first._hold_tree_lock() == -1  # no marker
    (tmp_path / mcp_relay_first.TREE_MARKER).write_text("", encoding="utf-8")
    assert mcp_relay_first._hold_tree_lock() == -1  # no lock file
    (tmp_path / mcp_relay_first.LIVENESS_LOCK).write_text("", encoding="utf-8")
    fd = mcp_relay_first._hold_tree_lock()
    try:
        assert fd >= 0
    finally:
        os.close(fd)


@pytest.mark.skipif(sys.platform == "win32", reason="a non-blocking peek of fd 0 is POSIX")
def test_the_buffer_is_empty_only_when_nothing_was_read_off_the_pipe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_fd, write_fd = os.pipe()
    saved = os.dup(0)
    try:
        os.dup2(read_fd, 0)
        import io

        buffer = io.BufferedReader(io.FileIO(0, "rb", closefd=False))
        assert mcp_relay_first._buffer_empty(buffer)  # nothing in the pipe: no wait
        os.write(write_fd, b"x")
        assert not mcp_relay_first._buffer_empty(buffer)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_fd, write_fd):
            os.close(fd)


@pytest.mark.parametrize(
    ("argv", "orig", "env", "expected"),
    [
        (["-m", "mcp-work"], ["py", "-OO", "-m", "kiro_crew", "mcp-work"], {}, "mcp-work"),
        (["/v/bin/kirocrew", "mcp-core"], ["py", "/v/bin/kirocrew", "mcp-core"], {}, "mcp-core"),
        (["-c", "mcp-work"], ["py", "-c", "code", "mcp-work"], {}, None),
        (["-m", "mcp-computer"], ["py", "-m", "kiro_crew", "mcp-computer"], {}, None),
        (
            ["-m", "mcp-work"],
            ["py", "-m", "kiro_crew", "mcp-work"],
            {"KIROCREW_IPC_PICKUP": "p"},
            None,
        ),
        (
            ["-m", "mcp-work"],
            ["py", "-m", "kiro_crew", "mcp-work"],
            {"KIROCREW_SESSION_KEY": ""},
            None,
        ),
        (["-m", "mcp-work"], ["py", "-m", "kiro_crew", "mcp-work"], {"KIROCREW_PORT": "0"}, None),
    ],
)
def test_only_a_server_launch_with_a_session_and_a_port_takes_this_path(
    argv: list[str],
    orig: list[str],
    env: dict[str, str],
    expected: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "orig_argv", orig)
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    base = {"KIROCREW_SESSION_KEY": "dashboard:x", "KIROCREW_PORT": "4321"}
    monkeypatch.delenv("KIROCREW_IPC_PICKUP", raising=False)
    monkeypatch.delenv("KIROCREW_BOUND_PORT", raising=False)
    for key, value in {**base, **env}.items():
        monkeypatch.setenv(key, value)
    assert mcp_relay_first._command() == expected


def test_root_and_other_platforms_never_take_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["-m", "mcp-work"])
    monkeypatch.setattr(sys, "orig_argv", ["py", "-m", "kiro_crew", "mcp-work"])
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:x")
    monkeypatch.setenv("KIROCREW_PORT", "4321")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    assert mcp_relay_first._command() is None
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    for other in ("darwin", "win32"):
        monkeypatch.setattr(sys, "platform", other)
        assert mcp_relay_first._command() is None


@pytest.mark.parametrize(
    ("message", "method"),
    [
        (_INITIALIZE, "initialize"),
        (_INITIALIZED, "notifications/initialized"),
        (_LIST, "tools/list"),
        ({**_LIST, "id": True}, None),
        ({**_LIST, "id": None}, None),
        ({**_LIST, "jsonrpc": "1.0"}, None),
        ({**_LIST, "extra": 1}, None),
        ({**_LIST, "params": []}, None),
        ({"jsonrpc": "2.0", "method": "tools/list"}, None),
        ({**_INITIALIZED, "id": 9}, None),
        ([], None),
    ],
)
def test_it_reads_only_a_plain_request_or_notification(message: Any, method: str | None) -> None:
    assert mcp_relay_first._request(message) == method


def test_the_package_runs_it_right_after_the_light_wait() -> None:
    """``kiro_crew/__init__``: the light wait first, this path next, the package later."""
    text = Path(mcp_relay_first.__file__).with_name("__init__.py").read_text(encoding="utf-8")
    wait, first, body = (text.index(s) for s in ("_wait_light()", "_relay_first()", "\nimport re "))
    assert wait < first < body
    assert "\nimport asyncio" not in text
