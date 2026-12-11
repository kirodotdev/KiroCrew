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
_OFFICE_EXTS = (".docx", ".pptx", ".doc", ".ppt", ".odt", ".odp", ".ods", ".rtf")
_TAR_EXTS = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
_AUDIO_EXTS = (".m4a", ".weba", ".oga", ".opus", ".aac")
_VIDEO_EXTS = (".ogv", ".mkv")
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _image_kind(head: bytes) -> Kind | None:
    if head.startswith(
        (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"\x00\x00\x01\x00")
    ):
        return "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image"
    # "BM" alone also opens ordinary text; a bitmap's header holds zero bytes.
    if head.startswith(b"BM") and len(head) >= 14 and b"\0" in head[2:14]:
        return "image"
    return None


def _media_kind(name: str, head: bytes) -> Kind | None:
    if head[4:8] == b"ftyp":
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


def _zip_kind(name: str, head: bytes) -> Kind:
    if name.endswith(_SHEET_EXTS):
        return "sheet"
    if name.endswith(_OFFICE_EXTS):
        return "office"
    # The first local headers carry part names, and OOXML puts its parts early.
    if b"xl/" in head:
        return "sheet"
    if b"word/" in head or b"ppt/" in head:
        return "office"
    return "archive"


def _is_svg(head: bytes) -> bool:
    start = head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1024].lower()
    return start.startswith((b"<svg", b"<?xml", b"<!doctype svg")) and b"<svg" in start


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
        if name.endswith(".xls"):
            return "sheet"
        return "office" if name.endswith(_OFFICE_EXTS) else "binary"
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
) -> NormalizeResult:
    """Write *src* as *view* text to *dst*. ``media`` writes nothing and succeeds.

    *cell_redactor* masks a workbook cell's text or an archive member's name
    before it is escaped (see :class:`formats_stream.Sink`).

    ``text`` and ``hex`` work for every kind, so the engine can always fall back
    to one of them. On a failure *dst* may hold a partial result; the caller
    discards it.
    """
    if view == "media":
        return NormalizeResult(ok=True)
    try:
        with open_sink_file(dst) as out:
            _run(kind, view, src, Sink(out, deadline, redact=cell_redactor), deadline)
    except NormalizeStop as stop:
        return NormalizeResult(ok=False, reason=stop.reason)
    except MemoryError:
        return NormalizeResult(ok=False, reason="too_large")
    except Exception:
        logger.warning("file diff: cannot normalize a %s side as %s", kind, view, exc_info=True)
        return NormalizeResult(ok=False, reason="unreadable")
    return NormalizeResult(ok=True)
