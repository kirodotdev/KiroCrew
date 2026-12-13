"""D-Bus message marshalling: the wire format of the D-Bus Specification in plain bytes.

Pure functions over ``bytes`` with no I/O, so the codec runs and is tested the same
way on every OS. The decoder reads the whole type system in both byte orders,
because a reply from any local application can carry any type. The encoder writes
little-endian only, which the specification lets a sender choose.

Every length in a message comes from its sender and is untrusted:

- :func:`message_size` checks the 16-byte fixed header against the message and
  array caps, so a reader learns the whole size before it reads the rest;
- every count and offset is checked against the bytes actually present before it
  is used, so nothing past the buffer is read and no list is pre-sized from a
  claimed length;
- a signature may nest at most 32 arrays and 32 structs (a dict entry is not a
  struct, and as only an array holds one, the array limit bounds it), and a value
  at most 64 containers in total, dict entries and variants included, so a hostile
  peer cannot recurse the decoder into a ``RecursionError``;
- a reader may cap how many elements one message builds (``max_elements``), and
  read the header alone (:func:`decode_header`) before it decides to decode the
  body, so a small message of millions of tiny values cannot cost gigabytes.

A malformed message raises :class:`DBusWireError` and nothing else. In either
direction the error quotes no value and chains no other exception: a body can carry
what an application shows on screen, a call's arguments what a person typed, and a
codec error holds the bytes or text it failed on.

The two directions check names differently. The encoder refuses any interface,
member, error or bus name outside the specification's grammar or over 255
characters. The decoder checks header-field types, required fields, signatures,
object paths and UTF-8, but returns the names it reads as they are, so a reader
that acts on one validates it first.

Sources: D-Bus Specification, "Message Protocol" (Type System, Marshaling, Message
Format, Valid Names).
"""

from __future__ import annotations

import string
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

LITTLE_ENDIAN = 0x6C
BIG_ENDIAN = 0x42
PROTOCOL_VERSION = 1
#: Separates the elements of a D-Bus object path. An object path is a protocol
#: name, not a file path, so it is the same on every OS.
OBJECT_PATH_SEPARATOR = "/"

METHOD_CALL = 1
METHOD_RETURN = 2
ERROR = 3
SIGNAL = 4

FLAG_NO_AUTO_START = 0x2

FIELD_PATH = 1
FIELD_INTERFACE = 2
FIELD_MEMBER = 3
FIELD_ERROR_NAME = 4
FIELD_REPLY_SERIAL = 5
FIELD_DESTINATION = 6
FIELD_SENDER = 7
FIELD_SIGNATURE = 8
FIELD_UNIX_FDS = 9

#: The fixed header: endian, type, flags, version, body length, serial, and the
#: byte length of the header-field array, which is what sizes the rest.
HEADER_FIXED_SIZE = 16
MAX_MESSAGE_SIZE = 1 << 27
MAX_ARRAY_SIZE = 1 << 26
MAX_SIGNATURE_LENGTH = 255
MAX_ARRAY_DEPTH = 32
MAX_STRUCT_DEPTH = 32
#: Containers a VALUE may nest: arrays, structs, dict entries and variants. A
#: variant carries its own signature, so the per-signature limits alone would let
#: variants nest without bound; libdbus caps the total at twice the per-kind
#: limit, and so does this.
MAX_TOTAL_DEPTH = MAX_ARRAY_DEPTH + MAX_STRUCT_DEPTH

#: The longest bus, interface, member or error name the specification allows.
MAX_NAME_LENGTH = 255

_BASIC_CODES = frozenset("ybnqiuxtdsogh")
_ALIGNMENT = {
    "y": 1,
    "b": 4,
    "n": 2,
    "q": 2,
    "i": 4,
    "u": 4,
    "x": 8,
    "t": 8,
    "d": 8,
    "s": 4,
    "o": 4,
    "g": 1,
    "h": 4,
    "a": 4,
    "(": 8,
    "{": 8,
    "v": 1,
}
#: ``struct`` codes of the fixed-size types, which an array of them unpacks in one call.
_FIXED_FORMATS = {
    "y": "B",
    "b": "I",
    "n": "h",
    "q": "H",
    "i": "i",
    "u": "I",
    "x": "q",
    "t": "Q",
    "d": "d",
    "h": "I",
}
_FIXED_SIZES = {"y": 1, "b": 4, "n": 2, "q": 2, "i": 4, "u": 4, "x": 8, "t": 8, "d": 8, "h": 4}
_INTEGER_RANGES = {
    "y": (0, 0xFF),
    "n": (-(1 << 15), (1 << 15) - 1),
    "q": (0, 0xFFFF),
    "i": (-(1 << 31), (1 << 31) - 1),
    "u": (0, 0xFFFFFFFF),
    "x": (-(1 << 63), (1 << 63) - 1),
    "t": (0, (1 << 64) - 1),
}
_U32_MAX = 0xFFFFFFFF
_KNOWN_TYPES = frozenset({METHOD_CALL, METHOD_RETURN, ERROR, SIGNAL})
_FIELD_SIGNATURES = {
    FIELD_PATH: "o",
    FIELD_INTERFACE: "s",
    FIELD_MEMBER: "s",
    FIELD_ERROR_NAME: "s",
    FIELD_REPLY_SERIAL: "u",
    FIELD_DESTINATION: "s",
    FIELD_SENDER: "s",
    FIELD_SIGNATURE: "g",
    FIELD_UNIX_FDS: "u",
}
_REQUIRED_FIELDS = {
    METHOD_CALL: (FIELD_PATH, FIELD_MEMBER),
    METHOD_RETURN: (FIELD_REPLY_SERIAL,),
    ERROR: (FIELD_ERROR_NAME, FIELD_REPLY_SERIAL),
    SIGNAL: (FIELD_PATH, FIELD_INTERFACE, FIELD_MEMBER),
}
#: The header is itself a struct of this signature, which lets one writer and one
#: reader handle both the header and the body.
_HEADER_SIGNATURE = "yyyyuua(yv)"
_NAME_CHARS = frozenset(string.ascii_letters + string.digits + "_")
_BUS_NAME_CHARS = _NAME_CHARS | {"-"}

# A parsed type is a small tuple: ("u",) for a basic type or a variant,
# ("a", element) for an array, ("(", (field, ...)) for a struct, and
# ("{", key, value) for a dict entry, which appears only as an array element.
_Type = tuple[Any, ...]
#: ``a(yv)``, the header-field array, already parsed.
_HEADER_FIELDS_TYPE: _Type = ("a", ("(", (("y",), ("v",))))


class DBusWireError(ValueError):
    """Bytes or a value that cannot be decoded or encoded as D-Bus.

    The text names what was wrong and never quotes body bytes.
    """


class DBusBudgetError(DBusWireError):
    """A value holds more elements than the decoder was allowed to build.

    The bytes may be well formed; a peer that answers with millions of tiny
    values costs memory and time out of all proportion to its size, so the
    decoder stops counting at the budget instead.
    """


@dataclass(frozen=True)
class Variant:
    """A ``v`` value: one complete type's signature and a value of that type."""

    signature: str
    value: Any


@dataclass(frozen=True)
class Message:
    """One D-Bus message: the header fields that are set, and the decoded body."""

    type: int
    serial: int
    flags: int = 0
    path: str = ""
    interface: str = ""
    member: str = ""
    error_name: str = ""
    reply_serial: int = 0
    destination: str = ""
    sender: str = ""
    signature: str = ""
    body: tuple[Any, ...] = ()


# ---------------------------------------------------------------------------
# Signatures, object paths and names
# ---------------------------------------------------------------------------


def _parse_one(signature: str, index: int, arrays: int, structs: int) -> tuple[_Type, int]:
    """Parse one complete type starting at ``index``; return it and the index after it."""
    if index >= len(signature):
        raise DBusWireError("the signature ends inside a type")
    code = signature[index]
    if code in _BASIC_CODES or code == "v":
        return (code,), index + 1
    if code == "a":
        arrays += 1
        if arrays > MAX_ARRAY_DEPTH:
            raise DBusWireError("the signature nests more than 32 arrays")
        if index + 1 < len(signature) and signature[index + 1] == "{":
            # A dict entry is not one of the 32 parentheses. It exists only as an
            # array's element, so the array limit above already bounds its nesting.
            key_at = index + 2
            if key_at >= len(signature) or signature[key_at] not in _BASIC_CODES:
                raise DBusWireError("a dict entry key must be a basic type")
            value, end = _parse_one(signature, key_at + 1, arrays, structs)
            if end >= len(signature) or signature[end] != "}":
                raise DBusWireError("a dict entry must hold exactly a key and a value")
            return ("a", ("{", (signature[key_at],), value)), end + 1
        element, end = _parse_one(signature, index + 1, arrays, structs)
        return ("a", element), end
    if code == "(":
        structs += 1
        if structs > MAX_STRUCT_DEPTH:
            raise DBusWireError("the signature nests more than 32 structs")
        fields: list[_Type] = []
        at = index + 1
        while True:
            if at >= len(signature):
                raise DBusWireError("the signature has a struct that is never closed")
            if signature[at] == ")":
                break
            field, at = _parse_one(signature, at, arrays, structs)
            fields.append(field)
        if not fields:
            raise DBusWireError("the signature has an empty struct")
        return ("(", tuple(fields)), at + 1
    if code == "{":
        raise DBusWireError("the signature has a dict entry outside an array")
    if code in ")}":
        raise DBusWireError("the signature closes a container it never opened")
    raise DBusWireError("the signature holds an unknown type code")


def _parse_signature(signature: str) -> list[tuple[_Type, int, int]]:
    """Parse a whole signature into (type, start, end) for each complete type."""
    if not isinstance(signature, str):
        raise DBusWireError("a signature must be a string")
    if not signature.isascii():
        raise DBusWireError("a signature must be ASCII")
    if len(signature) > MAX_SIGNATURE_LENGTH:
        raise DBusWireError("the signature is longer than 255 bytes")
    parsed: list[tuple[_Type, int, int]] = []
    at = 0
    while at < len(signature):
        parsed_type, end = _parse_one(signature, at, 0, 0)
        parsed.append((parsed_type, at, end))
        at = end
    return parsed


def validate_signature(signature: str) -> None:
    """Raise :class:`DBusWireError` unless ``signature`` is a valid D-Bus signature."""
    _parse_signature(signature)


def _single_type(signature: str) -> _Type:
    parsed = _parse_signature(signature)
    if len(parsed) != 1:
        raise DBusWireError("a variant signature must be exactly one complete type")
    return parsed[0][0]


def validate_object_path(path: str) -> None:
    """Raise unless ``path`` is ``/`` or ``/``-separated elements of ``[A-Za-z0-9_]``."""
    sep = OBJECT_PATH_SEPARATOR
    if not isinstance(path, str) or not path.startswith(sep):
        raise DBusWireError("an object path must start with '/'")
    if path == sep:
        return
    if path.endswith(sep):
        raise DBusWireError("an object path must not end with '/'")
    for element in path[1:].split(sep):
        if not element:
            raise DBusWireError("an object path must not hold an empty element")
        for char in element:
            if char not in _NAME_CHARS:
                raise DBusWireError("an object path element may hold only [A-Za-z0-9_]")


def _check_dotted(name: str, what: str, chars: frozenset[str], *, digit_first: bool) -> None:
    elements = name.split(".")
    if len(elements) < 2:
        raise DBusWireError(f"{what} needs at least two '.'-separated elements")
    for element in elements:
        if not element:
            raise DBusWireError(f"{what} must not hold an empty element")
        if not digit_first and element[0].isdigit():
            raise DBusWireError(f"{what} has an element that starts with a digit")
        for char in element:
            if char not in chars:
                raise DBusWireError(f"{what} holds a character it may not hold")


def _check_length(name: str, what: str) -> None:
    if not isinstance(name, str) or not name:
        raise DBusWireError(f"{what} must be a non-empty string")
    if len(name) > MAX_NAME_LENGTH:
        raise DBusWireError(f"{what} is longer than 255 characters")


def validate_interface_name(name: str) -> None:
    """Raise unless ``name`` is a valid interface name (and so a valid error name)."""
    _check_length(name, "an interface name")
    _check_dotted(name, "an interface name", _NAME_CHARS, digit_first=False)


def validate_error_name(name: str) -> None:
    """Raise unless ``name`` is a valid error name; the grammar is the interface one."""
    _check_length(name, "an error name")
    _check_dotted(name, "an error name", _NAME_CHARS, digit_first=False)


def validate_member_name(name: str) -> None:
    """Raise unless ``name`` is a valid method or signal name."""
    _check_length(name, "a member name")
    if name[0].isdigit():
        raise DBusWireError("a member name must not start with a digit")
    for char in name:
        if char not in _NAME_CHARS:
            raise DBusWireError("a member name may hold only [A-Za-z0-9_]")


def validate_bus_name(name: str) -> None:
    """Raise unless ``name`` is a valid unique (``:1.42``) or well-known bus name."""
    _check_length(name, "a bus name")
    if name.startswith(":"):
        _check_dotted(name[1:], "a unique bus name", _BUS_NAME_CHARS, digit_first=True)
    else:
        _check_dotted(name, "a bus name", _BUS_NAME_CHARS, digit_first=False)


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


class _Writer:
    """Appends marshalled values to one buffer, aligned from its offset 0."""

    def __init__(self, *, little: bool) -> None:
        self.buf = bytearray()
        self.order = "<" if little else ">"

    def pad(self, alignment: int) -> None:
        remainder = len(self.buf) % alignment
        if remainder:
            self.buf.extend(bytes(alignment - remainder))

    def pack(self, fmt: str, value: Any) -> None:
        self.buf.extend(struct.pack(self.order + fmt, value))

    def write(self, parsed: _Type, value: Any, depth: int) -> None:
        code = parsed[0]
        if code in _INTEGER_RANGES:
            self._write_integer(code, value)
        elif code == "b":
            if not isinstance(value, int) or value not in (0, 1):
                raise DBusWireError("a boolean value must be True, False, 0 or 1")
            self.pad(4)
            self.pack("I", int(value))
        elif code == "d":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise DBusWireError("a double value must be a number")
            self.pad(8)
            self.pack("d", float(value))
        elif code in "so":
            if code == "o":
                validate_object_path(value)
            self._write_string(value)
        elif code == "g":
            validate_signature(value)
            raw = value.encode("ascii")
            self.buf.append(len(raw))
            self.buf.extend(raw)
            self.buf.append(0)
        elif code == "h":
            raise DBusWireError("this encoder does not send unix file descriptors")
        elif code == "v":
            self._write_variant(value, depth + 1)
        elif code == "a":
            self._write_array(parsed[1], value, depth + 1)
        else:
            self._write_struct(parsed[1], value, depth + 1)

    def _write_integer(self, code: str, value: Any) -> None:
        if isinstance(value, bool) or not isinstance(value, int):
            raise DBusWireError("an integer type takes an int")
        low, high = _INTEGER_RANGES[code]
        if not low <= value <= high:
            raise DBusWireError("an integer is out of range for its type")
        self.pad(_ALIGNMENT[code])
        self.pack(_FIXED_FORMATS[code], value)

    def _write_string(self, value: Any) -> None:
        if not isinstance(value, str):
            raise DBusWireError("a string type takes a str")
        if "\0" in value:
            raise DBusWireError("a string must not hold a NUL character")
        try:
            raw: bytes | None = value.encode("utf-8")
        except UnicodeEncodeError:
            raw = None
        if raw is None:
            # Raised outside the handler so no UnicodeEncodeError is chained: its
            # ``object`` is the whole string, and a caller's string can be typed text.
            raise DBusWireError("a string must be encodable as UTF-8")
        self.pad(4)
        self.pack("I", len(raw))
        self.buf.extend(raw)
        self.buf.append(0)

    def _write_variant(self, value: Any, depth: int) -> None:
        if depth > MAX_TOTAL_DEPTH:
            raise DBusWireError("the value nests more than 64 containers")
        if not isinstance(value, Variant):
            raise DBusWireError("a variant takes a Variant")
        inner = _single_type(value.signature)
        self.write(("g",), value.signature, depth)
        self.write(inner, value.value, depth)

    def _write_array(self, element: _Type, value: Any, depth: int) -> None:
        if depth > MAX_TOTAL_DEPTH:
            raise DBusWireError("the value nests more than 64 containers")
        self.pad(4)
        length_at = len(self.buf)
        self.buf.extend(bytes(4))
        self.pad(_ALIGNMENT[element[0]])
        start = len(self.buf)
        if element[0] == "y":
            if not isinstance(value, (bytes, bytearray, memoryview)):
                raise DBusWireError("an 'ay' array takes bytes")
            self.buf.extend(value)
        elif element[0] == "{":
            if not isinstance(value, Mapping):
                raise DBusWireError("a dict array takes a mapping")
            entry_depth = depth + 1
            if value and entry_depth > MAX_TOTAL_DEPTH:
                raise DBusWireError("the value nests more than 64 containers")
            for key, item in value.items():
                self.pad(8)
                self.write(element[1], key, entry_depth)
                self.write(element[2], item, entry_depth)
        else:
            if not isinstance(value, (list, tuple)):
                raise DBusWireError("an array takes a list or a tuple")
            for item in value:
                self.write(element, item, depth)
        size = len(self.buf) - start
        if size > MAX_ARRAY_SIZE:
            raise DBusWireError("an array is larger than 64 MiB")
        struct.pack_into(self.order + "I", self.buf, length_at, size)

    def _write_struct(self, fields: tuple[_Type, ...], value: Any, depth: int) -> None:
        if depth > MAX_TOTAL_DEPTH:
            raise DBusWireError("the value nests more than 64 containers")
        if not isinstance(value, (list, tuple)) or len(value) != len(fields):
            raise DBusWireError("a struct takes a tuple with one item per field")
        self.pad(8)
        for field, item in zip(fields, value):
            self.write(field, item, depth)


def _marshal(signature: str, values: Sequence[Any], *, little: bool) -> bytes:
    parsed = _parse_signature(signature)
    if not isinstance(values, (list, tuple)):
        raise DBusWireError("the values must be a list or a tuple")
    if len(values) != len(parsed):
        raise DBusWireError("the number of values does not match the signature")
    writer = _Writer(little=little)
    for (parsed_type, _, _), value in zip(parsed, values):
        writer.write(parsed_type, value, 0)
    if len(writer.buf) > MAX_MESSAGE_SIZE:
        raise DBusWireError("the body is larger than a message may be")
    return bytes(writer.buf)


def marshal_body(signature: str, values: Sequence[Any]) -> bytes:
    """Marshal ``values`` as ``signature`` little-endian, aligned from offset 0.

    ``v`` takes a :class:`Variant`, ``a{..}`` a mapping, ``ay`` bytes, other arrays a
    list or tuple, and a struct a tuple. ``h`` is refused: no fd is ever sent.
    """
    return _marshal(signature, values, little=True)


def _check_u32(value: Any, what: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _U32_MAX:
        raise DBusWireError(f"{what} must be an unsigned 32-bit integer")


def encode_message(msg: Message) -> bytes:
    """Encode one message, little-endian, writing only the header fields that are set."""
    if msg.type not in _KNOWN_TYPES:
        raise DBusWireError("the message type is not one this encoder writes")
    _check_u32(msg.serial, "the serial")
    if msg.serial == 0:
        raise DBusWireError("the serial must not be zero")
    if isinstance(msg.flags, bool) or not isinstance(msg.flags, int) or not 0 <= msg.flags <= 0xFF:
        raise DBusWireError("the flags must fit one byte")
    _check_u32(msg.reply_serial, "the reply serial")
    present = {
        FIELD_PATH: bool(msg.path),
        FIELD_INTERFACE: bool(msg.interface),
        FIELD_MEMBER: bool(msg.member),
        FIELD_ERROR_NAME: bool(msg.error_name),
        FIELD_REPLY_SERIAL: bool(msg.reply_serial),
    }
    for field in _REQUIRED_FIELDS[msg.type]:
        if not present[field]:
            raise DBusWireError("the message lacks a header field its type requires")
    fields: list[tuple[int, Variant]] = []
    if msg.path:
        validate_object_path(msg.path)
        fields.append((FIELD_PATH, Variant("o", msg.path)))
    if msg.interface:
        validate_interface_name(msg.interface)
        fields.append((FIELD_INTERFACE, Variant("s", msg.interface)))
    if msg.member:
        validate_member_name(msg.member)
        fields.append((FIELD_MEMBER, Variant("s", msg.member)))
    if msg.error_name:
        validate_error_name(msg.error_name)
        fields.append((FIELD_ERROR_NAME, Variant("s", msg.error_name)))
    if msg.reply_serial:
        fields.append((FIELD_REPLY_SERIAL, Variant("u", msg.reply_serial)))
    if msg.destination:
        validate_bus_name(msg.destination)
        fields.append((FIELD_DESTINATION, Variant("s", msg.destination)))
    if msg.sender:
        validate_bus_name(msg.sender)
        fields.append((FIELD_SENDER, Variant("s", msg.sender)))
    if msg.signature:
        fields.append((FIELD_SIGNATURE, Variant("g", msg.signature)))
    body = marshal_body(msg.signature, msg.body)
    header = marshal_body(
        _HEADER_SIGNATURE,
        (LITTLE_ENDIAN, msg.type, msg.flags, PROTOCOL_VERSION, len(body), msg.serial, fields),
    )
    padding = bytes(_align8(len(header)) - len(header))
    if len(header) + len(padding) + len(body) > MAX_MESSAGE_SIZE:
        raise DBusWireError("the message is larger than 128 MiB")
    return header + padding + body


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------


def _align8(value: int) -> int:
    return (value + 7) & ~7


class _Reader:
    """Reads marshalled values from ``data[pos:end]``; alignment is from ``data[0]``.

    ``left`` is how many more elements may be built, or ``None`` for no limit. A
    value counts one, and a fixed-size array counts one per element.
    """

    __slots__ = ("data", "pos", "end", "order", "left")

    def __init__(
        self, data: bytes, pos: int, end: int, *, little: bool, budget: int | None = None
    ) -> None:
        self.data = data
        self.pos = pos
        self.end = end
        self.order = "<" if little else ">"
        self.left = budget

    def spend(self, count: int) -> None:
        if self.left is None:
            return
        self.left -= count
        if self.left < 0:
            raise DBusBudgetError("the value holds more elements than this reader accepts")

    def align(self, alignment: int) -> None:
        target = (self.pos + alignment - 1) & ~(alignment - 1)
        if target > self.end:
            raise DBusWireError("the data ends inside alignment padding")
        if any(self.data[self.pos : target]):
            raise DBusWireError("alignment padding is not zero")
        self.pos = target

    def need(self, size: int) -> None:
        if size > self.end - self.pos:
            raise DBusWireError("the data ends before the value does")

    def fixed(self, code: str) -> Any:
        self.align(_ALIGNMENT[code])
        size = _FIXED_SIZES[code]
        self.need(size)
        (value,) = struct.unpack_from(self.order + _FIXED_FORMATS[code], self.data, self.pos)
        self.pos += size
        return value

    def text(self, length: int) -> str:
        """Read ``length`` bytes of UTF-8 and the NUL that must follow them."""
        self.need(length + 1)
        start = self.pos
        stop = start + length
        if self.data[stop] != 0:
            raise DBusWireError("a string is not NUL-terminated")
        raw = self.data[start:stop]
        if 0 in raw:
            raise DBusWireError("a string holds a NUL byte")
        try:
            decoded: str | None = raw.decode("utf-8")
        except UnicodeDecodeError:
            decoded = None
        if decoded is None:
            # Raised outside the handler so no UnicodeDecodeError is chained: its
            # ``object`` is the string's bytes, which can be what a window shows.
            raise DBusWireError("a string is not valid UTF-8")
        self.pos = stop + 1
        return decoded

    def signature_text(self) -> str:
        """Read a ``g`` value's text; the caller validates it as a signature."""
        self.need(1)
        length = self.data[self.pos]
        self.pos += 1
        value = self.text(length)
        if not value.isascii():
            raise DBusWireError("a signature must be ASCII")
        return value

    def read(self, parsed: _Type, depth: int) -> Any:
        self.spend(1)
        code = parsed[0]
        if code == "y":
            self.need(1)
            byte = self.data[self.pos]
            self.pos += 1
            return byte
        if code == "b":
            flag = self.fixed("b")
            if flag > 1:
                raise DBusWireError("a boolean is neither 0 nor 1")
            return flag == 1
        if code == "h":
            raise DBusWireError("the message carries a unix file descriptor, which is refused")
        if code in _FIXED_FORMATS:
            return self.fixed(code)
        if code in "so":
            text = self.text(self.fixed("u"))
            if code == "o":
                validate_object_path(text)
            return text
        if code == "g":
            signature = self.signature_text()
            validate_signature(signature)
            return signature
        depth += 1
        if depth > MAX_TOTAL_DEPTH:
            raise DBusWireError("the value nests more than 64 containers")
        if code == "v":
            inner_signature = self.signature_text()
            return Variant(inner_signature, self.read(_single_type(inner_signature), depth))
        if code == "a":
            return self._array(parsed[1], depth)
        self.align(8)
        return tuple(self.read(field, depth) for field in parsed[1])

    def _array(self, element: _Type, depth: int) -> Any:
        size = self.fixed("u")
        if size > MAX_ARRAY_SIZE:
            raise DBusWireError("an array is larger than 64 MiB")
        code = element[0]
        self.align(_ALIGNMENT[code])
        self.need(size)
        start = self.pos
        stop = start + size
        if code == "y":
            self.pos = stop
            return bytes(self.data[start:stop])
        if code == "h":
            raise DBusWireError("the message carries a unix file descriptor, which is refused")
        if code in _FIXED_FORMATS:
            return self._fixed_array(code, start, size)
        outer_end = self.end
        self.end = stop
        try:
            if code == "{":
                entry_depth = depth + 1
                if size and entry_depth > MAX_TOTAL_DEPTH:
                    raise DBusWireError("the value nests more than 64 containers")
                entries: dict[Any, Any] = {}
                while self.pos < stop:
                    self.align(8)
                    key = self.read(element[1], entry_depth)
                    entries[key] = self.read(element[2], entry_depth)
                return entries
            items: list[Any] = []
            while self.pos < stop:
                items.append(self.read(element, depth))
            return items
        finally:
            self.end = outer_end

    def _fixed_array(self, code: str, start: int, size: int) -> list[Any]:
        width = _FIXED_SIZES[code]
        if size % width:
            raise DBusWireError("an array length is not a whole number of elements")
        count = size // width
        self.spend(count)
        values = list(
            struct.unpack_from(f"{self.order}{count}{_FIXED_FORMATS[code]}", self.data, start)
        )
        self.pos = start + size
        if code == "b":
            if any(flag > 1 for flag in values):
                raise DBusWireError("a boolean is neither 0 nor 1")
            return [flag == 1 for flag in values]
        return values


def unmarshal_body(signature: str, data: bytes, *, little: bool) -> tuple[Any, ...]:
    """``data`` decoded as ``signature``: :func:`decode_body`'s values, with no element budget."""
    return decode_body(signature, data, little=little)[0]


def decode_body(
    signature: str, data: bytes, *, little: bool, max_elements: int | None = None
) -> tuple[tuple[Any, ...], int]:
    """A message body decoded as ``signature``, and how many elements it built.

    ``data`` starts at the body, which a message aligns to 8 bytes, so alignment
    counts from its first byte. Past ``max_elements`` this raises
    :class:`DBusBudgetError` before building more.
    """
    raw = bytes(data)
    reader = _Reader(raw, 0, len(raw), little=little, budget=max_elements)
    body = tuple(reader.read(parsed, 0) for parsed, _, _ in _parse_signature(signature))
    if reader.pos != len(raw):
        raise DBusWireError("the body does not match its signature")
    used = 0 if max_elements is None or reader.left is None else max_elements - reader.left
    return body, used


def _byte_order(endian: int) -> bool:
    if endian == LITTLE_ENDIAN:
        return True
    if endian == BIG_ENDIAN:
        return False
    raise DBusWireError("the message has an unknown byte-order mark")


def _fixed_lengths(prefix: bytes) -> tuple[int, int]:
    """``(body length, header length)`` of the message ``prefix`` starts, checked.

    The header length runs to the 8-byte boundary where the body starts.
    """
    if len(prefix) < HEADER_FIXED_SIZE:
        raise DBusWireError("a message header needs 16 bytes")
    order = "<" if _byte_order(prefix[0]) else ">"
    if prefix[3] != PROTOCOL_VERSION:
        raise DBusWireError("the message has a protocol version other than 1")
    body_length, _, fields_length = struct.unpack_from(order + "III", prefix, 4)
    if fields_length > MAX_ARRAY_SIZE:
        raise DBusWireError("the header fields are larger than 64 MiB")
    header = _align8(HEADER_FIXED_SIZE + fields_length)
    if header + body_length > MAX_MESSAGE_SIZE:
        raise DBusWireError("the message is larger than 128 MiB")
    return body_length, header


def message_size(prefix: bytes) -> int:
    """The whole size of the message whose first 16 bytes are ``prefix``.

    Raises on a bad byte-order mark, a protocol version other than 1, a header-field
    array over 64 MiB, or a total over 128 MiB, before any of the rest is read.
    """
    body_length, header = _fixed_lengths(prefix)
    return header + body_length


def header_length(prefix: bytes) -> int:
    """How many bytes of the message ``prefix`` starts come before its body."""
    return _fixed_lengths(prefix)[1]


def decode_header(data: bytes, *, max_elements: int | None = None) -> Message:
    """The header of one message, with an empty body.

    ``data`` is the message's first :func:`header_length` bytes, so a reader can
    decide from the header alone whether the body is worth decoding. The interface,
    member, error, destination and sender names come back unvalidated.
    """
    raw = bytes(data)
    body_length, header_end = _fixed_lengths(raw[:HEADER_FIXED_SIZE])
    if len(raw) != header_end:
        raise DBusWireError("the data is not exactly one message header")
    little = _byte_order(raw[0])
    order = "<" if little else ">"
    _, msg_type, flags, _, _, serial, _ = struct.unpack_from(order + "BBBBIII", raw, 0)
    if msg_type == 0:
        raise DBusWireError("the message has the invalid type 0")
    if serial == 0:
        raise DBusWireError("the message has serial 0")
    reader = _Reader(raw, 12, header_end, little=little, budget=max_elements)
    field_entries = reader.read(_HEADER_FIELDS_TYPE, 0)
    reader.align(8)
    fields: dict[int, Any] = {}
    for code, variant in field_entries:
        if code == 0:
            raise DBusWireError("the message has header field code 0")
        expected = _FIELD_SIGNATURES.get(code)
        if expected is None:
            continue
        if code in fields:
            raise DBusWireError("the message repeats a header field")
        if variant.signature != expected:
            raise DBusWireError("a header field has the wrong type")
        fields[code] = variant.value
    if msg_type in _REQUIRED_FIELDS:
        for code in _REQUIRED_FIELDS[msg_type]:
            if not fields.get(code):
                raise DBusWireError("the message lacks a header field its type requires")
    if fields.get(FIELD_UNIX_FDS, 0) > 0:
        raise DBusWireError("the message carries unix file descriptors, which are refused")
    signature = fields.get(FIELD_SIGNATURE, "")
    if body_length and not signature:
        raise DBusWireError("the message has a body but no signature")
    return Message(
        type=msg_type,
        serial=serial,
        flags=flags,
        path=fields.get(FIELD_PATH, ""),
        interface=fields.get(FIELD_INTERFACE, ""),
        member=fields.get(FIELD_MEMBER, ""),
        error_name=fields.get(FIELD_ERROR_NAME, ""),
        reply_serial=fields.get(FIELD_REPLY_SERIAL, 0),
        destination=fields.get(FIELD_DESTINATION, ""),
        sender=fields.get(FIELD_SENDER, ""),
        signature=signature,
    )


def decode_message(data: bytes, *, max_elements: int | None = None) -> Message:
    """Decode exactly one whole message, in either byte order.

    ``max_elements`` bounds the body's element count (see :func:`decode_body`).
    """
    raw = bytes(data)
    size = message_size(raw[:HEADER_FIXED_SIZE])
    if len(raw) != size:
        raise DBusWireError("the data is not exactly one message")
    header_end = header_length(raw[:HEADER_FIXED_SIZE])
    head = decode_header(raw[:header_end])
    body, _ = decode_body(
        head.signature, raw[header_end:], little=raw[0] == LITTLE_ENDIAN, max_elements=max_elements
    )
    return replace(head, body=body)
