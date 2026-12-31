"""A session that starts while gatewayd restarts asks for its grant until the next one answers.

One that went on with its stubs would run Kiro Crew's own servers under the engine it shares
with other chats. Such a server cannot tell which chat calls it, so it refused every call of
the chat's first turn.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp_http_front_helpers import _held_listeners, hold  # noqa: F401 -- a fixture
from test_mcp_http_grant_lifecycle import (  # noqa: F401 -- fixtures register by import
    _SOCK,
    ME,
    start_grants,
)
from test_mcp_http_grant_unanswered import _stub_entry

from kiro_crew.mcp_gateway import http_listener, http_session
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Daemon:
    """gatewayd as the next grants meet it: each of ``errors`` once, then it grants. While
    ``absent`` it refuses every one."""

    def __init__(self) -> None:
        self.errors: list[OSError] = []
        self.absent = False
        self.asks = 0


@pytest.fixture
def daemon(
    start_grants, _held_listeners, monkeypatch  # noqa: F811 -- the fixtures imported above
) -> _Daemon:
    hold(_SOCK, 77)
    grants, it = http_session._grant, _Daemon()

    async def grant(socket_path: str, frame: dict[str, Any]) -> Any:
        it.asks += 1
        if it.absent:
            raise ConnectionRefusedError("refused")
        if it.errors:
            raise it.errors.pop(0)
        return await grants(socket_path, frame)

    monkeypatch.setattr(http_session, "_grant", grant)
    monkeypatch.setattr(http_session, "_DAEMON_LOOK_SECS", 0.0)
    return it


async def _start(name: str) -> str:
    """How the session *name* got its server: ``http`` or ``stub``."""
    out = await http_session.serve_over_http(
        _SOCK, ME, f"dashboard:{name}", f"stub-{name}", [_stub_entry()]
    )
    return "stub" if out == [_stub_entry()] else str(out[0]["type"])


@pytest.mark.asyncio
async def test_a_start_during_a_restart_is_served_by_the_next_daemon(daemon) -> None:
    daemon.errors += [
        ConnectionRefusedError("refused"),
        FileNotFoundError("no socket"),
        ConnectionError("closed unanswered"),
    ]
    assert await _start("a") == "http"
    assert daemon.asks == 4


@pytest.mark.asyncio
async def test_a_daemon_that_does_not_come_is_waited_for_once(daemon, monkeypatch) -> None:
    daemon.absent = True
    monkeypatch.setattr(http_session, "_DAEMON_WAIT_SECS", 0.0)
    assert await _start("b") == "stub"
    monkeypatch.setattr(http_session, "_DAEMON_WAIT_SECS", default_timeout())
    assert await _start("c") == "stub"
    assert daemon.asks == 2

    http_listener.note_spawned(_SOCK, ME)
    daemon.absent = False
    daemon.errors += [ConnectionRefusedError("not listening yet")]
    assert await _start("d") == "http"


@pytest.mark.asyncio
async def test_a_stop_that_nothing_follows_is_not_waited_for(daemon) -> None:
    daemon.absent = True
    http_listener.refuse(_SOCK)
    try:
        assert await _start("e") == "stub"
    finally:
        http_listener.spawn_args(_SOCK)  # ends the refusal's thread
    assert daemon.asks == 1
