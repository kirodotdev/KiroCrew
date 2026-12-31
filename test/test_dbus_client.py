"""The D-Bus client: addresses, SASL EXTERNAL, Hello, bounded calls, no re-sends.

Most tests run against :class:`FakeBusPeer` over ``socket.socketpair()``, which every
CI OS has. The client reads a frozen :class:`ManualClock`; a test that needs a call
to time out moves that clock past the bound from the peer thread and then wakes the
client with a signal, or leaves the call unanswered under a short real-time bound
once every other reply is already buffered, so the outcome never rides on the
runner's speed. Only the tests that connect by address to a real listener need
``AF_UNIX`` path sockets.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import math
import os
import socket
import sys
import tempfile
import threading
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from computer_use_dbus_fake import (
    NO_REPLY,
    ErrorReply,
    FakeBusPeer,
    Reply,
    bus_pair,
    exception_chain,
)
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import dbus_client, dbus_wire, platform_compat
from kiro_crew.dbus_client import (
    BUS_NAME,
    PROPERTIES_INTERFACE,
    Call,
    DBusAddressError,
    DBusAuthError,
    DBusConnectError,
    DBusConnection,
    DBusConnectionLost,
    DBusError,
    DBusRemoteError,
    DBusTimeout,
)
from kiro_crew.dbus_wire import Message, Variant
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

needs_unix_paths = pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX") or sys.platform == "win32",
    reason="connecting by address needs AF_UNIX path sockets",
)
needs_abstract = pytest.mark.skipif(
    sys.platform != "linux", reason="abstract unix socket names exist only on Linux"
)

APP = ":1.9"
CALC = "org.example.Calc"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(monotonic_start=0.0)


@pytest.fixture
def no_deadline() -> float:
    """A dispatch deadline that never binds, so the connection's call bound decides."""
    return math.inf


@pytest.fixture
def unanswered_bound() -> float:
    """A real-time bound for a call the peer never answers: its length decides nothing."""
    return 0.05


def _wake_after_expiry(clock: ManualClock, peer: FakeBusPeer) -> None:
    """Move the client's clock past every bound, then wake its blocked read."""
    clock.advance(FALLBACK_TIMEOUT_SECS * 4)
    peer.signal()


# ---------------------------------------------------------------------------
# Addresses
# ---------------------------------------------------------------------------


def test_parse_address_keeps_unix_path_and_abstract_entries_in_order() -> None:
    address = (
        "tcp:host=localhost,port=1;unix:abstract=/tmp/dbus-x,guid=ab;"
        "unix:path=/run/user/1000/bus;autolaunch:;launchd:env=X;"
        "nonce-tcp:host=a;unixexec:path=/bin/sh;unix:dir=/tmp;unix:tmpdir=/tmp;"
        "unix:runtime=yes"
    )
    assert dbus_client.parse_address(address) == [
        ("abstract", "/tmp/dbus-x"),
        ("path", "/run/user/1000/bus"),
    ]


def test_parse_address_unescapes_percent_sequences() -> None:
    assert dbus_client.parse_address("unix:path=/run/a%20b%2cc%3bd%25/bus") == [
        ("path", "/run/a b,c;d%/bus")
    ]


@pytest.mark.parametrize(
    "address",
    [
        "",
        ";;",
        "unix:",
        "unix:path=",
        "unix:path=relative/bus",
        "unix:path=/a%2",
        "unix:path=/a%zz",
        "unix:path=/a,path=/b",
        "unix:path=/a,abstract=b",
        "unix:path",
        "unix:guid=ab",
        "tcp:host=127.0.0.1,port=5",
        "autolaunch:",
        "unix:dir=/tmp",
    ],
)
def test_parse_address_without_a_usable_entry_raises(address: str) -> None:
    with pytest.raises(DBusAddressError):
        dbus_client.parse_address(address)


def test_session_bus_addresses_go_from_most_to_least_specific() -> None:
    env = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/x/bus", "XDG_RUNTIME_DIR": "/run/user/7/"}
    assert dbus_client.session_bus_addresses(env, uid=7) == [
        "unix:path=/x/bus",
        "unix:path=/run/user/7/bus",
    ]
    assert dbus_client.session_bus_addresses({}, uid=None) == []
    assert dbus_client.session_bus_addresses({"DBUS_SESSION_BUS_ADDRESS": ""}, uid=3) == [
        "unix:path=/run/user/3/bus"
    ]
    assert dbus_client.session_bus_addresses({"XDG_RUNTIME_DIR": "relative"}, uid=None) == []


def test_a_runtime_dir_with_address_syntax_is_escaped() -> None:
    (candidate,) = dbus_client.session_bus_addresses({"XDG_RUNTIME_DIR": "/r;x,y z"}, uid=None)
    assert dbus_client.parse_address(candidate) == [("path", "/r;x,y z/bus")]


# ---------------------------------------------------------------------------
# SASL EXTERNAL and Hello
# ---------------------------------------------------------------------------


def test_handshake_sends_sasl_external_then_hello_first(clock: ManualClock) -> None:
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        assert peer.auth_line == b"AUTH EXTERNAL 31303030"
        assert peer.begun
        hello = peer.received[0]
        assert (hello.serial, hello.member, hello.destination, hello.path) == (
            1,
            "Hello",
            BUS_NAME,
            dbus_client.BUS_PATH,
        )
        assert hello.flags & dbus_wire.FLAG_NO_AUTO_START
        assert conn.unique_name == ":1.42"
        assert not conn.closed


@pytest.mark.parametrize(
    ("reply", "shown"),
    [
        (b"REJECTED EXTERNAL\r\n", "REJECTED"),
        (b"DATA\r\n", "DATA"),
        (b"ERROR bad\r\n", "ERROR"),
        (b"OK\r\n", "OK"),
        (b"\x00\xffgarbage\r\n", "an unexpected line"),
        (b"X" * dbus_client.MAX_AUTH_LINE_BYTES, "too long"),
    ],
)
def test_a_refused_or_malformed_sasl_answer_is_an_auth_error(
    clock: ManualClock, reply: bytes, shown: str
) -> None:
    peer, client = FakeBusPeer.pair(auth_reply=reply)
    with peer:
        with pytest.raises(DBusAuthError) as caught:
            DBusConnection.handshake(
                client,
                uid=1000,
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                call_timeout=FALLBACK_TIMEOUT_SECS,
            )
    assert shown in str(caught.value)
    assert client.fileno() == -1
    assert peer.received == []


def test_eof_during_sasl_is_a_lost_connection(clock: ManualClock) -> None:
    peer, client = FakeBusPeer.pair(auth_reply=b"")
    with peer:
        with pytest.raises(DBusConnectionLost):
            DBusConnection.handshake(
                client,
                uid=1000,
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                call_timeout=FALLBACK_TIMEOUT_SECS,
            )
    assert client.fileno() == -1


def test_without_a_uid_nothing_is_sent(clock: ManualClock) -> None:
    peer, client = FakeBusPeer.pair()
    with peer:
        with pytest.raises(DBusAuthError):
            DBusConnection.handshake(
                client,
                uid=None,
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                call_timeout=FALLBACK_TIMEOUT_SECS,
            )
    assert peer.auth_line is None
    assert client.fileno() == -1


def test_a_hello_without_a_unique_name_ends_the_connection(clock: ManualClock) -> None:
    peer, client = FakeBusPeer.pair()
    peer.answer(dbus_client.BUS_INTERFACE, "Hello", "s", "not-unique")
    with peer:
        with pytest.raises(DBusConnectionLost):
            DBusConnection.handshake(
                client,
                uid=1000,
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                call_timeout=FALLBACK_TIMEOUT_SECS,
            )
    assert client.fileno() == -1


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------


def test_a_call_carries_no_auto_start_and_returns_the_reply_body(
    clock: ManualClock, no_deadline: float
) -> None:
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Add", lambda msg, _peer: Reply("i", (msg.body[0] + msg.body[1],)))
        assert conn.call(APP, "/calc", CALC, "Add", "ii", (2, 3), deadline=no_deadline) == (5,)
        assert conn.call(APP, "/calc", CALC, "Add", "ii", (4, 5), deadline=no_deadline) == (9,)
        first, second = peer.calls("Add")
        assert (first.serial, second.serial) == (2, 3)
        assert first.flags == dbus_wire.FLAG_NO_AUTO_START
        assert (first.destination, first.path, first.signature, first.body) == (
            APP,
            "/calc",
            "ii",
            (2, 3),
        )


def test_an_error_reply_is_typed_and_keeps_app_text_out_of_the_message(
    clock: ManualClock, no_deadline: float
) -> None:
    secret = "hunter2 typed into a field " * 20
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Div", lambda _msg, _peer: ErrorReply("org.example.Error.Zero", secret))
        with pytest.raises(DBusRemoteError) as caught:
            conn.call(APP, "/calc", CALC, "Div", deadline=no_deadline)
        assert not conn.closed
    error = caught.value
    assert error.name == "org.example.Error.Zero"
    assert error.text == secret[: dbus_client.REMOTE_ERROR_TEXT_MAX]
    assert "hunter2" not in str(error)
    assert all("hunter2" not in str(arg) for arg in error.args)


def test_unrelated_messages_are_skipped_while_waiting(
    clock: ManualClock, no_deadline: float
) -> None:
    def noisy(msg: Message, peer: FakeBusPeer) -> Any:
        peer.signal()
        peer.send(
            Message(
                type=dbus_wire.METHOD_CALL,
                serial=peer.next_serial(),
                path="/",
                interface="org.freedesktop.DBus.Peer",
                member="Ping",
                destination=peer.unique_name,
                sender=":1.7",
            )
        )
        peer.send(
            Message(
                type=dbus_wire.METHOD_RETURN,
                serial=peer.next_serial(),
                reply_serial=999,
                sender=APP,
                signature="i",
                body=(-1,),
            )
        )
        peer.reply_to(msg, "i", (-2,), sender=":1.66")
        return Reply("i", (42,))

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Answer", noisy)
        assert conn.call(APP, "/calc", CALC, "Answer", deadline=no_deadline) == (42,)


#: A valid signature at the limit: 32 open parentheses around an ``a{sv}``, whose
#: dict entry is not a struct.
DEEP_SIGNATURE = "(" * 32 + "a{sv}" + ")" * 32


def test_an_unsolicited_signal_of_a_deep_valid_signature_is_skipped(
    clock: ManualClock, no_deadline: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    value: Any = {"k": Variant("y", 1)}
    for _ in range(32):
        value = (value,)
    noise = dbus_wire.encode_message(
        Message(
            type=dbus_wire.SIGNAL,
            serial=900,
            path="/org/example/Noise",
            interface="org.example.Noise",
            member="Tick",
            sender=APP,
            signature=DEEP_SIGNATURE,
            body=(value,),
        )
    )
    decoded: list[str] = []
    real = dbus_wire.decode_header

    def spy(data: bytes, **kw: Any) -> Message:
        head = real(data, **kw)
        decoded.append(head.signature)
        return head

    monkeypatch.setattr(dbus_wire, "decode_header", spy)

    def signal_then_answer(_msg: Message, peer: FakeBusPeer) -> Any:
        peer.send_raw(noise)
        return Reply("i", (42,))

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Answer", signal_then_answer)
        assert conn.call(APP, "/calc", CALC, "Answer", deadline=no_deadline) == (42,)
        assert not conn.closed
    # Its header decoded, so it was skipped as a signal, not dropped as undecodable.
    assert DEEP_SIGNATURE in decoded


def test_a_bus_error_for_a_vanished_app_is_accepted(clock: ManualClock, no_deadline: float) -> None:
    def gone(msg: Message, peer: FakeBusPeer) -> Any:
        peer.error_to(msg, "org.freedesktop.DBus.Error.ServiceUnknown", "gone", sender=BUS_NAME)
        return NO_REPLY

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Add", gone)
        with pytest.raises(DBusRemoteError) as caught:
            conn.call(APP, "/calc", CALC, "Add", deadline=no_deadline)
    assert caught.value.name == "org.freedesktop.DBus.Error.ServiceUnknown"


def test_a_well_known_destination_takes_its_owners_reply(
    clock: ManualClock, no_deadline: float
) -> None:
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.answer("org.a11y.atspi.Accessible", "GetChildren", "a(so)", [(":1.3", "/r")])
        reply = conn.call(
            "org.a11y.atspi.Registry",
            "/org/a11y/atspi/accessible/root",
            "org.a11y.atspi.Accessible",
            "GetChildren",
            deadline=no_deadline,
        )
    assert reply == ([(":1.3", "/r")],)


def test_a_timed_out_call_is_never_resent_and_its_late_reply_is_dropped(
    clock: ManualClock, no_deadline: float
) -> None:
    stalled: list[Message] = []

    def stall(msg: Message, peer: FakeBusPeer) -> Any:
        stalled.append(msg)
        _wake_after_expiry(clock, peer)
        return NO_REPLY

    def late_then_answer(msg: Message, peer: FakeBusPeer) -> Any:
        peer.reply_to(stalled[0], "i", (-1,))
        return Reply("i", (7,))

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Slow", stall)
        peer.handle(CALC, "Fast", late_then_answer)
        with pytest.raises(DBusTimeout):
            conn.call(APP, "/calc", CALC, "Slow", deadline=no_deadline)
        assert not conn.closed
        assert conn.call(APP, "/calc", CALC, "Fast", deadline=no_deadline) == (7,)
        assert len(peer.calls("Slow")) == 1


def test_a_socket_timeout_is_a_typed_timeout(
    clock: ManualClock, unanswered_bound: float, no_deadline: float
) -> None:
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Never", lambda _msg, _peer: NO_REPLY)
        with pytest.raises(DBusTimeout):
            conn.call(APP, "/calc", CALC, "Never", deadline=unanswered_bound)
        assert not conn.closed
        wait_until(lambda: peer.calls("Never"))
        peer.answer(CALC, "Add", "i", 3)
        assert conn.call(APP, "/calc", CALC, "Add", deadline=no_deadline) == (3,)
        assert len(peer.calls("Never")) == 1


def test_a_bound_already_past_sends_nothing(clock: ManualClock, no_deadline: float) -> None:
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.answer(CALC, "Add", "i", 3)
        with pytest.raises(DBusTimeout):
            conn.call(APP, "/calc", CALC, "Add", "ii", (1, 2), deadline=0)
        (late,) = conn.call_many([Call(APP, "/calc", CALC, "Add")], deadline=0)
        assert isinstance(late, DBusTimeout)
        # The stream is ordered, so the answered call proves nothing went before it.
        assert conn.call(APP, "/calc", CALC, "Add", deadline=no_deadline) == (3,)
        assert len(peer.calls("Add")) == 1


def test_eof_mid_call_closes_the_connection_for_good(
    clock: ManualClock, no_deadline: float
) -> None:
    def hang_up(_msg: Message, peer: FakeBusPeer) -> Any:
        peer.hang_up()
        return NO_REPLY

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Add", hang_up)
        with pytest.raises(DBusConnectionLost):
            conn.call(APP, "/calc", CALC, "Add", deadline=no_deadline)
        assert conn.closed
        with pytest.raises(DBusConnectionLost):
            conn.call(APP, "/calc", CALC, "Add", deadline=no_deadline)
        assert len(peer.calls("Add")) == 1


def _broken_reply(call: Message) -> bytes:
    raw = dbus_wire.encode_message(
        Message(
            type=dbus_wire.METHOD_RETURN,
            serial=50,
            reply_serial=call.serial,
            sender=APP,
            signature="s",
            body=("ab",),
        )
    )
    return raw.replace(b"\x02\0\0\0ab\0", b"\x02\0\0\0\xff\xfe\0")


#: Text an application shows or a person types; no error the caller gets may carry any.
_TYPED_SECRET = "hunter2-typed-password"


def _reply_that_is_not_utf8(call: Message) -> bytes:
    raw = _TYPED_SECRET.encode() + b"\xff"
    placeholder = b"x" * len(raw)
    message = dbus_wire.encode_message(
        Message(
            type=dbus_wire.METHOD_RETURN,
            serial=50,
            reply_serial=call.serial,
            sender=APP,
            signature="s",
            body=(placeholder.decode(),),
        )
    )
    assert message.count(placeholder) == 1
    return message.replace(placeholder, raw)


def _assert_carries_no_secret(error: BaseException) -> None:
    chain = exception_chain(error)
    assert not [link for link in chain if isinstance(link, UnicodeError)], chain
    for link in chain:
        assert "hunter2" not in str(link)
        assert all("hunter2" not in repr(arg) for arg in link.args)


def test_a_reply_string_that_is_not_utf8_reaches_the_caller_without_its_bytes(
    clock: ManualClock, no_deadline: float
) -> None:
    def send_it(msg: Message, peer: FakeBusPeer) -> Any:
        peer.send_raw(_reply_that_is_not_utf8(msg))
        return NO_REPLY

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Read", send_it)
        with pytest.raises(DBusConnectionLost) as caught:
            conn.call(APP, "/calc", CALC, "Read", deadline=no_deadline)
        assert conn.closed
    _assert_carries_no_secret(caught.value)


def test_an_argument_that_is_not_utf8_encodable_is_refused_unsent_without_its_text(
    clock: ManualClock, no_deadline: float
) -> None:
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        with pytest.raises(dbus_wire.DBusWireError) as caught:
            conn.call(
                APP, "/calc", CALC, "Type", "s", (_TYPED_SECRET + "\ud800",), deadline=no_deadline
            )
        assert not conn.closed
        assert peer.calls("Type") == []
    _assert_carries_no_secret(caught.value)


@pytest.mark.parametrize(
    "garbage",
    [
        pytest.param(lambda _call: b"X" * dbus_wire.HEADER_FIXED_SIZE, id="bad-fixed-header"),
        pytest.param(_broken_reply, id="bad-body"),
    ],
)
def test_a_broken_fixed_header_or_reply_body_closes_the_connection(
    clock: ManualClock, no_deadline: float, garbage: Any
) -> None:
    def send_garbage(msg: Message, peer: FakeBusPeer) -> Any:
        peer.send_raw(garbage(msg))
        return NO_REPLY

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Add", send_garbage)
        with pytest.raises(DBusConnectionLost):
            conn.call(APP, "/calc", CALC, "Add", deadline=no_deadline)
        assert conn.closed


def _signal_with_fields(fields: list[tuple[int, Variant]], body: bytes) -> bytes:
    """A SIGNAL whose fixed header is sound and whose header fields are *fields*,
    written without ``encode_message``, which refuses to write a broken one."""
    header = dbus_wire.marshal_body(
        "yyyyuua(yv)",
        (
            dbus_wire.LITTLE_ENDIAN,
            dbus_wire.SIGNAL,
            0,
            dbus_wire.PROTOCOL_VERSION,
            len(body),
            901,
            fields,
        ),
    )
    return header + bytes(-len(header) % 8) + body


_NOISE_FIELDS = [
    (dbus_wire.FIELD_PATH, Variant("o", "/org/example/Noise")),
    (dbus_wire.FIELD_INTERFACE, Variant("s", "org.example.Noise")),
    (dbus_wire.FIELD_MEMBER, Variant("s", "Tick")),
]


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param(
            [*_NOISE_FIELDS, (dbus_wire.FIELD_SIGNATURE, Variant("s", "u"))],
            id="field-of-the-wrong-type",
        ),
        pytest.param(
            [*_NOISE_FIELDS[:2], (dbus_wire.FIELD_SIGNATURE, Variant("g", "u"))],
            id="required-field-missing",
        ),
        pytest.param(_NOISE_FIELDS, id="body-without-a-signature"),
    ],
)
def test_a_message_whose_header_fields_do_not_decode_is_dropped_whole(
    clock: ManualClock, no_deadline: float, fields: list[tuple[int, Variant]]
) -> None:
    # A body follows the header: dropping the header alone would start the next
    # read inside it.
    garbage = _signal_with_fields(fields, dbus_wire.marshal_body("u", (7,)))
    end = dbus_wire.header_length(garbage[: dbus_wire.HEADER_FIXED_SIZE])
    with pytest.raises(dbus_wire.DBusWireError):
        dbus_wire.decode_header(garbage[:end])

    def garbage_then_answer(_msg: Message, peer: FakeBusPeer) -> Any:
        peer.send_raw(garbage)
        return Reply("i", (42,))

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Answer", garbage_then_answer)
        assert conn.call(APP, "/calc", CALC, "Answer", deadline=no_deadline) == (42,)
        assert not conn.closed


def test_a_reply_split_into_single_bytes_or_large_chunks_decodes(
    clock: ManualClock, no_deadline: float
) -> None:
    def trickle(msg: Message, peer: FakeBusPeer) -> Any:
        peer.reply_to(msg, "s", ("x" * 100,), chunk=1)
        return NO_REPLY

    big = bytes(range(256)) * 800
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Trickle", trickle)
        peer.answer(CALC, "Big", "ay", big)
        assert conn.call(APP, "/calc", CALC, "Trickle", deadline=no_deadline) == ("x" * 100,)
        assert conn.call(APP, "/calc", CALC, "Big", deadline=no_deadline) == (big,)


# ---------------------------------------------------------------------------
# Pipelined calls
# ---------------------------------------------------------------------------


class _GatedSocket:
    """The client's socket, with every read held until ``gate`` is set.

    A peer that queues all its replies before it opens the gate makes the client
    find them already buffered, so only the call it never answers waits out the bound.
    """

    def __init__(self, sock: socket.socket, gate: threading.Event) -> None:
        self._sock = sock
        self._gate = gate

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)

    def recv(self, size: int) -> bytes:
        assert self._gate.wait(FALLBACK_TIMEOUT_SECS), "the fake bus never opened the gate"
        return self._sock.recv(size)


def test_call_many_keeps_input_order_and_returns_errors_in_place(
    clock: ManualClock, unanswered_bound: float
) -> None:
    held: list[Message] = []
    gate = threading.Event()
    gate.set()

    def hold(msg: Message, _peer: FakeBusPeer) -> Any:
        held.append(msg)
        return NO_REPLY

    def answer_held_then_open_the_gate(_msg: Message, peer: FakeBusPeer) -> Any:
        peer.reply_to(held[0], "s", ("first",))
        gate.set()
        return NO_REPLY

    with bus_pair(clock=clock.monotonic, wrap=lambda sock: _GatedSocket(sock, gate)) as (
        peer,
        conn,
    ):
        peer.handle(CALC, "A", hold)
        peer.handle(CALC, "B", lambda _msg, _peer: ErrorReply("org.example.Error.B", "b"))
        peer.handle(CALC, "C", answer_held_then_open_the_gate)
        gate.clear()
        results = conn.call_many(
            [Call(APP, "/c", CALC, "A"), Call(APP, "/c", CALC, "B"), Call(APP, "/c", CALC, "C")],
            deadline=unanswered_bound,
        )
        assert not conn.closed
        assert [msg.member for msg in peer.calls()][1:] == ["A", "B", "C"]
    first, second, third = results
    assert first == ("first",)
    assert isinstance(second, DBusRemoteError) and second.name == "org.example.Error.B"
    assert isinstance(third, DBusTimeout)


def test_call_many_takes_a_unique_names_reply_only_from_that_name(
    clock: ManualClock, no_deadline: float
) -> None:
    def impostor_first(msg: Message, peer: FakeBusPeer) -> Any:
        # The right reply serial from the wrong sender, then the real reply.
        peer.reply_to(msg, "s", ("impostor",), sender=":1.66")
        return Reply("s", ("real",))

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "Who", impostor_first)
        results = conn.call_many([Call(APP, "/c", CALC, "Who")], deadline=no_deadline)
        assert not conn.closed
    assert results == [("real",)]


def test_call_many_raises_only_when_the_connection_is_lost(
    clock: ManualClock, no_deadline: float
) -> None:
    def hang_up(_msg: Message, peer: FakeBusPeer) -> Any:
        peer.hang_up()
        return NO_REPLY

    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.handle(CALC, "A", hang_up)
        with pytest.raises(DBusConnectionLost):
            conn.call_many(
                [Call(APP, "/c", CALC, "A"), Call(APP, "/c", CALC, "A")], deadline=no_deadline
            )
        assert conn.closed


def test_call_many_encodes_every_call_before_sending_any(
    clock: ManualClock, no_deadline: float
) -> None:
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.answer(CALC, "A", "i", 1)
        with pytest.raises(dbus_wire.DBusWireError):
            conn.call_many(
                [Call(APP, "/c", CALC, "A"), Call(APP, "/c", CALC, "A", "u", (-1,))],
                deadline=no_deadline,
            )
        assert conn.call_many([], deadline=no_deadline) == []
        assert conn.call(APP, "/c", CALC, "A", deadline=no_deadline) == (1,)
        assert len(peer.calls("A")) == 1


# ---------------------------------------------------------------------------
# Refused calls and properties
# ---------------------------------------------------------------------------


_GET_ALL = ("GetAll", "s", ("org.a11y.atspi.Accessible",))
_SET_A11Y_STATUS = ("Set", "ssv", ("org.a11y.Status", "IsEnabled", Variant("b", True)))


@pytest.mark.parametrize(
    ("interface", "member", "signature", "args"),
    [
        pytest.param(PROPERTIES_INTERFACE, *_GET_ALL, id="GetAll"),
        pytest.param(PROPERTIES_INTERFACE, *_SET_A11Y_STATUS, id="Set-a11y-Status"),
        # A call need not name its interface on the wire; this client refuses one
        # that does not, or the two bans above could be sent without it.
        pytest.param("", *_GET_ALL, id="GetAll-without-an-interface"),
        pytest.param("", *_SET_A11Y_STATUS, id="Set-a11y-Status-without-an-interface"),
    ],
)
def test_banned_calls_are_refused_before_anything_is_sent(
    clock: ManualClock,
    no_deadline: float,
    interface: str,
    member: str,
    signature: str,
    args: tuple[Any, ...],
) -> None:
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        with pytest.raises(ValueError):
            conn.call(APP, "/r", interface, member, signature, args, deadline=no_deadline)
        with pytest.raises(ValueError):
            conn.call_many(
                [
                    Call(APP, "/r", CALC, "A"),
                    Call(APP, "/r", interface, member, signature, args),
                ],
                deadline=no_deadline,
            )
        peer.answer(CALC, "A", "i", 1)
        assert conn.call(APP, "/r", CALC, "A", deadline=no_deadline) == (1,)
        assert [msg.member for msg in peer.calls()] == ["Hello", "A"]


def test_get_property_reads_one_property_and_unwraps_its_variant(
    clock: ManualClock, no_deadline: float
) -> None:
    with bus_pair(clock=clock.monotonic) as (peer, conn):
        peer.answer(PROPERTIES_INTERFACE, "Get", "v", Variant("s", "gtk"))
        value = conn.get_property(
            APP, "/r", "org.a11y.atspi.Application", "ToolkitName", deadline=no_deadline
        )
        assert value == "gtk"
        (get,) = peer.calls("Get")
        assert (get.signature, get.body) == ("ss", ("org.a11y.atspi.Application", "ToolkitName"))
        peer.answer(PROPERTIES_INTERFACE, "Get", "s", "not a variant")
        with pytest.raises(DBusError) as caught:
            conn.get_property(
                APP, "/r", "org.a11y.atspi.Application", "Version", deadline=no_deadline
            )
    assert caught.value.name == "local.UnexpectedReply"


def test_close_is_idempotent(clock: ManualClock) -> None:
    with bus_pair(clock=clock.monotonic) as (_peer, conn):
        conn.close()
        conn.close()
        assert conn.closed


# ---------------------------------------------------------------------------
# Sends that stall
# ---------------------------------------------------------------------------


class _StallingSocket:
    """Takes ``accept`` bytes of the first send, then times out every send."""

    def __init__(self, accept: int) -> None:
        self.accept = accept
        self.taken = b""
        self.closed = False

    def settimeout(self, _seconds: float) -> None:
        pass

    def send(self, data: memoryview) -> int:
        if self.accept and not self.taken:
            self.taken = bytes(data[: self.accept])
            return self.accept
        raise TimeoutError

    def recv(self, _size: int) -> bytes:
        raise AssertionError("nothing was sent, so nothing is read")

    def close(self) -> None:
        self.closed = True


def _raw_connection(sock: Any, clock: ManualClock) -> DBusConnection:
    return DBusConnection(sock, clock=clock.monotonic, call_timeout=FALLBACK_TIMEOUT_SECS)


def test_a_send_that_takes_nothing_times_out_and_keeps_the_connection(
    clock: ManualClock, no_deadline: float
) -> None:
    sock = _StallingSocket(accept=0)
    conn = _raw_connection(sock, clock)
    with pytest.raises(DBusTimeout):
        conn.call(APP, "/c", CALC, "A", deadline=no_deadline)
    assert not conn.closed and not sock.closed


def test_a_send_that_stops_part_way_ends_the_connection(
    clock: ManualClock, no_deadline: float
) -> None:
    sock = _StallingSocket(accept=5)
    conn = _raw_connection(sock, clock)
    with pytest.raises(DBusConnectionLost):
        conn.call(APP, "/c", CALC, "A", deadline=no_deadline)
    assert conn.closed and sock.closed
    assert len(sock.taken) == 5


# ---------------------------------------------------------------------------
# Connecting by address
# ---------------------------------------------------------------------------


class _OneShotBus:
    """A listening unix socket that serves one :class:`FakeBusPeer` connection."""

    def __init__(self, address: str, **peer: Any) -> None:
        self.address = address
        self.peer_args = peer
        self.peer: FakeBusPeer | None = None
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(address)
        # Room for close()'s waker beside a client connection the accept thread has
        # not taken yet: macOS refuses a second pending connection at a backlog of 1.
        self.listener.listen(2)
        self.listener.settimeout(FALLBACK_TIMEOUT_SECS)
        self._thread = threading.Thread(target=self._accept, name="fake-dbus-listener", daemon=True)
        self._thread.start()

    def _accept(self) -> None:
        try:
            sock, _ = self.listener.accept()
        except OSError:
            return
        # Published before the peer thread starts, so a client that got any reply
        # from the peer already sees it here.
        peer = FakeBusPeer(sock, **self.peer_args)
        self.peer = peer
        peer.start()

    def close(self) -> None:
        if self._thread.is_alive():
            # Wake an accept that never got a client, on every OS.
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as waker:
                waker.settimeout(FALLBACK_TIMEOUT_SECS)
                waker.connect(self.address)
            self._thread.join(FALLBACK_TIMEOUT_SECS)
            assert not self._thread.is_alive()
        self.listener.close()
        if self.peer is not None:
            self.peer.stop()
            assert not self.peer.errors, self.peer.errors


@pytest.fixture
def sock_dir() -> Iterator[Path]:
    """A directory short enough for an ``AF_UNIX`` path on macOS's 104-byte ``sun_path``."""
    with tempfile.TemporaryDirectory(prefix=SHORT_TMP_PREFIX + "dbus-", dir=short_tmp_base()) as d:
        yield Path(d)


@pytest.fixture
def one_shot_bus() -> Iterator[list[_OneShotBus]]:
    buses: list[_OneShotBus] = []
    yield buses
    for bus in buses:
        bus.close()


def _uid() -> int | None:
    return platform_compat.effective_uid()


@needs_unix_paths
def test_connect_uses_the_first_candidate_that_listens(
    clock: ManualClock, sock_dir: Path, one_shot_bus: list[_OneShotBus]
) -> None:
    bus = _OneShotBus(str(sock_dir / "bus"))
    one_shot_bus.append(bus)
    address = f"unix:path={sock_dir}/missing;tcp:host=127.0.0.1,port=1;unix:path={sock_dir}/bus"
    with dbus_client.connect(
        address,
        uid=_uid(),
        deadline=FALLBACK_TIMEOUT_SECS,
        clock=clock.monotonic,
        call_timeout=FALLBACK_TIMEOUT_SECS,
    ) as conn:
        # The uid behind the socket, where this platform tells it.
        assert conn.owner == platform_compat.unix_socket_peer_uid(conn._sock)
        assert conn.unique_name == ":1.42"
    assert bus.peer is not None and bus.peer.auth_line is not None


@needs_unix_paths
def test_connect_with_nothing_listening_is_a_connect_error(
    clock: ManualClock, sock_dir: Path
) -> None:
    with pytest.raises(DBusConnectError):
        dbus_client.connect(
            f"unix:path={sock_dir}/missing",
            uid=_uid(),
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            call_timeout=FALLBACK_TIMEOUT_SECS,
        )


@needs_unix_paths
def test_connect_with_the_bound_past_tries_nothing(clock: ManualClock, sock_dir: Path) -> None:
    with pytest.raises(DBusTimeout):
        dbus_client.connect(
            f"unix:path={sock_dir}/missing", uid=_uid(), deadline=0, clock=clock.monotonic
        )


#: More pending connections than any OS queues behind a backlog of 1.
_ACCEPT_QUEUE_FILL_LIMIT = 64


@needs_unix_paths
def test_a_bus_whose_accept_queue_is_full_is_busy_where_the_kernel_says_so(
    clock: ManualClock, sock_dir: Path
) -> None:
    path = str(sock_dir / "bus")
    with contextlib.ExitStack() as stack:
        listener = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        listener.bind(path)
        listener.listen(1)
        refusal: OSError | None = None
        for _ in range(_ACCEPT_QUEUE_FILL_LIMIT):
            pending = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            pending.setblocking(False)
            try:
                pending.connect(path)
            except OSError as exc:
                refusal = exc
                break
        assert refusal is not None, "the listener's accept queue never filled"
        if sys.platform == "linux":
            assert isinstance(refusal, BlockingIOError), refusal
        elif sys.platform == "darwin":
            assert isinstance(refusal, ConnectionRefusedError), refusal
        busy = isinstance(refusal, (BlockingIOError, TimeoutError))
        with pytest.raises(DBusError) as caught:
            dbus_client.connect(
                f"unix:path={path}",
                uid=_uid(),
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                call_timeout=FALLBACK_TIMEOUT_SECS,
            )
    assert type(caught.value) is (DBusTimeout if busy else DBusConnectError)


@needs_unix_paths
def test_a_socket_owned_by_another_user_is_refused_before_auth(
    clock: ManualClock,
    sock_dir: Path,
    one_shot_bus: list[_OneShotBus],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = _OneShotBus(str(sock_dir / "bus"))
    one_shot_bus.append(bus)
    uid = 4242
    monkeypatch.setattr(platform_compat, "unix_socket_peer_uid", lambda _sock: uid + 1)
    with pytest.raises(dbus_client.DBusForeignBus):
        dbus_client.connect(
            f"unix:path={sock_dir}/bus",
            uid=uid,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            call_timeout=FALLBACK_TIMEOUT_SECS,
        )
    bus.close()
    assert bus.peer is not None and bus.peer.auth_line is None
    one_shot_bus.clear()


@needs_unix_paths
@pytest.mark.parametrize(
    ("owner", "reply", "foreign"),
    [
        (0, b"REJECTED EXTERNAL\r\n", True),
        (0, b"ERROR\r\n", False),
        (4242, b"REJECTED EXTERNAL\r\n", False),
        (None, b"REJECTED EXTERNAL\r\n", False),
    ],
    ids=["root's-rejects-us", "root's-answers-badly", "our-own-rejects-us", "owner-unknown"],
)
def test_only_a_bus_of_roots_that_rejects_us_is_not_ours(
    clock: ManualClock,
    sock_dir: Path,
    one_shot_bus: list[_OneShotBus],
    monkeypatch: pytest.MonkeyPatch,
    owner: int | None,
    reply: bytes,
    foreign: bool,
) -> None:
    bus = _OneShotBus(str(sock_dir / "bus"), auth_reply=reply)
    one_shot_bus.append(bus)
    monkeypatch.setattr(platform_compat, "unix_socket_peer_uid", lambda _sock: owner)
    with pytest.raises(DBusAuthError) as caught:
        dbus_client.connect(
            f"unix:path={sock_dir}/bus",
            uid=4242,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            call_timeout=FALLBACK_TIMEOUT_SECS,
        )
    assert isinstance(caught.value, dbus_client.DBusForeignBus) is foreign
    assert getattr(caught.value, "owner", None) == (owner if foreign else None)
    bus.close()
    one_shot_bus.clear()


class _RecordingListener:
    """A listening unix socket that takes one connection and keeps every byte it gets."""

    def __init__(self, address: str) -> None:
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(address)
        self.listener.listen(2)
        self.listener.settimeout(FALLBACK_TIMEOUT_SECS)
        #: What the connection sent before it closed; ``None`` until it has closed.
        self.received: bytes | None = None
        self._thread = threading.Thread(target=self._serve, name="fake-refused-bus", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        try:
            sock, _ = self.listener.accept()
        except OSError:
            return
        with sock:
            sock.settimeout(FALLBACK_TIMEOUT_SECS)
            data = b""
            try:
                while chunk := sock.recv(4096):
                    data += chunk
            except OSError:
                return
            self.received = data

    def close(self) -> None:
        self._thread.join(FALLBACK_TIMEOUT_SECS)
        assert not self._thread.is_alive()
        self.listener.close()


def _refuse_at(path: Path, reason: str) -> Callable[[socket.socket], str]:
    """A listener check that refuses the socket connected to *path* with *reason*."""

    def refusal(sock: socket.socket) -> str:
        name = sock.getpeername()
        return reason if os.fsdecode(name) == str(path) else ""

    return refusal


@needs_unix_paths
def test_a_refused_listener_is_sent_nothing_and_the_next_candidate_is_used(
    clock: ManualClock, sock_dir: Path, one_shot_bus: list[_OneShotBus]
) -> None:
    refused = _RecordingListener(str(sock_dir / "refused"))
    bus = _OneShotBus(str(sock_dir / "bus"))
    one_shot_bus.append(bus)
    try:
        with dbus_client.connect(
            f"unix:path={sock_dir}/refused;unix:path={sock_dir}/bus",
            uid=_uid(),
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            call_timeout=FALLBACK_TIMEOUT_SECS,
            refusal=_refuse_at(sock_dir / "refused", "it was started inside the agent's sandbox"),
        ) as conn:
            assert conn.unique_name == ":1.42"
    finally:
        refused.close()
    # Not the credentials byte, not the SASL line, not Hello.
    assert refused.received == b""
    assert bus.peer is not None and bus.peer.auth_line is not None


@needs_unix_paths
def test_a_bus_whose_only_listener_is_refused_says_why_and_is_sent_nothing(
    clock: ManualClock, sock_dir: Path
) -> None:
    why = "where it was started could not be read"
    refused = _RecordingListener(str(sock_dir / "refused"))
    try:
        with pytest.raises(dbus_client.DBusPeerRefused) as caught:
            dbus_client.connect(
                f"unix:path={sock_dir}/refused",
                uid=_uid(),
                deadline=FALLBACK_TIMEOUT_SECS,
                clock=clock.monotonic,
                call_timeout=FALLBACK_TIMEOUT_SECS,
                refusal=_refuse_at(sock_dir / "refused", why),
            )
    finally:
        refused.close()
    assert caught.value.reason == why
    assert isinstance(caught.value, DBusConnectError)
    assert refused.received == b""


#: The uid the fake host gives this process, on every OS: Windows has none.
OWN_UID = 1000
FAKE_BUS_PATH = "/fake-dbus/bus"


class _RefusedSocket:
    """A unix socket stand-in whose connect fails at once, the way the kernel answers."""

    def __init__(self, error: OSError) -> None:
        self._error = error
        self.closed = False

    def settimeout(self, _timeout: float | None) -> None:
        pass

    def connect(self, _address: str) -> None:
        raise self._error

    def close(self) -> None:
        self.closed = True


def _os_error(kind: type[OSError], code: int) -> Callable[[], OSError]:
    """A fresh *kind* for *code* on every call, as ``socket.connect`` raises it."""
    return functools.partial(kind, code, os.strerror(code))


#: What a connect answers for a listener whose accept queue is full, on Linux.
_ACCEPT_QUEUE_FULL = _os_error(BlockingIOError, errno.EAGAIN)
_REFUSED = _os_error(ConnectionRefusedError, errno.ECONNREFUSED)
_NO_SOCKET_FILE = _os_error(FileNotFoundError, errno.ENOENT)
_NOT_A_DIRECTORY = _os_error(NotADirectoryError, errno.ENOTDIR)
_CLOSED = _os_error(PermissionError, errno.EACCES)
#: Errors that leave open that a bus is there.
_PROVES_NOTHING = (
    errno.EACCES,
    errno.EPERM,
    errno.ELOOP,
    errno.EMFILE,
    errno.ENFILE,
    errno.ENOBUFS,
    errno.EIO,
)


@pytest.mark.parametrize("linux", [True, False], ids=["linux", "elsewhere"])
@pytest.mark.parametrize(
    ("errors", "expected"),
    [
        pytest.param((_ACCEPT_QUEUE_FULL,), DBusTimeout, id="accept-queue-full"),
        pytest.param((TimeoutError,), DBusTimeout, id="waited-and-ran-out"),
        pytest.param((_REFUSED,), "DBusNoListener", id="refused"),
        pytest.param((_NO_SOCKET_FILE,), "DBusNoListener", id="no-socket-file"),
        pytest.param((_NOT_A_DIRECTORY,), "DBusNoListener", id="not-a-directory"),
        pytest.param((_ACCEPT_QUEUE_FULL, _NO_SOCKET_FILE), DBusTimeout, id="busy-then-absent"),
        pytest.param((_NO_SOCKET_FILE, _ACCEPT_QUEUE_FULL), DBusTimeout, id="absent-then-busy"),
        *(
            pytest.param((_os_error(OSError, code),), DBusConnectError, id=errno.errorcode[code])
            for code in _PROVES_NOTHING
        ),
        pytest.param((ValueError,), DBusConnectError, id="a-path-no-socket-takes"),
        pytest.param((_CLOSED, _NO_SOCKET_FILE), DBusConnectError, id="closed-then-absent"),
        pytest.param((_NO_SOCKET_FILE, _CLOSED), DBusConnectError, id="absent-then-closed"),
        pytest.param((_REFUSED, _NO_SOCKET_FILE), "DBusNoListener", id="both-absent"),
    ],
)
def test_only_a_bus_proven_absent_has_no_listener_and_a_busy_one_is_a_timeout(
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    errors: tuple[Callable[[], OSError], ...],
    expected: type[DBusError] | str,
    linux: bool,
) -> None:
    opened: list[_RefusedSocket] = []

    def open_socket(_family: int, _kind: int) -> _RefusedSocket:
        opened.append(_RefusedSocket(errors[len(opened)]()))
        return opened[-1]

    fake_socket = types.SimpleNamespace(AF_UNIX=1, SOCK_STREAM=1, socket=open_socket)
    monkeypatch.setattr(dbus_client, "socket", fake_socket)
    monkeypatch.setattr(platform_compat, "IS_LINUX", linux)
    address = ";".join(f"unix:path={FAKE_BUS_PATH}{index}" for index in range(len(errors)))
    with pytest.raises(DBusError) as caught:
        dbus_client.connect(
            address,
            uid=OWN_UID,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            call_timeout=FALLBACK_TIMEOUT_SECS,
        )
    if not linux and _REFUSED in errors:
        # macOS refuses so for a full accept queue too: a bus may be there.
        assert type(caught.value) is DBusConnectError
        return
    if expected == "DBusNoListener":
        expected = dbus_client.DBusNoListener
    assert type(caught.value) is expected
    assert [sock.closed for sock in opened] == [True] * len(errors)


class _DialledSocket:
    """The client end of a socket pair, standing in for a unix socket.

    ``connect`` only records each address dialled, so every address "listens";
    every other call reaches the real socket, whose peer serves the handshake.
    """

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self.dialled: list[str] = []

    def connect(self, address: str) -> None:
        self.dialled.append(address)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)


def _dial_into(monkeypatch: pytest.MonkeyPatch, client: socket.socket) -> _DialledSocket:
    """Make every socket ``dbus_client`` opens *client*, on a host whose uid is
    :data:`OWN_UID`, and return the stand-in that records what it dials."""
    dialled = _DialledSocket(client)
    fake_socket = types.SimpleNamespace(
        AF_UNIX=1, SOCK_STREAM=1, socket=lambda _family, _kind: dialled
    )
    monkeypatch.setattr(dbus_client, "socket", fake_socket)
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: OWN_UID)
    return dialled


@pytest.mark.parametrize(
    "listener_uid",
    [
        pytest.param(OWN_UID, id="this-user"),
        pytest.param(0, id="root"),
        pytest.param(None, id="unverifiable"),
    ],
)
def test_a_socket_of_this_user_or_root_or_of_an_unknown_user_is_used(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, listener_uid: int | None
) -> None:
    peer, client = FakeBusPeer.pair()
    dialled = _dial_into(monkeypatch, client)
    uids = {FAKE_BUS_PATH: listener_uid}
    monkeypatch.setattr(
        platform_compat, "unix_socket_peer_uid", lambda sock: uids[sock.dialled[-1]]
    )
    with peer:
        with dbus_client.connect(
            f"unix:path={FAKE_BUS_PATH}",
            uid=_uid(),
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            call_timeout=FALLBACK_TIMEOUT_SECS,
        ) as conn:
            assert conn.unique_name == ":1.42"
    assert not peer.errors, peer.errors
    assert dialled.dialled == [FAKE_BUS_PATH]
    assert peer.auth_line == b"AUTH EXTERNAL " + str(OWN_UID).encode().hex().encode()


@pytest.mark.parametrize(
    ("is_linux", "dialled"),
    [
        pytest.param(False, [FAKE_BUS_PATH], id="skipped-elsewhere"),
        pytest.param(True, ["\0kc-no-such-name"], id="dialled-on-linux"),
    ],
)
def test_an_abstract_name_is_dialled_only_on_linux(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch, is_linux: bool, dialled: list[str]
) -> None:
    peer, client = FakeBusPeer.pair()
    stand_in = _dial_into(monkeypatch, client)
    monkeypatch.setattr(platform_compat, "unix_socket_peer_uid", lambda _sock: OWN_UID)
    monkeypatch.setattr(platform_compat, "IS_LINUX", is_linux)
    with peer:
        with dbus_client.connect(
            f"unix:abstract=kc-no-such-name;unix:path={FAKE_BUS_PATH}",
            uid=_uid(),
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            call_timeout=FALLBACK_TIMEOUT_SECS,
        ) as conn:
            assert conn.unique_name == ":1.42"
    assert not peer.errors, peer.errors
    # Every address answers here, so the first one dialled is the only one.
    assert stand_in.dialled == dialled


@needs_abstract
def test_connect_reaches_an_abstract_name_on_linux(
    clock: ManualClock, tmp_path: Path, one_shot_bus: list[_OneShotBus]
) -> None:
    name = f"kc-dbus-test-{os.getpid()}-{tmp_path.name}"
    bus = _OneShotBus("\0" + name)
    one_shot_bus.append(bus)
    with dbus_client.connect(
        f"unix:abstract={dbus_client.escape_address_value(name)}",
        uid=_uid(),
        deadline=FALLBACK_TIMEOUT_SECS,
        clock=clock.monotonic,
        call_timeout=FALLBACK_TIMEOUT_SECS,
    ) as conn:
        assert conn.unique_name == ":1.42"


def test_a_host_without_unix_sockets_has_no_bus(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dbus_client, "socket", types.SimpleNamespace(SOCK_STREAM=1))
    with pytest.raises(DBusConnectError):
        dbus_client.connect(
            "unix:path=/run/user/1/bus",
            uid=1,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
        )
