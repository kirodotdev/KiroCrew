"""CLI calls that send the internal secret and name no session prefer the gateway's socket.

Over TCP the gateway has to read the caller's descriptors, which Linux refuses for a
process of the same user that holds a capability the gateway does not.
"""

from __future__ import annotations

import io
import os
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import (
    cli_commands_gateway_api,
    cli_memory_provider,
    cron_trigger,
    loopback_http,
    mcp_cron,
)
from kiro_crew.dashboard.urls import dashboard_socket_path
from kiro_crew.memory_provider import conformance

PORT = 5555


def _trigger(headers: dict[str, str] | None = None) -> Any:
    return cron_trigger.trigger_cron_job("abc12345", PORT, Path("absent"), identity_headers=headers)


def _history(headers: dict[str, str] | None = None) -> Any:
    return mcp_cron._fetch_history_stats(["abc12345"], headers)


CALLS: dict[str, Callable[[], Any]] = {
    "cron trigger": _trigger,
    "learn with a provider": lambda: cli_memory_provider._call("GET", "/api/lessons", None, None),
    "provider self-test": lambda: conformance._ask_gateway("app/x", None),
    "cron list as JSON": _history,
}


@pytest.fixture
def dialed(monkeypatch: pytest.MonkeyPatch, short_sock_dir: Path) -> list[Any]:
    monkeypatch.setenv("KIROCREW_HOME", str(short_sock_dir))
    paths: list[Any] = []

    def urlopen(_req: Any, timeout: float, **over: Any) -> io.BytesIO:
        paths.append(over.get("unix_socket_path"))
        return io.BytesIO(b'{"ok": true}')

    monkeypatch.setattr(loopback_http, "loopback_urlopen", urlopen)
    monkeypatch.setattr(cron_trigger, "loopback_urlopen", urlopen)
    monkeypatch.setattr(mcp_cron, "loopback_urlopen", urlopen)
    monkeypatch.setattr(mcp_cron, "resolve_serving_port", lambda: PORT)
    monkeypatch.setattr(mcp_cron, "read_local_secret", lambda _port, dial_host: "s")
    monkeypatch.setattr(cli_commands_gateway_api, "_client_port", lambda _port: PORT)
    monkeypatch.setattr(cli_commands_gateway_api, "_internal_secret", lambda _port: "s")
    return paths


def _bind(path: Path) -> None:
    """A socket file; it stays when its socket is closed, as a dead gateway leaves it."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(str(path))


def _link_to_socket(path: Path) -> None:
    _bind(path.with_name("real"))
    path.symlink_to(path.with_name("real"))


#: What can be at the socket's path, and whether it is a socket to dial.
AT_THE_PATH: dict[str, tuple[Callable[[Path], Any], bool]] = {
    "nothing": (lambda path: None, False),
    "file": (Path.touch, False),
    "directory": (Path.mkdir, False),
    "broken link": (lambda path: path.symlink_to(path.with_name("gone")), False),
    "link to a socket": (_link_to_socket, True),
    "not permitted to look": (_bind, False),
    "socket": (_bind, True),
}
needs_unix_sockets = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX")


@pytest.fixture(params=AT_THE_PATH)
def at_the_path(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, short_sock_dir: Path
) -> tuple[Path, bool]:
    monkeypatch.setenv("KIROCREW_HOME", str(short_sock_dir))
    path = dashboard_socket_path(PORT)
    make, is_socket = AT_THE_PATH[request.param]
    make(path)
    if request.param == "not permitted to look":
        real_stat = os.stat

        def stat(target: Any, *args: Any, **kwargs: Any) -> os.stat_result:
            # Raised here because a mode bit stops no test that runs as root.
            if target in (path, str(path)):
                raise PermissionError(13, "Permission denied", str(path))
            return real_stat(target, *args, **kwargs)

        monkeypatch.setattr(os, "stat", stat)
    return path, is_socket


@needs_unix_sockets
def test_only_a_socket_is_taken_for_the_gateways_socket(at_the_path: tuple[Path, bool]) -> None:
    path, is_socket = at_the_path
    assert loopback_http.gateway_socket_kwargs(PORT) == (
        {"unix_socket_path": path} if is_socket else {}
    )


@needs_unix_sockets
def test_a_path_that_holds_no_socket_is_never_dialed(
    monkeypatch: pytest.MonkeyPatch, at_the_path: tuple[Path, bool]
) -> None:
    """The MCP servers pass the path without looking at it; TCP answers when it is no socket."""
    path, is_socket = at_the_path
    dialed_paths: list[str] = []

    def over_socket(_req: Any, _timeout: float, *, socket_path: str) -> str:
        dialed_paths.append(socket_path)
        return "socket"

    class Tcp:
        def open(self, _req: Any, timeout: float) -> str:
            return "tcp"

    monkeypatch.setattr(loopback_http, "unix_socket_urlopen", over_socket)
    monkeypatch.setattr(loopback_http, "build_loopback_opener", Tcp)
    answer = loopback_http.loopback_urlopen("http://127.0.0.1/", 5, unix_socket_path=path)
    assert (answer, dialed_paths) == (("socket", [str(path)]) if is_socket else ("tcp", []))


@needs_unix_sockets
@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_the_socket_is_used_when_the_gateway_has_one(
    dialed: list[Any], call: Callable[[], Any]
) -> None:
    call()
    socket_path = dashboard_socket_path(PORT)
    _bind(socket_path)
    call()
    assert dialed == [None, socket_path]


@needs_unix_sockets
@pytest.mark.parametrize("call", [_trigger, _history])
def test_a_call_that_names_a_session_keeps_its_transport(
    dialed: list[Any], call: Callable[[dict[str, str]], Any]
) -> None:
    _bind(dashboard_socket_path(PORT))
    call({"X-Session-Key": "chat-1"})
    assert dialed == [None]
