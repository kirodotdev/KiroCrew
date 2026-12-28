"""The Slack SDK's idle Socket Mode drop is logged at WARNING, every other failure at ERROR.

Drives slack_sdk's real ``receive_messages`` and ``monitor_current_session`` loops over a
fake session, so a slack-sdk release that rewords the drop line fails here instead of
bringing the ERROR noise back unnoticed.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

import pytest
import websockets
from slack_sdk.socket_mode.websockets import SocketModeClient
from websockets.frames import Close

import kiro_crew.slack.socket_mode_proxy  # noqa: F401  installs the SDK logger filter
from kiro_crew.testing.wait import async_wait_until, await_until, finished

pytestmark = pytest.mark.asyncio

SDK_LOGGER = "slack_sdk.socket_mode.websockets"
DROP_LINE = "Failed to receive or enqueue a message: "
RECONNECT_LINE = "Failed to check the current session or reconnect to the server"


class _FakeSession:
    """A websocket whose ``recv`` ends the client's loop with one exception."""

    def __init__(self, client: SocketModeClient, exc: BaseException) -> None:
        self._client = client
        self._exc = exc
        self.close_code: int | None = None

    async def recv(self) -> str:
        self._client.closed = True
        raise self._exc


@contextlib.asynccontextmanager
async def _client() -> AsyncIterator[SocketModeClient]:
    """A client with no network, whose ``process_messages`` task is settled on exit.

    ``SocketModeClient.__init__`` starts that task, and a ``cancel()`` nobody awaits
    leaves it live at loop teardown, so the exit awaits it.
    """
    sdk = SocketModeClient(app_token="xapp-test-token", ping_interval=0)
    try:
        yield sdk
    finally:
        sdk.closed = True
        sdk.message_processor.cancel()
        await await_until(
            asyncio.gather(sdk.message_processor, return_exceptions=True),
            what="message processor settled",
        )


def _sdk_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == SDK_LOGGER]


async def _receive_once(client: SocketModeClient, caplog: pytest.LogCaptureFixture) -> None:
    """Run the SDK receive loop until it has logged the failed ``recv``.

    The record is the asserted state. The SDK backs off a whole second after a
    failure other than ``ConnectionClosedError``, so the loop is cancelled once the
    record has landed instead of waiting for it to notice ``closed``.
    """
    task = asyncio.ensure_future(client.receive_messages())
    try:
        await async_wait_until(
            lambda: any(r.getMessage().startswith(DROP_LINE) for r in _sdk_records(caplog)),
            describe=lambda: caplog.text,
        )
    finally:
        task.cancel()
        await await_until(asyncio.gather(task, return_exceptions=True), what="receive loop settled")


@pytest.mark.parametrize(
    "drop",
    [
        pytest.param(websockets.ConnectionClosedError(None, None), id="no-close-frame"),
        pytest.param(
            websockets.ConnectionClosedError(None, Close(1011, "keepalive ping timeout")),
            id="keepalive-ping-timeout",
        ),
        pytest.param(websockets.ConnectionClosedOK(Close(1000, ""), None), id="clean-close"),
    ],
)
async def test_recovered_idle_drop_is_logged_at_warning(
    caplog: pytest.LogCaptureFixture, drop: BaseException
) -> None:
    async with _client() as client:
        client.current_session = _FakeSession(client, drop)
        with caplog.at_level(logging.WARNING, logger=SDK_LOGGER):
            await _receive_once(client, caplog)
    records = _sdk_records(caplog)
    assert [(r.levelno, r.levelname) for r in records] == [(logging.WARNING, "WARNING")], records
    assert records[0].getMessage().startswith(DROP_LINE + type(drop).__name__), records


async def test_other_receive_failure_stays_error(caplog: pytest.LogCaptureFixture) -> None:
    async with _client() as client:
        client.current_session = _FakeSession(client, RuntimeError("boom"))
        with caplog.at_level(logging.WARNING, logger=SDK_LOGGER):
            await _receive_once(client, caplog)
    records = _sdk_records(caplog)
    assert [(r.levelno, r.levelname) for r in records] == [(logging.ERROR, "ERROR")], records
    assert records[0].getMessage().startswith(DROP_LINE + "RuntimeError"), records


async def test_reconnect_failure_stays_error(caplog: pytest.LogCaptureFixture) -> None:
    async with _client() as client:
        session = _FakeSession(client, RuntimeError("unused"))
        session.close_code = 1006
        client.current_session = session

        async def failing_reconnect() -> None:
            client.closed = True
            raise RuntimeError("wss url refused")

        client.connect_to_new_endpoint = failing_reconnect  # type: ignore[method-assign]
        with caplog.at_level(logging.WARNING, logger=SDK_LOGGER):
            await finished(
                client.monitor_current_session(), "monitor ends after the failed reconnect"
            )
    records = _sdk_records(caplog)
    assert [(r.levelno, r.levelname) for r in records] == [(logging.ERROR, "ERROR")], records
    assert records[0].getMessage().startswith(RECONNECT_LINE), records
