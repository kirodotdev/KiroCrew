"""Routes that serve a data-home file send the file their check approved.

The blob proxy, the diagnostics bundle download and the file-diff media side each
check a path and then send it. Sending it by name opens it a second time, so a
name swapped for a link after the check is followed and the link's target is
served. Each swap here happens at the step right after the check, which stands
for a writer winning that race; the response must carry the checked bytes or a
refusal, never the decoy outside the root.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from aiohttp import web, web_fileresponse
from aiohttp.test_utils import make_mocked_coro, make_mocked_request
from apps_routes_coverage_helpers import _setup_env

import kiro_crew.apps.routes as routes_mod
from conftest import requires_symlinks
from kiro_crew.dashboard import opened_file_response
from kiro_crew.dashboard.file_diff import engine
from kiro_crew.dashboard.file_diff import handlers as diff_routes
from kiro_crew.dashboard.handlers import diagnostics as dh

DECOY = b"DECOY-OUTSIDE-ROOT\n"
REAL = b"\x89PNG-real-bytes"


@pytest.fixture(autouse=True)
def _no_sendfile(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A by-name ``web.FileResponse`` sends through the mocked writer, not ``sendfile``.

    So a route that still serves by name shows what it served instead of failing on
    the mocked transport.
    """
    _floor_monkeypatch.setattr(web_fileresponse, "NOSENDFILE", True)


def _writer() -> Mock:
    writer = Mock()
    writer.write_headers = make_mocked_coro(None)
    writer.write = make_mocked_coro(None)
    writer.write_eof = make_mocked_coro(None)
    writer.drain = make_mocked_coro(None)
    return writer


def _request(path: str, *, headers: dict[str, str] | None = None, **kw: Any) -> web.Request:
    return make_mocked_request("GET", path, headers=headers, writer=_writer(), **kw)


async def _served(resp: web.StreamResponse, req: web.Request) -> tuple[int, bytes]:
    """Prepare *resp* for *req* and return its status and the body bytes written."""
    await resp.prepare(req)
    writer = req._payload_writer
    body = b"".join(c.args[0] for c in writer.write.call_args_list if c.args)
    return resp.status, body


def _swap_to_link(path: Path, target: Path) -> None:
    """Replace *path* with a symlink to *target* in one rename."""
    tmp = path.with_name(path.name + ".swap")
    os.symlink(target, tmp)
    os.replace(tmp, path)  # rename-ok: the test plays the racing writer


def _swap_open_file(path: Path, target: Path) -> None:
    try:
        _swap_to_link(path, target)
    except PermissionError:
        if os.name != "nt":
            raise


def _decoy(tmp_path: Path) -> Path:
    outside = tmp_path / "outside"
    outside.mkdir(exist_ok=True)
    decoy = outside / "secret.bin"
    decoy.write_bytes(DECOY)
    return decoy


# -- diagnostics bundle download --------------------------------------------


def _bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    diag = tmp_path / "home" / "diagnostics"
    diag.mkdir(parents=True)
    (diag / "b.zip").write_bytes(REAL)
    monkeypatch.setattr(dh, "config_dir", lambda: tmp_path / "home")
    monkeypatch.setattr(dh, "require_owner_dashboard_request", make_mocked_coro(None))
    monkeypatch.setattr(dh, "_sel", lambda: Mock())
    return diag


def _download_request() -> web.Request:
    return _request("/api/diagnostics/download/b.zip", match_info={"filename": "b.zip"})


@requires_symlinks
@pytest.mark.asyncio
async def test_a_bundle_swapped_for_a_link_after_the_check_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diag = _bundle(tmp_path, monkeypatch)
    decoy = _decoy(tmp_path)
    real_check = dh._servable_bundle_path

    def check_then_swap(filename: str) -> Any:
        found = real_check(filename)
        _swap_open_file(diag / "b.zip", decoy)
        return found

    monkeypatch.setattr(dh, "_servable_bundle_path", check_then_swap)
    req = _download_request()
    status, body = await _served(await dh.api_diagnostics_download(req), req)
    assert DECOY not in body
    assert (status, body) == (200, REAL)


@pytest.mark.asyncio
async def test_a_bundle_hard_linked_to_an_outside_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diag = _bundle(tmp_path, monkeypatch)
    (diag / "b.zip").unlink()
    os.link(_decoy(tmp_path), diag / "b.zip")
    req = _download_request()
    resp = await dh.api_diagnostics_download(req)
    status, body = await _served(resp, req)
    assert DECOY not in body
    assert status == 403


@pytest.mark.asyncio
async def test_a_plain_bundle_still_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bundle(tmp_path, monkeypatch)
    req = _download_request()
    resp = await dh.api_diagnostics_download(req)
    status, body = await _served(resp, req)
    assert (status, body) == (200, REAL)
    assert resp.headers["Content-Type"] == "application/zip"
    assert resp.headers["Content-Length"] == str(len(REAL))


@requires_symlinks
@pytest.mark.asyncio
async def test_a_bundle_swapped_after_its_open_is_sent_from_that_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diag = _bundle(tmp_path, monkeypatch)
    decoy = _decoy(tmp_path)
    real_open = dh.open_checked

    def open_then_swap(path: Path, expected: Path) -> Any:
        fobj = real_open(path, expected)
        _swap_open_file(diag / "b.zip", decoy)
        return fobj

    monkeypatch.setattr(dh, "open_checked", open_then_swap)
    req = _download_request()
    status, body = await _served(await dh.api_diagnostics_download(req), req)
    assert (status, body) == (200, REAL)


# -- registry art blob proxy ------------------------------------------------


_CLONE_URL = "ssh://forge.example/org/acme.git"


def _cached_blob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(routes_mod, "known_registry_repos", lambda: {"acme"})
    monkeypatch.setattr(
        routes_mod,
        "get_registry_app_by_repo",
        lambda repo: {"repo": repo, "gitUrl": _CLONE_URL, "branch": "main"},
    )

    async def _must_not_fetch(*args: Any, **kwargs: Any) -> bool:
        raise AssertionError("a cache hit must not clone")

    monkeypatch.setattr(routes_mod, "_fetch_git_blob", _must_not_fetch)
    assets = (
        routes_mod._blob_cache_dir()
        / routes_mod._blob_cache_key("acme", _CLONE_URL)
        / "main"
        / "assets"
    )
    assets.mkdir(parents=True)
    (assets / "logo.png").write_bytes(REAL)
    return assets


def _blob_request() -> web.Request:
    return _request("/api/apps/blob?repo=acme&path=assets/logo.png&ref=main")


@requires_symlinks
@pytest.mark.asyncio
async def test_blob_proxy_rejects_a_link_to_another_repo_before_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _cached_blob(tmp_path, monkeypatch)
    monkeypatch.setattr(routes_mod, "known_registry_repos", lambda: {"acme", "other"})
    key = routes_mod._blob_cache_key("other", _CLONE_URL)
    assets = routes_mod._blob_cache_dir() / key / "main" / "assets"
    assets.parent.mkdir(parents=True)
    assets.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(
        opened_file_response, "open_checked", Mock(side_effect=AssertionError("unexpected open"))
    )

    audit = Mock()
    monkeypatch.setattr(routes_mod, "sel", lambda: audit)
    req = _request("/api/apps/blob?repo=other&path=assets/logo.png&ref=main")
    resp = await routes_mod.handle_blob_proxy(req)
    assert resp.status == 400
    audit.log_api_access.assert_called_once_with(
        caller="dashboard",
        operation="app_blob_proxy",
        outcome="denied",
        resources="repo=other path=assets/logo.png",
        error="redirected_cache_path",
    )


def _swap_after_touch(monkeypatch: pytest.MonkeyPatch, swap: Any) -> None:
    """Run *swap* right after the serve's mtime touch, the last step before the send."""
    real_touch = routes_mod._touch_served_blob

    def touch_then_swap(cache_path: Path) -> None:
        real_touch(cache_path)
        swap()

    monkeypatch.setattr(routes_mod, "_touch_served_blob", touch_then_swap)


@requires_symlinks
@pytest.mark.asyncio
async def test_a_cached_blob_swapped_for_a_link_after_the_check_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = _cached_blob(tmp_path, monkeypatch)
    decoy = _decoy(tmp_path)
    _swap_after_touch(monkeypatch, lambda: _swap_to_link(assets / "logo.png", decoy))
    req = _blob_request()
    status, body = await _served(await routes_mod.handle_blob_proxy(req), req)
    assert DECOY not in body
    assert status == 404


@requires_symlinks
@pytest.mark.asyncio
async def test_a_blob_folder_swapped_for_a_link_after_the_check_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The parent, not the name: the name opens without a link at it, but the real
    # path read off the descriptor is outside the checked folder.
    assets = _cached_blob(tmp_path, monkeypatch)
    decoy = _decoy(tmp_path)
    (decoy.parent / "logo.png").write_bytes(DECOY)

    def swap_folder() -> None:
        assets.rename(assets.with_name("assets.old"))  # rename-ok: the test plays the racing writer
        os.symlink(decoy.parent, assets)

    _swap_after_touch(monkeypatch, swap_folder)
    req = _blob_request()
    status, body = await _served(await routes_mod.handle_blob_proxy(req), req)
    assert DECOY not in body
    assert status == 404


@requires_symlinks
@pytest.mark.asyncio
async def test_a_cached_blob_swapped_after_its_open_is_sent_from_that_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = _cached_blob(tmp_path, monkeypatch)
    decoy = _decoy(tmp_path)
    real_open = opened_file_response.open_checked

    def open_then_swap(path: Path, expected: Path) -> Any:
        fobj = real_open(path, expected)
        _swap_open_file(assets / "logo.png", decoy)
        return fobj

    monkeypatch.setattr(opened_file_response, "open_checked", open_then_swap)
    req = _blob_request()
    status, body = await _served(await routes_mod.handle_blob_proxy(req), req)
    assert (status, body) == (200, REAL)


@pytest.mark.asyncio
async def test_a_cached_blob_hard_linked_to_an_outside_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = _cached_blob(tmp_path, monkeypatch)
    (assets / "logo.png").unlink()
    os.link(_decoy(tmp_path), assets / "logo.png")
    audit = Mock()
    monkeypatch.setattr(routes_mod, "sel", lambda: audit)
    req = _blob_request()
    status, body = await _served(await routes_mod.handle_blob_proxy(req), req)
    assert DECOY not in body
    assert status == 404
    audit.log_api_access.assert_called_once_with(
        caller="dashboard",
        operation="app_blob_proxy",
        outcome="denied",
        resources="repo=acme path=assets/logo.png",
        error="descriptor_refused",
    )


@pytest.mark.asyncio
async def test_a_plain_cached_blob_is_still_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cached_blob(tmp_path, monkeypatch)
    req = _blob_request()
    resp = await routes_mod.handle_blob_proxy(req)
    status, body = await _served(resp, req)
    assert (status, body) == (200, REAL)
    assert resp.headers["Content-Type"] == "image/png"
    assert resp.headers["Content-Security-Policy"] == "default-src 'none'; sandbox"


# -- file-diff media side ---------------------------------------------------


@requires_symlinks
@pytest.mark.asyncio
async def test_a_media_side_swapped_for_a_link_after_the_check_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = tmp_path / "entry" / "old.raw"
    raw.parent.mkdir()
    raw.write_bytes(REAL)
    decoy = _decoy(tmp_path)

    async def entry(request: web.Request, operation: str) -> tuple[str, None]:
        return "d" * 64, None

    def media_side_then_swap(diff_id: str, side: str) -> engine.MediaSide:
        _swap_to_link(raw, decoy)
        return engine.MediaSide(raw=raw, name="pic.png", content_type="image/png")

    audit = Mock()
    monkeypatch.setattr(diff_routes, "_audit", audit)
    monkeypatch.setattr(diff_routes, "_page_entry", entry)
    monkeypatch.setattr(engine, "media_side", media_side_then_swap)
    req = _request("/api/file-diff/blob?diff_id=" + "d" * 64 + "&side=old")
    status, body = await _served(await diff_routes.api_file_diff_blob(req), req)
    assert DECOY not in body
    assert status == 404
    audit.assert_called_once_with(
        req, "file_diff_blob", "denied", "diff_id=" + "d" * 64, "no_follow_refused"
    )
