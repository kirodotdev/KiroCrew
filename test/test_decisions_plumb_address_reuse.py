"""Plumb-4B's loopback server keeps its live port to itself on every platform.

``http.server`` sets ``allow_reuse_address = 1``. On POSIX that only waives
TIME_WAIT; on Windows a second socket that sets ``SO_REUSEADDR`` itself can bind
and listen on a live port unless the listener holds ``SO_EXCLUSIVEADDRUSE``, so
another local program could sit on the port the gateway sends decision requests
to after the server is attested.

The launcher imports torch at module level, so these tests read its source and
build only the server class, the way ``test_decisions_plumb_device.py`` loads
its functions.
"""

from __future__ import annotations

import ast
import socket
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat

_PLUMB = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "decisions"
    / "local_servers"
    / "plumb_cpu.py"
)


def _tree() -> ast.Module:
    return ast.parse(_PLUMB.read_text(encoding="utf-8"))


def _served_class_name() -> str:
    """The class the launcher's ``X((host, port), H).serve_forever()`` constructs."""
    for node in ast.walk(_tree()):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "serve_forever"
            and isinstance(node.func.value, ast.Call)
            and isinstance(node.func.value.func, ast.Name)
        ):
            return node.func.value.func.id
    raise AssertionError("plumb_cpu.py has no X(...).serve_forever() call")


def _server_class(platform: str, socket_module: object = socket) -> type:
    """That class, built as the launcher builds it with ``sys.platform`` == *platform*."""
    name = _served_class_name()
    defs = [n for n in _tree().body if isinstance(n, ast.ClassDef) and n.name == name]
    assert len(defs) == 1, f"plumb_cpu.py defines {name} {len(defs)} times"
    code = compile(ast.Module(body=defs, type_ignores=[]), str(_PLUMB), "exec", dont_inherit=True)
    namespace = {
        "sys": SimpleNamespace(platform=platform),
        "socket": socket_module,
        "socketserver": socketserver,
        "ThreadingHTTPServer": ThreadingHTTPServer,
    }
    # Executes one class parsed from a tracked repository file, no external input.
    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    exec(code, namespace)  # noqa: S102
    return namespace[name]


def test_the_stdlib_default_is_what_the_launcher_overrides() -> None:
    assert bool(ThreadingHTTPServer.allow_reuse_address) is True


def test_the_served_class_sets_the_flag_itself() -> None:
    """An inherited flag has no assignment and no ``setsockopt`` call to find."""
    name = _served_class_name()
    (cls,) = [n for n in _tree().body if isinstance(n, ast.ClassDef) and n.name == name]
    assigned = {
        t.id
        for stmt in cls.body
        if isinstance(stmt, ast.Assign)
        for t in stmt.targets
        if isinstance(t, ast.Name)
    }
    assert "allow_reuse_address" in assigned


@pytest.mark.parametrize(
    ("platform", "expected"), [("win32", False), ("linux", True), ("darwin", True)]
)
def test_reuse_is_off_on_windows_only(platform: str, expected: bool) -> None:
    assert bool(_server_class(platform).allow_reuse_address) is expected


class _RecordingSocket:
    """Stands in for the server's socket and records the calls bind makes on it."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def setsockopt(self, level: object, option: object, value: int) -> None:
        self.calls.append(("setsockopt", level, option, value))

    def bind(self, address: tuple) -> None:
        self.calls.append(("bind", address))

    def getsockname(self) -> tuple:
        return ("127.0.0.1", 0)


def _bind_calls(platform: str) -> tuple[list[tuple], SimpleNamespace]:
    """The calls ``server_bind`` makes, with a socket module that has the Windows option."""
    fake_socket = SimpleNamespace(SOL_SOCKET=object(), SO_EXCLUSIVEADDRUSE=object())
    server_cls = _server_class(platform, fake_socket)
    server = server_cls(("127.0.0.1", 0), BaseHTTPRequestHandler, bind_and_activate=False)
    server.socket.close()
    recorder = _RecordingSocket()
    server.socket = recorder
    server.server_bind()
    return recorder.calls, fake_socket


def test_windows_binds_exclusively_before_bind() -> None:
    calls, fake_socket = _bind_calls("win32")
    exclusive = ("setsockopt", fake_socket.SOL_SOCKET, fake_socket.SO_EXCLUSIVEADDRUSE, 1)
    assert exclusive in calls
    binds = [i for i, call in enumerate(calls) if call[0] == "bind"]
    assert binds and calls.index(exclusive) < binds[0]


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_posix_does_not_bind_exclusively(platform: str) -> None:
    calls, fake_socket = _bind_calls(platform)
    assert not [
        c for c in calls if c[0] == "setsockopt" and c[2] is fake_socket.SO_EXCLUSIVEADDRUSE
    ]


@pytest.mark.skipif(
    not platform_compat.IS_WINDOWS,
    reason="POSIX SO_REUSEADDR only waives TIME_WAIT, so a live listener already "
    "refuses a second bind there and the two flag values are indistinguishable",
)
def test_a_second_windows_listener_cannot_take_the_live_port() -> None:
    """The consequence, measured with the class as this host builds it."""
    server_cls = _server_class(sys.platform)
    first = server_cls(("127.0.0.1", 0), BaseHTTPRequestHandler)
    try:
        port = first.server_address[1]
        with pytest.raises(OSError):
            server_cls(("127.0.0.1", port), BaseHTTPRequestHandler)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            # The co-resident program asks for reuse on its own socket.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with pytest.raises(OSError):
                s.bind(("127.0.0.1", port))
    finally:
        first.server_close()
