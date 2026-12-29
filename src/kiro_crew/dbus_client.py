"""A small blocking D-Bus client over a unix-domain socket, built on :mod:`dbus_wire`.

It does only what a client of a running bus needs, and nothing that could start or
reach something the operator did not set up:

- addresses: ``unix:path=`` and ``unix:abstract=`` only, with ``%XX`` unescaping and
  ``;``-separated lists. Every other transport, autolaunch included, is skipped, so
  connecting never spawns a bus or reaches the network;
- authentication: SASL EXTERNAL with the uid the caller passes, then ``Hello``. No
  unix fd negotiation, so no message can carry a descriptor;
- calls: every call carries ``NO_AUTO_START``, so a call never activates a service,
  and must name its interface.

Every connect, send and receive is bounded: the socket timeout before each one is
the time left until ``min(deadline, now + call_timeout)``, and a bound that has
already passed raises :class:`DBusTimeout` before anything is sent. Nothing is ever
re-sent. After a timeout the connection stays usable, and a late reply is dropped
by its serial. A dropped connection, a 16-byte fixed header that does not parse,
or a reply body that does not decode closes the connection for good. The fixed
header alone sizes a message, so one whose header fields do not decode is dropped
whole and the stream stays in step.

The peer is any process with our uid, so a reply is untrusted input: the message
size is checked from the fixed header before the rest is read, and no log line,
exception message, exception argument or chained exception here carries a message
body. The one piece of a body kept is an ERROR reply's first string, clipped, on
:attr:`DBusRemoteError.text`. The header is decoded first, and a message that
answers no pending call has its body discarded unread. A reply larger than the
connection's size cap, or whose body would build more values than its element
budget, fails its own call with :class:`DBusReplyTooLarge` and leaves the stream in
step. A header over :data:`MAX_HEADER_BYTES` or :data:`HEADER_MAX_ELEMENTS`, or one
that does not decode, cannot be matched to a call, so its message is dropped and
that call times out. One :meth:`DBusConnection.call_many` shares one element
budget across its replies, so a batch cannot hold more than that alive at once.
"""

from __future__ import annotations

import errno
import logging
import socket
import string
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, NoReturn

from kiro_crew import dbus_wire, platform_compat

logger = logging.getLogger(__name__)

DEFAULT_CALL_TIMEOUT_SECS = 3.0
#: The longest SASL line accepted from the bus, CRLF included. A bus answers
#: ``OK <32 hex digits>``, so anything near this is not a bus.
MAX_AUTH_LINE_BYTES = 512

BUS_NAME = "org.freedesktop.DBus"
BUS_PATH = "/org/freedesktop/DBus"
BUS_INTERFACE = "org.freedesktop.DBus"
PROPERTIES_INTERFACE = "org.freedesktop.DBus.Properties"

#: The longest remote error text kept on :class:`DBusRemoteError`.
REMOTE_ERROR_TEXT_MAX = 200
#: The largest message a connection reads by default. An accessibility reply is a
#: name, a state set or a list of children: kilobytes, never megabytes.
DEFAULT_MAX_MESSAGE_BYTES = 1 << 20
#: The most values one reply body may build by default. A child list of 512
#: ``(so)`` references builds about 1,500.
DEFAULT_MAX_ELEMENTS = 1 << 14
#: The most values all the replies of one ``call_many`` may build together.
DEFAULT_MAX_BATCH_ELEMENTS = 1 << 18
#: A header larger than this is not read at all; its message is discarded. A real
#: header holds at most nine short fields.
MAX_HEADER_BYTES = 1 << 16
HEADER_MAX_ELEMENTS = 1 << 10

#: Bytes asked of one ``recv``. A larger message is read in pieces, so a size an
#: untrusted header claims is never allocated in one request.
_RECV_CHUNK = 65536
#: Characters an address value may carry without ``%XX`` escaping.
_ADDRESS_PLAIN = frozenset(string.ascii_letters + string.digits + "-_/.\\*")
#: Keys that make a ``unix:`` entry a listening address, which a client cannot use.
_LISTEN_ONLY_KEYS = ("dir", "tmpdir", "runtime")
#: Calls this client refuses to send. ``Properties.GetAll`` crashes Qt5's
#: accessibility bridge, and writing ``org.a11y.Status`` turns accessibility on for
#: the whole desktop session, which is the operator's switch, not ours.
_A11Y_STATUS_INTERFACE = "org.a11y.Status"
#: The connect errors that prove nothing listens at a socket's address: no such file, a
#: path through something that is no directory, and a socket nobody accepts on. Every
#: other one (``EACCES`` first of all) leaves open that a bus is there.
_NO_LISTENER_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ECONNREFUSED})
_SASL_WORDS = ("REJECTED", "ERROR", "DATA", "OK", "AGREE_UNIX_FD")


class DBusError(Exception):
    """Base of every D-Bus client error. ``name`` is a D-Bus error name or a local one."""

    default_name = "local.Error"

    def __init__(self, message: str, *, name: str | None = None) -> None:
        super().__init__(message)
        self.name = name or self.default_name


class DBusAddressError(DBusError):
    """The address holds no usable ``unix:path`` or ``unix:abstract`` entry."""

    default_name = "local.AddressError"


class DBusConnectError(DBusError):
    """No candidate of the address could be connected to."""

    default_name = "local.ConnectError"


class DBusNoListener(DBusConnectError):
    """Each candidate is proven absent (:data:`_NO_LISTENER_ERRNOS`; ``ECONNREFUSED`` only on
    Linux). One that failed any other way, such as with ``EACCES``, makes it a plain
    :class:`DBusConnectError`.
    """


class DBusPeerRefused(DBusConnectError):
    """Every candidate that connected was refused by the caller's check of its listener.

    ``reason`` is the check's phrase for the last one refused.
    """

    default_name = "local.PeerRefused"

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class DBusAuthError(DBusError):
    """The bus refused authentication, answered with a malformed line, or there is no uid."""

    default_name = "local.AuthError"


class _Rejected(DBusAuthError):
    """The bus answered ``REJECTED``: it does not take us for who we say we are."""


class DBusForeignBus(DBusAuthError):
    """The bus is not this user's and did not let us in: another user owns the socket, or
    a bus of root's (the system bus) rejected who we are. It says nothing about this
    user's desktop; a bus of this user's own that refuses is a :class:`DBusAuthError`.

    ``owner`` is the uid the kernel gave for the socket's other end. In a user namespace
    one that is not mapped there reads as the overflow uid, whoever it is.
    """

    def __init__(self, message: str, *, owner: int) -> None:
        super().__init__(message)
        self.owner = owner


class DBusTimeout(DBusError):
    """The bound passed. The connection stays usable; a late reply is dropped by serial."""

    default_name = "local.Timeout"


class DBusConnectionLost(DBusError):
    """EOF, a reset, a fixed header that does not parse, or a reply body that does not
    decode. The connection is closed."""

    default_name = "local.ConnectionLost"


class DBusRemoteError(DBusError):
    """An ERROR reply. ``name`` is its error name and ``text`` its first string, clipped.

    ``text`` is kept as an attribute only, never in the exception's message or
    arguments, because an application chooses it.
    """

    def __init__(self, name: str, text: str = "") -> None:
        super().__init__(f"the D-Bus peer answered with the error {name}", name=name)
        self.text = text[:REMOTE_ERROR_TEXT_MAX]


class DBusReplyTooLarge(DBusRemoteError):
    """A reply over the connection's size cap or its body's element budget, not returned.

    A remote error to the caller: the peer answered, with something this client
    will not build. The connection stays usable.
    """

    ERROR_NAME = "local.ReplyTooLarge"

    def __init__(self) -> None:
        super().__init__(self.ERROR_NAME)


@dataclass(frozen=True)
class Call:
    """One method call for :meth:`DBusConnection.call_many`."""

    destination: str
    path: str
    interface: str
    member: str
    signature: str = ""
    args: tuple[Any, ...] = ()


# ---------------------------------------------------------------------------
# Addresses
# ---------------------------------------------------------------------------


def _unescape(value: str) -> str | None:
    """Undo ``%XX`` escaping; ``None`` when an escape is malformed."""
    out = bytearray()
    at = 0
    while at < len(value):
        char = value[at]
        if char == "%":
            digits = value[at + 1 : at + 3]
            if len(digits) != 2 or any(d not in string.hexdigits for d in digits):
                return None
            out.append(int(digits, 16))
            at += 3
        else:
            out.extend(char.encode("utf-8", "surrogateescape"))
            at += 1
    return out.decode("utf-8", "surrogateescape")


def escape_address_value(value: str) -> str:
    """``%XX``-escape every byte of ``value`` an address must not carry plainly."""
    out = []
    for byte in value.encode("utf-8", "surrogateescape"):
        char = chr(byte)
        out.append(char if char in _ADDRESS_PLAIN else f"%{byte:02x}")
    return "".join(out)


def _parse_pairs(text: str) -> dict[str, str] | None:
    pairs: dict[str, str] = {}
    for item in text.split(","):
        key, sep, raw = item.partition("=")
        if not sep or not key or key in pairs:
            return None
        value = _unescape(raw)
        if value is None:
            return None
        pairs[key] = value
    return pairs


def parse_address(address: str) -> list[tuple[str, str]]:
    """The ``("path", p)`` and ``("abstract", name)`` candidates of a D-Bus address.

    Entries are tried in order by :func:`connect`. Every other transport (``tcp``,
    ``nonce-tcp``, ``unixexec``, ``launchd``, ``autolaunch``) and every listening
    form (``unix:dir``, ``tmpdir``, ``runtime``) is skipped, as is a malformed entry
    or a relative path. An address with nothing left raises :class:`DBusAddressError`.
    """
    found: list[tuple[str, str]] = []
    for entry in address.split(";"):
        transport, sep, rest = entry.partition(":")
        if not sep or transport != "unix" or not rest:
            continue
        pairs = _parse_pairs(rest)
        if pairs is None or any(key in pairs for key in _LISTEN_ONLY_KEYS):
            continue
        kinds = [kind for kind in ("path", "abstract") if kind in pairs]
        if len(kinds) != 1:
            continue
        kind = kinds[0]
        value = pairs[kind]
        if not value or (kind == "path" and not value.startswith("/")):
            continue
        found.append((kind, value))
    if not found:
        raise DBusAddressError("the D-Bus address has no unix:path or unix:abstract entry")
    return found


def session_bus_addresses(env: Mapping[str, str], *, uid: int | None) -> list[str]:
    """Candidate session-bus addresses, most specific first.

    ``DBUS_SESSION_BUS_ADDRESS`` when set, then ``$XDG_RUNTIME_DIR/bus``, then
    ``/run/user/<uid>/bus``: a gateway started over ssh often lacks the first while
    the desktop's bus still listens at the per-user path.
    """
    candidates: list[str] = []
    explicit = env.get("DBUS_SESSION_BUS_ADDRESS", "")
    if explicit:
        candidates.append(explicit)
    runtime = env.get("XDG_RUNTIME_DIR", "")
    if runtime.startswith("/"):
        candidates.append("unix:path=" + escape_address_value(runtime.rstrip("/") + "/bus"))
    if uid is not None:
        candidates.append(f"unix:path=/run/user/{uid}/bus")
    unique: list[str] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique


# ---------------------------------------------------------------------------
# Connecting
# ---------------------------------------------------------------------------


def connect(
    address: str,
    *,
    uid: int | None,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
    call_timeout: float = DEFAULT_CALL_TIMEOUT_SECS,
    max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
    max_elements: int = DEFAULT_MAX_ELEMENTS,
    refusal: Callable[[socket.socket], str] | None = None,
) -> DBusConnection:
    """Connect to the first candidate of ``address`` that listens, then authenticate.

    An abstract name is Linux only and is skipped elsewhere; a host without
    ``AF_UNIX`` has no candidate at all. On Linux a socket whose other end runs as
    neither ``uid`` nor root is refused before anything is sent to it: an abstract
    name has no file permissions, so any local user can bind one.

    *refusal*, when given, is asked about each connected socket before anything is
    sent on it, authentication included. A reason back closes that socket and moves on
    to the next candidate, as one that does not connect; when no later candidate
    connects, this raises :class:`DBusPeerRefused` with that reason.

    When no candidate connects it raises :class:`DBusNoListener` if every one is proven
    absent, else a plain :class:`DBusConnectError`, whichever came first.

    On Linux and macOS a unix-domain connect does not wait for the listener: one
    whose accept queue is full answers at once. Linux says ``EAGAIN``, which marks
    that bus busy (as would a connect that waited and ran out of time), and when no
    later candidate connects this raises :class:`DBusTimeout`, not
    :class:`DBusConnectError`, because the bus is there. macOS refuses a full queue
    with the ``ECONNREFUSED`` a socket file nobody listens on gets, so there the two
    cannot be told apart and both are :class:`DBusConnectError`.
    """
    candidates = parse_address(address)
    family = getattr(socket, "AF_UNIX", None)
    if family is None:
        raise DBusConnectError("this platform has no unix-domain sockets, so no D-Bus bus")
    busy = False
    absent = True
    refused = ""
    for kind, value in candidates:
        if kind == "abstract" and not platform_compat.IS_LINUX:
            absent = False
            continue
        bound = min(deadline, clock() + call_timeout)
        left = bound - clock()
        if left <= 0:
            raise DBusTimeout("the D-Bus connection could not be opened in time")
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.settimeout(left)
            sock.connect("\0" + value if kind == "abstract" else value)
        except (BlockingIOError, TimeoutError):
            sock.close()
            busy = True
            continue
        except (OSError, ValueError) as exc:
            sock.close()
            code = getattr(exc, "errno", None)
            # Elsewhere a listener whose accept queue is full refuses in the same words.
            told = code != errno.ECONNREFUSED or platform_compat.IS_LINUX
            absent = absent and told and code in _NO_LISTENER_ERRNOS
            continue
        peer = platform_compat.unix_socket_peer_uid(sock)
        if uid is not None and peer is not None and peer not in (uid, 0):
            sock.close()
            raise DBusForeignBus(
                "the D-Bus socket belongs to another user, so it was not used", owner=peer
            )
        reason = refusal(sock) if refusal is not None else ""
        if reason:
            sock.close()
            refused = reason
            continue
        try:
            conn = DBusConnection.handshake(
                sock,
                uid=uid,
                deadline=deadline,
                clock=clock,
                call_timeout=call_timeout,
                max_message_bytes=max_message_bytes,
                max_elements=max_elements,
            )
            conn.owner = peer
            return conn
        except _Rejected as exc:
            if uid is None or peer is None or peer == uid:
                raise
            raise DBusForeignBus(str(exc), owner=peer) from exc
    if refused:
        raise DBusPeerRefused("the D-Bus bus that answered was not used", reason=refused)
    if busy:
        raise DBusTimeout("the D-Bus bus was too busy to accept the connection")
    if absent:
        raise DBusNoListener("nothing is listening at the D-Bus address")
    raise DBusConnectError("the D-Bus address could not be connected to")


# ---------------------------------------------------------------------------
# The connection
# ---------------------------------------------------------------------------


def _expected_senders(destination: str) -> frozenset[str] | None:
    """Who may answer a call to ``destination``; ``None`` when that is not knowable.

    The bus stamps every message with its true sender, so a reply to a call aimed at
    a unique name comes from that name, or from the bus itself (``ServiceUnknown``,
    ``NoReply``). A well-known name's owner is not known without another call.
    """
    if destination.startswith(":") or destination == BUS_NAME:
        return frozenset({destination, BUS_NAME})
    return None


def _refuse_banned(interface: str, member: str, args: Sequence[Any]) -> None:
    if not interface:
        # Legal on the wire: the application then runs whichever of its interfaces
        # has this member, which would step around both refusals below.
        raise ValueError("every D-Bus call names its interface")
    if interface != PROPERTIES_INTERFACE:
        return
    if member == "GetAll":
        raise ValueError("Properties.GetAll is never sent: it crashes Qt5's accessibility bridge")
    if member == "Set" and args and args[0] == _A11Y_STATUS_INTERFACE:
        raise ValueError("org.a11y.Status is the operator's switch and is never written")


class DBusConnection:
    """One authenticated connection to a bus.

    Not thread-safe: exactly one owner uses it at a time. Open it with
    :func:`connect` or :meth:`handshake`; the constructor only wraps a socket.
    """

    def __init__(
        self,
        sock: socket.socket,
        *,
        clock: Callable[[], float] = time.monotonic,
        call_timeout: float = DEFAULT_CALL_TIMEOUT_SECS,
        unique_name: str = "",
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
        max_elements: int = DEFAULT_MAX_ELEMENTS,
        max_batch_elements: int = DEFAULT_MAX_BATCH_ELEMENTS,
    ) -> None:
        self._sock = sock
        self._clock = clock
        self._call_timeout = call_timeout
        self._buf = bytearray()
        self._serial = 0
        self._unique_name = unique_name
        self._closed = False
        #: The uid behind the socket, as :func:`connect` read it; ``None`` when unknown.
        self.owner: int | None = None
        self._max_message_bytes = max_message_bytes
        self._max_elements = max_elements
        self._max_batch_elements = max_batch_elements
        #: Bytes of a message being discarded that have not arrived yet. A timeout
        #: part way through leaves the rest for the next read to drop.
        self._skip = 0

    @classmethod
    def handshake(
        cls,
        sock: socket.socket,
        *,
        uid: int | None,
        deadline: float,
        clock: Callable[[], float] = time.monotonic,
        call_timeout: float = DEFAULT_CALL_TIMEOUT_SECS,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
        max_elements: int = DEFAULT_MAX_ELEMENTS,
        max_batch_elements: int = DEFAULT_MAX_BATCH_ELEMENTS,
    ) -> DBusConnection:
        """SASL EXTERNAL as ``uid``, then ``Hello``. The socket is closed on any failure."""
        conn = cls(
            sock,
            clock=clock,
            call_timeout=call_timeout,
            max_message_bytes=max_message_bytes,
            max_elements=max_elements,
            max_batch_elements=max_batch_elements,
        )
        try:
            conn._authenticate(uid, deadline)
            reply = conn.call(BUS_NAME, BUS_PATH, BUS_INTERFACE, "Hello", deadline=deadline)
            name = reply[0] if len(reply) == 1 and isinstance(reply[0], str) else ""
            if not name.startswith(":"):
                conn._lose("the bus answered Hello without a unique name")
            conn._unique_name = name
        except BaseException:
            conn.close()
            raise
        return conn

    @property
    def unique_name(self) -> str:
        return self._unique_name

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """Close the socket. Idempotent."""
        if self._closed:
            return
        self._closed = True
        self._buf.clear()
        try:
            self._sock.close()
        except OSError:
            pass

    def __enter__(self) -> DBusConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- calls -------------------------------------------------------------

    def call(
        self,
        destination: str,
        path: str,
        interface: str,
        member: str,
        signature: str = "",
        args: Sequence[Any] = (),
        *,
        deadline: float,
    ) -> tuple[Any, ...]:
        """Send one method call and wait for its reply; return the reply's body.

        Raises :class:`DBusRemoteError` (:class:`DBusReplyTooLarge` among them),
        :class:`DBusTimeout` or :class:`DBusConnectionLost`, and ``ValueError`` with
        nothing sent for a call without an interface or a refused one. While it
        waits, a signal, a method call aimed at us, a reply to another serial and a
        message whose header does not decode are each discarded unread.
        """
        serial, data = self._encode_call(destination, path, interface, member, signature, args)
        senders = _expected_senders(destination)
        bound = self._bound(deadline)
        self._send_all(data, bound)
        while True:
            got = self._read_message(
                bound, lambda head: self._answers(head, serial, senders), self._max_elements
            )
            if got is None:
                continue
            msg, used = got
            if used < 0:
                raise DBusReplyTooLarge()
            if msg.type == dbus_wire.ERROR:
                raise self._remote_error(msg)
            return msg.body

    def call_many(
        self, calls: Sequence[Call], *, deadline: float
    ) -> list[tuple[Any, ...] | DBusError]:
        """Send every call, then collect replies by serial; results keep input order.

        An unanswered call gives a :class:`DBusTimeout` and an ERROR reply a
        :class:`DBusRemoteError`, returned in its place and not raised. Only
        :class:`DBusConnectionLost` raises. Every call is encoded before the first is
        sent, so a value that cannot be encoded raises with nothing sent.
        """
        encoded = [
            self._encode_call(c.destination, c.path, c.interface, c.member, c.signature, c.args)
            for c in calls
        ]
        results: list[tuple[Any, ...] | DBusError | None] = [None] * len(encoded)
        pending: dict[int, tuple[int, frozenset[str] | None]] = {}

        def wanted(head: dbus_wire.Message) -> bool:
            entry = pending.get(head.reply_serial)
            return entry is not None and self._answers(head, head.reply_serial, entry[1])

        if encoded:
            bound = self._bound(deadline)
            spent = 0
            try:
                for index, (serial, data) in enumerate(encoded):
                    self._send_all(data, bound)
                    pending[serial] = (index, _expected_senders(calls[index].destination))
                while pending:
                    budget = max(0, min(self._max_elements, self._max_batch_elements - spent))
                    got = self._read_message(bound, wanted, budget)
                    if got is None:
                        continue
                    msg, used = got
                    index = pending.pop(msg.reply_serial)[0]
                    if used < 0:
                        results[index] = DBusReplyTooLarge()
                        continue
                    spent += used
                    results[index] = (
                        self._remote_error(msg) if msg.type == dbus_wire.ERROR else msg.body
                    )
            except DBusTimeout:
                pass
        return [
            DBusTimeout("the D-Bus call was not answered in time") if result is None else result
            for result in results
        ]

    def get_property(
        self, destination: str, path: str, interface: str, name: str, *, deadline: float
    ) -> Any:
        """``Properties.Get(interface, name)``; return the value inside the variant."""
        body = self.call(
            destination,
            path,
            PROPERTIES_INTERFACE,
            "Get",
            "ss",
            (interface, name),
            deadline=deadline,
        )
        if len(body) != 1 or not isinstance(body[0], dbus_wire.Variant):
            raise DBusError(
                "the D-Bus peer answered Properties.Get with something other than one variant",
                name="local.UnexpectedReply",
            )
        return body[0].value

    # -- internals -----------------------------------------------------------

    def _encode_call(
        self,
        destination: str,
        path: str,
        interface: str,
        member: str,
        signature: str,
        args: Sequence[Any],
    ) -> tuple[int, bytes]:
        if self._closed:
            raise DBusConnectionLost("the D-Bus connection is closed")
        _refuse_banned(interface, member, args)
        self._serial = self._serial % 0xFFFFFFFF + 1
        msg = dbus_wire.Message(
            type=dbus_wire.METHOD_CALL,
            serial=self._serial,
            flags=dbus_wire.FLAG_NO_AUTO_START,
            path=path,
            interface=interface,
            member=member,
            destination=destination,
            signature=signature,
            body=tuple(args),
        )
        return self._serial, dbus_wire.encode_message(msg)

    @staticmethod
    def _answers(msg: dbus_wire.Message, serial: int, senders: frozenset[str] | None) -> bool:
        if msg.type not in (dbus_wire.METHOD_RETURN, dbus_wire.ERROR):
            return False
        if msg.reply_serial != serial:
            return False
        return senders is None or msg.sender in senders

    @staticmethod
    def _remote_error(msg: dbus_wire.Message) -> DBusRemoteError:
        name = msg.error_name
        try:
            dbus_wire.validate_error_name(name)
        except dbus_wire.DBusWireError:
            name = "local.MalformedErrorName"
        text = msg.body[0] if msg.body and isinstance(msg.body[0], str) else ""
        return DBusRemoteError(name, text)

    def _bound(self, deadline: float) -> float:
        return min(deadline, self._clock() + self._call_timeout)

    def _left(self, bound: float) -> float:
        left = bound - self._clock()
        if left <= 0:
            raise DBusTimeout("the D-Bus peer did not answer in time")
        return left

    def _lose(self, reason: str) -> NoReturn:
        logger.debug("D-Bus connection closed: %s", reason)
        self.close()
        raise DBusConnectionLost(reason)

    def _send_all(self, data: bytes, bound: float) -> None:
        if self._closed:
            raise DBusConnectionLost("the D-Bus connection is closed")
        view = memoryview(data)
        sent = 0
        while sent < len(view):
            try:
                self._sock.settimeout(self._left(bound))
                sent += self._sock.send(view[sent:])
            except (DBusTimeout, TimeoutError):
                if sent:
                    # Part of a message is on the wire; the stream can never be
                    # resynchronised, so the connection ends instead of resending.
                    self._lose("the bus stopped reading part way through a message")
                raise DBusTimeout("the D-Bus bus did not take the message in time") from None
            except OSError:
                self._lose("the D-Bus connection failed while sending")

    def _recv_some(self, bound: float, size: int) -> None:
        if self._closed:
            raise DBusConnectionLost("the D-Bus connection is closed")
        try:
            self._sock.settimeout(self._left(bound))
            chunk = self._sock.recv(size)
        except TimeoutError:
            raise DBusTimeout("the D-Bus peer did not answer in time") from None
        except OSError:
            self._lose("the D-Bus connection failed while receiving")
        if not chunk:
            self._lose("the bus closed the D-Bus connection")
        self._buf += chunk

    def _fill(self, bound: float, size: int) -> None:
        while len(self._buf) < size:
            self._recv_some(bound, min(_RECV_CHUNK, size - len(self._buf)))

    def _discard(self, size: int, bound: float) -> None:
        """Drop the next *size* bytes of the stream, whenever they arrive."""
        self._skip += size
        while self._skip:
            if not self._buf:
                self._recv_some(bound, min(_RECV_CHUNK, self._skip))
            taken = min(self._skip, len(self._buf))
            del self._buf[:taken]
            self._skip -= taken

    def _read_message(
        self, bound: float, wants: Callable[[dbus_wire.Message], bool], budget: int
    ) -> tuple[dbus_wire.Message, int] | None:
        """The next message *wants* takes, and the values its body built.

        ``None`` is a message skipped unread: one *wants* refuses from its header,
        or one whose header is over its byte or value cap or does not decode. A
        taken message over the size cap or past *budget* values comes back as its
        header alone with ``-1``, so its call fails and the stream stays in step.
        """
        self._discard(0, bound)
        self._fill(bound, dbus_wire.HEADER_FIXED_SIZE)
        prefix = bytes(self._buf[: dbus_wire.HEADER_FIXED_SIZE])
        try:
            size = dbus_wire.message_size(prefix)
            header_end = dbus_wire.header_length(prefix)
        except dbus_wire.DBusWireError:
            self._lose("the bus sent a message with a malformed header")
        if header_end > MAX_HEADER_BYTES:
            self._discard(size, bound)
            return None
        self._fill(bound, header_end)
        try:
            head = dbus_wire.decode_header(
                bytes(self._buf[:header_end]), max_elements=HEADER_MAX_ELEMENTS
            )
        except dbus_wire.DBusWireError:
            # The fixed header has already sized the whole message, so it is dropped
            # whole and the stream stays in step. A header that does not decode
            # cannot be matched to a call; one waiting for it times out.
            self._discard(size, bound)
            return None
        if not wants(head):
            self._discard(size, bound)
            return None
        if size > self._max_message_bytes:
            self._discard(size, bound)
            return head, -1
        self._fill(bound, size)
        body = bytes(self._buf[header_end:size])
        del self._buf[:size]
        little = prefix[0] == dbus_wire.LITTLE_ENDIAN
        try:
            values, used = dbus_wire.decode_body(
                head.signature, body, little=little, max_elements=budget
            )
        except dbus_wire.DBusBudgetError:
            return head, -1
        except dbus_wire.DBusWireError:
            self._lose("the bus sent a message that does not decode")
        return replace(head, body=values), used

    def _read_line(self, bound: float) -> bytes:
        while True:
            end = self._buf.find(b"\r\n")
            if end >= 0:
                if end + 2 > MAX_AUTH_LINE_BYTES:
                    raise DBusAuthError("the bus sent an authentication line that is too long")
                line = bytes(self._buf[:end])
                del self._buf[: end + 2]
                return line
            if len(self._buf) >= MAX_AUTH_LINE_BYTES:
                raise DBusAuthError("the bus sent an authentication line that is too long")
            self._recv_some(bound, MAX_AUTH_LINE_BYTES - len(self._buf))

    def _authenticate(self, uid: int | None, deadline: float) -> None:
        if uid is None or isinstance(uid, bool) or not isinstance(uid, int) or uid < 0:
            raise DBusAuthError("SASL EXTERNAL needs this process's uid, and there is none here")
        bound = self._bound(deadline)
        hex_uid = str(uid).encode("ascii").hex().encode("ascii")
        self._send_all(b"\0AUTH EXTERNAL " + hex_uid + b"\r\n", bound)
        line = self._read_line(bound)
        if not line.startswith(b"OK "):
            word = line.split(b" ", 1)[0].decode("ascii", "replace")
            shown = word if word in _SASL_WORDS else "an unexpected line"
            kind = _Rejected if word == "REJECTED" else DBusAuthError
            raise kind(f"the bus refused SASL EXTERNAL authentication ({shown})")
        self._send_all(b"BEGIN\r\n", bound)
