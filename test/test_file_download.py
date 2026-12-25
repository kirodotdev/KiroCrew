"""Tests for /api/file-download — raw byte streaming endpoint that fixes
the binary-file corruption seen when the dashboard download path went
through /api/file-read (UTF-8 decode with errors='replace').

Covers the regression case (docx round-trip preserves original bytes),
the security envelope (path validation, sensitive paths, symlinks, size),
and that the owner's file is served as-is, with no content scan.
"""

from __future__ import annotations

import asyncio
import base64
import io
import mimetypes
import os
import random
import string
import sys
import urllib.parse
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from dashboard_owner_helpers import NoConfiguredOwner, as_owner

from conftest import requires_symlinks
from kiro_crew.dashboard.handlers import api_file_download
from kiro_crew.testing.wait import finished


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-download", api_file_download)
    return as_owner(app)


@pytest.fixture
def mock_sel():
    with (
        patch("kiro_crew.sel.sel") as m,
        patch(
            "kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=False
        ),
    ):
        instance = MagicMock()
        m.return_value = instance
        yield instance


# --- Binary content survives the download round-trip ---


# Minimal docx fingerprint: ZIP header + non-UTF-8 bytes. These are exactly
# the kinds of bytes that errors='replace' would mangle into U+FFFD.
_DOCX_LIKE_BYTES = (
    b"PK\x03\x04"  # ZIP local file header magic
    + bytes(range(256))  # full 0x00-0xFF range; lots of non-UTF-8 sequences
    + b"\xef\xbf\xbd"  # an actual U+FFFD that must NOT be confused with corruption
)


@pytest.mark.asyncio
async def test_binary_bytes_survive_round_trip(tmp_path, mock_sel):
    """The regression: docx-like bytes must come back identical."""
    f = tmp_path / "doc.docx"
    f.write_bytes(_DOCX_LIKE_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(f)})
            assert resp.status == 200
            body = await resp.read()
            assert body == _DOCX_LIKE_BYTES, "binary bytes must round-trip without UTF-8 mangling"


@pytest.mark.asyncio
async def test_sets_attachment_disposition_and_nosniff(tmp_path, mock_sel):
    f = tmp_path / "Stores Discovery.docx"
    f.write_bytes(_DOCX_LIKE_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(f)})
            assert resp.status == 200
            disp = resp.headers["Content-Disposition"]
            assert disp.startswith("attachment;")
            # RFC 5987 percent-encoded filename for the space and the dot
            assert "filename*=UTF-8''" in disp
            assert resp.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.asyncio
async def test_reports_the_file_size_in_a_header_a_tunnel_keeps(tmp_path, mock_sel):
    """X-File-Size carries the byte count that an HTTP/2 tunnel strips from Content-Length."""
    f = tmp_path / "doc.docx"
    f.write_bytes(_DOCX_LIKE_BYTES)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(f)})
            assert resp.status == 200
            assert resp.headers.get("X-File-Size") == str(len(_DOCX_LIKE_BYTES))
            assert resp.headers.get("Content-Length") == str(len(_DOCX_LIKE_BYTES))


@pytest.mark.asyncio
async def test_content_type_for_known_extensions(tmp_path, mock_sel):
    cases = {
        "doc.docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "report.pdf": "application/pdf",
        "image.png": "image/png",
        # On Windows the stdlib table merges the registry, where an installed
        # spreadsheet app can claim .csv (application/vnd.ms-excel).
        "data.csv": (
            mimetypes.guess_type("data.csv")[0] if sys.platform == "win32" else "text/csv"
        ),
    }
    for name, expected in cases.items():
        f = tmp_path / name
        f.write_bytes(_DOCX_LIKE_BYTES if not name.endswith(".csv") else b"a,b,c\n1,2,3\n")
        with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/file-download", params={"path": str(f)})
                assert resp.status == 200, f"failed for {name}"
                assert resp.headers["Content-Type"] == expected, f"wrong type for {name}"


@pytest.mark.asyncio
async def test_unknown_extension_falls_back_to_octet_stream(tmp_path, mock_sel):
    f = tmp_path / "blob.bin"
    f.write_bytes(b"\x00\x01\x02")
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(f)})
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "application/octet-stream"


# --- Text files: served as-is, no content scan ---


@pytest.mark.asyncio
async def test_text_file_served_when_clean(tmp_path, mock_sel):
    f = tmp_path / "notes.txt"
    f.write_bytes(b"hello world\nno secrets here")
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(f)})
            assert resp.status == 200
            assert (await resp.read()) == b"hello world\nno secrets here"


@pytest.mark.asyncio
async def test_flagged_text_file_is_served_whole(tmp_path, mock_sel):
    """The route is owner-only, so content the redactor would flag still downloads.

    redact() is forced to mutate the text: a handler that still scanned would
    refuse, and one that served redacted text would send the wrong bytes.
    """
    f = tmp_path / "leaky.txt"
    f.write_text("ok body")
    redact_path = "kiro_crew.dashboard.handlers.files.redact"
    with (
        patch(
            "kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)
        ),
        patch(redact_path, return_value="ok body REDACTED"),
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(f)})
            assert resp.status == 200
            assert (await resp.read()) == b"ok body"


# --- Security envelope ---


@pytest.mark.asyncio
async def test_invalid_path_rejected(mock_sel):
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=None):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download?path=/etc/passwd")
            assert resp.status == 400
            # A non-scan 400 must NOT carry the content_redacted code, or the
            # client would mislabel a rejected path as a credential refusal.
            assert (await resp.json()).get("code") != "content_redacted"


@pytest.mark.asyncio
async def test_sensitive_path_rejected(tmp_path):
    f = tmp_path / "secret"
    f.write_text("x")
    # Patch is_sensitive_path on the importing module so the alias bound at
    # files.py import-time resolves to the True-returning mock.
    with (
        patch(
            "kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)
        ),
        patch(
            "kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=True
        ),
        patch("kiro_crew.sel.sel") as m,
    ):
        m.return_value = MagicMock()
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(f)})
            assert resp.status == 403


@pytest.mark.asyncio
@pytest.mark.skipif(not os.path.isfile("/proc/self/environ"), reason="needs a Linux procfs")
@pytest.mark.parametrize("leaf", ["environ", "cmdline"])
async def test_the_gateway_process_pseudo_files_are_refused(leaf):
    """``/proc/self/environ`` holds the gateway's environment; it is never served.

    The real validator runs here: the defect was that it passed the path, and
    the sensitive-path floor names no procfs row, so the bytes went out 200.
    """
    with patch("kiro_crew.sel.sel") as m:
        m.return_value = MagicMock()
        async with TestClient(TestServer(_make_app())) as client:
            for path in (f"/proc/self/{leaf}", f"/proc/{os.getpid()}/{leaf}"):
                resp = await client.get("/api/file-download", params={"path": path})
                assert resp.status == 400, path
                assert "error" in await resp.json()


@pytest.mark.asyncio
@requires_symlinks
@pytest.mark.skipif(not os.path.isfile("/proc/self/environ"), reason="needs a Linux procfs")
async def test_a_dotdot_through_a_symlink_loop_cannot_reach_procfs(tmp_path):
    """``loop/../d/environ`` with ``loop -> loop`` and ``d -> /proc/self`` is refused.

    Strict ``realpath`` raises on the loop, the lenient result leaves ``d``
    unfollowed, and the later ``O_NOFOLLOW`` open still follows ``d``. The
    validator must judge the fully resolved spelling too.
    """
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "loop").symlink_to("loop")
    (ws / "d").symlink_to("/proc/self")
    with patch("kiro_crew.sel.sel") as m:
        m.return_value = MagicMock()
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-download", params={"path": f"{ws}/loop/../d/environ"}
            )
            assert resp.status == 400
            assert "error" in await resp.json()


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX root-level path")
@pytest.mark.parametrize("path", ["/proc", "/proc/self/environ", "/proc/thread-self/environ"])
def test_the_dashboard_validator_refuses_procfs(path):
    """Every dashboard file route shares this validator, so one refusal covers them all."""
    from kiro_crew.dashboard.handlers import _validate_dashboard_path

    assert _validate_dashboard_path(path) is None


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX root-level path")
def test_the_dashboard_validator_still_passes_a_name_that_only_starts_like_proc():
    """The match is on the ``/proc`` directory, not on the four letters."""
    from kiro_crew.dashboard.handlers import _validate_dashboard_path

    assert _validate_dashboard_path("/procedure/notes.txt") == "/procedure/notes.txt"


@pytest.mark.asyncio
async def test_missing_file_404(tmp_path, mock_sel):
    missing = tmp_path / "nope.docx"
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(missing)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(missing)})
            assert resp.status == 404


@pytest.mark.asyncio
@requires_symlinks
async def test_symlink_rejected(tmp_path, mock_sel):
    """O_NOFOLLOW must reject symlinked paths atomically, like api_file_raw."""
    target = tmp_path / "real.docx"
    target.write_bytes(_DOCX_LIKE_BYTES)
    link = tmp_path / "linked.docx"
    os.symlink(target, link)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(link)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(link)})
            assert resp.status == 403
            payload = await resp.json()
            assert "symlinks" in payload["error"]


# --- Over the in-memory threshold: stream in bounded chunks ---
#
# The threshold is shrunk instead of writing 50 MB to disk; the file is
# genuinely over the (patched) threshold, so the real branch runs.

_FILES = "kiro_crew.dashboard.handlers.files"


@pytest.fixture
def small_threshold():
    with (
        patch(f"{_FILES}._DOWNLOAD_SCAN_MAX_BYTES", 512),
        patch(f"{_FILES}._STREAM_CHUNK_BYTES", 100),
    ):
        yield 512


async def _get(path):
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(path)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(path)})
            return resp.status, await resp.read(), resp.headers


def _sel_errors(mock_sel) -> list[str]:
    return [c.kwargs.get("error", "") for c in mock_sel.log_tool_invocation.call_args_list]


@pytest.mark.asyncio
async def test_a_large_file_streams_whole_with_no_confirmation(
    tmp_path, mock_sel, small_threshold
):
    """No 409 ask: the bytes arrive whole, no content scan runs, and SEL tags it."""
    f = tmp_path / "huge.docx"
    raw = bytes(random.Random(5).randrange(256) for _ in range(2048))
    f.write_bytes(raw)
    with (
        patch(f"{_FILES}.binary_content_is_flagged") as binary,
        patch(f"{_FILES}.wide_content_is_flagged") as wide,
        patch(f"{_FILES}.redact") as redact,
    ):
        status, body, headers = await _get(f)
    assert status == 200
    assert body == raw
    assert headers["Content-Length"] == "2048"
    assert headers.get("X-File-Size") == "2048"
    assert headers["Content-Disposition"].startswith("attachment;")
    assert headers["X-Content-Type-Options"] == "nosniff"
    binary.assert_not_called()
    wide.assert_not_called()
    redact.assert_not_called()
    assert "unscanned_large_file" in _sel_errors(mock_sel)


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [100, 2048], ids=["in-memory", "streamed"])
async def test_head_sends_headers_without_a_body(tmp_path, mock_sel, small_threshold, size):
    """HEAD answers with the GET headers and no body bytes, on both download paths.

    aiohttp drops a HEAD body only for ``web.Response``; a large download streams,
    so any body it writes reaches the socket and a keep-alive client reads it as
    the start of its next response. Two requests on one raw connection show it.
    """
    f = tmp_path / "notes.bin"
    raw = bytes(random.Random(7).randrange(256) for _ in range(size))
    f.write_bytes(raw)
    q = urllib.parse.quote(str(f), safe="")
    requests = (
        f"HEAD /api/file-download?path={q} HTTP/1.1\r\nHost: t\r\n\r\n"
        f"GET /api/file-download?path={q} HTTP/1.1\r\nHost: t\r\nConnection: close\r\n\r\n"
    ).encode()
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        async with TestClient(TestServer(_make_app())) as client:
            reader, writer = await asyncio.open_connection(client.host, client.port)
            try:
                writer.write(requests)
                await writer.drain()
                wire = await finished(reader.read(-1), "the HEAD then GET exchange")
            finally:
                writer.close()
    head_headers, sep, rest = wire.partition(b"\r\n\r\n")
    assert sep, wire
    assert head_headers.startswith(b"HTTP/1.1 200 ")
    assert f"Content-Length: {size}".encode() in head_headers
    assert rest.startswith(b"HTTP/1.1 200 "), rest[:16]
    assert rest.endswith(raw)


@pytest.mark.asyncio
async def test_a_large_file_is_never_read_whole(tmp_path, mock_sel, small_threshold):
    """Every read is one bounded chunk, never the file."""
    f = tmp_path / "huge.bin"
    f.write_bytes(b"x" * 2048)
    sizes: list[int] = []
    real_open = os.fdopen

    class _Spy(io.BufferedReader):
        def read(self, n=-1):
            sizes.append(n)
            return super().read(n)

    def spy_fdopen(fd, mode="r", *a, **k):
        if mode == "rb":
            return _Spy(io.FileIO(fd, "r"))
        return real_open(fd, mode, *a, **k)

    with patch("os.fdopen", spy_fdopen):
        status, body, _ = await _get(f)
    assert status == 200
    assert body == b"x" * 2048
    assert sizes and all(0 < n <= 100 for n in sizes)


@pytest.mark.asyncio
async def test_a_growing_large_file_stops_at_its_fstat_size(
    tmp_path, mock_sel, small_threshold
):
    """Bytes written after the fstat are not sent: the length is the fstat's."""
    from kiro_crew.dashboard.handlers import files

    f = tmp_path / "huge.log"
    f.write_bytes(b"a" * 1024)
    real = files._stream_unscanned_download

    async def grow_then_stream(request, fobj, path, size, *rest):
        with open(f, "ab") as out:
            out.write(b"b" * 1024)
        return await real(request, fobj, path, size, *rest)

    with patch(f"{_FILES}._stream_unscanned_download", grow_then_stream):
        status, body, _ = await _get(f)
    assert status == 200
    assert body == b"a" * 1024


async def _get_streamed(path):
    """GET a large download; returns (status, bytes received, ended short)."""
    import aiohttp

    received = bytearray()
    short = False
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(path)):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download", params={"path": str(path)})
            try:
                async for chunk in resp.content.iter_any():
                    received.extend(chunk)
            except aiohttp.ClientPayloadError:
                short = True
            return resp.status, bytes(received), short


@pytest.mark.asyncio
async def test_a_stalled_chunk_read_holds_no_default_worker_and_ends_the_stream(
    tmp_path, mock_sel, small_threshold
):
    """A read that never returns runs on the transfer pool and is cut off."""
    import threading

    f = tmp_path / "huge.bin"
    f.write_bytes(b"x" * 2048)
    release = threading.Event()
    ran_on: list[str] = []

    def hung_read(fobj, n):
        ran_on.append(threading.current_thread().name)
        release.wait()
        return b""

    try:
        with (
            patch(f"{_FILES}._download_read_chunk", hung_read),
            patch(f"{_FILES}._DOWNLOAD_CHUNK_STALL_SECS", 0.2),
        ):
            status, body, short = await _get_streamed(f)
    finally:
        release.set()
    assert status == 200
    assert short and body == b""
    assert ran_on and ran_on[0].startswith("mc-pathxfer")
    assert "unscanned_large_file_read_stalled" in _sel_errors(mock_sel)


@pytest.mark.asyncio
async def test_after_a_stall_the_handler_returns_and_the_close_is_deferred(
    tmp_path, mock_sel, small_threshold
):
    """The abandoned read still holds the file, so its close must not be awaited.

    The fake close blocks until released, as a close does behind a read stuck
    holding the buffer lock: a handler that awaited it would never return.
    """
    import threading

    from kiro_crew.dashboard.handlers import files

    f = tmp_path / "huge.bin"
    f.write_bytes(b"x" * 2048)
    release = threading.Event()
    closing = threading.Event()
    close_threads: list[str] = []
    real_fdopen = os.fdopen

    class _Locked(io.BufferedReader):
        def close(self):
            close_threads.append(threading.current_thread().name)
            closing.set()
            release.wait()
            super().close()

    def locked_fdopen(fd, mode="r", *a, **k):
        if mode == "rb":
            return _Locked(io.FileIO(fd, "r"))
        return real_fdopen(fd, mode, *a, **k)

    def hung_read(fobj, n):
        release.wait()
        return b""

    real_probe = files._run_path_probe
    pooled_closes: list[object] = []

    async def spy_probe(fn, *args, **kwargs):
        if getattr(fn, "__name__", "") == "close":
            pooled_closes.append(fn)
        return await real_probe(fn, *args, **kwargs)

    try:
        with (
            patch(f"{_FILES}._download_read_chunk", hung_read),
            patch(f"{_FILES}._DOWNLOAD_CHUNK_STALL_SECS", 0.2),
            patch(f"{_FILES}._run_path_probe", spy_probe),
            patch("os.fdopen", locked_fdopen),
        ):
            # A handler that awaited the blocked close would never return here;
            # the per-test timeout names that hang.
            status, body, short = await _get_streamed(f)
        assert status == 200 and short and body == b""
        assert pooled_closes == []
        assert closing.wait(5)
        assert close_threads == ["file-download-close"]
    finally:
        release.set()


@pytest.mark.asyncio
async def test_a_small_read_past_its_ceiling_defers_the_close(tmp_path, mock_sel):
    """A whole read that outlives its execution ceiling still holds the file.

    The fake read never returns and the fake close blocks until released, as
    one does behind that read's buffer lock: a handler that awaited the close
    on the pool would never answer.
    """
    import threading

    from kiro_crew.dashboard.handlers import files

    f = tmp_path / "notes.txt"
    f.write_text("hello world")
    release = threading.Event()
    reading = threading.Event()
    closing = threading.Event()
    close_threads: list[str] = []
    real_fdopen = os.fdopen

    class _Hung(io.BufferedReader):
        def read(self, n=-1):
            reading.set()
            release.wait()
            return b""

        def close(self):
            close_threads.append(threading.current_thread().name)
            closing.set()
            release.wait()
            super().close()

    def hung_fdopen(fd, mode="r", *a, **k):
        if mode == "rb":
            return _Hung(io.FileIO(fd, "r"))
        return real_fdopen(fd, mode, *a, **k)

    real_probe = files._run_path_probe
    pooled_closes: list[object] = []

    async def spy_probe(fn, *args, **kwargs):
        name = getattr(fn, "__name__", "")
        if name == "close":
            pooled_closes.append(fn)
        if name == "read":
            # Only the read gets the short ceiling: the open before it keeps the
            # real one, so a slow open is never cut off and its file never
            # reaches the event loop's finalizer.
            with patch(f"{_FILES}._PATH_PROBE_EXEC_CEILING_SECS", 0.2):
                return await real_probe(fn, *args, **kwargs)
        return await real_probe(fn, *args, **kwargs)

    try:
        with (
            patch(f"{_FILES}._run_path_probe", spy_probe),
            patch("os.fdopen", hung_fdopen),
        ):
            # A handler that awaited the blocked close would never return here;
            # the per-test timeout names that hang.
            status, _, _ = await _get(f)
        assert reading.is_set()
        assert status == 500
        assert pooled_closes == []
        assert closing.wait(5)
        assert close_threads == ["file-download-close"]
    finally:
        release.set()


@pytest.mark.asyncio
async def test_a_busy_transfer_pool_ends_the_stream(tmp_path, mock_sel, small_threshold):
    from kiro_crew.dashboard.handlers import files

    f = tmp_path / "huge.bin"
    f.write_bytes(b"x" * 2048)
    real_probe = files._run_path_probe

    async def busy_on_chunk(fn, *args, **kwargs):
        if fn is files._download_read_chunk:
            raise files._PathProbeBusy()
        return await real_probe(fn, *args, **kwargs)

    with patch(f"{_FILES}._run_path_probe", busy_on_chunk):
        status, body, short = await _get_streamed(f)
    assert status == 200
    assert short and body == b""
    assert "unscanned_large_file_pool_busy" in _sel_errors(mock_sel)


@pytest.mark.asyncio
async def test_a_busy_pool_closes_the_file_off_the_event_loop(tmp_path, mock_sel):
    """When the transfer pool refuses the close, it still never runs on the loop."""
    import threading

    from kiro_crew.dashboard.handlers import files

    f = tmp_path / "notes.txt"
    f.write_text("hello world")
    real_probe = files._run_path_probe
    real_fdopen = os.fdopen
    closed_on: list[threading.Thread] = []
    closed = threading.Event()

    class _Spy(io.BufferedReader):
        def close(self):
            closed_on.append(threading.current_thread())
            super().close()
            closed.set()

    def spy_fdopen(fd, mode="r", *a, **k):
        if mode == "rb":
            return _Spy(io.FileIO(fd, "r"))
        return real_fdopen(fd, mode, *a, **k)

    async def busy_on_close(fn, *args, **kwargs):
        if getattr(fn, "__name__", "") == "close":
            raise files._PathProbeBusy()
        return await real_probe(fn, *args, **kwargs)

    loop_thread = threading.current_thread()
    with (
        patch(f"{_FILES}._run_path_probe", busy_on_close),
        patch("os.fdopen", spy_fdopen),
    ):
        status, body, _ = await _get(f)
    assert status == 200
    assert body == b"hello world"
    assert closed.wait(5)
    assert closed_on and closed_on[0] is not loop_thread


@pytest.mark.asyncio
async def test_an_open_past_its_ceiling_answers_and_closes_the_late_file_off_the_loop(
    tmp_path, mock_sel
):
    """An open that outlives the probe ceiling answers as a stalled read does, and
    the file it hands back afterwards is closed on a thread of its own.

    The open is held on an event under a zero ceiling, so the handler answers
    while the file does not exist yet; releasing the open then lets the late
    ``_CheckedFile`` arrive in a future nobody awaits, which without a hand-over
    leaves the loop thread's finalizer as its only way to a close.
    """
    import json
    import threading

    f = tmp_path / "notes.txt"
    f.write_text("hello world")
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
        if mode != "rb":
            return real_fdopen(fd, mode, *a, **k)
        opening.set()
        release.wait()
        return _Spy(io.FileIO(fd, "r"))

    loop_thread = threading.current_thread()
    # The patches outlive the response: the open they shape runs on after it.
    with (
        patch(f"{_FILES}._PATH_PROBE_EXEC_CEILING_SECS", 0),
        patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)),
        patch("os.fdopen", held_fdopen),
    ):
        try:
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/file-download", params={"path": str(f)})
                status, raw = resp.status, await resp.read()
            assert status == 500
            assert json.loads(raw) == {"error": "cannot read file", "code": "read_failed"}
            assert "open_stalled" in _sel_errors(mock_sel)
            # The caller has answered; the open it stopped waiting for still runs.
            # Blocking waits on purpose: with the loop held, no loop-side
            # finalizer can close the file, so the close can only come from
            # the off-loop hand-over.
            assert opening.wait(5)
            assert not closed.is_set()
        finally:
            release.set()
        assert closed.wait(5)
    assert [t.name for t in closed_on] == ["file-download-close"]
    assert closed_on[0] is not loop_thread


@pytest.mark.asyncio
async def test_a_small_key_file_is_read_whole_and_served(tmp_path, mock_sel, small_threshold):
    f = tmp_path / "env.txt"
    raw = f"aws_secret_access_key = {_key_shaped(9)}\n".encode()
    f.write_bytes(raw)
    status, body, _ = await _get(f)
    assert status == 200
    assert body == raw
    assert "unscanned_large_file" not in _sel_errors(mock_sel)


@pytest.mark.asyncio
async def test_a_sensitive_path_over_the_threshold_is_refused(
    tmp_path, small_threshold
):
    f = tmp_path / "huge.env"
    f.write_bytes(b"x" * 2048)
    with (
        patch(f"{_FILES}.is_sensitive_path", return_value=True),
        patch("kiro_crew.sel.sel") as m,
    ):
        m.return_value = MagicMock()
        status, _, _ = await _get(f)
    assert status == 403


@pytest.mark.asyncio
async def test_a_non_owner_is_refused_a_large_file(tmp_path, mock_sel, small_threshold):
    f = tmp_path / "huge.bin"
    f.write_bytes(b"x" * 2048)
    req = _owner_request(f, user="slack-user-7")
    req = make_mocked_request(
        "GET",
        f"/api/file-download?path={urllib.parse.quote(str(f))}",
        app=req.app,
    )
    req["user"] = "slack-user-7"
    req["app"] = ""
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f)):
        resp = await api_file_download(req)
    assert resp.status == 403


# --- resolve=1 mirrors api_file_read semantics ---


@pytest.mark.asyncio
async def test_resolve_relative_path_within_project(tmp_path, mock_sel, monkeypatch):
    proj = tmp_path / "project"
    proj.mkdir()
    f = proj / "sub" / "doc.docx"
    f.parent.mkdir()
    f.write_bytes(_DOCX_LIKE_BYTES)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
    # _validate_dashboard_path receives the resolved absolute path
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(f.resolve())):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-download?path=sub/doc.docx&resolve=1")
            assert resp.status == 200
            assert (await resp.read()) == _DOCX_LIKE_BYTES


@pytest.mark.asyncio
async def test_resolve_relative_path_outside_project_rejected(tmp_path, mock_sel, monkeypatch):
    proj = tmp_path / "project"
    proj.mkdir()
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
    async with TestClient(TestServer(_make_app())) as client:
        # ../../etc/passwd would resolve outside proj
        resp = await client.get("/api/file-download?path=../../etc/passwd&resolve=1")
        assert resp.status == 400


# --- Flagged content: the owner gets it as-is ---


def _owner_request(path, *, user: str = "local-app"):
    """A mocked GET with the claims the token middleware would install."""
    app = web.Application()
    app["state"] = NoConfiguredOwner()
    req = make_mocked_request(
        "GET", f"/api/file-download?path={urllib.parse.quote(str(path))}", app=app
    )
    req["user"] = user
    req["app"] = ""
    return req


def _key_shaped(seed: int, length: int = 40) -> str:
    """A key-shaped run, generated so no literal secret sits in the source."""
    alphabet = string.ascii_letters + string.digits + "+/"
    rng = random.Random(seed)
    return "".join(rng.choice(alphabet) for _ in range(length))


def _inline_png_html() -> bytes:
    """A self-contained HTML page with a base64 PNG, the reported file shape."""
    rng = random.Random(17404)
    pixels = b"\x89PNG\r\n\x1a\n" + bytes(rng.randrange(256) for _ in range(900))
    b64 = base64.b64encode(pixels).decode("ascii")
    return f'<html><body><img src="data:image/png;base64,{b64}"></body></html>'.encode()


async def _download(path, **kwargs):
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(path)):
        return await api_file_download(_owner_request(path, **kwargs))


class TestFlaggedDownloadIsServedToTheOwner:
    """Content the scanner would flag downloads for the owner, byte for byte."""

    @pytest.mark.asyncio
    async def test_inline_png_html_is_delivered(self, tmp_path, mock_sel):
        f = tmp_path / "report.html"
        raw = _inline_png_html()
        f.write_bytes(raw)
        resp = await _download(f)
        assert resp.status == 200
        assert resp.body == raw

    @pytest.mark.asyncio
    async def test_non_owner_is_stopped_at_the_front_gate(self, tmp_path, mock_sel):
        f = tmp_path / "report.html"
        f.write_bytes(_inline_png_html())
        resp = await _download(f, user="slack-user-7")
        assert resp.status == 403

    @pytest.mark.asyncio
    async def test_real_key_is_delivered(self, tmp_path, mock_sel):
        f = tmp_path / "env.txt"
        raw = f"aws_secret_access_key = {_key_shaped(1)}\n".encode()
        f.write_bytes(raw)
        resp = await _download(f)
        assert resp.status == 200
        assert resp.body == raw

    @pytest.mark.asyncio
    async def test_wide_encoded_key_is_delivered(self, tmp_path, mock_sel):
        f = tmp_path / "notes.txt"
        raw = f"aws_secret_access_key = {_key_shaped(2)}".encode("utf-16-le")
        f.write_bytes(raw)
        resp = await _download(f)
        assert resp.status == 200
        assert resp.body == raw


def _telegram_shaped() -> str:
    """A bot-token-shaped run, built so no literal token sits in the source."""
    return "123456789:" + _key_shaped(3, 35).replace("+", "_").replace("/", "-")


class TestBinaryDownloadIsServed:
    """Non-UTF-8 bytes download as-is, credential-shaped or not."""

    @pytest.mark.asyncio
    async def test_baseline_jpeg_downloads(self, tmp_path, mock_sel):
        import PIL.Image as image
        f = tmp_path / "shot.jpg"
        image.new("RGB", (64, 36), (120, 30, 200)).save(f, "JPEG")
        resp = await _download(f)
        assert resp.status == 200

    @pytest.mark.asyncio
    async def test_binary_with_telegram_token_is_delivered(self, tmp_path, mock_sel):
        f = tmp_path / "blob.bin"
        raw = b"\xff\xd8\xff\xe0\x80 " + _telegram_shaped().encode() + b" \x80"
        f.write_bytes(raw)
        resp = await _download(f)
        assert resp.status == 200
        assert resp.body == raw


class TestBinaryScanReadsBothProjections:
    """The shared binary scan reads latin-1 AND the replace-decoded UTF-8."""

    @staticmethod
    def _nbsp_bearer() -> bytes:
        # A stray invalid byte, then a UTF-8 no-break space after "Bearer":
        # latin-1 splits C2 A0 into two characters and breaks the match.
        return b"\xff\n" + f"Authorization: Bearer\u00a0opaque-{_key_shaped(4, 12)}\n".encode()

    def test_nbsp_bearer_is_flagged(self):
        from kiro_crew.platform import binary_content_is_flagged

        assert binary_content_is_flagged(self._nbsp_bearer())

    def test_baseline_jpeg_is_not_flagged(self):
        import PIL.Image as image

        from kiro_crew.platform import binary_content_is_flagged
        buf = io.BytesIO()
        image.new("RGB", (64, 36), (120, 30, 200)).save(buf, "JPEG")
        assert not binary_content_is_flagged(buf.getvalue())


class TestTheProbeHandsALateResultOver:
    """``_run_path_probe(on_late_result=...)``, the seam both open paths use."""

    @pytest.mark.asyncio
    async def test_a_result_the_caller_awaits_is_returned_and_never_handed_over(self):
        from kiro_crew.dashboard.handlers import files

        late: list[object] = []
        assert await files._run_path_probe(lambda: "opened", on_late_result=late.append) == "opened"
        assert late == []

    @pytest.mark.asyncio
    async def test_a_cancelled_caller_gets_its_late_result_handed_over_off_the_loop(self):
        """A client that hangs up mid-open cancels the await; the open runs on and
        its result goes to the callback on the worker's thread, not the loop's."""
        import asyncio
        import threading

        from kiro_crew.dashboard.handlers import files
        from kiro_crew.testing.wait import async_wait_until

        entered, release, handed = threading.Event(), threading.Event(), threading.Event()
        late: list[tuple[object, threading.Thread]] = []

        def held_open() -> str:
            entered.set()
            release.wait()
            return "opened"

        def on_late(result: str) -> None:
            late.append((result, threading.current_thread()))
            handed.set()

        task = asyncio.ensure_future(files._run_path_probe(held_open, on_late_result=on_late))
        try:
            await async_wait_until(entered.is_set, describe=lambda: "no worker entered the open")
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not handed.is_set()
        finally:
            release.set()
        assert handed.wait(5)
        assert [result for result, _ in late] == ["opened"]
        assert late[0][1] is not threading.current_thread()

    @pytest.mark.asyncio
    async def test_a_result_already_parked_when_the_wait_ends_is_handed_over_at_once(
        self, monkeypatch
    ):
        """The worker can park its result before the ceiling fires and before the
        pool future's state reaches the loop: the hand-over then runs inline, on
        the loop thread, which is why the file routes' callbacks spawn a thread."""
        import threading

        from kiro_crew.dashboard.handlers import files

        async def parked_then_timed_out(fn, *args, **kwargs):
            fn(*args)
            raise TimeoutError

        monkeypatch.setattr(files.executors, "run_in_cron_pool", parked_then_timed_out)
        late: list[tuple[object, threading.Thread]] = []
        with pytest.raises(TimeoutError):
            await files._run_path_probe(
                lambda: "opened",
                on_late_result=lambda result: late.append((result, threading.current_thread())),
            )
        assert late == [("opened", threading.current_thread())]

    @pytest.mark.asyncio
    async def test_the_route_callbacks_never_close_on_the_thread_that_runs_them(self):
        """What makes an inline hand-over safe: both callbacks give the close a
        thread of its own, whatever thread they are called on."""
        import threading

        from kiro_crew.dashboard.handlers import files

        class _Spy(io.BytesIO):
            def __init__(self) -> None:
                super().__init__(b"")
                self.closed_on: list[threading.Thread] = []
                self.done = threading.Event()

            def close(self) -> None:
                self.closed_on.append(threading.current_thread())
                super().close()
                self.done.set()

        download, media = _Spy(), _Spy()
        files._close_late_checked_file(files._CheckedFile("/a/notes.txt", download, 0))
        files._close_late_media(("ok", media, 0, "video/mp4", "/a/demo.mp4"))
        files._close_late_checked_file(files._OpenDenied("not_found", "/a/missing"))
        files._close_late_media(("refused", "not_found", "/a/missing"))
        assert download.done.wait(5) and media.done.wait(5)
        assert [t.name for t in download.closed_on] == ["file-download-close"]
        assert [t.name for t in media.closed_on] == ["file-stream-close"]
        assert threading.current_thread() not in download.closed_on + media.closed_on
