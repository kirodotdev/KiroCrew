"""The D-Bus codec: every type in both byte orders, the limits, and a seeded fuzz.

Fixtures are written out byte by byte from the D-Bus Specification's marshaling
rules, so a bug the encoder and decoder share cannot pass by symmetry.
"""

from __future__ import annotations

import random
import struct
from typing import Any

import pytest
from computer_use_dbus_fake import exception_chain

from kiro_crew import dbus_wire
from kiro_crew.dbus_wire import DBusWireError, Message, Variant

FUZZ_SEED = 25_230_517


def _split_signature(signature: str) -> list[str]:
    """``signature``'s single complete types, in order, where the codec's parser ends each."""
    return [signature[start:end] for _, start, end in dbus_wire._parse_signature(signature)]


def _u32(value: int, *, little: bool = True) -> bytes:
    return struct.pack("<I" if little else ">I", value)


def _pad(data: bytes, alignment: int) -> bytes:
    return data + bytes(-len(data) % alignment)


def _layout(parts: list[tuple[int, bytes]]) -> bytes:
    """Concatenate (alignment, bytes) parts, zero-padding each to its alignment."""
    out = b""
    for alignment, chunk in parts:
        out = _pad(out, alignment) + chunk
    return out


def _raw_message(
    fields: list[tuple[int, Variant]],
    body: bytes = b"",
    *,
    msg_type: int = dbus_wire.METHOD_RETURN,
    serial: int = 1,
    flags: int = 0,
    little: bool = True,
) -> bytes:
    endian = dbus_wire.LITTLE_ENDIAN if little else dbus_wire.BIG_ENDIAN
    header = dbus_wire._marshal(
        "yyyyuua(yv)",
        (endian, msg_type, flags, 1, len(body), serial, fields),
        little=little,
    )
    return _pad(header, 8) + body


def _reply_fields(signature: str = "") -> list[tuple[int, Variant]]:
    fields = [(dbus_wire.FIELD_REPLY_SERIAL, Variant("u", 3))]
    if signature:
        fields.append((dbus_wire.FIELD_SIGNATURE, Variant("g", signature)))
    return fields


# ---------------------------------------------------------------------------
# Signatures, paths and names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "signature",
    [
        "",
        "y",
        "ybnqiuxtdsoghv",
        "a{sv}",
        "a{oa{sa{sv}}}",
        "(ii)",
        "a(so)",
        "a(sss)",
        "aay",
        "((y)(ay))",
        "a" * 32 + "y",
        "(" * 32 + "y" + ")" * 32,
        # A dict entry is not one of the 32 parentheses.
        "(" * 32 + "a{sv}" + ")" * 32,
        "y" * 255,
    ],
)
def test_valid_signatures_are_accepted(signature: str) -> None:
    dbus_wire.validate_signature(signature)


@pytest.mark.parametrize(
    "signature",
    [
        "a",
        "()",
        "(i",
        "i)",
        "{sv}",
        "a{vs}",
        "a{(i)s}",
        "a{s}",
        "a{sss}",
        "a{sv",
        "z",
        "r",
        "m",
        "a" * 33 + "y",
        "(" * 33 + "y" + ")" * 33,
        "a{s" * 33 + "y" + "}" * 33,
        "y" * 256,
        "é",
    ],
)
def test_invalid_signatures_raise_the_wire_error(signature: str) -> None:
    with pytest.raises(DBusWireError):
        dbus_wire.validate_signature(signature)


def test_a_signature_splits_into_its_complete_types() -> None:
    assert _split_signature("a{sv}(ii)uas") == ["a{sv}", "(ii)", "u", "as"]
    assert _split_signature("") == []


@pytest.mark.parametrize("path", ["/", "/a", "/org/a11y/atspi/accessible/root", "/A_1/b2"])
def test_valid_object_paths_are_accepted(path: str) -> None:
    dbus_wire.validate_object_path(path)


@pytest.mark.parametrize("path", ["", "a", "a/b", "/a/", "//", "/a//b", "/a-b", "/a.b", "/é"])
def test_invalid_object_paths_raise(path: str) -> None:
    with pytest.raises(DBusWireError):
        dbus_wire.validate_object_path(path)


def test_names_follow_the_specification_grammar() -> None:
    dbus_wire.validate_interface_name("org.a11y.atspi.Accessible")
    dbus_wire.validate_member_name("GetChildren")
    dbus_wire.validate_bus_name(":1.42")
    dbus_wire.validate_bus_name("org.a11y-bus.Registry")
    dbus_wire.validate_error_name("org.freedesktop.DBus.Error.UnknownObject")
    for bad in ("org", "org..a", "org.1a", "org.a-b", "", "a" * 128 + "." + "b" * 128):
        with pytest.raises(DBusWireError):
            dbus_wire.validate_interface_name(bad)
    for bad in ("Get.Children", "1Get", "", "Get-Children"):
        with pytest.raises(DBusWireError):
            dbus_wire.validate_member_name(bad)
    for bad in (":1", "org", ":1..2", "1org.a", "org.a b"):
        with pytest.raises(DBusWireError):
            dbus_wire.validate_bus_name(bad)


# ---------------------------------------------------------------------------
# Fixed byte layouts
# ---------------------------------------------------------------------------


def test_little_endian_body_layout_matches_the_specification() -> None:
    assert dbus_wire.marshal_body("yu", (1, 2)) == b"\x01\0\0\0\x02\0\0\0"
    assert dbus_wire.marshal_body("s", ("foo",)) == b"\x03\0\0\0foo\0"
    assert dbus_wire.marshal_body("g", ("a{sv}",)) == b"\x05a{sv}\0"
    assert dbus_wire.marshal_body("ay", (b"",)) == b"\0\0\0\0"
    # An array's length does not count the padding to its element alignment.
    assert dbus_wire.marshal_body("a(si)", ([("x", 7)],)) == (
        b"\x0c\0\0\0" + b"\0" * 4 + b"\x01\0\0\0x\0" + b"\0\0" + b"\x07\0\0\0"
    )
    assert dbus_wire.marshal_body("bv", (True, Variant("q", 9))) == (
        b"\x01\0\0\0" + b"\x01q\0" + b"\0" + b"\x09\0"
    )
    assert dbus_wire.marshal_body("yt", (0, 1 << 40)) == b"\0" * 8 + struct.pack("<Q", 1 << 40)


def test_big_endian_values_of_every_type_decode() -> None:
    body = _layout(
        [
            (1, b"\x07"),
            (4, struct.pack(">I", 1)),
            (2, struct.pack(">h", -2)),
            (2, struct.pack(">H", 3)),
            (4, struct.pack(">i", -4)),
            (4, struct.pack(">I", 5)),
            (8, struct.pack(">q", -6)),
            (8, struct.pack(">Q", 7)),
            (8, struct.pack(">d", 2.5)),
            (4, struct.pack(">I", 2) + b"hi\0"),
            (4, struct.pack(">I", 2) + b"/a\0"),
            (1, b"\x02ai\0"),
            (4, struct.pack(">I", 8)),
            (4, struct.pack(">ii", 1, -1)),
            (1, b"\x01u\0"),
            (4, struct.pack(">I", 99)),
        ]
    )
    values = dbus_wire.unmarshal_body("ybnqiuxtdsogaiv", body, little=False)
    assert values == (
        7,
        True,
        -2,
        3,
        -4,
        5,
        -6,
        7,
        2.5,
        "hi",
        "/a",
        "ai",
        [1, -1],
        Variant("u", 99),
    )


def test_a_big_endian_message_built_by_hand_decodes() -> None:
    fields = b"".join(
        [
            b"\x05\x01u\0" + struct.pack(">I", 3),  # REPLY_SERIAL
            b"\x08\x01g\0" + b"\x02su\0",  # SIGNATURE
            b"\x07\x01s\0" + struct.pack(">I", 4) + b":1.9\0",  # SENDER
        ]
    )
    body = struct.pack(">I", 2) + b"hi\0" + b"\0" + struct.pack(">I", 256)
    header = b"B\x02\x00\x01" + struct.pack(">III", len(body), 7, len(fields)) + fields
    msg = dbus_wire.decode_message(_pad(header, 8) + body)
    assert msg == Message(
        type=dbus_wire.METHOD_RETURN,
        serial=7,
        reply_serial=3,
        sender=":1.9",
        signature="su",
        body=("hi", 256),
    )


def test_a_hello_in_libdbus_field_order_decodes() -> None:
    def field(code: int, sig: bytes, text: bytes) -> bytes:
        return bytes([code, 1]) + sig + b"\0" + _u32(len(text)) + text + b"\0"

    entries = [
        field(1, b"o", b"/org/freedesktop/DBus"),
        field(6, b"s", b"org.freedesktop.DBus"),
        field(2, b"s", b"org.freedesktop.DBus"),
        field(3, b"s", b"Hello"),
    ]
    fields = b"".join(_pad(entry, 8) for entry in entries[:-1]) + entries[-1]
    assert len(fields) == 110
    header = b"l\x01\x00\x01" + _u32(0) + _u32(1) + _u32(len(fields)) + fields
    msg = dbus_wire.decode_message(_pad(header, 8))
    assert (msg.type, msg.serial, msg.path, msg.destination, msg.interface, msg.member) == (
        dbus_wire.METHOD_CALL,
        1,
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "org.freedesktop.DBus",
        "Hello",
    )


def test_an_encoded_call_writes_only_the_fields_that_are_set() -> None:
    msg = Message(
        type=dbus_wire.METHOD_CALL,
        serial=5,
        flags=dbus_wire.FLAG_NO_AUTO_START,
        path="/org/a11y/atspi/accessible/root",
        interface="org.a11y.atspi.Accessible",
        member="GetChildren",
        destination=":1.9",
    )
    raw = dbus_wire.encode_message(msg)
    assert raw[:4] == b"l\x01\x02\x01"
    assert len(raw) % 8 == 0
    assert dbus_wire.message_size(raw[:16]) == len(raw)
    assert dbus_wire.decode_message(raw) == msg
    # From offset 8 the serial and the field array keep their message alignment.
    fields_end = 16 + struct.unpack_from("<I", raw, 12)[0]
    serial, entries = dbus_wire.unmarshal_body("ua(yv)", raw[8:fields_end], little=True)
    assert serial == 5
    assert [code for code, _ in entries] == [1, 2, 3, 6]


# ---------------------------------------------------------------------------
# Round trips
# ---------------------------------------------------------------------------

_EVERY_TYPE_SIGNATURE = "ybnqiuxtdsogva(si)a{sv}a{ib}ayaxad(y(y))"
_EVERY_TYPE_VALUES: tuple[Any, ...] = (
    255,
    False,
    -(1 << 15),
    (1 << 16) - 1,
    -(1 << 31),
    (1 << 32) - 1,
    -(1 << 63),
    (1 << 64) - 1,
    -0.5,
    "näme 漢字 \U0001f600",
    "/org/a11y/atspi/null",
    "a{sv}",
    Variant("a{sv}", {"k": Variant("as", ["a", ""])}),
    [("a", 1), ("", -1)],
    {"x": Variant("d", 1.25), "y": Variant("ay", b"\x00\xff")},
    {-1: True, 2: False},
    b"\x00\x01\xfe",
    [1, -1, 1 << 62],
    [0.0, -1e300],
    (1, (2,)),
)


@pytest.mark.parametrize("little", [True, False])
def test_every_type_round_trips_in_both_byte_orders(little: bool) -> None:
    data = dbus_wire._marshal(_EVERY_TYPE_SIGNATURE, _EVERY_TYPE_VALUES, little=little)
    assert (
        dbus_wire.unmarshal_body(_EVERY_TYPE_SIGNATURE, data, little=little) == _EVERY_TYPE_VALUES
    )


@pytest.mark.parametrize("little", [True, False])
def test_a_whole_message_round_trips_in_both_byte_orders(little: bool) -> None:
    body = dbus_wire._marshal(_EVERY_TYPE_SIGNATURE, _EVERY_TYPE_VALUES, little=little)
    fields = [
        (dbus_wire.FIELD_PATH, Variant("o", "/a/b")),
        (dbus_wire.FIELD_INTERFACE, Variant("s", "org.example.I")),
        (dbus_wire.FIELD_MEMBER, Variant("s", "Changed")),
        (dbus_wire.FIELD_SENDER, Variant("s", ":1.3")),
        (dbus_wire.FIELD_SIGNATURE, Variant("g", _EVERY_TYPE_SIGNATURE)),
    ]
    raw = _raw_message(fields, body, msg_type=dbus_wire.SIGNAL, serial=9, little=little)
    msg = dbus_wire.decode_message(raw)
    assert (msg.type, msg.serial, msg.path, msg.member, msg.sender) == (
        dbus_wire.SIGNAL,
        9,
        "/a/b",
        "Changed",
        ":1.3",
    )
    assert msg.body == _EVERY_TYPE_VALUES


def test_a_dict_keeps_the_last_value_for_a_repeated_key() -> None:
    entry = _u32(1) + b"k\0"
    data = _layout([(4, _u32(28)), (8, entry), (4, _u32(1)), (8, entry), (4, _u32(2))])
    assert dbus_wire.unmarshal_body("a{su}", data, little=True) == ({"k": 2},)


def test_variants_nest_to_sixty_four_containers_and_no_further() -> None:
    def nested(levels: int) -> bytes:
        return b"\x01v\0" * (levels - 1) + b"\x01y\0\x07"

    value = dbus_wire.unmarshal_body("v", nested(64), little=True)[0]
    for _ in range(63):
        value = value.value
    assert value == Variant("y", 7)
    with pytest.raises(DBusWireError):
        dbus_wire.unmarshal_body("v", nested(65), little=True)
    deep: Any = Variant("y", 7)
    for _ in range(63):
        deep = Variant("v", deep)
    assert dbus_wire.unmarshal_body("v", dbus_wire.marshal_body("v", (deep,)), little=True) == (
        deep,
    )
    with pytest.raises(DBusWireError):
        dbus_wire.marshal_body("v", (Variant("v", deep),))


def _dicts_in_structs(levels: int) -> tuple[str, bytes, Any]:
    """32 structs around *levels* nested ``a{s..}``, one ``"k"`` entry per level and
    the byte 7 innermost: the signature, its body written by hand, and its value."""
    signature = "(" * 32 + "a{s" * levels + "y" + "}" * levels + ")" * 32
    # The structs start at offset 0, so they add no padding and no bytes.
    out = bytearray()

    def array(level: int) -> None:
        out.extend(bytes(-len(out) % 4))
        length_at = len(out)
        out.extend(bytes(4))
        out.extend(bytes(-len(out) % 8))
        start = len(out)
        out.extend(_u32(1) + b"k\0")
        if level < levels:
            array(level + 1)
        else:
            out.append(7)
        out[length_at : length_at + 4] = _u32(len(out) - start)

    array(1)
    value: Any = 7
    for _ in range(levels):
        value = {"k": value}
    for _ in range(32):
        value = (value,)
    return signature, bytes(out), value


def test_dict_entries_count_toward_the_sixty_four_container_value_limit() -> None:
    # Each level is an array and its dict entry, so 16 levels inside 32 structs
    # nest exactly 64 containers.
    signature, data, value = _dicts_in_structs(16)
    assert dbus_wire.unmarshal_body(signature, data, little=True) == (value,)
    assert dbus_wire.marshal_body(signature, (value,)) == data
    signature, data, value = _dicts_in_structs(17)
    # The signature is valid; the value nested in it is what goes too deep.
    dbus_wire.validate_signature(signature)
    with pytest.raises(DBusWireError, match="64 containers"):
        dbus_wire.unmarshal_body(signature, data, little=True)
    with pytest.raises(DBusWireError, match="64 containers"):
        dbus_wire.marshal_body(signature, (value,))


def test_a_list_that_contains_itself_is_refused_not_recursed_forever() -> None:
    loop: list[Any] = []
    loop.append(Variant("av", loop))
    with pytest.raises(DBusWireError):
        dbus_wire.marshal_body("av", (loop,))


# ---------------------------------------------------------------------------
# What the decoder refuses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("signature", "data"),
    [
        pytest.param("b", _u32(2), id="boolean-two"),
        pytest.param("s", _u32(2) + b"\xff\xfe\0", id="invalid-utf8"),
        pytest.param("s", _u32(3) + b"a\0b\0", id="inner-nul"),
        pytest.param("s", _u32(1) + b"ab", id="no-terminator"),
        pytest.param("s", _u32(9) + b"ab\0", id="string-past-end"),
        pytest.param("o", _u32(1) + b"x\0", id="bad-object-path"),
        pytest.param("g", b"\x01z\0", id="bad-signature"),
        pytest.param("v", b"\x02yy\0\x01\x02", id="variant-of-two-types"),
        pytest.param("v", b"\x01h\0" + b"\0" + _u32(0), id="variant-holding-fd"),
        pytest.param("h", _u32(0), id="unix-fd"),
        pytest.param("ay", _u32(dbus_wire.MAX_ARRAY_SIZE + 1), id="array-over-cap"),
        pytest.param("ay", _u32(5) + b"ab", id="array-past-end"),
        pytest.param("au", _u32(6) + b"\0" * 6, id="array-of-partial-elements"),
        pytest.param("ab", _u32(4) + _u32(3), id="array-boolean-three"),
        pytest.param("yu", b"\x01\x01\0\0" + _u32(1), id="nonzero-padding"),
        pytest.param("y", b"\x01\x02", id="trailing-bytes"),
        pytest.param("as", _u32(5) + _u32(3) + b"abc\0", id="element-past-array"),
        pytest.param("u", b"\x01\x02", id="truncated-fixed"),
        pytest.param("(yy)", b"", id="empty-data"),
    ],
)
def test_malformed_bodies_raise_the_wire_error(signature: str, data: bytes) -> None:
    with pytest.raises(DBusWireError) as caught:
        dbus_wire.unmarshal_body(signature, data, little=True)
    assert exception_chain(caught.value) == [caught.value]


#: Text an application shows or a person types; no refusal may carry any of it.
_TYPED_SECRET = "hunter2-typed-password"


def _not_utf8(text: str) -> bytes:
    """*text*'s bytes with one byte that no UTF-8 sequence starts with."""
    return text.encode() + b"\xff"


def _assert_carries_no_secret(error: BaseException) -> None:
    chain = exception_chain(error)
    assert chain == [error], [type(link).__name__ for link in chain]
    assert "hunter2" not in str(error)
    assert all("hunter2" not in repr(arg) for arg in error.args)


def test_a_body_string_that_is_not_utf8_is_refused_without_its_bytes() -> None:
    raw = _not_utf8(_TYPED_SECRET)
    with pytest.raises(DBusWireError) as caught:
        dbus_wire.decode_body("s", _u32(len(raw)) + raw + b"\0", little=True)
    _assert_carries_no_secret(caught.value)


def test_a_header_string_that_is_not_utf8_is_refused_without_its_bytes() -> None:
    raw = _not_utf8(_TYPED_SECRET)
    placeholder = "x" * len(raw)
    message = _raw_message(_reply_fields() + [(dbus_wire.FIELD_SENDER, Variant("s", placeholder))])
    assert message.count(placeholder.encode()) == 1
    with pytest.raises(DBusWireError) as caught:
        dbus_wire.decode_message(message.replace(placeholder.encode(), raw))
    _assert_carries_no_secret(caught.value)


def test_a_string_that_is_not_utf8_encodable_is_refused_without_its_text() -> None:
    # A lone surrogate is what a broken input method or a bad paste can hand over.
    with pytest.raises(DBusWireError) as caught:
        dbus_wire.marshal_body("s", (_TYPED_SECRET + "\ud800",))
    _assert_carries_no_secret(caught.value)


def test_message_size_reads_only_the_fixed_header() -> None:
    raw = dbus_wire.encode_message(
        Message(type=dbus_wire.METHOD_RETURN, serial=2, reply_serial=1, signature="s", body=("x",))
    )
    assert dbus_wire.message_size(raw[:16]) == len(raw)
    with pytest.raises(DBusWireError):
        dbus_wire.message_size(raw[:15])
    with pytest.raises(DBusWireError):
        dbus_wire.message_size(b"X" + raw[1:16])
    with pytest.raises(DBusWireError):
        dbus_wire.message_size(raw[:3] + b"\x02" + raw[4:16])
    too_many_fields = raw[:12] + _u32(dbus_wire.MAX_ARRAY_SIZE + 1)
    with pytest.raises(DBusWireError):
        dbus_wire.message_size(too_many_fields)
    too_long = raw[:4] + _u32(dbus_wire.MAX_MESSAGE_SIZE) + raw[8:16]
    with pytest.raises(DBusWireError):
        dbus_wire.message_size(too_long)


@pytest.mark.parametrize(
    ("fields", "body", "msg_type", "serial"),
    [
        pytest.param(_reply_fields() * 2, b"", dbus_wire.METHOD_RETURN, 1, id="repeated-field"),
        pytest.param(
            [(0, Variant("u", 1))] + _reply_fields(), b"", dbus_wire.METHOD_RETURN, 1, id="code-0"
        ),
        pytest.param(
            [(5, Variant("i", 3))], b"", dbus_wire.METHOD_RETURN, 1, id="wrong-field-type"
        ),
        pytest.param([(1, Variant("s", "/a"))], b"", dbus_wire.SIGNAL, 1, id="path-as-string"),
        pytest.param([], b"", dbus_wire.METHOD_RETURN, 1, id="return-no-reply-serial"),
        pytest.param(_reply_fields(), b"", dbus_wire.ERROR, 1, id="error-no-name"),
        pytest.param([(1, Variant("o", "/a"))], b"", dbus_wire.METHOD_CALL, 1, id="call-no-member"),
        pytest.param(
            [(1, Variant("o", "/a")), (3, Variant("s", "M"))],
            b"",
            dbus_wire.SIGNAL,
            1,
            id="signal-no-iface",
        ),
        pytest.param(
            _reply_fields() + [(9, Variant("u", 1))], b"", dbus_wire.METHOD_RETURN, 1, id="unix-fds"
        ),
        pytest.param(
            _reply_fields(), b"\x01", dbus_wire.METHOD_RETURN, 1, id="body-without-signature"
        ),
        pytest.param(
            _reply_fields("y"), b"\x01\x02", dbus_wire.METHOD_RETURN, 1, id="body-too-long"
        ),
        pytest.param(_reply_fields("u"), b"\x01", dbus_wire.METHOD_RETURN, 1, id="body-too-short"),
        pytest.param(_reply_fields(), b"", dbus_wire.METHOD_RETURN, 0, id="serial-0"),
        pytest.param(_reply_fields(), b"", 0, 1, id="type-0"),
    ],
)
def test_malformed_messages_raise_the_wire_error(
    fields: list[tuple[int, Variant]], body: bytes, msg_type: int, serial: int
) -> None:
    raw = _raw_message(fields, body, msg_type=msg_type, serial=serial)
    with pytest.raises(DBusWireError):
        dbus_wire.decode_message(raw)


def test_unknown_header_fields_and_types_are_skipped_not_refused() -> None:
    fields = _reply_fields() + [(42, Variant("as", ["future"])), (9, Variant("u", 0))]
    msg = dbus_wire.decode_message(_raw_message(fields))
    assert msg.reply_serial == 3
    future = dbus_wire.decode_message(_raw_message([], msg_type=9))
    assert future.type == 9


def test_a_message_must_be_exactly_one_whole_message() -> None:
    raw = _raw_message(_reply_fields("u"), _u32(1))
    assert dbus_wire.decode_message(raw).body == (1,)
    with pytest.raises(DBusWireError):
        dbus_wire.decode_message(raw + b"\0")
    with pytest.raises(DBusWireError):
        dbus_wire.decode_message(raw[:-1])
    header_end = len(raw) - 4
    with pytest.raises(DBusWireError):
        dbus_wire.decode_message(raw[: header_end - 1] + b"\x01" + raw[header_end:])


# ---------------------------------------------------------------------------
# What the encoder refuses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("signature", "values"),
    [
        ("u", (-1,)),
        ("y", (256,)),
        ("u", (True,)),
        ("i", (1.0,)),
        ("d", ("1",)),
        ("b", (2,)),
        ("s", (b"x",)),
        ("s", ("a\0b",)),
        ("s", ("\ud800",)),
        ("o", ("relative",)),
        ("g", ("a{vs}",)),
        ("h", (0,)),
        ("ay", ([1, 2],)),
        ("a{sv}", ([("k", Variant("u", 1))],)),
        ("as", ("not a list",)),
        ("(ii)", ((1,),)),
        ("v", (1,)),
        ("v", (Variant("yy", (1, 2)),)),
        ("u", ()),
        ("u", 1),
    ],
)
def test_values_that_do_not_fit_the_signature_raise(signature: str, values: Any) -> None:
    with pytest.raises(DBusWireError):
        dbus_wire.marshal_body(signature, values)


@pytest.mark.parametrize(
    "msg",
    [
        Message(type=dbus_wire.METHOD_CALL, serial=0, path="/", member="M"),
        Message(type=dbus_wire.METHOD_CALL, serial=1, path="/"),
        Message(type=dbus_wire.METHOD_CALL, serial=1, path="bad", member="M"),
        Message(type=dbus_wire.METHOD_CALL, serial=1, path="/", member="A.B"),
        Message(type=dbus_wire.METHOD_CALL, serial=1, path="/", member="M", interface="nodots"),
        Message(type=dbus_wire.METHOD_CALL, serial=1, path="/", member="M", destination="x"),
        Message(type=dbus_wire.METHOD_CALL, serial=1, path="/", member="M", flags=256),
        Message(type=dbus_wire.METHOD_RETURN, serial=1),
        Message(type=dbus_wire.ERROR, serial=1, reply_serial=1),
        Message(type=dbus_wire.SIGNAL, serial=1, path="/", member="M"),
        Message(type=0, serial=1),
        Message(type=dbus_wire.METHOD_RETURN, serial=1, reply_serial=1, signature="u", body=()),
    ],
)
def test_messages_a_bus_would_refuse_are_never_encoded(msg: Message) -> None:
    with pytest.raises(DBusWireError):
        dbus_wire.encode_message(msg)


# ---------------------------------------------------------------------------
# Seeded fuzz
# ---------------------------------------------------------------------------

_FUZZ_BASIC = "ybnqiuxtdsog"
_FUZZ_TEXT = "aZ0_ é漢\U0001f600-."


def _random_type(rng: random.Random, depth: int = 0) -> str:
    roll = rng.random()
    if depth >= 4 or roll < 0.45:
        return rng.choice(_FUZZ_BASIC)
    if roll < 0.6:
        return "a" + _random_type(rng, depth + 1)
    if roll < 0.75:
        return "(" + "".join(_random_type(rng, depth + 1) for _ in range(rng.randint(1, 3))) + ")"
    if roll < 0.9:
        return "a{" + rng.choice(_FUZZ_BASIC) + _random_type(rng, depth + 1) + "}"
    return "v"


def _random_value(rng: random.Random, signature: str, depth: int = 0) -> Any:
    code = signature[0]
    ranges = {
        "y": (0, 255),
        "n": (-(1 << 15), (1 << 15) - 1),
        "q": (0, (1 << 16) - 1),
        "i": (-(1 << 31), (1 << 31) - 1),
        "u": (0, (1 << 32) - 1),
        "x": (-(1 << 63), (1 << 63) - 1),
        "t": (0, (1 << 64) - 1),
    }
    if code in ranges:
        return rng.randint(*ranges[code])
    if code == "b":
        return rng.random() < 0.5
    if code == "d":
        return rng.uniform(-1e9, 1e9)
    if code == "s":
        return "".join(rng.choice(_FUZZ_TEXT) for _ in range(rng.randint(0, 6)))
    if code == "o":
        return rng.choice(["/", "/a", "/org/a11y/atspi/accessible/root", "/x_1/y2"])
    if code == "g":
        return rng.choice(["", "s", "a{sv}", "(ii)as"])
    if code == "v":
        inner = _random_type(rng, depth + 1) if depth < 3 else rng.choice(_FUZZ_BASIC)
        return Variant(inner, _random_value(rng, inner, depth + 1))
    if code == "(":
        fields = _split_signature(signature[1:-1])
        return tuple(_random_value(rng, field, depth + 1) for field in fields)
    element = signature[1:]
    count = rng.randint(0, 3)
    if element == "y":
        return bytes(rng.randrange(256) for _ in range(count))
    if element.startswith("{"):
        key, value = _split_signature(element[1:-1])
        return {_random_value(rng, key): _random_value(rng, value, depth + 1) for _ in range(count)}
    return [_random_value(rng, element, depth + 1) for _ in range(count)]


def _random_body(rng: random.Random) -> tuple[str, tuple[Any, ...]]:
    types = [_random_type(rng) for _ in range(rng.randint(0, 4))]
    return "".join(types), tuple(_random_value(rng, t) for t in types)


def test_seeded_random_values_round_trip_in_both_byte_orders() -> None:
    rng = random.Random(FUZZ_SEED)
    for iteration in range(400):
        signature, values = _random_body(rng)
        little = rng.random() < 0.5
        data = dbus_wire._marshal(signature, values, little=little)
        decoded = dbus_wire.unmarshal_body(signature, data, little=little)
        assert decoded == values, (iteration, signature)


def _mutate(rng: random.Random, raw: bytes) -> bytes:
    data = bytearray(raw)
    roll = rng.random()
    if roll < 0.4 and data:
        for _ in range(rng.randint(1, 4)):
            data[rng.randrange(len(data))] = rng.randrange(256)
    elif roll < 0.55:
        del data[rng.randrange(len(data) + 1) :]
    elif roll < 0.7:
        data.extend(rng.randrange(256) for _ in range(rng.randint(1, 16)))
    elif roll < 0.85 and len(data) >= 16:
        offset = rng.choice([4, 12])
        struct.pack_into("<I", data, offset, rng.choice([0, 1, len(data), 1 << 26, 1 << 31]))
    else:
        at = rng.randrange(len(data) + 1)
        data[at:at] = bytes(rng.randint(1, 8))
    if rng.random() < 0.5:
        _fix_body_length(data)
    return bytes(data)


def _fix_body_length(data: bytearray) -> None:
    """Make the header's body length agree with the bytes present, when it can.

    Without this most length-changing mutations stop at the whole-message check
    and never reach the field and body decoders.
    """
    if len(data) < 16 or data[0] not in (dbus_wire.LITTLE_ENDIAN, dbus_wire.BIG_ENDIAN):
        return
    order = "<" if data[0] == dbus_wire.LITTLE_ENDIAN else ">"
    (fields_length,) = struct.unpack_from(order + "I", data, 12)
    body_length = len(data) - ((16 + fields_length + 7) & ~7)
    if 0 <= body_length <= 0xFFFFFFFF:
        struct.pack_into(order + "I", data, 4, body_length)


def test_seeded_mutations_only_ever_raise_the_wire_error() -> None:
    rng = random.Random(FUZZ_SEED + 1)
    seeds: list[bytes] = []
    for _ in range(40):
        signature, values = _random_body(rng)
        little = rng.random() < 0.5
        body = dbus_wire._marshal(signature, values, little=little)
        fields = _reply_fields(signature) + [(dbus_wire.FIELD_SENDER, Variant("s", ":1.5"))]
        seeds.append(_raw_message(fields, body, little=little))
    decoded = refused = 0
    for iteration in range(4000):
        raw = _mutate(rng, rng.choice(seeds))
        try:
            dbus_wire.decode_message(raw)
        except DBusWireError as exc:
            assert exception_chain(exc) == [exc], iteration
            refused += 1
        except Exception as exc:  # pragma: no cover - the assertion names the escape
            raise AssertionError(f"iteration {iteration} raised {type(exc).__name__}") from exc
        else:
            decoded += 1
    assert refused and decoded


def test_seeded_garbage_bodies_only_ever_raise_the_wire_error() -> None:
    rng = random.Random(FUZZ_SEED + 2)
    for iteration in range(2000):
        signature = "".join(_random_type(rng) for _ in range(rng.randint(1, 3)))
        data = bytes(rng.randrange(256) for _ in range(rng.randint(0, 48)))
        try:
            dbus_wire.unmarshal_body(signature, data, little=rng.random() < 0.5)
        except DBusWireError as exc:
            assert exception_chain(exc) == [exc], iteration
        except Exception as exc:  # pragma: no cover - the assertion names the escape
            raise AssertionError(f"iteration {iteration} raised {type(exc).__name__}") from exc
        prefix = bytes(rng.randrange(256) for _ in range(16))
        try:
            dbus_wire.message_size(prefix)
        except DBusWireError:
            pass
