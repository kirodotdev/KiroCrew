"""The outbox list and download routes refuse a non-owner dashboard session.

The outbox is one folder holding every file the owner's agents sent. A dashboard
session that is neither the owner nor an admitted teammate (a messaging
allow-list link) gets 403 ``owner_only`` on both routes. Every other caller keeps
what it had: the owner (flagged files unscanned, Range), a Shared Crew teammate,
an app token, a pane-relayed request and an internal caller, each meeting the
content scan exactly as before.
"""

from __future__ import annotations

import base64
import hashlib
import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from teammate_caller import enable_teammates, publish_teammate

from kiro_crew.dashboard.handlers import api_outbox_download, api_outbox_list

OWNER = "owner-synthetic"
CLEAN = "notes.txt"
FLAGGED = "keyfile.txt"


def _pem_text() -> str:
    """Key-SHAPED PEM text, assembled at runtime so no literal header is checked in."""
    rule = "-" * 5
    begin = " ".join(["BEGIN", "RSA", "PRIVATE", "KEY"])
    end = " ".join(["END", "RSA", "PRIVATE", "KEY"])
    body = "\n".join(
        base64.b64encode(hashlib.sha256(f"outbox-gate-{i}".encode()).digest() * 2).decode()
        for i in range(4)
    )
    return f"{rule}{begin}{rule}\n{body}\n{rule}{end}{rule}\n"


@pytest.fixture
def outbox() -> Iterator[Path]:
    # A short ``tempfile`` base, as test_outbox_binary.py explains: macOS's
    # ``tmp_path`` carries a high-entropy segment the name scan refuses.
    with tempfile.TemporaryDirectory() as tmp:
        odir = Path(tmp) / "outbox"
        odir.mkdir()
        (odir / CLEAN).write_bytes(b"hello outbox\n")
        (odir / FLAGGED).write_bytes(_pem_text().encode())
        with patch("kiro_crew.config.loader.outbox_dir", return_value=odir):
            yield odir


@pytest.fixture
def quiet_sel() -> Iterator[None]:
    with (
        patch("kiro_crew.dashboard.handlers.files._sel", return_value=MagicMock()),
        patch("kiro_crew.sel.sel", return_value=MagicMock()),
    ):
        yield


def _app() -> web.Application:
    app = web.Application()
    state = MagicMock(_slots={})
    state.owner_id = OWNER
    app["state"] = state
    return app


def _request(
    path: str,
    *,
    app_claim: str | None = "",
    user: str = OWNER,
    headers: dict[str, str] | None = None,
    teammate: bool = False,
) -> web.Request:
    """A request carrying the claims token auth publishes.

    ``app_claim=""`` is a dashboard session, a name is an app token, and ``None``
    leaves the claim absent, as token auth does for an internal caller.
    """
    filename = path.rsplit("/", 1)[-1]
    match_info = {"filename": filename} if path != "/api/outbox" else {}
    req = make_mocked_request("GET", path, headers=headers, match_info=match_info, app=_app())
    if teammate:
        publish_teammate(req)
        return req
    if app_claim is not None:
        req["app"] = app_claim
        req["user"] = user
        if app_claim == "":
            req["is_dashboard_user"] = True
    return req


def _json(resp: web.StreamResponse) -> Any:
    assert isinstance(resp, web.Response) and resp.body is not None
    return json.loads(bytes(resp.body))


@pytest.mark.asyncio
@pytest.mark.usefixtures("outbox", "quiet_sel")
class TestNonOwnerSessionRefused:
    async def test_list_is_403_owner_only(self) -> None:
        resp = await api_outbox_list(_request("/api/outbox", user="telegram:4242"))
        assert resp.status == 403
        assert _json(resp)["code"] == "owner_only"

    async def test_download_is_403_owner_only(self) -> None:
        resp = await api_outbox_download(_request(f"/api/outbox/{CLEAN}", user="telegram:4242"))
        assert resp.status == 403
        assert _json(resp)["code"] == "owner_only"


@pytest.mark.asyncio
@pytest.mark.usefixtures("outbox", "quiet_sel")
class TestLegitCallersUnchanged:
    async def test_owner_lists_every_file(self) -> None:
        resp = await api_outbox_list(_request("/api/outbox"))
        assert resp.status == 200
        assert {f["filename"] for f in _json(resp)["files"]} == {CLEAN, FLAGGED}

    async def test_owner_downloads_a_flagged_file_unscanned(self) -> None:
        resp = await api_outbox_download(_request(f"/api/outbox/{FLAGGED}"))
        assert resp.status == 200
        assert isinstance(resp, web.Response)
        assert bytes(resp.body) == _pem_text().encode()

    async def test_owner_range_is_206(self) -> None:
        resp = await api_outbox_download(
            _request(f"/api/outbox/{CLEAN}", headers={"Range": "bytes=0-4"})
        )
        assert resp.status == 206
        assert isinstance(resp, web.Response)
        assert bytes(resp.body) == b"hello"

    async def test_teammate_downloads_and_is_scanned(self, monkeypatch) -> None:
        enable_teammates(monkeypatch)
        ok = await api_outbox_download(_request(f"/api/outbox/{CLEAN}", teammate=True))
        assert ok.status == 200
        flagged = await api_outbox_download(_request(f"/api/outbox/{FLAGGED}", teammate=True))
        assert flagged.status == 400
        listed = await api_outbox_list(_request("/api/outbox", teammate=True))
        assert listed.status == 200

    async def test_app_token_passes_and_is_scanned(self) -> None:
        ok = await api_outbox_download(_request(f"/api/outbox/{CLEAN}", app_claim="demo-app"))
        assert ok.status == 200
        flagged = await api_outbox_download(
            _request(f"/api/outbox/{FLAGGED}", app_claim="demo-app")
        )
        assert flagged.status == 400
        listed = await api_outbox_list(_request("/api/outbox", app_claim="demo-app"))
        assert listed.status == 200

    async def test_pane_relayed_request_passes_and_is_scanned(self) -> None:
        relay = {"X-Kirocrew-Pane-Relay": "1"}
        ok = await api_outbox_download(_request(f"/api/outbox/{CLEAN}", headers=relay))
        assert ok.status == 200
        flagged = await api_outbox_download(_request(f"/api/outbox/{FLAGGED}", headers=relay))
        assert flagged.status == 400

    async def test_internal_caller_passes(self) -> None:
        ok = await api_outbox_download(_request(f"/api/outbox/{CLEAN}", app_claim=None))
        assert ok.status == 200
        listed = await api_outbox_list(_request("/api/outbox", app_claim=None))
        assert listed.status == 200


def test_notify_stays_internal_only() -> None:
    from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS

    assert "/api/outbox/notify" in _STRICT_INTERNAL_API_PATHS


@pytest.mark.asyncio
async def test_delete_stays_405() -> None:
    from kiro_crew.dashboard.routes.taskrunner import register

    app = web.Application()
    register(app)
    req = make_mocked_request("DELETE", f"/api/outbox/{CLEAN}", app=app)
    match = await app.router.resolve(req)
    assert match.http_exception is not None
    assert match.http_exception.status == 405
