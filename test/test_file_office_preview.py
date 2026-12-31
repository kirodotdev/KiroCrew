"""Tests for /api/file-office-preview — inline text extraction for .docx/.pptx.

Pins the endpoint's security envelope on the enforcing side (sensitive-path
403, unsupported-format 415 with SEL audit, resolve=1 via the shared
_resolve_project_relative helper) plus the response contract the frontend
relies on (text/truncated, no format/supported/empty fields) and the
aggregate extraction budget (a many-slide deck cannot accumulate unbounded
text — doc_parser stops at the caller's cap), including a credential that
straddles _OFFICE_PREVIEW_CAP: extraction is whole-paragraph / whole-slide and
redaction runs before the cut, so no prefix of it is ever served.

``format=blocks`` is covered here too: that the default stays byte-identical
text, that an unknown format is refused rather than silently answered with text,
and that the structured payload is redacted and carries the same security
envelope. The block EXTRACTION itself is test_doc_blocks.py's subject.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import threading
import zipfile
from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from dashboard_owner_helpers import as_owner
from named_cases_helpers import named_cases
from office_parse_helpers import office_in_process  # noqa: F401 - fixture
from ooxml_fixtures import docx_para, docx_table, write_docx
from redaction_structured_cases import github_classic

from kiro_crew.dashboard.handlers import api_file_office_preview
from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.dashboard.handlers.files import _MAX_UPLOAD_BYTES, _OFFICE_PREVIEW_CAP
from kiro_crew.messaging.attachments import _clean_text
from kiro_crew.testing.synthetic_credentials import synth

pytestmark = pytest.mark.usefixtures("office_in_process")

#: A synthetic GitHub classic token (40 chars, valid checksum) the plan redacts.
_SECRET = github_classic(seed=7)


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-office-preview", api_file_office_preview)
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


def _write_docx(path: str, paragraphs: list[str]) -> None:
    body = "\n".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml)


def _write_pptx(path: str, slides: list[list[str]]) -> None:
    for i, texts in enumerate(slides, 1):
        shapes = "".join(
            f"<p:sp><p:txBody><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:txBody></p:sp>" for t in texts
        )
        xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
            ' xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            f"<p:cSld><p:spTree>{shapes}</p:spTree></p:cSld></p:sld>"
        )
        with zipfile.ZipFile(path, "a") as zf:
            zf.writestr(f"ppt/slides/slide{i}.xml", xml)


# --- Happy path: contract the frontend relies on ---


@pytest.mark.asyncio
async def test_docx_preview_returns_text_and_truncated_only(tmp_path, mock_sel):
    f = tmp_path / "report.docx"
    _write_docx(str(f), ["Introduction", "First paragraph of the document."])
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 200
            body = await resp.json()
    assert "Introduction" in body["text"]
    assert body["truncated"] is False
    # Zero-consumer fields must NOT come back (review: dropped surface).
    assert "format" not in body
    assert "supported" not in body
    assert "empty" not in body


@pytest.mark.asyncio
async def test_docx_preview_carries_no_slides(tmp_path, mock_sel):
    # `slides` is the .pptx shape; a document has none, and an empty list
    # would make the panel probe a field that can never be populated.
    f = tmp_path / "report.docx"
    _write_docx(str(f), ["Introduction"])
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 200
            body = await resp.json()
    assert "slides" not in body


@pytest.mark.asyncio
async def test_pptx_preview_returns_slides_beside_the_flat_text(tmp_path, mock_sel):
    """A deck comes back slide by slide, and the flat text is the join of those slides.

    The panel renders `slides`; `text` stays for the .docx path and for any
    consumer that predates `slides`. Both come from ONE extraction, so the
    contract is equality, not resemblance.
    """
    f = tmp_path / "deck.pptx"
    _write_pptx(str(f), [["Roadmap", "Q3 goals"], [], ["Risks"]])
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 200
            body = await resp.json()
    # Deck numbering, not a renumbering: slide 2 carried no text.
    assert body["slides"] == [
        {"index": 1, "text": "Roadmap\nQ3 goals"},
        {"index": 3, "text": "Risks"},
    ]
    assert body["text"] == "--- Slide 1 ---\nRoadmap\nQ3 goals\n\n--- Slide 3 ---\nRisks"
    assert body["truncated"] is False


@pytest.mark.asyncio
async def test_pptx_slides_share_the_preview_cap(tmp_path, mock_sel):
    """The structured form never carries more text than the flat one.

    One budget of _OFFICE_PREVIEW_CAP is spent across the deck in slide
    order: the slide that crosses it is cut to what is left, and the slides
    after it are dropped -- not a second cap, and not an uncapped list beside
    a capped string.
    """
    f = tmp_path / "long.pptx"
    half = _OFFICE_PREVIEW_CAP // 2
    _write_pptx(str(f), [["a" * half], ["b" * half], ["c" * 10], ["d" * 10]])
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 200
            body = await resp.json()
    assert body["truncated"] is True
    assert len(body["text"]) == _OFFICE_PREVIEW_CAP
    assert [s["index"] for s in body["slides"]] == [1, 2]
    assert sum(len(s["text"]) for s in body["slides"]) == _OFFICE_PREVIEW_CAP


@pytest.mark.asyncio
async def test_pptx_slides_are_redacted_before_the_cap(tmp_path, mock_sel):
    # Same rule as the flat text (test_redaction_runs_before_truncation): a
    # credential straddling the per-slide cut must not leak as a prefix.
    f = tmp_path / "creds.pptx"
    secret = _SECRET
    # A blank before the token: a token glued to a letter is no token by its format.
    _write_pptx(str(f), [["x" * (_OFFICE_PREVIEW_CAP - 11) + " " + secret], ["next"]])
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 200
            body = await resp.json()
    joined = "".join(s["text"] for s in body["slides"])
    assert secret not in joined
    assert secret[:10] not in joined
    assert secret not in body["text"]


@pytest.mark.asyncio
async def test_truncation_flag_set_and_text_capped(tmp_path, mock_sel):
    f = tmp_path / "huge.docx"
    # One paragraph larger than the cap: extraction budget (cap + 1) keeps
    # the truncation detectable while the response text is cut to the cap.
    _write_docx(str(f), ["x" * (_OFFICE_PREVIEW_CAP + 100)])
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 200
            body = await resp.json()
    assert body["truncated"] is True
    assert len(body["text"]) == _OFFICE_PREVIEW_CAP


# --- Security envelope ---


@pytest.mark.asyncio
async def test_unsupported_extension_415_with_sel_audit(tmp_path, mock_sel):
    f = tmp_path / "legacy.xls"
    f.write_bytes(b"\xd0\xcf\x11\xe0old-ole-junk")
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 415
            body = await resp.json()
    assert body["code"] == "unsupported_preview_format"
    # The denial must leave an SEL record (review: audit gap).
    denied = [
        c
        for c in mock_sel.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == "denied"
        and c.kwargs.get("error") == "unsupported_preview_format"
    ]
    assert denied, "unsupported-format 415 must be SEL-audited"


@pytest.mark.asyncio
async def test_sensitive_path_403(tmp_path, mock_sel):
    f = tmp_path / "secrets.docx"
    _write_docx(str(f), ["top secret"])
    with (
        patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)),
        patch(
            "kiro_crew.dashboard.handlers.files.is_sensitive_path",
            return_value=True,
        ),
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 403
            body = await resp.json()
    assert body["code"] == "sensitive_path"


@pytest.mark.asyncio
async def test_forbidden_path_400(mock_sel):
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=None):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview?path=/etc/passwd.docx")
            assert resp.status == 400
            body = await resp.json()
    assert body["code"] == "forbidden_path"


@pytest.mark.asyncio
async def test_resolve_uses_shared_helper(tmp_path, mock_sel):
    """resolve=1 goes through _resolve_project_relative (review: no inline copy)."""
    f = tmp_path / "proj" / "doc.docx"
    f.parent.mkdir()
    _write_docx(str(f), ["hello from project"])
    with (
        patch.dict(os.environ, {"KIROCREW_PROJECT_DIR": str(f.parent)}),
        patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)),
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview?path=doc.docx&resolve=1")
            assert resp.status == 200
            body = await resp.json()
    assert "hello from project" in body["text"]


@pytest.mark.asyncio
async def test_resolve_outside_project_denied_and_audited(tmp_path, mock_sel):
    proj = tmp_path / "proj"
    proj.mkdir()
    with patch.dict(os.environ, {"KIROCREW_PROJECT_DIR": str(proj)}):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview?path=../outside.docx&resolve=1")
            assert resp.status == 400
            body = await resp.json()
    assert body["code"] == "path_outside_project"
    denied = [
        c
        for c in mock_sel.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == "denied" and c.kwargs.get("error") == "outside_project"
    ]
    assert denied, "resolve denial must be SEL-audited"


@pytest.mark.asyncio
async def test_oversized_file_413_before_any_parsing(tmp_path, mock_sel):
    """The size gate runs BEFORE zipfile ever opens the archive.

    The gate fstats the already-open O_NOFOLLOW fd (not the path), so the
    oversize is a real sparse file: a stat-the-path mock would not
    reach the code under test.
    """
    f = tmp_path / "huge.docx"
    _write_docx(str(f), ["small real content"])
    os.truncate(str(f), 51 * 1024 * 1024)  # sparse: st_size > cap, no disk cost
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 413
            body = await resp.json()
    assert body["code"] == "file_too_large"
    denied = [
        c
        for c in mock_sel.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == "denied" and c.kwargs.get("error") == "file_too_large"
    ]
    assert denied, "oversized preview request must be SEL-audited"


@pytest.mark.asyncio
async def test_extraction_reads_through_the_prefix_fd_and_closes_it(tmp_path, mock_sel):
    """No stat→open TOCTOU, and the checked fd never crosses back to the loop.

    extract_text must receive the SAME open handle the shared prefix opened
    and fstat-ed (never re-open the path), and that handle must already be
    closed once the response is built: every path that opens it also closes
    it on the worker thread, so a cancellation cannot strand an open file in
    a discarded future or finalize one on the event loop.
    """
    f = tmp_path / "doc.docx"
    _write_docx(str(f), ["content"])
    seen: dict[str, Any] = {}
    real_extract = files_mod.extract_text

    def _spy(path, **kwargs):
        seen["fileobj"] = kwargs.get("fileobj")
        return real_extract(path, **kwargs)

    with (
        patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)),
        patch("kiro_crew.dashboard.handlers.files.extract_text", side_effect=_spy),
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 200
            body = await resp.json()
    assert body["text"] == "content"
    fobj = seen["fileobj"]
    assert fobj is not None, "extract_text must be handed the prefix's checked fd"
    assert fobj.closed, "the checked file object must be closed on the worker thread"


@pytest.mark.asyncio
async def test_open_envelope_is_the_shared_prefix_and_runs_off_the_loop(tmp_path, mock_sel):
    """The validate→sensitive→isfile→open→fstat envelope is shared AND off-loop.

    Two invariants in one, because they guard one boundary: the endpoint
    must route through :func:`_open_checked_file` instead of hand-rolling a
    second spelling of that security boundary, and the whole envelope must
    run on a worker thread — an NFS/FUSE-backed document makes realpath/stat/
    open block for seconds, which on the event loop stalls every session's
    streaming and the liveness heartbeat.
    """
    f = tmp_path / "doc.docx"
    _write_docx(str(f), ["content"])
    seen: dict[str, Any] = {}
    real_prefix = files_mod._open_checked_file
    loop_thread = threading.current_thread()

    def _spy(*args, **kwargs):
        seen["thread"] = threading.current_thread()
        seen["kwargs"] = kwargs
        return real_prefix(*args, **kwargs)

    with (
        patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)),
        patch("kiro_crew.dashboard.handlers.files._open_checked_file", side_effect=_spy),
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 200
    assert (
        seen.get("thread") is not None
    ), "the endpoint must use the shared _open_checked_file prefix, not an inline copy"
    assert (
        seen["thread"] is not loop_thread
    ), "the open-and-check envelope must not run on the event loop"
    # The 50 MB ceiling is now expressed as the prefix's fstat_cap, enforced
    # on the fd before zipfile materializes the archive's central directory.
    assert seen["kwargs"]["fstat_cap"] == _MAX_UPLOAD_BYTES


@pytest.mark.asyncio
async def test_cancellation_is_sel_audited_and_reraised(tmp_path, mock_sel):
    """CancelledError during extraction records the access, then propagates."""
    f = tmp_path / "doc.docx"
    _write_docx(str(f), ["content"])
    request = make_mocked_request(
        "GET",
        "/api/file-office-preview?" + urlencode({"path": str(f)}),
        app=as_owner(web.Application()),
    )
    request["user"] = "local-app"
    request["app"] = ""
    with (
        patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)),
        patch(
            # The parse is offloaded through the bounded transfer pool, so that
            # is the seam a cancellation arrives through.
            "kiro_crew.dashboard.handlers.files._run_path_probe",
            side_effect=asyncio.CancelledError(),
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await api_file_office_preview(request)
    cancelled = [
        c
        for c in mock_sel.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == "cancelled"
    ]
    assert cancelled, "cancelled extraction must still leave an SEL record"


@pytest.mark.asyncio
async def test_redaction_runs_before_truncation(tmp_path, mock_sel):
    """A credential straddling the cap boundary must not leak as a prefix.

    Redaction must see the FULL extracted text: slicing first would cut the
    secret mid-token so the redactor does not match it.
    """
    f = tmp_path / "creds.docx"
    # One paragraph: filler that ends 10 chars before the cap, then a fake
    # GitHub token that straddles the boundary. A blank before it: a token glued
    # to a letter is no token by its format.
    secret = _SECRET
    filler = "x" * (_OFFICE_PREVIEW_CAP - 11) + " "
    _write_docx(str(f), [filler + secret])
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(f)})
            assert resp.status == 200
            body = await resp.json()
    assert body["truncated"] is True
    # Neither the full secret nor its cap-cut prefix may appear.
    assert secret not in body["text"]
    assert secret[:10] not in body["text"]


# --- A credential straddling _OFFICE_PREVIEW_CAP ---
#
# The preview is safe at the cap because of TWO facts together, and these tests
# pin both from the endpoint's side (test_doc_parser.py pins the first at its
# source):
#
# 1. doc_parser's ``max_chars`` is a WHOLE-UNIT soft budget: extraction stops
#    after the paragraph (.docx) or slide (.pptx) that meets it, never inside
#    one. So the text ``redact`` sees never ends mid-token, unlike a raw byte
#    read (api_file_read), which cuts wherever the cap falls.
# 2. ``redact`` runs over that whole extraction, and ``_OFFICE_PREVIEW_CAP`` cuts
#    the REDACTED text. When a long token above the cap shrinks to a placeholder,
#    the cut reaches further into the extraction, but only into text redaction
#    already saw whole.
#
# Each case puts a credential across the cap in a shape that leaks when either
# fact stops holding: the secret's prefix is then served as real text.

_JWT_HEADER = '{"alg":"HS256","typ":"JWT"}'


def _b64url(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()


def _jwt(payload_chars: int) -> str:
    """A signed JWT: its payload is a JSON object."""
    payload = _b64url('{"sub":"' + "x" * payload_chars + '"}')
    return _b64url(_JWT_HEADER) + "." + payload + "." + "s" * 43


async def _preview(path) -> dict[str, Any]:
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(path)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-office-preview", params={"path": str(path)})
            assert resp.status == 200
            return await resp.json()


def _slides_text(body: dict[str, Any]) -> str:
    return "".join(s["text"] for s in body["slides"])


@pytest.mark.asyncio
@pytest.mark.parametrize("before_cap", [4, 36])
async def test_docx_credential_straddling_the_cap_near_either_edge_is_masked(
    tmp_path, mock_sel, before_cap
):
    """The token is never cut at the cap, however little or much of it sits before it.

    test_redaction_runs_before_truncation covers the middle. A character-granular
    budget would serve the ``ghp_`` prefix at both of these offsets; 4 is the
    shortest prefix that still names the token family, 36 leaves only the last
    four characters past the cap.
    """
    secret = _SECRET
    f = tmp_path / "edge.docx"
    _write_docx(
        str(f), ["x" * (_OFFICE_PREVIEW_CAP - before_cap - 1) + " " + secret + " tail", "next"]
    )
    body = await _preview(f)
    assert body["truncated"] is True
    assert "ghp_" not in body["text"]
    assert len(body["text"]) <= _OFFICE_PREVIEW_CAP


@pytest.mark.asyncio
async def test_docx_credential_in_the_paragraph_that_meets_the_budget_is_masked(tmp_path, mock_sel):
    """The paragraph the budget stops at is extracted whole, so its secret is seen whole."""
    secret = _SECRET
    f = tmp_path / "own-paragraph.docx"
    _write_docx(str(f), ["x" * (_OFFICE_PREVIEW_CAP - 10), secret, "next"])
    body = await _preview(f)
    assert body["truncated"] is True
    assert "ghp_" not in body["text"]
    assert len(body["text"]) <= _OFFICE_PREVIEW_CAP


@pytest.mark.asyncio
async def test_docx_redaction_shrink_above_the_cap_pulls_no_unmasked_text_under_it(
    tmp_path, mock_sel
):
    """Tokens near the top shrink by thousands of characters when masked.

    The cut at the cap then reaches further into the extraction. Everything it
    reaches was redacted whole, and the secret that sits one redactor window past
    the cap is masked or never extracted, never served as a prefix.
    """
    # Each segment within the 2000-character bound the rule table reads a JWT to.
    jwt = _jwt(1400)
    head = [jwt] * 4
    used = sum(len(p) + 1 for p in head)
    margin = files_mod._STREAM_HOLDBACK_JWT_MAX
    secret = _SECRET
    f = tmp_path / "shrink.docx"
    filler = "a" * (_OFFICE_PREVIEW_CAP + margin - 7 - used) + " "
    _write_docx(str(f), [*head, filler + secret, "keep"])
    body = await _preview(f)
    assert body["truncated"] is True
    assert jwt not in body["text"]
    assert "ghp_" not in body["text"]
    assert len(body["text"]) <= _OFFICE_PREVIEW_CAP


@pytest.mark.asyncio
@pytest.mark.parametrize("before_cap", [4999, 8000])
async def test_docx_jwt_longer_than_the_redactor_window_across_the_cap_is_masked(
    tmp_path, mock_sel, before_cap
):
    """A token longer than 2x _STREAM_HOLDBACK_JWT_MAX is masked wherever it crosses the cap.

    Its header sits more than one window before the cap, so a read that extends
    the cap by one window would still sever it; whole-paragraph extraction does not.
    """
    jwt = _jwt(8500)
    assert len(jwt) > 2 * files_mod._STREAM_HOLDBACK_JWT_MAX
    f = tmp_path / "long-jwt.docx"
    _write_docx(str(f), ["a" * (_OFFICE_PREVIEW_CAP - before_cap) + " " + jwt, "keep"])
    body = await _preview(f)
    assert body["truncated"] is True
    assert jwt[:40] not in body["text"]
    assert len(body["text"]) <= _OFFICE_PREVIEW_CAP


@pytest.mark.asyncio
async def test_docx_private_key_one_line_per_paragraph_across_the_cap_is_masked(tmp_path, mock_sel):
    """A PEM block is the one secret that spans paragraph boundaries.

    Extraction stops on a base64 line inside the block, before its footer; the
    redactor's truncated-key branch (header plus base64 continuation lines) masks
    the body without the footer.
    """
    line = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7" + "x" * 12
    # Assembled so this test's own text carries no key marker.
    header = "-----BEGIN " + "PRIVATE KEY-----"
    footer = "-----END " + "PRIVATE KEY-----"
    f = tmp_path / "pem.docx"
    _write_docx(
        str(f), ["a" * (_OFFICE_PREVIEW_CAP - 200), header, *([line] * 100), footer, "after"]
    )
    body = await _preview(f)
    assert body["truncated"] is True
    assert line[:20] not in body["text"]
    assert len(body["text"]) <= _OFFICE_PREVIEW_CAP


@pytest.mark.asyncio
@pytest.mark.parametrize("before_cap", [4, 36])
async def test_pptx_credential_straddling_the_cap_is_masked_in_slides_and_text(
    tmp_path, mock_sel, before_cap
):
    """The slide the budget stops at is extracted whole; both payloads mask the secret.

    test_pptx_slides_are_redacted_before_the_cap covers the middle; these offsets
    are the ones a character-granular budget would leak (see the .docx twin).
    """
    secret = _SECRET
    f = tmp_path / "edge.pptx"
    _write_pptx(
        str(f), [["x" * (_OFFICE_PREVIEW_CAP - before_cap - 1) + " " + secret + " tail"], ["next"]]
    )
    body = await _preview(f)
    assert body["truncated"] is True
    assert "ghp_" not in _slides_text(body)
    assert "ghp_" not in body["text"]
    assert sum(len(s["text"]) for s in body["slides"]) <= _OFFICE_PREVIEW_CAP
    assert len(body["text"]) <= _OFFICE_PREVIEW_CAP


@pytest.mark.asyncio
async def test_pptx_redaction_shrink_in_one_slide_frees_no_unmasked_text_in_the_next(
    tmp_path, mock_sel
):
    """_cap_slides spends one budget over REDACTED slide text.

    A slide that shrinks when masked leaves budget for later slides; each of
    those is itself redacted whole before its cut, so the freed budget never
    carries a raw secret.
    """
    # Each segment within the 2000-character bound the rule table reads a JWT to.
    jwt = _jwt(1400)
    secret = _SECRET
    filler = "a" * (_OFFICE_PREVIEW_CAP - 6 - 4 * (len(jwt) + 1))
    f = tmp_path / "shrink.pptx"
    _write_pptx(str(f), [[jwt] * 4, [filler], [secret + " more"], ["keep"]])
    body = await _preview(f)
    assert body["truncated"] is True
    assert jwt not in _slides_text(body)
    assert "ghp_" not in _slides_text(body)
    assert "ghp_" not in body["text"]


@pytest.mark.asyncio
async def test_pptx_jwt_longer_than_the_redactor_window_across_the_cap_is_masked(
    tmp_path, mock_sel
):
    jwt = _jwt(8500)
    f = tmp_path / "long-jwt.pptx"
    _write_pptx(str(f), [["a" * (_OFFICE_PREVIEW_CAP - 5000) + " " + jwt], ["keep"]])
    body = await _preview(f)
    assert jwt[:40] not in _slides_text(body)
    assert jwt[:40] not in body["text"]


# --- format=blocks: the structured preview ---


@pytest.mark.asyncio
async def test_default_and_explicit_text_are_the_same_response(tmp_path, mock_sel):
    """`format` is additive. Omitting it and passing `text` must produce the same
    bytes, and the same two-key shape existing callers already parse — a caller
    that never learned about the parameter cannot be affected by it."""
    f = tmp_path / "report.docx"
    _write_docx(str(f), ["Introduction", "Body."])
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            implicit = await (
                await client.get("/api/file-office-preview", params={"path": str(f)})
            ).read()
            explicit = await (
                await client.get(
                    "/api/file-office-preview", params={"path": str(f), "format": "text"}
                )
            ).read()
    assert implicit == explicit
    assert set(json.loads(implicit)) == {"text", "truncated"}


@pytest.mark.asyncio
async def test_unknown_format_is_refused_rather_than_answered_with_text(tmp_path, mock_sel):
    """A caller asking for a shape this build does not serve must learn that,
    not receive a plaintext blob to misread as structure."""
    f = tmp_path / "report.docx"
    _write_docx(str(f), ["Body."])
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-office-preview", params={"path": str(f), "format": "html"}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_format"
    assert mock_sel.log_tool_invocation.call_args.kwargs["error"] == "invalid_format"


@pytest.mark.asyncio
async def test_blocks_returns_structure_and_no_text_field(tmp_path, mock_sel):
    f = tmp_path / "structured.docx"
    write_docx(
        str(f),
        docx_para("Overview", style="Heading1")
        + docx_para("Body copy.")
        + docx_table([["Region", "Total"]]),
    )
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-office-preview", params={"path": str(f), "format": "blocks"}
            )
            assert resp.status == 200
            body = await resp.json()
    assert set(body) == {"blocks", "truncated"}
    assert [b["type"] for b in body["blocks"]] == ["heading", "paragraph", "table"]
    assert body["truncated"] is False


@pytest.mark.asyncio
async def test_blocks_text_is_credential_redacted(tmp_path, mock_sel):
    """The blocks payload carries the same document text the text mode does, so
    it goes through the same redaction — per string, so structure survives."""
    f = tmp_path / "leaky.docx"
    secret = _SECRET
    write_docx(
        str(f),
        docx_para(f"key {secret} here", style="Heading1") + docx_table([[f"cell {secret}"]]),
    )
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            body = await (
                await client.get(
                    "/api/file-office-preview", params={"path": str(f), "format": "blocks"}
                )
            ).json()
    assert secret not in json.dumps(body)
    # Redaction did not flatten the structure it walked through.
    assert [b["type"] for b in body["blocks"]] == ["heading", "table"]


@pytest.mark.asyncio
async def test_a_credential_split_across_two_runs_is_still_redacted(tmp_path, mock_sel):
    """Word splits a run at every formatting change, so a secret can arrive as two
    fragments that match nothing on their own. Redacting per RUN leaves both in
    place while the text mode -- which redacts the whole joined extraction --
    masks it, so the blocks payload would be the weaker of the two surfaces."""
    f = tmp_path / "split.docx"
    secret = _SECRET
    head, tail = secret[:8], secret[8:]
    write_docx(
        str(f),
        f"<w:p><w:r><w:t>{head}</w:t></w:r>"
        f"<w:r><w:rPr><w:b/></w:rPr><w:t>{tail}</w:t></w:r></w:p>",
    )
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            body = await (
                await client.get(
                    "/api/file-office-preview", params={"path": str(f), "format": "blocks"}
                )
            ).json()
    assert secret not in json.dumps(body)
    # Redacting the joined text has no run boundaries to map back onto, so the
    # paragraph collapses to one run. Formatting is lost only where a secret was.
    assert len(body["blocks"][0]["runs"]) == 1


@pytest.mark.asyncio
async def test_redaction_leaves_formatting_alone_when_nothing_matched(tmp_path, mock_sel):
    """The complement of the collapse above: an ordinary paragraph keeps its runs."""
    f = tmp_path / "clean.docx"
    write_docx(
        str(f),
        "<w:p><w:r><w:t>plain </w:t></w:r>"
        "<w:r><w:rPr><w:b/></w:rPr><w:t>strong</w:t></w:r></w:p>",
    )
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            body = await (
                await client.get(
                    "/api/file-office-preview", params={"path": str(f), "format": "blocks"}
                )
            ).json()
    assert body["blocks"][0]["runs"] == [
        {"text": "plain ", "bold": False, "italic": False},
        {"text": "strong", "bold": True, "italic": False},
    ]


def test_an_unknown_string_field_is_redacted_by_default():
    """The point of the inversion. Enumerating the keys that hold text means a
    block shape added later carries its text out unredacted until someone extends
    the list, and nothing fails while they have not."""
    secret = _SECRET
    out = files_mod._redact_block({"type": "caption", "some_future_field": secret})
    assert isinstance(out, dict)
    assert secret not in str(out["some_future_field"])
    assert out["type"] == "caption", "a structural label must survive untouched"


def test_structural_values_survive_the_walk():
    """The complement: "redact everything" must not corrupt the shape the frontend
    switches on, or a heading level and a bold flag would ride out as strings."""
    block = {"type": "heading", "level": 3, "text": "Plain title"}
    assert files_mod._redact_block(block) == block
    para = {"type": "paragraph", "runs": [{"text": "hi", "bold": True, "italic": False}]}
    assert files_mod._redact_block(para) == para


@pytest.mark.asyncio
async def test_blocks_keeps_the_unsupported_format_refusal(tmp_path, mock_sel):
    f = tmp_path / "legacy.doc"
    f.write_bytes(b"\xd0\xcf\x11\xe0")
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-office-preview", params={"path": str(f), "format": "blocks"}
            )
            assert resp.status == 415
            assert (await resp.json())["code"] == "unsupported_preview_format"


@pytest.mark.asyncio
async def test_blocks_keeps_the_sensitive_path_refusal(tmp_path, mock_sel):
    f = tmp_path / "secret.docx"
    _write_docx(str(f), ["Body."])
    with (
        patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)),
        patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=True),
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-office-preview", params={"path": str(f), "format": "blocks"}
            )
            assert resp.status == 403
            assert (await resp.json())["code"] == "sensitive_path"


@pytest.mark.asyncio
async def test_blocks_reads_through_the_prefix_fd(tmp_path, mock_sel):
    """Same one-hop discipline as the text branch: the extractor parses the handle
    the prefix opened and fstat-ed, so the bytes parsed are the bytes measured."""
    f = tmp_path / "handle.docx"
    _write_docx(str(f), ["Body."])
    seen: list[object] = []
    real = files_mod.extract_blocks

    def spy(path, filename="", fileobj=None, **kwargs):
        seen.append(fileobj)
        return real(path, filename=filename, fileobj=fileobj, **kwargs)

    with (
        patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)),
        patch.object(files_mod, "extract_blocks", spy),
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-office-preview", params={"path": str(f), "format": "blocks"}
            )
            assert resp.status == 200
    assert len(seen) == 1 and seen[0] is not None
    # Closed by the worker callback's `with`, never handed back to the loop.
    assert seen[0].closed is True


@pytest.mark.asyncio
async def test_empty_blocks_still_answers_200_for_the_frontend_to_fall_back(tmp_path, mock_sel):
    """A malformed container is not an error here: the frontend answers an empty
    list by retrying in text mode, and a 500 would look like a broken endpoint."""
    f = tmp_path / "broken.docx"
    f.write_bytes(b"PK\x03\x04 truncated garbage")
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-office-preview", params={"path": str(f), "format": "blocks"}
            )
            assert resp.status == 200
            assert await resp.json() == {"blocks": [], "truncated": False}


def test_the_block_character_budget_equals_the_text_preview_cap():
    """``format=blocks`` must not widen what one request extracts. The two caps
    are restated rather than imported -- doc_blocks sits below the dashboard
    handlers and cannot import from them -- so their equality is pinned here."""
    from kiro_crew import doc_blocks

    assert doc_blocks.MAX_CHARS == _OFFICE_PREVIEW_CAP


# ── .docx layout: line breaks and tabs, put in after redaction ──
# Every reader gets and redacts the glued text ("Acme Ltd12 Harbour RoadLeeds"); the
# preview puts the breaks it carries back in after redacting, never inside a mask.

_HALF = len(_SECRET) // 2
_LITERAL = synth(14, seed=21)  # masked only beside its label
_REV = 'w:id="1" w:author="Dana" w:date="2026-12-01T10:00:00Z"'


def _p(*runs: str) -> str:
    return f"<w:p>{''.join(runs)}</w:p>"


def _r(*texts: str) -> str:
    """One run; an item starting with ``<`` is markup, any other a ``w:t``."""
    return "<w:r>" + "".join(t if t[0] == "<" else f"<w:t>{t}</w:t>" for t in texts) + "</w:r>"


#: An address in one paragraph, and a contents line whose tab stop is not text.
_ADDRESS = _p(
    _r("Acme Ltd"), _r("<w:br/>"), _r("12 Harbour Road", "<w:br/>", "Leeds LS1 4AB")
) + _p(
    '<w:pPr><w:tabs><w:tab w:val="right" w:pos="9350"/></w:tabs></w:pPr>',
    _r("Introduction", "<w:tab/>", "3"),
)


async def _shown(tmp_path, body: str, fmt: str = "text") -> str:
    """The preview of a .docx of *body*; ``blocks`` as one line per paragraph, item and cell."""
    f = tmp_path / "laid.docx"
    write_docx(str(f), body)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-office-preview", params={"path": str(f), "format": fmt}
            )
            payload = await resp.json()
    if fmt == "text":
        return payload["text"]
    lines = []
    for b in payload["blocks"]:
        runs = ["".join(r["text"] for r in b["runs"])] if "runs" in b else [b.get("text", "")]
        lines += runs + b.get("items", []) + [c for row in b.get("rows", []) for c in row if c]
    return "\n".join(line for line in lines if line)


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["text", "blocks"])
async def test_docx_line_breaks_and_tabs_keep_words_apart(tmp_path, mock_sel, fmt):
    shown = await _shown(tmp_path, _ADDRESS, fmt)
    assert shown == "Acme Ltd\n12 Harbour Road\nLeeds LS1 4AB\nIntroduction\t3"


_CELL = "<w:tbl><w:tr><w:tc>{}</w:tc><w:tc>" + _p(_r("B")) + "</w:tc></w:tr></w:tbl>"
_ALT = (
    '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
    '<mc:Choice Requires="w14">{}</mc:Choice><mc:Fallback>{}</mc:Fallback></mc:AlternateContent>'
)
_ITEM = '<w:p><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>{}</w:p>'
_HEADING = '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>{}</w:p>'


_NEARBY_INPUTS = named_cases(
    "test_docx_nearby_inputs_preview_as_word_shows_them",
    ("body", "expected"),
    [
        (_p(_r("A", "<w:cr/>", "B")), "A\nB"),
        (_p(_r("A", "<w:br/>"), _r("B")), "A\nB"),  # a break at a run's edge
        (_p(_r('<w:br w:type="page"/>', "Chapter 2", "<w:br/>", "<w:tab/>")), "Chapter 2"),
        (_p(_r("A", "<w:tab/>", "<w:br/>", "<w:tab/>", "B")), "A\nB"),  # one per gap
        (_p(f"<w:ins {_REV}>{_r('A', '<w:br/>', 'B')}</w:ins>"), "A\nB"),
        (_p(_r("A"), f"<w:del {_REV}>{_r('<w:br/>')}</w:del>", _r("B")), "AB"),
        ("<w:p/>" + _p(_r("<w:br/>")) + _p(_r("X")), "X"),  # empty paragraphs stay out
        (_p(f"<w:hyperlink>{_r('Intro')}</w:hyperlink>", _r("<w:tab/>", "3")), "Intro\t3"),
        (_p(_r("A", _ALT.format("<w:tab/>", "<w:br/>"), "B")), "A\tB"),  # the Choice only
        (_CELL.format(_p(_r("Line1", "<w:br/>", "Line2"))), "Line1\nLine2\nB"),
        (_ITEM.format(_r("Item", "<w:br/>", "two")), "Item\ntwo"),
        (_HEADING.format(_r("Part", "<w:br/>", "One")), "Part\nOne"),
    ],
)


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["text", "blocks"])
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # A token a break or a tab cuts is masked whole, as the glued text always was.
        (_p(_r(f"Token: {_SECRET[:_HALF]}", "<w:br/>", _SECRET[_HALF:])), f"Token: {_SECRET}"),
        (_p(_r(f"Token: {_SECRET[:_HALF]}", "<w:tab/>", _SECRET[_HALF:])), f"Token: {_SECRET}"),
        (_p(_r("Password:", "<w:br/>", _LITERAL)), f"Password:{_LITERAL}"),
        # Separators beside a mask stay.
        (_p(_r("Key:", "<w:br/>", _SECRET, "<w:tab/>", "(old)")), f"Key:\n{_SECRET}\t(old)"),
    ],
)
async def test_docx_masks_stay_whole_and_the_layout_goes_around_them(
    tmp_path, mock_sel, fmt, body, expected
):
    shown = await _shown(tmp_path, body, fmt)
    assert _SECRET[:_HALF] not in shown and _SECRET[_HALF:] not in shown and _LITERAL not in shown
    assert shown == files_mod.redact(expected)


def _separators_put_in(shown: str, glued: str) -> bool:
    """Whether *shown* is *glued* with nothing but line breaks and tabs put in."""
    i = 0
    for c in shown:
        if i < len(glued) and c == glued[i]:
            i += 1
        elif c not in "\n\t":
            return False
    return i == len(glued)


@pytest.mark.asyncio
async def test_docx_layout_changes_no_character_but_newlines_and_tabs(tmp_path, mock_sel):
    """Against the glued text's redaction, the preview only puts separators in."""
    body = (
        _ADDRESS
        + _p(_r(f"Key: {_SECRET[:_HALF]}", "<w:br/>", _SECRET[_HALF:]))
        + _p(_r("Old:", "<w:tab/>", github_classic(seed=12), "<w:br/>", "x"))
    )
    shown = await _shown(tmp_path, body)
    glued = files_mod.redact(files_mod.extract_text(str(tmp_path / "laid.docx")))
    assert shown != glued and _separators_put_in(shown, glued)


@pytest.mark.parametrize("by", ["tabs", "a move"])
def test_docx_layout_redacts_a_few_times_the_text_however_breaks_cut_it(tmp_path, by):
    """Tokens cut so each is found only at the last try, one a paragraph, by tabs or by a
    move's old place too, cost about 3 redactions of the text, and of the blocks' text,
    which share one budget."""
    words = " plain words that stay as they are "
    tokens = [github_classic(seed=seed) for seed in range(200)]

    def piece(n: int, text: str) -> str:  # with a move, every other piece in its old place
        return _moved(_r("<w:tab/>", text)) if by == "a move" and n % 2 else _r("<w:tab/>", text)

    cut = [_p(_r(words), *map(piece, range(1, 35), [*t[:32], t[32:], words])) for t in tokens]
    write_docx(str(tmp_path / "cut.docx"), "".join(cut))
    raw = files_mod.extract_text(str(tmp_path / "cut.docx"), layout=True)
    blocks, _ = files_mod.extract_blocks(str(tmp_path / "cut.docx"), layout=True)
    shown = files_mod.redact(raw)
    with patch.object(files_mod, "redact", wraps=files_mod.redact) as redacted:
        laid = files_mod._lay_out(raw, shown)
        text_calls = len(redacted.call_args_list)
        files_mod._redact_blocks(blocks)
    cost = [len(c.args[0]) + 64 for c in redacted.call_args_list]
    assert shown != raw and _separators_put_in(laid, shown)
    assert sum(cost[:text_calls]) <= 3 * len(raw) + 320
    assert sum(cost[text_calls:]) <= 4 * sum(len(p) + 64 for p in raw.split("\n")) + 256


@pytest.mark.asyncio
async def test_docx_every_reader_masks_a_token_a_break_or_tab_splits(tmp_path, mock_sel):
    """The chat attachment and file search keep the glued text and their own redaction."""
    body = _p(_r(f"Token: {_SECRET[:_HALF]}", "<w:br/>", _SECRET[_HALF:])) + _p(
        _r(f"Key: {_SECRET[:_HALF]}", "<w:tab/>", _SECRET[_HALF:])
    )
    readers = [await _shown(tmp_path, body), await _shown(tmp_path, body, "blocks")]
    path = str(tmp_path / "laid.docx")
    raw = files_mod.extract_text(path)
    assert raw == f"Token: {_SECRET}\nKey: {_SECRET}"
    readers.append(_clean_text(raw, 100_000)[0])
    readers += [
        files_mod._grep_hit(path, n, line, query="Key")["preview"]
        for n, line in enumerate(raw.split("\n"))
    ]
    for shown in readers:
        assert _SECRET[:_HALF] not in shown and _SECRET[_HALF:] not in shown, shown


def test_docx_readers_that_do_not_ask_for_the_layout_get_the_glued_text(tmp_path):
    write_docx(str(tmp_path / "glued.docx"), _ADDRESS)
    text = files_mod.extract_text(str(tmp_path / "glued.docx"))
    blocks, _ = files_mod.extract_blocks(str(tmp_path / "glued.docx"))
    lines = ["Acme Ltd12 Harbour RoadLeeds LS1 4AB", "Introduction3"]
    assert type(text) is str and text == "\n".join(lines)
    assert ["".join(r["text"] for r in b["runs"]) for b in blocks] == lines
    assert {type(r["text"]) for b in blocks for r in b["runs"]} == {str}


# A tracked move's old place (w:moveFrom) is read and redacted as the glued text always
# was, then left out of the preview at cuts outside every mask.
_MOVED = "2. Payment. Fees are due within 30 days."
_TERM = "1. Term. This agreement runs for two years."
_NOTICES = "3. Notices. Notices go to the addresses above."
_MASK = re.compile(r"\[REDACTED[^\]]*\]")
_S1, _S2 = _SECRET[:_HALF], _SECRET[_HALF:]
_BOLD_NOW = f"<w:rPr><w:b/><w:rPrChange {_REV}><w:rPr/></w:rPrChange></w:rPr>"
_END = '<w:move{}RangeEnd w:id="1"/>'
_BOX = "<w:r><w:pict><w:txbxContent>{}</w:txbxContent></w:pict></w:r>"
_CUTS = [(a, _SECRET[4:]) for a in ("ghp_", "sk-", "AKIA", "xoxb-", "token=", "ab+/", "ab")]
_CUTS += [("token", "=" + _LITERAL), ("ab", "/cd=="), (_S1, _S2)]


def _moved(*runs: str) -> str:
    return f"<w:moveFrom {_REV}>{''.join(runs)}</w:moveFrom>"


def _to(*runs: str) -> str:
    return f"<w:moveTo {_REV}>{''.join(runs)}</w:moveTo>"


#: Clause 2 moved below clause 3 as Word writes it, then a tracked deletion and insertion.
_CONTRACT = (
    _p(_r(_TERM))
    + _p(f'<w:moveFromRangeStart {_REV} w:name="m"/>', _moved(_r(_MOVED)), _END.format("From"))
    + _p(_r(_NOTICES))
    + _p(f'<w:moveToRangeStart {_REV} w:name="m"/>', _to(_r(_MOVED)), _END.format("To"))
    + _p(
        _r("Fees are "),
        f"<w:del {_REV}>{_r('<w:delText>not </w:delText>')}</w:del>",
        f"<w:ins {_REV}>{_r('only ')}</w:ins>",
        _r("refundable once."),
    )
)
_SEE = _p(_r("Before"), _moved(_r("see", "<w:br/>", "below")), _r("After"))


def _layout_off():
    """The preview read without the walk's layout: main's glued text, both places."""

    def off(read):
        return lambda *args, **kwargs: read(*args, **{**kwargs, "layout": False})

    texts, blocks = off(files_mod.extract_text), off(files_mod.extract_blocks)
    return patch.multiple(files_mod, extract_text=texts, extract_blocks=blocks)


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["text", "blocks"])
async def test_docx_tracked_move_is_previewed_once_at_its_new_place(tmp_path, mock_sel, fmt):
    shown = await _shown(tmp_path, _CONTRACT, fmt)
    assert shown.split("\n") == [_TERM, _NOTICES, _MOVED, "Fees are only refundable once."]
    blocks, _ = files_mod.extract_blocks(str(tmp_path / "laid.docx"), layout=True)
    assert len(files_mod._redact_blocks(blocks)) == len(blocks) - 1 == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["text", "blocks"])
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        *_NEARBY_INPUTS,
        (_p(_r("Keep "), _moved(_r("moved ")), _r("end")), "Keep end"),
        (_CELL.format(_p(_moved(_r("Old cell")))), "B"),  # a move inside a table cell
        (_CELL.format(_p(_r("Stays")) + _p(_moved(_r("Went")))), "Stays\nB"),
        # Across paragraphs, their marks moved too; with formatting changed; with an
        # insertion nested in each place, which goes with its place.
        (
            _p(f"<w:pPr><w:rPr><w:moveFrom {_REV}/></w:rPr></w:pPr>", _moved(_r("First")))
            + _p(_moved(_r("Second")))
            + _p(_r("X"))
            + _p(_to(_r("First")))
            + _p(_to(_r("Second"))),
            "X\nFirst\nSecond",
        ),
        (_p(_moved(_r(_BOLD_NOW, "Bold"))) + _p(_to(_r(_BOLD_NOW, "Bold"))), "Bold"),
        (
            _p(_moved(_r("Old "), f"<w:ins {_REV}>{_r('added')}</w:ins>"), _r("X"))
            + _p(_to(_r("New "), f"<w:ins {_REV}>{_r('added')}</w:ins>")),
            "X\nNew added",
        ),
        (_p(_moved(f"<w:hyperlink>{_r('link')}</w:hyperlink>"), _r("X")), "X"),
        (_ITEM.format(_moved(_r("Item moved"))) + _ITEM.format(_r("Item kept")), "Item kept"),
        (_HEADING.format(_moved(_r("Old title"))) + _p(_r("X")), "X"),
        # A break before the old place goes before the next text kept, one in it goes
        # with it, one in the new place stays, and a deleted one stays out.
        (_p(_r("A", "<w:br/>"), _moved(_r("B")), _r("C")), "A\nC"),
        (_p(_r("A "), _moved(_r("B", "<w:br/>", "C", "<w:tab/>")), _r("D")), "A D"),
        (_p(_moved(_r("A")), _r("<w:br/>", "B")), "B"),
        (_p(_to(_r("A", "<w:br/>", "B"))), "A\nB"),
        (_p(_to(_r("A"), f"<w:del {_REV}>{_r('<w:br/>')}</w:del>", _r("B"))), "AB"),
        # A text box after an old place, and one holding it: no newline before the text kept.
        (_p(_moved(_r("Old")), _BOX.format(_p(_r("Box")))), "Box"),
        (_p(_BOX.format(_p(_moved(_r("Old")))), _r("After")), "After"),
        # An old place stays where neither character beside a cut is blank, whatever they are
        # (a key's prefix, a token's halves, a label and value, base64), breaks too; else it goes.
        *[(_p(_r(a), _moved(_r(" (see) ")), _r(b)), f"{a} (see) {b}") for a, b in _CUTS],
        (_p(_r("a"), _moved(_r("X")), _r(_BOLD_NOW, "b"), _moved(_r("Y")), _r("c")), "aXbYc"),
        (_CELL.format(_p(_r("ab"), _moved(_r("X")), _r("cd"))), "abXcd\nB"),
        (_p(_moved(_r("ab")), _r("cd"), _moved(_r("ef"))), "cd"),
        (_p(_r("x "), _moved(_r("a")), _r("bc"), _moved(_r(" d ")), _r("ef")), "x bc d ef"),
        (_SEE, "Beforesee\nbelowAfter"),
        (_p(_r("a"), _moved(_r("b", "<w:tab/>")), _r("c")), "ab\tc"),
        (_p(_r("a"), _moved(_r("<w:br/>")), _r("b")), "a\nb"),
    ],
)
async def test_docx_breaks_tabs_and_a_tracked_move_preview_as_word_shows_them(
    tmp_path, mock_sel, fmt, body, expected
):
    assert await _shown(tmp_path, body, fmt) == expected


#: A heading, a list item and a whole list read all in a move's old place.
_KINDS = (
    _HEADING.format(_moved(_r("Old title")))
    + _ITEM.format(_moved(_r("Item moved")))
    + _ITEM.format(_r("Item kept"))
    + _p(_r("X"))
    + _ITEM.format(_moved(_r("Only item")))
)


@pytest.mark.parametrize("redact", [None, lambda text: ""], ids=["redactor", "no text back"])
def test_docx_only_a_block_read_all_in_an_old_place_is_left_out(tmp_path, mock_sel, redact):
    """By the walk's mark, whatever the block's redaction returns."""
    write_docx(str(tmp_path / "moved.docx"), _KINDS)
    blocks, _ = files_mod.extract_blocks(str(tmp_path / "moved.docx"), layout=True)
    with patch.object(files_mod, "redact", redact or files_mod.redact):
        out, item = files_mod._redact_blocks(blocks), files_mod.redact("Item kept")
    assert [b["type"] for b in blocks] == ["heading", "list", "paragraph", "list"]
    assert [b["type"] for b in out] == ["list", "paragraph"] and out[0]["items"] == [item]


#: (body, the glued text the preview keeps, a moved text, how often it shows): a mask
#: reaching into the old place keeps the moved words there, as main shows them.
_EDGES = [
    (
        _p(_r(f"Token: {_S1}"), _moved(_r(_S2))) + _p(_to(_r(_S2))),
        f"Token: {_SECRET}\n{_S2}",
        _S2,
        1,
    ),
    (_p(_r(f"see {_S1}"), _moved(_r(_S2))) + _p(_to(_r(_S2))), f"see {_SECRET}\n{_S2}", _S2, 1),
    (
        _p(_moved(_r("Password: ")), _r(_LITERAL)) + _p(_to(_r("Password: "))),
        f"Password: {_LITERAL}\nPassword: ",
        "Password: ",
        2,
    ),
    (
        _p(_r("Password: "), _moved(_r(_LITERAL))) + _p(_to(_r(_LITERAL))),
        f"Password: {_LITERAL}\n{_LITERAL}",
        _LITERAL,
        1,
    ),
    (
        _p(_r("Password:")) + _p(_moved(_r("Notes"))) + _p(_r(_LITERAL)) + _p(_to(_r("Notes"))),
        f"Password:\n{_LITERAL}\nNotes",
        "Notes",
        1,
    ),
    (_p(_r("Token:"), _moved(_r(_S1, "<w:br/>", _S2)), _r(".")), f"Token:{_SECRET}.", _S2, 0),
    (_p(_r("x "), _moved(_r("ab", "<w:br/>", _S1)), _r(f"{_S2} y")), f"x ab{_SECRET} y", "ab", 1),
    # The old place masked whole goes whole, its mask with it.
    (
        _p(_moved(_r(f"Token: {_SECRET}"))) + _p(_to(_r(f"Token: {_SECRET}"))),
        f"Token: {_SECRET}",
        _SECRET,
        0,
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["text", "blocks"])
@pytest.mark.parametrize(("body", "kept", "moved", "copies"), _EDGES)
async def test_docx_a_move_comes_out_only_outside_every_mask(
    tmp_path, mock_sel, fmt, body, kept, moved, copies
):
    """Main's masks, none cut or added, and no text main masks shown."""
    shown = await _shown(tmp_path, body, fmt)
    with _layout_off():
        glued = await _shown(tmp_path, body, fmt)  # main's preview: both places
    assert shown == files_mod.redact(kept) and shown.count(moved) == copies
    masks = iter(_MASK.findall(glued))
    assert all(mask in masks for mask in _MASK.findall(shown))
    assert all(part not in shown for part in (_S1, _S2, _LITERAL) if part not in glued)


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["text", "blocks"])
async def test_docx_a_move_reaches_the_redactor_as_main_reads_it(tmp_path, mock_sel, fmt):
    """Each text the preview redacts, and what redaction returns, is the walk's without
    the layout, a move's old place in it: main's glued text (pinned in the next test)."""
    cell = _CELL.format(_p(_r("Stays")) + _p(_moved(_r("Went"))))
    body = _CONTRACT + "".join(edge[0] for edge in _EDGES) + _KINDS + cell
    body += _p(_moved(_r("Old")), _BOX.format(_p(_r("Box"))))
    seen: dict[bool, list[tuple[str, str]]] = {True: [], False: []}
    lay_out = files_mod._lay_out
    for layout, calls in seen.items():

        def spy(raw, shown, *budget, calls=calls):
            calls.append((str(raw), shown))
            return lay_out(raw, shown, *budget)

        with patch.object(files_mod, "_lay_out", spy), nullcontext() if layout else _layout_off():
            await _shown(tmp_path, body, fmt)
    assert seen[True] == seen[False]
    assert sum(raw.count(_MOVED) for raw, _ in seen[True]) == 2
    assert sum(len(_MASK.findall(shown)) for _, shown in seen[True]) == 8


def test_docx_readers_that_do_not_ask_for_the_layout_get_both_places_of_a_move(tmp_path):
    write_docx(str(tmp_path / "moved.docx"), _CONTRACT)
    text = files_mod.extract_text(str(tmp_path / "moved.docx"))
    blocks, _ = files_mod.extract_blocks(str(tmp_path / "moved.docx"))
    lines = [_TERM, _MOVED, _NOTICES, _MOVED, "Fees are only refundable once."]
    assert type(text) is str and text == "\n".join(lines)
    assert ["".join(r["text"] for r in b["runs"]) for b in blocks] == lines
    assert _clean_text(text, 100_000)[0].count(_MOVED) == 2  # the chat attachment
