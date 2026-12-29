"""Every text string of a legacy PowerPoint (``.ppt``) deck, for the slide screen.

A ``.ppt`` is an OLE compound file whose ``PowerPoint Document`` stream is a
tree of records ([MS-PPT] 2.3.1 RecordHeader: a 16-bit version/instance word, a
16-bit type and a 32-bit length; version ``0xF`` marks a container whose
payload is more records). Slide text lives in ``TextCharsAtom`` (UTF-16LE) and
``TextBytesAtom`` (the low bytes of UTF-16 code units, so Latin-1) records, and
hyperlink targets and other names in ``CString`` atoms (UTF-16LE).

The caller is the browser-render gate (``dashboard/handlers/office_deck.py``):
before the deck's bytes go to the dashboard to be drawn, its text passes the
same credential and exfiltration-URL screens a rendered slide's text does. So
this reads EVERY such atom anywhere in the stream, including text the deck no
longer shows (an older edit kept by a fast save): screening more than is drawn
can only cost the user the pictures, never show them a secret.

An embedded object's storage ([MS-PPT] 2.10.34 ExOleObjStg) is not text the
renderer draws as text (it shows the object's preview picture), so it is passed
over, as ``kiro_crew.pptx_text`` passes over a ``.pptx``'s OLE parts.

The walk is iterative (nesting depth is the file's choice), every record must
fit inside its parent, and the total text is capped; a deck that breaks any of
these raises :class:`PptTextError` so the caller can refuse instead of
screening part of it.
"""

from __future__ import annotations

import io
import struct

_STREAM = "PowerPoint Document"
_TEXT_CHARS_ATOM = 0x0FA0
_TEXT_BYTES_ATOM = 0x0FA8
_CSTRING = 0x0FBA
_HEADER = struct.Struct("<HHI")


class PptTextError(ValueError):
    """The deck is not a readable ``.ppt``, or its text is over the budget."""


def _open_ole(data: bytes):  # type: ignore[no-untyped-def]
    import olefile  # a core dependency (setup.cfg); imported on use like the .msg reader

    from kiro_crew.knowledge.readers import _msg_ole

    if not olefile.isOleFile(data):
        raise PptTextError("not an OLE compound file")
    # The .msg reader's hardened opener: stops a stream at the FAT and skips
    # olefile's quadratic duplicate-sector scan.
    return _msg_ole(olefile, io.BytesIO(data))


def ppt_text(data: bytes, max_chars: int) -> str:
    """The deck's text atoms joined by newlines; raises :class:`PptTextError` on a bad deck.

    *max_chars* bounds the total: a deck with more text raises rather than
    returning a prefix, so nothing past the budget goes unscreened.
    """
    try:
        ole = _open_ole(data)
        try:
            if not ole.exists(_STREAM):
                raise PptTextError("no PowerPoint Document stream")
            if ole.get_size(_STREAM) > len(data):
                raise PptTextError("stream larger than the file")
            stream = ole.openstream(_STREAM).read()
        finally:
            ole.close()
    except PptTextError:
        raise
    except Exception as exc:  # noqa: BLE001 - olefile raises many types on a bad file
        raise PptTextError(f"unreadable compound file: {type(exc).__name__}") from exc

    parts: list[str] = []
    total = 0
    stack = [(0, len(stream))]
    while stack:
        pos, end = stack.pop()
        while pos < end:
            if end - pos < _HEADER.size:
                raise PptTextError("truncated record header")
            ver_inst, rec_type, rec_len = _HEADER.unpack_from(stream, pos)
            body = pos + _HEADER.size
            if rec_len > end - body:
                raise PptTextError("record overruns its parent")
            if ver_inst & 0x000F == 0x000F:
                stack.append((body, body + rec_len))
            elif rec_type in (_TEXT_CHARS_ATOM, _CSTRING):
                text = stream[body : body + rec_len].decode("utf-16-le", errors="replace")
                total += len(text)
                parts.append(text)
            elif rec_type == _TEXT_BYTES_ATOM:
                text = stream[body : body + rec_len].decode("latin-1")
                total += len(text)
                parts.append(text)
            if total > max_chars:
                raise PptTextError("text over the screening budget")
            pos = body + rec_len
    return "\n".join(parts)
