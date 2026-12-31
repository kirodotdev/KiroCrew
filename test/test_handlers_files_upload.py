"""Tests for ``api_upload_file`` (POST /api/upload/file).

The endpoint itself was shipped earlier; what's new in is the
post-write diagnostic block that compares the bytes received in memory
against the bytes that landed on disk and logs sha256 + magic + zipfile
status. The block is wrapped in try/except so a diagnostic-internal
failure can never break an upload, and is only emitted for binary
extensions (DOC + IMAGE), not text. These tests pin both the success path
(match=True, is_zipfile=True for a real zip) and the rejection path
(unsupported extensions short-circuit before the diagnostic runs).
"""

from __future__ import annotations

import errno
import gzip
import io
import logging
import mimetypes
import os
import stat
import sys
import threading
import tracemalloc
import zipfile
from pathlib import Path
from typing import Callable
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
import short_write_fakes
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import platform_compat, platform_compat_files
from kiro_crew.dashboard.handlers.files import _write_file_restricted, api_upload_file
from kiro_crew.testing.links import make_dir_link


def _make_app() -> web.Application:
    app = web.Application()
    app["state"] = MagicMock()
    app.router.add_post("/api/upload/file", api_upload_file)
    return app


@pytest.fixture
def mock_sel():
    """Patch the late-bound ``_sel()`` in handlers.files so SEL audit
    calls in the upload handler don't blow up on a missing global."""
    with patch("kiro_crew.dashboard.handlers.files._sel") as m:
        instance = MagicMock()
        m.return_value = instance
        yield instance


@pytest.fixture
def upload_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect ``_UPLOAD_DIR`` to a per-test tmp path so uploads don't
    pollute the real ``~/.kirocrew/uploads/`` and don't race other tests."""
    target = tmp_path / "uploads"
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.files._UPLOAD_DIR",
        target,
    )
    return target


def _left_behind(caplog: pytest.LogCaptureFixture, folder: Path) -> list[str]:
    """The files directly in *folder* that a cleanup logged as left behind."""
    return [
        str(r.args[0])
        for r in caplog.records
        if r.name == "kiro_crew.dashboard.handlers.files"
        and r.getMessage().startswith("upload.file cleanup left ")
        and Path(r.args[0]).parent == folder
    ]


def _minimal_docx_bytes() -> bytes:
    """Produce just-enough valid ZIP bytes for ``zipfile.is_zipfile`` to
    return True. We don't need a parseable docx — the diagnostic block
    only calls ``zipfile.is_zipfile`` for the ZIP-check, never opens
    the archive."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<types/>")
    return buf.getvalue()


def test_write_file_restricted_preserves_binary_bytes_in_windows_text_mode(
    tmp_path: Path,
) -> None:
    """The upload writer must request ``O_BINARY`` on Windows."""
    from windows_sim import windows_text_mode_write

    destination = tmp_path / "payload.bin"
    payload = bytes(range(32))
    assert b"\n" in payload

    with windows_text_mode_write(match=destination.name) as state:
        _write_file_restricted(destination, payload)

    assert destination.read_bytes() == payload
    assert state["translated"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", short_write_fakes.KINDS)
async def test_an_upload_the_disk_cuts_short_is_stored_whole_or_refused(
    upload_dir: Path, mock_sel, monkeypatch, kind: str
) -> None:
    """``write(2)`` may store part of the file and report the count with no error."""
    payload = b"%PDF-1.7\n" + b"x" * 50_000 + b"\n%%EOF\n"
    form = aiohttp.FormData()
    form.add_field("file", payload, filename="report.pdf", content_type="application/pdf")
    with monkeypatch.context() as patched:
        short_write_fakes.install(patched, upload_dir, kind)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/upload/file", data=form)
            status, body = resp.status, await resp.text()
    if kind == "partial":
        assert status == 200, body
        (stored,) = upload_dir.iterdir()
        assert stored.read_bytes() == payload
    else:
        assert status == 500, body
        assert list(upload_dir.iterdir()) == []


@pytest.mark.parametrize("kind", short_write_fakes.KINDS)
def test_a_write_the_disk_cuts_short_leaves_the_whole_file_or_none(
    tmp_path: Path, monkeypatch, kind: str
) -> None:
    """The writer removes its own file: a cancelled upload's worker thread runs on after
    the request is gone, with no handler left to remove what it wrote."""
    payload = b"%PDF-1.7\n" + b"x" * 50_000 + b"\n%%EOF\n"
    destination = tmp_path / "report.pdf"
    with monkeypatch.context() as patched:
        short_write_fakes.install(patched, tmp_path, kind)
        if kind == "partial":
            _write_file_restricted(destination, payload)
        else:
            with pytest.raises(OSError):
                _write_file_restricted(destination, payload)
    if kind == "partial":
        assert destination.read_bytes() == payload
    else:
        assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["fsync", "close"])
async def test_an_upload_is_refused_when_the_disk_reports_it_is_full_after_the_write(
    upload_dir: Path, mock_sel, monkeypatch, call: str
) -> None:
    """A disk that takes the bytes late, as NFS does, reports that it is full at the sync or
    the close, after every ``write(2)`` has succeeded."""
    form = aiohttp.FormData()
    form.add_field("file", b"x" * 50_000, filename="notes.txt", content_type="text/plain")
    with monkeypatch.context() as patched:
        short_write_fakes.install_late(patched, upload_dir, call)
        async with TestClient(TestServer(_make_app())) as client:
            status = (await client.post("/api/upload/file", data=form)).status
    assert status == 500
    assert list(upload_dir.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [1, 2], ids=["once", "both-times"])
async def test_an_upload_the_disk_cannot_identify_is_removed_or_logged(
    upload_dir: Path, mock_sel, monkeypatch, caplog, failures: int
) -> None:
    """A network disk can make the file and then fail to say which file it is."""
    upload_dir.mkdir()
    real_fstat = os.fstat
    asked = 0

    def fstat(fd: int) -> os.stat_result:
        nonlocal asked
        found = real_fstat(fd)
        if any(os.path.samestat(found, os.stat(entry)) for entry in upload_dir.iterdir()):
            asked += 1
            if asked <= failures:
                raise OSError(errno.EIO, os.strerror(errno.EIO))
        return found

    monkeypatch.setattr(os, "fstat", fstat)
    form = aiohttp.FormData()
    form.add_field("file", b"body\n", filename="notes.txt", content_type="text/plain")
    async with TestClient(TestServer(_make_app())) as client:
        assert (await client.post("/api/upload/file", data=form)).status == 500
    left = [str(path) for path in upload_dir.iterdir()]
    assert len(left) == failures - 1
    assert _left_behind(caplog, upload_dir) == left


def test_a_write_cut_short_in_a_linked_folder_leaves_no_file(tmp_path: Path, monkeypatch) -> None:
    """An uploads folder that is a link to another folder is cleaned up as well."""
    target = tmp_path / "bigger-disk"
    target.mkdir()
    make_dir_link(tmp_path / "uploads", target)
    with monkeypatch.context() as patched:
        short_write_fakes.install(patched, target, "then_enospc")
        with pytest.raises(OSError):
            _write_file_restricted(tmp_path / "uploads" / "report.pdf", b"x" * 50_000)
    assert list(target.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="Windows renames no file open for writing")
@pytest.mark.parametrize("replacement", [b"another writer's file", None], ids=["taken", "gone"])
async def test_an_upload_cut_short_keeps_the_file_that_took_its_name(
    upload_dir: Path, mock_sel, monkeypatch, caplog, replacement: bytes | None
) -> None:
    """A file that takes the upload's name before the write fails is left whole, and
    neither it nor a name that is gone is logged as a file left behind."""
    form = aiohttp.FormData()
    form.add_field("file", b"x" * 50_000, filename="notes.txt", content_type="text/plain")
    with monkeypatch.context() as patched:
        taken = short_write_fakes.install_swap(patched, upload_dir, replacement)
        async with TestClient(TestServer(_make_app())) as client:
            status = (await client.post("/api/upload/file", data=form)).status
    assert status == 500
    (name,) = taken
    assert (name.read_bytes() if name.exists() else None) == replacement
    assert _left_behind(caplog, upload_dir) == []


async def _post_an_upload_cut_short(
    upload_dir: Path, monkeypatch: pytest.MonkeyPatch, held: Callable[[int, str], bool]
) -> tuple[int, int]:
    """POST one upload the disk cuts short; the status and the tries to delete it.

    Each try to delete a file in *upload_dir* asks *held* with the try's number and the
    path, and a true answer refuses it as Windows does for a file a program has open.
    """
    real_unlink = os.unlink
    tries = 0

    def unlink(path, *args, **kwargs):
        nonlocal tries
        if Path(path).parent == upload_dir:
            tries += 1
            if held(tries, str(path)):
                exc = PermissionError(errno.EACCES, "in use", str(path))
                exc.winerror = 32
                raise exc
        return real_unlink(path, *args, **kwargs)

    form = aiohttp.FormData()
    form.add_field("file", b"x" * 50_000, filename="notes.txt", content_type="text/plain")
    with monkeypatch.context() as patched:
        short_write_fakes.install(patched, upload_dir, "then_enospc")
        patched.setattr(platform_compat_files, "_RMTREE_BACKOFF_SECONDS", 0)
        patched.setattr(os, "unlink", unlink)
        async with TestClient(TestServer(_make_app())) as client:
            status = (await client.post("/api/upload/file", data=form)).status
    return status, tries


@pytest.mark.asyncio
@pytest.mark.parametrize("refusals", [2, None], ids=["holder-lets-go", "stays-held"])
async def test_the_removal_of_an_upload_cut_short_waits_for_a_program_that_holds_it(
    upload_dir: Path, mock_sel, monkeypatch, caplog, refusals: int | None
) -> None:
    """Windows refuses to delete a file a scanner has open (WinError 32): the removal
    retries, and a file that stays held is logged."""
    status, tries = await _post_an_upload_cut_short(
        upload_dir, monkeypatch, lambda n, _path: refusals is None or n <= refusals
    )
    assert status == 500
    left = [str(p) for p in upload_dir.iterdir()]
    assert _left_behind(caplog, upload_dir) == left
    if refusals is None:
        assert len(left) == 1
    else:
        assert left == []
        assert tries == refusals + 1


@pytest.mark.asyncio
async def test_a_file_that_takes_the_name_between_two_tries_to_remove_an_upload_is_kept(
    tmp_path: Path, upload_dir: Path, mock_sel, monkeypatch, caplog
) -> None:
    """The removal waits between tries, so it checks whose file the name holds before each."""
    other = tmp_path / "other.txt"
    other.write_bytes(b"another writer's file")

    def held_then_taken(n: int, path: str) -> bool:
        if n == 1:
            os.replace(other, path)  # rename-ok: the test swap
        return n == 1

    status, _tries = await _post_an_upload_cut_short(upload_dir, monkeypatch, held_then_taken)
    assert status == 500
    assert [p.read_bytes() for p in upload_dir.iterdir()] == [b"another writer's file"]
    assert _left_behind(caplog, upload_dir) == []


@pytest.mark.asyncio
async def test_upload_docx_emits_match_true_diagnostic(
    upload_dir: Path,
    caplog: pytest.LogCaptureFixture,
    mock_sel,
) -> None:
    """A normal .docx upload must log the diagnostic line with match=True
    and is_zipfile=True.

    This is the primary success path of the diagnostic block and the
    line we'd grep for in production to confirm the upload pipeline
    preserved bytes exactly. Without this assertion, a refactor that
    silently disabled the diagnostic (e.g. by widening the outer
    try/except or short-circuiting the if-block) would go unnoticed
    until the next time someone needed the log to debug a corruption
    report.
    """
    docx = _minimal_docx_bytes()
    form = aiohttp.FormData()
    form.add_field(
        "file",
        docx,
        filename="probe.docx",
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document"
        ),
    )
    with caplog.at_level(
        logging.INFO, logger="kiro_crew.dashboard.handlers.files",
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/upload/file", data=form)
            assert resp.status == 200, await resp.text()
            body = await resp.json()
            assert body.get("paths"), body
    diagnostics = [
        r for r in caplog.records if "upload.file diagnostic" in r.getMessage()
    ]
    assert diagnostics, (
        "Expected an 'upload.file diagnostic' INFO line to be emitted "
        "after a .docx upload; got: "
        f"{[r.getMessage() for r in caplog.records]}"
    )
    msg = diagnostics[0].getMessage()
    # Sent bytes vs disk bytes must agree on the happy path. If they
    # ever don't, that's the signal that the upload pipeline corrupted
    # bytes between read and write — exactly what the diagnostic was
    # added to catch.
    assert "match=True" in msg, msg
    # ZIP magic ``50 4b 03 04`` ('PK\x03\x04'); pinned because the
    # diagnostic always logs the first 4 bytes hex-encoded and a
    # regression that swapped to a different slice would break grep
    # patterns operators rely on.
    assert "magic=504b0304" in msg, msg
    # A real zip body must report is_zipfile=True; the python literal
    # is what %s renders for a bool, not the lowercase JSON form.
    assert "is_zipfile=True" in msg, msg
    # Extension echoes in the line so parsers don't have to infer it.
    assert "ext=.docx" in msg, msg


@pytest.mark.asyncio
async def test_upload_image_emits_diagnostic_without_zip_check(
    upload_dir: Path,
    caplog: pytest.LogCaptureFixture,
    mock_sel,
) -> None:
    """PNG image upload must log the diagnostic with ``is_zipfile=None``.

    The diagnostic runs for both DOC and IMAGE extensions, but the
    is_zipfile check is gated to only the docx/xlsx/pptx/odt/zip set.
    For images, ``is_zip`` is ``None`` (Python's None renders as 'None'
    in %s formatting), and the log line still has to include match=True
    and the magic bytes so an image-corruption report can be triaged
    the same way a docx report can.
    """
    # 1x1 PNG: 8-byte signature + IHDR + IDAT + IEND. The first 8
    # bytes (89 50 4e 47 0d 0a 1a 0a) are PNG's magic; the diagnostic
    # only logs the first 4, so we'll see ``magic=89504e47``.
    png = (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR"
        b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
        b"\x1f\x15\xc4\x89"
        b"\x00\x00\x00\rIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01"
        b"\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    form = aiohttp.FormData()
    form.add_field(
        "file", png, filename="dot.png", content_type="image/png",
    )
    with caplog.at_level(
        logging.INFO, logger="kiro_crew.dashboard.handlers.files",
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/upload/file", data=form)
            assert resp.status == 200, await resp.text()
    diagnostics = [
        r for r in caplog.records if "upload.file diagnostic" in r.getMessage()
    ]
    assert diagnostics, (
        f"Expected diagnostic for image upload; got: "
        f"{[r.getMessage() for r in caplog.records]}"
    )
    msg = diagnostics[0].getMessage()
    assert "match=True" in msg, msg
    # ``%s`` renders Python's None as the literal 'None'; pinning this
    # protects against a refactor that switched to a string sentinel
    # (e.g. 'n/a') and silently broke production log parsers.
    assert "is_zipfile=None" in msg, msg
    assert "magic=89504e47" in msg, msg
    assert "ext=.png" in msg, msg


@pytest.mark.asyncio
async def test_upload_text_skips_diagnostic_block_entirely(
    upload_dir: Path,
    caplog: pytest.LogCaptureFixture,
    mock_sel,
) -> None:
    """A .md upload must not emit the diagnostic — the block is only
    for binary archives where any byte mismatch breaks the file.

    Text uploads write only ASCII/UTF-8, so a sha-mismatch isn't useful
    on its own (and the I/O cost of re-reading every text upload to
    re-hash isn't worth the diagnostic value). This test pins that
    contract: changing the if-block guard would break it.
    """
    form = aiohttp.FormData()
    form.add_field(
        "file",
        b"# Hello\n\nbody\n",
        filename="note.md",
        content_type="text/markdown",
    )
    with caplog.at_level(
        logging.INFO, logger="kiro_crew.dashboard.handlers.files",
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/upload/file", data=form)
            assert resp.status == 200, await resp.text()
    diagnostics = [
        r for r in caplog.records if "upload.file diagnostic" in r.getMessage()
    ]
    assert not diagnostics, (
        f"Did not expect a diagnostic for .md upload; got: "
        f"{[r.getMessage() for r in diagnostics]}"
    )


@pytest.mark.asyncio
async def test_upload_corrupted_docx_emits_zipfile_false_diagnostic(
    upload_dir: Path,
    caplog: pytest.LogCaptureFixture,
    mock_sel,
) -> None:
    """A .docx upload whose bytes aren't a valid zip must log
    is_zipfile=False with match=True.

    This is the actual failure mode the diagnostic was built to catch:
    the file arrived corrupted (or wasn't a real .docx to begin with),
    but the upload pipeline preserved bytes correctly. ``match=True``
    plus ``is_zipfile=False`` is the fingerprint that points at the
    SOURCE of the file (pre-upload corruption, wrong file masquerading
    as .docx) rather than at the upload handler. Without this test,
    the if-block could regress to skip ``zipfile.is_zipfile`` entirely
    and we'd never know the diagnostic stopped surfacing the corrupted
    case it exists to surface.
    """
    # Plausible-but-wrong .docx body: ASCII text, not a zip archive.
    # First 4 bytes are 'this' -> 74686973 hex; matches the
    # _parse_docx error-message test in test_writing_review.py for
    # consistency across the upload + parse code paths.
    bogus = b"this is not a zip archive\n"
    form = aiohttp.FormData()
    form.add_field(
        "file",
        bogus,
        filename="bogus.docx",
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document"
        ),
    )
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        # A .docx whose bytes aren't a valid zip is REJECTED at the upload
        # boundary by the magic-byte content gate (CWE-434), before any write —
        # a bogus / masquerading file never reaches disk.
        assert resp.status == 400, await resp.text()
        body = await resp.json()
        assert "does not match its type" in body["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extension", "content_type"),
    [
        (".dotx", "application/vnd.openxmlformats-officedocument.wordprocessingml.template"),
        (".xltx", "application/vnd.openxmlformats-officedocument.spreadsheetml.template"),
        (".potx", "application/vnd.openxmlformats-officedocument.presentationml.template"),
    ],
)
async def test_upload_ooxml_template_is_accepted_and_zip_checked(
    upload_dir: Path,
    caplog: pytest.LogCaptureFixture,
    mock_sel,
    extension: str,
    content_type: str,
) -> None:
    """An OOXML template uploads like its base format, under the same ZIP check."""
    async with TestClient(TestServer(_make_app())) as client:
        form = aiohttp.FormData()
        form.add_field(
            "file", _minimal_docx_bytes(), filename=f"brand{extension}", content_type=content_type
        )
        with caplog.at_level(logging.INFO, logger="kiro_crew.dashboard.handlers.files"):
            resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        saved = Path((await resp.json())["paths"][0])
        assert mimetypes.guess_type(saved.name)[0] == content_type
        diagnostic = [m for r in caplog.records if "upload.file diagnostic" in (m := r.getMessage())]
        assert diagnostic and "is_zipfile=True" in diagnostic[0], diagnostic

        form = aiohttp.FormData()
        form.add_field(
            "file", b"<html>not a zip</html>", filename=f"fake{extension}", content_type=content_type
        )
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 400, await resp.text()
        assert "does not match its type" in (await resp.json())["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extension", "payload"),
    [
        (".htm", b"<!doctype html><title>t</title><p>hi</p>"),
        (".tgz", gzip.compress(b"hello from a tarball", mtime=0)),
    ],
    ids=["htm", "tgz"],
)
async def test_upload_common_alias_is_accepted_like_its_base_type(
    upload_dir: Path,
    mock_sel,
    extension: str,
    payload: bytes,
) -> None:
    """``.htm`` uploads like ``.html`` and ``.tgz`` like ``.gz``, under its gzip check."""
    async with TestClient(TestServer(_make_app())) as client:
        form = aiohttp.FormData()
        form.add_field(
            "file", payload, filename=f"alias{extension}", content_type="application/octet-stream"
        )
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        saved = Path((await resp.json())["paths"][0])
        assert saved.name.endswith(extension)
        assert saved.read_bytes() == payload

        if extension == ".tgz":
            form = aiohttp.FormData()
            form.add_field(
                "file",
                b"<html>not gzip</html>",
                filename="fake.tgz",
                content_type="application/octet-stream",
            )
            resp = await client.post("/api/upload/file", data=form)
            assert resp.status == 400, await resp.text()
            assert "does not match its type" in (await resp.json())["error"]


@pytest.mark.asyncio
async def test_upload_har_is_accepted_as_plain_text(
    upload_dir: Path,
    caplog: pytest.LogCaptureFixture,
    mock_sel,
) -> None:
    """A ``.har`` upload is accepted exactly like ``.json``.

    HAR exports are JSON text, so they ride the text-extension allowlist:
    no magic-byte signature to enforce, and — because HAR files routinely
    carry ``Authorization`` headers, cookies, and session tokens — the
    upload path must NOT log or echo their content. The diagnostic block
    only fires for DOC/IMAGE extensions; this test pins that a .har upload
    succeeds AND stays out of the diagnostic log.
    """
    har_body = (
        b'{"log": {"version": "1.2", "creator": {"name": "devtools"}, '
        b'"entries": []}}'
    )
    form = aiohttp.FormData()
    form.add_field(
        "file",
        har_body,
        filename="session-export.har",
        content_type="application/json",
    )
    with caplog.at_level(
        logging.INFO, logger="kiro_crew.dashboard.handlers.files",
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/upload/file", data=form)
            assert resp.status == 200, await resp.text()
            body = await resp.json()
    # The file landed in the upload dir with its (sanitized) name intact.
    assert body["paths"], body
    saved = Path(body["paths"][0])
    assert saved.name.endswith("_session-export.har")
    assert saved.read_bytes() == har_body
    # No diagnostic (and therefore no content-adjacent logging) for text.
    diagnostics = [
        r for r in caplog.records if "upload.file diagnostic" in r.getMessage()
    ]
    assert not diagnostics, (
        f"Did not expect a diagnostic for .har upload; got: "
        f"{[r.getMessage() for r in diagnostics]}"
    )


@pytest.mark.asyncio
async def test_upload_drawio_is_accepted_as_xml_text(
    upload_dir: Path,
    caplog: pytest.LogCaptureFixture,
    mock_sel,
) -> None:
    """A ``.drawio`` upload is accepted exactly like ``.xml``.

    A draw.io / diagrams.net file is an XML ``mxfile`` container, so it rides
    the text-extension allowlist: no magic-byte signature to enforce, and the
    diagnostic block (DOC/IMAGE only) must not fire for it. This test keeps
    draw.io diagrams exported from the composer uploadable.
    """
    drawio_body = (
        b'<mxfile host="app.diagrams.net"><diagram name="Page-1">'
        b'<mxGraphModel><root><mxCell id="0"/></root></mxGraphModel>'
        b"</diagram></mxfile>"
    )
    form = aiohttp.FormData()
    form.add_field(
        "file",
        drawio_body,
        filename="architecture.drawio",
        content_type="application/xml",
    )
    with caplog.at_level(
        logging.INFO, logger="kiro_crew.dashboard.handlers.files",
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/upload/file", data=form)
            assert resp.status == 200, await resp.text()
            body = await resp.json()
    assert body["paths"], body
    saved = Path(body["paths"][0])
    assert saved.name.endswith("_architecture.drawio")
    assert saved.read_bytes() == drawio_body
    # Text extension: the DOC/IMAGE-only diagnostic block must stay silent.
    diagnostics = [
        r for r in caplog.records if "upload.file diagnostic" in r.getMessage()
    ]
    assert not diagnostics, (
        f"Did not expect a diagnostic for .drawio upload; got: "
        f"{[r.getMessage() for r in diagnostics]}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", [".text", ".xwiki"])
async def test_upload_plain_text_alias_is_accepted(
    upload_dir: Path,
    mock_sel,
    extension: str,
) -> None:
    payload = "Plain UTF-8 text\nUnicode: café 日本語\n".encode()
    form = aiohttp.FormData()
    form.add_field(
        "file",
        payload,
        filename=f"notes{extension}",
        content_type="text/plain",
    )
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    saved = Path(body["paths"][0])
    assert saved.name.endswith(f"_notes{extension}")
    assert saved.read_bytes() == payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "payload"),
    [
        ("table-export.tsv", b"Files\tRecords\tCodec\n51000\t204000\tsnappy\n"),
        ("events.jsonl", b'{"event": "start"}\n{"event": "stop"}\n'),
    ],
)
async def test_upload_tsv_and_jsonl_are_accepted(
    upload_dir: Path,
    mock_sel,
    filename: str,
    payload: bytes,
) -> None:
    form = aiohttp.FormData()
    form.add_field(
        "file",
        payload,
        filename=filename,
        content_type="text/plain",
    )
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    saved = Path(body["paths"][0])
    assert saved.name.endswith(f"_{filename}")
    assert saved.read_bytes() == payload


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", [".rem", ".ret"])
async def test_upload_cnab_rem_ret_is_accepted_as_text(
    upload_dir: Path,
    mock_sel,
    extension: str,
) -> None:
    """CNAB remittance (``.rem``) / return (``.ret``) files upload as text.

    These Brazilian banking (FEBRABAN) interchange files are fixed-width
    ASCII/Latin-1 records with no magic-byte signature, so they ride the
    text-extension allowlist. The payload below is Latin-1 (accented names
    appear in detail segments), which the handler must accept and store
    byte-for-byte — the server never re-encodes an upload.
    """
    # A header record (type 0) plus one detail record carrying a Latin-1
    # accented name, newline-terminated. Encoded as ISO-8859-1, which is how
    # banks emit these files.
    payload = (
        "02RETORNO01COBRANCA       EMPRESA EXEMPLO LTDA\n"
        "1 JOSÉ DA CONCEIÇÃO                 000012345\n"
    ).encode("latin-1")
    form = aiohttp.FormData()
    form.add_field(
        "file",
        payload,
        filename=f"cobranca{extension}",
        content_type="application/octet-stream",
    )
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    saved = Path(body["paths"][0])
    assert saved.name.endswith(f"_cobranca{extension}")
    # Stored byte-for-byte: the Latin-1 bytes are not re-encoded or rejected.
    assert saved.read_bytes() == payload


@pytest.mark.asyncio
async def test_upload_eml_is_accepted_as_text(
    upload_dir: Path,
    mock_sel,
) -> None:
    """A saved email message (``.eml``) uploads as text, stored byte-for-byte.

    The payload is a small multipart MIME message with CRLF line endings and a
    base64 attachment part, the shape mail clients save.
    """
    payload = (
        b"From: Sender <sender@example.com>\r\n"
        b"To: Recipient <recipient@example.com>\r\n"
        b"Subject: Quarterly numbers\r\n"
        b"Date: Mon, 02 Nov 2026 09:00:00 +0000\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="b1"\r\n'
        b"\r\n"
        b"--b1\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"\r\n"
        b"See attached.\r\n"
        b"--b1\r\n"
        b'Content-Type: application/pdf; name="q3.pdf"\r\n'
        b"Content-Transfer-Encoding: base64\r\n"
        b"\r\n"
        b"JVBERi0xLjQK\r\n"
        b"--b1--\r\n"
    )
    form = aiohttp.FormData()
    form.add_field(
        "file",
        payload,
        filename="thread.eml",
        content_type="message/rfc822",
    )
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    saved = Path(body["paths"][0])
    assert saved.name.endswith("_thread.eml")
    assert saved.read_bytes() == payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "content_type", "payload"),
    [
        # A WebVTT transcript as Teams exports it: BOM, WEBVTT header, cues
        # with voice tags, CRLF line endings.
        (
            "standup.vtt",
            "text/vtt",
            "\ufeffWEBVTT\r\n\r\n00:00:01.000 --> 00:00:04.200\r\n"
            "<v Renée>Bonjour, on commence.</v>\r\n".encode("utf-8"),
        ),
        # A SubRip file: numbered cue blocks with comma millisecond separators.
        (
            "standup.srt",
            "application/x-subrip",
            "1\n00:00:01,000 --> 00:00:04,200\nRenée: on commence.\n\n".encode("utf-8"),
        ),
    ],
    ids=["vtt", "srt"],
)
async def test_upload_vtt_srt_transcript_is_accepted_as_text(
    upload_dir: Path,
    mock_sel,
    filename: str,
    content_type: str,
    payload: bytes,
) -> None:
    """Meeting transcripts (``.vtt`` WebVTT, ``.srt`` SubRip) upload as text.

    Stored byte-for-byte: the BOM, CRLF endings and non-ASCII names survive.
    """
    form = aiohttp.FormData()
    form.add_field("file", payload, filename=filename, content_type=content_type)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    saved = Path(body["paths"][0])
    assert saved.name.endswith(f"_{filename}")
    assert saved.read_bytes() == payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        # An Outlook message: an OLE compound file.
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504,
        # A ROS message definition, which is plain text.
        b"std_msgs/Header header\ngeometry_msgs/Pose pose\n",
    ],
    ids=["outlook", "ros-text"],
)
async def test_upload_msg_is_accepted_in_either_form(
    upload_dir: Path,
    mock_sel,
    payload: bytes,
) -> None:
    """A ``.msg`` uploads whether it is an Outlook message or a text file."""
    form = aiohttp.FormData()
    form.add_field(
        "file",
        payload,
        filename="message.msg",
        content_type="application/vnd.ms-outlook",
    )
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    saved = Path(body["paths"][0])
    assert saved.name.endswith("_message.msg")
    assert saved.read_bytes() == payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extension", "payload"),
    [
        (".php", b"<?php echo '<script>alert(1)</script>'; ?>\n"),
        (".sql", b"SELECT id, name FROM users WHERE id = 1;\n"),
        (".kt", b'fun main() { println("hi") }\n'),
        (".swift", b'print("hi")\n'),
        (".cs", b'class P { static void Main() { System.Console.WriteLine("hi"); } }\n'),
        (".vue", b"<template><div>{{ msg }}</div></template>\n<script>export default {}</script>\n"),
        (".toml", b'[package]\nname = "demo"\nversion = "0.1.0"\n'),
    ],
    ids=[".php", ".sql", ".kt", ".swift", ".cs", ".vue", ".toml"],
)
async def test_upload_source_and_config_text_is_accepted_as_text(
    upload_dir: Path,
    mock_sel,
    extension: str,
    payload: bytes,
) -> None:
    """Source and config files with no magic-byte signature upload as text.

    The ``.php`` and ``.vue`` payloads carry markup on purpose: the upload
    boundary stores the bytes exactly as sent and does not interpret them.
    """
    form = aiohttp.FormData()
    form.add_field(
        "file",
        payload,
        filename=f"sample{extension}",
        content_type="application/octet-stream",
    )
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    saved = Path(body["paths"][0])
    assert saved.name.endswith(f"_sample{extension}")
    assert saved.read_bytes() == payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "payload"),
    [
        ("fix.patch", b"--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"),
        ("change.diff", b"diff --git a/a b/a\n--- a/a\n+++ b/a\n"),
        ("payload.exe", b"MZ\x90\x00"),
        ("Makefile", b"all:\n\techo hi\n"),
        ("IMG_0001.HEIC", b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 8),
        ("deck.key", b"PK\x03\x04" + b"\x00" * 26),
        ("capture.mkv", b"\x1a\x45\xdf\xa3" + b"\x00" * 64),
    ],
    ids=[".patch", ".diff", ".exe", "no-extension", ".heic", ".key", ".mkv"],
)
async def test_upload_accepts_any_file_type_and_stores_it_inert(
    upload_dir: Path,
    mock_sel,
    filename: str,
    payload: bytes,
) -> None:
    """Any file type uploads: the bytes are stored as sent, owner-only, with no
    exec bit. Only a KNOWN binary extension has its signature checked."""
    form = aiohttp.FormData()
    form.add_field("file", payload, filename=filename, content_type="application/octet-stream")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    saved = Path(body["paths"][0])
    assert saved.name.endswith(f"_{filename}")
    assert saved.read_bytes() == payload
    if os.name == "posix":
        assert stat.S_IMODE(saved.stat().st_mode) == 0o600


_WEBP_HEAD = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 8
_HEIC_HEAD = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 8


@pytest.mark.asyncio
async def test_upload_jpeg_named_webp_body_is_relabelled_not_refused(
    upload_dir: Path,
    mock_sel,
) -> None:
    """A ``.jpeg`` whose bytes are WebP is stored as ``.webp``.

    Browsers keep the URL's extension on "Save image as" while the body is
    whatever the server negotiated, so a WebP wearing ``.jpeg`` is an
    everyday file, not an attack. The bytes pass the same raster allowlist;
    only the label is corrected, and the returned path carries the true
    suffix so the ACP image inliner reads the right mime from it.
    """
    form = aiohttp.FormData()
    form.add_field("file", _WEBP_HEAD, filename="photo.jpeg", content_type="image/jpeg")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    (path,) = body["paths"]
    assert path.endswith("_photo.webp"), path
    assert Path(path).read_bytes() == _WEBP_HEAD
    assert [p.name for p in upload_dir.iterdir()] == [Path(path).name]


@pytest.mark.asyncio
async def test_upload_jpeg_with_matching_bytes_keeps_its_name(
    upload_dir: Path,
    mock_sel,
) -> None:
    """The relabel is a no-op for a truthful filename."""
    jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 8
    form = aiohttp.FormData()
    form.add_field("file", jpeg, filename="photo.jpeg", content_type="image/jpeg")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    assert body["paths"][0].endswith("_photo.jpeg")


@pytest.mark.asyncio
async def test_upload_jpeg_that_is_heic_names_the_conversion_remedy(
    upload_dir: Path,
    mock_sel,
) -> None:
    """An iPhone HEIC photo wearing ``.jpeg`` is refused with a sentence
    that says what it is and what to do, plus a machine-readable code."""
    form = aiohttp.FormData()
    form.add_field("file", _HEIC_HEAD, filename="IMG_0001.jpeg", content_type="image/jpeg")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 400, await resp.text()
        body = await resp.json()
    assert body["code"] == "content_mismatch"
    assert "HEIC/AVIF" in body["error"]
    assert ".png" in body["error"] and ".jpg" in body["error"]
    assert not upload_dir.exists() or not any(upload_dir.iterdir())


@pytest.mark.asyncio
async def test_upload_html_under_an_image_extension_is_still_refused(
    upload_dir: Path,
    mock_sel,
) -> None:
    """The CWE-434 property survives the relabel: bytes that are no raster
    at all never reach disk under an image extension."""
    form = aiohttp.FormData()
    form.add_field(
        "file", b"<html><script>1</script></html>", filename="x.png", content_type="image/png"
    )
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 400, await resp.text()
        body = await resp.json()
    assert body["code"] == "content_mismatch"
    assert "not really a .png image" in body["error"]
    assert "re-export" in body["error"]
    assert not upload_dir.exists() or not any(upload_dir.iterdir())


@pytest.mark.asyncio
async def test_upload_fits_a_file_system_with_a_short_name_limit(
    upload_dir: Path,
    mock_sel,
    monkeypatch,
) -> None:
    """On eCryptfs (NAME_MAX 143) a name under the fixed 200-byte cap still fits."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.files._name_max", lambda _directory: 143, raising=False
    )
    form = aiohttp.FormData()
    form.add_field("file", b"body\n", filename="a" * 111 + ".txt", content_type="text/plain")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        [stored] = (await resp.json())["paths"]

    stored_name = Path(stored).name
    assert len(stored_name.encode("utf-8")) <= 143
    assert stored_name.endswith(".txt")


@pytest.mark.asyncio
async def test_a_relabelled_upload_still_fits_a_short_name_limit(
    upload_dir: Path,
    mock_sel,
    monkeypatch,
) -> None:
    """A .jpg whose bytes are WebP is stored as .webp, one byte longer, and must still fit."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.files._name_max", lambda _directory: 143, raising=False
    )
    form = aiohttp.FormData()
    form.add_field("file", _WEBP_HEAD, filename="p" * 130 + ".jpg", content_type="image/jpeg")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        [stored] = (await resp.json())["paths"]

    stored_name = Path(stored).name
    assert stored_name.endswith(".webp")
    assert len(stored_name.encode("utf-8")) <= 143


@pytest.mark.asyncio
async def test_a_streamed_video_temp_name_fits_a_short_name_limit(
    upload_dir: Path,
    mock_sel,
    monkeypatch,
) -> None:
    """A streamed part is written under the stored name plus ".part"; that must fit too."""
    from kiro_crew.dashboard import part_stream

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.files._name_max", lambda _directory: 143, raising=False
    )
    temp_names: list[str] = []
    real_init = part_stream._TempSink.__init__

    def recording_init(self, dest: Path) -> None:
        real_init(self, dest)
        temp_names.append(self.tmp.name)

    monkeypatch.setattr(part_stream._TempSink, "__init__", recording_init)
    mp4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00" + bytes(range(256)) * 4
    form = aiohttp.FormData()
    form.add_field("file", mp4, filename="v" * 120 + ".mp4", content_type="video/mp4")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()

    [temp_name] = temp_names
    assert len(temp_name.encode("utf-8")) <= 143


def test_the_stored_name_cap_follows_the_file_system_limit() -> None:
    from kiro_crew.dashboard.file_api.uploads import _fit_stored_name

    # 33 bytes of UUID prefix before the tail, 5 for a streamed part's ".part" after it.
    assert len(_fit_stored_name("a" * 150 + ".txt", 143)) == 143 - 33 - 5
    assert _fit_stored_name("a" * 150 + ".txt", 1024) == "a" * 150 + ".txt"
    assert len(_fit_stored_name("a" * 230 + ".txt", 1024)) == 200


def test_name_max_falls_back_when_the_file_system_cannot_say(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.dashboard.file_api.uploads import _name_max

    def refuse(_path: str, _name: str) -> int:
        raise OSError("not supported")

    assert _name_max(tmp_path) > 0
    monkeypatch.setattr(os, "pathconf", refuse, raising=False)
    assert _name_max(tmp_path) == 255
    monkeypatch.delattr(os, "pathconf", raising=False)
    assert _name_max(tmp_path) == 255


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "filename",
    ["a" * 230 + ".txt", "文件名" * 27 + ".md"],
    ids=["ascii-230", "cjk-243-bytes"],
)
async def test_upload_with_a_name_past_the_file_system_limit_is_stored_shortened(
    upload_dir: Path,
    mock_sel,
    filename: str,
) -> None:
    """A long name is shortened to fit, keeping its extension, instead of a 500."""
    form = aiohttp.FormData()
    form.add_field("file", b"body\n", filename=filename, content_type="text/plain")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()
        [stored] = (await resp.json())["paths"]

    stored_name = Path(stored).name
    assert len(stored_name.encode("utf-8")) <= 255
    assert stored_name.endswith(Path(filename).suffix)
    assert Path(stored).read_bytes() == b"body\n"


@pytest.mark.asyncio
@pytest.mark.skipif(
    platform_compat.IS_WINDOWS, reason="sized by POSIX PATH_MAX; the Windows refusal is below"
)
@pytest.mark.parametrize(
    ("ext", "body"),
    [(".txt", b"body\n"), (".wav", b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 64)],
    ids=["buffered", "streamed-audio"],
)
async def test_an_upload_whose_whole_path_is_too_long_answers_name_too_long(
    tmp_path: Path,
    mock_sel,
    monkeypatch,
    ext: str,
    body: bytes,
) -> None:
    """The stored name fits its cap, but the folder pushes the joined path past the
    host's PATH_MAX: a coded 400 naming the refused length, not a bare 500, and the
    request's earlier file is removed."""
    path_max = os.pathconf(tmp_path, "PC_PATH_MAX")
    upload_dir = tmp_path
    # "/<32-hex uuid>_a.txt" fits in the last 100; the long name, even cut to fit
    # a 143-byte name limit, does not.
    while (room := path_max - 100 - len(str(upload_dir)) - 1) > 0:
        upload_dir /= "d" * min(room, 100)
    upload_dir.mkdir(parents=True)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.files._UPLOAD_DIR", upload_dir)
    form = aiohttp.FormData()
    form.add_field("file", b"short\n", filename="a.txt")
    form.add_field("file", body, filename="a" * 230 + ext)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 400, await resp.text()
        payload = await resp.json()

    assert payload["code"] == "name_too_long"
    audit = mock_sel.log_api_access.call_args.kwargs
    assert audit["outcome"] == "rejected"
    reason, refused_length = audit["resources"].rsplit(":", 1)
    assert reason.endswith("reason:name_too_long")
    assert int(refused_length) >= path_max
    assert f"{refused_length} characters long" in payload["error"]
    assert not any(upload_dir.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("folder_present", "status"), [(True, 400), (False, 500)], ids=["folder", "no-folder"]
)
async def test_a_windows_open_refusing_a_long_path_without_winerror_answers_name_too_long(
    upload_dir: Path,
    mock_sel,
    monkeypatch,
    folder_present: bool,
    status: int,
) -> None:
    """Windows' CRT open reports a too-long path as a bare ENOENT with no ``winerror``;
    while the uploads folder exists that is the path's length, and with the folder gone
    it keeps meaning a missing folder."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

    def refuse(path: Path, _data: bytes) -> None:
        if not folder_present:
            path.parent.rmdir()
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))

    monkeypatch.setattr("kiro_crew.dashboard.handlers.files._write_file_restricted", refuse)
    form = aiohttp.FormData()
    form.add_field("file", b"body\n", filename="a" * 230 + ".txt", content_type="text/plain")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == status, await resp.text()
        if folder_present:
            assert (await resp.json())["code"] == "name_too_long"


def test_a_short_name_is_kept_as_it_is() -> None:
    from kiro_crew.dashboard.file_api.uploads import _fit_stored_name

    assert _fit_stored_name("notes.md") == "notes.md"
    assert _fit_stored_name("é" * 150 + ".txt") == "é" * 98 + ".txt"


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("cafe\u0301.txt", "caf\u00e9.txt"),  # NFD from macOS: composed, not "cafe_"
        ("Bjo\u0308rk n\u0303.png", "Bj\u00f6rk_\u00f1.png"),  # every composable accent
        # A mark with no composed form is kept: the image-path grammar reads it.
        ("\u0939\u093f\u0902\u0926\u0940.png", "\u0939\u093f\u0902\u0926\u0940.png"),
        ("a\ufe0f\u034f\U000e0100.png", "a___.png"),  # a mark that draws nothing is not kept
        ("my report (v2).pdf", "my_report__v2_.pdf"),  # replaced exactly as before
    ],
    ids=["nfd-latin", "nfd-several", "devanagari-kept", "invisible-marks", "ascii-punctuation"],
)
def test_upload_name_composes_accents(filename: str, expected: str) -> None:
    from kiro_crew.dashboard.file_api.uploads import _safe_upload_name

    assert _safe_upload_name(filename) == expected


@pytest.mark.parametrize(
    "filename",
    ["cafe\u0301.png", "\u0939\u093f\u0902\u0926\u0940.png", "\u6587\u4ef6.jpg", "x\u0338.png"],
)
@pytest.mark.parametrize(
    ("grammar", "uploads"),
    [
        ("_POSIX_PATH_RE", "/home/u/.kiro/crew/uploads/"),
        ("_WINDOWS_PATH_RE", "C:\\Users\\u\\.kiro\\crew\\uploads\\"),
    ],
    ids=["posix", "windows"],
)
def test_a_sanitized_image_name_is_still_read_as_an_image_path(
    filename: str, grammar: str, uploads: str
) -> None:
    """Each host's path grammar must read the stored path, or the picture never reaches the model."""
    from kiro_crew import image_refs
    from kiro_crew.dashboard.file_api.uploads import _safe_upload_name

    stored = f"{uploads}{'0' * 32}_{_safe_upload_name(filename)}"

    match = getattr(image_refs, grammar).search(stored)
    assert match is not None and match.group(1) == stored, ascii(stored)


@pytest.mark.parametrize(
    "filename",
    [
        "../../etc/passwd",
        "..",
        "a\\b.txt",
        "..\\..\\x.txt",
        "x\x00y.txt",
        "x\ny.txt",
        "evil\u202etxt.exe",  # right-to-left override
        "a\u2066b\u2069.txt",  # bidi isolates
        "a\u200bb.txt",  # zero-width space
        "\uff0e\uff0e\uff0fx.txt",  # fullwidth dots and solidus
        "\u0338.txt",  # a combining overlay with no base letter
    ],
)
def test_upload_name_keeping_marks_still_drops_separators_and_controls(
    filename: str, tmp_path: Path
) -> None:
    """Keeping combining marks must not let a separator, control or bidi character through."""
    import unicodedata

    from kiro_crew.dashboard.file_api.uploads import _safe_upload_name

    out = _safe_upload_name(Path(filename).name)

    assert "/" not in out and "\\" not in out
    assert not any(unicodedata.category(ch)[0] in "CZ" for ch in out), ascii(out)
    assert unicodedata.normalize("NFC", out) == out
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    dest = upload_dir / f"{'0' * 32}_{out}"
    assert dest.resolve().parent == upload_dir.resolve()


@pytest.mark.asyncio
async def test_upload_with_a_decomposed_accent_is_stored_composed(upload_dir: Path, mock_sel) -> None:
    # Built by hand: a browser sends the name as raw UTF-8, while
    # aiohttp.FormData would percent-encode it before it reached the handler.
    body = (
        b'--b0undary\r\nContent-Disposition: form-data; name="file"; filename="'
        + "cafe\u0301.txt".encode("utf-8")
        + b'"\r\nContent-Type: text/plain\r\n\r\nbody\n\r\n--b0undary--\r\n'
    )
    headers = {"Content-Type": "multipart/form-data; boundary=b0undary"}
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=body, headers=headers)
        assert resp.status == 200, await resp.text()
        [stored] = (await resp.json())["paths"]

    assert Path(stored).name.endswith("caf\u00e9.txt"), ascii(Path(stored).name)


@pytest.mark.asyncio
async def test_upload_destination_check_runs_off_the_event_loop_thread(
    upload_dir: Path, mock_sel, monkeypatch
) -> None:
    """Resolving the destination follows symlinks, which is a blocking
    file-system call; it must run on a worker thread, not the event loop."""
    from kiro_crew.dashboard.handlers import files as files_mod

    main_thread_ident = threading.get_ident()
    seen_idents: list[int] = []
    real_check = files_mod._inside_upload_dir

    def _recording_check(dest: Path, root: Path) -> bool:
        seen_idents.append(threading.get_ident())
        return real_check(dest, root)

    monkeypatch.setattr(files_mod, "_inside_upload_dir", _recording_check)
    form = aiohttp.FormData()
    form.add_field("file", b"body\n", filename="a.txt", content_type="text/plain")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 200, await resp.text()

    assert len(seen_idents) == 1
    assert seen_idents[0] != main_thread_ident


@pytest.mark.asyncio
async def test_upload_destination_outside_the_folder_is_refused(
    upload_dir: Path, mock_sel, monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import files as files_mod

    monkeypatch.setattr(files_mod, "_inside_upload_dir", lambda _dest, _root: False)
    form = aiohttp.FormData()
    form.add_field("file", b"body\n", filename="a.txt", content_type="text/plain")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post("/api/upload/file", data=form)
        assert resp.status == 400
        assert (await resp.json()) == {"error": "Invalid filename"}

    kwargs = mock_sel.log_api_access.call_args.kwargs
    assert kwargs["outcome"] == "rejected"
    assert kwargs["resources"].endswith("reason:path_traversal")
    assert not any(upload_dir.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["/api/upload/file", "/api/directory-upload"])
async def test_a_buffered_upload_is_held_once(upload_dir: Path, mock_sel, route: str) -> None:
    """A second copy of the body would make the peak twice the file."""
    from dashboard_owner_helpers import as_owner

    from kiro_crew.dashboard.handlers.files import api_directory_upload

    size = 8 * 1024 * 1024
    upload_dir.mkdir()
    app = web.Application()
    app.router.add_post("/api/upload/file", api_upload_file)
    app.router.add_post("/api/directory-upload", api_directory_upload)
    async with TestClient(TestServer(as_owner(app))) as client:
        for length in (1, size):  # the first one loads what the route imports
            form = aiohttp.FormData()
            # No name is kept on the body: the client would then hold a copy too.
            form.add_field("file", io.BytesIO(b"x" * length), filename=f"{length}.txt")
            tracemalloc.start()
            try:
                response = await client.post(route, params={"dir": str(upload_dir)}, data=form)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            assert response.status == 200, await response.text()
    stored = [path for path in upload_dir.iterdir() if path.name.endswith(f"{size}.txt")]
    assert [path.stat().st_size for path in stored] == [size]
    assert peak < 1.5 * size
