"""A picture a person uploads in Teams reaches the model as a picture on every host.

A personal-chat upload (``file.download.info``) names no MIME type: Teams gives a
name and ``content.fileType`` (``"webp"``), and ``teams/attachments.py`` turns that
into a type with ``mimetypes.guess_type``. That table is the HOST's: CPython 3.12's
built-in table has no ``.webp`` entry, and a host with no ``/etc/mime.types``
adds none. The upload then
gets an empty type, the neutral classifier calls it OTHER, the bytes are never
sniffed, the file is renamed ``.bin``, and the model reads
``[Attached file: photo.webp] Type: unknown`` instead of seeing the picture.

The shared ingest types an untyped picture from its extension and then sniffs its
bytes, so the host table decides nothing. The host table is simulated so the result does not depend on the
machine or the Python minor version running the test.

Counts, never clocks: the number of image paths the ingest returns and the
number of image blocks the ACP encoder builds from the prompt.
"""

from __future__ import annotations

import io
import mimetypes

import pytest
from PIL import Image

from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.messaging.attachments import append_attachment_context, cleanup
from kiro_crew.teams.attachments import TEAMS_FILE_DOWNLOAD_INFO, process_teams_attachments


def _raster(fmt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(buf, format=fmt)
    return buf.getvalue()


class _Client:
    """Serves fixed bytes for each URL, as ``TeamsClient.download_inbound_file`` writes."""

    def __init__(self, body: bytes) -> None:
        self.body = body
        self.fetched: list[str] = []

    async def download_inbound_file(
        self, url: str, dest: str, *, authenticated: bool = False
    ) -> None:
        self.fetched.append(url)
        with open(dest, "wb") as fh:
            fh.write(self.body)


def _upload(name: str, file_type: str | None) -> dict:
    content: dict = {"downloadUrl": "https://contoso.sharepoint.com/dl/1", "uniqueId": "u1"}
    if file_type is not None:
        content["fileType"] = file_type
    return {
        "contentType": TEAMS_FILE_DOWNLOAD_INFO,
        "contentUrl": f"https://contoso.sharepoint.com/personal/a/{name}",
        "name": name,
        "content": content,
    }


@pytest.fixture
def host_table_without_webp(monkeypatch):
    """CPython's own table with no system mime.types and no ``.webp`` row.

    That is CPython 3.12 on a host with no ``/etc/mime.types``; 3.13 added the row
    to its built-in table, so it is removed here to make the host explicit.
    """
    table = mimetypes.MimeTypes()  # this table holds built-in rows only
    for strict in (True, False):
        table.types_map[strict].pop(".webp", None)
    monkeypatch.setattr(mimetypes, "guess_type", table.guess_type)
    assert mimetypes.guess_type("x.webp")[0] is None
    return table


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "file_type", "fmt"),
    [
        ("photo.webp", "webp", "WEBP"),  # Teams records the extension in fileType
        ("photo.webp", None, "WEBP"),  # no fileType: the name's suffix is the hint
        ("photo", "webp", "WEBP"),  # no extension in the name: fileType is the hint
        ("photo.final", "webp", "WEBP"),  # the name's suffix names no type: fileType does
        ("photo.WEBP", "WEBP", "WEBP"),  # as a camera or an export names it
        ("chart.png", "png", "PNG"),  # control: the host table knows .png
    ],
)
async def test_an_uploaded_picture_is_ingested_as_an_image(
    host_table_without_webp, tmp_path, monkeypatch, name, file_type, fmt
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    client = _Client(_raster(fmt))
    result = await process_teams_attachments(client, [_upload(name, file_type)])
    try:
        assert client.fetched == ["https://contoso.sharepoint.com/dl/1"]
        prompt = append_attachment_context("what is in this picture?", result)
        assert len(result.image_paths) == 1, prompt
        assert result.file_paths == [], prompt
        assert "Type: unknown" not in prompt
        blocks = build_prompt_blocks(prompt)
        assert sum(1 for b in blocks if b.get("type") == "image") == 1, prompt
    finally:
        cleanup(result.temp_paths)


@pytest.mark.asyncio
async def test_bytes_still_decide_an_upload_named_webp_that_is_not_a_picture(
    host_table_without_webp, tmp_path, monkeypatch
) -> None:
    """The fallback type is a hint for the sniff, never a pass: text named .webp is refused."""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    client = _Client(b"#!/bin/sh\necho not a picture\n")
    result = await process_teams_attachments(client, [_upload("photo.webp", "webp")])
    try:
        prompt = append_attachment_context("", result)
        assert result.image_paths == []
        assert sum(1 for b in build_prompt_blocks(prompt) if b.get("type") == "image") == 0
        assert any("not a readable image" in r for r in result.rejections)
    finally:
        cleanup(result.temp_paths)
