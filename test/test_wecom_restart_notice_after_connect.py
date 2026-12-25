"""WeCom: a message the shutdown gate spooled is told about once the WS is up.

Boot schedules the inbound-spool notice pass right after ``start_channels``
returns (``channel_boot.py``), but ``maybe_start_wecom`` only SCHEDULES the
WeCom long connection (``WeComClient.start`` creates the connect task). While
the socket is not up, ``WeComClient.send_proactive`` returns ``False`` and
``WeComTransport.send_message`` raises, so the pass records the entry as
unconfirmed and keeps it "for the next start" -- where the same order repeats.
Without a second pass once the socket is up, a WeCom user's refused message is
never answered and the age horizon deletes it unannounced.

This drives the real ``maybe_start_wecom``, the real ``WeComClient`` against a
loopback WebSocket server, the real ``WeComTransport``, the real spool and the
real ``_schedule_inbound_replay`` / ``_replay_spooled_inbound``. The server holds
the WebSocket handshake until the boot pass has finished, which is the order a
real network handshake gives on a WeCom-only gateway. It counts the notice
frames the server receives and the entries left on disk.
"""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from kiro_crew.messaging import inbound_spool as S
from kiro_crew.messaging import spool_notice_after_connect as after_connect
from kiro_crew.messaging.inbound_spool import InboundRoute, spool_refused_turn
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.wecom.gateway import maybe_start_wecom

_CEILING_S = 60.0
_PROXY_VARS = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy")


class _PassRecorder:
    """Stands in for ``_schedule_inbound_replay``: each pass runs until released."""

    def __init__(self, orch: Any) -> None:
        self._orch = orch
        self.releases: list[asyncio.Event] = []

    def __call__(self) -> None:
        release = asyncio.Event()
        self.releases.append(release)
        self._orch._inbound_replay_task = asyncio.get_running_loop().create_task(
            asyncio.wait_for(release.wait(), _CEILING_S)
        )

    async def finish(self) -> None:
        """Let the newest pass end; its done callbacks have run on return."""
        self.releases[-1].set()
        await asyncio.wait_for(self._orch._inbound_replay_task, _CEILING_S)


def _stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(after_connect, "shutdown_event", SimpleNamespace(is_set=lambda: True))


class _State:
    """The dashboard state the WeCom factory writes its badge and transport to."""

    def __init__(self) -> None:
        self.channel_transports: dict[str, Any] = {}
        self.wecom_connect_error = ""
        self._connected = False
        self.healthy = asyncio.Event()

    @property
    def wecom_connected(self) -> bool:
        return self._connected

    @wecom_connected.setter
    def wecom_connected(self, value: bool) -> None:
        self._connected = value
        if value:
            self.healthy.set()

    def register_channel_transport(self, transport: Any) -> None:
        self.channel_transports[transport.channel_type] = transport


class _Orch:
    """The orchestrator attributes the WeCom factory and the replay pass read."""

    # The real methods, as the gateway composes them (they run on its globals).
    _schedule_inbound_replay = GatewayOrchestrator._schedule_inbound_replay
    _replay_spooled_inbound = GatewayOrchestrator._replay_spooled_inbound

    def __init__(self, ws_url: str, state: _State) -> None:
        self._wecom_enabled = True
        self._wecom_bot_id = "bot-1"
        self._wecom_secret = "sec-1"
        self._owner_id = "Wei"
        self._approval_mode = None
        self.sessions = SimpleNamespace()
        self.ctx_builder = SimpleNamespace(hooks=None)
        self.conv_log = None
        self.dashboard_state = state
        self.slack = None
        self._inbound_replay_task: asyncio.Task[None] | None = None
        self._channel_transports_started = False
        self._cfg = SimpleNamespace(
            agent=SimpleNamespace(default_agent="", approval_mode="interactive"),
            wecom=SimpleNamespace(
                ws_url=ws_url,
                allowed_users=[{"userid": "Wei", "name": "W"}],
                allow_all_users=False,
                hard_threshold_pct=95.0,
                soft_threshold_pct=80.0,
            ),
            messaging=SimpleNamespace(
                idle_reset_minutes=0, daily_reset_hour=-1, dm_scope="per_user"
            ),
        )


@pytest.fixture()
def spool_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(S, "data_home", lambda: tmp_path)
    return tmp_path / "inbound-spool" / "refused.jsonl"


@pytest.fixture()
def loopback_only(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in _PROXY_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("kiro_crew.http_proxy._system_proxies", dict)
    monkeypatch.setattr("kiro_crew.wecom.gateway._resolve_proxy", lambda: "")
    monkeypatch.setattr("kiro_crew.wecom.gateway.live.snapshot", lambda: None)
    real_getaddrinfo = socket.getaddrinfo

    def _only_loopback(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in ("127.0.0.1", "localhost"):
            raise OSError(f"refused name lookup for {host!r} (loopback only)")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _only_loopback)


def _entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@pytest.mark.asyncio
@pytest.mark.usefixtures("loopback_only")
async def test_a_spooled_wecom_message_is_noticed_once_the_connection_is_up(
    spool_home: Path,
) -> None:
    # The previous run's shutdown gate refused one WeCom DM and spooled it.
    assert await spool_refused_turn(
        channel_type="wecom",
        route=InboundRoute(
            conversation_id="Wei", text="deploy the hotfix", user_id="Wei", message_id="m-1"
        ),
    )
    assert len(_entries(spool_home)) == 1

    handshake = asyncio.Event()  # released once the boot pass has run
    frames: list[dict[str, Any]] = []
    notice_seen = asyncio.Event()

    async def _handle(request: web.Request) -> web.WebSocketResponse:
        await asyncio.wait_for(handshake.wait(), _CEILING_S)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        while True:
            msg = await ws.receive()
            if msg.type != aiohttp.WSMsgType.TEXT:
                break
            frame = json.loads(msg.data)
            frames.append(frame)
            # WeCom answers the subscribe; the client is healthy only once it does.
            if frame.get("cmd") == "aibot_subscribe":
                await ws.send_json({"headers": frame["headers"], "errcode": 0, "errmsg": "ok"})
                continue
            if frame.get("cmd") == "aibot_send_msg":
                notice_seen.set()
                await ws.send_json({"headers": frame["headers"], "errcode": 0, "errmsg": "ok"})
        return ws

    app = web.Application()
    app.router.add_get("/ws", _handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]

    state = _State()
    orch = _Orch(f"ws://127.0.0.1:{port}/ws", state)
    client = None
    try:
        # Boot, in channel_boot's order: start the channel, mark the transports
        # started, schedule the notice pass.
        client = await maybe_start_wecom(orch)  # type: ignore[arg-type]
        assert client is not None
        orch._channel_transports_started = True
        orch._schedule_inbound_replay()
        boot_pass = orch._inbound_replay_task
        assert boot_pass is not None
        await asyncio.wait_for(boot_pass, _CEILING_S)

        # The boot pass ran before the socket was up: nothing sent, entry kept.
        assert [f for f in frames if f.get("cmd") == "aibot_send_msg"] == []
        assert len(_entries(spool_home)) == 1

        # The handshake completes; the client subscribes and reports healthy.
        handshake.set()
        await asyncio.wait_for(state.healthy.wait(), _CEILING_S)
        latest = orch._inbound_replay_task
        assert latest is not None
        await asyncio.wait_for(latest, _CEILING_S)

        notices = [f for f in frames if f.get("cmd") == "aibot_send_msg"]
        assert len(notices) == 1, (
            "the spooled WeCom message was never noticed once the connection came up; "
            f"frames the server saw: {[f.get('cmd') for f in frames]}"
        )
        assert notices[0]["body"]["chatid"] == "Wei"
        assert "deploy the hotfix" in notices[0]["body"]["markdown"]["content"]
        assert _entries(spool_home) == []
    finally:
        handshake.set()
        if client is not None:
            await asyncio.wait_for(client.close(), _CEILING_S)
        await asyncio.wait_for(runner.cleanup(), _CEILING_S)


@pytest.mark.asyncio
@pytest.mark.usefixtures("loopback_only")
@pytest.mark.parametrize(
    ("transports_started", "admission_closed", "stopping"),
    [
        pytest.param(False, False, False, id="channels-still-starting"),
        pytest.param(True, True, False, id="admission-closed"),
        pytest.param(True, False, True, id="gateway-stopping"),
    ],
)
async def test_a_healthy_connection_that_cannot_notice_starts_no_extra_pass(
    spool_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    transports_started: bool,
    admission_closed: bool,
    stopping: bool,
) -> None:
    """A healthy transition schedules nothing of its own while the channels are
    still starting (the boot pass, which runs after it, owns that replay), while
    the gateway is stopping (shutdown has already cancelled the pass, and turn
    admission closes only later in the drain), or while turn admission is
    closed for an update pause (the update resume runs its own pass on
    reopening)."""
    frames: list[dict[str, Any]] = []

    async def _handle(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        while True:
            msg = await ws.receive()
            if msg.type != aiohttp.WSMsgType.TEXT:
                break
            frame = json.loads(msg.data)
            frames.append(frame)
            # WeCom answers the subscribe; the client is healthy only once it does.
            if frame.get("cmd") == "aibot_subscribe":
                await ws.send_json({"headers": frame["headers"], "errcode": 0, "errmsg": "ok"})
        return ws

    app = web.Application()
    app.router.add_get("/ws", _handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]

    state = _State()
    orch = _Orch(f"ws://127.0.0.1:{port}/ws", state)
    orch._channel_transports_started = transports_started
    orch.sessions = SimpleNamespace(admission_closed=admission_closed)
    if stopping:
        _stopping(monkeypatch)
    client = None
    try:
        client = await maybe_start_wecom(orch)  # type: ignore[arg-type]
        assert client is not None
        await asyncio.wait_for(state.healthy.wait(), _CEILING_S)
        assert orch._inbound_replay_task is None
    finally:
        if client is not None:
            await asyncio.wait_for(client.close(), _CEILING_S)
        await asyncio.wait_for(runner.cleanup(), _CEILING_S)


@pytest.mark.asyncio
@pytest.mark.usefixtures("loopback_only")
async def test_a_connection_lost_before_boot_finishes_is_retried_on_the_next_one(
    spool_home: Path,
) -> None:
    """A healthy transition while the channels are still starting does not use up
    the extra pass: when that connection drops before the boot pass and the next
    one comes up after it, that next one schedules the pass, and only once."""
    handshake = asyncio.Event()  # never released: the real socket stays down

    async def _handle(request: web.Request) -> web.WebSocketResponse:
        await asyncio.wait_for(handshake.wait(), _CEILING_S)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        return ws

    app = web.Application()
    app.router.add_get("/ws", _handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]

    state = _State()
    orch = _Orch(f"ws://127.0.0.1:{port}/ws", state)
    passes = _PassRecorder(orch)
    orch._schedule_inbound_replay = passes  # type: ignore[method-assign]
    client = None
    try:
        client = await maybe_start_wecom(orch)  # type: ignore[arg-type]
        assert client is not None and client.on_status is not None
        client.on_status(True, "")  # up while the channels are still starting
        client.on_status(False, "closed")  # down before the boot pass
        orch._channel_transports_started = True
        assert passes.releases == []
        client.on_status(True, "")  # up again after the boot pass
        assert len(passes.releases) == 1
        await passes.finish()
        client.on_status(False, "closed")
        client.on_status(True, "")  # a later reconnect schedules nothing more
        assert len(passes.releases) == 1

        # A fresh client: a drop while its pass runs owes it another pass.
        await asyncio.wait_for(client.close(), _CEILING_S)
        client = await maybe_start_wecom(orch)  # type: ignore[arg-type]
        assert client is not None and client.on_status is not None
        client.on_status(True, "")
        assert len(passes.releases) == 2
        client.on_status(False, "closed")  # drops while the pass runs
        await passes.finish()
        assert len(passes.releases) == 2
        client.on_status(True, "")  # the next connection runs it again
        assert len(passes.releases) == 3
        client.on_status(False, "closed")  # drops and comes back while it runs
        client.on_status(True, "")
        assert len(passes.releases) == 3
        await passes.finish()
        assert len(passes.releases) == 4
        await passes.finish()  # up the whole time: the debt is paid
        client.on_status(False, "closed")
        client.on_status(True, "")
        assert len(passes.releases) == 4
    finally:
        handshake.set()
        if client is not None:
            await asyncio.wait_for(client.close(), _CEILING_S)
        await asyncio.wait_for(runner.cleanup(), _CEILING_S)


async def _held_server(
    handshake: asyncio.Event, frames: list[dict[str, Any]]
) -> tuple[web.AppRunner, int]:
    """A loopback WeCom server that holds each handshake until *handshake* is set."""

    async def _handle(request: web.Request) -> web.WebSocketResponse:
        await asyncio.wait_for(handshake.wait(), _CEILING_S)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        while True:
            msg = await ws.receive()
            if msg.type != aiohttp.WSMsgType.TEXT:
                break
            frame = json.loads(msg.data)
            frames.append(frame)
            # WeCom answers the subscribe; the client is healthy only once it does.
            if frame.get("cmd") == "aibot_subscribe":
                await ws.send_json({"headers": frame["headers"], "errcode": 0, "errmsg": "ok"})
                continue
            if frame.get("cmd") == "aibot_send_msg":
                await ws.send_json({"headers": frame["headers"], "errcode": 0, "errmsg": "ok"})
        return ws

    app = web.Application()
    app.router.add_get("/ws", _handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    return runner, runner.addresses[0][1]


def _notices(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [f for f in frames if f.get("cmd") == "aibot_send_msg"]


async def _spool_one() -> None:
    assert await spool_refused_turn(
        channel_type="wecom",
        route=InboundRoute(
            conversation_id="Wei", text="deploy the hotfix", user_id="Wei", message_id="m-1"
        ),
    )


async def _boot(orch: _Orch) -> tuple[Any, asyncio.Task[None]]:
    """channel_boot's order: start the channel, mark the transports started, run the pass."""
    client = await maybe_start_wecom(orch)  # type: ignore[arg-type]
    assert client is not None and client.on_status is not None
    orch._channel_transports_started = True
    orch._schedule_inbound_replay()
    boot_pass = orch._inbound_replay_task
    assert boot_pass is not None
    await asyncio.wait_for(boot_pass, _CEILING_S)
    return client, boot_pass


@pytest.mark.asyncio
@pytest.mark.usefixtures("loopback_only")
async def test_failed_tries_then_a_connection_notice_once_and_reconnects_add_none(
    spool_home: Path,
) -> None:
    await _spool_one()
    handshake = asyncio.Event()
    frames: list[dict[str, Any]] = []
    runner, port = await _held_server(handshake, frames)
    state = _State()
    orch = _Orch(f"ws://127.0.0.1:{port}/ws", state)
    client = None
    try:
        client, boot_pass = await _boot(orch)
        assert len(_entries(spool_home)) == 1
        for _ in range(3):  # failed tries before the first healthy connection
            client.on_status(False, "connect failed")
        assert orch._inbound_replay_task is boot_pass
        handshake.set()
        await asyncio.wait_for(state.healthy.wait(), _CEILING_S)
        connect_pass = orch._inbound_replay_task
        assert connect_pass is not None and connect_pass is not boot_pass
        await asyncio.wait_for(connect_pass, _CEILING_S)
        assert len(_notices(frames)) == 1
        assert _entries(spool_home) == []
        client.on_status(False, "closed")  # a later drop and reconnect
        client.on_status(True, "")
        assert orch._inbound_replay_task is connect_pass
        assert len(_notices(frames)) == 1
    finally:
        handshake.set()
        if client is not None:
            await asyncio.wait_for(client.close(), _CEILING_S)
        await asyncio.wait_for(runner.cleanup(), _CEILING_S)


@pytest.mark.asyncio
@pytest.mark.usefixtures("loopback_only")
async def test_a_connection_that_never_comes_up_before_shutdown_keeps_the_entry(
    spool_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No connection before the stop: nothing is sent, the entry stays on disk for
    the next start, and a healthy report that lands during the stop runs no pass."""
    await _spool_one()
    handshake = asyncio.Event()  # never released before the stop
    frames: list[dict[str, Any]] = []
    runner, port = await _held_server(handshake, frames)
    orch = _Orch(f"ws://127.0.0.1:{port}/ws", _State())
    client = None
    _stopping(monkeypatch)
    try:
        client, boot_pass = await _boot(orch)
        client.on_status(True, "")
        assert orch._inbound_replay_task is boot_pass
        assert _notices(frames) == []
        assert len(_entries(spool_home)) == 1
    finally:
        handshake.set()
        if client is not None:
            await asyncio.wait_for(client.close(), _CEILING_S)
        await asyncio.wait_for(runner.cleanup(), _CEILING_S)


@pytest.mark.asyncio
@pytest.mark.usefixtures("loopback_only")
async def test_a_restart_with_no_waiting_message_sends_no_notice(spool_home: Path) -> None:
    handshake = asyncio.Event()
    frames: list[dict[str, Any]] = []
    runner, port = await _held_server(handshake, frames)
    state = _State()
    orch = _Orch(f"ws://127.0.0.1:{port}/ws", state)
    client = None
    try:
        client, boot_pass = await _boot(orch)
        handshake.set()
        await asyncio.wait_for(state.healthy.wait(), _CEILING_S)
        connect_pass = orch._inbound_replay_task
        assert connect_pass is not None
        await asyncio.wait_for(connect_pass, _CEILING_S)
        assert _notices(frames) == []
        assert _entries(spool_home) == []
    finally:
        handshake.set()
        if client is not None:
            await asyncio.wait_for(client.close(), _CEILING_S)
        await asyncio.wait_for(runner.cleanup(), _CEILING_S)


@pytest.mark.asyncio
@pytest.mark.usefixtures("loopback_only")
async def test_a_clean_close_while_the_notice_is_unacknowledged_is_retried(
    spool_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server closes a long-lived socket cleanly while the notice waits for its
    acknowledgement. The client reconnects at once through its clean-close path;
    that drop must still reach the bookkeeping, so the unconfirmed notice is sent
    again on the next connection instead of being counted as paid."""
    # A clean close counts as a healthy run however short, and an unacknowledged
    # send gives up quickly instead of after the production bound.
    monkeypatch.setattr("kiro_crew.wecom.client._MIN_HEALTHY_CONN_SECS", 0.0)
    monkeypatch.setattr("kiro_crew.wecom.client._PUSH_ACK_TIMEOUT_SECS", 1.0)
    await _spool_one()
    handshake = asyncio.Event()
    connections: list[list[dict[str, Any]]] = []
    acked = asyncio.Event()

    async def _handle(request: web.Request) -> web.WebSocketResponse:
        await asyncio.wait_for(handshake.wait(), _CEILING_S)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        frames: list[dict[str, Any]] = []
        connections.append(frames)
        first = len(connections) == 1
        while True:
            msg = await ws.receive()
            if msg.type != aiohttp.WSMsgType.TEXT:
                break
            frame = json.loads(msg.data)
            frames.append(frame)
            # WeCom answers the subscribe; the client is healthy only once it does.
            if frame.get("cmd") == "aibot_subscribe":
                await ws.send_json({"headers": frame["headers"], "errcode": 0, "errmsg": "ok"})
                continue
            if frame.get("cmd") != "aibot_send_msg":
                continue
            if first:
                await ws.close()  # clean close, the notice left unacknowledged
                break
            await ws.send_json({"headers": frame["headers"], "errcode": 0, "errmsg": "ok"})
            acked.set()
        return ws

    app = web.Application()
    app.router.add_get("/ws", _handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    state = _State()
    orch = _Orch(f"ws://127.0.0.1:{port}/ws", state)
    client = None
    try:
        client, _boot_pass = await _boot(orch)
        handshake.set()
        await asyncio.wait_for(acked.wait(), _CEILING_S)
        latest = orch._inbound_replay_task
        assert latest is not None
        await asyncio.wait_for(latest, _CEILING_S)
        assert len(connections) >= 2
        assert len(_notices(connections[0])) == 1  # sent, never acknowledged
        assert sum(len(_notices(c)) for c in connections[1:]) == 1
        assert _entries(spool_home) == []
    finally:
        handshake.set()
        if client is not None:
            await asyncio.wait_for(client.close(), _CEILING_S)
        await asyncio.wait_for(runner.cleanup(), _CEILING_S)


@pytest.mark.asyncio
@pytest.mark.usefixtures("loopback_only")
async def test_failed_reconnects_after_a_clean_close_show_their_real_error(
    spool_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clean-close drop report must not mask what comes next: when the
    reconnects after it fail, the badge shows their real error, not the generic
    clean-close line, for the rest of the outage."""
    monkeypatch.setattr("kiro_crew.wecom.client._MIN_HEALTHY_CONN_SECS", 0.0)
    errors: list[str] = []
    real_error = asyncio.Event()

    class _ErrorState(_State):
        def __setattr__(self, name: str, value: Any) -> None:
            object.__setattr__(self, name, value)
            if name == "wecom_connect_error" and value:
                errors.append(value)
                if "403" in value:
                    real_error.set()

    connections = 0

    async def _handle(request: web.Request) -> web.StreamResponse:
        nonlocal connections
        connections += 1
        if connections > 1:  # every reconnect is refused at the handshake
            return web.Response(status=403, text="forbidden")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        msg = await ws.receive()  # the subscribe frame, accepted, then a clean close
        assert msg.type == aiohttp.WSMsgType.TEXT
        frame = json.loads(msg.data)
        await ws.send_json({"headers": frame["headers"], "errcode": 0, "errmsg": "ok"})
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_get("/ws", _handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    state = _ErrorState()
    orch = _Orch(f"ws://127.0.0.1:{port}/ws", state)
    client = None
    try:
        client = await maybe_start_wecom(orch)  # type: ignore[arg-type]
        assert client is not None
        await asyncio.wait_for(state.healthy.wait(), _CEILING_S)
        await asyncio.wait_for(real_error.wait(), _CEILING_S)
        assert state.wecom_connected is False
        assert errors[0] == "server closed the connection; reconnecting"
        assert "403" in state.wecom_connect_error
    finally:
        if client is not None:
            await asyncio.wait_for(client.close(), _CEILING_S)
        await asyncio.wait_for(runner.cleanup(), _CEILING_S)
