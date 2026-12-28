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
from office_parse_helpers import office_in_process  # noqa: F401 - fixture
from redaction_structured_cases import github_classic

from kiro_crew import ppt_text as ppt_mod
from kiro_crew.dashboard.handlers.office_deck import api_file_office_deck
from kiro_crew.ppt_text import PptTextError, ppt_text

pytestmark = pytest.mark.usefixtures("office_in_process")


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
        "kiro_crew.dashboard.handlers.office_slides.scan_exfiltration_urls", return_value=["x"]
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
async def test_an_extension_the_panel_does_not_draw_is_refused_like_the_slides_route(
    tmp_path, mock_sel
):
    doc = tmp_path / "notes.doc"
    doc.write_bytes(b"\xd0\xcf\x11\xe0")
    status, _, body = await _get(str(doc))
    assert status == 415
    assert b"unsupported_slide_format" in body


def _write_xlsx(path: Path, text: str) -> bytes:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "xl/sharedStrings.xml",
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<si><r><t>{text[:4]}</t></r><r><t>{text[4:]}</t></r></si></sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>',
        )
    return path.read_bytes()


def _write_docx(path: Path, text: str) -> bytes:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{text[:4]}</w:t></w:r><w:r><w:t>{text[4:]}</w:t></w:r>"
            "</w:p></w:body></w:document>",
        )
    return path.read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "write"),
    [("model.xlsx", _write_xlsx), ("macro.xlsm", _write_xlsx), ("report.docx", _write_docx)],
)
async def test_a_clean_workbook_or_document_is_served_for_the_browser_to_draw(
    tmp_path, mock_sel, name, write
):
    target = tmp_path / name
    data = write(target, "Quarterly plan")
    status, _, body = await _get(str(target))
    assert status == 200
    assert body == data
    assert _outcomes(mock_sel) == [("success", "")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "write"), [("leaky.xlsx", _write_xlsx), ("leaky.docx", _write_docx)]
)
async def test_a_workbook_or_document_with_a_credential_split_across_runs_is_refused(
    tmp_path, mock_sel, name, write
):
    # The token is split over two runs, as Office splits a word on any edit:
    # the screen joins a paragraph's or shared string's runs as they are drawn.
    target = tmp_path / name
    write(target, github_classic(seed=11))
    status, _, body = await _get(str(target))
    assert status == 403
    assert b"content_redacted" in body
    assert ("denied", "content_redacted") in _outcomes(mock_sel)


@pytest.mark.asyncio
async def test_a_ppt_is_screened_through_its_record_text(tmp_path, mock_sel):
    deck = tmp_path / "old.ppt"
    deck.write_bytes(b"\xd0\xcf\x11\xe0 fake")
    secret = f"key {github_classic(seed=9)}"
    with patch("kiro_crew.dashboard.handlers.office_deck.deck_text", return_value=secret):
        status, _, body = await _get(str(deck))
    assert status == 403
    with patch("kiro_crew.dashboard.handlers.office_deck.deck_text", return_value="hello"):
        status, _, body = await _get(str(deck))
    assert status == 200
    assert body == deck.read_bytes()


def _add_part(path: Path, name: str, data: bytes | str) -> None:
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr(name, data)


@pytest.mark.asyncio
async def test_a_credential_in_a_layout_template_part_is_refused(tmp_path, mock_sel):
    deck = tmp_path / "template.pptx"
    _write_pptx(deck, "clean slide")
    _add_part(
        deck,
        "ppt/slideMasters/slideMaster1.xml",  # wokeignore:rule=master
        f'<p:sldMaster xmlns:p="x"><t>{github_classic(seed=11)}</t></p:sldMaster>',  # wokeignore:rule=master
    )
    status, _, body = await _get(str(deck))
    assert status == 403
    assert b"content_redacted" in body


@pytest.mark.asyncio
async def test_a_credential_split_across_two_runs_is_refused(tmp_path, mock_sel):
    token = github_classic(seed=13)
    deck = tmp_path / "split.pptx"
    _write_pptx(deck, f"{token[:8]}</a:t></a:r><a:r><a:t>{token[8:]}")
    status, _, body = await _get(str(deck))
    assert status == 403
    assert b"content_redacted" in body


@pytest.mark.asyncio
async def test_indentation_between_runs_does_not_split_a_credential(tmp_path, mock_sel):
    token = github_classic(seed=14)
    deck = tmp_path / "indented.pptx"
    _write_pptx(deck, f"{token[:8]}</a:t></a:r>\n          <a:r><a:t>{token[8:]}")
    status, _, body = await _get(str(deck))
    assert status == 403
    assert b"content_redacted" in body


@pytest.mark.asyncio
async def test_an_xml_part_with_another_suffix_is_screened(tmp_path, mock_sel):
    deck = tmp_path / "renamed.pptx"
    _write_pptx(deck, "clean slide")
    _add_part(
        deck,
        "ppt/slides/slide2.dat",
        f"<p:sld xmlns:p='x'><t>{github_classic(seed=15)}</t></p:sld>",
    )
    status, _, body = await _get(str(deck))
    assert status == 403
    assert b"content_redacted" in body


@pytest.mark.asyncio
async def test_a_credential_in_an_embedded_workbook_is_refused(tmp_path, mock_sel):
    inner = tmp_path / "inner.xlsx"
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", f"<sst><si><t>{github_classic(seed=12)}</t></si></sst>")
    deck = tmp_path / "chart.pptx"
    _write_pptx(deck, "clean slide")
    _add_part(deck, "ppt/embeddings/Microsoft_Excel_Worksheet.xlsx", inner.read_bytes())
    status, _, body = await _get(str(deck))
    assert status == 403
    assert b"content_redacted" in body


@pytest.mark.asyncio
async def test_parts_not_drawn_as_text_do_not_refuse_the_deck(tmp_path, mock_sel):
    deck = tmp_path / "binary.pptx"
    _write_pptx(deck, "clean slide")
    _add_part(deck, "ppt/embeddings/oleObject1.bin", b"\xd0\xcf\x11\xe0 opaque")
    _add_part(deck, "ppt/printerSettings/printerSettings1.bin", b"\x00\x01 devmode")
    _add_part(deck, "ppt/fonts/font1.fntdata", b"\x9a\x01\x02 obfuscated")
    status, _, _ = await _get(str(deck))
    assert status == 200


def test_the_route_is_fenced_from_a_relayed_pane_and_an_app_pod_read():
    from kiro_crew.dashboard.instance_pane_route_class import is_credential_route

    assert is_credential_route("GET", "/api/file-office-deck?path=/x/deck.pptx")


def test_a_part_over_the_per_entry_cap_is_refused_before_it_is_read(tmp_path):
    from kiro_crew import pptx_text as pptx_mod

    deck = tmp_path / "big.pptx"
    _write_pptx(deck, "clean")
    _add_part(deck, "ppt/theme/theme1.xml", "<a>" + "<b/>" * 100 + "</a>")
    with (
        patch.object(pptx_mod, "_MAX_ZIP_ENTRY", 64),
        patch.object(pptx_mod, "_xml_text", side_effect=AssertionError("read past the cap")),
    ):
        with pytest.raises(pptx_mod.PptxTextError, match="per-entry cap"):
            pptx_mod.pptx_text(deck.read_bytes(), 1000)


def test_a_screen_past_its_deadline_is_refused(tmp_path):
    from kiro_crew import pptx_text as pptx_mod

    deck = tmp_path / "slow.pptx"
    _write_pptx(deck, "clean")
    passed = float("-inf")  # a deadline already behind every clock reading
    with pytest.raises(pptx_mod.PptxTextError, match="wall clock"):
        pptx_mod._package_text(deck.read_bytes(), 1000, 0, [], passed)


def test_nested_paragraphs_count_each_character_once(tmp_path):
    from kiro_crew import pptx_text as pptx_mod

    deck = tmp_path / "nested.pptx"
    _write_pptx(deck, "clean")
    body = "<a:p xmlns:a='x'>" * 200 + "<a:t>" + "x" * 5000 + "</a:t>" + "</a:p>" * 200
    _add_part(deck, "customXml/item1.xml", body)
    text = pptx_mod.pptx_text(deck.read_bytes(), 20_000)
    assert text.count("x" * 5000) == 2  # the character data, and its one drawn line


def test_a_corrupt_member_raises_the_screen_error(tmp_path):
    from kiro_crew import pptx_text as pptx_mod

    deck = tmp_path / "crc.pptx"
    _write_pptx(deck, "clean")
    _add_part(deck, "docProps/core.xml", "<cp:coreProperties xmlns:cp='x'>abc</cp:coreProperties>")
    with pytest.raises(pptx_mod.PptxTextError, match="unreadable member"):
        pptx_mod.pptx_text(_corrupt_central_crc(deck.read_bytes(), "docProps/core.xml"), 1000)


def _corrupt_central_crc(data: bytes, name: str) -> bytes:
    """Flip the central-directory CRC of *name*, so reading it fails the CRC check."""
    buf = bytearray(data)
    needle = b"PK\x01\x02"
    at = 0
    while (at := bytes(buf).find(needle, at)) >= 0:
        name_len = int.from_bytes(buf[at + 28 : at + 30], "little")
        if bytes(buf[at + 46 : at + 46 + name_len]).decode() == name:
            buf[at + 16] ^= 0xFF
            return bytes(buf)
        at += 4
    raise AssertionError("member not found")


@pytest.mark.asyncio
async def test_a_ppt_that_is_not_a_compound_file_falls_back(tmp_path, mock_sel):
    deck = tmp_path / "fake.ppt"
    deck.write_bytes(b"PK\x03\x04 not an OLE file")
    status, _, body = await _get(str(deck))
    assert status == 422
    assert b"unreadable_deck" in body


@pytest.mark.asyncio
async def test_an_unexpected_error_answers_500_and_is_audited(tmp_path, mock_sel):
    deck = tmp_path / "boom.pptx"
    _write_pptx(deck, "clean")
    with patch(
        "kiro_crew.dashboard.handlers.office_deck._deck_text", side_effect=RuntimeError("boom")
    ):
        status, _, body = await _get(str(deck))
    assert status == 500
    assert b"read_failed" in body
    assert ("failure", "") in _outcomes(mock_sel)


@pytest.mark.asyncio
async def test_a_deck_that_grew_past_the_cap_is_refused(tmp_path, mock_sel):
    deck = tmp_path / "grew.pptx"
    _write_pptx(deck, "clean")
    with patch(
        "kiro_crew.dashboard.handlers.office_deck.bounded_read",
        return_value=b"x" * (60 * 1024 * 1024),
    ):
        status, _, body = await _get(str(deck))
    assert status == 413
    assert b"file_too_large" in body


@pytest.mark.asyncio
async def test_an_invalid_path_is_audited_under_the_deck_tool(mock_sel):
    status, _, _ = await _get("")
    assert status == 400
    assert [c.kwargs.get("tool_name") for c in mock_sel.log_tool_invocation.call_args_list] == [
        "file_office_deck"
    ]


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
