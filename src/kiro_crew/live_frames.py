"""The binary live-frame wire shape every live view sends to the owner websocket.

One frame is ONE websocket binary message: a 4-byte big-endian header length, a
UTF-8 JSON header, then the JPEG bytes. The header always names its ``type`` (the
view the frame is for), the slot (``session_key``), the stream it came from
(``stream``), its sequence number within that stream (``seq``) and the JPEG's
pixel size (``w``, ``h``); a view adds its own fields after those.

This module owns the codec and the common header so every live view shares one
definition; the browser card's relay re-exports it from
``browser_harness.screencast``. It imports nothing from the dashboard or from any
view, and it has no I/O.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Mapping
from typing import Any

#: Big-endian header-length prefix: ``>I``, four bytes.
_HEADER_LEN = struct.Struct(">I")

#: Longest JSON header the decoder accepts; a real one is under 200 bytes.
MAX_HEADER_BYTES = 64 * 1024

#: Longest wait for a card's ack of one frame before the frame counts as late, so a
#: card that stopped acking slows its stream instead of freezing it. Every live view
#: waits this long.
CARD_ACK_TIMEOUT_S = 2.0


def encode_frame(header: Mapping[str, Any], jpeg: bytes) -> bytes:
    """The owner-websocket binary message: 4-byte header length, JSON header, JPEG."""
    head = json.dumps(dict(header), separators=(",", ":")).encode("utf-8")
    return _HEADER_LEN.pack(len(head)) + head + jpeg


def decode_frame(blob: bytes) -> tuple[dict[str, Any], bytes]:
    """Split a binary frame message back into its header and JPEG bytes.

    Raises ``ValueError`` on a short, oversized or non-object header: the card's
    decoder and the tests share this one definition of the wire shape.
    """
    if len(blob) < _HEADER_LEN.size:
        raise ValueError("frame shorter than its length prefix")
    (length,) = _HEADER_LEN.unpack_from(blob, 0)
    if length > MAX_HEADER_BYTES or len(blob) < _HEADER_LEN.size + length:
        raise ValueError("frame header length out of range")
    start = _HEADER_LEN.size
    header = json.loads(blob[start : start + length].decode("utf-8"))
    if not isinstance(header, dict):
        raise ValueError("frame header is not a JSON object")
    return header, blob[start + length :]


def frame_header(
    frame_type: str,
    session_key: str,
    stream: str,
    seq: int,
    width: int,
    height: int,
    **fields: Any,
) -> dict[str, Any]:
    """The common header fields, in wire order, followed by the view's own ``fields``.

    ``stream`` names the stream the frame came from. ``seq`` restarts at 1 with
    every stream, so a card scopes its once-per-frame ack to ``(stream, seq)``
    and never holds a new stream's frames behind an old stream's high-water mark.
    """
    return {
        "type": frame_type,
        "session_key": session_key,
        "stream": stream,
        "seq": seq,
        "w": width,
        "h": height,
        **fields,
    }


__all__ = [
    "CARD_ACK_TIMEOUT_S",
    "MAX_HEADER_BYTES",
    "decode_frame",
    "encode_frame",
    "frame_header",
]
