"""Detect a file's kind and turn one side of a diff into comparable text.

Interface module: ``engine`` calls only the three functions below. Each
normalizer streams from ``src`` to ``dst`` so a side of any size is handled
without holding it in memory, and stops at ``deadline`` (a ``time.monotonic``
value) with ``reason="timeout"``. The normalizers themselves live in
``formats_stream`` (text, pretty, hex), ``formats_docs`` (notebook and workbook
cells, extracted document text) and ``formats_archive`` (listing).
"""

from __future__ import annotations

import logging
import os
import struct
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from kiro_crew.dashboard.file_diff.formats_archive import write_listing
from kiro_crew.dashboard.file_diff.formats_docs import write_extracted, write_notebook, write_sheet
from kiro_crew.dashboard.file_diff.formats_stream import (
    NormalizeStop,
    Sink,
    open_sink_file,
    write_csv_records,
    write_hex,
    write_pretty,
    write_text,
)

logger = logging.getLogger(__name__)

Kind = Literal[
    "text",
    "json",
    "notebook",
    "csv",
    "sheet",
    "office",
    "pdf",
    "image",
    "svg",
    "video",
    "audio",
    "archive",
    "binary",
]

#: ``text``: the bytes decoded as UTF-8 (replacement on error), universal newlines.
#: ``pretty``: structured text re-indented (JSON, JSONL, minified one-liners).
#: ``cells``: a notebook as one block per cell, or a CSV or a sheet (as CSV per
#: worksheet) with one record per line (``formats_stream.RecordEscaper``).
#: ``cells_outputs``: ``cells`` plus each notebook cell's outputs.
#: ``extracted``: the text a PDF or an Office document carries.
#: ``listing``: an archive's entries, one per line, sorted.
#: ``hex``: a hex dump, 16 bytes per line.
#: ``media``: no text; the viewer compares the raw sides visually.
View = Literal["text", "pretty", "cells", "cells_outputs", "extracted", "listing", "hex", "media"]


@dataclass(frozen=True)
class NormalizeResult:
    ok: bool
    #: Set when ``ok`` is False: ``timeout``, ``too_large``, ``unreadable`` or ``unsupported``.
    reason: str = ""


_VIEWS: dict[str, list[View]] = {
    "text": ["text"],
    "json": ["text", "pretty"],
    "notebook": ["cells", "cells_outputs", "text"],
    "csv": ["cells", "text"],
    "sheet": ["cells"],
    "office": ["extracted"],
    "pdf": ["extracted", "media"],
    "image": ["media"],
    "svg": ["media", "text"],
    "video": ["media"],
    "audio": ["media"],
    "archive": ["listing"],
    "binary": ["hex"],
}

_EXT_KIND: dict[str, Kind] = {
    ".json": "json",
    ".jsonl": "json",
    ".ndjson": "json",
    ".geojson": "json",
    ".ipynb": "notebook",
    ".csv": "csv",
    ".tsv": "csv",
    ".svg": "svg",
}
_SHEET_EXTS = (".xlsx", ".xlsm", ".xls")
_OPENDOCUMENT_EXTS = (".odt", ".odp", ".ods")
_OFFICE_EXTS = (".docx", ".pptx", ".doc", ".ppt", ".odt", ".odp", ".ods", ".rtf")
_TAR_EXTS = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
# A zip under one of these names is an archive whatever folders it holds.
_ZIP_ARCHIVE_EXTS = (".zip", ".jar", ".war", ".whl", ".apk")
# Parts every OOXML package carries beside its document parts, and the main
# part of a document or a deck.
_OPC_PARTS = frozenset({"[Content_Types].xml", "_rels/.rels"})
_OFFICE_MAIN_PARTS = frozenset({"word/document.xml", "ppt/presentation.xml"})
_AUDIO_EXTS = (".m4a", ".weba", ".oga", ".opus", ".aac")
_VIDEO_EXTS = (".ogv", ".mkv")
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
#: The largest ``ftyp`` box taken as one: a brand list is a few dozen bytes.
_FTYP_MAX_BYTES = 4096


def _is_ftyp(head: bytes) -> bool:
    """An ISO media ``ftyp`` box: its size field says it holds a major brand and a version.

    The four bytes at offset 4 can spell ``ftyp`` in text (``The ftype command``), where
    the size field reads as a number over a billion; a real box is a few dozen bytes.
    """
    return head[4:8] == b"ftyp" and 16 <= int.from_bytes(head[:4], "big") <= _FTYP_MAX_BYTES


def _image_kind(head: bytes) -> Kind | None:
    if head.startswith(
        (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"\x00\x00\x01\x00")
    ):
        return "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image"
    # An AVIF still shares the ISO media box with video; its brands tell them apart.
    # A writer may name ``mif1`` as the major brand and ``avif`` only as a compatible one,
    # so the compatible brands of the (bounded) ``ftyp`` box count too.
    if _is_ftyp(head):
        end = min(int.from_bytes(head[:4], "big"), len(head))
        brands = {head[8:12], *(head[i : i + 4] for i in range(16, end - 3, 4))}
        if brands & {b"avif", b"avis"}:
            return "image"
    # "BM" alone also opens ordinary text; a bitmap's header holds zero bytes.
    if head.startswith(b"BM") and len(head) >= 14 and b"\0" in head[2:14]:
        return "image"
    return None


def _media_kind(name: str, head: bytes) -> Kind | None:
    if _is_ftyp(head):
        return "audio" if head[8:11] == b"M4A" or name.endswith(_AUDIO_EXTS) else "video"
    if head.startswith(b"\x1a\x45\xdf\xa3"):  # Matroska / WebM
        return "audio" if name.endswith(_AUDIO_EXTS) else "video"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio"
    if head.startswith(b"OggS"):
        return "video" if name.endswith(_VIDEO_EXTS) else "audio"
    if head.startswith((b"fLaC", b"ID3")) or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio"
    return None


def _zip_member_names(head: bytes) -> list[str]:
    """The member names of the local file headers *head* holds, read in order from offset 0.

    Each header is stepped over by its own lengths, so bytes inside a member's
    data are never read as a name. A member written with a data descriptor has
    no size in its header, so the walk ends there: searching its data for the
    next header would read a nested zip's members as this one's.
    """
    names: list[str] = []
    pos = 0
    while head[pos : pos + 4] == b"PK\x03\x04" and pos + 30 <= len(head):
        (flags,) = struct.unpack_from("<H", head, pos + 6)
        size, _, name_len, extra_len = struct.unpack_from("<IIHH", head, pos + 18)
        name = head[pos + 30 : pos + 30 + name_len]
        if len(name) < name_len:
            break
        names.append(name.decode("utf-8", "replace"))
        if flags & 0x08 or size == 0xFFFFFFFF:
            break
        pos += 30 + name_len + extra_len + size
    return names


def _zip_kind(name: str, head: bytes) -> Kind:
    if name.endswith(_OPENDOCUMENT_EXTS):
        return "archive"  # no reader ships for OpenDocument, so its members are listed
    if name.endswith(_SHEET_EXTS):
        return "sheet"
    if name.endswith(_OFFICE_EXTS):
        return "office"
    if name.endswith(_ZIP_ARCHIVE_EXTS):
        return "archive"
    # No telling extension: an OOXML package is known by its parts. The first
    # local headers carry their names, and OOXML puts its parts early.
    names = _zip_member_names(head)
    package = any(n in _OPC_PARTS or n.startswith("docProps/") for n in names)
    if "xl/workbook.xml" in names or (package and any(n.startswith("xl/") for n in names)):
        return "sheet"
    if _OFFICE_MAIN_PARTS.intersection(names) or (
        package and any(n.startswith(("word/", "ppt/")) for n in names)
    ):
        return "office"
    return "archive"


def _skip_quoted(text: bytes, pos: int) -> int:
    """The offset after the quoted string that opens at *pos*, or the end of *text*."""
    end = text.find(text[pos : pos + 1], pos + 1)
    return len(text) if end < 0 else end + 1


def _doctype_end(text: bytes, pos: int) -> int:
    """The offset after the doctype whose body starts at *pos*, in one forward pass.

    A quoted string and the bracketed internal subset are skipped whole, and inside the
    subset a quoted string (an entity value may hold ``]`` or ``>``) and a comment too,
    so only an unquoted ``]`` ends the subset and an unbracketed ``>`` ends the doctype.
    """
    size = len(text)
    while pos < size:
        char = text[pos : pos + 1]
        if char == b">":
            return pos + 1
        if char in (b'"', b"'"):
            pos = _skip_quoted(text, pos)
        elif char == b"[":
            pos += 1
            while pos < size and text[pos : pos + 1] != b"]":
                if text[pos : pos + 1] in (b'"', b"'"):
                    pos = _skip_quoted(text, pos)
                elif text.startswith(b"<!--", pos):
                    end = text.find(b"-->", pos + 4)
                    pos = size if end < 0 else end + 3
                elif text.startswith(b"<?", pos):  # a processing instruction may hold ``]``
                    end = text.find(b"?>", pos + 2)
                    pos = size if end < 0 else end + 2
                else:
                    pos += 1
            pos += 1
        else:
            pos += 1
    return size


def _svg_root_at(text: bytes) -> int:
    """The offset of the root element of the XML prolog in *text*, or -1 when it is cut off.

    One pass: a declaration or processing instruction, a comment and a doctype (with
    its quoted strings and bracketed subset) each end at their first terminator, so no
    token is scanned twice and a head of many comments costs one step per byte.
    """
    pos, size = 0, len(text)
    while pos < size:
        if text[pos : pos + 1].isspace():
            pos += 1
        elif text.startswith(b"<?", pos):
            end = text.find(b"?>", pos + 2)
            pos = size if end < 0 else end + 2
        elif text.startswith(b"<!--", pos):
            end = text.find(b"-->", pos + 4)
            pos = size if end < 0 else end + 3
        elif text.startswith(b"<!doctype", pos):
            pos = _doctype_end(text, pos + 9)
        else:
            return pos
    return -1


def _is_svg(head: bytes) -> bool:
    """Whether *head* opens an SVG document: its root element is ``svg``.

    Only an XML declaration, processing instructions, comments and a doctype may come
    before it, so an XHTML page with an inline ``<svg>`` is not one.
    """
    start = head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1024].lower()
    root = _svg_root_at(start)
    if root < 0 or not start.startswith(b"<svg", root):
        return False
    after = start[root + 4 : root + 5]
    return after in (b">", b"/") or after.isspace()


def detect_kind(path: str, head: bytes) -> Kind:
    """The kind of the file at *path*, from its name and its first bytes.

    *head* should hold at least the first 512 bytes (a tar's ``ustar`` mark sits
    at offset 257). Magic bytes decide every binary format; the extension
    decides the text formats and breaks ties between zip-based ones.
    """
    name = os.path.basename(path).lower()
    ext = os.path.splitext(name)[1]
    image = _image_kind(head)
    if image:
        return image
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return _zip_kind(name, head)
    if head.startswith(_OLE_MAGIC):
        return "binary"  # a legacy .xls, .doc or .ppt: no reader ships for it, so its bytes
    if head[257:262] == b"ustar" or (
        name.endswith(_TAR_EXTS) and head.startswith((b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00"))
    ):
        return "archive"
    media = _media_kind(name, head)
    if media:
        return media
    if b"\0" in head:
        return "binary"
    if ext in _EXT_KIND:
        return _EXT_KIND[ext]
    if _is_svg(head):
        return "svg"
    return "text"


def available_views(kind: Kind) -> list[View]:
    """The views *kind* supports, the default first."""
    return list(_VIEWS.get(kind, ["text"]))


def _run(kind: Kind, view: View, src: Path, sink: Sink, deadline: float) -> None:
    if view == "text":
        write_text(src, sink)
    elif view == "cells" and kind == "csv":
        write_csv_records(src, sink)  # one record per line; the viewer lays out the cells
    elif view == "hex":
        write_hex(src, sink)
    elif view == "pretty" and kind == "json":
        write_pretty(src, sink)
    elif view in ("cells", "cells_outputs") and kind == "notebook":
        write_notebook(src, sink, outputs=view == "cells_outputs")
    elif view == "cells" and kind == "sheet":
        write_sheet(src, sink)
    elif view == "extracted" and kind in ("office", "pdf"):
        write_extracted(kind, src, sink, deadline=deadline)
    elif view == "listing" and kind == "archive":
        write_listing(src, sink)
    else:
        raise NormalizeStop("unsupported")


def normalize_to_file(
    kind: Kind,
    view: View,
    src: Path,
    dst: Path,
    *,
    deadline: float,
    cell_redactor: Callable[[str], str] | None = None,
    checksum_key: bytes | None = None,
) -> NormalizeResult:
    """Write *src* as *view* text to *dst*. ``media`` writes nothing and succeeds.

    *cell_redactor* masks a workbook cell's text or an archive member's name
    before it is escaped (see :class:`formats_stream.Sink`); *checksum_key*
    keys the checksums that audience sees (``fingerprint.diff_key``).

    ``text`` and ``hex`` work for every kind, so the engine can always fall back
    to one of them. On a failure *dst* may hold a partial result; the caller
    discards it.
    """
    if view == "media":
        return NormalizeResult(ok=True)
    try:
        # The two views that copy the source's text keep its bytes; every other
        # view writes text of its own.
        keep_bytes = view == "text" or (view == "cells" and kind == "csv")
        with open_sink_file(dst, keep_bytes=keep_bytes) as out:
            sink = Sink(out, deadline, redact=cell_redactor, checksum_key=checksum_key)
            _run(kind, view, src, sink, deadline)
    except NormalizeStop as stop:
        return NormalizeResult(ok=False, reason=stop.reason)
    except MemoryError:
        return NormalizeResult(ok=False, reason="too_large")
    except Exception:
        logger.warning("file diff: cannot normalize a %s side as %s", kind, view, exc_info=True)
        return NormalizeResult(ok=False, reason="unreadable")
    return NormalizeResult(ok=True)
