"""Tests for the screened deck-bytes endpoint (handlers/office_deck.py) and the .ppt text walk."""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from redaction_structured_cases import github_classic

from kiro_crew import ppt_text as ppt_mod
from kiro_crew.dashboard.handlers.office_deck import api_file_office_deck
from kiro_crew.ppt_text import PptTextError, ppt_text


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-office-deck", api_file_office_deck)
    return as_owner(app)


@pytest.fixture
def mock_sel():
    with (
        patch("kiro_crew.sel.sel") as m,
        patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=False),
    ):
        instance = MagicMock()
        m.return_value = instance
        yield instance


def _write_pptx(path: Path, text: str) -> bytes:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
            ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<p:sldIdLst><p:sldId id="256" r:id="rId2"/></p:sldIdLst></p:presentation>',
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId2" Target="slides/slide1.xml" Type="http://schemas.'
            'openxmlformats.org/officeDocument/2006/relationships/slide"/></Relationships>',
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
            ' xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            f"<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{text}</a:t>"
            "</a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
        )
    return path.read_bytes()


def _outcomes(mock_sel: MagicMock) -> list[tuple[str, str]]:
    return [
        (c.kwargs.get("outcome"), c.kwargs.get("error", ""))
        for c in mock_sel.log_tool_invocation.call_args_list
        if c.kwargs.get("tool_name") == "file_office_deck"
    ]


async def _get(path: str):
    client = TestClient(TestServer(_make_app()))
    await client.start_server()
    try:
        resp = await client.get("/api/file-office-deck", params={"path": path})
        body = await resp.read()
        return resp.status, dict(resp.headers), body
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_clean_deck_is_served_as_the_exact_bytes_read(tmp_path, mock_sel):
    deck = tmp_path / "talk.pptx"
    data = _write_pptx(deck, "Quarterly plan")
    status, headers, body = await _get(str(deck))
    assert status == 200
    assert body == data
    assert headers["Content-Type"].startswith("application/octet-stream")
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert _outcomes(mock_sel) == [("success", "")]


@pytest.mark.asyncio
async def test_a_deck_whose_text_the_credential_screen_changes_is_refused(tmp_path, mock_sel):
    deck = tmp_path / "leaky.pptx"
    _write_pptx(deck, f"rotate me: {github_classic(seed=7)}")
    status, _, body = await _get(str(deck))
    assert status == 403
    assert b"content_redacted" in body
    assert ("denied", "content_redacted") in _outcomes(mock_sel)


@pytest.mark.asyncio
async def test_a_deck_with_an_exfiltration_url_is_refused(tmp_path, mock_sel):
    deck = tmp_path / "link.pptx"
    _write_pptx(deck, "see")
    with patch(
        "kiro_crew.dashboard.handlers.office_deck.scan_exfiltration_urls", return_value=["x"]
    ):
        status, _, body = await _get(str(deck))
    assert status == 403
    assert b"content_redacted" in body


@pytest.mark.asyncio
async def test_an_unparsable_deck_answers_unreadable_so_the_panel_falls_back(tmp_path, mock_sel):
    deck = tmp_path / "broken.pptx"
    deck.write_bytes(b"PK\x03\x04 not really a zip")
    status, _, body = await _get(str(deck))
    assert status == 422
    assert b"unreadable_deck" in body
    assert ("failure", "unreadable_deck") in _outcomes(mock_sel)


@pytest.mark.asyncio
async def test_a_non_deck_extension_is_refused_like_the_slides_route(tmp_path, mock_sel):
    doc = tmp_path / "notes.docx"
    doc.write_bytes(b"PK\x03\x04")
    status, _, body = await _get(str(doc))
    assert status == 415
    assert b"unsupported_slide_format" in body


@pytest.mark.asyncio
async def test_a_ppt_is_screened_through_its_record_text(tmp_path, mock_sel):
    deck = tmp_path / "old.ppt"
    deck.write_bytes(b"\xd0\xcf\x11\xe0 fake")
    secret = f"key {github_classic(seed=9)}"
    with patch("kiro_crew.dashboard.handlers.office_deck.ppt_text", return_value=secret):
        status, _, body = await _get(str(deck))
    assert status == 403
    with patch("kiro_crew.dashboard.handlers.office_deck.ppt_text", return_value="hello"):
        status, _, body = await _get(str(deck))
    assert status == 200
    assert body == deck.read_bytes()


# --------------------------------------------------------------------------- #
# The .ppt record walk
# --------------------------------------------------------------------------- #


def _rec(ver: int, rec_type: int, payload: bytes) -> bytes:
    return struct.pack("<HHI", ver, rec_type, len(payload)) + payload


class _FakeOle:
    def __init__(self, stream: bytes):
        self._stream = stream

    def exists(self, name: str) -> bool:
        return name == "PowerPoint Document"

    def get_size(self, name: str) -> int:
        return len(self._stream)

    def openstream(self, name: str):
        import io

        return io.BytesIO(self._stream)

    def close(self) -> None:
        pass


def _walk(stream: bytes, cap: int = 1000) -> str:
    with patch.object(ppt_mod, "_open_ole", return_value=_FakeOle(stream)):
        return ppt_text(b"\0" * (len(stream) + 8), cap)


def test_text_chars_bytes_and_cstrings_are_read_at_any_depth():
    inner = _rec(0x000F, 0x0FF0, _rec(0, 0x0FA0, "Héllo".encode("utf-16-le")))
    stream = _rec(0x000F, 0x03E8, inner + _rec(0, 0x0FA8, b"Plain")) + _rec(
        0, 0x0FBA, "https://x.test".encode("utf-16-le")
    )
    assert sorted(_walk(stream).split("\n")) == ["Héllo", "Plain", "https://x.test"]


def test_other_atoms_are_skipped():
    stream = _rec(0, 0x03EF, b"\x01\x02\x03\x04") + _rec(0, 0x0FA8, b"kept")
    assert _walk(stream) == "kept"


def test_a_record_that_overruns_its_parent_raises():
    stream = struct.pack("<HHI", 0, 0x0FA8, 999) + b"short"
    with pytest.raises(PptTextError):
        _walk(stream)


def test_text_over_the_budget_raises_instead_of_returning_a_prefix():
    stream = _rec(0, 0x0FA8, b"a" * 50)
    with pytest.raises(PptTextError):
        _walk(stream, cap=10)


def test_bytes_that_are_not_a_compound_file_raise():
    with pytest.raises(PptTextError):
        ppt_text(b"PK\x03\x04 this is a zip", 1000)
