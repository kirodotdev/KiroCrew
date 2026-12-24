"""A session that is over, or that a restart would cripple, is never rebuilt.

The gateway hears of a session's state on a liveness pong, so what must hold after a crash
in between is written to a file beside the daemon's socket first: that a client deleted a
session, before its DELETE is answered, and that a session asked for a resource
subscription (it dies with the daemon), before the server is sent the request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import sys
import threading
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import needs_listener_handoff, rpc_answer
from test_mcp_http_front_rejoin import OLD, TOKEN, _Daemon, _headers, _post
from test_mcp_http_rejoin_carry import daemon  # noqa: F401 - a fixture
from test_mcp_http_rejoin_carry import _TOLD, ME, _front, _open, _record

from kiro_crew.mcp_gateway import gatewayd_fabric, http_front, http_front_carry, http_session
from kiro_crew.testing.module_table import load_private_copy
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = [pytest.mark.usefixtures("runtime_fabric_on"), needs_listener_handoff]

STUB = f"stub-{TOKEN[:4]}"
SUBSCRIBE = {"jsonrpc": "2.0", "id": 2, "method": "resources/subscribe", "params": {"uri": "a://b"}}


class _Gateway:
    """The gateway's side: its record of the one grant, and each daemon it starts."""

    def __init__(self, served: _Daemon, path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.daemon, self.path = served, path
        self.record = _record(STUB)
        self.record.frame["servers"] = {"time": [], "kirocrew-cron": []}
        self.record.frame[http_session.SESSIONS_FIELD] = {}
        self.port = 0

        async def ask(_path: str, frame: dict[str, Any]) -> Any:
            return json.loads(json.dumps(http_front.apply_grant(frame, ME, ME)))

        monkeypatch.setattr(http_session, "_ask", ask)

    async def start(self, **extra: Any) -> None:
        await http_front_carry.open_ended(self.path)
        self.port = await _front(self.daemon, dict(self.record.frame, **extra))

    async def pong(self) -> None:
        http_session._HEARD.clear()  # each daemon has a pid of its own, unlike these
        await http_session.keep_handshakes("/sock")

    async def crash(self) -> None:
        """The daemon goes with no pong, no drain and no word to anyone; the next one starts."""
        await http_front.stop()
        http_front._GRANTS.clear()
        await self.start(regrant=True)

    async def call(self, sid: str, server: str = "time") -> int:
        return (await _post(self.port, _headers(sid=sid), server=server))[0]

    async def send(self, sid: str, msg: dict[str, Any]) -> Any:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{self.port}/mcp/time"
            async with http.post(url, json=msg, headers=_headers(sid=sid)) as resp:
                return await rpc_answer(resp)

    async def delete(self, sid: str, server: str = "time") -> int:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{self.port}/mcp/{server}"
            async with http.delete(url, headers=_headers(sid=sid)) as resp:
                return resp.status

    def sent(self, method: str) -> int:
        return sum(m.get("method") == method for c in self.daemon.conns for m in c["msgs"])


@pytest_asyncio.fixture
async def gateway(daemon, tmp_path, monkeypatch):  # noqa: F811
    daemon.init_reply = _TOLD
    made = _Gateway(daemon, tmp_path / "g.sock.mcp-ended", monkeypatch)
    await made.start()
    yield made
    await http_front.stop()


# -- a subscription ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_subscription_asked_for_after_the_last_pong_is_known_after_a_crash(gateway):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    assert "result" in await gateway.send(sid, SUBSCRIBE)
    assert await gateway.call(sid) == 200  # this daemon serves it on
    await gateway.crash()
    before = len(gateway.daemon.conns)
    assert await gateway.call(sid) == 404
    assert len(gateway.daemon.conns) == before, "a session that is not resumed opens nothing"


@pytest.mark.asyncio
async def test_a_subscription_made_on_a_resumed_session_ends_it_with_its_connection(gateway):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    await gateway.crash()
    assert await gateway.call(sid) == 200
    assert "result" in await gateway.send(sid, SUBSCRIBE)
    (grant,) = http_front._GRANTS.values()
    grant.sessions[sid].close()  # its server is lost for good, and the subscription with it
    before = len(gateway.daemon.conns)
    assert await gateway.call(sid) == 404
    assert len(gateway.daemon.conns) == before


@pytest.mark.asyncio
async def test_the_mark_is_in_the_file_before_the_server_has_the_subscribe(gateway, monkeypatch):
    sid = await _open(gateway.port, "time")
    append = http_front_carry._append
    order: list[int] = []

    def _noted(path: Path, key: tuple[str, str]) -> None:
        append(path, key)
        order.append(gateway.sent("resources/subscribe"))

    monkeypatch.setattr(http_front_carry, "_append", _noted)
    for _ in range(2):
        await gateway.send(sid, SUBSCRIBE)
    assert order == [0], "written once, and before the first was sent"
    assert gateway.sent("resources/subscribe") == 2
    if sys.platform != "win32":  # there the crew home's DACL keeps others out, not a mode
        assert stat.S_IMODE(gateway.path.stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_a_subscribe_that_cannot_be_recorded_is_refused_and_not_sent(gateway):
    sid = await _open(gateway.port, "time")
    gateway.path.mkdir()
    answer = await gateway.send(sid, SUBSCRIBE)
    assert answer["id"] == 2 and "not subscribed" in answer["error"]["message"]
    assert gateway.sent("resources/subscribe") == 0
    gateway.path.rmdir()
    assert "result" in await gateway.send(sid, SUBSCRIBE)


# -- a DELETE ------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["time", "kirocrew-cron"])
@pytest.mark.parametrize("resumed", [False, True])
async def test_a_deleted_session_is_over_on_this_daemon_and_the_next(gateway, server, resumed):
    """*resumed*: whether a call rebuilt it on this daemon before the DELETE."""
    sid = await _open(gateway.port, server)
    await gateway.pong()
    await gateway.crash()
    if resumed:
        assert await gateway.call(sid, server) == 200
    assert await gateway.delete(sid, server) == 200
    assert await gateway.call(sid, server) == 404
    await gateway.crash()  # the gateway's record still names it: no pong came between
    assert await gateway.call(sid, server) == 404


@pytest.mark.asyncio
async def test_a_session_deleted_on_its_first_daemon_is_over_after_a_crash(gateway):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    assert await gateway.delete(sid) == 200
    await gateway.crash()
    assert await gateway.call(sid) == 404


@pytest.mark.asyncio
async def test_the_next_pong_takes_a_deleted_session_off_the_gateways_record(gateway):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    assert list(gateway.record.frame[http_session.SESSIONS_FIELD]) == [sid]
    await gateway.delete(sid)
    await gateway.pong()
    assert gateway.record.frame[http_session.SESSIONS_FIELD] == {}


@pytest.mark.asyncio
async def test_a_delete_that_cannot_be_recorded_is_not_acknowledged(gateway):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    gateway.path.mkdir()
    for _ in range(2):  # a retry that cannot be recorded either is no more done
        assert await gateway.delete(sid) == 500
    gateway.path.rmdir()
    assert await gateway.delete(sid) == 200
    await gateway.crash()
    assert await gateway.call(sid) == 404


@pytest.mark.asyncio
async def test_a_first_grants_unknown_id_is_answered_and_not_written(gateway):
    assert await gateway.delete(OLD) == 200
    assert not gateway.path.exists()


@pytest.mark.asyncio
async def test_a_delete_during_the_rebuilds_open_ends_it(gateway):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    await gateway.crash()
    gateway.daemon.gate = asyncio.Event()  # the server's connection is not registered yet
    opened = len(gateway.daemon.conns)
    call = asyncio.ensure_future(gateway.call(sid))
    await finished(gateway.daemon.until(lambda: len(gateway.daemon.conns) > opened), "an open")
    assert await gateway.delete(sid) == 200
    gateway.daemon.gate.set()
    assert await finished(call, "the call that rebuilt it") == 404
    assert gateway.sent("tools/call") == 0


@pytest.mark.asyncio
async def test_a_session_rebuilt_while_its_delete_is_written_is_ended_by_it(gateway, monkeypatch):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    await gateway.crash()
    append, writing, written = http_front_carry._append, asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def _slow(path: Path, key: tuple[str, str]) -> None:
        loop.call_soon_threadsafe(writing.set)
        assert written.wait(FALLBACK_TIMEOUT_SECS), "the write was never let go"
        append(path, key)

    monkeypatch.setattr(http_front_carry, "_append", _slow)
    delete = asyncio.ensure_future(gateway.delete(sid))
    try:
        await finished(writing.wait(), "the write starting")
        assert await gateway.call(sid) == 200  # not acknowledged yet
    finally:
        written.set()
    assert await finished(delete, "the DELETE") == 200
    assert await gateway.call(sid) == 404
    assert not any(grant.sessions for grant in http_front._GRANTS.values())


# -- what still comes back -----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_session_not_rebuilt_between_two_crashes_is_still_resumed(gateway):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    await gateway.crash()
    await gateway.pong()  # the daemon that never rebuilt it still names it
    await gateway.crash()
    assert await gateway.call(sid) == 200


@pytest.mark.asyncio
async def test_a_session_the_server_closed_is_resumed(gateway):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    await gateway.crash()
    assert await gateway.call(sid) == 200
    (grant,) = http_front._GRANTS.values()
    grant.sessions[sid].close()
    assert await gateway.call(sid) == 200


# -- the file ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_line_cut_short_does_not_spoil_the_next(gateway):
    first, second = await _open(gateway.port, "time"), await _open(gateway.port, "time")
    await gateway.pong()
    assert await gateway.delete(first) == 200
    with gateway.path.open("ab") as f:
        f.write(b"\n0123456789abcdef")  # a write the disk cut short
    assert await gateway.delete(second) == 200
    await gateway.crash()
    assert [await gateway.call(first), await gateway.call(second)] == [404, 404]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        "directory",
        pytest.param(
            "link",
            marks=pytest.mark.skipif(
                sys.platform == "win32", reason="Windows has no O_NOFOLLOW: the link is followed"
            ),
        ),
        "too long",
    ],
)
async def test_with_a_file_that_cannot_be_read_no_session_is_resumed(gateway, tmp_path, bad):
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    if bad == "directory":
        gateway.path.mkdir()
    elif bad == "link":
        gateway.path.symlink_to(tmp_path / "elsewhere")
    else:
        gateway.path.write_text("\n" * (http_front_carry._ENDED_READ_MAX + 1))
    await gateway.crash()
    assert await gateway.call(sid) == 404
    assert await _open(gateway.port, "time")  # its engine opens the server again


@pytest.mark.asyncio
async def test_past_its_bound_the_file_forgets_the_grants_that_are_gone(gateway, monkeypatch):
    monkeypatch.setattr(http_front_carry, "_ENDED_MAX", 4)
    gone = http_front._Grant(None, ME, None, "stub-gone", {})  # type: ignore[arg-type]
    gone.key = "0" * 64
    for n in range(4):
        assert await http_front_carry.end_rebuilds(gone, f"s{n}")
    http_front._STATE["regrant_done"] = False
    sid = await _open(gateway.port, "time")
    await gateway.pong()
    assert await gateway.delete(sid) == 200
    assert len(http_front_carry._ENDED) == 5  # its grant may still come back
    http_front._STATE["regrant_done"] = True
    last = await _open(gateway.port, "time")
    assert await gateway.delete(last) == 200
    (grant,) = http_front._GRANTS.values()
    kept = [http_front_carry._ended_key(grant, s) for s in (sid, last)]
    assert list(http_front_carry._ENDED) == kept == http_front_carry._read(gateway.path)


def test_a_grant_that_comes_while_the_file_is_compacted_keeps_its_mark(tmp_path, monkeypatch):
    path, mark = tmp_path / "ended", ("a" * 32, "b" * 32)
    grants: dict[str, Any] = {}
    http_front_carry._append(path, mark)
    read = http_front_carry._read

    def read_as_it_comes(at: Path) -> list[tuple[str, str]]:
        grants["a" * 64] = None
        return read(at)

    monkeypatch.setattr(http_front_carry, "_read", read_as_it_comes)
    http_front_carry._compact(path, grants)
    assert read(path) == [mark]


@pytest.mark.asyncio
async def test_a_live_chat_that_loses_a_mark_to_the_bound_resumes_nothing(gateway, monkeypatch):
    """Its oldest mark goes with others still live: resumed, that session would get no update."""
    monkeypatch.setattr(http_front_carry, "_ENDED_MAX", 4)
    subscribed, other = [await _open(gateway.port, "time") for _ in range(2)]
    assert "result" in await gateway.send(subscribed, SUBSCRIBE)
    (grant,) = http_front._GRANTS.values()
    for n in range(4):
        assert await http_front_carry.end_rebuilds(grant, f"later-{n}")
    await gateway.pong()
    await gateway.crash()
    assert [await gateway.call(sid) for sid in (subscribed, other)] == [404, 404]
    whole = [(grant.key[:32], http_front_carry._WHOLE)]
    assert list(http_front_carry._ENDED) == whole == http_front_carry._read(gateway.path)
    fresh = await _open(gateway.port, "time")  # as its engine does then
    assert await gateway.call(fresh) == 200


@pytest.mark.asyncio
async def test_the_daemon_reads_the_file_before_its_front_serves(tmp_path, monkeypatch):
    order: list[Any] = []

    async def _opened(path: Path) -> None:
        order.append(path)

    async def _started(*_a: Any) -> int:
        order.append("front")
        return 1

    monkeypatch.setattr(http_front_carry, "open_ended", _opened)
    monkeypatch.setattr(http_front, "start", _started)
    monkeypatch.setattr(gatewayd_fabric.http_listener, "adopt_handed", lambda _fd: object())
    await gatewayd_fabric.start_front(
        None,  # type: ignore[arg-type]
        3,
        tmp_path / "g.sock",
        None,
        logging.getLogger(__name__),
    )
    assert order == [tmp_path / "g.sock.mcp-ended", "front"]


def test_a_host_without_the_posix_open_flags_keeps_the_file_too(tmp_path, monkeypatch):
    """Windows has none of them; naming one there would keep the front from starting."""
    key = ("a" * 32, "b" * 32)
    with monkeypatch.context() as patched:
        for flag in ("O_CLOEXEC", "O_NOFOLLOW", "O_NONBLOCK"):
            patched.delattr(os, flag, raising=False)
        carry = load_private_copy(http_front_carry.__name__, "carry_elsewhere", patched)
        carry._append(tmp_path / "ended", key)
        assert carry._read(tmp_path / "ended") == [key]
