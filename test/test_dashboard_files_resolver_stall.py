"""The dashboard file routes answer a sensitive-path resolver stall as a retryable 503.

When every ``mc-pathres`` child stays leased past the resolve budget, the
sensitive-path gate cannot judge any path and refuses it fail-closed
(``StallCause.POOL_SATURATED``). The routes must keep refusing, and must say
"retry shortly" rather than "invalid or forbidden path": the same coded 503 they
give when their own probe pool is full.

The stall is forced at the seam a loaded host hits: the calling-thread submission
to the resolver pool raises a plain ``TimeoutError``, which the resolver reads as
"no child took the request". Every test asserts the file's bytes never reach the
response, and a credential file is checked with and without the stall.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.security import paths_resolver as _paths_resolver

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="os.O_NOFOLLOW does not exist on Windows, so file-raw and file-download cannot run",
)

_SECRET = b"fake-ssh-key stall-proof-body"
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32 + b"stall-proof-image"


def _saturated(*_args, **_kwargs):
    raise TimeoutError("no resolver child took the request")


@pytest.fixture()
def saturated_resolver():
    """Every bounded sensitive-path resolution sees a saturated pool."""
    with patch("kiro_crew.security.paths_resolver._resolve_on_calling_thread", _saturated):
        yield


@pytest.fixture()
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.files._sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


@pytest.fixture()
def home(tmp_path):
    """``tmp_path/home`` as ``$HOME``, with a credential and a workspace link to it."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_bytes(_SECRET)
    ws = home / "ws"
    ws.mkdir()
    (ws / "notes.md").write_bytes(b"plain notes")
    (ws / "pic.png").write_bytes(_PNG)
    os.symlink(home / ".ssh" / "id_rsa", ws / "key.md")
    with (
        patch("os.path.expanduser", side_effect=lambda p: p.replace("~", str(home), 1)),
        patch("pathlib.Path.home", return_value=home),
    ):
        yield home


@pytest.fixture()
def outbox(home):
    odir = home / "outbox"
    odir.mkdir()
    (odir / "report.txt").write_bytes(b"plain report")
    os.symlink(home / ".ssh" / "id_rsa", odir / "key.txt")
    with patch("kiro_crew.config.loader.outbox_dir", return_value=odir):
        yield odir


def _app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-read", files_mod.api_file_read)
    app.router.add_get("/api/file-raw", files_mod.api_file_raw)
    app.router.add_get("/api/file-download", files_mod.api_file_download)
    app.router.add_post("/api/file-write", files_mod.api_file_write)
    app.router.add_get("/api/outbox/{filename}", files_mod.api_outbox_download)
    return as_owner(app)


async def _call(client: TestClient, route: str, path: str):
    if route == "write":
        return await client.post("/api/file-write", json={"path": path, "content": "overwritten"})
    if route == "head":
        return await client.head("/api/file-read", params={"path": path})
    if route == "outbox":
        return await client.get(f"/api/outbox/{path}")
    return await client.get(f"/api/file-{route}", params={"path": path})


_ROUTES = ["read", "head", "raw", "download", "write"]


def _target(home, route: str, name: str) -> str:
    return str(home / "ws" / ("pic.png" if route == "raw" and name == "notes.md" else name))


async def _assert_retry_shape(resp) -> None:
    assert resp.status == 503
    if resp.method != "HEAD":
        body = await resp.read()
        assert _SECRET not in body
        assert b"stall-proof-image" not in body
        assert b"plain notes" not in body
        assert (await resp.json())["code"] == "path_probe_busy"


class TestOrdinaryFileUnderAStall:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", _ROUTES)
    async def test_answers_retry_not_forbidden(self, route, home, mock_sel, saturated_resolver):
        async with TestClient(TestServer(_app())) as client:
            resp = await _call(client, route, _target(home, route, "notes.md"))
            await _assert_retry_shape(resp)
        # Refused, not written: the stall admits nothing.
        assert (home / "ws" / "notes.md").read_bytes() == b"plain notes"

    @pytest.mark.asyncio
    async def test_outbox_download_answers_retry(self, outbox, mock_sel, saturated_resolver):
        async with TestClient(TestServer(_app())) as client:
            await _assert_retry_shape(await _call(client, "outbox", "report.txt"))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ["read", "raw", "write"])
    async def test_is_served_when_the_resolver_is_free(self, route, home, mock_sel):
        async with TestClient(TestServer(_app())) as client:
            resp = await _call(client, route, _target(home, route, "notes.md"))
            assert resp.status == 200


class TestCredentialFile:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", _ROUTES)
    @pytest.mark.parametrize("name", ["key.md", "../.ssh/id_rsa"])
    async def test_is_never_served_under_a_stall(
        self, route, name, home, mock_sel, saturated_resolver
    ):
        """The stall answer is the one every path gets, so it names no credential."""
        async with TestClient(TestServer(_app())) as client:
            resp = await _call(client, route, os.path.normpath(_target(home, route, name)))
            await _assert_retry_shape(resp)
        assert (home / ".ssh" / "id_rsa").read_bytes() == _SECRET

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", _ROUTES)
    @pytest.mark.parametrize("name", ["key.md", "../.ssh/id_rsa"])
    async def test_stays_refused_when_the_resolver_is_free(self, route, name, home, mock_sel):
        async with TestClient(TestServer(_app())) as client:
            resp = await _call(client, route, os.path.normpath(_target(home, route, name)))
            assert resp.status in (400, 403)
            assert _SECRET not in await resp.read()
        assert (home / ".ssh" / "id_rsa").read_bytes() == _SECRET

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stalled", [False, True])
    async def test_outbox_link_to_it_is_forbidden(self, stalled, outbox, mock_sel):
        """The outbox's own containment check refuses a link out before the gate runs."""
        stall = (
            patch("kiro_crew.security.paths_resolver._resolve_on_calling_thread", _saturated)
            if stalled
            else contextlib.nullcontext()
        )
        with stall:
            async with TestClient(TestServer(_app())) as client:
                resp = await _call(client, "outbox", "key.txt")
                assert resp.status == 403
                assert _SECRET not in await resp.read()


class TestSearchRootUnderAStall:
    """``/api/file-grep`` judges a root the gate reads through an expansion with the
    bounded gate, which a saturated resolver stalls."""

    @staticmethod
    def _grep_app() -> web.Application:
        app = web.Application()
        app.router.add_post("/api/file-grep", files_mod.api_file_grep)
        return as_owner(app)

    @pytest.mark.asyncio
    async def test_ordinary_root_answers_retry(self, home, mock_sel, saturated_resolver):
        root = home / "ws" / "$HOME"
        root.mkdir()
        (root / "a.md").write_bytes(b"plain notes")
        async with TestClient(TestServer(self._grep_app())) as client:
            resp = await client.post("/api/file-grep", json={"q": "plain", "root": str(root)})
            await _assert_retry_shape(resp)

    @pytest.mark.asyncio
    async def test_credential_root_is_refused_when_the_resolver_is_free(self, home, mock_sel):
        async with TestClient(TestServer(self._grep_app())) as client:
            resp = await client.post(
                "/api/file-grep", json={"q": "stall", "root": str(home / ".ssh")}
            )
            assert resp.status == 403
            assert _SECRET not in await resp.read()


class TestDirectoryUploadUnderAStall:
    @staticmethod
    def _upload_app() -> web.Application:
        app = web.Application()
        app.router.add_post("/api/directory-upload", files_mod.api_directory_upload)
        return as_owner(app)

    @staticmethod
    async def _upload(client: TestClient, directory) -> object:
        form = aiohttp.FormData()
        form.add_field("file", b"uploaded", filename="new.md", content_type="text/plain")
        return await client.post("/api/directory-upload", params={"dir": str(directory)}, data=form)

    @pytest.mark.asyncio
    async def test_directory_answers_retry(self, home, mock_sel, saturated_resolver):
        async with TestClient(TestServer(self._upload_app())) as client:
            await _assert_retry_shape(await self._upload(client, home / "ws"))
        assert not (home / "ws" / "new.md").exists()

    @pytest.mark.asyncio
    async def test_destination_answers_retry(self, home, mock_sel, saturated_resolver):
        """The directory passes (a stand-in validator) and the destination's check stalls."""
        ws = str(home / "ws")
        real = files_mod._validate_dashboard_path

        def directory_only(raw: str, **kwargs):
            return ws if raw == ws else real(raw, **kwargs)

        with patch.object(files_mod, "_validate_dashboard_path", directory_only):
            async with TestClient(TestServer(self._upload_app())) as client:
                await _assert_retry_shape(await self._upload(client, home / "ws"))
        assert not (home / "ws" / "new.md").exists()

    @pytest.mark.asyncio
    async def test_credential_directory_is_refused_when_the_resolver_is_free(self, home, mock_sel):
        async with TestClient(TestServer(self._upload_app())) as client:
            resp = await self._upload(client, home / ".ssh")
            assert resp.status == 400
        assert not (home / ".ssh" / "new.md").exists()

    @pytest.mark.asyncio
    async def test_ordinary_directory_is_written_when_the_resolver_is_free(self, home, mock_sel):
        async with TestClient(TestServer(self._upload_app())) as client:
            resp = await self._upload(client, home / "ws")
            assert resp.status in (200, 201)
        assert (home / "ws" / "new.md").read_bytes() == b"uploaded"


class TestFileKindsBatchUnderAStall:
    """``/api/file-kinds`` classifies many paths in one probe hop.

    One path whose check stalls reads ``missing`` like any refused path; the rest of
    the batch is still classified, so one dead mount cannot blank every chip in a view.
    The gate sends only its anchors (the home folder) to the resolver and resolves a
    candidate inline, so the stall is scoped to the time the dead path is judged.
    """

    @pytest.mark.asyncio
    async def test_one_stalled_path_does_not_fail_the_batch(self, home, mock_sel):
        dead = home / "ws" / "dead-mount"
        dead.mkdir()
        (dead / "notes.md").write_bytes(b"notes on a dead mount")
        stalled = str(dead / "notes.md")
        ordinary = str(home / "ws" / "notes.md")
        real_resolve = _paths_resolver._resolve_on_calling_thread
        real_read = files_mod._read_request_path
        judging = threading.local()

        def resolve(worker, expanded, timeout):
            if getattr(judging, "dead", False):
                raise TimeoutError("no resolver child took the request")
            return real_resolve(worker, expanded, timeout)

        def read(path, *args, **kwargs):
            judging.dead = path == stalled
            try:
                return real_read(path, *args, **kwargs)
            finally:
                judging.dead = False

        app = as_owner(web.Application())
        app.router.add_post("/api/file-kinds", files_mod.api_file_kinds)
        with (
            patch.object(_paths_resolver, "_resolve_on_calling_thread", resolve),
            patch.object(files_mod, "_read_request_path", read),
        ):
            async with TestClient(TestServer(app)) as client:
                resp = await client.post("/api/file-kinds", json={"paths": [ordinary, stalled]})
                assert resp.status == 200, await resp.text()
                kinds = (await resp.json())["kinds"]
        assert kinds == {ordinary: "file", stalled: "missing"}
