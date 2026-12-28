"""The MIME type ``/api/file-diff/blob`` serves one raw side of a ``media`` diff under.

Each side is judged by its own first bytes (``formats.detect_kind`` and the magic
below), never by the file name or by the other side: a PNG replaced by a PDF is two
sides of two types. A side whose bytes no rule here recognizes is served as
``application/octet-stream``, which the route sends with ``nosniff``, so the browser
renders nothing it could not name.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.dashboard.file_diff import formats, safe_open
from kiro_crew.dashboard.file_diff.formats_stream import HEAD_BYTES

#: Re-exported from ``formats_stream``: the one window the summary's kind sniff
#: reads too (``engine._head_bytes``), so the blob route never judges a side
#: on less than the summary did.
OCTET_STREAM = "application/octet-stream"

_IMAGE_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"\x00\x00\x01\x00", "image/vnd.microsoft.icon"),
    (b"BM", "image/bmp"),
)


def _iso_media(kind: str, head: bytes) -> str:
    """The type of an ISO media (``ftyp``) side of *kind*, from its major brand."""
    brand = head[8:12]
    if kind == "image":
        return "image/avif"
    if brand == b"qt  ":
        return "video/quicktime"
    if brand.startswith(b"3g2"):
        return f"{kind}/3gpp2"
    if brand.startswith(b"3g"):
        return f"{kind}/3gpp"
    return f"{kind}/mp4"


#: The type of an ID3-tagged side whose tag fills the sniff window, from the name's ending:
#: the first frame is out of reach. Any other name, or one with no dot, is MPEG audio.
_TAG_FILLS_WINDOW = {"aac": "audio/aac", "flac": "audio/flac"}


def _audio_frame(name: str, head: bytes) -> str:
    """``audio/aac`` for an ADTS stream, ``audio/mpeg`` for MPEG audio, from its first frame.

    An ID3v2 tag at the start is skipped by its own size (four 7-bit bytes, plus the
    10-byte footer its flags announce). When the tag fills the window, the name's
    ending (``.aac``, ``.flac``, else MPEG) decides.
    """
    at = 0
    if head.startswith(b"ID3") and len(head) >= 10:
        at = 10 + sum((b & 0x7F) << (7 * (3 - i)) for i, b in enumerate(head[6:10]))
        at += 10 if head[5] & 0x10 else 0  # the v2.4 footer flag
    elif head.startswith(b"ID3"):
        return OCTET_STREAM
    if head[at : at + 4] == b"fLaC":
        return "audio/flac"
    frame = head[at : at + 2]
    if len(frame) < 2:
        if at:
            _, dot, ending = name.lower().rpartition(".")
            return _TAG_FILLS_WINDOW.get(ending, "audio/mpeg") if dot else "audio/mpeg"
        return OCTET_STREAM
    if frame[0] == 0xFF and frame[1] & 0xF6 == 0xF0:
        return "audio/aac"
    if frame[0] == 0xFF and frame[1] & 0xE0 == 0xE0:
        return "audio/mpeg"
    return "audio/mpeg" if head.startswith(b"ID3") else OCTET_STREAM


def media_mime(name: str, head: bytes) -> str:
    """The MIME type of a side whose file is called *name* and opens with *head*."""
    kind = formats.detect_kind(name, head)
    if kind == "svg":
        return "image/svg+xml"
    if kind == "pdf":
        return "application/pdf"
    if kind not in ("image", "audio", "video"):
        return OCTET_STREAM
    if head[4:8] == b"ftyp":
        return _iso_media(kind, head)
    if kind == "image":
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            return "image/webp"
        return next((mime for magic, mime in _IMAGE_MAGIC if head.startswith(magic)), OCTET_STREAM)
    if head.startswith(b"\x1a\x45\xdf\xa3"):  # Matroska; WebM names its doctype early
        return f"{kind}/webm" if b"webm" in head[:64] else f"{kind}/x-matroska"
    if head.startswith(b"OggS"):
        return f"{kind}/ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head.startswith(b"fLaC"):
        return "audio/flac"
    return _audio_frame(name, head)


def file_mime(raw: Path, name: str) -> str | None:
    """:func:`media_mime` of the side file *raw*, read through the no-follow open; None when gone."""
    try:
        with safe_open.open_read(raw) as fh:
            head = fh.read(HEAD_BYTES)
    except OSError:
        return None
    return media_mime(name, head)


__all__ = ["HEAD_BYTES", "OCTET_STREAM", "file_mime", "media_mime"]
