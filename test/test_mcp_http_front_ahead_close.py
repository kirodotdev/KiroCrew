"""A grant's ahead-sessions never hold a server's spawn lock once nobody can take them.

An ahead-session (``http_front._open_ahead``) waits at the spawn gate inside the
pool's per-key spawn lock, and a stub of another chat for the same server waits on
that lock with no frame at all: past 25 s it gives up and runs the server itself.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time
from collections import deque
from typing import Any

import pytest

from kiro_crew.mcp_gateway import http_front
from kiro_crew.mcp_gateway.admission import SpawnGate
from kiro_crew.mcp_gateway.daemon.admission_protocol import _await_answering_pings
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.testing.wait import finished

TOKEN = "b" * 64


class _Key:
    server_name = "kirocrew-core"

    def stable_hash(self) -> str:
        return "kirocrew-core-digest"

    def human_readable(self) -> str:
        return "kirocrew-core"


class _NoBackend(Exception):
    """The fake spawn stops at the gate: nothing here needs a real process."""


def _grant_frame(servers: dict[str, list[str]], *, regrant: bool = False) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "type": "http_grant",
        "token": TOKEN,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": "stub-token",
        "caller": {"session_key": "dashboard:chat-a", "session_type": "dashboard"},
        "servers": servers,
    }
    if regrant:
        frame["regrant"] = True
    return frame


def _daemon(pool: BackendPool, gate: SpawnGate, in_lock: dict[str, asyncio.Event]) -> Any:
    """The stub handler's ``ensure_backend`` branch: the real pool lock, gate and ping wait."""

    async def serve(reader: Any, writer: Any, identity: Any = None) -> None:
        async def send(frame: dict[str, Any]) -> None:
            writer.write(json.dumps(frame).encode() + b"\n")
            await writer.drain()

        who = json.loads(await reader.readline())["who"]
        await send({"type": "registered"})
        budget = float(json.loads(await reader.readline())["wait_budget_secs"])

        async def on_queued(position: Any) -> None:
            await send({"type": "queued"})

        async def spawn() -> Any:
            in_lock[who].set()
            permit = await gate.acquire(
                label=who,
                deadline=time.monotonic() + budget,  # flake-ok: the frame's budget, as the daemon
                on_queued=on_queued,
            )
            permit.release()
            raise _NoBackend()

        try:
            await _await_answering_pings(
                reader, writer, deque(), pool.get_or_create(_Key(), spawn), stub_uuid=who
            )
        except Exception:  # noqa: BLE001 - the probe stops at the gate or at a hang-up
            return

    return serve


async def _take(grant: Any) -> Any:
    return await http_front._take_ahead(grant, "kirocrew-core")


async def _open_own(grant: Any) -> Any:
    grant.ahead.clear()
    return await http_front._open_virtual(grant, "kirocrew-core")


@pytest.mark.asyncio
@pytest.mark.parametrize("who", [None, _take, _open_own], ids=["nobody", "initialize", "own-open"])
async def test_a_dropped_grant_frees_the_spawn_lock_its_opening_session_waited_in(monkeypatch, who):
    pool = BackendPool(8)
    gate = SpawnGate(1, floor=1, ceiling=1)
    busy = await gate.acquire(label="a backend still starting")
    in_lock = {"ahead": asyncio.Event(), "stub": asyncio.Event()}
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name, "who": "ahead"},
    )
    monkeypatch.setitem(http_front._STATE, "port", 1)
    monkeypatch.setitem(http_front._STATE, "serve", _daemon(pool, gate, in_lock))
    # Held here, so collecting the cancelled ahead task cannot close its writer
    # for it: only the session's own hang-up may free the lock.
    kept: list[Any] = []

    class _Kept(http_front._VirtualSession):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            kept.append(self)

    monkeypatch.setattr(http_front, "_VirtualSession", _Kept)
    tasks: list[asyncio.Task[Any]] = []
    try:
        http_front.apply_grant(_grant_frame({"kirocrew-core": []}), os.getpid(), os.getpid())
        await finished(in_lock["ahead"].wait(), "the ahead-session waits at the gate")
        (grant,) = http_front._GRANTS.values()
        waiting = asyncio.ensure_future(who(grant)) if who is not None else None
        await asyncio.sleep(0)
        http_front.apply_revoke({"token": TOKEN}, os.getpid(), os.getpid())

        mine, theirs = socket.socketpair()
        daemon_reader, daemon_writer = await asyncio.open_connection(sock=theirs)
        reader, writer = await asyncio.open_connection(sock=mine)
        tasks.append(
            asyncio.ensure_future(_daemon(pool, gate, in_lock)(daemon_reader, daemon_writer))
        )
        writer.write(b'{"type":"register","who":"stub"}\n')
        writer.write(b'{"type":"ensure_backend","wait_budget_secs":600}\n')
        await writer.drain()
        assert json.loads(await finished(reader.readline(), "registered"))["type"] == "registered"
        # Not after the ahead-session's 600 s budget: the stub takes the lock and is
        # told its place in the queue.
        await finished(in_lock["stub"].wait(), "the stub takes the spawn lock")
        frame = json.loads(await finished(reader.readline(), "the stub's first frame"))
        assert frame["type"] == "queued"
        assert all(session.closed for session in kept) and grant.opening is None
        if waiting is not None:
            assert await finished(waiting, "the request's own answer") is None
        writer.close()
    finally:
        for task in tasks:
            task.cancel()
        busy.release()
        http_front._GRANTS.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("regrant", "ahead"), [(True, []), (False, ["kirocrew-core"])], ids=["regrant", "first"]
)
async def test_a_regrant_opens_nothing_ahead_and_a_first_grant_its_crew_servers(
    monkeypatch, regrant, ahead
):
    # After a gatewayd restart the engine already holds its sessions; a session
    # opened ahead would only queue at the gate with nobody to take it. A first
    # grant still opens Kiro Crew's own servers ahead for the engine's first
    # initialize (fetch and git are kept as stubs there: no backend is up).
    async def serve(reader: Any, writer: Any, identity: Any = None) -> None:
        return None

    async def opening(grant: Any, server: str, serve: Any) -> None:
        return None

    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name, "poolable": True},
    )
    monkeypatch.setattr(http_front, "_open_one_ahead", opening)
    monkeypatch.setitem(http_front._STATE, "port", 1)
    monkeypatch.setitem(http_front._STATE, "serve", serve)
    try:
        frame = _grant_frame({"kirocrew-core": [], "fetch": [], "git": []}, regrant=regrant)
        answer = http_front.apply_grant(frame, os.getpid(), os.getpid())
        served = ["fetch", "git", "kirocrew-core"] if regrant else ["kirocrew-core"]
        assert answer["served"] == served
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        assert sorted(grant.ahead) == ahead
        await finished(asyncio.gather(*grant.ahead.values()), "the ahead opens")
    finally:
        http_front._GRANTS.clear()


@pytest.mark.asyncio
async def test_an_open_cancelled_before_its_writer_closes_both_ends(monkeypatch):
    # A session cancelled with its grant can be cancelled while it is still making
    # its two connection ends; nothing else holds them then.
    real_open = asyncio.open_connection
    ends: list[Any] = []
    second_call = asyncio.Event()
    never = asyncio.Event()

    async def opening(*, sock: Any, limit: int) -> Any:
        if ends:
            ends.append(sock)
            second_call.set()
            await never.wait()
        pair = await real_open(sock=sock, limit=limit)
        ends.append(pair)
        return pair

    monkeypatch.setattr(asyncio, "open_connection", opening)
    session = http_front._VirtualSession(http_front._Grant(None, 1, None, "", {}), "kirocrew-core")
    task = asyncio.ensure_future(session.open(lambda *a: None))
    await finished(second_call.wait(), "the second end is being opened")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled open")
    (daemon_reader, daemon_writer), mine = ends
    assert await finished(daemon_reader.read(), "the daemon side reads EOF") == b""
    assert daemon_writer.is_closing()
    assert mine.fileno() == -1
    assert session.writer is None


@pytest.mark.asyncio
async def test_an_open_whose_grant_ends_while_its_ends_are_made_opens_nothing(monkeypatch):
    real_open = asyncio.open_connection
    second_call, go_on = asyncio.Event(), asyncio.Event()
    pairs: list[Any] = []

    async def opening(*, sock: Any, limit: int) -> Any:
        if pairs:
            second_call.set()
            await go_on.wait()
        pairs.append(await real_open(sock=sock, limit=limit))
        return pairs[-1]

    served: list[Any] = []
    monkeypatch.setattr(asyncio, "open_connection", opening)
    grant = http_front._Grant(None, 1, None, "", {})
    grant.rule = "not_in_force"
    session = http_front._VirtualSession(grant, "kirocrew-core")
    task = asyncio.ensure_future(session.open(lambda *a: served.append(a)))
    await finished(second_call.wait(), "the second end is being opened")
    session.close()
    go_on.set()
    with pytest.raises(ConnectionError):
        await finished(task, "the closed open")
    assert served == [] and all(writer.is_closing() for _reader, writer in pairs)
    grant.opening = None  # as the grant's end leaves it
    with pytest.raises(ConnectionError, match="the grant ended"):
        await http_front._VirtualSession(grant, "kirocrew-core").open(lambda *a: None)


@pytest.mark.asyncio
async def test_a_request_that_hangs_up_as_its_ahead_session_opens_leaves_none_behind():
    grant = http_front._Grant(None, 1, None, "", {})
    session = http_front._VirtualSession(grant, "kirocrew-core")
    opened: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    grant.ahead["kirocrew-core"] = opened
    task = asyncio.ensure_future(_take(grant))
    await asyncio.sleep(0)
    assert await _take(grant) is None, "one request takes it"
    opened.set_result(session)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert session.closed
