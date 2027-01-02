"""Tests for /api/file-stream — Range-capable audio/video serving.

Covers the media sniffing allowlist (content decides, not extension), the
HTTP Range semantics that <video>/<audio> seeking depends on (200 full body,
206 partial, 416 unsatisfiable, suffix form), and the security envelope
shared with the sibling file endpoints (path validation, sensitive paths,
symlinks, size cap).
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from redaction_structured_cases import github_classic

from kiro_crew.dashboard.handlers import api_file_stream
from kiro_crew.dashboard.handlers.files import (
    _parse_range_header,
    _resolve_project_relative,
    _sniff_media_type,
)
from kiro_crew.testing.wait import finished


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-stream", api_file_stream)
    return as_owner(app)


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.sel.sel") as m, \
         patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=False):
        instance = MagicMock()
        m.return_value = instance
        yield instance


# A minimal-but-valid mp4 prefix: 4-byte box size, then "ftyp".
_MP4_BYTES = b"\x00\x00\x00\x20ftypisom" + bytes(range(256)) * 4
_WEBM_BYTES = b"\x1a\x45\xdf\xa3" + b"\x00" * 128
_WAV_BYTES = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 64
_MP3_ID3_BYTES = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb" + b"\x00" * 64


# --- unit: sniffing ---


def test_sniff_recognizes_media_containers():
    assert _sniff_media_type(_MP4_BYTES[:16]) == "video/mp4"
    assert _sniff_media_type(_WEBM_BYTES[:16]) == "video/webm"
    assert _sniff_media_type(_WAV_BYTES[:16]) == "audio/wav"
    assert _sniff_media_type(_MP3_ID3_BYTES[:16]) == "audio/mpeg"
    assert _sniff_media_type(b"OggS" + b"\x00" * 12) == "audio/ogg"
    assert _sniff_media_type(b"fLaC" + b"\x00" * 12) == "audio/flac"


def test_sniff_rejects_non_media():
    assert _sniff_media_type(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8) is None  # png
    assert _sniff_media_type(b"%PDF-1.7" + b"\x00" * 8) is None
    assert _sniff_media_type(b"PK\x03\x04" + b"\x00" * 12) is None  # zip/xlsx
    assert _sniff_media_type(b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 4) is None  # webp is an image
    assert _sniff_media_type(b"") is None


# --- unit: range parsing ---


def test_parse_range_forms():
    assert _parse_range_header("bytes=0-99", 1000) == (0, 99)
    assert _parse_range_header("bytes=500-", 1000) == (500, 999)
    assert _parse_range_header("bytes=-100", 1000) == (900, 999)
    assert _parse_range_header("bytes=0-9999", 1000) == (0, 999)  # end clamped


def test_parse_range_unsatisfiable_is_none():
    """A well-formed range that misses the body is answered 416."""
    assert _parse_range_header("bytes=1000-1001", 1000) is None  # start past EOF
    assert _parse_range_header("bytes=1000-", 1000) is None
    assert _parse_range_header("bytes=-0", 1000) is None
    assert _parse_range_header("bytes=0-", 0) is None
    assert _parse_range_header("bytes=-5", 0) is None


@pytest.mark.parametrize(
    "header",
    [
        "bytes=5-2",  # last-pos before first-pos is invalid syntax (RFC 9110 14.1.1)
        "bytes=0-10,20-30",  # multi-range: served whole rather than multipart
        "items=0-10",  # a unit this server does not know
        "bytes=abc-def",
        "bytes=1_0-20",  # int() would read 10
        "bytes=+5-20",  # int() would read 5
        "bytes=-+5",
        "bytes=-",
        "bytes=",
        "bytes",
        "bytes=\u0661-\u0662",  # non-ASCII digits int() would accept
    ],
)
def test_parse_range_malformed_is_ignored(header):
    """RFC 9110 14.2: a malformed Range is ignored and the whole body sent (200)."""
    assert _parse_range_header(header, 1000) == "ignore"


def test_parse_range_keeps_the_whitespace_leniency_it_had():
    """The old ``int()`` parse tolerated whitespace around positions; kept."""
    assert _parse_range_header("bytes= 0-99", 1000) == (0, 99)
    assert _parse_range_header("bytes=0 - 99", 1000) == (0, 99)
    assert _parse_range_header("bytes=-5000", 1000) == (0, 999)  # suffix past start


def test_parse_range_a_huge_position_reads_as_past_the_end():
    """A position of thousands of digits is past any file, never a crash.

    ``int()`` refuses more than 4300 digits with ValueError; the parser must answer
    as for any position past the end instead.
    """
    huge = "9" * 5000
    try:
        assert _parse_range_header(f"bytes={huge}-", 1000) is None  # start past EOF: 416
        assert _parse_range_header(f"bytes=0-{huge}", 1000) == (0, 999)  # end clamped
        assert _parse_range_header(f"bytes=-{huge}", 1000) == (0, 999)  # suffix past start
        assert _parse_range_header(f"bytes={'0' * 5000}5-9", 1000) == (5, 9)
    except ValueError as exc:
        pytest.fail(f"a long range position raised: {exc}")


def test_parse_range_unit_is_case_insensitive():
    """RFC 9110 14.1: range units are case-insensitive."""
    assert _parse_range_header("Bytes=0-99", 1000) == (0, 99)


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["bytes=5-2", "bytes=0-10,20-30", "bytes=1_0-20"])
async def test_malformed_range_serves_whole_body_200(tmp_path, mock_sel, header):
    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-stream", params={"path": str(f)}, headers={"Range": header}
            )
            assert resp.status == 200
            assert "Content-Range" not in resp.headers
            assert await resp.read() == _MP4_BYTES


# --- endpoint: happy paths ---


@pytest.mark.asyncio
async def test_full_body_200_with_accept_ranges(tmp_path, mock_sel):
    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 200
            assert resp.headers["Accept-Ranges"] == "bytes"
            assert resp.headers["Content-Type"] == "video/mp4"
            assert resp.headers["X-Content-Type-Options"] == "nosniff"
            assert await resp.read() == _MP4_BYTES


@pytest.mark.asyncio
async def test_content_disposition_carries_real_filename(tmp_path, mock_sel):
    """A player-initiated download (the native <video>/<audio> controls) reads
    the save name from Content-Disposition; without it the browser falls back
    to the URL's last segment and saves as "file-stream". The header names the
    file and stays `inline` so playback is unaffected."""
    f = tmp_path / "pcm-worklet-before.mp4"
    f.write_bytes(_MP4_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 200
            assert (
                resp.headers["Content-Disposition"]
                == "inline; filename*=UTF-8''pcm-worklet-before.mp4"
            )


@pytest.mark.asyncio
async def test_content_disposition_percent_encodes_the_name(tmp_path, mock_sel):
    """A name with spaces/unicode must round-trip through RFC 5987 encoding,
    not break the header."""
    f = tmp_path / "my clip (v2).mp4"
    f.write_bytes(_MP4_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 200
            assert (
                resp.headers["Content-Disposition"]
                == "inline; filename*=UTF-8''my%20clip%20%28v2%29.mp4"
            )


@pytest.mark.asyncio
async def test_range_request_returns_206_partial(tmp_path, mock_sel):
    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-stream", params={"path": str(f)}, headers={"Range": "bytes=10-49"}
            )
            assert resp.status == 206
            assert resp.headers["Content-Range"] == f"bytes 10-49/{len(_MP4_BYTES)}"
            body = await resp.read()
            assert body == _MP4_BYTES[10:50]


@pytest.mark.asyncio
async def test_suffix_range_serves_file_tail(tmp_path, mock_sel):
    f = tmp_path / "note.wav"
    f.write_bytes(_WAV_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-stream", params={"path": str(f)}, headers={"Range": "bytes=-16"}
            )
            assert resp.status == 206
            assert await resp.read() == _WAV_BYTES[-16:]


@pytest.mark.asyncio
async def test_unsatisfiable_range_416_with_star_size(tmp_path, mock_sel):
    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-stream", params={"path": str(f)},
                headers={"Range": f"bytes={len(_MP4_BYTES) + 10}-"},
            )
            assert resp.status == 416
            assert resp.headers["Content-Range"] == f"bytes */{len(_MP4_BYTES)}"
            assert (await resp.json())["code"] == "bad_range"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("range_header", "status", "length"),
    [(None, 200, len(_WEBM_BYTES)), ("bytes=0-0", 206, 1)],
)
async def test_head_sends_headers_without_a_body(tmp_path, mock_sel, range_header, status, length):
    """HEAD answers with the GET headers and no body bytes.

    aiohttp drops a HEAD body only for ``web.Response``; this route streams,
    so any body it writes reaches the socket. A keep-alive client then reads
    the file's bytes as the start of its next response. Two requests sent on
    one raw connection show it: the bytes right after the HEAD headers must
    be the second status line, not the file.
    """
    f = tmp_path / "clip.webm"
    f.write_bytes(_WEBM_BYTES)
    range_line = f"Range: {range_header}\r\n" if range_header else ""
    head = (
        f"HEAD /api/file-stream?path=clip.webm HTTP/1.1\r\nHost: t\r\n{range_line}\r\n"
        "GET /api/file-stream?path=clip.webm HTTP/1.1\r\nHost: t\r\n"
        "Range: bytes=0-3\r\nConnection: close\r\n\r\n"
    ).encode()
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            reader, writer = await asyncio.open_connection(client.host, client.port)
            try:
                writer.write(head)
                await writer.drain()
                raw = await finished(reader.read(-1), "the HEAD then GET exchange")
            finally:
                writer.close()
    head_headers, sep, rest = raw.partition(b"\r\n\r\n")
    assert sep, raw
    assert head_headers.startswith(f"HTTP/1.1 {status} ".encode())
    assert f"Content-Length: {length}".encode() in head_headers
    assert rest.startswith(b"HTTP/1.1 206 "), rest[:16]
    assert rest.endswith(_WEBM_BYTES[:4])


# --- endpoint: refusals ---


@pytest.mark.asyncio
async def test_non_media_content_refused_415(tmp_path, mock_sel):
    f = tmp_path / "fake.mp4"  # extension claims video, bytes are a zip
    f.write_bytes(b"PK\x03\x04" + b"\x00" * 64)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 415
            assert (await resp.json())["code"] == "not_media"


@pytest.mark.asyncio
async def test_invalid_path_400(mock_sel):
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=None):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream?path=../../etc/passwd")
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_path"


@pytest.mark.asyncio
async def test_nul_byte_path_is_invalid_not_500(mock_sel):
    """An embedded NUL must be refused, never crash. On POSIX realpath raises
    ValueError inside the validator (400 invalid_path); on Windows realpath
    tolerates the NUL and the existence probe refuses instead (404 not_found).
    Both are refusals; the guarded failure is an unhandled 500."""
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-stream?path=%00evil.mp4")
        assert resp.status in (400, 404)
        assert (await resp.json())["code"] in ("invalid_path", "not_found")


# --- resolve=1: the relative-path contract shared with file-read/file-download ---


@pytest.mark.asyncio
async def test_resolve_serves_relative_path_from_project_dir(tmp_path, mock_sel, monkeypatch):
    (tmp_path / "media").mkdir()
    f = tmp_path / "media" / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", side_effect=lambda p: p):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream?path=media/demo.mp4&resolve=1")
            assert resp.status == 200
            assert await resp.read() == _MP4_BYTES


@pytest.mark.asyncio
async def test_resolve_refuses_escape_outside_project(tmp_path, mock_sel, monkeypatch):
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-stream?path=../etc/passwd&resolve=1")
        assert resp.status == 400
        assert (await resp.json())["code"] == "outside_project"


@pytest.mark.asyncio
async def test_resolve_without_project_dir_refused(mock_sel, monkeypatch):
    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-stream?path=media/demo.mp4&resolve=1")
        assert resp.status == 400
        assert (await resp.json())["code"] == "cannot_resolve"


# --- redaction parity: a text file wearing a media magic must not stream ---


@pytest.mark.asyncio
async def test_text_credentials_behind_forged_magic_refused(tmp_path, mock_sel):
    """file-download refuses redact()-flagged text; the same file with a
    forged media prefix must not become retrievable through file-stream."""
    f = tmp_path / "secrets.mp3"
    f.write_bytes(b"ID3" + b"AKIA_FAKE_CREDENTIAL_TEXT\n" * 10)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)), \
         patch("kiro_crew.dashboard.handlers.files.redact", side_effect=lambda t: "[REDACTED]"):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 400
            assert (await resp.json())["code"] == "content_redacted"


@pytest.mark.asyncio
async def test_invalid_utf8_magic_cannot_skip_the_scan(tmp_path, mock_sel):
    """The forged magic itself may be invalid UTF-8 (bare mp3 frame sync).
    The probe then takes the shared binary scan, so the credential scan still
    runs and the file is refused -- a prepended byte is not a bypass."""
    f = tmp_path / "secrets2.mp3"
    key_id = github_classic()
    f.write_bytes(b"\xff\xfb" + f"key {key_id}\n".encode() * 10)

    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 400
            assert (await resp.json())["code"] == "content_redacted"


@pytest.mark.asyncio
async def test_clean_text_behind_media_magic_still_serves(tmp_path, mock_sel):
    """The probe only refuses on a redact() hit; benign text with a media
    prefix (however odd) still streams, so false positives cannot brick
    playback of unusual-but-clean files."""
    f = tmp_path / "odd.mp3"
    f.write_bytes(b"ID3" + b"just plain notes\n" * 5)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 200


@pytest.mark.asyncio
async def test_binary_media_is_not_affected_by_the_probe(tmp_path, mock_sel):
    """redact() sees the replacement-decoded probe of real media and leaves
    it unchanged, so the full body still round-trips."""
    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)), \
         patch("kiro_crew.dashboard.handlers.files.redact", side_effect=lambda t: t):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 200
            assert await resp.read() == _MP4_BYTES


@pytest.mark.asyncio
async def test_sensitive_path_403(tmp_path, mock_sel):
    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    # The shared open-and-check prefix reads this module's import-time
    # is_sensitive_path alias -- one binding for one guard -- so the patch
    # targets the files module, the same seam every other endpoint's tests use.
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)), \
         patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=True):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 403
            assert (await resp.json())["code"] == "sensitive_path"


@pytest.mark.asyncio
async def test_missing_file_404(tmp_path, mock_sel):
    missing = tmp_path / "gone.mp4"
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(missing)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(missing)})
            assert resp.status == 404
            assert (await resp.json())["code"] == "not_found"


@pytest.mark.asyncio
async def test_symlink_refused_403(tmp_path, mock_sel):
    if os.name == "nt":
        pytest.skip("symlink creation needs privileges on Windows")
    real = tmp_path / "real.mp4"
    real.write_bytes(_MP4_BYTES)
    link = tmp_path / "link.mp4"
    link.symlink_to(real)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(link)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(link)})
            assert resp.status == 403
            assert (await resp.json())["code"] == "symlink_refused"


@pytest.mark.asyncio
async def test_oversize_file_413_via_fstat_not_read(tmp_path, mock_sel):
    """The cap must come from fstat, never from materializing the file."""
    f = tmp_path / "big.mp4"
    f.write_bytes(_MP4_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)), \
         patch("kiro_crew.dashboard.handlers.files._STREAM_MAX_BYTES", 10):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 413
            assert (await resp.json())["code"] == "file_too_large"


@pytest.mark.asyncio
async def test_range_streaming_is_chunked(tmp_path, mock_sel):
    """A body larger than the chunk size arrives complete and intact."""
    payload = b"\x00\x00\x00\x20ftypisom" + os.urandom(300 * 1024)
    f = tmp_path / "long.mp4"
    f.write_bytes(payload)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 200
            assert await resp.read() == payload


# --- resolve=1 must never realpath a Windows-absolute shape ---


def test_resolve_passes_windows_absolute_shapes_unaltered(monkeypatch):
    """UNC (\\\\host\\share) and drive-letter paths are not project-relative.
    os.path.join would substitute them wholesale, and realpath on the joined
    result contacts the named host (SMB round-trip) BEFORE any validation.
    They must reach the validator unchanged -- its network-path gate sits
    ahead of its own realpath."""
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", "/proj")
    unc = "\\\\evil-host\\share\\x.mp4"
    with patch(
        "kiro_crew.dashboard.handlers.files.os.path.realpath",
        side_effect=AssertionError("realpath must not run on this shape"),
    ):
        assert _resolve_project_relative(unc) == (unc, None)
        assert _resolve_project_relative("C:\\Users\\x\\v.mp4") == ("C:\\Users\\x\\v.mp4", None)
        assert _resolve_project_relative("C:v.mp4") == ("C:v.mp4", None)  # drive-relative


def test_resolve_admits_a_path_below_a_drive_root_project(tmp_path, monkeypatch):
    """A project at a drive root (``H:\\``, or ``/``) keeps its trailing separator
    through realpath, so ``root + os.sep`` would put every relative path outside."""
    target = tmp_path / "clip.mp4"
    target.write_bytes(b"x")
    real = os.path.realpath(str(target))
    drive_root = os.path.splitdrive(real)[0] + os.sep
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", drive_root)
    rel = os.path.relpath(real, drive_root).replace(os.sep, "/")
    assert _resolve_project_relative(rel) == (real, None)


# --- SEL: the allow decision is recorded even if the client disconnects ---


@pytest.mark.asyncio
async def test_allow_decision_logged_before_prepare(tmp_path, mock_sel):
    """A permitted read must leave a SEL event even when the client hangs up
    during response setup -- the audit record cannot depend on the stream
    finishing."""
    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    import contextlib

    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)), \
         patch.object(web.StreamResponse, "prepare", side_effect=ConnectionResetError):
        async with TestClient(TestServer(_make_app())) as client:
            with contextlib.suppress(Exception):
                await client.get("/api/file-stream", params={"path": str(f)})
    outcomes = [c.kwargs.get("outcome") for c in mock_sel.log_tool_invocation.call_args_list]
    assert "success" in outcomes


@pytest.mark.asyncio
async def test_mp3_with_jpeg_cover_art_streams(tmp_path, mock_sel):
    """ID3 cover art is a JPEG, whose standard Huffman table reads as a bot token."""
    import io

    import PIL.Image as image
    art = io.BytesIO()
    image.new("RGB", (64, 36), (120, 30, 200)).save(art, "JPEG")
    f = tmp_path / "song.mp3"
    f.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00" + art.getvalue() + b"\xff\xfb" * 32)
    assert b"456789:CDEFGHIJ" in f.read_bytes()
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(f)})
            assert resp.status == 200


@pytest.mark.asyncio
async def test_an_open_past_its_ceiling_answers_and_closes_the_late_file_off_the_loop(
    tmp_path, mock_sel
):
    """The media open shares file-download's shape: its open file crosses back to
    the loop in the probe's result, so an open that outlives the ceiling answers
    500 and the late file is closed on a thread of its own, never the loop's.
    """
    import io
    import json
    import threading

    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    release = threading.Event()
    opening = threading.Event()
    closed = threading.Event()
    closed_on: list[threading.Thread] = []
    real_fdopen = os.fdopen

    class _Spy(io.BufferedReader):
        def close(self):
            closed_on.append(threading.current_thread())
            super().close()
            closed.set()

    def held_fdopen(fd, mode="r", *a, **k):
        if mode != "rb" or not os.path.samestat(os.fstat(fd), os.stat(f)):
            return real_fdopen(fd, mode, *a, **k)
        opening.set()
        release.wait()
        return _Spy(io.FileIO(fd, "r"))

    loop_thread = threading.current_thread()
    # The patches outlive the response: the open they shape runs on after it.
    with (
        patch("kiro_crew.dashboard.handlers.files._PATH_PROBE_EXEC_CEILING_SECS", 0),
        patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)),
        patch("os.fdopen", held_fdopen),
    ):
        try:
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/file-stream", params={"path": str(f)})
                status, raw = resp.status, await resp.read()
            assert status == 500
            assert json.loads(raw) == {"error": "cannot read file", "code": "read_failed"}
            errors = [c.kwargs.get("error") for c in mock_sel.log_tool_invocation.call_args_list]
            assert "open_stalled" in errors
            # The caller has answered; the open it stopped waiting for still runs.
            # Blocking waits on purpose: with the loop held, no loop-side
            # finalizer can close the file, so the close can only come from
            # the off-loop hand-over.
            assert opening.wait(5)
            assert not closed.is_set()
        finally:
            release.set()
        assert closed.wait(5)
    assert [t.name for t in closed_on] == ["file-stream-close"]
    assert closed_on[0] is not loop_thread


# --- a mount that stops answering mid-stream ---

_FILES = "kiro_crew.dashboard.handlers.files"


async def _get_stream_body(path, *, read_started=None, closed=None, **kwargs):
    """GET a media stream; returns (status, bytes received, ended short).

    With *closed*, the client of a stream (200 or 206) stays connected until that
    event is set. The test server cancels a handler whose client leaves, which the
    gateway never does, so leaving first can cancel the route's close while it
    still waits for a worker. Any other status returns at once.
    """
    import asyncio

    import aiohttp

    from kiro_crew.testing.wait import async_wait_until, finished

    real_wait_for = asyncio.wait_for
    stall_timeout = 1234.0

    async def wait_for(awaitable, timeout):
        if read_started is None or timeout is not stall_timeout:
            return await real_wait_for(awaitable, timeout)
        task = asyncio.ensure_future(awaitable)
        try:
            # Admission must finish before the chunk deadline can expire.
            await async_wait_until(
                read_started.is_set,
                describe=lambda: "the stalled chunk read never started",
            )
            return await real_wait_for(task, timeout=0)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def get():
        received = bytearray()
        short = False
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-stream", params={"path": str(path)}, **kwargs)
            try:
                async for chunk in resp.content.iter_any():
                    received.extend(chunk)
            except aiohttp.ClientPayloadError:
                short = True
            if closed is not None and resp.status in (200, 206):
                await async_wait_until(
                    closed.is_set, describe=lambda: "the streamed file was never closed"
                )
            return resp.status, bytes(received), short

    with (
        patch(
            "kiro_crew.dashboard.handlers._validate_dashboard_path",
            return_value=str(path),
        ),
        patch(f"{_FILES}._DOWNLOAD_CHUNK_STALL_SECS", stall_timeout),
        patch("asyncio.wait_for", wait_for),
    ):
        return await finished(get(), "media stream response and close")


@pytest.mark.asyncio
async def test_a_stalled_chunk_read_holds_no_default_worker_and_ends_the_stream(
    tmp_path, mock_sel
):
    """A seek-and-read that never returns runs on the transfer pool and is cut off.

    On the shared default executor each abandoned stream would park a worker
    every ``asyncio.to_thread`` caller in the gateway needs.
    """
    import threading

    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    release = threading.Event()
    read_started = threading.Event()
    expired: list[str] = []
    ran_on: list[str] = []

    def hung_read(fobj, offset, n):
        ran_on.append(threading.current_thread().name)
        read_started.set()
        if not release.wait(90):
            expired.append("stalled chunk read was not released")
        return b""

    try:
        with patch(f"{_FILES}._media_read_chunk", hung_read):
            status, body, short = await _get_stream_body(
                f, read_started=read_started, headers={"Range": "bytes=512-"}
            )
    finally:
        release.set()
        assert not expired, expired
    assert status == 206
    assert short and body == b""
    assert ran_on and ran_on[0].startswith("mc-pathxfer")
    errors = [c.kwargs.get("error") for c in mock_sel.log_tool_invocation.call_args_list]
    assert "read_stalled" in errors


@pytest.mark.asyncio
async def test_after_a_stall_the_close_is_deferred_to_its_own_thread(tmp_path, mock_sel):
    """The abandoned read still holds the file, so its close is never awaited.

    The fake close blocks until released, as a close does behind a read stuck
    holding the buffer lock: a handler that awaited it would never return.
    """
    import io
    import threading

    from kiro_crew.dashboard.handlers import files

    f = tmp_path / "demo.mp4"
    f.write_bytes(_MP4_BYTES)
    release = threading.Event()
    read_started = threading.Event()
    closing = threading.Event()
    expired: list[str] = []
    close_threads: list[str] = []
    real_fdopen = os.fdopen

    class _Locked(io.BufferedReader):
        def close(self):
            close_threads.append(threading.current_thread().name)
            closing.set()
            if not release.wait(90):
                expired.append("deferred close was awaited before release")
            super().close()

    def locked_fdopen(fd, mode="r", *a, **k):
        if mode == "rb" and os.path.samestat(os.fstat(fd), os.stat(f)):
            return _Locked(io.FileIO(fd, "r"))
        return real_fdopen(fd, mode, *a, **k)

    def hung_read(fobj, offset, n):
        read_started.set()
        if not release.wait(90):
            expired.append("stalled chunk read was not released")
        return b""

    real_probe = files._run_path_probe
    pooled_closes: list[object] = []

    async def spy_probe(fn, *args, **kwargs):
        if getattr(fn, "__name__", "") == "close":
            pooled_closes.append(fn)
        return await real_probe(fn, *args, **kwargs)

    try:
        with (
            patch(f"{_FILES}._media_read_chunk", hung_read),
            patch(f"{_FILES}._run_path_probe", spy_probe),
            patch("os.fdopen", locked_fdopen),
        ):
            status, body, short = await _get_stream_body(f, read_started=read_started)
        assert status == 200 and short and body == b""
        assert pooled_closes == []
        assert closing.wait(30), "deferred close never started"
        assert close_threads == ["file-stream-close"]
    finally:
        release.set()
        assert not expired, expired


@pytest.mark.asyncio
async def test_a_healthy_stream_reads_and_closes_on_the_transfer_pool(tmp_path, mock_sel):
    """Every seek, read and the close of a stream stay off the default executor."""
    import io
    import threading

    payload = b"\x00\x00\x00\x20ftypisom" + bytes(range(256)) * 1200
    f = tmp_path / "long.mp4"
    f.write_bytes(payload)
    threads: list[str] = []
    closed = threading.Event()
    real_fdopen = os.fdopen

    class _Spy(io.BufferedReader):
        def seek(self, *a, **k):
            threads.append(threading.current_thread().name)
            return super().seek(*a, **k)

        def read(self, *a, **k):
            threads.append(threading.current_thread().name)
            return super().read(*a, **k)

        def close(self):
            threads.append(threading.current_thread().name)
            super().close()
            closed.set()

    def spy_fdopen(fd, mode="r", *a, **k):
        # os.fdopen is the whole worker's: wrap only this test's file.
        if mode == "rb" and os.path.samestat(os.fstat(fd), os.stat(f)):
            return _Spy(io.FileIO(fd, "r"))
        return real_fdopen(fd, mode, *a, **k)

    with patch("os.fdopen", spy_fdopen):
        status, body, short = await _get_stream_body(
            f, closed=closed, headers={"Range": "bytes=100-"}
        )
    assert status == 206 and not short
    assert body == payload[100:]
    # The open-and-sniff runs on the probe pool; everything after it on the
    # transfer pool. No call lands on the loop's default executor. A str
    # message, so pytest prints every name and not only the first six.
    assert threads
    assert all(n.startswith(("mc-pathprobe", "mc-pathxfer")) for n in threads), str(threads)
    assert threads[-1].startswith("mc-pathxfer"), str(threads)


@pytest.mark.asyncio
async def test_a_file_that_shrinks_while_streamed_closes_the_connection(tmp_path, mock_sel):
    """A body cut short by a shrinking file ends its connection, as the static route does.

    The head already announced the whole length, so a kept-alive connection would
    leave the player waiting for bytes that never come.
    """
    from kiro_crew.dashboard.file_api import transfer

    payload = b"\x00\x00\x00\x20ftypisom" + bytes(range(256)) * 2048
    f = tmp_path / "recording.mp4"
    f.write_bytes(payload)
    real_read = transfer._media_read_chunk

    def read_then_shrink(fobj, offset, n):
        chunk = real_read(fobj, offset, n)
        with open(f, "r+b") as same_inode:
            same_inode.truncate(offset + len(chunk))
        return chunk

    with patch(f"{_FILES}._media_read_chunk", read_then_shrink):
        status, body, short = await _get_stream_body(f)
    assert status == 200
    assert short
    assert body == payload[: len(body)] and len(body) < len(payload)
