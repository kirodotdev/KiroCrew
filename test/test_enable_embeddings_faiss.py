"""Tests for faiss-cpu installation block in enable-embeddings handler.

The enable flow does not boot Ollama: when the GGUF is absent it kicks (or
adopts) a background ``ensure_model`` download task and returns 200
"downloading" immediately; when the model file is present it pip-installs
faiss-cpu (flow unchanged), wires ``make_sync_embed_fn()`` onto the vector
store, and loads the FAISS index. Model download and embedder are fully
faked here.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.dashboard.handlers.memory as mem_mod
from kiro_crew.embeddings import DOWNLOAD_ATTEMPTS_INTERACTIVE
from kiro_crew.testing.module_table import patched_sys_modules

_MOD = "kiro_crew.dashboard.handlers.memory"
_EMB = "kiro_crew.embeddings"


@web.middleware
async def _as_owner(request: web.Request, handler):
    """Carry the dashboard owner's claims: setup is owner-gated."""
    request["app"] = ""
    request["user"] = "local-app"
    return await handler(request)


def _make_app() -> web.Application:
    app = web.Application(middlewares=[_as_owner])
    app.router.add_post("/api/memory/enable-embeddings", mem_mod.api_memory_enable_embeddings)
    app.router.add_get("/api/memory/embedding-status", mem_mod.api_memory_embedding_status)
    app["state"] = MagicMock(consolidator=None, owner_id="")
    return app


def _mock_mgr(ensure_ok: bool = True):
    mgr = MagicMock()
    mgr.ensure_model = AsyncMock(return_value=ensure_ok)
    mgr.status = {"step": "ready" if ensure_ok else "failed", "error": "", "attempt": 1}
    return mgr


def _mock_proc(rc: int = 0, stderr: bytes = b""):
    proc = MagicMock()
    proc.returncode = rc
    proc.communicate = AsyncMock(return_value=(b"", stderr))
    return proc


@pytest.fixture(autouse=True)
def _reset_status():
    mem_mod._embedding_setup_status = {"step": "idle", "error": ""}
    yield
    mem_mod._embedding_setup_status = {"step": "idle", "error": ""}


@pytest.fixture(autouse=True)
def _pin_active_embedder():
    """Pin the ACTIVE vector width the handler persists.

    The handler reads it off the shared embedder rather than writing a literal, and
    resolving that singleton for real would construct a process-wide backend that
    outlives the test. 1024 is the bundled model's width, so every persisted-config
    assertion below reads the same as it would on an unpatched install.
    """
    embedder = MagicMock()
    embedder.dim = 1024
    with patch(f"{_MOD}.get_shared_embedder", return_value=embedder):
        yield embedder


@pytest.fixture(autouse=True)
def _no_cached_named_stores():
    """Keep setup off the process-wide named-store cache: it binds what it finds there."""
    with patch("kiro_crew.context.cached_vector_store_entries", return_value=()):
        yield


def _common_patches(cfg_path, faiss_available=False, proc_rc=0, proc_stderr=b"",
                    model_present=True, ensure_ok=True):
    """Return a dict of context managers for the common mocks."""
    store = MagicMock()
    store.embed_fn = None
    store.load_faiss_index = MagicMock()

    proc = _mock_proc(proc_rc, proc_stderr)
    faiss_mod = MagicMock() if faiss_available else None
    mgr = _mock_mgr(ensure_ok)

    patches = {
        "mgr": patch(f"{_MOD}.model_download_manager", return_value=mgr),
        "model_present": patch(f"{_MOD}.model_file_present", return_value=model_present),
        "cfg_load": patch(f"{_MOD}.KiroCrewConfig.load", return_value=MagicMock()),
        "cfg_path": patch(f"{_MOD}.config_path", return_value=cfg_path),
        "subprocess": patch("asyncio.create_subprocess_exec", return_value=proc),
        "embed_fn": patch(f"{_MOD}.make_sync_embed_fn", return_value=lambda t: [0.0]),
        # Inject a fake ``pip`` so ``_ensure_pip_available`` short-circuits and
        # these faiss-focused tests see exactly one subprocess (the faiss install).
        "faiss": patched_sys_modules({"faiss": faiss_mod, "pip": MagicMock()}),
        "store": patch(f"{_MOD}._get_vector_store", return_value=store),
        "wrap_argv": patch(f"{_MOD}.wrap_argv", side_effect=lambda argv, **kw: (argv, None)),
    }
    return patches, store, proc, mgr


class TestFaissInstallSuccess:
    @pytest.mark.asyncio
    async def test_pip_install_runs_when_faiss_missing(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=False, proc_rc=0)

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"] as mock_exec, \
             patches["embed_fn"], patches["faiss"], patches["store"], \
             patches["wrap_argv"]:
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200
                assert (await resp.json()).get("ok") is True

            mock_exec.assert_called_once()
            args = mock_exec.call_args[0]
            # Only wheels pinned by sha256 in the faiss-cpu hash lock are installed.
            from kiro_crew.extras import accelerator_pip_args

            assert set(accelerator_pip_args("faiss-cpu")) <= set(args)
            assert "--require-hashes" in args
            assert "--only-binary=:all:" in args
            # Model already present — no download attempted.
            mgr.ensure_model.assert_not_awaited()


class TestFaissInstallFailure:
    """A failed faiss-cpu install (no loadable wheel, e.g. an old glibc host) must
    not fail setup: faiss is an accelerator, so setup finishes on the cosine
    fallback and the response names why faiss is missing."""

    @pytest.mark.asyncio
    async def test_setup_finishes_and_names_the_failure(
        self, tmp_path: Path, _pin_active_embedder: MagicMock
    ) -> None:
        _pin_active_embedder.model_id = "qwen3-embedding:0.6b"
        _pin_active_embedder.is_ready.return_value = True
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=False)
        spawned: list[tuple] = []

        async def _pip_without_wheel(*argv, **kw):
            # Contract of the install seam: a faiss-cpu install on a host with
            # no compatible wheel exits 1 with pip's resolver error on stderr.
            spawned.append(argv)
            assert any(str(a).endswith("faiss-cpu.txt") for a in argv)
            return _mock_proc(
                1,
                b"ERROR: Could not find a version that satisfies the requirement faiss-cpu\n"
                b"ERROR: No matching distribution found for faiss-cpu\n",
            )

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["embed_fn"], patches["faiss"], \
             patches["store"], patches["wrap_argv"], \
             patch("asyncio.create_subprocess_exec", side_effect=_pip_without_wheel):
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200
                assert (await resp.json())["ok"] is True

        with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=MagicMock()), \
             patch(f"{_MOD}.model_download_manager", return_value=mgr), \
             patch(f"{_MOD}.model_file_present", return_value=True):
            async with TestClient(TestServer(_make_app())) as c:
                status = await (await c.get("/api/memory/embedding-status")).json()

        assert len(spawned) == 1
        # The card polls embedding-status, so the reason must surface there.
        warning = status["setup_warning"]
        assert warning.startswith("faiss install failed:")
        assert "No matching distribution found for faiss-cpu" in warning
        # The embed wiring and index load still ran.
        assert store.embed_fn is not None
        store.load_faiss_index.assert_called_once()
        assert mem_mod._embedding_setup_status["step"] == "done"
        assert mem_mod._embedding_setup_status["warning"] == warning

    _NO_WHEEL = (
        b"ERROR: Could not find a version that satisfies the requirement faiss-cpu==1.16.0"
        b" (from versions: none)\n"
        b"ERROR: No matching distribution found for faiss-cpu==1.16.0\n"
    )
    # Offline, a quiet pip prints one of these per retry (about 1,400 bytes for
    # five) before the ERROR lines that say why it stopped.
    _RETRIES = b"".join(
        b"WARNING: Retrying (Retry(total=%d, connect=None, read=None, redirect=None,"
        b" status=None)) after connection broken by 'ConnectTimeoutError(<HTTPSConnection"
        b"(host='pypi.org', port=443) at 0xffff9364bfe0>, 'Connection to pypi.org timed"
        b" out. (connect timeout=15)')': /simple/faiss-cpu/\n" % n
        for n in range(4, -1, -1)
    )
    # An old pip prints this after a failed install too.
    _NOTICE = (
        b"\n[notice] A new release of pip is available: 25.0.1 -> 26.3\n"
        b"[notice] To update, run: pip install --upgrade pip\n"
    )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "stderr",
        [_RETRIES + _NO_WHEEL, _NO_WHEEL + _NOTICE],
        ids=["offline-retries-first", "upgrade-notice-last"],
    )
    async def test_the_card_names_pips_error_not_its_warnings_or_notice(
        self, tmp_path: Path, stderr: bytes, caplog: pytest.LogCaptureFixture
    ) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(
            cfg_path, faiss_available=False, proc_rc=1, proc_stderr=stderr
        )

        with caplog.at_level(logging.WARNING, logger=_MOD), \
             patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"], patches["embed_fn"], \
             patches["faiss"], patches["store"], patches["wrap_argv"]:
            async with TestClient(TestServer(_make_app())) as c:
                assert (await c.post("/api/memory/enable-embeddings")).status == 200

        assert mem_mod._embedding_setup_status["warning"] == (
            "faiss install failed: ERROR: No matching distribution found for faiss-cpu==1.16.0"
        )
        # The gateway log line keeps pip's error too, not only its retries.
        [logged] = [r.getMessage() for r in caplog.records if "faiss-cpu install" in r.getMessage()]
        assert "ERROR: No matching distribution found for faiss-cpu==1.16.0" in logged
        assert "Retrying" not in logged

    def test_a_warning_that_says_why_pip_skipped_an_index_is_kept(self) -> None:
        skipped = (
            b"WARNING: The repository located at mirror.example is not a trusted or secure"
            b" host and is being ignored.\n"
        )
        verdict = mem_mod._pip_verdict(self._RETRIES + skipped + self._NO_WHEEL + self._NOTICE)
        assert "is being ignored" in verdict
        assert "Retrying" not in verdict
        assert "[notice]" not in verdict
        assert mem_mod._pip_reason_line(verdict) == (
            "ERROR: No matching distribution found for faiss-cpu==1.16.0"
        )


class TestFaissAlreadyInstalled:
    @pytest.mark.asyncio
    async def test_skips_pip_when_faiss_importable(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=True)

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"] as mock_exec, \
             patches["embed_fn"], patches["faiss"], patches["store"], \
             patches["wrap_argv"]:
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200

            mock_exec.assert_not_called()


class TestFaissSandboxUnavailableDoesNotWedge:
    """On a host with no sandbox backend (every Windows host), the on-demand
    faiss install can't run. That must NOT latch the non-terminal
    'installing_faiss' status — otherwise the 2s poll shows it forever and every
    later Enable click 409s until the gateway restarts. It skips the install and
    continues (episodic recall uses the stdlib cosine fallback)."""

    @pytest.mark.asyncio
    async def test_returns_200_and_status_not_wedged(self, tmp_path: Path) -> None:
        from kiro_crew.sandbox import SandboxUnavailableError

        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=False)

        def _refuse(argv, **kw):
            raise SandboxUnavailableError(
                "no backend; set agent.sandbox_allow_unsandboxed_exec=true",
                kind="no_backend",
                detail="not Linux",
            )

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"] as mock_exec, \
             patches["embed_fn"], patches["faiss"], patches["store"], \
             patch(f"{_MOD}.wrap_argv", side_effect=_refuse):
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200
                assert (await resp.json()).get("ok") is True

            # No install subprocess was ever spawned.
            mock_exec.assert_not_called()

        # Setup completed, so the status is the terminal "done" — crucially NOT
        # the non-terminal "installing_faiss" that latched the 409 guard forever.
        assert mem_mod._embedding_setup_status["step"] == "done"
        assert mem_mod._embedding_setup_status["step"] != "installing_faiss"
        assert not mem_mod._embedding_setup_status["error"]


class TestModelDownloadFlow:
    """Model absent → the endpoint kicks a background ensure_model task and
    returns 200 "downloading" immediately (never awaits the download; failures
    surface via the embedding-status endpoint)."""

    @pytest.mark.asyncio
    async def test_downloads_model_when_absent(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(
            cfg_path, faiss_available=True, model_present=False, ensure_ok=True
        )
        mgr.status = {"step": "idle", "error": "", "attempt": 0}

        app = _make_app()
        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"] as mock_exec, \
             patches["embed_fn"], patches["faiss"], patches["store"], \
             patches["wrap_argv"]:
            async with TestClient(TestServer(app)) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200
                body = await resp.json()
                assert body == {"ok": True, "status": "downloading"}

                # Let the spawned background task tick (ensure_model is an
                # AsyncMock, so one loop iteration completes it).
                await asyncio.sleep(0)
                mgr.ensure_model.assert_awaited_once_with(attempts=DOWNLOAD_ATTEMPTS_INTERACTIVE)

                # Cleanup: cancel anything still retained on state.
                for task in list(app["state"].__dict__.get("_bg_embed_tasks", set())):
                    task.cancel()

            # Returned immediately — no faiss install / embed_fn wiring yet.
            mock_exec.assert_not_called()
            assert store.embed_fn is None

    @pytest.mark.asyncio
    async def test_download_in_flight_returns_without_new_task(self, tmp_path: Path) -> None:
        """A download already in flight is adopted — no second ensure_model task."""
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(
            cfg_path, faiss_available=True, model_present=False, ensure_ok=True
        )
        mgr.status = {"step": "downloading", "error": "", "attempt": 1}

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"] as mock_exec, \
             patches["embed_fn"], patches["faiss"], patches["store"], \
             patches["wrap_argv"]:
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200
                body = await resp.json()
                assert body == {"ok": True, "status": "downloading", "setup_step": "downloading"}
                await asyncio.sleep(0)
                mgr.ensure_model.assert_not_awaited()

            mock_exec.assert_not_called()
            assert store.embed_fn is None


class TestLoadFaissIndexCalled:
    @pytest.mark.asyncio
    async def test_called_after_successful_setup(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=True)

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"], patches["embed_fn"], \
             patches["faiss"], patches["store"], patches["wrap_argv"]:
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200

            store.load_faiss_index.assert_called_once()

    @pytest.mark.asyncio
    async def test_persists_llama_cpp_provider(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=True)

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"], patches["embed_fn"], \
             patches["faiss"], patches["store"], patches["wrap_argv"]:
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200

        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert data["memory"]["embedding_provider"] == "llama_cpp"
        assert data["memory"]["embedding_dim"] == 1024
        assert data["memory"]["migrated"] is True


class TestNamedStoresBoundAtSetup:
    """Setup binds the named stores that were opened while the model file was missing."""

    @pytest.mark.asyncio
    async def test_a_named_store_with_only_its_factory_is_bound(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=True)
        fake_embed_fn = lambda text: [0.1]  # noqa: E731
        already_bound = lambda text: [0.2]  # noqa: E731
        waiting = SimpleNamespace(embed_fn=None, embed_fn_factory=object())
        bound = SimpleNamespace(embed_fn=already_bound, embed_fn_factory=object())
        switched_off = SimpleNamespace(embed_fn=None, embed_fn_factory=None)
        cached = (("waiting", waiting), ("bound", bound), ("off", switched_off))

        with (
            patches["mgr"],
            patches["model_present"],
            patches["cfg_load"],
            patches["cfg_path"],
            patches["subprocess"],
            patches["faiss"],
            patches["store"],
            patches["wrap_argv"],
            patch(f"{_MOD}.make_sync_embed_fn", return_value=fake_embed_fn),
            patch("kiro_crew.context.cached_vector_store_entries", return_value=cached),
        ):
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200

        assert store.embed_fn is fake_embed_fn
        assert waiting.embed_fn is fake_embed_fn
        # A store something else bound keeps its function; one with no factory stays off.
        assert bound.embed_fn is already_bound
        assert switched_off.embed_fn is None

    @pytest.mark.asyncio
    async def test_a_download_that_setup_started_binds_the_open_stores_when_it_lands(
        self, tmp_path: Path
    ) -> None:
        """The page only polls after it starts a download, so the landing itself binds."""
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, model_present=False)
        landed = asyncio.Event()

        async def ensure_model(attempts: int) -> bool:
            await landed.wait()
            return True

        mgr.ensure_model = ensure_model
        fake_embed_fn = lambda text: [0.1]  # noqa: E731
        global_store = SimpleNamespace(embed_fn=None, embed_fn_factory=object())
        waiting = SimpleNamespace(embed_fn=None, embed_fn_factory=object())
        app = _make_app()
        app["state"].context_builder.memory.vector_store = global_store

        try:
            with (
                patches["mgr"],
                patches["model_present"],
                patches["cfg_load"],
                patches["cfg_path"],
                patch(f"{_MOD}.make_sync_embed_fn", return_value=fake_embed_fn),
                patch(
                    "kiro_crew.context.cached_vector_store_entries",
                    return_value=(("waiting", waiting),),
                ),
            ):
                async with TestClient(TestServer(app)) as c:
                    resp = await c.post("/api/memory/enable-embeddings")
                    assert resp.status == 200
                    assert (await resp.json())["status"] == "downloading"
                    assert global_store.embed_fn is None
                    assert waiting.embed_fn is None
                    landed.set()
                    await asyncio.sleep(0)  # one loop turn finishes the download task
                    await asyncio.sleep(0)  # the next runs its done-callbacks
                    assert global_store.embed_fn is fake_embed_fn
                    assert waiting.embed_fn is fake_embed_fn
        finally:
            landed.set()


class TestPersistedEmbeddingDim:
    """``memory.embedding_dim`` must be the LIVE width, never a literal.

    ``_load_model`` refuses a model whose own ``n_embd`` disagrees with the persisted
    width, so writing 1024 while a 768- or 1536-wide model is active leaves that model
    unloadable on every later restart until config.json is hand-edited.
    """

    @pytest.mark.asyncio
    async def test_a_non_bundled_active_width_is_what_gets_persisted(
        self, tmp_path: Path, _pin_active_embedder
    ) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        _pin_active_embedder.dim = 768
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=True)

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"], patches["embed_fn"], \
             patches["faiss"], patches["store"], patches["wrap_argv"]:
            async with TestClient(TestServer(_make_app())) as c:
                assert (await c.post("/api/memory/enable-embeddings")).status == 200

        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert data["memory"]["embedding_dim"] == 768

    @pytest.mark.asyncio
    async def test_an_unreadable_width_fails_loudly_and_persists_nothing(
        self, tmp_path: Path
    ) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=True)

        class _DimlessEmbedder:
            @property
            def dim(self) -> int:
                raise RuntimeError("backend never settled on a width")

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"], patches["embed_fn"], \
             patches["faiss"], patches["store"], patches["wrap_argv"], \
             patch(f"{_MOD}.get_shared_embedder", return_value=_DimlessEmbedder()):
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 500
                assert (await resp.json())["code"] == "embedding_dim_unreadable"

        assert json.loads(cfg_path.read_text(encoding="utf-8")) == {}

    @pytest.mark.asyncio
    async def test_a_non_positive_width_fails_loudly_and_persists_nothing(
        self, tmp_path: Path, _pin_active_embedder
    ) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        _pin_active_embedder.dim = 0
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=True)

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"], patches["embed_fn"], \
             patches["faiss"], patches["store"], patches["wrap_argv"]:
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 500
                assert (await resp.json())["code"] == "embedding_dim_unreadable"

        assert json.loads(cfg_path.read_text(encoding="utf-8")) == {}


class TestLoadFaissIndexFailure:
    @pytest.mark.asyncio
    async def test_returns_500_when_load_faiss_raises(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=True)
        store.load_faiss_index.side_effect = RuntimeError("corrupted index")

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"], patches["embed_fn"], \
             patches["faiss"], patches["store"], patches["wrap_argv"]:
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 500
                body = await resp.json()
                assert "FAISS index load failed" in body["error"]

        assert mem_mod._embedding_setup_status["step"] == "idle"
        assert "FAISS index load failed" in str(mem_mod._embedding_setup_status["error"])


class TestFaissInstallTimeout:
    @pytest.mark.asyncio
    async def test_returns_500_on_timeout(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(cfg_path, faiss_available=False, proc_rc=0)
        proc.kill = MagicMock()
        proc.wait = AsyncMock()

        async def _timeout_wait_for(coro, *, timeout=None):
            coro.close()  # clean up the coroutine
            raise asyncio.TimeoutError

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"], patches["faiss"], \
             patches["store"], patches["wrap_argv"], \
             patch("asyncio.wait_for", side_effect=_timeout_wait_for):
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 500
                body = await resp.json()
                assert "timed out" in body["error"]

        proc.kill.assert_called_once()
        # The critical pin: the reap drains pipes via a SECOND communicate();
        # a bare wait() on a killed pip blocked writing into a full stderr
        # pipe would hang the handler forever.
        assert proc.communicate.call_count == 2
        proc.wait.assert_not_awaited()
        assert mem_mod._embedding_setup_status["step"] == "idle"
        assert "timed out" in str(mem_mod._embedding_setup_status["error"])


class TestEmbeddingStatusEndpoint:
    """embedding-status reports download-manager state + legacy field names."""

    @pytest.mark.asyncio
    async def test_status_reports_manager_and_embedder_state(self) -> None:
        cfg = MagicMock()
        cfg.memory.embedding_provider = "llama_cpp"
        embedder = MagicMock()
        embedder.is_ready.return_value = True
        embedder.model_id = "qwen3-embedding:0.6b"
        embedder.dim = 1024
        mgr = MagicMock()
        mgr.status = {"step": "downloading", "error": "", "attempt": 2}

        # server_healthy also reads the worker-wide cached runtime import; pin
        # it so an earlier test's cached None cannot turn this red.
        with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=cfg), \
             patch(f"{_MOD}.get_shared_embedder", return_value=embedder), \
             patch(f"{_MOD}.model_download_manager", return_value=mgr), \
             patch(f"{_MOD}.model_file_present", return_value=False), \
             patch(f"{_MOD}._load_llama_class", return_value=object):
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.get("/api/memory/embedding-status")
                assert resp.status == 200
                body = await resp.json()

        assert body["enabled"] is True
        # Legacy token: the shipped frontend hard-checks provider === "ollama"
        # to render the healthy state; kept until KiroCrewWebsite ships its
        # companion change.
        assert body["provider"] == "ollama"
        assert body["model_available"] is False
        # Model disclosure: the Memory tab surfaces exactly which embedding
        # model runs locally + its vector dimensionality.
        assert body["model_id"] == "qwen3-embedding:0.6b"
        assert body["model_dim"] == 1024
        assert body["server_healthy"] is True
        # "downloading" maps to itself in the legacy setup_step vocabulary;
        # download_step/download_attempt expose the raw manager state.
        assert body["setup_step"] == "downloading"
        assert body["download_step"] == "downloading"
        assert body["download_attempt"] == 2
        # Legacy field names kept for frontend compatibility.
        assert body["ollama_installed"] is True
        assert body["needs_docker"] is False
        assert body["docker_available"] is True

    @pytest.mark.asyncio
    async def test_status_can_retry_after_failure(self) -> None:
        cfg = MagicMock()
        cfg.memory.embedding_provider = "llama_cpp"
        embedder = MagicMock()
        embedder.is_ready.return_value = False
        embedder.model_id = "qwen3-embedding:0.6b"
        embedder.dim = 1024
        mgr = MagicMock()
        mgr.status = {"step": "failed", "error": "sha256 mismatch", "attempt": 6}

        with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=cfg), \
             patch(f"{_MOD}.get_shared_embedder", return_value=embedder), \
             patch(f"{_MOD}.model_download_manager", return_value=mgr), \
             patch(f"{_MOD}.model_file_present", return_value=False):
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.get("/api/memory/embedding-status")
                body = await resp.json()

        # Embeddings are always-on — "enabled" is unconditionally True.
        assert body["enabled"] is True
        # Raw "failed" maps to the legacy "error" token the frontend
        # polling loop terminates on; the raw step stays on download_step.
        assert body["setup_step"] == "error"
        assert body["download_step"] == "failed"
        assert body["setup_error"] == "sha256 mismatch"
        assert body["can_retry"] is True


class TestEnsurePipBootstrap:
    """Some packaged/minimal Python runtimes have no pip; ensure it is
    bootstrapped via ensurepip before the faiss-cpu install (else 'No module
    named pip')."""

    @pytest.mark.asyncio
    async def test_noop_when_pip_importable(self) -> None:
        # pip present -> no subprocess spawned, returns ok with empty error.
        with patched_sys_modules({"pip": MagicMock()}):
            with patch("asyncio.create_subprocess_exec") as mock_exec:
                ok, err = await mem_mod._ensure_pip_available()
        assert ok is True
        assert err == ""
        mock_exec.assert_not_called()

    @pytest.mark.asyncio
    async def test_bootstraps_pip_when_missing(self) -> None:
        # pip absent -> ensurepip runs; success returns ok.
        proc = _mock_proc(rc=0)
        with patched_sys_modules({"pip": None}), \
             patch(f"{_MOD}.wrap_argv", side_effect=lambda argv, **kw: (argv, None)), \
             patch("asyncio.create_subprocess_exec", return_value=proc) as mock_exec:
            ok, err = await mem_mod._ensure_pip_available()
        assert ok is True
        assert err == ""
        argv = mock_exec.call_args[0]
        assert "ensurepip" in argv
        assert "--upgrade" in argv

    @pytest.mark.asyncio
    async def test_returns_error_when_ensurepip_fails(self) -> None:
        # pip absent and ensurepip exits non-zero -> ok=False with a message.
        proc = _mock_proc(rc=1, stderr=b"ensurepip is not available")
        with patched_sys_modules({"pip": None}), \
             patch(f"{_MOD}.wrap_argv", side_effect=lambda argv, **kw: (argv, None)), \
             patch("asyncio.create_subprocess_exec", return_value=proc):
            ok, err = await mem_mod._ensure_pip_available()
        assert ok is False
        assert "ensurepip" in err

    @pytest.mark.asyncio
    async def test_enable_returns_500_when_pip_bootstrap_fails(self, tmp_path: Path) -> None:
        # End-to-end: faiss missing AND pip bootstrap fails -> handler 500s
        # before attempting the faiss install, with status reset to idle.
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        # faiss_available=False, but do NOT inject a fake pip -> force the
        # bootstrap path; make ensurepip (the only subprocess) fail.
        store = MagicMock()
        store.embed_fn = None
        store.load_faiss_index = MagicMock()
        proc = _mock_proc(rc=1, stderr=b"ensurepip is not available")

        with patch(f"{_MOD}.model_download_manager", return_value=_mock_mgr()), \
             patch(f"{_MOD}.model_file_present", return_value=True), \
             patch(f"{_MOD}.KiroCrewConfig.load", return_value=MagicMock()), \
             patch(f"{_MOD}.config_path", return_value=cfg_path), \
             patch("asyncio.create_subprocess_exec", return_value=proc), \
             patched_sys_modules({"faiss": None, "pip": None}), \
             patch(f"{_MOD}._get_vector_store", return_value=store), \
             patch(f"{_MOD}.wrap_argv", side_effect=lambda argv, **kw: (argv, None)):
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 500
                body = await resp.json()
                assert "pip bootstrap" in body["error"]

        assert mem_mod._embedding_setup_status["step"] == "idle"
        assert "pip bootstrap" in str(mem_mod._embedding_setup_status["error"])


class TestSetMigratedFailClosed:
    """_set_migrated must not clobber an unparseable config.json.

    Boot-time auto-migration calls _set_migrated(True) on every startup while
    memory.migrated is false, so a malformed config must fail closed (skip the
    write, preserve the file) rather than overwrite it with only the flag.
    """

    @pytest.mark.asyncio
    async def test_malformed_config_is_not_overwritten(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text("{ this is not valid json ", encoding="utf-8")
        with patch(f"{_MOD}.config_path", return_value=cfg_path):
            await mem_mod._set_migrated(True)
        # File is left byte-for-byte intact (no destructive rewrite).
        assert cfg_path.read_text(encoding="utf-8") == "{ this is not valid json "

    @pytest.mark.asyncio
    async def test_valid_config_preserves_other_sections(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(
            json.dumps({"agent": {"provider": "acp"}, "slack": {"command": "/kc"}}),
            encoding="utf-8",
        )
        with patch(f"{_MOD}.config_path", return_value=cfg_path):
            await mem_mod._set_migrated(True)
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert data["memory"]["migrated"] is True
        # Other sections survive the write.
        assert data["agent"]["provider"] == "acp"
        assert data["slack"]["command"] == "/kc"

    @pytest.mark.asyncio
    async def test_missing_config_writes_fresh(self, tmp_path: Path) -> None:
        cfg_path = tmp_path / "config.json"  # does not exist
        with patch(f"{_MOD}.config_path", return_value=cfg_path):
            await mem_mod._set_migrated(True)
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert data["memory"]["migrated"] is True


class TestPipStderrRedaction:
    """pip/ensurepip stderr must not reach the gateway log
    unredacted. A private index configured with userinfo credentials leaks the
    token into pip's stderr on an auth failure; both warning sites must route
    the decoded stderr through ``redact_and_truncate`` (redact the FULL text
    first, then bound) so the token never lands in the log."""

    _SECRET = "LEAKY7279TOKEN"
    _MASK = "[REDACTED: credential]"

    def _auth_failure_stderr(self) -> bytes:
        return (
            "ERROR: HTTP error 401 while getting "
            "https://ci-bot:" + self._SECRET + "@pypi.corp.example/simple/faiss-cpu/\n"
            "ERROR: Could not install requirement faiss-cpu"
        ).encode()

    @pytest.mark.asyncio
    async def test_faiss_install_failure_log_masks_userinfo_credential(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, store, proc, mgr = _common_patches(
            cfg_path, faiss_available=False, proc_rc=1, proc_stderr=self._auth_failure_stderr()
        )

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"], patches["faiss"], \
             patches["store"], patches["wrap_argv"], \
             caplog.at_level(logging.WARNING, logger=_MOD):
            async with TestClient(TestServer(_make_app())) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 200
                assert self._SECRET not in await resp.text()

        messages = [r.getMessage() for r in caplog.records if "faiss-cpu install failed" in r.getMessage()]
        assert messages, "expected the faiss-cpu install-failed warning to be logged"
        for msg in messages:
            assert self._SECRET not in msg
            assert self._MASK in msg

    @pytest.mark.asyncio
    async def test_ensurepip_failure_log_masks_userinfo_credential(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        proc = _mock_proc(rc=1, stderr=self._auth_failure_stderr())
        with patched_sys_modules({"pip": None}), \
             patch(f"{_MOD}.wrap_argv", side_effect=lambda argv, **kw: (argv, None)), \
             patch("asyncio.create_subprocess_exec", return_value=proc), \
             caplog.at_level(logging.WARNING, logger=_MOD):
            ok, err = await mem_mod._ensure_pip_available()

        assert ok is False
        messages = [r.getMessage() for r in caplog.records if "ensurepip bootstrap failed" in r.getMessage()]
        assert messages, "expected the ensurepip bootstrap-failed warning to be logged"
        for msg in messages:
            assert self._SECRET not in msg
            assert self._MASK in msg

    @pytest.mark.asyncio
    async def test_non_utf8_stderr_does_not_raise(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # A pip failure on a non-UTF-8 console (Windows codepage, mangled index
        # response) must not raise UnicodeDecodeError on the failure path:
        # decode(errors="replace") keeps the warning best-effort.
        proc = _mock_proc(rc=1, stderr=b"\xff\xfe broken " + self._auth_failure_stderr())
        with patched_sys_modules({"pip": None}), \
             patch(f"{_MOD}.wrap_argv", side_effect=lambda argv, **kw: (argv, None)), \
             patch("asyncio.create_subprocess_exec", return_value=proc), \
             caplog.at_level(logging.WARNING, logger=_MOD):
            ok, err = await mem_mod._ensure_pip_available()

        assert ok is False
        assert "ensurepip" in err
        messages = [r.getMessage() for r in caplog.records if "ensurepip bootstrap failed" in r.getMessage()]
        assert messages
        for msg in messages:
            assert self._SECRET not in msg

    @pytest.mark.asyncio
    async def test_credential_straddling_log_bound_does_not_leak_fragment(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Redact-before-bound invariant: plant the credential so it straddles
        # the log bound. The old ``stderr.decode()[:500]`` head slice
        # would have emitted a raw unredacted prefix of the token; redacting the
        # full text first means no fragment of the secret can survive.
        bound = mem_mod._PIP_STDERR_LOG_CHARS
        prefix = "E" * (bound - len("https://ci-bot:") - 5)  # token crosses the bound
        stderr = (
            prefix + "https://ci-bot:" + self._SECRET + "@pypi.corp.example/simple/\n"
        ).encode()
        proc = _mock_proc(rc=1, stderr=stderr)
        with patched_sys_modules({"pip": None}), \
             patch(f"{_MOD}.wrap_argv", side_effect=lambda argv, **kw: (argv, None)), \
             patch("asyncio.create_subprocess_exec", return_value=proc), \
             caplog.at_level(logging.WARNING, logger=_MOD):
            ok, _ = await mem_mod._ensure_pip_available()

        assert ok is False
        messages = [r.getMessage() for r in caplog.records if "ensurepip bootstrap failed" in r.getMessage()]
        assert messages
        for msg in messages:
            # No prefix of the token may appear (the old slice leaked one).
            for n in range(3, len(self._SECRET) + 1):
                assert self._SECRET[:n] not in msg


class TestAppTokenRefused:
    """An App Kit app token is not the owner: setup is refused before any side effect."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("model_present", [False, True])
    async def test_app_token_gets_403_and_setup_not_reached(
        self, tmp_path: Path, model_present: bool
    ) -> None:
        cfg_path = tmp_path / "kirocrew.json"
        cfg_path.write_text("{}", encoding="utf-8")
        patches, _store, _proc, mgr = _common_patches(cfg_path, model_present=model_present)

        @web.middleware
        async def _as_app_token(request: web.Request, handler):
            request["app"] = "some-app"
            request["user"] = "local-app"
            return await handler(request)

        app = web.Application(middlewares=[_as_app_token])
        app.router.add_post("/api/memory/enable-embeddings", mem_mod.api_memory_enable_embeddings)
        app["state"] = MagicMock(consolidator=None, owner_id="")

        with patches["mgr"], patches["model_present"], patches["cfg_load"], \
             patches["cfg_path"], patches["subprocess"] as mock_exec, \
             patches["embed_fn"], patches["faiss"], patches["store"], \
             patches["wrap_argv"]:
            async with TestClient(TestServer(app)) as c:
                resp = await c.post("/api/memory/enable-embeddings")
                assert resp.status == 403
                assert (await resp.json()).get("code") == "owner_only"

            mgr.ensure_model.assert_not_called()
            mock_exec.assert_not_called()
        assert cfg_path.read_text(encoding="utf-8") == "{}"
        assert mem_mod._embedding_setup_status == {"step": "idle", "error": ""}
