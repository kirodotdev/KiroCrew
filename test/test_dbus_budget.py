"""Size caps and element budgets on incoming D-Bus messages.

A peer on the accessibility bus is any application of the operator's, so a reply
can be built to cost the gateway far more memory and time than its size. These
tests pin the bounds: a body builds at most its element budget, a message over
the connection's size cap is discarded unread, a message that answers no pending
call is skipped without its body being decoded at all, and a header over its byte
or value cap is dropped, so the call it answers times out.

The client runs against :class:`FakeBusPeer` over ``socket.socketpair()`` with a
frozen :class:`ManualClock`, as in ``test_dbus_client.py``.
"""

from __future__ import annotations

import math
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from computer_use_dbus_fake import NO_REPLY, FakeBusPeer, Reply, bus_pair

from kiro_crew import dbus_wire
from kiro_crew.dbus_client import (
    HEADER_MAX_ELEMENTS,
    MAX_HEADER_BYTES,
    Call,
    DBusConnection,
    DBusRemoteError,
    DBusReplyTooLarge,
    DBusTimeout,
)
from kiro_crew.dbus_wire import DBusBudgetError, Message, Variant
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = ":1.9"
CALC = "org.example.Calc"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(monotonic_start=0.0)


@pytest.fixture
def no_deadline() -> float:
    """A dispatch deadline that never binds, so the connection's call bound decides."""
    return math.inf


@contextmanager
def pair(clock: ManualClock, **limits: Any) -> Iterator[tuple[FakeBusPeer, DBusConnection]]:
    """A started peer and a handshaken client with these limits."""
    peer, client = FakeBusPeer.pair()
    with peer:
        conn = DBusConnection.handshake(
            client,
            uid=1000,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            call_timeout=FALLBACK_TIMEOUT_SECS,
            **limits,
        )
        try:
            yield peer, conn
        finally:
            conn.close()
    assert not peer.errors, peer.errors


def _variants(count: int) -> list[Variant]:
    return [Variant("y", 1)] * count


def _message(signature: str, body: tuple[Any, ...], **fields: Any) -> bytes:
    fields.setdefault("type", dbus_wire.METHOD_RETURN)
    fields.setdefault("serial", 7)
    fields.setdefault("reply_serial", 3)
    fields.setdefault("sender", APP)
    return dbus_wire.encode_message(Message(signature=signature, body=body, **fields))


# ---------------------------------------------------------------------------
# The decoder
# ---------------------------------------------------------------------------


def test_a_body_counts_one_element_per_value_and_stops_at_its_budget() -> None:
    raw = _message("av", (_variants(100),))
    end = dbus_wire.header_length(raw[: dbus_wire.HEADER_FIXED_SIZE])
    # The array, then each variant and the byte inside it.
    body, used = dbus_wire.decode_body("av", raw[end:], little=True, max_elements=201)
    assert used == 201
    assert len(body[0]) == 100
    with pytest.raises(DBusBudgetError):
        dbus_wire.decode_body("av", raw[end:], little=True, max_elements=200)


def test_a_fixed_array_counts_one_per_element() -> None:
    raw = _message("ai", (list(range(10)),))
    end = dbus_wire.header_length(raw[: dbus_wire.HEADER_FIXED_SIZE])
    assert dbus_wire.decode_body("ai", raw[end:], little=True, max_elements=11) == (
        (list(range(10)),),
        11,
    )
    with pytest.raises(DBusBudgetError):
        dbus_wire.decode_body("ai", raw[end:], little=True, max_elements=10)


def test_decode_message_takes_the_budget_and_has_none_by_default() -> None:
    raw = _message("av", (_variants(5000),))
    assert len(dbus_wire.decode_message(raw).body[0]) == 5000
    with pytest.raises(DBusBudgetError):
        dbus_wire.decode_message(raw, max_elements=1000)


def test_the_header_decodes_alone_with_an_empty_body() -> None:
    raw = _message("s", ("not read",), reply_serial=11)
    end = dbus_wire.header_length(raw[: dbus_wire.HEADER_FIXED_SIZE])
    head = dbus_wire.decode_header(raw[:end])
    assert (head.type, head.reply_serial, head.sender, head.signature, head.body) == (
        dbus_wire.METHOD_RETURN,
        11,
        APP,
        "s",
        (),
    )
    assert dbus_wire.decode_message(raw) == Message(
        type=dbus_wire.METHOD_RETURN,
        serial=7,
        reply_serial=11,
        sender=APP,
        signature="s",
        body=("not read",),
    )


def test_a_budget_error_is_a_wire_error() -> None:
    assert issubclass(DBusBudgetError, dbus_wire.DBusWireError)


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


def test_a_reply_of_too_many_values_fails_its_call_and_keeps_the_connection(
    clock: ManualClock,
) -> None:
    with pair(clock, max_elements=1000) as (peer, conn):
        peer.answer(CALC, "Flood", "av", _variants(5000))
        peer.answer(CALC, "Add", "i", 5)
        with pytest.raises(DBusReplyTooLarge) as caught:
            conn.call(APP, "/c", CALC, "Flood", deadline=FALLBACK_TIMEOUT_SECS)
        assert isinstance(caught.value, DBusRemoteError)
        assert caught.value.name == DBusReplyTooLarge.ERROR_NAME
        assert not conn.closed
        assert conn.call(APP, "/c", CALC, "Add", deadline=FALLBACK_TIMEOUT_SECS) == (5,)


def test_a_reply_over_the_size_cap_is_discarded_without_decoding(
    clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoded: list[str] = []
    real = dbus_wire.decode_body

    def spy(signature: str, data: bytes, **kw: Any) -> Any:
        decoded.append(signature)
        return real(signature, data, **kw)

    monkeypatch.setattr(dbus_wire, "decode_body", spy)
    with pair(clock, max_message_bytes=4096) as (peer, conn):
        peer.answer(CALC, "Big", "ay", b"x" * 8192)
        peer.answer(CALC, "Add", "i", 9)
        with pytest.raises(DBusReplyTooLarge):
            conn.call(APP, "/c", CALC, "Big", deadline=FALLBACK_TIMEOUT_SECS)
        assert conn.call(APP, "/c", CALC, "Add", deadline=FALLBACK_TIMEOUT_SECS) == (9,)
        assert not conn.closed
    assert "ay" not in decoded
    assert decoded[-1] == "i"


def _undecodable_body(call: Message, *, reply_serial: int) -> bytes:
    """A reply whose string is not UTF-8, so decoding its body would fail."""
    raw = _message("s", ("ab",), serial=60, reply_serial=reply_serial)
    return raw.replace(b"\x02\0\0\0ab\0", b"\x02\0\0\0\xff\xfe\0")


def test_a_message_that_answers_nothing_pending_is_skipped_unread(clock: ManualClock) -> None:
    def noisy(msg: Message, peer: FakeBusPeer) -> Any:
        # A reply to a serial nobody waits for: its body would not even decode.
        peer.send_raw(_undecodable_body(msg, reply_serial=msg.serial + 1000))
        return Reply("i", (42,))

    with pair(clock) as (peer, conn):
        peer.handle(CALC, "Answer", noisy)
        assert conn.call(APP, "/c", CALC, "Answer", deadline=FALLBACK_TIMEOUT_SECS) == (42,)
        assert not conn.closed


def test_call_many_shares_one_budget_across_its_replies(clock: ManualClock) -> None:
    with pair(clock, max_elements=100, max_batch_elements=250) as (peer, conn):
        peer.answer(CALC, "Ints", "ai", list(range(90)))
        results = conn.call_many(
            [Call(APP, "/c", CALC, "Ints")] * 4, deadline=FALLBACK_TIMEOUT_SECS
        )
        assert not conn.closed
    # 91 values each: two fit in 250, and the third finds only 68 left.
    assert results[:2] == [(list(range(90)),), (list(range(90)),)]
    assert all(isinstance(result, DBusReplyTooLarge) for result in results[2:])


def test_an_over_budget_reply_in_a_batch_fails_only_its_own_call(clock: ManualClock) -> None:
    with pair(clock, max_elements=1000) as (peer, conn):
        peer.answer(CALC, "Flood", "av", _variants(5000))
        peer.answer(CALC, "Add", "i", 3)
        results = conn.call_many(
            [
                Call(APP, "/c", CALC, "Add"),
                Call(APP, "/c", CALC, "Flood"),
                Call(APP, "/c", CALC, "Add"),
            ],
            deadline=FALLBACK_TIMEOUT_SECS,
        )
    assert results[0] == (3,) and results[2] == (3,)
    assert isinstance(results[1], DBusReplyTooLarge)


class _HeldSocket:
    """The client's socket. While ``hold`` is set, a read first waits for ``ready``,
    then takes only bytes already queued, and an empty queue is a timeout, so a
    message cut in two is read exactly up to the cut."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self.hold = False
        self.ready = threading.Event()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)

    def recv(self, size: int) -> bytes:
        if not self.hold:
            return self._sock.recv(size)
        assert self.ready.wait(FALLBACK_TIMEOUT_SECS), "the fake bus never sent its half"
        self._sock.setblocking(False)
        try:
            return self._sock.recv(size)
        except BlockingIOError:
            raise TimeoutError from None
        finally:
            self._sock.setblocking(True)


def test_a_discard_cut_short_by_a_timeout_finishes_on_the_next_read(
    clock: ManualClock,
) -> None:
    peer, client = FakeBusPeer.pair()
    held = _HeldSocket(client)
    big: list[bytes] = []

    def first_half(msg: Message, peer: FakeBusPeer) -> Any:
        big.append(_message("ay", (b"x" * 8192,), serial=70, reply_serial=msg.serial))
        peer.send_raw(big[0][: len(big[0]) // 2])
        held.ready.set()
        return NO_REPLY

    def rest_then_answer(_msg: Message, peer: FakeBusPeer) -> Any:
        peer.send_raw(big[0][len(big[0]) // 2 :])
        return Reply("i", (7,))

    with peer:
        conn = DBusConnection.handshake(
            held,
            uid=1000,
            deadline=FALLBACK_TIMEOUT_SECS,
            clock=clock.monotonic,
            call_timeout=FALLBACK_TIMEOUT_SECS,
            max_message_bytes=4096,
        )
        try:
            peer.handle(CALC, "Big", first_half)
            peer.handle(CALC, "Add", rest_then_answer)
            held.hold = True
            with pytest.raises(DBusTimeout):
                conn.call(APP, "/c", CALC, "Big", deadline=FALLBACK_TIMEOUT_SECS)
            held.hold = False
            # The rest of the big reply is dropped first, then the answer is read.
            assert conn.call(APP, "/c", CALC, "Add", deadline=FALLBACK_TIMEOUT_SECS) == (7,)
            assert not conn.closed
        finally:
            conn.close()
    assert not peer.errors, peer.errors


# ---------------------------------------------------------------------------
# Header caps
# ---------------------------------------------------------------------------

#: A header field code the specification does not define, so a reader skips it
#: whatever it holds.
UNKNOWN_FIELD = 200


def _reply_with_unknown_field(call: Message, value: Variant) -> bytes:
    """A legal reply ``(1,)`` to *call* whose header also carries *value* under
    :data:`UNKNOWN_FIELD`. ``encode_message`` writes only the defined fields."""
    body = dbus_wire.marshal_body("i", (1,))
    fields = [
        (dbus_wire.FIELD_REPLY_SERIAL, Variant("u", call.serial)),
        (dbus_wire.FIELD_SENDER, Variant("s", APP)),
        (dbus_wire.FIELD_SIGNATURE, Variant("g", "i")),
        (UNKNOWN_FIELD, value),
    ]
    header = dbus_wire.marshal_body(
        "yyyyuua(yv)",
        (
            dbus_wire.LITTLE_ENDIAN,
            dbus_wire.METHOD_RETURN,
            0,
            dbus_wire.PROTOCOL_VERSION,
            len(body),
            80,
            fields,
        ),
    )
    return header + bytes(-len(header) % 8) + body


class _ExpiringReads:
    """Stands in front of the client's socket. Once armed with a byte count, the
    read that brings in the last of those bytes moves the clock past every bound,
    so the client's next wait times out at once instead of blocking."""

    def __init__(self, clock: ManualClock) -> None:
        self._clock = clock
        self._sock: socket.socket | None = None
        self._until: int | None = None

    def wrap(self, sock: socket.socket) -> _ExpiringReads:
        self._sock = sock
        return self

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)

    def expire_after(self, size: int) -> None:
        self._until = size

    def recv(self, size: int) -> bytes:
        assert self._sock is not None
        chunk = self._sock.recv(size)
        if self._until is not None:
            self._until -= len(chunk)
            if self._until <= 0:
                self._until = None
                self._clock.advance(FALLBACK_TIMEOUT_SECS * 4)
        return chunk


def _answer_with_a_header_holding(clock: ManualClock, no_deadline: float, value: Variant) -> bytes:
    """Call ``Big``, which the peer answers with *value* in the reply's header; the
    call must time out, and the next call on the connection must still answer.

    The clock moves past the call's bound only once the client has read the whole
    reply, so the timeout proves the reply was dropped, not cut short.
    """
    reads = _ExpiringReads(clock)
    sent: list[bytes] = []

    def oversized(msg: Message, peer: FakeBusPeer) -> Any:
        sent.append(_reply_with_unknown_field(msg, value))
        reads.expire_after(len(sent[0]))
        peer.send_raw(sent[0])
        return NO_REPLY

    with bus_pair(clock=clock.monotonic, wrap=reads.wrap) as (peer, conn):
        peer.answer(CALC, "Add", "i", 5)
        peer.handle(CALC, "Big", oversized)
        # Hello's NameAcquired signal is read here, so Big's reply starts the stream.
        assert conn.call(APP, "/c", CALC, "Add", deadline=FALLBACK_TIMEOUT_SECS) == (5,)
        with pytest.raises(DBusTimeout):
            conn.call(APP, "/c", CALC, "Big", deadline=FALLBACK_TIMEOUT_SECS)
        assert not conn.closed
        # The clock is past every deadline above, so the call's own bound decides here.
        assert conn.call(APP, "/c", CALC, "Add", deadline=no_deadline) == (5,)
    (raw,) = sent
    # Only the cap stands between this reply and its call: it decodes without one.
    assert dbus_wire.decode_message(raw).body == (1,)
    return raw


def test_a_reply_whose_header_is_over_the_byte_cap_is_dropped(
    clock: ManualClock, no_deadline: float
) -> None:
    raw = _answer_with_a_header_holding(clock, no_deadline, Variant("ay", b"x" * MAX_HEADER_BYTES))
    assert dbus_wire.header_length(raw[: dbus_wire.HEADER_FIXED_SIZE]) > MAX_HEADER_BYTES


def test_a_reply_whose_header_is_over_the_value_cap_is_dropped(
    clock: ManualClock, no_deadline: float
) -> None:
    raw = _answer_with_a_header_holding(
        clock, no_deadline, Variant("av", _variants(HEADER_MAX_ELEMENTS))
    )
    end = dbus_wire.header_length(raw[: dbus_wire.HEADER_FIXED_SIZE])
    assert end <= MAX_HEADER_BYTES
    with pytest.raises(DBusBudgetError):
        dbus_wire.decode_header(raw[:end], max_elements=HEADER_MAX_ELEMENTS)
