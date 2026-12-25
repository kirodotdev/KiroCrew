"""A front session's refusals at close reach the daemon task that serves its socket.

``http_front._VirtualSession.open`` starts the daemon's ``serve`` on the other end of
a socketpair and keeps that task in ``session.tasks``. A server request still queued
at :meth:`close` is answered with a JSON-RPC error written to that socket, so the
task must still be reading when it is written: it forwards the refusal, reads EOF
and ends by itself. These tests wire ``serve`` through the real ``open`` with a
stand-in that reads the way ``daemon/connection.py`` does (``readuntil`` in the
task, ``CancelledError`` not caught, teardown in ``finally``).
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import random
from types import SimpleNamespace
from typing import Any, Optional

import mcp_http_memory_wire as wire
import pytest

from kiro_crew.mcp_gateway import http_front, http_front_events, http_rule
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished

_REQ = {"jsonrpc": "2.0", "id": "srv-1", "method": "elicitation/create", "params": {}}


def _note(i: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": "notifications/message", "params": {"n": i}}


class _Daemon:
    """The daemon's side: answers the register handshake, then records what it reads."""

    def __init__(
        self,
        ignore_eof: bool = False,
        gate: Any = None,
        keep_open: bool = False,
        hold_ready: bool = False,
    ) -> None:
        self.forwarded: list[dict[str, Any]] = []
        self.torn_down = False
        self.writer: Any = None
        self.ignore_eof = ignore_eof
        #: Serve ends but leaves its end of the socket open, as a hung daemon would.
        self.keep_open = keep_open
        #: Never answers ``ensure_backend``: ``open`` waits in its readline.
        self.hold_ready = hold_ready
        self.asked = False
        #: Held, serve stops reading after the handshake (a forward that is stuck).
        self.gate: Any = gate

    async def serve(self, reader: asyncio.StreamReader, writer: Any, identity: Any) -> None:
        self.writer = writer
        try:
            await reader.readuntil(b"\n")
            writer.write(b'{"type":"registered"}\n')
            await reader.readuntil(b"\n")
            self.asked = True
            if self.hold_ready:
                with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
                    await reader.readuntil(b"\n")  # to the front's EOF
                return
            writer.write(b'{"type":"ready"}\n')
            if self.gate is not None:
                await self.gate.wait()
            while True:
                try:
                    line = await reader.readuntil(b"\n")
                except (asyncio.IncompleteReadError, ConnectionError):
                    # EOF, or the front's socket dropped (a close's bound passed).
                    if self.ignore_eof:
                        await asyncio.Event().wait()  # a forward that never returns
                    return
                self.forwarded.append(json.loads(line))
        finally:
            self.torn_down = True
            if not self.keep_open:
                writer.close()


def _servers_id(given: str) -> Any:
    """The server's id in the one the client was given for it (``OpenAsks``)."""
    return json.loads(given.split("-", 4)[4]) if given.startswith("kirocrew-ask-") else given


class _Recording(http_front_events.EventQueue):
    def __init__(self) -> None:
        super().__init__()
        self.ids: list[Any] = []

    def put_nowait(self, item: Any) -> None:
        if "method" in item and "id" in item:
            self.ids.append(_servers_id(item["id"]))
        super().put_nowait(item)


async def _opened(daemon: _Daemon) -> http_front._VirtualSession:
    grant = SimpleNamespace(
        caller=None,
        pid=UNALLOCATABLE_PID,
        stub_session_token="t",
        pid_start_id=None,
        registers={"srv": {"type": "register"}},
        sessions={},
        opening=set(),
        rule=http_rule.NOT_IN_FORCE,
    )
    session = http_front._VirtualSession(grant, "srv")  # type: ignore[arg-type]
    session.events = _Recording()
    await session.open(daemon.serve)
    return session


@pytest.fixture(autouse=True)
def _the_test_ends_the_bound(_floor_monkeypatch) -> None:
    """The close's bound never passes on its own: a case about it moves the clock on
    (:func:`_an_hour_on`), however long the machine stands still."""
    _floor_monkeypatch.setattr(http_front, "_SERVE_END_SECS", 1200.0)  # flake-ok: never waited out


async def _settled(session: http_front._VirtualSession) -> None:
    """Every task the session started has ended."""
    # The close adds its own last task in the turn that says the session ended.
    await finished(session.ended.wait(), "the session's end")
    await asyncio.wait(session.tasks, timeout=default_timeout())
    assert all(t.done() for t in session.tasks)
    assert asyncio.all_tasks() == {asyncio.current_task()}


class _Drains:
    """Calls to a writer's ``drain``: ``pending()`` have not returned, ``started`` began."""

    pending = 0
    started = 0

    def __call__(self) -> int:
        return self.pending


def _waiting_drains(writer: Any, task_name: Optional[str] = None) -> _Drains:
    """How many ``drain`` calls on *writer* have started and not returned.

    With *task_name*, only those awaited by the task of that name: a drain a background
    task waits in holds nobody, so it must not count as the pump being held.

    A drain returns at once while the transport is below its mark, so one that has not
    returned is parked for room. That is the product's own state, and it holds on any
    platform: the kernel's socket buffers decide how many bytes sit in the transport
    when the writer parks (macOS holds far less than Linux), so a byte count cannot.
    """
    drain = writer.drain
    count = _Drains()

    async def counted() -> None:
        task = asyncio.current_task()
        mine = task_name is None or (task is not None and task.get_name() == task_name)
        count.pending += mine
        count.started += mine
        try:
            await drain()
        finally:
            count.pending -= mine

    writer.drain = counted
    return count


async def _backed_up(session: http_front._VirtualSession) -> None:
    """Write lines serve does not read until the transport itself is over its mark.

    One big write cannot do this: a proactor loop (Windows) takes a send whole when it
    completes at once, so the buffer reads 0 and the next ``drain`` returns. The yield
    after each write lets such a send settle, so what is over the mark then is stuck.
    The bound is far past any socket's buffers, so a miss is a failure, not a hang.
    """
    writer = session.writer
    transport = writer.transport  # type: ignore[union-attr]
    high = transport.get_write_buffer_limits()[1]
    for _ in range(4096):
        writer.write(b'{"n":0}\n' * 8192)  # type: ignore[union-attr]
        await asyncio.sleep(0)
        if transport.get_write_buffer_size() > high:
            return
    raise AssertionError("the transport never passed its high-water mark")


async def _an_hour_on() -> None:
    """Move the loop's clock an hour on and let every timer due sooner fire."""
    loop = asyncio.get_running_loop()
    passed = asyncio.Event()
    loop.call_later(1800, passed.set)  # ours, due before the hour: it fires after theirs
    real_time = loop.time
    loop.time = lambda: real_time() + 3600  # type: ignore[method-assign]
    try:
        await passed.wait()
        await asyncio.sleep(0)  # a yield: a cancel that timer made reaches its task
    finally:
        del loop.time


def _answers(daemon: _Daemon) -> list[Any]:
    return [f["id"] for f in daemon.forwarded if "error" in f]


@pytest.mark.asyncio
async def test_a_refusal_at_close_reaches_the_serve_task_which_ends_on_eof() -> None:
    daemon = _Daemon()
    session = await _opened(daemon)
    serve = session.tasks[0]
    session._queue(session._as_asked(_REQ))
    session.events.put_nowait(_note(1))
    session.close()
    await _settled(session)
    assert _answers(daemon) == ["srv-1"]
    assert daemon.forwarded[0]["error"]["code"] == -32603
    assert not serve.cancelled() and daemon.torn_down
    assert session.serve_timer is not None and session.serve_timer.cancelled()
    assert session.writer is not None and session.writer.is_closing()


@pytest.mark.asyncio
async def test_a_serve_task_that_does_not_end_is_cancelled_at_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire.install(monkeypatch, http_front)
    daemon = _Daemon(ignore_eof=True)
    session = await _opened(daemon)
    serve = session.tasks[0]
    session._queue(session._as_asked(_REQ))
    session.close()
    await async_wait_until(lambda: _answers(daemon) == ["srv-1"])  # serve read the refusal
    assert not serve.done()  # and ignores the EOF behind it: only the bound ends it
    await _an_hour_on()  # the bound passes on the loop's clock, not the OS's
    await _settled(session)
    assert serve.cancelled() and daemon.torn_down
    assert session.serve_timer is not None


@pytest.mark.asyncio
async def test_a_close_ends_at_the_bound_when_the_daemons_end_stays_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire.install(monkeypatch, http_front)
    daemon = _Daemon(keep_open=True)
    session = await _opened(daemon)
    session.close()
    await async_wait_until(lambda: daemon.torn_down)  # serve ended and sends no EOF
    await _an_hour_on()  # only the close's own bound is left to end the read
    await _settled(session)
    assert session.writer is not None and session.writer.is_closing()


@pytest.mark.asyncio
@pytest.mark.parametrize("rst", [False, True])
async def test_an_idle_session_closed_from_outside_reads_to_the_daemons_eof(
    monkeypatch: pytest.MonkeyPatch, rst: bool
) -> None:
    """The pump sits in ``readline`` holding the reader; the read to EOF waits for it."""
    wire.install(monkeypatch, http_front, rst_drops_unread=rst)
    gate = asyncio.Event()
    daemon = _Daemon(gate=gate)  # serve reads nothing until the test lets it
    session = await _opened(daemon)
    await asyncio.sleep(0)  # a yield: the pump reaches its readline
    session._queue(session._as_asked(_REQ))
    session.close()
    reading = session.tasks[-1]
    await asyncio.sleep(0)  # a yield: the read to EOF takes its first steps
    await asyncio.sleep(0)
    assert not reading.done()
    assert not session.writer.transport.is_closing()  # type: ignore[union-attr]
    daemon.writer.write(json.dumps(_note(1)).encode() + b"\n")  # sent after the close
    gate.set()
    await _settled(session)
    assert reading.exception() is None
    assert _answers(daemon) == ["srv-1"]


@pytest.mark.asyncio
async def test_a_close_while_open_waits_for_ready_ends_the_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No pump yet: ``open`` holds the reader, and the close ends it as before."""
    wire.install(monkeypatch, http_front)
    daemon = _Daemon(hold_ready=True)
    grant = SimpleNamespace(
        caller=None,
        pid=UNALLOCATABLE_PID,
        stub_session_token="t",
        pid_start_id=None,
        registers={"srv": {"type": "register"}},
        sessions={},
        opening=set(),
        rule=http_rule.NOT_IN_FORCE,
    )
    session = http_front._VirtualSession(grant, "srv")  # type: ignore[arg-type]
    opening = asyncio.ensure_future(session.open(daemon.serve))
    await async_wait_until(lambda: daemon.asked)
    session.close()
    with pytest.raises(ConnectionError):
        await opening
    assert len(session.tasks) == 1  # serve only: no read to EOF beside open's readline
    await _settled(session)


@pytest.mark.asyncio
async def test_a_pump_ended_by_a_reader_error_closes_and_reads_to_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pump's own close, from its ``finally`` after the reader raised."""
    wire.install(monkeypatch, http_front)
    monkeypatch.setattr(http_front, "_MAX_BODY_BYTES", 4096)
    daemon = _Daemon()
    session = await _opened(daemon)
    pump = session.tasks[1]
    daemon.writer.write(b"x" * 10_000 + b"\n")  # past the reader's limit: readline raises
    await async_wait_until(lambda: session.closed)
    await _settled(session)
    assert isinstance(pump.exception(), ValueError)
    assert session.tasks[-1].exception() is None
    assert session.writer is not None and session.writer.is_closing()


@pytest.mark.asyncio
async def test_a_reset_during_the_read_to_eof_ends_it_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The daemon's end resets while the close reads to EOF: the read ends, nothing raised."""
    wire.install(monkeypatch, http_front)
    daemon = _Daemon(gate=asyncio.Event())  # serve reads nothing, so it sends no EOF
    session = await _opened(daemon)
    await asyncio.sleep(0)  # a yield: the pump reaches its readline
    session.close()
    reading = session.tasks[-1]
    daemon.writer.transport.abort()  # an RST: the front's read raises ConnectionResetError
    await asyncio.wait([reading], timeout=30)
    assert reading.done() and reading.exception() is None
    assert session.writer is not None and session.writer.is_closing()
    await _an_hour_on()  # serve never reads on: the close's bound ends it
    await _settled(session)


@pytest.mark.asyncio
async def test_the_close_retrieves_the_pumps_own_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pump that ended on a reader error leaves no "never retrieved" to the loop."""
    wire.install(monkeypatch, http_front)
    monkeypatch.setattr(http_front, "_MAX_BODY_BYTES", 4096)
    loop = asyncio.get_running_loop()
    reported: list[str] = []
    monkeypatch.setattr(  # restored by monkeypatch before the loop closes
        loop, "call_exception_handler", lambda context: reported.append(context["message"])
    )
    daemon = _Daemon()
    session = await _opened(daemon)
    daemon.writer.write(b"x" * 10_000 + b"\n")  # past the reader's limit: readline raises
    await async_wait_until(lambda: session.closed)
    await _settled(session)
    session.tasks.clear()  # no reference left: a task the close did not look at is reported
    gc.collect()
    assert not [m for m in reported if "never retrieved" in m]


@pytest.mark.asyncio
async def test_a_register_refused_closes_with_no_pump(monkeypatch: pytest.MonkeyPatch) -> None:
    """``open`` fails part way and closes; no read to EOF is started without a pump."""
    wire.install(monkeypatch, http_front)

    async def refuse(reader: Any, writer: Any, identity: Any) -> None:
        await reader.readuntil(b"\n")
        writer.write(b'{"type":"refused","reason":"no"}\n')
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            await reader.readuntil(b"\n")
        writer.close()

    grant = SimpleNamespace(
        caller=None,
        pid=UNALLOCATABLE_PID,
        stub_session_token="t",
        pid_start_id=None,
        registers={"srv": {"type": "register"}},
        sessions={},
        opening=set(),
        rule=http_rule.NOT_IN_FORCE,
    )
    session = http_front._VirtualSession(grant, "srv")  # type: ignore[arg-type]
    with pytest.raises(ConnectionError):
        await session.open(refuse)
    assert len(session.tasks) == 1  # serve only
    await _settled(session)


@pytest.mark.asyncio
@pytest.mark.parametrize("net", ["os sockets", "memory wire"])
async def test_a_write_queued_behind_a_parked_drain_fails_as_a_closed_session(
    monkeypatch: pytest.MonkeyPatch, net: str
) -> None:
    """A close half-closes the writer: the next ``_write`` to take the lock must not write."""
    if net != "os sockets":
        wire.install(monkeypatch, http_front)
    monkeypatch.setattr(http_front, "_MAX_BODY_BYTES", 4096)  # serve's reader pauses at 8 KB
    gate = asyncio.Event()
    daemon = _Daemon(gate=gate)  # serve reads nothing: the first write parks in its drain
    session = await _opened(daemon)
    drains = _waiting_drains(session.writer)
    await _backed_up(session)  # past any socket's buffers: the next drain parks
    first = asyncio.ensure_future(session._write(_note(1)))
    await async_wait_until(lambda: drains() > 0)
    second = asyncio.ensure_future(session._write({"jsonrpc": "2.0", "method": "n"}))
    await asyncio.sleep(0)  # a yield: the second waits on the write lock
    assert session.write_lock.locked() and not second.done()
    session.close()
    gate.set()
    await asyncio.gather(first, return_exceptions=True)
    with pytest.raises(ConnectionError):
        await second
    await _settled(session)


@pytest.mark.asyncio
@pytest.mark.parametrize("net", ["os sockets", "memory wire"])
async def test_a_write_after_the_close_fails_at_once_behind_a_parked_drain(
    monkeypatch: pytest.MonkeyPatch, net: str
) -> None:
    """A ``_write`` that arrives after the close does not wait for the write lock."""
    if net != "os sockets":
        wire.install(monkeypatch, http_front)
    monkeypatch.setattr(http_front, "_MAX_BODY_BYTES", 4096)  # serve's reader pauses at 8 KB
    gate = asyncio.Event()
    daemon = _Daemon(gate=gate)  # serve reads nothing: the first write parks in its drain
    session = await _opened(daemon)
    drains = _waiting_drains(session.writer)
    await _backed_up(session)  # past any socket's buffers: the next drain parks
    first = asyncio.ensure_future(session._write(_note(1)))
    await async_wait_until(lambda: drains() > 0)
    session.close()
    late = asyncio.ensure_future(session._write(_note(2)))
    for _ in range(3):
        await asyncio.sleep(0)  # a yield, not a wait: a late write ends without the lock
    assert late.done() and isinstance(late.exception(), ConnectionError)
    assert not first.done() and drains() > 0  # the first is still parked
    assert session.serve_timer is not None and not session.serve_timer.cancelled()
    gate.set()
    await asyncio.gather(first, return_exceptions=True)
    await _settled(session)


@pytest.mark.asyncio
async def test_a_second_close_is_a_no_op() -> None:
    daemon = _Daemon()
    session = await _opened(daemon)
    session._queue(session._as_asked(_REQ))
    session.close()
    session.close()
    await _settled(session)
    assert _answers(daemon) == ["srv-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(24))
async def test_each_queued_server_request_is_answered_exactly_once(seed: int) -> None:
    rng = random.Random(seed)
    daemon = _Daemon()
    session = await _opened(daemon)
    cap = http_front_events.MAX_QUEUED_EVENTS
    frames = [
        dict(_REQ, id=f"srv-{i}") if rng.random() < 0.5 else _note(i)
        for i in range(cap + rng.randrange(0, 8))
    ]
    held = asyncio.Event()
    holder = None
    if rng.random() < 0.5:
        # A request write holds the lock while the pump evicts and the close comes.
        async def hold() -> None:
            async with session.write_lock:
                await held.wait()

        holder = asyncio.ensure_future(hold())
    daemon.writer.write(b"".join(json.dumps(f).encode() + b"\n" for f in frames))
    for _ in range(rng.randrange(0, 40)):
        await asyncio.sleep(0)  # a yield, not a wait: picks where the close lands
        if rng.random() < 0.1 and not session.events.empty():
            session.events.get_nowait()  # a GET stream took it: open, so owed an answer too
    session.close()
    if rng.random() < 0.5:
        session.close()
    held.set()
    if holder is not None:
        await holder
    await _settled(session)
    queued = session.events.ids  # type: ignore[attr-defined]
    answers = _answers(daemon)
    assert len(answers) == len(set(answers))
    assert sorted(answers) == sorted(queued)


def test_a_close_with_no_running_loop_raises_nothing() -> None:
    session = http_front._VirtualSession(SimpleNamespace(sessions={}, opening=set()), "srv")  # type: ignore[arg-type]
    written: list[bytes] = []
    session.writer = SimpleNamespace(write=written.append, close=lambda: None)  # type: ignore[assignment]
    session._queue(session._as_asked(_REQ))
    session.close()
    session.close()
    assert session.closed
    # With no loop the refusal is written at once, before the writer closes.
    assert [json.loads(w)["id"] for w in written] == ["srv-1"]


@pytest.mark.asyncio
async def test_a_queue_full_refusal_then_the_pumps_close_reaches_serve() -> None:
    """The pump refuses, then closes in the same turn at EOF: serve still reads it."""
    daemon = _Daemon()
    session = await _opened(daemon)
    frames = [_REQ] + [_note(i) for i in range(http_front_events.MAX_QUEUED_EVENTS)]
    daemon.writer.write(b"".join(json.dumps(f).encode() + b"\n" for f in frames))
    daemon.writer.write_eof()  # the pump ends at EOF and closes the session
    await _settled(session)
    assert _answers(daemon) == ["srv-1"]
    assert "queue was full" in daemon.forwarded[0]["error"]["message"]


@pytest.mark.asyncio
async def test_a_per_chat_refusal_then_the_copys_close_reaches_serve(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal is written, then the copy closes its virtual before serve read it."""
    from kiro_crew.mcp_gateway import http_per_chat, per_chat_record

    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    daemon = _Daemon()
    virtual = await _opened(daemon)
    copy = http_per_chat.copy_for("k-serve", "browser", "rk", lambda: (virtual, None))
    copy.virtual = virtual
    virtual.per_chat = ()  # its frames are the copy's to name
    chat = http_per_chat.PerChatSession(copy, lambda sid: None)
    chat.push(copy._ask(chat, _REQ))
    chat.close()
    await asyncio.sleep(0)  # a yield: the close refuses one loop turn later
    await asyncio.gather(*chat._refusals)
    copy.close()
    await _settled(virtual)
    assert _answers(daemon) == ["srv-1"]
    assert copy._owner_of == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["serve reads", "close while parked"])
@pytest.mark.parametrize("net", ["os sockets", "memory wire", "memory wire with reset"])
async def test_a_serve_that_stops_reading_stops_the_pump(
    monkeypatch: pytest.MonkeyPatch, end: str, net: str
) -> None:
    """Each queue-full refusal waits for room: the front's write buffer stays bounded.

    A close while the pump waits loses nothing: the refusal was written before the wait.
    """
    if net != "os sockets":
        wire.install(monkeypatch, http_front, rst_drops_unread=net.endswith("reset"))
    monkeypatch.setattr(http_front, "_MAX_BODY_BYTES", 4096)  # serve's reader pauses at 8 KB
    gate = asyncio.Event()
    daemon = _Daemon(gate=gate)
    session = await _opened(daemon)
    transport = session.writer.transport  # type: ignore[union-attr]
    high = transport.get_write_buffer_limits()[1]
    parked = _waiting_drains(session.writer, "mcp-http-pump")  # held until serve reads
    #: Set when a drain was cancelled with the session open: it gave up on no room.
    gave_up = asyncio.Event()
    drain = session.writer.drain  # type: ignore[union-attr]

    async def watched() -> None:
        try:
            await drain()
        except asyncio.CancelledError:
            if not session.closed:
                gave_up.set()
            raise

    session.writer.drain = watched  # type: ignore[method-assign, union-attr]
    # About 2 MB of refusals: more than serve and the sockets take, whatever their sizes.
    ids = [f"srv-{i}" for i in range(20_000)]

    async def flood() -> None:
        # The backend's stdout as the daemon forwards it: each line waits for room.
        with contextlib.suppress(ConnectionError):
            for i in ids:
                if daemon.writer.is_closing():
                    return  # serve ended and closed its end: a backend writes no more
                daemon.writer.write(json.dumps(dict(_REQ, id=i)).encode() + b"\n")
                await daemon.writer.drain()
            daemon.writer.write_eof()

    flood_waits = _waiting_drains(daemon.writer)
    flooding = asyncio.ensure_future(flood())
    bound = 4 * high
    # The pump stopped: its drain waits, so it reads no more and the daemon's own
    # drain waits for room too. A drain that gives up lets the pump go on.
    await async_wait_until(
        lambda: (parked() > 0 and flood_waits() > 0)
        or transport.get_write_buffer_size() > bound
        or gave_up.is_set()
    )
    # A drain bounded by a timer would end here.
    await _an_hour_on()
    assert not gave_up.is_set()
    assert transport.get_write_buffer_size() <= bound
    if end == "close while parked":
        session.close()
    gate.set()
    await asyncio.wait_for(flooding, 30)
    await _settled(session)
    answers = _answers(daemon)
    assert len(answers) == len(set(answers))
    if end == "close while parked":
        # Every request that reached the queue is answered; the rest were never read.
        assert sorted(answers) == sorted(session.events.ids)  # type: ignore[attr-defined]
        assert len(answers) < len(ids)
    else:
        assert sorted(answers) == sorted(ids)


def _relayed(virtual: http_front._VirtualSession, key: str) -> Any:
    """A per-chat copy on *virtual* with its relay running, and one session nobody reads."""
    from kiro_crew.mcp_gateway import http_per_chat

    copy = http_per_chat.copy_for(key, "browser", "rk", lambda: (virtual, None))
    copy.virtual = virtual
    virtual.per_chat = ()  # its frames are the copy's to name
    copy._pump = asyncio.ensure_future(copy._relay(virtual))
    return copy, http_per_chat.PerChatSession(copy, lambda sid: None)


@pytest.mark.asyncio
async def test_a_per_chat_relay_waits_for_each_refusal(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No task per evicted request: a serve that stops reading stops the relay, then the pump."""
    from kiro_crew.mcp_gateway import per_chat_record

    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    wire.install(monkeypatch, http_front)
    monkeypatch.setattr(http_front, "_MAX_BODY_BYTES", 4096)
    gate = asyncio.Event()
    daemon = _Daemon(gate=gate)
    virtual = await _opened(daemon)
    copy, chat = _relayed(virtual, "k-relay")
    transport = virtual.writer.transport  # type: ignore[union-attr]
    bound = 4 * transport.get_write_buffer_limits()[1]
    ids = [f"srv-{i}" for i in range(20_000)]

    async def flood() -> None:
        with contextlib.suppress(ConnectionError):
            for i in ids:
                daemon.writer.write(json.dumps(dict(_REQ, id=i)).encode() + b"\n")
                await daemon.writer.drain()

    flood_waits = _waiting_drains(daemon.writer)
    pump_waits = _waiting_drains(virtual.writer, "mcp-http-pump")  # type: ignore[union-attr]
    front_drains = _waiting_drains(virtual.writer)  # type: ignore[union-attr]
    flooding = asyncio.ensure_future(flood())
    # The relay parked in a refusal's drain, so the copy's queue filled behind it and
    # the pump parked too; a refusal left to a task would let the relay go on.
    await async_wait_until(
        lambda: (
            chat.events.full()
            # Less the one the relay holds and the one the pump took out to refuse.
            and virtual.events.qsize() >= http_front_events.MAX_QUEUED_EVENTS - 2
            and pump_waits() > 0
            and front_drains() > 1  # the relay's and the pump's
            and flood_waits() > 0
        )
        or len(chat._refusals) > 1
        or transport.get_write_buffer_size() > bound
    )
    started = front_drains.started
    await _an_hour_on()  # a relay held by a timer would go on, and drain again
    assert front_drains.started == started
    assert not chat._refusals
    assert transport.get_write_buffer_size() <= bound
    assert not copy._pump.done()
    assert pump_waits() > 0 and flood_waits() > 0
    gate.set()
    await asyncio.wait_for(flooding, 30)
    # No EOF ends the flood: a backend that ended closes its copy, and a request the relay
    # held then is owed nothing. Every request is answered or sits in the chat's queue.
    await async_wait_until(lambda: len(_answers(daemon)) + chat.events.qsize() == len(ids))
    # Each request still queued is still open, under the id the server gave it.
    queued = {asked.server_id for asked in copy._owner_of.values()}
    assert len(queued) == chat.events.qsize()
    answers = _answers(daemon)
    assert len(answers) == len(set(answers))
    assert sorted(answers) == sorted(set(ids) - queued)
    copy.close()
    await asyncio.gather(copy._pump, return_exceptions=True)
    await _settled(virtual)


@pytest.mark.asyncio
async def test_a_copy_close_ends_each_refusal_parked_on_a_serve_that_stopped_reading(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the close's bound the socket is dropped, which wakes every drain on it."""
    from kiro_crew.mcp_gateway import http_per_chat, per_chat_record

    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    wire.install(monkeypatch, http_front)
    monkeypatch.setattr(http_front, "_MAX_BODY_BYTES", 4096)  # serve's reader pauses at 8 KB
    # serve never reads again, and its end stays open: only the front's abort wakes a drain.
    daemon = _Daemon(gate=asyncio.Event(), keep_open=True)
    virtual = await _opened(daemon)
    copy = http_per_chat.copy_for("k-park", "browser", "rk", lambda: (virtual, None))
    copy.virtual = virtual
    virtual.per_chat = ()  # its frames are the copy's to name
    chat = http_per_chat.PerChatSession(copy, lambda sid: None)
    transport = virtual.writer.transport  # type: ignore[union-attr]
    # Bytes serve will never read: on the wire they all wait in the writer's buffer.
    virtual.writer.write(b"x" * 64 * transport.get_write_buffer_limits()[1])  # type: ignore[union-attr]
    # And requests the front's pump will not read once the copy closes, so the
    # daemon's end cannot finish its own close either.
    daemon.writer.write(
        b"".join(json.dumps(dict(_REQ, id=f"x-{i}")).encode() + b"\n" for i in range(50_000))
    )
    for n in range(3):
        chat.push(copy._ask(chat, dict(_REQ, id=f"srv-{n}")))
    chat.close()  # a DELETE while the copy runs: each request it was asked is refused
    await async_wait_until(lambda: len(chat._refusals) == 3)
    parked = set(chat._refusals)
    await asyncio.sleep(0)  # a yield: each refusal reaches its drain
    assert not any(t.done() for t in parked)
    copy.close()
    await _an_hour_on()  # the close's bound passes: the socket is dropped
    await asyncio.wait(parked, timeout=30)
    assert all(t.done() for t in parked)
    await _settled(virtual)
    assert getattr(transport, "_sock", None) is None
