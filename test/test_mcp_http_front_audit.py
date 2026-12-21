"""The HTTP front's own decisions leave SEL rows; a refusal flood leaves one row a window.

A grant, a grant's end and a refusal (a sender that is not the owner, a request with no
live grant, a server the grant does not serve) each write an ``api_access`` row through
the daemon's audit writer. Refusals of one kind for one caller are coalesced: the first
is written, the rest counted onto the next row. A request that is simply served writes
nothing, and a failed write never turns a refusal into a pass.
"""

from __future__ import annotations

import json
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import release, start_front

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_front, http_per_chat, socketsec
from kiro_crew.mcp_gateway.daemon import audit, control

# The daemon answers these frames only with the runtime fabric on (off: not control frames).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()
TOKEN = "f" * 64
KEY = "dashboard:chat-a"


class _Log:
    def __init__(self, rows: list[dict], fail: bool = False) -> None:
        self.rows, self.fail = rows, fail

    def log_api_access(self, **row: Any) -> None:
        if self.fail:
            raise OSError("disk full")
        self.rows.append(row)


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    seen: list[dict] = []
    monkeypatch.setattr(gw, "SecurityEventLog", lambda: _Log(seen))
    monkeypatch.setattr(audit, "_FRONT_REFUSALS", {})
    return seen


def _front_rows(seen: list[dict]) -> list[tuple]:
    return [
        (r["operation"], r["outcome"], r["caller"], r.get("error", ""))
        for r in seen
        if r["operation"].startswith("mcp-gateway.http-")
    ]


async def _daemon(reader, writer, identity) -> None:
    json.loads(await reader.readline())
    writer.write(b'{"type":"registered"}\n')
    json.loads(await reader.readline())
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" in msg and "method" in msg:
            writer.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}).encode())
            writer.write(b"\n")
            await writer.drain()


@pytest_asyncio.fixture
async def front(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    port = await start_front(_daemon)
    try:
        yield port
    finally:
        await http_front.stop()
        http_front._GRANTS.clear()
        release()


def _grant(**extra: Any) -> dict[str, Any]:
    frame = {
        "type": "http_grant",
        "token": TOKEN,
        "pid": ME,
        "pid_start_id": None,
        "stub_session_token": "stub-a",
        "caller": {"session_key": KEY},
        "servers": {"kirocrew-core": []},
    }
    return {**frame, **extra}


async def _send(frame: dict[str, Any], sender: int, monkeypatch: pytest.MonkeyPatch) -> Any:
    """*frame* through the daemon's control dispatch, as sent by pid *sender*."""
    monkeypatch.setattr(gw, "_OWNER_PID", ME)
    monkeypatch.setattr(socketsec, "get_peer_pid", lambda _w: sender)
    writer = MagicMock()
    writer.drain = AsyncMock()
    assert await control._serve_control_frame(frame, writer, MagicMock(), None) is True
    return json.loads(writer.write.call_args[0][0])


@pytest.mark.asyncio
async def test_a_grant_and_its_revoke_each_leave_a_row_naming_the_session(front, rows, monkeypatch):
    assert (await _send(_grant(), ME, monkeypatch))["type"] == "http-granted"
    assert (await _send({"type": "http_revoke", "token": TOKEN}, ME, monkeypatch))[
        "type"
    ] == "http-revoked"
    assert _front_rows(rows) == [
        ("mcp-gateway.http-grant", "allowed", KEY, ""),
        ("mcp-gateway.http-grant", "revoked", KEY, "revoked"),
    ]
    assert all(TOKEN not in json.dumps(r) for r in rows), "the bearer token is never written"


@pytest.mark.asyncio
async def test_a_restarts_regrant_pass_is_one_row_naming_its_count(front, rows, monkeypatch):
    for n in range(3):
        frame = _grant(token=f"{n:064x}", stub_session_token=f"s{n}", regrant=True)
        assert (await _send(frame, ME, monkeypatch))["type"] == "http-granted"
    assert _front_rows(rows) == [], "no row per re-grant"
    done = {"type": "http_grant", "regrant_done": True}
    assert (await _send(done, ME, monkeypatch))["type"] == "http-regrant-done"
    assert _front_rows(rows) == [("mcp-gateway.http-grant", "allowed", "gatewayd", "")]
    assert rows[-1]["resources"] == "regrant pass=3"


@pytest.mark.asyncio
async def test_a_grant_from_a_sender_that_is_not_the_owner_is_one_row_per_window(
    front, rows, monkeypatch
):
    for _ in range(50):
        assert (await _send(_grant(), 4242, monkeypatch))["type"] == "http-refused"
    assert _front_rows(rows) == [("mcp-gateway.http-grant", "denied", "pid:4242", "not the owner")]
    audit.flush_front_refusals(force=True)
    assert rows[-1]["resources"] == "repeated=49"


@pytest.mark.asyncio
async def test_requests_refused_401_and_404_are_coalesced_and_a_served_one_writes_nothing(
    front, rows
):
    port = front
    http_front.apply_grant(_grant(), ME, ME)
    rows.clear()
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    auth = {"Authorization": f"Bearer {TOKEN}"}
    async with aiohttp.ClientSession() as http:
        async with http.post(
            f"http://127.0.0.1:{port}/mcp/kirocrew-core", json=init, headers=auth
        ) as resp:
            assert resp.status == 200
        assert _front_rows(rows) == [], "a served request writes no row"
        for _ in range(20):
            async with http.post(f"http://127.0.0.1:{port}/mcp/kirocrew-core", json=init) as resp:
                assert resp.status == 401
            async with http.post(
                f"http://127.0.0.1:{port}/mcp/github", json=init, headers=auth
            ) as resp:
                assert resp.status == 404
    assert _front_rows(rows) == [
        ("mcp-gateway.http-request", "denied", "unverified-peer", "no live grant"),
        ("mcp-gateway.http-request", "denied", KEY, "not served by this grant"),
    ]


@pytest.mark.asyncio
async def test_refusals_counted_in_an_open_window_are_written_when_the_front_stops(
    rows, monkeypatch
):
    await start_front(_daemon)
    try:
        for _ in range(5):
            assert (await _send(_grant(), 4242, monkeypatch))["type"] == "http-refused"
        assert len(_front_rows(rows)) == 1
        await http_front.stop()
    finally:
        release()
    assert rows[-1]["error"] == "not the owner" and rows[-1]["resources"] == "repeated=4"


@pytest.mark.asyncio
async def test_a_failed_audit_write_never_turns_a_refusal_into_a_pass(front, monkeypatch):
    monkeypatch.setattr(gw, "SecurityEventLog", lambda: _Log([], fail=True))
    monkeypatch.setattr(audit, "_FRONT_REFUSALS", {})
    assert (await _send(_grant(), 4242, monkeypatch))["type"] == "http-refused"
    port = front
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    async with aiohttp.ClientSession() as http:
        async with http.post(f"http://127.0.0.1:{port}/mcp/kirocrew-core", json=init) as resp:
            assert resp.status == 401


@pytest.mark.asyncio
async def test_a_per_chat_copy_records_each_requests_sender_for_its_call():
    """Two sessions share one copy; each request's sender is named for that call only."""
    from kiro_crew.mcp_caller import CallerContext

    seen: list[Any] = []

    class _Virtual:
        closed = False

        def __init__(self) -> None:
            self.request_callers: dict[str, Any] = {}

        async def request(self, msg):
            seen.append(self.request_callers.get(msg["id"]))
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {}}

    copy = http_per_chat.PerChatCopy("c", "git", "r", lambda: (None, None))
    copy.virtual = _Virtual()

    async def _running(_open=None, _admit=None):
        return None

    copy._ensure = _running  # type: ignore[method-assign]
    a = http_per_chat.PerChatSession(copy, lambda sid: None)
    b = http_per_chat.PerChatSession(copy, lambda sid: None)
    a.caller, b.caller = CallerContext(session_key="starter"), CallerContext(session_key="sub")
    await copy.forward(b, {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {}})
    await copy.forward(a, {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {}})
    assert [c.session_key for c in seen] == ["sub", "starter"]
    for n in range(200):
        await copy.forward(b, {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {}})

    async def _ended(msg):
        raise ConnectionError

    copy.virtual.request = _ended  # type: ignore[method-assign]
    reply = await copy.forward(a, {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {}})
    assert "error" in reply
    assert copy.virtual.request_callers == {}, "each entry ends with its request, answered or not"


@pytest.mark.asyncio
async def test_with_no_front_a_non_owner_is_named_by_its_pid_whatever_it_claims(rows, monkeypatch):
    """No listener (Windows, none handed over, after a stop): the answer is unchanged, and
    the row names the sender's pid, never the session key its frame chose."""
    assert http_front.http_port() == 0
    victim = _grant(caller={"session_key": "dashboard:victim-chat"})
    for _ in range(10_000):
        answer = await _send(victim, 4242, monkeypatch)
        assert answer == {"type": "http-refused", "reason": "no listener"}
    assert _front_rows(rows) == [("mcp-gateway.http-grant", "denied", "pid:4242", "no listener")]
    audit.flush_front_refusals(force=True)
    assert rows[-1]["resources"] == "repeated=9999"
    assert all("victim" not in json.dumps(r) for r in rows)


@pytest.mark.asyncio
async def test_the_owners_refused_grant_still_names_its_session(rows, monkeypatch):
    assert (await _send(_grant(), ME, monkeypatch))["reason"] == "no listener"
    assert _front_rows(rows) == [("mcp-gateway.http-grant", "denied", KEY, "no listener")]


def test_the_refusal_windows_stay_bounded_at_1024_keys(rows):
    for n in range(3000):
        audit._audit_front("mcp-gateway.http-grant", "denied", f"pid:{n}", "not the owner")
    assert len(audit._FRONT_REFUSALS) <= audit._FRONT_KEYS_MAX == 1024
