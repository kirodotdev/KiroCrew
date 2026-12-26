"""An Enable or Retry click that adopts the startup model download.

The gateway's boot download (``start_background_model_download``) has no
handler callback. A click that lands while it runs adopts it and returns 200
"downloading"; that click must not leave the handler's setup step at
"downloading", or every later Enable or Retry is refused with 409 "Setup
already in progress" until the gateway restarts.

The download manager here is the real ``ModelDownloadManager`` over a scratch
model path; only its network transfer (``_download_once``) is replaced, and the
test waits on threading/asyncio events, never on a clock.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

import kiro_crew.context as context_mod
import kiro_crew.dashboard.handlers.memory as mem_mod
import kiro_crew.embeddings as emb
import kiro_crew.embeddings_download as dl

_WAIT = 60.0


class _Network:
    """Stands in for the CDN: each transfer waits for ``release`` and then fails.

    The transfer runs on a worker thread; it tells the loop it started through
    ``call_soon_threadsafe``, so the test's wait holds no pool thread of its own.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.started = asyncio.Event()
        self.release = threading.Event()
        self.transfers = 0

    def download_once(self) -> tuple[bool, str]:
        self.transfers += 1
        self._loop.call_soon_threadsafe(self.started.set)
        self.release.wait(_WAIT)
        return False, "network unreachable"


def _request(app: web.Application, method: str, path: str) -> web.Request:
    req = make_mocked_request(method, path, app=app)
    # The dashboard owner's own session, as test_enable_embeddings_faiss.py sets it.
    req["app"] = ""
    req["user"] = "local-app"
    return req


async def _click(app: web.Application) -> tuple[int, dict]:
    resp = await mem_mod.api_memory_enable_embeddings(
        _request(app, "POST", "/api/memory/enable-embeddings")
    )
    return resp.status, json.loads(resp.text or "{}")


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dl.ModelDownloadManager, _Network, web.Application]:
    mgr = dl.ModelDownloadManager(target=tmp_path / "models" / "model.gguf")
    net = _Network(asyncio.get_running_loop())
    app = web.Application()
    app["state"] = SimpleNamespace(context_builder=None, consolidator=None)
    monkeypatch.setattr(mem_mod, "_embedding_setup_status", {"step": "idle", "error": ""})
    monkeypatch.setattr(mem_mod, "model_download_manager", lambda: mgr)
    monkeypatch.setattr(mem_mod, "model_file_present", lambda *a: mgr.model_ready())
    monkeypatch.setattr(context_mod, "cached_vector_store_entries", lambda: ())
    monkeypatch.setattr(emb, "embedding_model_is_custom", lambda: False)
    monkeypatch.setattr(dl.ModelDownloadManager, "_download_once", net.download_once)
    monkeypatch.setattr(emb, "_DOWNLOAD_BACKOFF_BASE_SECS", 0)
    monkeypatch.setenv("KIROCREW_SKIP_MODEL_DOWNLOAD", "")
    return mgr, net, app


async def _drain(app: web.Application) -> None:
    for task in list(app["state"].__dict__.get("_bg_embed_tasks", set())):
        await asyncio.wait_for(task, _WAIT)


async def _settle(net: _Network, app: web.Application, *started: "asyncio.Task[bool]") -> None:
    """Free every blocked transfer and wait for the downloads, even after a failed assert."""
    net.release.set()
    await asyncio.wait_for(asyncio.gather(*started, return_exceptions=True), _WAIT)
    await _drain(app)


@pytest.mark.asyncio
async def test_retry_after_an_adopted_startup_download_fails_starts_a_new_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr, net, app = _setup(tmp_path, monkeypatch)
    startup = asyncio.create_task(mgr.ensure_model(attempts=2))  # the boot download
    try:
        await asyncio.wait_for(net.started.wait(), _WAIT)
        assert mgr.status["step"] == "downloading"

        status, body = await _click(app)  # adopts the boot download
        assert (status, body) == (
            200,
            {"ok": True, "status": "downloading", "setup_step": "downloading"},
        )

        net.release.set()
        assert await asyncio.wait_for(startup, _WAIT) is False
        assert mgr.status["step"] == "failed"
        transfers_before = net.transfers

        # The card now shows the error with Retry; the Retry it offers must run.
        status, body = await _click(app)
        await _drain(app)
        assert status == 200, body
        assert body == {"ok": True, "status": "downloading"}
        assert net.transfers > transfers_before
    finally:
        await _settle(net, app, startup)


@pytest.mark.asyncio
async def test_a_second_click_during_the_adopted_download_adopts_it_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr, net, app = _setup(tmp_path, monkeypatch)
    startup = asyncio.create_task(mgr.ensure_model(attempts=1))
    try:
        await asyncio.wait_for(net.started.wait(), _WAIT)
        first = await _click(app)
        second = await _click(app)
        net.release.set()
        await asyncio.wait_for(startup, _WAIT)
        # One transfer only: neither click started a download of its own.
        assert net.transfers == 1
        assert first[0] == 200
        assert second == (200, {"ok": True, "status": "downloading", "setup_step": "downloading"})
    finally:
        await _settle(net, app, startup)


@pytest.mark.asyncio
async def test_a_click_that_starts_its_own_download_still_reports_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no download in flight the click owns the run and its callback."""
    _mgr, net, app = _setup(tmp_path, monkeypatch)
    try:
        status, body = await _click(app)
        assert (status, body) == (200, {"ok": True, "status": "downloading"})
        assert mem_mod._embedding_setup_status["step"] == "downloading"
        # While its own download runs, a second click is still refused.
        await asyncio.wait_for(net.started.wait(), _WAIT)
        status, body = await _click(app)
        assert status == 409
        assert body == {"error": "Setup already in progress: downloading"}
        net.release.set()
        await _drain(app)
        assert mem_mod._embedding_setup_status == {
            "step": "failed",
            "error": "network unreachable",
        }
    finally:
        await _settle(net, app)
