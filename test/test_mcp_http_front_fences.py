"""The loopback front's fences that a request reaches before any token is checked.

Any OS user can connect to a loopback port, so the listener bounds what an
unauthenticated connection costs (a cap on connections, a bound on a connection that
never finishes its headers), answers every route without a token ``401`` before it
reads a body, takes only JSON-RPC 2.0 bodies, ends a grant whose pid now names
another process, and logs no token.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import (  # noqa: F401
    _held_listeners,
    grant_frame,
    needs_listener_handoff,
    registers_name_only,
    release,
    start_front,
)

from kiro_crew.mcp_gateway import http_front, http_listener
from kiro_crew.testing.wait import finished

TOKEN = "f" * 64
_WAIT = 20.0
SEEN: list[dict[str, Any]] = []


def _frame() -> dict[str, Any]:
    return grant_frame(
        TOKEN, "stub-f", caller={"session_key": "dashboard:chat-f", "session_type": "dashboard"}
    )


async def _daemon(reader, writer, identity) -> None:
    json.loads(await reader.readline())
    writer.write(b'{"type":"registered"}\n')
    json.loads(await reader.readline())
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        SEEN.append(msg)
        if "id" in msg and "method" in msg:
            writer.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}).encode())
            writer.write(b"\n")
            await writer.drain()


@pytest_asyncio.fixture
async def front(monkeypatch):
    SEEN.clear()
    registers_name_only(monkeypatch)
    port = await start_front(_daemon)
    try:
        yield port
    finally:
        await http_front.stop()


async def _raw(port: int, data: bytes) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(data)
    await writer.drain()
    return reader, writer


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_connection_that_never_finishes_its_headers_is_closed(front, monkeypatch):
    import functools

    from kiro_crew.dashboard import slowloris

    monkeypatch.setattr(
        slowloris,
        "build_hardened_runner",
        functools.partial(
            slowloris.build_hardened_runner,
            header_read_timeout=0.2,  # flake-ok: scaled stand-in for the 30 s header bound
        ),
    )
    await http_front.stop()
    port = await start_front(_daemon)
    reader, writer = await _raw(port, b"POST /mcp/kirocrew-core HTTP/1.1\r\nHost: 127.0.0.1")
    try:
        assert await finished(reader.read(), "the server's close") == b""
    finally:
        writer.close()


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_connection_past_the_cap_is_closed_at_once(front, monkeypatch):
    monkeypatch.setattr(http_front, "_connection_cap", lambda: 2)
    await http_front.stop()
    port = await start_front(_daemon)
    held = [await _raw(port, b"") for _ in range(2)]
    reader, writer = await _raw(port, b"")
    try:
        assert await finished(reader.read(), "the server's close") == b""
        held_reader, held_writer = held[0]
        held_writer.write(b"GET /mcp/kirocrew-core HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        await held_writer.drain()
        status = await finished(held_reader.readline(), "the held connection's answer")
        assert status.startswith(b"HTTP/1.1 401")
    finally:
        writer.close()
        for _, w in held:
            w.close()


@pytest.mark.parametrize(
    ("limit", "cap"),
    [
        (65536, 32768),  # a thousand sessions of the person fit in half
        (1024, 512),  # the floor's own size: half, not the whole table
        (256, 128),
        (1, 1),  # never 0: a 0 cap would close every connection
        (0, http_front._MIN_CONNECTIONS),  # unlimited (RLIM_INFINITY), a failed read
        (-5, http_front._MIN_CONNECTIONS),
    ],
)
def test_the_cap_is_half_the_descriptor_limit_and_the_floor_only_without_one(
    monkeypatch, limit, cap
):
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: limit)
    assert http_front._connection_cap() == cap


def test_the_cap_with_an_unreadable_limit_is_the_floor(monkeypatch):
    from kiro_crew import platform_compat

    def _raises() -> int:
        raise OSError("no limit")

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", _raises)
    assert http_front._connection_cap() == http_front._MIN_CONNECTIONS


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "DELETE", "POST"])
async def test_every_route_without_a_token_is_401(front, method):
    http_front.apply_grant(_frame(), os.getpid(), os.getpid())
    url = f"http://127.0.0.1:{front}/mcp/kirocrew-core"
    async with aiohttp.ClientSession() as http:
        async with http.request(method, url, headers={"Mcp-Session-Id": "x"}) as resp:
            assert resp.status == 401 and await resp.read() == b""


@pytest.mark.asyncio
async def test_no_body_is_read_before_the_token_is_checked(front):
    """A request announcing a 32 MB body and sending none is answered 401 at once."""
    head = (
        f"POST /mcp/kirocrew-core HTTP/1.1\r\nHost: 127.0.0.1:{front}\r\n"
        "Content-Type: application/json\r\nContent-Length: 33554432\r\n\r\n"
    ).encode()
    reader, writer = await _raw(front, head)
    try:
        status = await finished(reader.readline(), "a line")
        assert status.startswith(b"HTTP/1.1 401")
    finally:
        writer.close()


@pytest.mark.asyncio
async def test_a_body_that_is_not_json_rpc_2_is_refused_and_reaches_no_backend(front):
    http_front.apply_grant(_frame(), os.getpid(), os.getpid())
    url = f"http://127.0.0.1:{front}/mcp/kirocrew-core"
    auth = {"Authorization": f"Bearer {TOKEN}"}
    async with aiohttp.ClientSession() as http:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        async with http.post(url, json=init, headers=auth) as resp:
            sid = resp.headers["Mcp-Session-Id"]
        headers = {**auth, "Mcp-Session-Id": sid}
        # MCP: a request's id is a string or a number. A null one failed the handshake too.
        odd = [{**init, "id": bad} for bad in (None, True, {"a": 1}, [1])]
        for body in ({"type": "ensure_backend"}, {"type": "recaller", "id": 3}, [init], *odd):
            for sent_with in (headers, auth):
                async with http.post(url, json=body, headers=sent_with) as resp:
                    assert resp.status == 400, body
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        async with http.post(url, json=note, headers=headers) as resp:
            assert resp.status == 202
    assert not any(m.get("type") for m in SEEN)


def test_a_grant_ends_when_its_pid_names_another_process(monkeypatch):
    from kiro_crew import platform_compat

    http_front._STATE["port"] = 1
    try:
        monkeypatch.setattr(
            http_front, "_register_for", lambda name, argv, pid, tok: {"server_name": name}
        )
        frame = dict(_frame(), pid_start_id="start-1")
        assert http_front.apply_grant(frame, os.getpid(), os.getpid())["type"] == "http-granted"
        digest = http_front.token_digest(TOKEN)
        http_front._GRANTS[digest].checked_at = -1e9
        monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: "start-1")
        assert http_front._live_grant(digest) is not None
        http_front._GRANTS[digest].checked_at = -1e9
        monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: "start-2")
        assert http_front._live_grant(digest) is None
        assert digest not in http_front._GRANTS
    finally:
        http_front._GRANTS.clear()
        http_front._STATE["port"] = 0


@pytest.mark.asyncio
async def test_no_log_line_names_a_token(front, caplog):
    caplog.set_level(logging.DEBUG)
    http_front.apply_grant(_frame(), os.getpid(), os.getpid())
    url = f"http://127.0.0.1:{front}/mcp/kirocrew-core"
    async with aiohttp.ClientSession() as http:
        for token in (TOKEN, "e" * 64):
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            async with http.post(url, json=init, headers={"Authorization": f"Bearer {token}"}):
                pass
    http_front.apply_revoke({"token": TOKEN}, os.getpid(), os.getpid())
    assert caplog.records
    assert TOKEN not in caplog.text and "e" * 64 not in caplog.text


#: A request as KAS's MCP client sends it to the front: undici's own headers, the
#: element's ``Authorization``, and the MCP transport's (``_commonHeaders``,
#: ``_applyBodyDerivedHeaders`` in KAS 0.66.117's ``acp-server.js``).
def _kas_headers(port: int, session: str = "") -> dict[str, str]:
    headers = {
        "host": f"127.0.0.1:{port}",
        "connection": "keep-alive",
        "authorization": f"Bearer {TOKEN}",
        "mcp-protocol-version": "2025-06-18",
        "mcp-method": "tools/call",
        "mcp-name": "a_long_tool_name_" + "x" * 200,
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
        "accept-language": "*",
        "sec-fetch-mode": "cors",
        "user-agent": "node",
        "accept-encoding": "gzip, deflate",
        "last-event-id": "0",
    }
    if session:
        headers["mcp-session-id"] = session
    return headers


async def _status_of(port: int, head: bytes) -> bytes:
    reader, writer = await _raw(port, head)
    try:
        return await finished(reader.readline(), "a line")
    finally:
        writer.close()


@pytest.mark.asyncio
async def test_headers_past_the_bound_are_refused_before_the_token_check(front):
    """No token in either: past the bound the parser refuses (4xx not 401), so what one
    connection holds before the token check is at most the bound, in bytes."""
    line = f"POST /mcp/kirocrew-core HTTP/1.1\r\nHost: 127.0.0.1:{front}\r\n"
    # 40 headers, and one header of 5000 bytes: both inside aiohttp's defaults
    # (128 headers of 8190 bytes), past the front's own bound.
    many = line + "".join(f"X-H{i}: v\r\n" for i in range(40)) + "\r\n"
    long = line + "X-Long: " + "y" * 5000 + "\r\n\r\n"
    for head in (many, long):
        status = (await _status_of(front, head.encode())).split(b" ")
        assert status[1].startswith(b"4") and status[1] != b"401", status
    within = line + "".join(f"X-H{i}: v\r\n" for i in range(8)) + "\r\n"
    assert (await _status_of(front, within.encode())).split(b" ")[1] == b"401"
    # What one connection can make the parser hold before the token check: a header's
    # name and its value are each bounded by the field size.
    bound = http_front._MAX_HEADERS * 2 * http_front._MAX_FIELD_SIZE + http_front._MAX_LINE_SIZE
    assert bound <= 100 * 1024


@pytest.mark.asyncio
async def test_a_request_shaped_as_kas_sends_it_still_passes(front):
    http_front.apply_grant(_frame(), os.getpid(), os.getpid())
    url = f"http://127.0.0.1:{front}/mcp/kirocrew-core"
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    async with aiohttp.ClientSession(skip_auto_headers=("User-Agent", "Accept-Encoding")) as http:
        async with http.post(url, json=init, headers=_kas_headers(front)) as resp:
            assert resp.status == 200
            sid = resp.headers["Mcp-Session-Id"]
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "x"}}
        async with http.post(url, json=call, headers=_kas_headers(front, sid)) as resp:
            assert resp.status == 200


def _frame_types_the_daemon_dispatches() -> set[str]:
    """Every ``type`` the daemon's per-connection frame loop acts on, read from its source."""
    import re

    from kiro_crew.mcp_gateway.daemon import connection

    text = open(connection.__file__, encoding="utf-8").read()
    return set(re.findall(r'msg\.get\("type"\) == "([a-z_]+)"', text)) | {"register"}


@pytest.mark.asyncio
async def test_no_frame_type_the_daemon_dispatches_on_reaches_it_from_the_front(front):
    types = _frame_types_the_daemon_dispatches()
    assert {"unregister", "recaller", "ping", "ensure_backend"} <= types
    http_front.apply_grant(_frame(), os.getpid(), os.getpid())
    url = f"http://127.0.0.1:{front}/mcp/kirocrew-core"
    auth = {"Authorization": f"Bearer {TOKEN}"}
    async with aiohttp.ClientSession() as http:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        async with http.post(url, json=init, headers=auth) as resp:
            sid = resp.headers["Mcp-Session-Id"]
        headers = {**auth, "Mcp-Session-Id": sid}
        for kind in sorted(types):
            for body in (
                {"jsonrpc": "2.0", "type": kind},
                {"jsonrpc": "2.0", "type": kind, "id": 9, "method": "tools/call"},
            ):
                async with http.post(url, json=body, headers=headers) as resp:
                    assert resp.status == 400, body
    assert not any("type" in m for m in SEEN)


@pytest.mark.xdist_group(name="subprocess_spawn")
@pytest.mark.skipif(not http_listener.SUPPORTED, reason="the listener handoff is Linux/macOS only")
def test_the_handed_listener_is_not_inherited_by_a_child_of_gatewayd():
    import subprocess
    import sys

    held = http_listener.bind_listener()
    try:
        fd = held.dup().detach()
        windows = sys.platform == "win32"  # there a socket's number is a handle
        # As ``pass_fds`` leaves it in gatewayd.
        (os.set_handle_inheritable if windows else os.set_inheritable)(fd, True)
        sock = http_listener.adopt_handed(fd)
        assert sock is not None
        held_there = f"os.get_handle_inheritable({fd})" if windows else f"os.fstat({fd})"
        probe = f"import os,sys\ntry:\n {held_there}\n sys.exit(3)\nexcept OSError:\n sys.exit(0)"
        child = subprocess.run(
            [sys.executable, "-c", probe],
            close_fds=False,
            timeout=_WAIT,  # flake-ok: bounds one short child
        )
        assert child.returncode == 0, "a child started with close_fds=False holds the listener"
        sock.close()
    finally:
        held.close()


@pytest.mark.xdist_group(name="subprocess_spawn")
def test_the_front_reads_as_long_a_frame_as_the_operator_allows_a_stub():
    import subprocess
    import sys

    limit = 96 * 1024 * 1024
    probe = "from kiro_crew.mcp_gateway import http_front; print(http_front._MAX_BODY_BYTES)"
    child = subprocess.run(
        [sys.executable, "-c", probe],
        env={**os.environ, "KIROCREW_MCP_READ_LIMIT": str(limit)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_WAIT,  # flake-ok: bounds one short child
    )
    assert child.stdout.strip() == str(limit), child.stderr
