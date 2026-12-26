"""An upload named with a trailing dot is signature-checked as the extension Windows stores."""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers.files import api_upload_file

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
_PDF = b"%PDF-1.7\n" + b"\x00" * 16
_HTML = b"<html><script>1</script></html>"
_WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 8


@pytest.fixture
def windows(monkeypatch):
    # Only the name handling reads the flag here; the stored file is written on Linux.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.files._sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


@pytest.fixture
def upload_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "uploads"
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files._UPLOAD_DIR", target)
    return target


async def _post(filename: str, payload: bytes):
    app = web.Application()
    app["state"] = MagicMock()
    app.router.add_post("/api/upload/file", api_upload_file)
    form = aiohttp.FormData()
    form.add_field("file", payload, filename=filename, content_type="application/octet-stream")
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/upload/file", data=form)
        return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["pic.png.", "pic.png..", "report.pdf.", ".png.", ".png"])
async def test_html_under_a_trailing_dot_known_extension_is_refused(
    upload_dir, mock_sel, windows, filename
):
    status, body = await _post(filename, _HTML)
    assert status == 400, body
    assert body["code"] == "content_mismatch"
    assert not upload_dir.exists() or not any(upload_dir.iterdir())


def _docx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        # A fixed date keeps the bytes the same in every test worker.
        zf.writestr(zipfile.ZipInfo("[Content_Types].xml", (2020, 1, 1, 0, 0, 0)), "<types/>")
    return buf.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "payload"),
    [
        ("pic.png", _PNG),
        ("pic.png.", _PNG),
        ("notes.txt", b"hello\n"),
        ("Makefile", b"all:\n\ttrue\n"),
        (".bashrc", b"alias ll=ls\n"),
        ("report.v2.final.pdf", _PDF),
        ("draft.", b"plain words\n"),
        ("doc.docx", _docx()),
    ],
    # The file name alone names each case: payload bytes in a test id are long.
    ids=lambda value: value if isinstance(value, str) else "",
)
@pytest.mark.parametrize("host", ["windows", "posix"])
async def test_real_files_still_upload(request, upload_dir, mock_sel, host, filename, payload):
    if host == "windows":
        request.getfixturevalue("windows")
    status, body = await _post(filename, payload)
    assert status == 200, body
    assert Path(body["paths"][0]).read_bytes() == payload


@pytest.mark.asyncio
async def test_a_windows_trailing_dot_raster_is_relabelled_like_its_plain_name(
    upload_dir, mock_sel, windows
):
    status, body = await _post("photo.jpeg.", _WEBP)
    assert status == 200, body
    assert body["paths"][0].endswith("_photo.webp")


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["photo.jpeg.", ".jpeg."])
async def test_a_windows_trailing_dot_raster_named_by_extension_alone_is_relabelled(
    upload_dir, mock_sel, windows, filename
):
    status, body = await _post(filename, _WEBP)
    assert status == 200, body
    assert body["paths"][0].endswith(".webp")


@pytest.mark.asyncio
async def test_a_windows_trailing_dot_name_is_stored_as_windows_names_it(
    upload_dir, mock_sel, windows
):
    status, body = await _post("pic.png.", _PNG)
    assert status == 200, body
    assert body["paths"][0].endswith("_pic.png")


@pytest.mark.skipif(os.name == "nt", reason="Windows drops the trailing dot")
@pytest.mark.asyncio
async def test_a_posix_trailing_dot_name_keeps_its_literal_name(upload_dir, mock_sel):
    status, body = await _post("pic.png.", _HTML)
    assert status == 200, body
    assert body["paths"][0].endswith("_pic.png.")


@pytest.mark.asyncio
async def test_a_name_stored_as_a_png_is_checked_as_one(upload_dir, mock_sel, monkeypatch):
    # A long name can be shortened to one ending in ".png"; whatever the cut, the
    # stored name is what the content check must judge.
    from kiro_crew.dashboard.handlers import files

    monkeypatch.setattr(files, "_fit_stored_name", lambda name, name_max=None: "stored.png")
    status, body = await _post("notes.unknownext", _HTML)
    assert status == 400, body
    assert body["code"] == "content_mismatch"
