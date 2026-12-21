"""The multipart upload routes answer a body that is not multipart with a coded 400.

``request.multipart()`` asserts a ``multipart/*`` content type and needs a boundary,
so a JSON (or any other) body sent to an upload route raised out of the handler as a
500. Each route now opens its reader through ``_shared.open_multipart`` and answers
``not_multipart`` instead. A part that reader cannot parse is ``invalid_multipart``.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import portability
from kiro_crew.dashboard.handlers.files import api_upload_file
from kiro_crew.dashboard.handlers.knowledge import ingest_file

_MULTIPART = {"Content-Type": "multipart/form-data; boundary=xyz"}
#: A browser-length boundary (38 characters): aiohttp asserts on a ``_charset_`` part past 28.
_LONG = "----WebKitFormBoundary" + "a" * 16


def _part(header: bytes, data: bytes = b"hello", boundary: str = "xyz") -> bytes:
    return b"--" + boundary.encode() + b"\r\n" + header + b"\r\n\r\n" + data + b"\r\n"


def _end(boundary: str = "xyz") -> bytes:
    return b"--" + boundary.encode() + b"--\r\n"


_FILE_PART = _part(b'Content-Disposition: form-data; name="file"; filename="a.txt"')
_NUL_PART = _part(b'Content-Disposition: form-data; name="file"; filename="a\x00b.txt"')
_CHARSET = b'Content-Disposition: form-data; name="_charset_"'

#: id -> (boundary, body) under a usable multipart header whose parts aiohttp's reader refuses.
_MALFORMED_PARTS = {
    "nul in filename": ("xyz", _NUL_PART + _end()),
    "raw lf in filename": (
        "xyz",
        _part(b'Content-Disposition: form-data; name="file"; filename="a\nb"') + _end(),
    ),
    "header line too long": ("xyz", _part(b"X-Pad: " + b"a" * 9000) + _end()),
    "boundary never sent": ("xyz", b"hello"),
    "charset part too long": ("xyz", _part(_CHARSET, b"x" * 40) + _end()),
    "charset part under a long boundary": (_LONG, _part(_CHARSET, b"utf-8", _LONG) + _end(_LONG)),
}

#: (headers, body) pairs that are not a usable multipart request.
_WRONG_BODIES = [
    ({"Content-Type": "application/json"}, b"[1, 2]"),
    ({"Content-Type": "application/json"}, b'{"file": "x"}'),
    ({"Content-Type": "text/plain"}, b"hello"),
    ({"Content-Type": "multipart/form-data"}, b"no boundary"),
]


@web.middleware
async def _owner(request: web.Request, handler):
    # An empty app id marks a dashboard subject; the owner gate reads ``user``.
    request["user"] = "owner"
    request["app"] = ""
    return await handler(request)


def _make_app(tmp_path: Path) -> web.Application:
    app = web.Application(middlewares=[_owner])
    app["state"] = SimpleNamespace(owner_id="owner", knowledge_store=MagicMock())
    app["knowledge_pipeline"] = SimpleNamespace(
        ingest_file=AsyncMock(),
        reserve_import_budget=AsyncMock(return_value=None),
        release_import_budget=MagicMock(),
        ingestion_in_flight=contextlib.nullcontext,
    )
    app.router.add_post("/api/upload/file", api_upload_file)
    app.router.add_post("/api/knowledge/ingest", ingest_file)
    app.router.add_post("/api/portability/import", portability.api_portability_import)
    app.router.add_post("/api/portability/preview", portability.api_portability_preview)
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/upload/file",
        "/api/knowledge/ingest",
        "/api/portability/import",
        "/api/portability/preview",
    ],
)
@pytest.mark.parametrize(("headers", "body"), _WRONG_BODIES)
async def test_a_non_multipart_body_is_a_coded_400(
    path: str, headers: dict[str, str], body: bytes, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files._UPLOAD_DIR", tmp_path / "uploads")
    with patch("kiro_crew.dashboard.handlers.files._sel"), patch.object(portability, "_sel"):
        async with TestClient(TestServer(_make_app(tmp_path))) as client:
            response = await client.post(path, data=body, headers=headers)
            payload = await response.json()

    assert response.status == 400, payload
    assert payload["code"] == "not_multipart"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/upload/file",
        "/api/knowledge/ingest",
        "/api/portability/import",
        "/api/portability/preview",
    ],
)
@pytest.mark.parametrize("case", list(_MALFORMED_PARTS.values()), ids=list(_MALFORMED_PARTS))
async def test_a_part_the_reader_cannot_parse_is_a_coded_400(
    path: str, case: tuple[str, bytes], tmp_path: Path, monkeypatch
) -> None:
    boundary, body = case
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files._UPLOAD_DIR", tmp_path / "uploads")
    with patch("kiro_crew.dashboard.handlers.files._sel"), patch.object(portability, "_sel"):
        async with TestClient(TestServer(_make_app(tmp_path))) as client:
            response = await client.post(path, data=body, headers=headers)
            text = await response.text()

    assert response.status == 400, text
    assert json.loads(text)["code"] == "invalid_multipart"


@pytest.mark.asyncio
async def test_a_bad_second_part_keeps_no_file_from_the_first(tmp_path: Path, monkeypatch) -> None:
    uploads = tmp_path / "uploads"
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files._UPLOAD_DIR", uploads)
    with patch("kiro_crew.dashboard.handlers.files._sel"):
        async with TestClient(TestServer(_make_app(tmp_path))) as client:
            response = await client.post(
                "/api/upload/file", data=_FILE_PART + _NUL_PART, headers=_MULTIPART
            )
            text = await response.text()

    assert response.status == 400, text
    assert json.loads(text)["code"] == "invalid_multipart"
    assert list(uploads.iterdir()) == []


@pytest.mark.asyncio
async def test_open_multipart_passes_a_real_multipart_request(tmp_path: Path) -> None:
    from aiohttp import FormData

    from kiro_crew.dashboard.handlers._shared import open_multipart

    async def handler(request: web.Request) -> web.Response:
        reader, error = await open_multipart(request)
        assert error is None and reader is not None
        part = await reader.next()
        return web.json_response({"name": part.name})  # type: ignore[union-attr]

    app = web.Application()
    app.router.add_post("/x", handler)
    form = FormData()
    form.add_field("file", b"data", filename="a.txt")
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/x", data=form)
        assert response.status == 200
        assert (await response.json()) == {"name": "file"}
