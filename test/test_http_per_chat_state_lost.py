"""A chat's own copy that ended says so once, and the call after that runs.

The daemon starts a new process behind the copy's connection at the next frame. What the
dead one held (an open page, a login) is gone, so the first call that could build on it is
answered that it is gone and is not run. A session with no such call on the dead process
lost nothing and is served by the new one, and lists are never held up.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import socket
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_http_per_chat_calls import _INIT, _Server
from test_mcp_http_per_chat_sender_audit import RUNTIME_PID, STARTER, _clean, _mock_backend

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import http_front, http_front_carry, http_per_chat, per_chat_record
from kiro_crew.mcp_gateway.daemon import connection as connection_mod
from kiro_crew.mcp_gateway.hashing import hash_effective_env
from kiro_crew.mcp_gateway.http_front import VirtualIdentity
from kiro_crew.mcp_gateway.http_front_events import CopyCalls
from kiro_crew.testing.wait import async_wait_until, finished

__all__ = ["_clean"]

#: The approval gate is stubbed by the borrowed fixture, on purpose and visibly.
ENFORCE_LAUNCH_APPROVAL = True

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.xdist_group("mcp_gateway"),
]


class _Dies(_Server):
    """A copy's connection whose process :meth:`kill` ends; the daemon then replaces it."""

    def __init__(self) -> None:
        super().__init__()
        self.killed = False
        self.ran: list[Any] = []

    def not_run(self, msg: dict[str, Any], why: str) -> dict[str, Any]:
        """The daemon's own answer to *msg*, which it did not send on."""
        self.request_callers.note_not_run(msg["id"])
        return _daemon_error(msg, http_per_chat.NOT_RUN_PREFIX + why)

    def kill(self) -> None:
        self.killed = True

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if self.killed:
            # The daemon found the process gone, and started another behind this connection.
            self.killed = False
            return self.not_run(msg, "exit rc=-9")
        self.ran.append((msg.get("params") or {}).get("name") or msg["method"])
        if self.ran[-1] == "cut":
            return _daemon_error(msg, "backend gone: exit rc=-9")
        return await super().request(msg)


def _daemon_error(msg: dict[str, Any], message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": message}}


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Dies]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    yield _Dies()
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()


def _chat(*servers: _Server) -> http_per_chat.PerChatSession:
    started = iter(servers)
    copy = http_per_chat.copy_for("k-lost", "browser", "rk", lambda: (next(started), None))
    copy.init_request = {"jsonrpc": "2.0", "method": "initialize", "params": _INIT}
    return http_per_chat.PerChatSession(copy, lambda sid: None)


_IDS = iter(range(1, 1000))


async def _ask(session: Any, name: str, method: str = "tools/call") -> dict[str, Any]:
    msg = {"jsonrpc": "2.0", "id": next(_IDS), "method": method, "params": {"name": name}}
    reply = await finished(session.request(msg), name)
    assert reply["id"] == msg["id"]
    return reply


def _said(reply: dict[str, Any]) -> str:
    return (reply.get("error") or {}).get("message", "")


@pytest.mark.asyncio
async def test_rf_row_59_the_first_call_after_a_death_says_the_state_is_gone(server):
    chat = _chat(server)
    assert "result" in await _ask(chat, "login")
    server.kill()
    told = _said(await _ask(chat, "click"))
    assert http_per_chat.STATE_GONE in told and "not run" in told
    assert "result" in await _ask(chat, "navigate")
    assert server.ran[-2:] == ["login", "navigate"]


@pytest.mark.asyncio
async def test_rf_row_59_a_list_or_a_notification_first_still_owes_the_notice(server):
    chat = _chat(server)
    await _ask(chat, "login")
    server.kill()
    assert "tools" in (await _ask(chat, "", "tools/list"))["result"]
    assert http_per_chat.STATE_GONE in _said(await _ask(chat, "click"))
    assert "result" in await _ask(chat, "navigate")
    # A notification met the dead process: the daemon says so with no request to answer.
    server.events.put_nowait(server.not_run({"id": None}, "gone"))
    await async_wait_until(lambda: chat.state_lost)
    assert http_per_chat.STATE_GONE in _said(await _ask(chat, "click"))


@pytest.mark.asyncio
async def test_rf_row_59_a_session_that_lost_nothing_is_served_at_once(server):
    chat = _chat(server)
    helper = http_per_chat.PerChatSession(chat.copy, lambda sid: None)
    await _ask(chat, "login")
    server.kill()
    assert "result" in await _ask(helper, "navigate")
    assert http_per_chat.STATE_GONE in _said(await _ask(chat, "click"))


@pytest.mark.asyncio
async def test_rf_row_59_a_call_the_end_cut_says_it_itself(server):
    chat = _chat(server)
    await _ask(chat, "login")
    cut = _said(await _ask(chat, "cut"))
    assert cut.startswith("backend gone") and http_per_chat.STATE_GONE in cut
    assert "result" in await _ask(chat, "navigate")


@pytest.mark.asyncio
async def test_rf_row_59_a_connection_that_ended_owes_it_too(server):
    after = _Dies()
    chat = _chat(server, after)
    await _ask(chat, "login")
    server.close()
    assert http_per_chat.STATE_GONE in _said(await _ask(chat, "click"))
    assert "result" in await _ask(chat, "navigate")
    assert "click" not in after.ran


@pytest.mark.asyncio
async def test_rf_row_59_a_servers_own_error_in_the_daemons_words_is_its_answer(server):
    """Who wrote the answer decides, not its text: the tool acted, so it is not run again."""
    chat = _chat(server)
    await _ask(chat, "login")
    acted: list[Any] = []
    said = http_per_chat.NOT_RUN_PREFIX + "exit rc=-9"

    async def says_so(msg: dict[str, Any]) -> dict[str, Any]:
        acted.append(msg["params"]["name"])
        return _daemon_error(msg, said)

    monkeyed, server.request = server.request, says_so  # type: ignore[method-assign]
    helper = http_per_chat.PerChatSession(chat.copy, lambda sid: None)
    assert _said(await _ask(helper, "pay")) == said
    assert _said(await _ask(chat, "send")) == said
    assert acted == ["pay", "send"]
    server.request = monkeyed  # type: ignore[method-assign]
    assert "result" in await _ask(chat, "click")  # nothing was lost, so nothing is owed


@pytest.mark.asyncio
async def test_rf_row_59_a_server_that_keeps_dying_is_asked_twice_and_no_more(server):
    chat = _chat(server)
    asked = []

    async def always_dead(msg: dict[str, Any]) -> dict[str, Any]:
        asked.append(msg["method"])
        return server.not_run(msg, "exit rc=1")

    await _ask(chat, "", "tools/list")
    server.request = always_dead
    assert http_per_chat.NOT_RUN_PREFIX in _said(await _ask(chat, "navigate"))
    assert asked == ["tools/call", "tools/call"]


@pytest.mark.asyncio
@pytest.mark.parametrize("per_chat, answer", [(object(), "not run"), (None, "resent")])
async def test_rf_row_59_the_daemon_asks_the_front_before_a_resend(
    monkeypatch, tmp_path, per_chat, answer
):
    """A chat's own copy is told its process was replaced; a shared server's call goes on."""
    from kiro_crew.mcp_gateway.backend import BackendGone

    resent: list[Any] = []

    async def dies(_stub: str, _msg: Any, **_kw: Any) -> None:
        exc = BackendGone("exit rc=-9")
        exc.never_sent = True  # type: ignore[attr-defined]
        raise exc

    async def takes(_stub: str, msg: Any, **_kw: Any) -> None:
        resent.append(msg["id"])

    old, replacement = _mock_backend(dies), _mock_backend(takes)
    parked = asyncio.ensure_future(asyncio.Event().wait())

    async def acquire(*_a: Any, **_k: Any) -> Any:
        return old, True

    async def respawn(*_a: Any, **_k: Any) -> Any:
        return replacement, asyncio.Queue(), parked

    async def now(_old: Any, _stub: str, then: Any, *_a: Any, **_k: Any) -> Any:
        return await then()

    monkeypatch.setattr(gw, "_acquire_backend", acquire)
    monkeypatch.setattr(gw, "_respawn_backend_for_stub", respawn)
    hooks = connection_mod._scope_hooks
    monkeypatch.setattr(hooks, "retired", lambda _b: False)
    monkeypatch.setattr(hooks, "after_own_calls", now)
    monkeypatch.setattr(hooks, "take_resend", lambda *_a, **_k: [])
    monkeypatch.setattr(connection_mod, "_should_leave_unshareable", lambda *_a: False)
    pool = SimpleNamespace(
        get=AsyncMock(return_value=None),
        release_exclusive=AsyncMock(return_value=None),
        unreserve=MagicMock(),
        dropped_servers=frozenset(),
    )
    calls = CopyCalls()
    mine, theirs = socket.socketpair()
    d_reader, d_writer = await asyncio.open_connection(sock=theirs)
    reader, writer = await asyncio.open_connection(sock=mine)
    handler = asyncio.ensure_future(
        gw._handle_connection(
            d_reader,
            d_writer,
            pool,
            lambda pk: ("true", [], {}, pk.work_dir),
            tmp_path / "gw.sock",
            virtual=VirtualIdentity(STARTER, RUNTIME_PID, "t" * 64, per_chat, "s", calls),
        )
    )
    register = {
        "type": "register",
        "stub_uuid": str(uuid.uuid4()),
        "server_name": "git",
        "agent_name": "chat-agent",
        "command_args_hash": "c" * 16,
        "effective_env_hash": hash_effective_env({}, identity_keys=()),
        "work_dir": "/tmp",
        "binary_version": "1",
        "os_uid": 1000,
        "poolable": False,
        "ancestor_pids": [RUNTIME_PID],
    }

    async def tell(frame: dict[str, Any]) -> None:
        writer.write((json.dumps(frame) + "\n").encode())
        await writer.drain()

    try:
        for frame in (register, {"type": "ensure_backend"}):
            await tell(frame)
            json.loads(await finished(reader.readline(), "an answer"))
        await tell({"jsonrpc": "2.0", "id": "c1", "method": "tools/call"})
        if answer == "resent":
            await async_wait_until(lambda: resent == ["c1"], describe=lambda: f"{resent}")
        else:
            reply = json.loads(await finished(reader.readline(), "the call's answer"))
            assert reply["id"] == "c1" and http_per_chat.NOT_RUN_PREFIX in _said(reply)
            assert calls.take_not_run("c1") and not calls.take_not_run("c1")
            assert resent == []
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        await asyncio.gather(handler, return_exceptions=True)
        parked.cancel()


_REPLY = {"result": {"capabilities": {}}}


@pytest.fixture
def grant() -> Any:
    """The chat's grant, as each daemon takes it from the gateway."""
    return SimpleNamespace(key="a" * 64, sessions={}, registers={})


async def _on_next_daemon(path: Path, grant: Any, session: Any) -> Any:
    """*session* as the daemon after this one rebuilds it from the file at *path*."""
    session.copy.close()
    await http_front_carry.open_sessions(path)
    rebuilt = http_per_chat.PerChatSession(
        _chat(_Dies()).copy, lambda sid: None, session_id=session.session_id
    )
    assert http_front_carry.same_handshake(grant, rebuilt, _REPLY)
    return rebuilt


@pytest.mark.asyncio
@pytest.mark.parametrize("before", ["login", "a list alone", "login, then the copy died"])
async def test_a_rebuilt_session_is_told_its_state_is_gone_only_if_it_had_some(
    server, grant, tmp_path, before
):
    """*before*: what it ran on the daemon before."""
    path, session = tmp_path / "sessions", _chat(server)
    await http_front_carry.open_sessions(path)
    http_front_carry.note_opened(grant, session, _INIT, _REPLY)

    async def on_file() -> bytes:
        """What the file has once the chat may have its answer."""
        await http_front_carry.on_file(session)
        return path.read_bytes()

    opened = await on_file()
    await _ask(session, "", "tools/list")
    if before == "a list alone":
        assert await on_file() == opened  # nothing the next daemon should know
    else:
        await _ask(session, "login")
        noted = await on_file()
        assert noted != opened, "the chat has its answer, and no daemon knows of its state"
        await _ask(session, "again")
        assert await on_file() == noted  # one row says it
    if before == "login, then the copy died":
        server.kill()
        await _ask(session, "", "tools/list")
        assert session.state_lost

    for _ in range(2):  # owed still when the next daemon ends before the chat calls
        session = await _on_next_daemon(path, grant, session)
    if before != "a list alone":
        told = _said(await _ask(session, "click"))
        assert http_per_chat.STATE_GONE in told and "not run" in told
    assert "result" in await _ask(session, "navigate")
    await http_front_carry.on_file(session)
    session = await _on_next_daemon(path, grant, session)  # what it got since goes with this one
    assert http_per_chat.STATE_GONE in _said(await _ask(session, "click"))


@pytest.mark.asyncio
@pytest.mark.parametrize("told_by", ["the next call", "the call the end cut"])
async def test_a_notice_nobody_saw_read_is_given_again(server, grant, tmp_path, told_by):
    """A kill right after the notice may have cut it, and the next daemon cannot know."""
    path, session = tmp_path / "sessions", _chat(server)
    await http_front_carry.open_sessions(path)
    http_front_carry.note_opened(grant, session, _INIT, _REPLY)
    await _ask(session, "login")
    if told_by == "the next call":
        server.kill()
    assert http_per_chat.STATE_GONE in _said(await _ask(session, "cut"))
    await http_front_carry.on_file(session)

    rebuilt = await _on_next_daemon(path, grant, session)
    assert http_per_chat.STATE_GONE in _said(await _ask(rebuilt, "navigate"))
    assert "result" in await _ask(rebuilt, "navigate")


@pytest.mark.asyncio
async def test_state_got_while_a_sessions_end_is_written_does_not_bring_it_back(
    server, grant, tmp_path
):
    path, session = tmp_path / "sessions", _chat(server)
    await http_front_carry.open_sessions(path)
    http_front_carry.note_opened(grant, session, _INIT, _REPLY)
    await http_front_carry.on_file(session)
    file = http_front_carry._FILE
    async with file.turn:  # as while the disk takes another's row
        ending = asyncio.ensure_future(http_front_carry.end_rebuilds(grant, session.session_id))
        await async_wait_until(lambda: bool(file.due))
        assert "result" in await _ask(session, "login")
    assert await finished(ending, "the write of its end")
    await http_front_carry.on_file(session)
    await http_front_carry.open_sessions(path)
    assert http_front_carry.init_of(grant, session.server, session.session_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unwritten, room_again",
    [(what, room) for what in ("its state", "its end, then its state") for room in (True, False)],
)
async def test_state_that_cannot_be_written_down_is_never_hidden(
    server, grant, tmp_path, monkeypatch, unwritten, room_again
):
    """Resumed from the row before, the chat would not be told that its state is gone."""
    path, session = tmp_path / "sessions", _chat(server)
    await http_front_carry.open_sessions(path)
    http_front_carry.note_opened(grant, session, _INIT, _REPLY)
    await http_front_carry.on_file(session)

    def full(at: str, _flags: int) -> int:
        raise OSError(errno.ENOSPC, "No space left on device", at)

    with monkeypatch.context() as disk:
        disk.setattr(http_front_carry, "_open", full)
        if unwritten != "its state":  # its DELETE is refused then, and it goes on
            assert not await http_front_carry.end_rebuilds(grant, session.session_id)
        assert "result" in await _ask(session, "login")  # the chat is served all the same
        await http_front_carry.on_file(session)
    if room_again:
        monkeypatch.setitem(http_front._STATE, "regrant_done", True)
        monkeypatch.setitem(http_front._GRANTS, grant.key, grant)
        await http_front_carry.tidy()
        rebuilt = await _on_next_daemon(path, grant, session)
        assert http_per_chat.STATE_GONE in _said(await _ask(rebuilt, "click"))
    else:
        await http_front_carry.open_sessions(path)
        assert http_front_carry.init_of(grant, session.server, session.session_id) is None
