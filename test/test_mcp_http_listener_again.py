"""A gatewayd the listener did not reach is sent it again (Windows).

There the listener is written to the new daemon's stdin, and that write can fail. Chats that
hold the front's URL then have no tools, so the daemon says in its pong that it has no
front, and the gateway answers with another duplicate (``http_session.send_listener_again``).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import sys
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from mcp_http_front_helpers import _held_listeners, hold  # noqa: F401
from test_mcp_http_listener_handoff import _asked, _status

from kiro_crew.mcp_gateway import (
    gatewayd_fabric,
    http_front,
    http_listener,
    http_session,
    manager_http_regrant,
)
from kiro_crew.mcp_gateway.daemon import control

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.xdist_group("mcp_gateway"),
]

SOCK = "/run/gw.sock"
ME = os.getpid()
LOG = logging.getLogger("test")


@pytest.fixture
def listener(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The gateway's listener, whose duplicate names this process, and its share data."""
    sock = hold(SOCK, ME)
    if sys.platform != "win32":
        # No share there: the data stands for the socket, as the kernel's does on Windows.
        copies = {b"for %d" % ME: sock}

        def open_shared(data: bytes) -> Any:
            if data not in copies:
                raise OSError("not a duplicate")
            return copies[data].dup()

        held = SimpleNamespace(share=lambda pid: b"for %d" % pid, close=sock.close)
        http_listener._HELD[SOCK].sock = held
        monkeypatch.setattr(http_listener, "_open_shared", open_shared)
        monkeypatch.setattr(http_listener, "IS_WINDOWS", True)
    return sock


@pytest_asyncio.fixture
async def daemon(tmp_path, listener) -> Any:
    """A gatewayd that was handed nothing."""
    await gatewayd_fabric.start_front(lambda *_a: None, -1, tmp_path / "gw.sock", None, LOG)
    yield
    await gatewayd_fabric.begin_stop()
    await gatewayd_fabric.stop()


def _frame(data: Any) -> dict[str, Any]:
    return {"type": "http_listener", "share": base64.b64encode(data).decode("ascii")}


@pytest.mark.asyncio
async def test_a_request_waiting_since_the_failed_hand_over_is_answered(daemon, listener) -> None:
    port = listener.getsockname()[1]
    waiting = await _asked(port)
    assert control._pong_payload()["front_missing"] is True
    frame = _frame(http_listener.duplicate_for(SOCK, ME))
    answer = await gatewayd_fabric.take_listener(frame, ME, ME)
    assert answer == {"type": "http-listening", "port": port}
    http_front._STATE["regrant_done"] = True
    assert (await _status(waiting)).startswith(b"HTTP/1.1 401")
    assert "front_missing" not in control._pong_payload()
    # A second frame changes nothing: the front that runs stays.
    runner = http_front._STATE["runner"]
    assert await gatewayd_fabric.take_listener(frame, ME, ME) == answer
    assert http_front._STATE["runner"] is runner


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frame", "peer"),
    [
        (_frame(b"for 1"), ME),
        ({"type": "http_listener", "share": "%%"}, ME),
        ({"type": "http_listener"}, ME),
        (None, ME + 1),
        (None, None),
    ],
    ids=["another process's", "not base64", "no data", "not the owner", "unknown sender"],
)
async def test_what_is_no_listener_of_the_owner_starts_no_front(daemon, frame, peer) -> None:
    frame = frame or _frame(http_listener.duplicate_for(SOCK, ME))
    answer = await gatewayd_fabric.take_listener(frame, peer, ME)
    assert answer["type"] == "http-refused"
    assert http_front.http_port() == 0
    assert control._pong_payload()["front_missing"] is True


@pytest.mark.asyncio
async def test_a_stopping_daemon_takes_no_listener(daemon) -> None:
    await gatewayd_fabric.begin_stop()
    frame = _frame(http_listener.duplicate_for(SOCK, ME))
    assert (await gatewayd_fabric.take_listener(frame, ME, ME))["type"] == "http-refused"
    assert "front_missing" not in control._pong_payload()


@pytest.mark.asyncio
async def test_the_gateway_answers_the_pong_before_it_grants_again(listener, monkeypatch) -> None:
    did: list[Any] = []

    async def asked(path: str, frame: dict[str, Any]) -> dict[str, Any]:
        did.append((path, frame))
        return {"type": "http-listening", "port": 1}

    async def granted(path: str, pid: Any) -> int:
        did.append("granted")
        return 0

    monkeypatch.setattr(http_session, "_ask", asked)
    monkeypatch.setattr(http_session, "regrant_after_restart", granted)
    gateway: Any = SimpleNamespace(_spec=SimpleNamespace(socket_path=SOCK))
    reconcile = manager_http_regrant.reconcile_http_grants
    await reconcile(gateway, {"pid": ME, "front_missing": True})
    [(path, frame), last] = did
    assert (path, frame["type"], last) == (SOCK, "http_listener", "granted")
    assert base64.b64decode(frame["share"])
    did.clear()
    await reconcile(gateway, {"pid": ME})  # its front runs
    await reconcile(gateway, {"pid": ME + 1, "front_missing": True})  # not the one it started
    assert did == ["granted", "granted"]

    async def silent(*_a: Any) -> Any:
        raise OSError("gone")

    monkeypatch.setattr(http_session, "_ask", silent)
    await reconcile(gateway, {"pid": ME, "front_missing": True})  # tried again on the next pong
    assert did == ["granted"] * 3


def test_a_duplicate_is_made_for_the_daemon_this_gateway_started_only(
    listener, monkeypatch
) -> None:
    assert http_listener.duplicate_for(SOCK, ME)
    assert http_listener.duplicate_for(SOCK, ME + 1) is None
    assert http_listener.duplicate_for("/other", ME) is None
    assert http_listener.duplicate_for(SOCK, None) is None
    monkeypatch.setattr(http_listener, "IS_WINDOWS", False)
    assert http_listener.duplicate_for(SOCK, ME) is None
    assert asyncio.iscoroutinefunction(gatewayd_fabric.take_listener)


def test_a_daemon_that_died_before_its_hand_over_does_not_fail_the_spawn(listener) -> None:
    """The pipe is buffered, so the broken write shows at its close."""
    read_end, write_end = os.pipe()
    os.close(read_end)
    process = SimpleNamespace(stdin=os.fdopen(write_end, "wb"), pid=ME)
    http_listener.hand_over(SOCK, process)
    assert process.stdin.closed
