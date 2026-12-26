"""An attachment's type comes from its bytes or its extension, never the host.

Channels type a file from its name with ``mimetypes.guess_type``, which reads the
HOST's table: CPython 3.12 on a host with no ``/etc/mime.types`` has no ``.webp``
row, so the channel hands the shared ingest an empty type. The same picture then
has to be ingested the same way as when the host table named it.

A Word or PowerPoint 97-2003 file is an OLE2 compound file, not the ZIP its
declared type sends it to, so it is an unknown format: it reaches the agent
whole, as an ``.xls`` does, instead of being deleted as "could not extract text".

These tests run the real parser and the real byte sniff.
"""

from __future__ import annotations

import io
import os
import zipfile

import pytest

from kiro_crew.messaging.attachments import (
    Attachment,
    IngestLimits,
    IngestResult,
    cleanup,
    ingest_attachments,
)

pytestmark = pytest.mark.asyncio

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_WEBP = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"\x00" * 16
#: ISO-BMFF ``ftyp`` boxes, which the raster sniff does not read.
_AVIF = b"\x00\x00\x00\x1cftypavif" + b"\x00" * 16
_HEIC = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 16


#: The OLE2 compound-file signature every Word, Excel and PowerPoint 97-2003
#: file starts with, then a header's worth of zeros.
_OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504


def _writer(content: bytes):
    async def _download(url: str, dest: str) -> None:
        with open(dest, "wb") as fh:
            fh.write(content)

    return _download


def _docx(text: str) -> bytes:
    body = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", body)
    return buf.getvalue()


async def _ingest(
    name: str, mimetype: str, content: bytes, limits: IngestLimits | None = None
) -> IngestResult:
    return await ingest_attachments(
        [Attachment(name=name, mimetype=mimetype, size=0, url="u")],
        download=_writer(content),
        source="test",
        limits=limits,
    )


def _shape(result: IngestResult) -> tuple[int, int, int, int]:
    return (
        len(result.image_paths),
        len(result.file_paths),
        len(result.text_blocks),
        len(result.rejections),
    )


@pytest.mark.parametrize(
    ("name", "host_type", "content", "expected"),
    [
        ("photo.webp", "image/webp", _WEBP, (1, 0, 0, 0)),
        ("photo.WEBP", "image/webp", _WEBP, (1, 0, 0, 0)),
        ("chart.png", "image/png", _PNG, (1, 0, 0, 0)),
        # Not types the model can view: a file for the agent's tools either way.
        ("photo.avif", "image/avif", _AVIF, (0, 1, 1, 0)),
        ("photo.heic", "image/heic", _HEIC, (0, 1, 1, 0)),
        # A renamed file: the bytes still decide, the same way on every host.
        ("photo.webp", "image/webp", b"#!/bin/sh\necho hi\n", (0, 0, 0, 1)),
        ("photo.png", "image/png", _WEBP, (1, 0, 0, 0)),
    ],
    ids=["webp", "WEBP", "png", "avif", "heic", "script-named-webp", "webp-named-png"],
)
async def test_an_untyped_file_is_ingested_as_the_host_table_would_type_it(
    name, host_type, content, expected
):
    results: list[IngestResult] = []
    try:
        results.append(await _ingest(name, host_type, content))
        results.append(await _ingest(name, "", content))
        with_table, without_table = results
        assert _shape(with_table) == expected
        assert _shape(without_table) == expected
        assert [os.path.splitext(p)[1] for p in without_table.image_paths] == [
            os.path.splitext(p)[1] for p in with_table.image_paths
        ]
    finally:
        cleanup([p for r in results for p in r.temp_paths])


async def test_an_untyped_picture_over_the_image_limit_is_refused_as_a_typed_one_is():
    limits = IngestLimits(max_image_bytes=len(_WEBP) - 1)
    results: list[IngestResult] = []
    try:
        results.append(await _ingest("photo.webp", "image/webp", _WEBP, limits))
        results.append(await _ingest("photo.webp", "", _WEBP, limits))
        with_table, without_table = results
        assert _shape(with_table) == _shape(without_table) == (0, 0, 0, 1)
        assert "too large" in without_table.rejections[0]
    finally:
        cleanup([p for r in results for p in r.temp_paths])


@pytest.mark.parametrize(
    ("name", "mimetype"),
    [
        ("report.doc", "application/msword"),
        ("deck.ppt", "application/vnd.ms-powerpoint"),
        ("sheet.xls", "application/vnd.ms-excel"),
        ("report.doc", ""),
    ],
)
async def test_a_legacy_office_file_is_handed_over_whole(name, mimetype):
    result = await _ingest(name, mimetype, _OLE2)
    try:
        assert result.rejections == []
        [kept] = result.file_paths
        with open(kept, "rb") as fh:
            assert fh.read() == _OLE2
        assert os.path.splitext(kept)[1] == os.path.splitext(name)[1]
        assert result.text_blocks == [
            f"[Attached file: {name}]\nType: {mimetype or 'unknown'}\n"
            f"Size: {len(_OLE2)} bytes\n[End of attached file]"
        ]
    finally:
        cleanup(result.temp_paths)


@pytest.mark.parametrize(
    ("name", "mimetype"),
    [
        ("new.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("new.docx", ""),
        # A .docx saved under the legacy name or type is still parsed.
        ("new.doc", "application/msword"),
    ],
)
async def test_a_docx_is_still_parsed_as_text(name, mimetype):
    result = await _ingest(name, mimetype, _docx("quarterly figures"))
    try:
        assert result.rejections == [] and result.file_paths == []
        [block] = result.text_blocks
        assert block.startswith(f"[Document: {name}]\n") and "quarterly figures" in block
    finally:
        cleanup(result.temp_paths)


async def test_an_ole2_file_named_as_a_newer_office_file_is_handed_over_whole():
    result = await _ingest("deck.pptx", "", _OLE2)
    try:
        assert result.rejections == []
        [kept] = result.file_paths
        with open(kept, "rb") as fh:
            assert fh.read() == _OLE2
    finally:
        cleanup(result.temp_paths)


async def test_ole2_bytes_typed_as_a_picture_are_still_refused_as_one():
    """Only a document is handed over for its OLE2 bytes; a picture is sniffed."""
    result = await _ingest("photo.png", "image/png", _OLE2)
    try:
        assert result.file_paths == [] and result.image_paths == []
        [rejection] = result.rejections
        assert "not a readable image" in rejection
    finally:
        cleanup(result.temp_paths)


@pytest.mark.parametrize(
    ("name", "mimetype"),
    [("notes.pdf", "application/pdf"), ("notes.docx", ""), ("notes.doc", "application/msword")],
)
async def test_text_named_as_a_document_is_still_refused_not_handed_over_raw(name, mimetype):
    """Only an OLE2 file is kept whole: these bytes may be text the redacting parse never saw."""
    result = await _ingest(name, mimetype, b"token=plain text saved as a document\n")
    try:
        assert result.file_paths == [] and result.text_blocks == []
        assert result.rejections == [f"[Attached document: {name} \u2014 could not extract text]"]
    finally:
        cleanup(result.temp_paths)


async def test_a_legacy_office_file_over_the_document_limit_is_still_refused():
    limits = IngestLimits(max_document_bytes=len(_OLE2) - 1)
    result = await _ingest("report.doc", "application/msword", _OLE2, limits)
    try:
        assert result.file_paths == [] and result.text_blocks == []
        [rejection] = result.rejections
        assert "too large" in rejection
    finally:
        cleanup(result.temp_paths)
