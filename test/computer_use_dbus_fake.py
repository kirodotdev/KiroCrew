"""A scripted D-Bus bus for tests: one thread serving one end of a socket.

:class:`FakeBusPeer` speaks the bus side of SASL EXTERNAL, answers ``Hello`` the way
dbus-daemon does (the reply, then a ``NameAcquired`` signal the client must skip),
and answers every other method call through a handler the test registers for its
``(interface, member)``. A handler runs on the peer thread, may send anything first
(a signal, a late reply, raw bytes), and returns :class:`Reply`, :class:`ErrorReply`
or :data:`NO_REPLY`. An unhandled call gets ``UnknownMethod``, as from a real bus.

Every message the peer decodes is appended to :attr:`FakeBusPeer.received`, so a
test can count what the client sent and prove nothing was re-sent.

The peer's own socket waits are bounded by ``FALLBACK_TIMEOUT_SECS``: a lost-run
bound only, since every test either gets its answer or closes the client.
:meth:`FakeBusPeer.stop` wakes the thread through a second socket pair and closes
the bus socket only after the thread has returned, because closing a socket that
another thread is blocked on does not wake that thread on macOS.
"""

from __future__ import annotations

import contextlib
import itertools
import select
import socket
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from kiro_crew import dbus_wire
from kiro_crew.dbus_client import BUS_INTERFACE, BUS_NAME, BUS_PATH, DBusConnection
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: What a real dbus-daemon answers to a good AUTH EXTERNAL: OK and the server guid.
AUTH_OK = b"OK 0123456789abcdef0123456789abcdef\r\n"


@dataclass(frozen=True)
class Reply:
    """A METHOD_RETURN with this body."""

    signature: str = ""
    body: tuple[Any, ...] = ()


@dataclass(frozen=True)
class ErrorReply:
    """An ERROR reply; ``text`` becomes its one string argument when given."""

    name: str
    text: str | None = None


#: A handler result: send nothing back.
NO_REPLY = object()

Handler = Callable[[dbus_wire.Message, "FakeBusPeer"], Any]


class FakeBusPeer:
    """The bus end of one connection, run on its own thread."""

    def __init__(
        self,
        sock: socket.socket,
        *,
        unique_name: str = ":1.42",
        auth_reply: bytes = AUTH_OK,
    ) -> None:
        self._sock = sock
        self.unique_name = unique_name
        self.auth_reply = auth_reply
        self.handlers: dict[tuple[str, str], Handler] = {}
        #: Every message decoded after BEGIN, in arrival order.
        self.received: list[dbus_wire.Message] = []
        #: The AUTH line the client sent, without its CRLF; ``None`` until read.
        self.auth_line: bytes | None = None
        #: Whether the client sent BEGIN.
        self.begun = False
        #: Anything the peer thread raised that was not the socket closing.
        self.errors: list[BaseException] = []
        self._buf = bytearray()
        self._serials = itertools.count(1)
        self._send_lock = threading.Lock()
        self._wake_r, self._wake_w = socket.socketpair()
        self._thread = threading.Thread(target=self._run, name="fake-dbus-peer", daemon=True)
        self.handle(BUS_INTERFACE, "Hello", _hello)

    @classmethod
    def pair(cls, **kwargs: Any) -> tuple[FakeBusPeer, socket.socket]:
        """A peer on one end of a fresh socket pair, and the client's end."""
        server, client = socket.socketpair()
        return cls(server, **kwargs), client

    # -- scripting ----------------------------------------------------------

    def handle(self, interface: str, member: str, handler: Handler) -> None:
        self.handlers[(interface, member)] = handler

    def answer(self, interface: str, member: str, signature: str = "", *body: Any) -> None:
        """Answer every call of ``interface.member`` with this one body."""
        self.handle(interface, member, lambda _msg, _peer: Reply(signature, tuple(body)))

    def calls(self, member: str | None = None) -> list[dbus_wire.Message]:
        """The method calls received so far, optionally only those of ``member``."""
        return [
            msg
            for msg in list(self.received)
            if msg.type == dbus_wire.METHOD_CALL and (member is None or msg.member == member)
        ]

    # -- sending --------------------------------------------------------------

    def send_raw(self, data: bytes, *, chunk: int | None = None) -> None:
        """Write raw bytes, ``chunk`` bytes per ``sendall`` when given."""
        step = chunk or len(data) or 1
        with self._send_lock:
            for start in range(0, len(data), step):
                self._sock.sendall(data[start : start + step])

    def send(self, msg: dbus_wire.Message, *, chunk: int | None = None) -> None:
        self.send_raw(dbus_wire.encode_message(msg), chunk=chunk)

    def next_serial(self) -> int:
        return next(self._serials)

    def reply_to(
        self,
        call: dbus_wire.Message,
        signature: str = "",
        body: tuple[Any, ...] = (),
        *,
        sender: str | None = None,
        chunk: int | None = None,
    ) -> None:
        self.send(
            dbus_wire.Message(
                type=dbus_wire.METHOD_RETURN,
                serial=self.next_serial(),
                reply_serial=call.serial,
                destination=self.unique_name,
                sender=sender if sender is not None else _default_sender(call),
                signature=signature,
                body=body,
            ),
            chunk=chunk,
        )

    def error_to(
        self,
        call: dbus_wire.Message,
        name: str,
        text: str | None = None,
        *,
        sender: str | None = None,
    ) -> None:
        self.send(
            dbus_wire.Message(
                type=dbus_wire.ERROR,
                serial=self.next_serial(),
                reply_serial=call.serial,
                error_name=name,
                destination=self.unique_name,
                sender=sender if sender is not None else _default_sender(call),
                signature="s" if text is not None else "",
                body=(text,) if text is not None else (),
            )
        )

    def signal(
        self,
        path: str = "/org/example/Noise",
        interface: str = "org.example.Noise",
        member: str = "Tick",
        signature: str = "",
        body: tuple[Any, ...] = (),
        *,
        sender: str = BUS_NAME,
    ) -> None:
        self.send(
            dbus_wire.Message(
                type=dbus_wire.SIGNAL,
                serial=self.next_serial(),
                path=path,
                interface=interface,
                member=member,
                sender=sender,
                signature=signature,
                body=body,
            )
        )

    def hang_up(self) -> None:
        """End the stream the way a bus that drops the client does: the client reads EOF.

        Only the write half is shut. On macOS ``SHUT_RDWR`` flushes the read half and
        then usually fails with ``ENOTCONN``; when the client's next call arrives at that
        moment, the client never reads EOF and waits out its call timeout.
        """
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_WR)

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> FakeBusPeer:
        self._thread.start()
        return self

    def stop(self) -> None:
        """Wake the peer thread, join it under the lost-run bound, then close its sockets."""
        if self._thread.is_alive():
            self._wake_w.send(b"\0")
            self._thread.join(FALLBACK_TIMEOUT_SECS)
            assert not self._thread.is_alive(), "the fake D-Bus peer thread did not stop"
        for sock in (self._sock, self._wake_r, self._wake_w):
            sock.close()

    def __enter__(self) -> FakeBusPeer:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # -- the thread -----------------------------------------------------------

    def _recv(self) -> bool:
        readable, _, _ = select.select([self._sock, self._wake_r], [], [], FALLBACK_TIMEOUT_SECS)
        if not readable or self._wake_r in readable:
            return False
        chunk = self._sock.recv(65536)
        if not chunk:
            return False
        self._buf += chunk
        return True

    def _read_line(self) -> bytes | None:
        while b"\r\n" not in self._buf:
            if not self._recv():
                return None
        end = self._buf.index(b"\r\n")
        line = bytes(self._buf[:end])
        del self._buf[: end + 2]
        return line

    def _read_message(self) -> dbus_wire.Message | None:
        while len(self._buf) < dbus_wire.HEADER_FIXED_SIZE:
            if not self._recv():
                return None
        size = dbus_wire.message_size(bytes(self._buf[: dbus_wire.HEADER_FIXED_SIZE]))
        while len(self._buf) < size:
            if not self._recv():
                return None
        raw = bytes(self._buf[:size])
        del self._buf[:size]
        return dbus_wire.decode_message(raw)

    def _authenticate(self) -> bool:
        while not self._buf:
            if not self._recv():
                return False
        if self._buf[0] != 0:
            raise AssertionError("the client did not send the SASL NUL byte first")
        del self._buf[:1]
        self.auth_line = self._read_line()
        if self.auth_line is None:
            return False
        self.send_raw(self.auth_reply)
        if not self.auth_reply.startswith(b"OK "):
            # A bus that refuses a client hangs up; an empty reply is then plain EOF.
            self._sock.shutdown(socket.SHUT_WR)
            return False
        if self._read_line() != b"BEGIN":
            return False
        self.begun = True
        return True

    def _run(self) -> None:
        try:
            self._sock.settimeout(FALLBACK_TIMEOUT_SECS)
            if not self._authenticate():
                return
            while True:
                msg = self._read_message()
                if msg is None:
                    return
                self.received.append(msg)
                if msg.type != dbus_wire.METHOD_CALL:
                    continue
                handler = self.handlers.get((msg.interface, msg.member))
                if handler is None:
                    self.error_to(msg, "org.freedesktop.DBus.Error.UnknownMethod", "no handler")
                    continue
                result = handler(msg, self)
                if isinstance(result, ErrorReply):
                    self.error_to(msg, result.name, result.text)
                elif isinstance(result, Reply):
                    self.reply_to(msg, result.signature, result.body)
                elif result is not NO_REPLY:
                    raise AssertionError(f"a fake handler returned {result!r}")
        except OSError:
            return
        except BaseException as exc:
            # Surfaced through ``errors``: an assertion in a handler must fail the test.
            self.errors.append(exc)


def _default_sender(call: dbus_wire.Message) -> str:
    if call.destination == BUS_NAME or not call.destination:
        return BUS_NAME
    if call.destination.startswith(":"):
        return call.destination
    return ":1.7"


def _hello(msg: dbus_wire.Message, peer: FakeBusPeer) -> Any:
    assert msg.path == BUS_PATH and msg.destination == BUS_NAME
    peer.reply_to(msg, "s", (peer.unique_name,), sender=BUS_NAME)
    peer.signal(
        "/org/freedesktop/DBus",
        BUS_INTERFACE,
        "NameAcquired",
        "s",
        (peer.unique_name,),
        sender=BUS_NAME,
    )
    return NO_REPLY


def exception_chain(exc: BaseException) -> list[BaseException]:
    """*exc*, then every exception reachable from it through ``__cause__`` and ``__context__``.

    A test of what an error carries walks all of them: ``raise ... from None`` only
    hides ``__context__`` from a printed traceback, and the chained object stays
    reachable from the error a caller holds.
    """
    seen: list[BaseException] = []
    todo: list[BaseException | None] = [exc]
    while todo:
        current = todo.pop()
        if current is None or any(current is known for known in seen):
            continue
        seen.append(current)
        todo += [current.__cause__, current.__context__]
    return seen


@contextlib.contextmanager
def bus_pair(
    *,
    uid: int = 1000,
    clock: Callable[[], float],
    deadline: float = FALLBACK_TIMEOUT_SECS,
    call_timeout: float = FALLBACK_TIMEOUT_SECS,
    wrap: Callable[[socket.socket], Any] | None = None,
    **peer_kwargs: Any,
) -> Iterator[tuple[FakeBusPeer, DBusConnection]]:
    """A started peer and a client connection that has finished SASL and Hello.

    ``wrap`` stands in front of the client's socket, for a test that must see or
    hold the client's reads.
    """
    peer, client = FakeBusPeer.pair(**peer_kwargs)
    with peer:
        conn = DBusConnection.handshake(
            wrap(client) if wrap is not None else client,
            uid=uid,
            deadline=deadline,
            clock=clock,
            call_timeout=call_timeout,
        )
        try:
            yield peer, conn
        finally:
            conn.close()
    assert not peer.errors, peer.errors
