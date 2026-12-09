"""An attachment's type comes from its bytes or its extension, never the host.

Channels type a file from its name with ``mimetypes.guess_type``, which reads the
HOST's table: CPython 3.12 on a host with no ``/etc/mime.types`` has no ``.webp``
row, so the channel hands the shared ingest an empty type. The same picture then
has to be ingested the same way as when the host table named it.

These tests run the real byte sniff.
"""

from __future__ import annotations

import os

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


def _writer(content: bytes):
    async def _download(url: str, dest: str) -> None:
        with open(dest, "wb") as fh:
            fh.write(content)

    return _download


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
