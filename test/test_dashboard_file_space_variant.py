"""A dashboard file read finds a file whose name differs from the typed one only by a narrow space.

macOS names a screenshot ``Screenshot ... at 4.58.49\u202fPM.png``, with a
narrow no-break space (U+202F) before ``PM``. An agent that retypes the path writes a
plain space, so the typed name does not exist. The shared open prefix
(``_open_checked_file``, asked by ``/api/file-raw``) and the ``/api/file-kinds`` probe of a
picture name then look in the same folder for the one
entry whose name is equal once U+202F and U+00A0 read as a plain space, and serve it
through every check a typed path gets. None or several matches answer 404 as before.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard import handlers
from kiro_crew.dashboard.handlers import (
    api_file_download,
    api_file_kinds,
    api_file_raw,
    api_file_read,
    api_file_write,
)

# A minimal valid 1x1 PNG.
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01"
    b"\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)
_REAL = "Screenshot 2026-12-31 at 4.58.49\u202fPM.png"
_TYPED = "Screenshot 2026-12-31 at 4.58.49 PM.png"


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-raw", api_file_raw)
    app.router.add_get("/api/file-read", api_file_read)
    app.router.add_get("/api/file-download", api_file_download)
    app.router.add_post("/api/file-kinds", api_file_kinds)
    app.router.add_post("/api/file-write", api_file_write)
    return as_owner(app)


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.sel.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


@pytest.fixture
def shots(tmp_path):
    folder = tmp_path / "Desktop"
    folder.mkdir()
    (folder / _REAL).write_bytes(_PNG)
    # Resolved, because the checks see the validated path: on macOS tmp_path sits
    # under /var, which the validator resolves to /private/var.
    return type(folder)(os.path.realpath(folder))


@pytest.mark.asyncio
async def test_the_picture_bytes_and_chip_find_the_narrow_space_file(shots, mock_sel):
    typed = str(shots / _TYPED)
    async with TestClient(TestServer(_make_app())) as client:
        raw = await client.get("/api/file-raw", params={"path": typed})
        raw_body = await raw.read()
        raw_head = await client.head("/api/file-raw", params={"path": typed})
        kinds = await client.post("/api/file-kinds", json={"paths": [typed]})
        kinds_body = await kinds.json()

    assert raw.status == 200, raw_body
    assert raw_body == _PNG
    assert raw.headers["Content-Type"] == "image/png"
    assert raw_head.status == 200
    assert kinds_body == {"kinds": {typed: "file"}}


@pytest.mark.asyncio
async def test_the_editor_read_and_download_keep_the_typed_name(shots, mock_sel):
    # Only a picture's bytes and its chip take the retry: an editor buffer, its
    # watch and its save, and a download, never bind to a file they do not name.
    typed = str(shots / _TYPED)
    async with TestClient(TestServer(_make_app())) as client:
        read = await client.get("/api/file-read", params={"path": typed})
        head = await client.head("/api/file-read", params={"path": typed})
        download = await client.get("/api/file-download", params={"path": typed})
    assert read.status == 404
    assert head.status == 404
    assert download.status == 404


@pytest.mark.asyncio
async def test_a_typed_name_that_exists_is_served_as_itself(shots, mock_sel):
    (shots / _TYPED).write_bytes(_PNG + b"typed")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": str(shots / _TYPED)})
        body = await resp.read()
    assert resp.status == 200
    assert body == _PNG + b"typed"


@pytest.mark.asyncio
async def test_two_matches_answer_404(shots, mock_sel):
    (shots / "Screenshot 2026-12-31 at 4.58.49\u00a0PM.png").write_bytes(_PNG)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": str(shots / _TYPED)})
        kinds = await client.post("/api/file-kinds", json={"paths": [str(shots / _TYPED)]})
        kinds_body = await kinds.json()
    assert resp.status == 404
    assert kinds_body == {"kinds": {str(shots / _TYPED): "missing"}}


@pytest.mark.asyncio
async def test_no_match_answers_the_same_404(shots, mock_sel):
    missing = str(shots / "Screenshot 2026-12-31 at 9.00.00 AM.png")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": missing})
        body = await resp.json()
    assert resp.status == 404
    assert body == {"error": "not found"}


@pytest.mark.asyncio
async def test_a_matching_folder_is_not_a_file(shots, mock_sel):
    (shots / _REAL).unlink()
    (shots / _REAL).mkdir()
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": str(shots / _TYPED)})
    assert resp.status == 404


@pytest.mark.asyncio
async def test_a_refused_match_answers_404_not_its_refusal(shots, mock_sel, monkeypatch):
    real = str(shots / _REAL)
    gate = handlers.files.is_sensitive_path
    monkeypatch.setattr(handlers.files, "is_sensitive_path", lambda p: p == real or gate(p))
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": str(shots / _TYPED)})
        body = await resp.json()
    assert resp.status == 404
    assert body == {"error": "not found"}


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
@pytest.mark.asyncio
async def test_a_link_match_is_not_taken(shots, tmp_path, mock_sel):
    (shots / _REAL).unlink()
    target = tmp_path / "elsewhere.png"
    target.write_bytes(_PNG)
    os.symlink(target, shots / _REAL)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": str(shots / _TYPED)})
        kinds = await client.post("/api/file-kinds", json={"paths": [str(shots / _TYPED)]})
        kinds_body = await kinds.json()
    assert resp.status == 404
    assert kinds_body == {"kinds": {str(shots / _TYPED): "missing"}}


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
@pytest.mark.asyncio
async def test_a_dangling_link_at_the_typed_name_is_answered_as_today(shots, tmp_path, mock_sel):
    os.symlink(tmp_path / "gone" / _TYPED, shots / _TYPED)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": str(shots / _TYPED)})
    assert resp.status == 404


@pytest.mark.asyncio
async def test_a_busy_check_of_the_match_answers_the_typed_404(shots, mock_sel, monkeypatch):
    real = str(shots / _REAL)
    gate = handlers.files.is_sensitive_path

    def busy_for_the_match(p):
        if p == real:
            raise handlers.files._PathProbeBusy()
        return gate(p)

    monkeypatch.setattr(handlers.files, "is_sensitive_path", busy_for_the_match)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": str(shots / _TYPED)})
        body = await resp.json()
    assert resp.status == 404
    assert body == {"error": "not found"}


@pytest.mark.asyncio
async def test_the_probe_refuses_what_the_read_refuses(shots, mock_sel, monkeypatch):
    real = str(shots / _REAL)
    typed = str(shots / _TYPED)
    gate = handlers.files.is_sensitive_path
    monkeypatch.setattr(handlers.files, "is_sensitive_path", lambda p: p == real or gate(p))
    async with TestClient(TestServer(_make_app())) as client:
        head = await client.head("/api/file-raw", params={"path": typed})
        kinds = await client.post("/api/file-kinds", json={"paths": [typed]})
        kinds_body = await kinds.json()
    assert head.status == 404
    assert kinds_body == {"kinds": {typed: "missing"}}


@pytest.mark.asyncio
async def test_a_no_break_space_name_is_found_too(tmp_path, mock_sel):
    (tmp_path / "Screen Recording 2026-12-31 at 4.58.49\u00a0PM.png").write_bytes(_PNG)
    typed = str(tmp_path / "Screen Recording 2026-12-31 at 4.58.49 PM.png")
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": typed})
        body = await resp.read()
    assert resp.status == 200
    assert body == _PNG


def test_the_shared_open_keeps_the_typed_name_unless_asked(shots):
    typed = str(shots / _TYPED)
    kept = handlers.files._open_checked_file(typed, tool_name="file_diff")
    assert isinstance(kept, handlers.files._OpenDenied)
    assert kept.code == "not_found"
    served = handlers.files._open_checked_file(typed, tool_name="file_raw", space_variant=True)
    assert isinstance(served, handlers.files._CheckedFile)
    served.file.close()


@pytest.mark.asyncio
async def test_a_refused_typed_path_lists_nothing(shots, mock_sel, monkeypatch):
    typed = str(shots / _TYPED)
    gate = handlers.files.is_sensitive_path
    monkeypatch.setattr(handlers.files, "is_sensitive_path", lambda p: p == typed or gate(p))
    listed = MagicMock(side_effect=AssertionError("listed a refused folder"))
    monkeypatch.setattr(handlers.files, "space_variant_sibling", listed)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": typed})
    assert resp.status == 403
    listed.assert_not_called()


@pytest.mark.asyncio
async def test_a_save_to_the_typed_name_never_writes_the_match(shots, mock_sel):
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.post(
            "/api/file-write", json={"path": str(shots / _TYPED), "content": "overwritten"}
        )
    assert resp.status == 404
    assert (shots / _REAL).read_bytes() == _PNG
    assert not (shots / _TYPED).exists()


def test_the_listing_is_bounded(tmp_path):
    from kiro_crew.dashboard.file_name_spaces import space_variant_sibling

    (tmp_path / _REAL).write_bytes(_PNG)
    for i in range(5):
        (tmp_path / f"other-{i}").write_bytes(b"")
    typed = str(tmp_path / _TYPED)
    assert space_variant_sibling(typed, max_entries=100) == str(tmp_path / _REAL)
    assert space_variant_sibling(typed, max_entries=2) is None


def test_a_name_not_shaped_like_a_screenshot_lists_nothing(tmp_path, monkeypatch):
    from kiro_crew.dashboard.file_name_spaces import space_variant_sibling

    monkeypatch.setattr(os, "scandir", MagicMock(side_effect=AssertionError("listed")))
    assert space_variant_sibling(str(tmp_path / "plain.png")) is None
    assert space_variant_sibling(str(tmp_path / "notes draft.md")) is None


def test_the_typed_narrow_space_finds_a_plain_space_file(tmp_path):
    from kiro_crew.dashboard.file_name_spaces import space_variant_sibling

    (tmp_path / _TYPED).write_bytes(_PNG)
    assert space_variant_sibling(str(tmp_path / _REAL)) == str(tmp_path / _TYPED)


def test_a_lowercase_pm_name_is_found(tmp_path):
    from kiro_crew.dashboard.file_name_spaces import space_variant_sibling

    (tmp_path / "Screenshot at 4.58.49\u202fpm.png").write_bytes(_PNG)
    found = space_variant_sibling(str(tmp_path / "Screenshot at 4.58.49 pm.png"))
    assert found == str(tmp_path / "Screenshot at 4.58.49\u202fpm.png")


def test_a_document_name_lists_nothing(tmp_path, monkeypatch):
    from kiro_crew.dashboard.file_name_spaces import space_variant_sibling

    (tmp_path / "Report 4.58.49\u202fPM.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(os, "scandir", MagicMock(side_effect=AssertionError("listed")))
    assert space_variant_sibling(str(tmp_path / "Report 4.58.49 PM.md")) is None


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs os.symlink")
@pytest.mark.asyncio
async def test_an_entry_that_turns_into_a_link_after_the_listing_is_not_served(
    shots, tmp_path, mock_sel, monkeypatch
):
    # The listing named a regular file; by the retry's validation it is a link out
    # of the folder. The validated name is then not the listed entry: not served.
    target = tmp_path / "elsewhere.png"
    target.write_bytes(_PNG + b"outside")
    link = shots / _REAL
    link.unlink()
    os.symlink(target, link)
    monkeypatch.setattr(handlers.files, "_space_variant_candidate", lambda path, raw: str(link))
    typed = str(shots / _TYPED)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-raw", params={"path": typed})
        kinds = await client.post("/api/file-kinds", json={"paths": [typed]})
        kinds_body = await kinds.json()
    assert resp.status == 404
    assert kinds_body == {"kinds": {typed: "missing"}}
