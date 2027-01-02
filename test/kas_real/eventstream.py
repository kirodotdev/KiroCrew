"""Encode AWS event-stream frames, the body the KAS engine reads a streamed reply from.

One frame is: total length (4 bytes, big-endian), headers length (4), a CRC32 of
those eight bytes (4), the headers, the payload, and a CRC32 of everything before
it (4). Each header here is a string header (value type 7): a one-byte name length,
the name, the type byte, a two-byte value length, the value.

``test_kas_real_offline.py`` decodes what this writes with botocore's own parser, so
a framing mistake goes red there and not only inside a real engine run.
"""

from __future__ import annotations

import json
import struct
import zlib
from typing import Any

#: The one header value type these frames use: a UTF-8 string.
STRING_HEADER_TYPE = 7


def _header(name: str, value: str) -> bytes:
    raw_name = name.encode("utf-8")
    raw_value = value.encode("utf-8")
    return (
        struct.pack("!B", len(raw_name))
        + raw_name
        + struct.pack("!BH", STRING_HEADER_TYPE, len(raw_value))
        + raw_value
    )


def frame(headers: dict[str, str], payload: bytes) -> bytes:
    """One event-stream message holding *headers* (all strings) and *payload*."""
    raw_headers = b"".join(_header(name, value) for name, value in headers.items())
    total = 12 + len(raw_headers) + len(payload) + 4
    lengths = struct.pack("!II", total, len(raw_headers))
    prelude = lengths + struct.pack("!I", zlib.crc32(lengths))
    body = prelude + raw_headers + payload
    return body + struct.pack("!I", zlib.crc32(body))


def event(event_type: str, payload: dict[str, Any]) -> bytes:
    """An ``event`` message of *event_type* whose payload is *payload* as JSON."""
    return frame(
        {
            ":message-type": "event",
            ":event-type": event_type,
            ":content-type": "application/json",
        },
        json.dumps(payload).encode("utf-8"),
    )


def stream(events: list[tuple[str, dict[str, Any]]]) -> bytes:
    """The whole body of one streamed reply: each ``(event type, payload)`` in order."""
    return b"".join(event(name, payload) for name, payload in events)
