"""Coverage tests for the Knowledge Library handlers that write into or delete a source.

Covers the agent-document route, ingest-text (including the ingestion gate it holds
across the body read), a staged temp file the OS will not remove on the ingest-text
and upload routes and the URL sync, source delete, the URL-fetch branch of source
sync, and the background agent sync task that branch starts. Shared harness pieces come from
``knowledge_handlers_coverage_helpers.py``.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import FormData
from knowledge_handlers_coverage_helpers import (  # noqa: F401 -- the fixture is requested by name
    MODULE,
    SESSION,
    _cfg,
    _client,
    _make_app,
    store_fixture,
)

from kiro_crew.dashboard.handlers import knowledge as kh
from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.ingestion import (
    FileTooLargeError,
    ImportChunkBudgetError,
    IngestionPipeline,
)
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.url_fetch import FetchedPage
from kiro_crew.testing.wait import async_wait_until, await_until

# An ingest failure, and whether the handler logs it at ERROR: the pipeline already
# warned about an oversized file, so that one is not logged a second time.
_INGEST_FAILURES = [
    (RuntimeError("boom"), True),
    (FileTooLargeError("raise knowledge.max_ingest_file_mb in config to ingest it"), False),
]
_INGEST_FAILURE_IDS = ["read_error", "oversized"]

# agent document


@pytest.fixture(autouse=True)
def _listed_test_hosts(_floor_monkeypatch):
    """List the hosts these sources name in ``knowledge.doc_ingest_hosts``.

    A source with no connector is fetched by Kiro Crew only from a listed host,
    and the list is empty by default; these tests exercise what happens after
    that gate lets the URL through.
    """
    _floor_monkeypatch.setattr(kh, "_doc_ingest_hosts", lambda: ["example.com", "e.test"])


@pytest.fixture
def held_staged(monkeypatch):
    """Make ``Path.unlink`` refuse the staged temp files of the ingest routes and
    the URL sync the way Windows refuses a file another process opened without
    delete sharing; every other path is removed as usual. Yields the refused
    paths and removes them after."""
    held: list[Path] = []
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        if self.name.startswith(("agent_sync_", "kn_", "url_sync_")):
            held.append(self)
            raise PermissionError(errno.EACCES, "held by another process", str(self))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    yield held
    for path in set(held):
        os.unlink(path)


def _warnings_naming(caplog, path: Path) -> int:
    return sum(
        1 for r in caplog.records if r.levelno == logging.WARNING and str(path) in r.getMessage()
    )


class TestAddAgentDocumentRoute:
    @pytest.mark.asyncio
    async def test_disabled_toggle_is_403(self, store, monkeypatch):
        monkeypatch.setattr(
            f"{MODULE}.KiroCrewConfig.load", staticmethod(lambda: _cfg(auto_add=False))
        )
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post("/api/knowledge/agent-document", json={}, headers=SESSION)
            assert resp.status == 403
            assert (await resp.json())["code"] == "auto_add_documents_disabled"

    @pytest.mark.asyncio
    async def test_missing_pipeline_is_503(self, store, monkeypatch):
        monkeypatch.setattr(f"{MODULE}.KiroCrewConfig.load", staticmethod(_cfg))
        async with _client(_make_app(store)) as client:
            resp = await client.post("/api/knowledge/agent-document", json={}, headers=SESSION)
            assert resp.status == 503
            assert (await resp.json())["code"] == "pipeline_unavailable"

    @pytest.mark.asyncio
    async def test_invalid_json_is_400(self, store, monkeypatch):
        monkeypatch.setattr(f"{MODULE}.KiroCrewConfig.load", staticmethod(_cfg))
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post(
                "/api/knowledge/agent-document",
                data="{",
                headers={"Content-Type": "application/json", **SESSION},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_json"

    @pytest.mark.asyncio
    async def test_rejected_document_is_400(self, store, monkeypatch):
        monkeypatch.setattr(f"{MODULE}.KiroCrewConfig.load", staticmethod(_cfg))
        monkeypatch.setattr(
            f"{MODULE}.add_agent_document",
            AsyncMock(return_value={"status": "error", "error": "too short"}),
        )
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post(
                "/api/knowledge/agent-document",
                json={"title": "t", "content": "c"},
                headers=SESSION,
            )
            assert resp.status == 400
            body = await resp.json()
        assert (body["error"], body["code"]) == ("too short", "document_rejected")

    @pytest.mark.asyncio
    async def test_extraction_that_cannot_run_is_a_coded_503(self, store, monkeypatch):
        # The document was fine; this host cannot extract it (Kiro CLI signed out).
        monkeypatch.setattr(f"{MODULE}.KiroCrewConfig.load", staticmethod(_cfg))
        monkeypatch.setattr(
            f"{MODULE}.add_agent_document",
            AsyncMock(
                return_value={
                    "status": "error",
                    "error": "sign in",
                    "code": "knowledge_kiro_cli_signed_out",
                }
            ),
        )
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post(
                "/api/knowledge/agent-document",
                json={"title": "t", "content": "c"},
                headers=SESSION,
            )
            assert resp.status == 503
            body = await resp.json()
        assert (body["error"], body["code"]) == ("sign in", "knowledge_kiro_cli_signed_out")

    @pytest.mark.asyncio
    async def test_accepted_document_returns_result_and_coerces_fields(self, store, monkeypatch):
        monkeypatch.setattr(f"{MODULE}.KiroCrewConfig.load", staticmethod(_cfg))
        fake_add = AsyncMock(return_value={"status": "added", "title": "T", "item_ids": ["i1"]})
        monkeypatch.setattr(f"{MODULE}.add_agent_document", fake_add)
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post(
                "/api/knowledge/agent-document",
                json={"title": "T", "content": "body", "reason": None},
                headers=SESSION,
            )
            assert resp.status == 200
            assert (await resp.json())["status"] == "added"
        # None-valued optional fields arrive as empty strings, never as None.
        assert fake_add.await_args.kwargs["reason"] == ""
        assert fake_add.await_args.kwargs["source_uri"] == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("field", ["content", "source_uri"])
    async def test_a_lone_surrogate_is_a_coded_400(self, store, monkeypatch, field):
        # JSON's \ud800 decodes to a str UTF-8 cannot encode; the content hash and
        # the document slug both encode, so it answered 500 before.
        monkeypatch.setattr(f"{MODULE}.KiroCrewConfig.load", staticmethod(_cfg))
        body = {"title": "t", "content": "c", "source_uri": "https://e.test/x"}
        body[field] += "\ud800"
        pipeline = MagicMock(ingest_file=AsyncMock())
        async with _client(_make_app(store, pipeline=pipeline)) as client:
            resp = await client.post("/api/knowledge/agent-document", json=body, headers=SESSION)
            assert resp.status == 400
            assert await resp.json() == {
                "error": f"{field} contains characters that cannot be encoded",
                "code": "document_rejected",
            }
        pipeline.ingest_file.assert_not_awaited()


# ingest_text


class TestIngestText:
    @pytest.mark.asyncio
    async def test_unknown_source_is_404(self, store):
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post("/api/knowledge/sources/ghost/ingest-text", json={"text": "x"})
            assert resp.status == 404
            assert (await resp.json())["error"] == "source not found"

    @pytest.mark.asyncio
    async def test_missing_pipeline_is_503(self, store):
        sid = store.add_source("s", "web", "https://example.com")
        async with _client(_make_app(store)) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/ingest-text", json={"text": "x"}
            )
            assert resp.status == 503

    @pytest.mark.asyncio
    async def test_invalid_json_is_400(self, store):
        sid = store.add_source("s", "web", "https://example.com")
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/ingest-text",
                data="{",
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_empty_text_is_400(self, store):
        sid = store.add_source("s", "web", "https://example.com")
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/ingest-text", json={"text": ""})
            assert resp.status == 400
            assert (await resp.json())["error"] == "no text provided"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", [[1], 5, {"a": 1}], ids=["list", "int", "dict"])
    async def test_non_string_text_is_a_coded_400(self, store, text):
        sid = store.add_source("s", "web", "https://example.com")
        pipeline = MagicMock(ingest_file=AsyncMock(return_value="job-9"))
        async with _client(_make_app(store, pipeline=pipeline)) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/ingest-text", json={"text": text}
            )
            assert resp.status == 400
            assert await resp.json() == {
                "error": "text must be a string",
                "code": "invalid_field_type",
            }
        pipeline.ingest_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_lone_surrogate_in_text_is_a_coded_400(self, store):
        # JSON's \ud800 decodes to a str UTF-8 cannot encode, and the text is
        # written to the temp file as UTF-8, so it answered 500 before.
        sid = store.add_source("s", "web", "https://example.com")
        pipeline = MagicMock(ingest_file=AsyncMock(return_value="job-9"))
        async with _client(_make_app(store, pipeline=pipeline)) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/ingest-text", json={"text": "a\ud800b"}
            )
            assert resp.status == 400
            assert await resp.json() == {
                "error": "text contains characters that cannot be encoded",
                "code": "text_not_encodable",
            }
        pipeline.ingest_file.assert_not_awaited()

    @staticmethod
    def _real_pipeline(store):
        extractor = MagicMock(_pool=None)
        extractor.extract_batch = AsyncMock(
            side_effect=lambda contents: [
                {"category": "document", "summary": "s", "entities": []} for _ in contents
            ]
        )
        return IngestionPipeline(
            store=store,
            extractor=extractor,
            chunker=HeadingAwareChunker(),
            reader=FileReader(),
            embedder=None,
            dedup_enabled=False,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", [5, True, [1], {"a": 1}], ids=["int", "bool", "list", "dict"])
    async def test_a_non_string_name_falls_back_to_the_source_name(self, store, name):
        # The real pipeline reads the name as a path (Path(original_name)).
        sid = store.add_source("Saved page", "web", "https://example.com")
        async with _client(_make_app(store, pipeline=self._real_pipeline(store))) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/ingest-text", json={"text": "hello", "name": name}
            )
            assert resp.status == 200
        rows = store.db.execute("SELECT source_id FROM items").fetchall()
        assert [r["source_id"] for r in rows] == [sid]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("namespace", [[1], {"a": 1}], ids=["list", "dict"])
    async def test_a_list_or_object_namespace_falls_back_to_default(self, store, namespace):
        sid = store.add_source("Saved page", "web", "https://example.com")
        async with _client(_make_app(store, pipeline=self._real_pipeline(store))) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/ingest-text",
                json={"text": "hello", "namespace": namespace},
            )
            assert resp.status == 200
        rows = store.db.execute("SELECT namespace FROM items").fetchall()
        assert [r["namespace"] for r in rows] == ["default"]

    @pytest.mark.asyncio
    async def test_ingests_and_marks_source_synced(self, store):
        sid = store.add_source("s", "web", "https://example.com")
        pipeline = MagicMock(ingest_file=AsyncMock(return_value="job-9"))
        async with _client(_make_app(store, pipeline=pipeline)) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/ingest-text",
                json={"text": "hello", "name": "doc", "namespace": "work"},
            )
            assert resp.status == 200
            assert (await resp.json())["job_id"] == "job-9"
        row = store.db.execute("SELECT sync_status FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["sync_status"] == "synced"
        kwargs = pipeline.ingest_file.await_args.kwargs
        assert kwargs["original_name"] == "doc"
        assert kwargs["namespace"] == "work"
        # The temp file the handler wrote is removed on the way out.
        assert not Path(pipeline.ingest_file.await_args.args[0]).exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exc, logs_error", _INGEST_FAILURES, ids=_INGEST_FAILURE_IDS)
    async def test_ingest_failure_is_500_and_cleans_up(self, store, caplog, exc, logs_error):
        sid = store.add_source("s", "web", "https://example.com")
        pipeline = MagicMock(ingest_file=AsyncMock(side_effect=exc))
        with caplog.at_level(logging.ERROR, logger=kh.logger.name):
            async with _client(_make_app(store, pipeline=pipeline)) as client:
                resp = await client.post(
                    f"/api/knowledge/sources/{sid}/ingest-text", json={"text": "hello"}
                )
                assert resp.status == 500
                assert (await resp.json())["error"] == "internal server error"
        assert not Path(pipeline.ingest_file.await_args.args[0]).exists()
        assert bool([r for r in caplog.records if r.name == kh.logger.name]) is logs_error

    @pytest.mark.asyncio
    async def test_a_staged_file_the_os_will_not_remove_keeps_the_answer(
        self, store, held_staged, caplog
    ):
        """On Windows a scanner or indexer can hold the staged copy of the text, so
        removing it fails after the ingest already succeeded. The caller still gets
        its job id, and one warning names the file left behind."""
        sid = store.add_source("s", "web", "https://example.com")
        pipeline = MagicMock(ingest_file=AsyncMock(return_value="job-9"))
        with caplog.at_level(logging.WARNING, logger=kh.logger.name):
            async with _client(_make_app(store, pipeline=pipeline)) as client:
                resp = await client.post(
                    f"/api/knowledge/sources/{sid}/ingest-text", json={"text": "hello"}
                )
                assert resp.status == 200
                assert (await resp.json())["job_id"] == "job-9"
        assert len(held_staged) == 1
        assert _warnings_naming(caplog, held_staged[0]) == 1

    @pytest.mark.asyncio
    async def test_the_gate_is_held_from_the_lookup_through_the_ingest(self, store, monkeypatch):
        """The body read is an await between the source lookup and the ingest,
        and the handler holds the store's ingestion gate across it: a
        maintenance window cannot open while the body is in flight, and can
        once the request has answered."""
        sid = store.add_source("s", "web", "https://example.com")
        store.update_source(sid, sync_status="error")
        pipeline = IngestionPipeline.__new__(IngestionPipeline)
        pipeline.store = store
        pipeline.ingest_file = AsyncMock(return_value="job-9")
        seen: list[bool] = []

        async def _body_read(request, max_bytes=None):
            # flake-ok: 0.05 s bounds the probe; a held gate keeps the window shut at any speed
            with store.maintenance_window(timeout=0.05) as quiescent:
                seen.append(quiescent)
            return {"text": "hello"}, None

        monkeypatch.setattr(kh, "read_bounded_json", _body_read)
        async with _client(_make_app(store, pipeline=pipeline)) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/ingest-text", json={"text": "hello"}
            )
            assert resp.status == 200
        assert seen == [False], "the maintenance window opened during the body read"
        # flake-ok: 0.05 s bounds the probe; the handler drops the gate before it answers
        with store.maintenance_window(timeout=0.05) as quiescent:
            assert quiescent is True, "the gate stayed held after the request answered"


# the upload route's staged file

# Each exit that removes the staged upload: (file name, bytes, status, body).
_UPLOAD_EXITS = {
    "processing": ("notes.md", b"# notes\n", 200, None),
    "rejected_archive": (
        "deck.docx",
        b"PK\x03\x04" + bytes(60),
        400,
        {"error": ".docx archive rejected (bad_archive)"},
    ),
    "import_budget": ("notes.md", b"# notes\n", 429, None),
    "failure": ("notes.md", b"# notes\n", 500, {"error": "internal server error"}),
}


class TestUploadStagedFileTheOsWillNotRemove:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("exit_", list(_UPLOAD_EXITS))
    async def test_the_answer_is_kept_and_the_file_named(
        self, store, held_staged, caplog, monkeypatch, exit_
    ):
        """Each place the upload route removes its staged copy, the background
        ingest's included, is best effort: a copy the OS refuses to remove is left
        with one warning naming it, and the answer the route built still reaches
        the caller."""
        filename, data, status, body = _UPLOAD_EXITS[exit_]
        pipeline = MagicMock(
            reserve_import_budget=AsyncMock(return_value=None),
            ingest_file=AsyncMock(return_value="job-1"),
        )
        if exit_ == "import_budget":
            pipeline.reserve_import_budget.side_effect = ImportChunkBudgetError(
                budget=50, window_secs=60.0, spent=60
            )
        if exit_ == "failure":
            monkeypatch.setattr(
                f"{MODULE}._add_source_unique", MagicMock(side_effect=RuntimeError("boom"))
            )
        app = _make_app(store, pipeline=pipeline)
        app.router.add_post("/api/knowledge/ingest", kh.ingest_file)
        form = FormData()
        form.add_field("file", data, filename=filename)
        with caplog.at_level(logging.WARNING, logger=kh.logger.name):
            async with _client(app) as client:
                resp = await client.post("/api/knowledge/ingest", data=form)
                assert resp.status == status
                answer = await resp.json()
            # The processing exit removes its copy in the background ingest, after the
            # route answered; the other exits removed it before answering.
            await async_wait_until(
                lambda: held_staged, describe=lambda: "the staged file's removal"
            )
        if body is not None:
            assert answer == body
        assert len(held_staged) == 1
        assert _warnings_naming(caplog, held_staged[0]) == 1


# source delete / agent sync


class TestDeleteSourceBranches:
    @pytest.mark.asyncio
    async def test_unknown_source_is_404(self, store):
        async with _client(_make_app(store)) as client:
            assert (await client.delete("/api/knowledge/sources/ghost")).status == 404

    @pytest.mark.asyncio
    async def test_delete_never_tombstones_any_source(self, store, monkeypatch):
        """No source is recorded as dismissed, auto-added or not.

        The tombstone existed so a recurring discovery sweep could not re-create the
        auto source a user had just deleted. Both discovery loops are gone, so a
        deletion is final on its own and recording it would be a write nothing reads.
        """
        auto = store.add_source(
            "auto", "local_folder", "/tmp/auto", properties={"auto_added": True}
        )
        manual = store.add_source("manual", "local_folder", "/tmp/manual")
        seen: list[tuple] = []
        monkeypatch.setattr(
            store, "delete_source_cascade", lambda source_id: seen.append((source_id,))
        )
        async with _client(_make_app(store)) as client:
            for sid in (auto, manual):
                resp = await client.delete(f"/api/knowledge/sources/{sid}")
                assert resp.status == 200
                assert (await resp.json())["status"] == "deleted"
        # One positional argument each: the cascade has no dismissal parameter left
        # for a caller to pass, so neither row can be tombstoned by mistake.
        assert seen == [(auto,), (manual,)]
        assert not store.db.execute("SELECT 1 FROM dismissed_auto_sources").fetchall()

    @pytest.mark.asyncio
    async def test_unreadable_properties_do_not_block_the_delete(self, store, monkeypatch):
        sid = store.add_source("odd", "local_folder", "/tmp/odd")
        store.db.execute("UPDATE sources SET properties = ? WHERE id = ?", ("{not json", sid))
        store.db.commit()
        monkeypatch.setattr(store, "delete_source_cascade", lambda source_id: None)
        async with _client(_make_app(store)) as client:
            assert (await client.delete(f"/api/knowledge/sources/{sid}")).status == 200

    @pytest.mark.asyncio
    async def test_cascade_failure_is_500(self, store, monkeypatch):
        sid = store.add_source("s", "local_folder", "/tmp/s")

        def _boom(source_id):
            raise RuntimeError("locked")

        monkeypatch.setattr(store, "delete_source_cascade", _boom)
        async with _client(_make_app(store)) as client:
            resp = await client.delete(f"/api/knowledge/sources/{sid}")
            assert resp.status == 500
            assert (await resp.json())["error"] == "internal server error"


class TestSyncSourceAgentBranch:
    """The URL-fetch fallback taken when no connector handles the source type."""

    @pytest.mark.asyncio
    async def test_source_without_url_is_400(self, store):
        sid = store.add_source("s", "web", "")
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/sync")
            assert resp.status == 400
            assert (await resp.json())["error"] == "no URL to fetch"

    @pytest.mark.asyncio
    async def test_url_from_properties_when_uri_is_blank(self, store, monkeypatch):
        sid = store.add_source("s", "web", "", properties={"url": "https://e.test/a"})
        seen = {}

        async def _fake_sync(source_id, url, name, st, pipeline, *, claim_settled=None):
            # The handler holds the ingestion gate until the task reports its claim.
            if claim_settled is not None:
                claim_settled.set()
            seen["url"] = url

        monkeypatch.setattr(f"{MODULE}._background_url_sync", _fake_sync)
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/sync")
            assert resp.status == 200
            assert (await resp.json())["status"] == "syncing"
            # flake-ok: a loop-turn yield, not a wait: the handler answers after the fake has run
            await asyncio.sleep(0)
        assert seen["url"] == "https://e.test/a"

    @pytest.mark.asyncio
    async def test_sync_already_in_progress_is_409(self, store):
        sid = store.add_source("s", "web", "https://e.test/a")
        store.db.execute("UPDATE sources SET sync_status = 'syncing' WHERE id = ?", (sid,))
        store.db.commit()
        async with _client(_make_app(store, pipeline=MagicMock())) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/sync")
            assert resp.status == 409
            assert (await resp.json())["error"] == "sync already in progress"

    @pytest.mark.asyncio
    async def test_missing_pipeline_is_503(self, store):
        sid = store.add_source("s", "web", "https://e.test/a")
        async with _client(_make_app(store)) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/sync")
            assert resp.status == 503
            assert (await resp.json())["error"] == "pipeline not configured"

    @pytest.mark.asyncio
    async def test_spawns_background_sync_and_tracks_the_task(self, store, monkeypatch):
        sid = store.add_source("s", "web", "https://e.test/a")
        ran = asyncio.Event()

        async def _fake_sync(source_id, url, name, st, pipeline, *, claim_settled=None):
            # The handler holds the ingestion gate until the task reports its claim.
            if claim_settled is not None:
                claim_settled.set()
            ran.set()

        monkeypatch.setattr(f"{MODULE}._background_url_sync", _fake_sync)
        app = _make_app(store, pipeline=MagicMock())
        async with _client(app) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/sync")
            data = await resp.json()
            await await_until(ran, what="the background sync running")
        assert data == {"synced": False, "status": "syncing", "source_id": sid}
        # The task is parked in _bg_tasks so it cannot be garbage-collected
        # mid-flight, and is discarded once it finishes.
        assert app["_bg_tasks"] == set()


class TestBackgroundAgentSync:
    @pytest.mark.asyncio
    async def test_success_marks_source_synced_and_removes_temp_file(self, store, monkeypatch):
        sid = store.add_source("s", "web", "https://example.com")
        monkeypatch.setattr(
            f"{MODULE}.fetch_page",
            AsyncMock(return_value=FetchedPage("https://example.com", "fetched body", ".txt")),
        )
        pipeline = MagicMock(ingest_file=AsyncMock(return_value="j1"))
        await kh._background_url_sync(sid, "https://example.com", "S", store, pipeline)
        row = store.db.execute("SELECT sync_status FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["sync_status"] == "synced"
        assert not Path(pipeline.ingest_file.await_args.args[0]).exists()

    @pytest.mark.asyncio
    async def test_a_staged_page_the_os_will_not_remove_keeps_the_synced_status(
        self, store, held_staged, caplog, monkeypatch
    ):
        """The page ingested, so a staged copy the OS refuses to remove is left with
        one warning naming it, and the source still reads 'synced', not 'error'."""
        sid = store.add_source("s", "web", "https://example.com")
        monkeypatch.setattr(
            f"{MODULE}.fetch_page",
            AsyncMock(return_value=FetchedPage("https://example.com", "fetched body", ".txt")),
        )
        pipeline = MagicMock(ingest_file=AsyncMock(return_value="j1"))
        with caplog.at_level(logging.WARNING, logger=kh.logger.name):
            await kh._background_url_sync(sid, "https://example.com", "S", store, pipeline)
        row = store.db.execute("SELECT sync_status FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["sync_status"] == "synced"
        assert len(held_staged) == 1
        assert _warnings_naming(caplog, held_staged[0]) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exc, logs_error", _INGEST_FAILURES, ids=_INGEST_FAILURE_IDS)
    async def test_ingest_failure_marks_source_error(
        self, store, monkeypatch, caplog, exc, logs_error
    ):
        sid = store.add_source("s", "web", "https://example.com")
        monkeypatch.setattr(
            f"{MODULE}.fetch_page",
            AsyncMock(return_value=FetchedPage("https://example.com", "fetched body", ".txt")),
        )
        pipeline = MagicMock(ingest_file=AsyncMock(side_effect=exc))
        with caplog.at_level(logging.ERROR, logger=kh.logger.name):
            await kh._background_url_sync(sid, "https://example.com", "S", store, pipeline)
        row = store.db.execute("SELECT sync_status FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["sync_status"] == "error"
        assert bool([r for r in caplog.records if r.name == kh.logger.name]) is logs_error

    @pytest.mark.asyncio
    async def test_fetch_failure_marks_source_error(self, store, monkeypatch):
        sid = store.add_source("s", "web", "https://example.com")
        monkeypatch.setattr(f"{MODULE}.fetch_page", AsyncMock(side_effect=RuntimeError("offline")))
        await kh._background_url_sync(sid, "https://example.com", "S", store, MagicMock())
        row = store.db.execute("SELECT sync_status FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["sync_status"] == "error"
