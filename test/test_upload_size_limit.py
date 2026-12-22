"""``dashboard.upload_max_mb``: one configurable per-file upload ceiling.

The chat composer's ``POST /api/upload/file`` and the Knowledge page's
``POST /api/knowledge/ingest`` both read the ceiling per request and refuse an
over-cap file with a 413 that names the limit; the Knowledge route is also
bounded by ``knowledge.max_ingest_file_mb``. ``GET /api/dashboard/config``
serves both figures read-only so each page pre-checks and advertises the one its
route enforces.
"""

from __future__ import annotations

import contextlib
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import UPLOAD_MAX_MB_MAX, UPLOAD_MAX_MB_MIN, DashboardConfig
from kiro_crew.dashboard import upload_limits

MB = 1024 * 1024


def _zip_bytes(pad: int = 0) -> bytes:
    """A valid ZIP, optionally padded with a stored member of *pad* bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("readme.txt", "hello")
        if pad:
            zf.writestr("pad.bin", b"\x00" * pad)
    return buf.getvalue()


@pytest.fixture()
def cfg_file(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{}", encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=p):
        yield p


def _set_limit(cfg_file: Path, value: object) -> None:
    cfg_file.write_text(json.dumps({"dashboard": {"upload_max_mb": value}}), encoding="utf-8")


# ---------- config ----------


def test_default_is_100_mb() -> None:
    assert DashboardConfig().upload_max_mb == 100
    assert upload_limits.DEFAULT_UPLOAD_MAX_BYTES == 100 * MB


@pytest.mark.parametrize(
    ("stored", "loaded"),
    [
        (250, 250),
        ("300", 300),
        (0, UPLOAD_MAX_MB_MIN),
        (-5, UPLOAD_MAX_MB_MIN),
        (10**9, UPLOAD_MAX_MB_MAX),
        ("lots", 100),
        (True, 100),
    ],
)
def test_loader_bounds_the_stored_value(cfg_file, stored, loaded) -> None:
    _set_limit(cfg_file, stored)
    assert KiroCrewConfig.load().dashboard.upload_max_mb == loaded


def test_upload_max_bytes_reads_the_config(cfg_file) -> None:
    _set_limit(cfg_file, 7)
    assert upload_limits.upload_max_bytes() == 7 * MB


def test_upload_max_bytes_falls_back_when_config_is_unreadable() -> None:
    with patch.object(KiroCrewConfig, "load", side_effect=OSError("boom")):
        assert upload_limits.upload_max_bytes() == upload_limits.DEFAULT_UPLOAD_MAX_BYTES


# ---------- chat composer upload ----------


@pytest.fixture
def upload_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "uploads"
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files._UPLOAD_DIR", target)
    return target


@pytest.fixture
def files_sel():
    with patch("kiro_crew.dashboard.handlers.files._sel") as sel:
        sel.return_value = MagicMock()
        yield sel.return_value


async def _post_upload(payload: bytes, filename: str) -> tuple[int, dict]:
    from kiro_crew.dashboard.handlers.files import api_upload_file

    app = web.Application()
    app["state"] = MagicMock()
    app.router.add_post("/api/upload/file", api_upload_file)
    form = aiohttp.FormData()
    form.add_field("file", payload, filename=filename, content_type="application/zip")
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/upload/file", data=form)
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_zip_over_the_configured_cap_is_413_naming_the_limit(
    cfg_file, upload_dir, files_sel
) -> None:
    _set_limit(cfg_file, 1)
    status, body = await _post_upload(_zip_bytes(pad=MB + 1024), "project.zip")
    assert status == 413, body
    assert body["code"] == "file_too_large"
    assert "max_mb" not in body
    assert body["error"] == "File too large: project.zip (max 1 MB)"
    # A path names a file on the gateway's machine, not the browser's, so the
    # refusal must not suggest sharing the file by typing its path with @.
    assert "@" not in body["error"]
    assert list(upload_dir.glob("*")) == []


async def _post_upload_to(
    url: str, payload: bytes, filename: str, content_type: str, headers: dict | None = None
) -> tuple[int, dict]:
    """POST through the owner's dashboard session (``as_owner``); an
    ``X-Test-App`` header makes the caller an app token instead."""
    from kiro_crew.dashboard.handlers.files import api_upload_file

    app = web.Application()
    app["state"] = SimpleNamespace(owner_id="")
    app.router.add_post("/api/upload/file", api_upload_file)
    as_owner(app)
    form = aiohttp.FormData()
    form.add_field("file", payload, filename=filename, content_type=content_type)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(url, data=form, headers=headers or {})
        return resp.status, await resp.json()


#: An MP4 ``ftyp`` box: enough for the upload handler's container check.
_MP4_HEADER = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00"


@pytest.mark.asyncio
async def test_upload_anyway_admits_a_file_over_the_configured_limit(
    cfg_file, upload_dir, files_sel
) -> None:
    """``over_limit=1`` admits for one request what the limit refuses; the
    setting itself is untouched."""
    _set_limit(cfg_file, 1)
    payload = _zip_bytes(pad=MB + 1024)
    status, body = await _post_upload_to("/api/upload/file", payload, "big.zip", "application/zip")
    assert status == 413, body
    status, body = await _post_upload_to(
        "/api/upload/file?over_limit=1", payload, "big.zip", "application/zip"
    )
    assert status == 200, body
    assert Path(body["paths"][0]).read_bytes() == payload
    assert KiroCrewConfig.load().dashboard.upload_max_mb == 1
    success = [
        c for c in files_sel.log_api_access.call_args_list if c.kwargs["outcome"] == "success"
    ]
    assert success[-1].kwargs["resources"] == "files:1 over_limit"


@pytest.mark.asyncio
async def test_upload_anyway_stops_at_its_own_ceiling(
    cfg_file, upload_dir, files_sel, monkeypatch
) -> None:
    """Scaled down: past the buffered "Upload anyway" ceiling the request is still
    refused, and the refusal names that ceiling, not the configured limit."""
    _set_limit(cfg_file, 1)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files.UPLOAD_ANYWAY_MAX_BYTES", 2 * MB)
    status, body = await _post_upload_to(
        "/api/upload/file?over_limit=1",
        _zip_bytes(pad=2 * MB + 1024),
        "huge.zip",
        "application/zip",
    )
    assert status == 413, body
    assert body["code"] == "file_too_large"
    assert "(max 2 MB)" in body["error"]
    assert list(upload_dir.glob("*")) == []


@pytest.mark.asyncio
async def test_upload_anyway_raises_a_video_to_the_video_ceiling(
    cfg_file, upload_dir, files_sel, monkeypatch
) -> None:
    """Scaled down: a video over its own limit is refused, lands with
    ``over_limit=1``, and the video ceiling still bounds that request."""
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files._MAX_VIDEO_UPLOAD_BYTES", MB)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files.VIDEO_UPLOAD_ANYWAY_MAX_BYTES", 2 * MB)
    payload = _MP4_HEADER + b"\x00" * (MB + 1024)
    status, body = await _post_upload_to("/api/upload/file", payload, "clip.mp4", "video/mp4")
    assert status == 413, body
    assert body["code"] == "video_too_large"
    status, body = await _post_upload_to(
        "/api/upload/file?over_limit=1", payload, "clip.mp4", "video/mp4"
    )
    assert status == 200, body
    status, body = await _post_upload_to(
        "/api/upload/file?over_limit=1",
        _MP4_HEADER + b"\x00" * (2 * MB + 1024),
        "long.mp4",
        "video/mp4",
    )
    assert status == 413, body
    assert "max 2MB" in body["error"]


@pytest.mark.asyncio
async def test_an_app_token_cannot_lift_the_limit(cfg_file, upload_dir, files_sel) -> None:
    """An app token passes the upload route's owner gate without being judged, so
    ``over_limit=1`` from one changes nothing: the configured limit still holds."""
    _set_limit(cfg_file, 1)
    status, body = await _post_upload_to(
        "/api/upload/file?over_limit=1",
        _zip_bytes(pad=MB + 1024),
        "big.zip",
        "application/zip",
        headers={"X-Test-App": "some-app"},
    )
    assert status == 413, body
    assert body["code"] == "file_too_large"
    assert list(upload_dir.glob("*")) == []


@pytest.mark.parametrize("value", ["0", "true", "yes", ""])
@pytest.mark.asyncio
async def test_only_over_limit_1_lifts_the_limit(cfg_file, upload_dir, files_sel, value) -> None:
    _set_limit(cfg_file, 1)
    status, body = await _post_upload_to(
        f"/api/upload/file?over_limit={value}",
        _zip_bytes(pad=MB + 1024),
        "big.zip",
        "application/zip",
    )
    assert status == 413, body


@pytest.mark.asyncio
async def test_zip_over_the_old_50_mb_line_is_accepted_under_the_new_default(
    cfg_file, upload_dir, files_sel, monkeypatch
) -> None:
    """The reported case: a file past the old fixed cap now lands. Scaled down --
    the old fixed cap is shrunk to 1 MB and the configured default to 2 MB -- so
    the test proves WHICH ceiling the handler consults without a 50 MB body."""
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files._MAX_UPLOAD_BYTES", MB)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files.upload_max_bytes", lambda: 2 * MB)
    payload = _zip_bytes(pad=MB + 1024)
    status, body = await _post_upload(payload, "project.zip")
    assert status == 200, body
    assert Path(body["paths"][0]).read_bytes() == payload


@pytest.mark.asyncio
async def test_upload_diagnostic_hashes_off_the_event_loop(
    cfg_file, upload_dir, files_sel, monkeypatch
) -> None:
    """A ZIP near the raised ceiling must not be hashed and read back on the
    gateway's event loop: every sha256 the handler takes runs on a worker
    thread, and the diagnostic still compares the received and stored bytes."""
    import hashlib
    import sys
    import threading

    from kiro_crew.dashboard.file_api import uploads as uploads_owner
    from kiro_crew.dashboard.handlers import files as files_mod

    real_sha256 = hashlib.sha256
    loop_thread = threading.get_ident()
    calls: list[bool] = []

    def recording_sha256(*args, **kwargs):
        # Only the upload handler's own hashing is judged, not a library's.
        if sys._getframe(1).f_code.co_filename == uploads_owner.__file__:
            calls.append(threading.get_ident() == loop_thread)
        return real_sha256(*args, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", recording_sha256)
    payload = _zip_bytes(pad=4096)
    with patch.object(files_mod.logger, "info") as info:
        status, body = await _post_upload(payload, "project.zip")
    assert status == 200, body
    assert calls, "the diagnostic took no hash"
    assert not any(calls), "a sha256 ran on the event loop thread"
    diag = [c for c in info.call_args_list if "upload.file diagnostic" in str(c.args[0])]
    assert len(diag) == 1
    args = diag[0].args
    assert args[3] == args[4] == len(payload)  # sent_size, disk_size
    assert args[5] == args[6] == real_sha256(payload).hexdigest()
    assert args[7] is True


@pytest.mark.asyncio
async def test_cancellation_during_the_diagnostic_removes_the_stored_file(
    cfg_file, upload_dir, files_sel, monkeypatch
) -> None:
    """The diagnostic is an await after the file is written: a request
    cancelled there (gateway shutdown, client disconnect) must still remove the
    stored file. Simulated by raising CancelledError from the diagnostic, which
    reaches the handler's cleanup deterministically; an empty uploads/ is the
    evidence, since the file exists by the time the diagnostic runs."""
    import asyncio

    from kiro_crew.dashboard.handlers import files as files_mod

    written: list[bool] = []

    def cancelled(dest, *_args) -> None:  # noqa: ANN001
        written.append(dest.exists())
        raise asyncio.CancelledError()

    # The handler resolves its helpers through the facade's namespace.
    monkeypatch.setattr(files_mod, "_log_upload_diagnostic", cancelled)
    with contextlib.suppress(BaseException):  # the handler re-raises CancelledError
        await _post_upload(_zip_bytes(pad=4096), "project.zip")
    assert written == [True], "the diagnostic did not run on a stored file"
    assert list(upload_dir.glob("*")) == []


@pytest.mark.asyncio
async def test_cleanup_never_removes_a_directory_found_at_the_stored_path(
    cfg_file, upload_dir, files_sel, monkeypatch
) -> None:
    """The cleanup only wrote a file, so a directory that has taken its path is
    not its own to delete: the contents stay."""
    import asyncio

    from kiro_crew.dashboard.handlers import files as files_mod

    def replaced_then_cancelled(dest, *_args) -> None:  # noqa: ANN001
        dest.unlink()
        dest.mkdir()
        (dest / "keep.txt").write_text("mine", encoding="utf-8")
        raise asyncio.CancelledError()

    monkeypatch.setattr(files_mod, "_log_upload_diagnostic", replaced_then_cancelled)
    with contextlib.suppress(BaseException):  # the handler re-raises CancelledError
        await _post_upload(_zip_bytes(), "project.zip")
    assert [p.read_text(encoding="utf-8") for p in upload_dir.glob("*/keep.txt")] == ["mine"]


@pytest.mark.asyncio
@pytest.mark.parametrize("refusals", [2, None], ids=["reader-lets-go", "stays-held"])
async def test_cancelled_upload_whose_file_is_held_open_is_audited_and_ends_cancelled(
    cfg_file, upload_dir, files_sel, monkeypatch, refusals
) -> None:
    """Windows refuses to delete a file the diagnostic's thread still reads
    (WinError 32). The cleanup retries, and whether or not the reader lets go
    the audit record is written and the cancel is what the request ends with."""
    import asyncio
    import os

    from kiro_crew import platform_compat_files as files_compat
    from kiro_crew.dashboard.handlers import files as files_mod

    def cancelled(*_args) -> None:  # noqa: ANN002
        raise asyncio.CancelledError()

    real_unlink = os.unlink
    tries: list[str] = []

    def held_unlink(path, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        # Path.unlink also lands here, so the test fails on the unretried delete.
        if Path(path).parent == upload_dir:
            tries.append(str(path))
            if refusals is None or len(tries) <= refusals:
                exc = PermissionError(13, "in use", str(path))
                exc.winerror = 32
                raise exc
        return real_unlink(path, *args, **kwargs)

    ended: list[BaseException] = []

    async def recording(request):  # noqa: ANN001
        try:
            return await files_mod.api_upload_file(request)
        except BaseException as exc:
            ended.append(exc)
            return web.json_response({}, status=500)

    monkeypatch.setattr(files_mod, "_log_upload_diagnostic", cancelled)
    monkeypatch.setattr(files_compat, "_RMTREE_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(os, "unlink", held_unlink)

    app = web.Application()
    app["state"] = MagicMock()
    app.router.add_post("/api/upload/file", recording)
    form = aiohttp.FormData()
    form.add_field("file", _zip_bytes(), filename="project.zip")
    with patch.object(files_mod.logger, "warning") as warning:
        async with TestClient(TestServer(app)) as client:
            await client.post("/api/upload/file", data=form)

    assert [type(exc) for exc in ended] == [asyncio.CancelledError]
    audit = [c.kwargs for c in files_sel.log_api_access.call_args_list]
    assert [(a["outcome"], a["resources"]) for a in audit] == [("error", "files_written:1")]
    left = list(upload_dir.glob("*"))
    warned = [c for c in warning.call_args_list if "cleanup left" in str(c.args[0])]
    if refusals is None:
        assert len(left) == len(warned) == 1
        assert warned[0].args[1] == str(left[0])
    else:
        assert len(tries) == refusals + 1
        assert left == warned == []


@pytest.mark.asyncio
async def test_an_edit_takes_effect_on_the_next_upload(cfg_file, upload_dir, files_sel) -> None:
    payload = _zip_bytes(pad=MB + 1024)
    _set_limit(cfg_file, 1)
    status, _ = await _post_upload(payload, "a.zip")
    assert status == 413
    _set_limit(cfg_file, 2)
    status, body = await _post_upload(payload, "a.zip")
    assert status == 200, body


# ---------- dashboard config ----------


@pytest.fixture()
def config_app(cfg_file):
    from kiro_crew.dashboard.handlers.files import api_dashboard_config

    m = MagicMock()
    with patch("kiro_crew.dashboard.handlers.sel", return_value=m):
        app = web.Application()
        app.router.add_get("/api/dashboard/config", api_dashboard_config)
        app.router.add_put("/api/dashboard/config", api_dashboard_config)
        yield as_owner(app)


@pytest.mark.asyncio
async def test_dashboard_config_serves_the_limit_read_only(config_app, cfg_file) -> None:
    _set_limit(cfg_file, 250)
    async with TestClient(TestServer(config_app)) as client:
        resp = await client.get("/api/dashboard/config")
        body = await resp.json()
        assert body["upload_max_mb"] == 250
        # knowledge.max_ingest_file_mb defaults to 100, below the 250 cap.
        assert body["knowledge_upload_max_mb"] == 100
        assert body["knowledge_upload_max_bytes"] == 100 * 1024 * 1024
        # The settings UI spreads the whole GET body into its PUT: the
        # round-tripped read-only field must not 400 an unrelated save, and a
        # caller-supplied value must not be adopted.
        body["quick_send"] = True
        body["upload_max_mb"] = 1024
        body["knowledge_upload_max_mb"] = 1024
        body["knowledge_upload_max_bytes"] = 1024
        resp = await client.put("/api/dashboard/config", json=body)
        assert resp.status == 200, await resp.text()
    assert KiroCrewConfig.load().dashboard.upload_max_mb == 250


@pytest.mark.asyncio
async def test_dashboard_config_serves_the_video_limit_and_the_anyway_ceilings(
    config_app, cfg_file
) -> None:
    """Every composer checks a video against ``video_upload_max_mb`` before
    sending it, and offers "Upload anyway" only up to the ``_anyway_`` ceilings."""
    from kiro_crew.dashboard.handlers import files as files_mod

    async with TestClient(TestServer(config_app)) as client:
        resp = await client.get("/api/dashboard/config")
        body = await resp.json()
        assert body["video_upload_max_mb"] == files_mod._MAX_VIDEO_UPLOAD_BYTES // MB == 512
        assert body["upload_anyway_max_mb"] == UPLOAD_MAX_MB_MAX
        assert body["video_upload_anyway_max_mb"] == 4096
        # Read-only through the settings PUT, as upload_max_mb is.
        body["quick_send"] = True
        for key in ("video_upload_max_mb", "upload_anyway_max_mb", "video_upload_anyway_max_mb"):
            body[key] = 1
        resp = await client.put("/api/dashboard/config", json=body)
        assert resp.status == 200, await resp.text()


def test_the_anyway_ceilings_are_at_or_above_the_limits_they_lift() -> None:
    from kiro_crew.dashboard.handlers import files as files_mod

    assert upload_limits.UPLOAD_ANYWAY_MAX_BYTES >= UPLOAD_MAX_MB_MAX * MB
    assert upload_limits.VIDEO_UPLOAD_ANYWAY_MAX_BYTES > files_mod._MAX_VIDEO_UPLOAD_BYTES


# ---------- knowledge ingest ----------


class _FakeStore:
    def __init__(self) -> None:
        self.db = MagicMock()
        self._rows: dict[str, dict] = {}

    def get_source_by_uri(self, uri):
        return self._rows.get(uri)

    def add_source(self, *, name, source_type, uri, properties):
        self._rows[uri] = {"id": "sid1"}
        return "sid1"


async def _post_ingest(payload: bytes, filename: str) -> tuple[int, dict]:
    from kiro_crew.dashboard.handlers.knowledge import ingest_file

    app = web.Application()
    app["state"] = SimpleNamespace(knowledge_store=_FakeStore())
    app["knowledge_pipeline"] = SimpleNamespace(
        ingest_file=AsyncMock(),
        reserve_import_budget=AsyncMock(return_value=None),
        release_import_budget=MagicMock(),
        ingestion_in_flight=contextlib.nullcontext,
    )
    app.router.add_post("/api/knowledge/ingest", ingest_file)
    form = aiohttp.FormData()
    form.add_field("file", payload, filename=filename, content_type="text/plain")
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/knowledge/ingest", data=form)
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_knowledge_ingest_enforces_and_names_the_configured_limit(cfg_file) -> None:
    _set_limit(cfg_file, 1)
    with patch("kiro_crew.dashboard.handlers.knowledge.sel") as sel:
        sel.return_value = MagicMock()
        status, body = await _post_ingest(b"a" * (MB + 1), "notes.txt")
    assert status == 413, body
    assert body["error"] == "file too large (max 1 MB)"


@pytest.mark.parametrize(
    ("upload_mb", "ingest_mb", "expected"),
    [
        (200, 100.0, 100 * MB),  # the ingestion cap is the smaller
        (50, 100.0, 50 * MB),  # the upload cap is the smaller
        (200, 0.0, 200 * MB),  # 0 disables the ingestion cap
        (100, 0.5, MB // 2),  # a fractional ingestion cap is honoured
    ],
)
def test_knowledge_ceiling_is_the_smaller_cap(upload_mb, ingest_mb, expected) -> None:
    assert upload_limits.knowledge_ceiling_bytes(upload_mb, ingest_mb) == expected


def test_bytes_to_mb_figure() -> None:
    assert upload_limits.bytes_to_mb_figure(100 * MB) == 100
    assert upload_limits.bytes_to_mb_figure(MB // 2) == 0.5
    assert upload_limits.bytes_to_mb_figure(1) == 0.1


def test_knowledge_upload_max_bytes_falls_back_when_config_is_unreadable() -> None:
    with patch("kiro_crew.config.loader.KiroCrewConfig.load", side_effect=RuntimeError("boom")):
        assert upload_limits.knowledge_upload_max_bytes() == upload_limits.DEFAULT_UPLOAD_MAX_BYTES


@pytest.mark.asyncio
async def test_knowledge_ingest_is_bounded_by_max_ingest_file_mb(cfg_file) -> None:
    # A raised upload cap must not let the Knowledge upload accept a file that
    # ingestion then refuses: the route enforces the smaller ingestion cap.
    cfg_file.write_text(
        json.dumps({"dashboard": {"upload_max_mb": 200}, "knowledge": {"max_ingest_file_mb": 1}}),
        encoding="utf-8",
    )
    with patch("kiro_crew.dashboard.handlers.knowledge.sel") as sel:
        sel.return_value = MagicMock()
        status, body = await _post_ingest(b"a" * (MB + 1), "notes.txt")
    assert status == 413, body
    assert body["error"] == "file too large (max 1 MB)"
