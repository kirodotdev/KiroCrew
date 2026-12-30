"""An engine's connect does not fail because gatewayd restarts under it (switch on).

The stub half runs the REAL stub process against scripted gatewayds that share one
endpoint, as a stub-change restart leaves them: the first ends at a chosen point of the
connect, the second serves. The daemon half checks that a stopping gatewayd leaves the
connect's requests unanswered instead of failing them.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_mcp_gateway_daemon_composition_contract as contract
from test_mcp_gateway_backend_coverage import _make_backend
from test_mcp_gateway_daemon_composition_contract import peer_ok, sel  # noqa: F401 -- fixtures

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import (
    gatewayd_fabric,
    http_front,
    http_rule,
    stub,
    stub_bridge,
    stub_connect_fabric,
    stub_link,
    transport,
)
from kiro_crew.mcp_gateway.admission import SpawnGateClosed
from kiro_crew.mcp_gateway.backend import BackendGone
from kiro_crew.mcp_gateway.daemon import admission_protocol
from kiro_crew.testing.wait import async_wait_until, finished

_CAPS = ["ensure_backend", "spawn_queue", "poolable_ack", "tenant_nonce"]
_INIT_RESULT = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "f"}}

pytestmark = pytest.mark.xdist_group("mcp_gateway")


class _Conn:
    """One stub connection, seen from the scripted gatewayd."""

    def __init__(self, reader: Any, writer: Any) -> None:
        self.reader, self.writer = reader, writer

    async def read(self) -> dict[str, Any]:
        while True:
            line = await self.reader.readline()
            if not line:
                return {}
            msg = json.loads(line)
            if msg.get("type") != "ping":
                return msg

    async def send(self, frame: dict[str, Any]) -> None:
        self.writer.write(json.dumps(frame).encode() + b"\n")
        await self.writer.drain()

    async def result(self, msg: dict[str, Any], result: dict[str, Any]) -> None:
        await self.send({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    async def register(self) -> None:
        frame = await self.read()
        assert frame["type"] == "register"
        reply = {"type": "registered", "capabilities": _CAPS}
        await self.send({**reply, "fingerprint": frame.get("stub_code_fingerprint")})
        assert (await self.read())["type"] == "ensure_backend"


async def _serve_all(conn: _Conn) -> None:
    """The next gatewayd, once the stub registered: admits it and answers what it is asked."""
    await conn.send({"type": "ready"})
    while msg := await conn.read():
        if "id" in msg:
            result = _INIT_RESULT if msg["method"] == "initialize" else {"tools": [{"name": "t"}]}
            await conn.result(msg, result)


class _Engine:
    """The engine's side: the real stub process and a gatewayd that restarts once."""

    def __init__(self, sock: Path, tmp_path: Path, first: Callable[[_Conn], Awaitable[None]]):
        self.sock, self.tmp_path, self.first = sock, tmp_path, first
        #: The stub registered with the next gatewayd.
        self.registered_again = asyncio.Event()
        self.registers = 0
        self.tasks: list[asyncio.Task[None]] = []
        self.proc: Any = None
        self.server: Any = None

    async def _on_connect(self, reader: Any, writer: Any) -> None:
        self.registers += 1
        conn = _Conn(reader, writer)
        try:
            if self.registers == 1:
                await self.first(conn)
            else:
                await conn.register()
                self.registered_again.set()
                await _serve_all(conn)
        finally:
            writer.close()

    async def __aenter__(self) -> "_Engine":
        def accept(reader: Any, writer: Any) -> None:
            loop = asyncio.get_running_loop()
            self.tasks.append(loop.create_task(self._on_connect(reader, writer)))

        transport.prepare_dir(self.sock)
        self.server = await transport.serve(self.sock, accept, limit=1 << 20)
        flags = {
            "--server": "fake",
            "--agent": "probe",
            "--target-command": sys.executable,
            "--target-args": "never-started.py",
            "--work-dir": str(self.tmp_path),
            "--socket": str(self.sock),
            "--sandbox-mode": "off",
            "--approval-mode": "auto",
        }
        argv = [part for pair in flags.items() for part in pair]
        env = {**os.environ, "KIROCREW_HOME": str(self.tmp_path / "home")}
        env["KIROCREW_SESSION_KEY"] = "dashboard:connect"
        self.proc = await asyncio.create_subprocess_exec(
            *(sys.executable, "-m", "kiro_crew.mcp_gateway.stub", *argv, "--poolable"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=str(self.tmp_path),
            env=env,
        )
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        if self.proc.returncode is None:
            self.proc.kill()
        await self.proc.wait()
        self.server.close()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def send(self, method: str, req_id: int) -> None:
        frame = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": {}}
        self.proc.stdin.write(json.dumps(frame).encode() + b"\n")
        await self.proc.stdin.drain()

    async def answer(self) -> dict[str, Any]:
        line = await finished(self.proc.stdout.readline(), "the stub's answer")
        return json.loads(line) if line else {}


@pytest.fixture
def fabric_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Off also in the lane that turns the switch on for the whole suite."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


@pytest.fixture
def engine(short_sock_dir: Path, tmp_path: Path) -> Callable[..., _Engine]:
    return lambda first: _Engine(Path(short_sock_dir) / "gw.sock", tmp_path, first)


@pytest.mark.asyncio
async def test_a_stop_before_the_verdict_holds_the_connect(runtime_fabric_on, engine) -> None:
    """The gate closed under a waiting stub: it waits for the next gatewayd, and connects."""
    async with engine(lambda conn: conn.register()) as e:
        await e.send("initialize", 1)
        assert await e.answer() == {"jsonrpc": "2.0", "id": 1, "result": _INIT_RESULT}
        assert e.registers == 2


@pytest.mark.asyncio
async def test_a_stop_before_initialize_was_read_holds_the_connect(
    runtime_fabric_on, engine
) -> None:
    """Sent only once the stub registered again: nothing but the hold brings it that far."""

    async def first(conn: _Conn) -> None:
        await conn.register()
        await conn.send({"type": "ready"})

    async with engine(first) as e:
        await finished(e.registered_again.wait(), "the stub registering with the next gatewayd")
        await e.send("initialize", 1)
        assert await e.answer() == {"jsonrpc": "2.0", "id": 1, "result": _INIT_RESULT}
        await e.send("tools/list", 2)
        assert (await e.answer())["result"] == {"tools": [{"name": "t"}]}


async def _ends_inside_the_lists(conn: _Conn) -> None:
    await conn.register()
    await conn.send({"type": "ready"})
    await conn.result(await conn.read(), _INIT_RESULT)
    assert [(await conn.read())["method"] for _ in range(2)] == ["tools/list", "tools/call"]


@pytest.mark.asyncio
async def test_an_unanswered_list_is_sent_to_the_next_gatewayd(runtime_fabric_on, engine) -> None:
    """The list changed nothing, so it is asked again; the call may have run, so it is not."""
    async with engine(_ends_inside_the_lists) as e:
        await e.send("initialize", 1)
        assert "result" in await e.answer()
        await e.send("tools/list", 2)
        await e.send("tools/call", 3)
        answers = {a["id"]: a for a in [await e.answer(), await e.answer()]}
        assert answers[2]["result"] == {"tools": [{"name": "t"}]}
        assert answers[3]["error"]["code"] == -32603


@pytest.mark.asyncio
async def test_off_an_unanswered_list_fails_as_on_main(fabric_off, engine) -> None:
    async with engine(_ends_inside_the_lists) as e:
        await e.send("initialize", 1)
        assert "result" in await e.answer()
        await e.send("tools/list", 2)
        await e.send("tools/call", 3)
        answers = [await e.answer(), await e.answer()]
        assert {a["id"]: a["error"]["code"] for a in answers} == {2: -32603, 3: -32603}


@pytest.mark.asyncio
async def test_the_hold_is_bounded_below_the_engines_connect_timeout(monkeypatch) -> None:
    """No gatewayd comes back: the hold ends at its bound, and the stub starts the server."""
    clock = [0.0]

    async def _wait(_stop: asyncio.Event, delay: float) -> bool:
        clock[0] += delay
        return True

    refused = AsyncMock(side_effect=stub_link.FallbackRequestedError("connect failed"))
    monkeypatch.setattr(stub_link, "_reconnect_now", lambda: clock[0])
    monkeypatch.setattr(stub_link, "_reconnect_wait", _wait)
    monkeypatch.setattr(stub, "handshake", refused)
    held = await stub_connect_fabric.hold_connect(
        "gw.sock", {}, asyncio.Event(), poolable=True, server="fake", pool_label="fake"
    )
    assert held is None and refused.await_count > 1
    assert stub_connect_fabric.CONNECT_HOLD_SECS <= clock[0] < 40.0


@pytest.mark.asyncio
async def test_an_engine_that_goes_with_gatewayd_leaves_no_stub_reconnecting() -> None:
    """A gateway's stop ends both at once: the bridge names the lost connection first and
    then reads the engine's end of input, which no later reader sees again."""
    stop = asyncio.Event()
    session = stub_connect_fabric.ConnectSession(stop)
    lines: asyncio.Queue[bytes] = asyncio.Queue()
    session._line_q = lines
    from_gatewayd = asyncio.StreamReader()
    writer = MagicMock(drain=AsyncMock(), wait_closed=AsyncMock())
    bridge = asyncio.ensure_future(
        stub_bridge.run_bridge(from_gatewayd, writer, stop, session=session)
    )
    await async_wait_until(lambda: lines._getters)  # both pumps wait for a line
    from_gatewayd.feed_eof()
    lines.put_nowait(b"")
    await finished(bridge, "the bridge to end")
    assert session.reason not in session.RECONNECTABLE


@pytest.mark.asyncio
async def test_a_reconnect_ends_when_the_engine_closes_its_input(tmp_path: Path) -> None:
    stop = asyncio.Event()
    session = stub_connect_fabric.ConnectSession(stop)
    session.captured_init, session.reason = b"{}\n", "socket_eof"
    session._line_q = asyncio.Queue()
    reconnect = asyncio.ensure_future(
        stub_link._reconnect_while_draining(
            str(tmp_path / "no-gatewayd.sock"), {}, session, stop, poolable=True, pool_label="p"
        )
    )
    session._line_q.put_nowait(b"")
    assert await finished(reconnect, "the reconnect to give up") is None


def test_a_list_is_sent_again_once_and_never_after_a_silent_gatewayd() -> None:
    session = stub_connect_fabric.ConnectSession(asyncio.Event())
    session.captured_init = b"{}\n"
    line = b'{"id":2,"method":"tools/list"}\n'

    def lose(req_id: int, reason: str) -> list[int]:
        session.note_outbound(line, {"id": req_id, "method": "tools/list"})
        session.reason = reason
        return stub_connect_fabric.resend_lists(session, [req_id])

    assert lose(2, "socket_eof") == [] and session._head == [line]
    assert lose(2, "socket_eof") == [2]
    assert lose(3, "peer_dead") == [3]


@pytest.fixture
def stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(http_front._STATE, "stopping", True)


async def _refuse() -> MagicMock:
    writer = MagicMock(drain=AsyncMock())
    await admission_protocol._refuse_ensure_backend(
        SpawnGateClosed("spawn gate closed for drain"),
        writer,
        MagicMock(),
        exclusive=False,
        caller=None,
        pool_key=MagicMock(human_readable=lambda: "fake"),
        admission=None,
    )
    return writer


@pytest.mark.asyncio
async def test_a_stopping_gatewayd_gives_a_waiting_stub_no_verdict(
    runtime_fabric_on, stopping
) -> None:
    assert not (await _refuse()).write.called


@pytest.mark.asyncio
async def test_off_a_waiting_stub_is_refused_for_capacity_as_on_main(fabric_off, stopping) -> None:
    frame = json.loads((await _refuse()).write.call_args.args[0])
    assert (frame["type"], frame["class"]) == ("rejected", "capacity")


@pytest.mark.usefixtures("peer_ok", "sel", "runtime_fabric_on", "stopping")
@pytest.mark.parametrize("method", ["initialize", "tools/list", "tools/call"])
@pytest.mark.asyncio
async def test_a_request_that_meets_a_dead_server_in_the_stop(monkeypatch, method: str) -> None:
    """No server can replace it: a connect's request is left unanswered, a call is failed.

    Either way the handler returns with the next frame unread, which closes the connection.
    """
    backend = contract._backend()
    backend.forward_from_stub = AsyncMock(side_effect=BackendGone("exit rc=1"))
    respawn = AsyncMock(return_value=None)
    monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(backend, True)))
    monkeypatch.setattr(gw, "_respawn_backend_for_stub", respawn)
    request = {"jsonrpc": "2.0", "id": 7, "method": method}
    unread = {"jsonrpc": "2.0", "id": 8, "method": "tools/list"}
    reader = contract._Reader(contract._register(), {"type": "ensure_backend"}, request, unread)
    writer = contract._Writer()
    await contract._handle(reader, writer, contract._pool())
    assert (respawn.await_count, reader.remaining) == (1, 1)
    frames = [json.loads(line) for line in writer.writes]
    assert [f["type"] for f in frames[:2]] == ["registered", "ready"]
    failed = [(f["id"], f["error"]["message"]) for f in frames[2:]]
    assert failed == ([(7, "backend gone: exit rc=1")] if method == "tools/call" else [])


@pytest.mark.parametrize("stops", [True, False], ids=["stopping", "serving"])
@pytest.mark.asyncio
async def test_a_stopping_front_opens_no_shared_session(monkeypatch, stops: bool) -> None:
    """A session opened ahead and cut by the stop is the next daemon's to open."""
    asked: list[str] = []

    async def serve(_reader: Any, writer: Any, _identity: Any) -> None:
        asked.append("opened")
        writer.close()  # no server here

    monkeypatch.setitem(http_front._STATE, "stopping", stops)
    monkeypatch.setitem(http_front._STATE, "serve", serve)
    registers = {"fake": {"type": "register", "server_name": "fake"}}
    grant = http_front._Grant(MagicMock(), os.getpid(), None, "stub-token", registers)
    grant.rule = http_rule.NOT_IN_FORCE
    assert await finished(http_front._open_virtual(grant, "fake"), "the open") is None
    assert asked == ([] if stops else ["opened"])


async def _answers_when_the_server_dies(app_fetch: bool = False) -> list[int | str]:
    """What stub ``s1`` is sent when its server exits before it answered anything.

    The id of each answer, and ``"closed"`` where its connection is closed.
    """
    from kiro_crew.mcp_gateway.backend import _PendingRequest

    backend = _make_backend()
    inbox = await backend.attach_stub("s1")
    backend._init_pending.append(("s1", 1))
    for fid, asker, req_id, method in (
        ("i", "__init__", 0, "initialize"),
        ("l", "s1", 2, "tools/list"),
        ("c", "s1", 3, "tools/call"),
    ):
        backend._pending_requests[fid] = _PendingRequest(
            stub_uuid=asker, original_id=req_id, method=method
        )
    if app_fetch:
        backend._apps_tasks.add(MagicMock(done=lambda: False))
    await backend._broadcast_backend_gone("exit rc=1")
    sent = [inbox.get_nowait() for _ in range(inbox.qsize())]
    return [json.loads(frame)["id"] if frame else "closed" for frame in sent]


@pytest.mark.asyncio
async def test_a_server_that_dies_in_the_stop_leaves_the_connect_unanswered(
    runtime_fabric_on, stopping
) -> None:
    """A server start cut by the restart is the next gatewayd's to make; a call is failed.

    The connection closes behind that error, so the stop's drain does not wait for it.
    """
    assert await _answers_when_the_server_dies() == [3, "closed"]


@pytest.mark.asyncio
async def test_an_app_result_still_on_its_way_keeps_the_connection(
    runtime_fabric_on, stopping
) -> None:
    assert await _answers_when_the_server_dies(app_fetch=True) == [3]


@pytest.mark.asyncio
async def test_the_stub_writer_closes_the_connection_behind_what_was_queued(
    runtime_fabric_on,
) -> None:
    inbox: asyncio.Queue[bytes] = asyncio.Queue()
    for frame in (b"answer\n", b"", b"late\n"):
        inbox.put_nowait(frame)
    writer = MagicMock(drain=AsyncMock(), _mc_write_lock=None)
    await finished(gw._drain_inbox_to_stub(inbox, writer), "the stub writer")
    assert [c[0] for c in writer.method_calls] == ["write", "drain", "close"]


@pytest.mark.asyncio
async def test_a_server_that_dies_with_no_stop_fails_its_connect(runtime_fabric_on) -> None:
    assert not gatewayd_fabric.leaves_to_next_daemon("initialize")
    assert sorted(await _answers_when_the_server_dies()) == [1, 2, 3]


def test_a_reconnecting_persons_stub_keeps_its_queue_priority(monkeypatch, tmp_path) -> None:
    from kiro_crew.start_priority import START_PRIORITY_ENV, StartPriority

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    monkeypatch.setenv(START_PRIORITY_ENV, StartPriority.FOREGROUND.value)
    argv = ["--server", "echo-mcp", "--agent", "a", "--target-command", sys.executable]
    args = stub._parse_args([*argv, "--work-dir", str(tmp_path)])
    first, again = stub.build_register_payload(args), stub.build_register_payload(args)
    assert first["start_priority"] == StartPriority.FOREGROUND.value
    assert again["origin"] == "person"


def test_a_reconnecting_conductors_stub_keeps_its_queue_priority(monkeypatch, tmp_path) -> None:
    """The Register frame is built again for the next gatewayd, from the same start."""
    from kiro_crew.call_origin import ORIGIN_ENV

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    monkeypatch.setenv(ORIGIN_ENV, "conductor")
    argv = ["--server", "echo-mcp", "--agent", "a", "--target-command", sys.executable]
    args = stub._parse_args([*argv, "--work-dir", str(tmp_path)])
    first, again = stub.build_register_payload(args), stub.build_register_payload(args)
    assert first["origin"] == again["origin"] == "conductor"
    assert ORIGIN_ENV not in os.environ, "a server the stub starts inherits none"


# -- what is kept to be sent again ----------------------------------------------
def _list(req_id: int, pad: int = 0) -> tuple[bytes, dict[str, Any]]:
    msg = {"id": req_id, "method": "tools/list", "params": {"cursor": "c" * pad}}
    return json.dumps(msg).encode(), msg


def _connected() -> stub_connect_fabric.ConnectSession:
    session = stub_connect_fabric.ConnectSession(asyncio.Event())
    session.captured_init = {"id": 0, "method": "initialize"}
    session.reason = "socket_eof"
    return session


@pytest.mark.parametrize("pad", [0, stub_connect_fabric.LISTS_KEPT_BYTES_MAX // 8])
def test_unanswered_lists_are_kept_within_a_count_and_a_size(pad: int) -> None:
    session = _connected()
    ids = range(stub_connect_fabric.LISTS_KEPT_MAX * 2)
    for n in ids:
        session.note_outbound(*_list(n, pad))
    kept = session.unanswered_lists
    assert 0 < len(kept) <= stub_connect_fabric.LISTS_KEPT_MAX
    assert sum(map(len, kept.values())) <= stub_connect_fabric.LISTS_KEPT_BYTES_MAX
    again = set(kept)
    # One past the bound fails as any other call the lost connection left unanswered.
    assert stub_connect_fabric.resend_lists(session, list(ids)) == [
        n for n in ids if n not in again
    ]


def test_a_list_is_sent_again_once_and_its_mark_goes_with_it() -> None:
    session = _connected()
    session.note_outbound(*_list(1))
    assert stub_connect_fabric.resend_lists(session, [1]) == []
    session.note_outbound(*_list(1))
    session.note_outbound(*_list(2))
    assert stub_connect_fabric.resend_lists(session, [1, 2]) == [1]
    assert session.resent == {2}
