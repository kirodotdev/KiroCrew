"""``ModelDownloadManager.ensure_model`` checks the model file off the event loop.

``ensure_model`` runs at gateway start and on every dashboard Enable/Retry
click. Its readiness checks stat the model file (``model_file_present``) and
resolve the configured custom model (``embedding_model_is_custom``); on a slow
or network-mounted data home those must not stall the gateway's one loop.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path

import pytest
from opener_helpers import answer_with

import kiro_crew.embeddings_download as download_mod
from kiro_crew import asset_downloader
from kiro_crew import embeddings as emb
from kiro_crew.embeddings_download import ModelDownloadManager


def _spy(monkeypatch, attr, answers=None):
    """Replace ``embeddings_download.<attr>`` with a thread-recording wrapper.

    With ``answers`` the spy returns them in order; without, it calls the real
    function.
    """
    real = getattr(download_mod, attr)
    seen: list[int] = []
    queue = list(answers) if answers is not None else None

    def _wrapper(*args, **kwargs):
        seen.append(threading.get_ident())
        if queue is None:
            return real(*args, **kwargs)
        return queue.pop(0)

    monkeypatch.setattr(download_mod, attr, _wrapper)
    return seen


def _write_model(path: Path) -> Path:
    """Write a sparse stand-in model big enough to pass the placeholder check."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        fh.truncate(download_mod._GGUF_MIN_BYTES + 1)
    return path


@pytest.mark.asyncio
async def test_present_model_is_checked_off_the_event_loop(tmp_path: Path, monkeypatch) -> None:
    """A model already in place is stat-ed on a worker thread and reported ready."""
    target = _write_model(tmp_path / "models" / "default.gguf")
    seen = _spy(monkeypatch, "model_file_present")
    loop_thread = threading.get_ident()

    mgr = ModelDownloadManager(target=target)
    assert await mgr.ensure_model(attempts=1) is True
    assert mgr.status["step"] == "ready"

    assert seen, "ensure_model never checked the model file"
    assert all(t != loop_thread for t in seen)


@pytest.mark.asyncio
async def test_custom_model_is_resolved_off_the_event_loop(tmp_path: Path, monkeypatch) -> None:
    """The custom-model check (exists + is_file + stat) runs on a worker thread."""
    seen_ready = _spy(monkeypatch, "model_file_present")
    seen_custom = _spy(monkeypatch, "embedding_model_is_custom", answers=[True])
    loop_thread = threading.get_ident()

    mgr = ModelDownloadManager(target=tmp_path / "models" / "default.gguf")
    assert await mgr.ensure_model(attempts=1) is False
    assert mgr.status["step"] == "custom_model"

    assert seen_ready and seen_custom
    assert all(t != loop_thread for t in seen_ready + seen_custom)


@pytest.mark.asyncio
async def test_recheck_under_the_lock_runs_off_the_event_loop(tmp_path: Path, monkeypatch) -> None:
    """The re-check after taking the lock also stats the file on a worker thread.

    The first check misses and the second finds the file, as when a concurrent
    caller finished the download: no download starts and the model is ready.
    """
    monkeypatch.delenv("KIROCREW_SKIP_MODEL_DOWNLOAD", raising=False)
    seen_ready = _spy(monkeypatch, "model_file_present", answers=[False, True])
    seen_custom = _spy(monkeypatch, "embedding_model_is_custom", answers=[False])
    loop_thread = threading.get_ident()

    mgr = ModelDownloadManager(target=tmp_path / "models" / "default.gguf")

    def _no_download() -> tuple[bool, str]:
        raise AssertionError("the re-check found the model; no download may start")

    monkeypatch.setattr(mgr, "_download_once", _no_download)
    assert await mgr.ensure_model(attempts=1) is True
    assert mgr.status["step"] == "ready"

    assert len(seen_ready) == 2 and len(seen_custom) == 1
    assert all(t != loop_thread for t in seen_ready + seen_custom)


class _Body:
    """One response body; *during* runs once, on the first read."""

    def __init__(self, data: bytes, during) -> None:  # noqa: ANN001
        self._data, self._during = data, during
        self.status, self.headers = 200, {"Content-Length": str(len(data))}

    def read(self, n: int) -> bytes:
        if self._during is not None:
            during, self._during = self._during, None
            during()
        chunk, self._data = self._data[:n], self._data[n:]
        return chunk

    def __enter__(self) -> "_Body":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


def _serve(monkeypatch, payload: bytes, during=None) -> None:  # noqa: ANN001
    monkeypatch.setenv(download_mod._MODEL_URL_ENV, "https://mirror.example/model.gguf")
    # Through the facade, which every holder of these names is patched by.
    monkeypatch.setattr(emb, "_GGUF_SHA256", hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(emb, "_GGUF_MIN_BYTES", 1)
    answer_with(monkeypatch, lambda *_a, **_k: _Body(payload, during))


def _left_by_an_ended_transfer(monkeypatch, mgr: ModelDownloadManager) -> Path:  # noqa: ANN001
    """The staging file a transfer leaves when its process ends mid-way, under another pid.

    Its name comes from a real transfer, so the sweep is held to what one stages.
    """
    seen: list[Path] = []

    def _killed() -> None:
        seen.extend(p for p in mgr.target.parent.iterdir() if p.name.endswith(".tmp"))
        raise ConnectionResetError("the process was killed")

    _serve(monkeypatch, b"weights", _killed)
    assert mgr._download_via_https()[0] is False
    [staged] = seen
    # Only the transfer's own cleanup removed it, and a killed process runs none.
    left = staged.with_name(staged.name.replace(f".{os.getpid()}.", ".99999999."))
    left.write_bytes(b"partial weights")
    stamp = time.time() - 7 * 3600
    os.utime(left, (stamp, stamp))
    return left


def test_a_download_removes_what_an_ended_transfer_staged_and_keeps_its_own(
    tmp_path: Path, monkeypatch
) -> None:
    """Another process's transfer keeps its file by its lock, however long it goes quiet."""
    mgr = ModelDownloadManager(target=tmp_path / "models" / "default.gguf")
    mgr.target.parent.mkdir(parents=True)
    left = _left_by_an_ended_transfer(monkeypatch, mgr)
    kept = [".default.gguf.99999999.tmp", ".default.gguf.http.x9.tmp", "default.gguf.http.9.tmp"]
    for name in kept:
        (mgr.target.parent / name).write_bytes(b"not this transfer's staging file")
    monkeypatch.setattr(asset_downloader, "_STALE_STAGING_SECS", -3600)  # flake-ok: age rule off
    live: list[Path] = []

    own = f".{mgr.target.name}.http.{os.getpid()}.tmp"

    def _another_process_sweeps() -> None:
        mgr.remove_stale_staging()
        live.extend(p for p in mgr.target.parent.iterdir() if p.name == own)

    _serve(monkeypatch, b"weights", _another_process_sweeps)
    assert mgr._download_via_https() == (True, "")

    assert len(live) == 1 and not left.exists()
    assert sorted(p.name for p in mgr.target.parent.iterdir()) == sorted(["default.gguf", *kept])


def test_a_start_with_the_model_in_place_removes_what_an_ended_transfer_staged(
    tmp_path: Path, monkeypatch
) -> None:
    """A retry soon after a cut-off transfer keeps its young file, and no download follows."""
    mgr = ModelDownloadManager(target=_write_model(tmp_path / "models" / "default.gguf"))
    left = _left_by_an_ended_transfer(monkeypatch, mgr)
    assert mgr.model_ready()
    monkeypatch.setattr(download_mod, "_download_manager", mgr)
    monkeypatch.setattr(emb, "ollama_backend_selected", lambda _cfg: False)
    monkeypatch.setattr(emb, "embedding_model_is_custom", lambda: False)

    swept_on: list[str] = []
    sweep = getattr(asset_downloader, "sweep_stale_staging", None)

    def _recording(*args) -> None:  # noqa: ANN002
        swept_on.append(threading.current_thread().name)
        sweep(*args)

    monkeypatch.setattr(asset_downloader, "sweep_stale_staging", _recording, raising=False)

    assert download_mod.start_background_model_download() is None
    for thread in threading.enumerate():
        if thread.name == "kc-model-staging-sweep":
            thread.join(timeout=30)

    # Off the caller's thread, which is the event loop's at gateway boot.
    assert swept_on == ["kc-model-staging-sweep"]
    assert mgr.status["step"] == "ready" and not left.exists()
