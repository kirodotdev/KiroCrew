"""Which port an app backend gets, and what the person is told when none is left.

A stopped backend leaves its port held by its closed connections (``TIME_WAIT``) for up
to a minute. A plain bind is refused there on POSIX, so two quick restarts with many
apps found no free port for the last ones, although nothing was listening. A port that
something listens on must stay refused, whatever address it listens on.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from types import SimpleNamespace
from typing import Any

import pytest
from app_backend_helpers import _make_app_with_backend, app_env_fixture  # noqa: F401

from kiro_crew import platform_compat
from kiro_crew.apps import backend as bmod
from kiro_crew.apps.backend_runtime import ports
from kiro_crew.apps.manager import install_app
from kiro_crew.apps.routes_lifecycle import _backend_platform_refusal

UNUSED, CLOSED, LIVE, LIVE_ON_ALL = "unused", "TIME_WAIT", "a listener", "a wildcard listener"


@pytest.fixture
def hosts_ports(monkeypatch: pytest.MonkeyPatch) -> dict[int, str]:
    """A range of three ports whose state the test sets, bound as POSIX binds them.

    A wildcard listener lets a reusing bind in on 127.0.0.1, as macOS does.
    """
    state = {9100: UNUSED, 9101: UNUSED, 9102: UNUSED}

    class _Socket:
        reuse = False

        def __init__(self, *_a: Any) -> None:
            pass

        def __enter__(self) -> "_Socket":
            return self

        def __exit__(self, *_exc: Any) -> None:
            pass

        def setsockopt(self, _level: int, option: int, value: int) -> None:
            assert (option, value) == (socket.SO_REUSEADDR, 1)
            assert platform_compat.IS_POSIX, "on Windows this option takes a live port"
            self.reuse = True

        def bind(self, address: tuple[str, int]) -> None:
            assert address[0] == "127.0.0.1"
            free = (UNUSED, CLOSED, LIVE_ON_ALL) if self.reuse else (UNUSED,)
            if state[address[1]] not in free:
                raise OSError("Address already in use")

    monkeypatch.setattr(
        ports,
        "socket",
        SimpleNamespace(
            socket=_Socket,
            AF_INET=socket.AF_INET,
            SOCK_STREAM=socket.SOCK_STREAM,
            SOL_SOCKET=socket.SOL_SOCKET,
            SO_REUSEADDR=socket.SO_REUSEADDR,
        ),
    )
    monkeypatch.setattr(
        ports, "_port_is_listening", lambda port: state[port] in (LIVE, LIVE_ON_ALL)
    )
    monkeypatch.setattr(ports, "_MIN_PORT", 9100)
    monkeypatch.setattr(ports, "_MAX_PORT", 9103)
    monkeypatch.setattr(ports, "_allocated_ports", {})
    monkeypatch.setattr(platform_compat, "IS_POSIX", True)
    return state


def test_an_unused_port_comes_before_one_with_closed_connections(hosts_ports) -> None:
    hosts_ports.update({9100: CLOSED, 9101: LIVE})
    assert ports._find_free_port() == 9102


def test_a_port_with_only_closed_connections_is_free_when_no_other_is(hosts_ports) -> None:
    hosts_ports.update({9100: LIVE, 9101: CLOSED, 9102: LIVE})
    assert ports._find_free_port() == 9101


@pytest.mark.parametrize("listener", [LIVE, LIVE_ON_ALL])
def test_a_port_something_listens_on_is_never_free(hosts_ports, listener) -> None:
    hosts_ports.update(dict.fromkeys(hosts_ports, listener))
    with pytest.raises(ports.PortUnavailableError):
        ports._find_free_port()


def test_windows_never_asks_for_address_reuse(hosts_ports, monkeypatch) -> None:
    """There it means taking the port of a live server; the fake refuses the option."""
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    hosts_ports.update(dict.fromkeys(hosts_ports, LIVE))
    with pytest.raises(ports.PortUnavailableError):
        ports._find_free_port()


def test_a_real_port_is_refused_while_it_is_served_and_free_right_after(monkeypatch) -> None:
    """The server ends its connection first, as an app backend does: that is TIME_WAIT.

    Another process can take a port as soon as its server ended; the next one is tried then.
    """
    monkeypatch.setattr(ports, "_allocated_ports", {})
    for _port in range(20):
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        monkeypatch.setattr(ports, "_MIN_PORT", port)
        monkeypatch.setattr(ports, "_MAX_PORT", port + 1)
        with server, socket.create_connection(("127.0.0.1", port)) as client:
            with pytest.raises(ports.PortUnavailableError):
                ports._find_free_port()
            served, _peer = server.accept()
            served.close()
            assert client.recv(1) == b""
        with contextlib.suppress(ports.PortUnavailableError):
            assert ports._find_free_port() == port
            return
    pytest.fail("none of twenty ports was free right after its server ended")


def test_a_person_who_turns_on_one_app_too_many_is_told_why(
    app_env, tmp_path, monkeypatch, caplog  # noqa: F811
) -> None:
    """The start is refused, not raised, and the enable's ``backend_refused`` says why."""
    install_app(_make_app_with_backend(tmp_path, "one-too-many"))
    monkeypatch.setattr(bmod, "_MIN_PORT", 9100)
    monkeypatch.setattr(bmod, "_MAX_PORT", 9102)
    monkeypatch.setitem(bmod._allocated_ports, "first", 9100)
    monkeypatch.setitem(bmod._allocated_ports, "second", 9101)

    with caplog.at_level("ERROR", logger=ports.logger.name):
        assert bmod.start_app_backend("one-too-many") is None
    reason = asyncio.run(_backend_platform_refusal("one-too-many", None))

    assert reason is not None
    assert "all 2 ports for app backends (9100 to 9101) are in use" in reason
    assert f"one-too-many backend cannot start: {reason}" in caplog.text
    monkeypatch.delitem(bmod._allocated_ports, "second")
    monkeypatch.setattr(ports, "_find_free_port", lambda: 9101)
    assert ports.port_shortage("one-too-many") is None
    assert ports.port_shortage("not-installed") is None
