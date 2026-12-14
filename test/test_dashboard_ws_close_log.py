"""Each ``/api/ws`` socket's open and close write one INFO line (``ws_close_log``).

A tab connects to the real ``/api/ws`` handler through aiohttp's test server, with
the real token auth, and is then ended from each side the line can name: the tab
itself, the hub's drop of a tab that stopped reading, and the gateway's shutdown.
"""

from __future__ import annotations

import asyncio
import logging
import re

import pytest
from aiohttp import WSCloseCode, WSMsgType
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import revocation_gen, token_auth, ws_close_log
from kiro_crew.dashboard.handlers import updates
from kiro_crew.dashboard.state import _websocket_for
from kiro_crew.dashboard.ws_close_log import (
    CLOSE_SIDE_KEY,
    close_from_server,
    log_close,
    log_open,
    note_exception,
)
from kiro_crew.dashboard.ws_heartbeat import LagTolerantWebSocketResponse
from kiro_crew.testing.wait import async_wait_until, await_until

LOGGER = "kiro_crew.dashboard.ws_close_log"
CLOSE_LINE = re.compile(
    r"^ws: /api/ws close id=[0-9a-f]+ client=dashboard code=(\d+) side=(\S+) "
    r"age=\d+\.\ds sockets=0$"
)


@pytest.fixture
def stopped(monkeypatch) -> asyncio.Event:
    event = asyncio.Event()
    monkeypatch.setattr(updates, "shutdown_event", event)
    monkeypatch.setattr("kiro_crew.dashboard.ws.shutdown_event", event)
    return event


@pytest.fixture
def ws_state(tmp_path, monkeypatch, stopped):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(token_auth, "_get_secret", lambda: b"ws-close-log-test-signing-key")
    monkeypatch.setattr(token_auth, "_state", token_auth.TokenStateManager())
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr(token_auth, "_revoked_store_singleton", None)
    monkeypatch.setattr(revocation_gen, "_gen", 0)
    return _make_state(tmp_path)


def _lines(caplog) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == LOGGER and r.levelno == logging.INFO
    ]


async def _close_frame(tab):
    """Read *tab* until the gateway's close frame, past the connect-time frames."""
    while True:
        frame = await await_until(asyncio.ensure_future(tab.receive()), what="a frame on the tab")
        if frame.type is WSMsgType.CLOSE:
            return frame


async def _one_tab(state, caplog, end) -> tuple[str, str, str]:
    """Open one tab, end it with ``end(state, client_ws, server_ws)``; return its
    token and its open and close lines."""
    from kiro_crew.dashboard.ws import api_ws

    caplog.set_level(logging.INFO, logger=LOGGER)
    app = _make_app(state)
    app.middlewares.insert(0, token_auth.token_auth_middleware())
    app["allowed_origins"] = set()
    app.router.add_get("/api/ws", api_ws)
    async with TestClient(TestServer(app)) as client:
        origin = str(client.make_url("/")).rstrip("/")
        app["allowed_origins"].add(origin)
        client.session.headers["Origin"] = origin
        token = token_auth.generate_token("local-app")
        tab = await client.ws_connect("/api/ws", params={"token": token})
        await async_wait_until(lambda: len(state._ws_clients) == 1)
        await end(state, tab, state._ws_clients[0])
        await async_wait_until(
            lambda: len(_lines(caplog)) == 2, describe=lambda: f"lines so far: {_lines(caplog)}"
        )
        await tab.close()
    opened, closed = _lines(caplog)
    return token, opened, closed


@pytest.mark.asyncio
async def test_a_tab_that_closes_writes_an_open_line_and_a_peer_close_line(ws_state, caplog):
    async def tab_closes(state, tab, server_ws):
        await tab.close(code=WSCloseCode.GOING_AWAY)

    token, opened, closed = await _one_tab(ws_state, caplog, tab_closes)

    assert re.fullmatch(r"ws: /api/ws open id=[0-9a-f]+ client=dashboard sockets=1", opened)
    assert CLOSE_LINE.fullmatch(closed).groups() == ("1001", "peer"), closed
    for line in (opened, closed):
        assert token not in line and "token" not in line and "?" not in line, line


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("how", "code", "side"),
    [("drop", "1006", "server"), ("revoke", "1008", "server"), ("shutdown", "1001", "shutdown")],
)
async def test_a_tab_the_gateway_ends_names_that_side_and_the_code(
    ws_state, caplog, stopped, how, code, side
):
    async def gateway_ends(state, tab, server_ws):
        if how == "drop":
            _websocket_for(state)._drop_ws(server_ws)
        elif how == "revoke":
            await close_from_server(server_ws, WSCloseCode.POLICY_VIOLATION, b"access revoked")
        else:
            stopped.set()
            await state.close_all_ws()

    _token, _opened, closed = await _one_tab(ws_state, caplog, gateway_ends)

    assert CLOSE_LINE.fullmatch(closed).groups() == (code, side), closed


@pytest.mark.asyncio
async def test_the_stop_reaches_the_tab_as_going_away(ws_state, caplog, stopped):
    """The tab itself receives 1001, which the page reads as an outage at once."""
    seen: list[object] = []

    async def gateway_stops(state, tab, server_ws):
        stopped.set()
        # The gateway's close waits for the tab's reply, which the tab sends
        # as it reads the close frame.
        closing = asyncio.ensure_future(state.close_ws_for_shutdown())
        frame = await _close_frame(tab)
        await await_until(closing, what="the stop's socket close")
        seen.append(frame.data)

    await _one_tab(ws_state, caplog, gateway_stops)

    assert seen == [1001]


@pytest.mark.asyncio
async def test_no_socket_opens_once_the_stop_has_begun(ws_state, stopped):
    """A tab reconnecting during the stop must not read "online" from a gateway
    whose listener is about to close: the upgrade is refused and nothing registers."""
    from aiohttp import WSServerHandshakeError

    from kiro_crew.dashboard.ws import api_ws

    app = _make_app(ws_state)
    app.middlewares.insert(0, token_auth.token_auth_middleware())
    app["allowed_origins"] = set()
    app.router.add_get("/api/ws", api_ws)
    async with TestClient(TestServer(app)) as client:
        origin = str(client.make_url("/")).rstrip("/")
        app["allowed_origins"].add(origin)
        client.session.headers["Origin"] = origin
        token = token_auth.generate_token("local-app")
        stopped.set()
        with pytest.raises(WSServerHandshakeError) as refused:
            await client.ws_connect("/api/ws", params={"token": token})

    assert refused.value.status == 503
    assert ws_state._ws_clients == []


@pytest.mark.asyncio
async def test_a_stop_during_the_upgrade_closes_the_socket_it_did_not_sweep(
    ws_state, stopped, monkeypatch
):
    """A tab whose upgrade is answered but still warming up when the stop sweeps the
    registered sockets must not register afterwards: it receives 1001 instead."""
    from kiro_crew.dashboard.handlers import source_providers
    from kiro_crew.dashboard.ws import api_ws

    warming, release = asyncio.Event(), asyncio.Event()

    async def slow_warm_up() -> None:
        warming.set()
        await await_until(release, what="the test's release")

    monkeypatch.setattr(source_providers, "ensure_gitlab_hosts_loaded", slow_warm_up)
    app = _make_app(ws_state)
    app.middlewares.insert(0, token_auth.token_auth_middleware())
    app["allowed_origins"] = set()
    app.router.add_get("/api/ws", api_ws)
    async with TestClient(TestServer(app)) as client:
        origin = str(client.make_url("/")).rstrip("/")
        app["allowed_origins"].add(origin)
        client.session.headers["Origin"] = origin
        token = token_auth.generate_token("local-app")
        tab = await await_until(
            asyncio.ensure_future(client.ws_connect("/api/ws", params={"token": token})),
            what="the upgrade",
        )
        await await_until(warming, what="the upgrade's warm-up")
        stopped.set()
        await await_until(asyncio.ensure_future(ws_state.close_ws_for_shutdown()), what="the stop")
        release.set()
        frame = await _close_frame(tab)
        await tab.close()

    assert frame.data == 1001
    assert ws_state._ws_clients == []


def test_forty_lines_in_a_minute_write_twenty_and_one_summary(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger=LOGGER)
    tab: dict = {}

    for _ in range(40):
        log_open(tab, 1)

    lines = _lines(caplog)
    assert len(lines) == ws_close_log.LINES_PER_MINUTE + 1
    assert "the rest are not logged" in lines[-1]
    monkeypatch.setattr(ws_close_log, "_window_start", ws_close_log._window_start - 60)
    log_open(tab, 1)
    assert _lines(caplog)[-1].startswith("ws: /api/ws open ")


def test_an_exception_names_its_class_unless_a_side_was_recorded(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    read_failed, dropped = LagTolerantWebSocketResponse(), LagTolerantWebSocketResponse()
    dropped[CLOSE_SIDE_KEY] = "server"

    for ws in (read_failed, dropped):
        log_open(ws, 1)
        note_exception(ws, ConnectionResetError())
        log_close(ws, 0, shutting_down=False)

    closes = [line for line in _lines(caplog) if " close " in line]
    assert [line.split(" side=")[1].split(" age=")[0] for line in closes] == [
        "exception ConnectionResetError",
        "server",
    ]


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[tuple[int, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append((record.levelno, record.getMessage()))


@pytest.mark.parametrize(("gate", "written"), [(logging.WARNING, True), (logging.ERROR, False)])
def test_the_lines_reach_the_gateway_log_at_its_default_level(gate, written):
    """``agent.log_level`` leaves the ``kiro_crew`` gate at WARNING; the lines still pass it."""
    gateway_log, crew, own = _Collect(), logging.getLogger("kiro_crew"), logging.getLogger(LOGGER)
    crew.addHandler(gateway_log)
    crew.setLevel(gate)
    own.setLevel(logging.NOTSET)
    try:
        ws = LagTolerantWebSocketResponse()
        log_open(ws, 1)
        log_close(ws, 0, shutting_down=True)
    finally:
        crew.removeHandler(gateway_log)

    levels = {level for level, _ in gateway_log.lines}
    assert (len(gateway_log.lines), levels) == ((2, {logging.INFO}) if written else (0, set()))
