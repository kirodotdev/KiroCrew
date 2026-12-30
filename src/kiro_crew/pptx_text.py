"""Every text a ``.pptx`` package can draw, for the slide screen.

The browser-render gate (``dashboard/handlers/office_deck.py``) hands the
package to the owner's own browser, which draws it (a ``.xlsx``, ``.xlsm`` or
``.docx`` takes this same screen, since nothing below depends on the package
being a deck); a drawn slide is a picture
of the deck's text and cannot be redacted afterwards. So, like the LibreOffice
path's screen of its rendered text, this screen covers what the renderer can
draw, and it finds that by what each member's BYTES are, never by its name:

* every member that parses as XML, whatever it is called (a relationship may
  point a slide at ``slide1.dat``), gives up its text: every attribute value
  (link targets live in ``.rels`` attributes), every piece of character data on
  its own, and, for each DrawingML or word paragraph and each spreadsheet
  string or cell, the characters of its ``t`` / ``v`` elements joined with
  nothing between them, as they are drawn (PowerPoint splits a word into runs
  on any formatting or editing change);
* a ZIP member (an embedded workbook, document or deck) is read the same way,
  one level deep, since a chart draws from its workbook;
* anything else (pictures, embedded fonts, printer settings, audio, video, an
  OLE object's storage) is not text the renderer draws as text, and is passed
  over, as the LibreOffice path's PDF text read passes it over.

The raw bytes are therefore not credential-clean in every member, which is why
the route is refused to a relayed pane and to an app's pod read
(``instance_pane_route_class._DENY_LISTED``), the same fence as
``/api/file-download``.

Parsing goes through ``defusedxml`` (entity expansion and external entities
refused), the archive through the shared inventory vet. The whole archive is
capped at 200 MB expanded, each member read at the strict slide walk's
per-entry cap (``doc_parser._MAX_ZIP_ENTRY``), and the screen at its wall
clock; past any of these it raises :class:`PptxTextError` and the caller falls
back to the LibreOffice path. Every walk is ``Element.iter``, which keeps its
own stack, so nesting depth costs no recursion.
"""

from __future__ import annotations

import io
import time
import zipfile
import zlib
from typing import Any

from kiro_crew.doc_parser import _MAX_ZIP_ENTRY, _STRICT_DECK_WALL_SECS
from kiro_crew.pdf_extract_child import _is_memory_failure
from kiro_crew.zip_vet import ZipInventoryRejected, vet_zip_inventory_bytes

_MAX_MEMBERS = 4096
_MAX_EXPANDED_BYTES = 200 * 1024 * 1024
#: Local names of the elements whose text is one drawn line: a DrawingML or
#: word paragraph, a spreadsheet shared or inline string, a spreadsheet cell.
_LINE_ELEMENTS = frozenset({"p", "si", "is", "c"})
#: Local names of the elements that hold a line's characters (``a:t``, ``w:t``,
#: a spreadsheet ``t`` or cell value ``v``).
_CHAR_ELEMENTS = frozenset({"t", "v"})
#: Signatures of picture formats, which are passed over without a read.
_PICTURE_MAGIC = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"BM",
    b"II*\x00",
    b"MM\x00*",
    b"\xd7\xcd\xc6\x9a",  # placeable WMF
    b"\x01\x00\x09\x00",  # WMF
    b"\x02\x00\x09\x00",  # WMF
)
_ZIP_MAGIC = b"PK\x03\x04"
#: expat's error code for a name whose prefix no ``xmlns`` declares. It gives the
#: same code for a sound part when it had no memory to note the declaration, so
#: a part with this error is refused, not passed over as one that is not XML.
_UNBOUND_PREFIX = 27


class PptxTextError(ValueError):
    """The package cannot be screened whole."""


def _is_picture(head: bytes) -> bool:
    if head.startswith(_PICTURE_MAGIC):
        return True
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    # EMF: an EMR_HEADER record (type 1) whose signature at offset 40 is " EMF".
    return head[:4] == b"\x01\x00\x00\x00" and head[40:44] == b" EMF"


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _xml_text(data: bytes, out: list[str], budget: int) -> int:
    """The member's text, or 0 when it is not XML (and so is not drawn as text).

    Raises :class:`PptxTextError` as soon as the text read passes *budget*,
    before the next string is built: each character node is counted once, in
    its outermost line element, so nesting cannot multiply what is retained.
    """
    from defusedxml import DefusedXmlException, ElementTree  # a core dependency

    try:
        root = ElementTree.fromstring(data)
    except DefusedXmlException as exc:
        # Entity or DTD tricks are refused outright, never read past.
        raise PptxTextError(f"unsafe XML construct: {type(exc).__name__}") from exc
    except Exception as exc:  # noqa: BLE001 - not XML: a font, printer settings, media
        if _is_memory_failure(exc):
            raise  # it may be XML the panel draws, and its text was never screened
        if getattr(exc, "code", None) == _UNBOUND_PREFIX:
            raise PptxTextError("part with an unbound prefix") from exc
        return 0
    added = 0

    def keep(text: str) -> None:
        nonlocal added
        added += len(text)
        if added > budget:
            raise PptxTextError("text over the screening budget")
        out.append(text)

    inside: set[int] = set()  # ids of the elements within an outermost line element
    for el in root.iter():
        for value in el.attrib.values():
            if value:
                keep(value)
        for text in (el.text, el.tail):
            if text and text.strip():
                keep(text)
        if id(el) in inside or _local(el.tag) not in _LINE_ELEMENTS:
            continue
        parts: list[str] = []
        size = 0
        for d in el.iter():
            inside.add(id(d))
            if d.text and _local(d.tag) in _CHAR_ELEMENTS:
                size += len(d.text)
                if added + size > budget:
                    raise PptxTextError("text over the screening budget")
                parts.append(d.text)
        line = "".join(parts)
        if line.strip():
            keep(line)
    return added


def _package_text(data: bytes, max_chars: int, depth: int, out: list[str], deadline: float) -> int:
    try:
        vet_zip_inventory_bytes(data, max_members=_MAX_MEMBERS)
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (ZipInventoryRejected, zipfile.BadZipFile) as exc:
        raise PptxTextError(f"archive refused: {exc}") from exc
    with zf:
        infos = zf.infolist()
        if sum(i.file_size for i in infos) > _MAX_EXPANDED_BYTES:
            raise PptxTextError("archive expands past the screening budget")
        total = 0
        for info in infos:
            if time.monotonic() >= deadline:
                raise PptxTextError("screen outlasted its wall clock")
            if info.is_dir():
                continue
            try:
                with zf.open(info) as member:
                    head = member.read(64)
                if _is_picture(head):
                    continue
                if info.file_size > _MAX_ZIP_ENTRY:
                    raise PptxTextError(f"part over the per-entry cap: {info.filename}")
                body = zf.read(info)
            except PptxTextError:
                raise
            except (
                zipfile.BadZipFile,
                RuntimeError,
                NotImplementedError,
                zlib.error,
                EOFError,
                OSError,
            ) as exc:
                # A bad CRC, an encrypted member, an unsupported compression.
                raise PptxTextError(
                    f"unreadable member {info.filename}: {type(exc).__name__}"
                ) from exc
            if head.startswith(_ZIP_MAGIC):
                if depth > 0:
                    raise PptxTextError(f"package nested too deep to screen: {info.filename}")
                total += _package_text(body, max_chars - total, depth + 1, out, deadline)
            else:
                total += _xml_text(body, out, max_chars - total)
            if total > max_chars:
                raise PptxTextError("text over the screening budget")
    return total


def pptx_text(data: bytes, max_chars: int) -> str:
    """The package's text, line by line; raises :class:`PptxTextError` when it cannot be screened whole."""
    out: list[str] = []
    _package_text(data, max_chars, 0, out, time.monotonic() + _STRICT_DECK_WALL_SECS)
    return "\n".join(out)
