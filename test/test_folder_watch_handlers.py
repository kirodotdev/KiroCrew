"""Tests for folder watch API endpoints (confirm, pause, resume, files, retry, skip)."""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import knowledge_sources
from kiro_crew.dashboard.handlers.knowledge import (
    add_source,
    confirm_source,
    delete_source,
    list_source_files,
    pause_source,
    rename_source,
    resume_source,
    retry_file,
    skip_file,
)
from kiro_crew.knowledge.store import KnowledgeStore


@pytest.fixture()
def store(tmp_path):
    s = KnowledgeStore(str(tmp_path / "test.db"))
    yield s
    s.close()


def _make_app(store, watcher=None):
    """Create minimal app with folder watch routes."""
    from kiro_crew.knowledge.connectors.local_folder import LocalFolderConnector

    app = web.Application()
    state = MagicMock()
    state.knowledge_store = store
    app["state"] = state
    # Register LocalFolderConnector so folder sources pass validation
    sync = MagicMock()
    sync.get_connector = lambda t: LocalFolderConnector() if t in ("local_folder", "obsidian_vault") else None
    app["knowledge_sync"] = sync
    if watcher:
        app["knowledge_watcher"] = watcher
    app.router.add_post("/api/knowledge/sources", add_source)
    app.router.add_post("/api/knowledge/sources/{id}/confirm", confirm_source)
    app.router.add_post("/api/knowledge/sources/{id}/pause", pause_source)
    app.router.add_post("/api/knowledge/sources/{id}/resume", resume_source)
    app.router.add_get("/api/knowledge/sources/{id}/files", list_source_files)
    app.router.add_post("/api/knowledge/sources/{id}/files/retry", retry_file)
    app.router.add_post("/api/knowledge/sources/{id}/files/skip", skip_file)
    app.router.add_patch("/api/knowledge/sources/{id}", rename_source)
    app.router.add_delete("/api/knowledge/sources/{id}", delete_source)
    return app


class TestAddSourceFolder:
    @pytest.mark.asyncio
    async def test_a_folder_spelled_with_a_trailing_slash_or_dot_is_added_once(self, store, tmp_path):
        vault = tmp_path / "vault"
        vault.mkdir()
        watcher = MagicMock()
        watcher._folder_watcher = MagicMock()
        watcher._folder_watcher._walk = MagicMock(return_value=[])

        # The platform separator, as the handler builds its alternate spellings
        # with os.sep.
        trailing, dotted = f"{vault}{os.sep}", f"{vault}{os.sep}."
        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            first = await client.post("/api/knowledge/sources", json={
                "source_type": "local_folder", "uri": trailing
            })
            assert first.status == 201
            first_id = (await first.json())["id"]
            for spelling in (str(vault), trailing, dotted):
                resp = await client.post("/api/knowledge/sources", json={
                    "source_type": "local_folder", "uri": spelling
                })
                data = await resp.json()
                if spelling == trailing:
                    # The exact stored spelling keeps its existing answer.
                    assert resp.status == 409 and data["id"] == first_id
                else:
                    # Another spelling of it is answered with that row, not refused.
                    assert resp.status == 200
                    assert data["status"] == "exists"
                    assert data["id"] == first_id

        uris = [r["uri"] for r in store.db.execute("SELECT uri FROM sources").fetchall()]
        assert uris == [trailing]

    @pytest.mark.asyncio
    async def test_a_forward_slash_folder_spelling_is_added_once(self, store, tmp_path):
        """On Windows "/" is a separator too, so ``C:/x/`` and ``C:\\x`` are one folder."""
        vault = tmp_path / "vault"
        vault.mkdir()
        watcher = MagicMock()
        watcher._folder_watcher = MagicMock()
        watcher._folder_watcher._walk = MagicMock(return_value=[])
        forward = f"{vault.as_posix()}/"
        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            first = await client.post("/api/knowledge/sources", json={
                "source_type": "local_folder", "uri": forward
            })
            assert first.status == 201
            first_id = (await first.json())["id"]
            for spelling in (str(vault), f"{vault}{os.sep}", vault.as_posix()):
                if spelling == forward:  # POSIX: the same spelling, the exact-uri 409 path
                    continue
                resp = await client.post("/api/knowledge/sources", json={
                    "source_type": "local_folder", "uri": spelling
                })
                data = await resp.json()
                assert resp.status == 200, data
                assert data["status"] == "exists" and data["id"] == first_id

        uris = [r["uri"] for r in store.db.execute("SELECT uri FROM sources").fetchall()]
        assert uris == [forward]

    @pytest.mark.asyncio
    async def test_a_folder_stored_with_the_alternate_separator_is_matched(
        self, store, tmp_path, monkeypatch
    ):
        """A row spelled with ``os.altsep`` is the same folder (Windows: ``C:/x/`` vs ``C:\\x``).

        POSIX has no altsep, so the platform pair is mirrored: "\\" plays the
        alternate separator and the stored row uses it.
        """
        vault = tmp_path / "vault"
        vault.mkdir()
        watcher = MagicMock()
        watcher._folder_watcher = MagicMock()
        watcher._folder_watcher._walk = MagicMock(return_value=[])
        alt = "/" if os.sep == "\\" else "\\"
        if os.altsep is None:
            monkeypatch.setattr(os, "altsep", alt)
        stored = str(vault).replace(os.sep, alt) + alt
        sid = store.add_source("vault", "local_folder", stored)
        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            resp = await client.post("/api/knowledge/sources", json={
                "source_type": "local_folder", "uri": str(vault)
            })
            data = await resp.json()
        assert resp.status == 200, data
        assert data["status"] == "exists" and data["id"] == sid

    @pytest.mark.asyncio
    @pytest.mark.parametrize("suffix", ["", "/", "/."])
    async def test_a_case_only_folder_spelling_is_added_once_on_windows(
        self, store, tmp_path, monkeypatch, suffix
    ):
        """Windows paths ignore letter case, so ``D:\\Notes`` and ``d:\\notes`` are one folder.

        The handler folds case with ``normcase``; Windows' rule (``ntpath``) is
        swapped in so the case-sensitive test host answers as Windows would. The
        other spelling is made a real directory too, as on Windows it would be.
        """
        monkeypatch.setattr(knowledge_sources, "normcase", ntpath.normcase)
        vault = tmp_path / "Vault"
        vault.mkdir()
        other = tmp_path / "vAULT"
        other.mkdir(exist_ok=True)
        watcher = MagicMock()
        watcher._folder_watcher = MagicMock()
        watcher._folder_watcher._walk = MagicMock(return_value=[])
        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            first = await client.post(
                "/api/knowledge/sources", json={"source_type": "local_folder", "uri": str(vault)}
            )
            assert first.status == 201
            first_id = (await first.json())["id"]
            resp = await client.post(
                "/api/knowledge/sources",
                json={"source_type": "local_folder", "uri": f"{other}{suffix}"},
            )
            data = await resp.json()
        assert resp.status == 200, data
        assert data["status"] == "exists" and data["id"] == first_id
        uris = [r["uri"] for r in store.db.execute("SELECT uri FROM sources").fetchall()]
        assert uris == [str(vault)]

    @pytest.mark.asyncio
    async def test_a_windows_row_in_other_case_and_separators_is_matched(
        self, store, tmp_path, monkeypatch
    ):
        """A stored row mixing separators and case still names the folder on Windows."""
        monkeypatch.setattr(knowledge_sources, "normcase", ntpath.normcase)
        vault = tmp_path / "vault"
        vault.mkdir()
        watcher = MagicMock()
        watcher._folder_watcher = MagicMock()
        watcher._folder_watcher._walk = MagicMock(return_value=[])
        stored = str(vault.parent).upper().replace("/", "\\") + "/VAULT\\"
        sid = store.add_source("vault", "obsidian_vault", stored)
        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            resp = await client.post(
                "/api/knowledge/sources", json={"source_type": "local_folder", "uri": str(vault)}
            )
            data = await resp.json()
        assert resp.status == 200, data
        assert data["status"] == "exists" and data["id"] == sid
        assert data["warning"] == f"This folder is already a source ({stored})."

    @pytest.mark.asyncio
    async def test_folders_differing_only_in_case_stay_two_sources_on_posix(
        self, store, tmp_path, monkeypatch
    ):
        """POSIX paths keep letter case, so ``/x/Vault`` and ``/x/vault`` are two folders."""
        monkeypatch.setattr(knowledge_sources, "normcase", posixpath.normcase)
        upper = tmp_path / "Vault"
        upper.mkdir()
        lower = tmp_path / "vault"
        lower.mkdir(exist_ok=True)
        watcher = MagicMock()
        watcher._folder_watcher = MagicMock()
        watcher._folder_watcher._walk = MagicMock(return_value=[])
        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            for folder in (upper, lower):
                resp = await client.post(
                    "/api/knowledge/sources",
                    json={"source_type": "local_folder", "uri": str(folder)},
                )
                assert resp.status == 201, await resp.json()
        uris = [r["uri"] for r in store.db.execute("SELECT uri FROM sources").fetchall()]
        assert sorted(uris) == sorted([str(upper), str(lower)])

    def test_a_bare_windows_drive_in_other_case_is_matched(self, store, monkeypatch):
        """``d:`` has one spelling, already folded, and still finds a ``D:`` row on Windows."""
        monkeypatch.setattr(knowledge_sources, "normcase", ntpath.normcase)
        sid = store.add_source("drive", "local_folder", "D:")
        spellings = knowledge_sources._folder_spellings("d:", "\\", "/")
        row = knowledge_sources._folder_row_by_case(store, spellings)
        assert row is not None and row["id"] == sid

    def test_a_bare_windows_drive_is_not_spelled_as_its_root(self):
        """``C:`` is drive-relative (the drive's current directory), not ``C:\\``."""
        from kiro_crew.dashboard.handlers.knowledge_sources import _folder_spellings

        assert _folder_spellings("C:", "\\", "/") == ["C:"]
        assert _folder_spellings("C:\\x", "\\", "/") == [
            "C:\\x", "C:\\x\\", "C:\\x\\.", "C:/x", "C:/x/", "C:/x/.",
        ]

    @pytest.mark.asyncio
    async def test_folder_returns_pending_confirmation(self, store, tmp_path):
        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / "note.md").write_text("hello")

        watcher = MagicMock()
        watcher._folder_watcher = MagicMock()
        watcher._folder_watcher._walk = MagicMock(return_value=[(str(vault / "note.md"), 1000.0)])

        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            resp = await client.post("/api/knowledge/sources", json={
                "name": "test", "source_type": "local_folder", "uri": str(vault)
            })
            assert resp.status == 201
            data = await resp.json()
            assert data["status"] == "pending_confirmation"
            assert data["file_count"] == 1
            # The dashboard picks the row's control from the sync_status COLUMN,
            # not the properties JSON: only 'pending_confirmation' there renders
            # the Confirm button that starts the scan. A column left at its
            # 'pending' default makes the source unstartable.
            row = store.db.execute(
                "SELECT sync_status FROM sources WHERE id = ?", (data["id"],)).fetchone()
            assert row["sync_status"] == "pending_confirmation"

    @pytest.mark.asyncio
    async def test_folder_sensitive_path_rejected(self, store, tmp_path):
        vault = tmp_path / "vault"
        vault.mkdir()
        async with TestClient(TestServer(_make_app(store))) as client:
            with patch("kiro_crew.dashboard.handlers.knowledge.is_sensitive_path", return_value=True):
                resp = await client.post("/api/knowledge/sources", json={
                    "name": "test", "source_type": "local_folder", "uri": str(vault)
                })
            assert resp.status == 403

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source_type", ["local_folder", "local_file"])
    async def test_an_unencodable_name_is_a_400_not_a_500(self, store, tmp_path, source_type):
        # JSON's \ud800 decodes to a str UTF-8 cannot encode, and the insert
        # binds the name as UTF-8, so it answered 500 before.
        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / "a.md").write_text("x")
        uri = str(vault) if source_type == "local_folder" else str(vault / "a.md")
        watcher = MagicMock()
        watcher._folder_watcher._walk = MagicMock(return_value=[])
        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            resp = await client.post("/api/knowledge/sources", json={
                "name": "n\ud800", "source_type": source_type, "uri": uri
            })
            assert resp.status == 400
            assert (await resp.json()).get("code") == "text_not_encodable"
        assert store.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0


class TestConfirmSource:
    @pytest.mark.asyncio
    async def test_confirm_starts_scan(self, store, tmp_path):
        vault = tmp_path / "vault"
        vault.mkdir()
        sid = store.add_source("test", "local_folder", str(vault),
                               properties={"sync_status": "pending_confirmation"})

        watcher = MagicMock()
        watcher._folder_watcher = MagicMock()
        watcher._folder_watcher.scan_source = AsyncMock(return_value={"new": 0})

        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/confirm")
            assert resp.status == 200
            data = await resp.json()
            assert data["status"] == "scanning"

    @pytest.mark.asyncio
    async def test_confirm_not_found(self, store):
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.post("/api/knowledge/sources/nonexistent/confirm")
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_confirm_sensitive_path_blocked(self, store, tmp_path):
        sid = store.add_source("test", "local_folder", str(tmp_path))
        async with TestClient(TestServer(_make_app(store))) as client:
            with patch("kiro_crew.dashboard.handlers.knowledge.is_sensitive_path", return_value=True):
                resp = await client.post(f"/api/knowledge/sources/{sid}/confirm")
            assert resp.status == 403


class TestPauseSource:
    @pytest.mark.asyncio
    async def test_pause_sets_paused(self, store, tmp_path):
        sid = store.add_source("test", "local_folder", str(tmp_path), properties={})
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/pause")
            assert resp.status == 200
            data = await resp.json()
            assert data["status"] == "paused"

        row = store.db.execute("SELECT properties, sync_status FROM sources WHERE id = ?", (sid,)).fetchone()
        props = json.loads(row["properties"])
        assert props["scan_paused"] is True
        assert row["sync_status"] == "paused"

    @pytest.mark.asyncio
    async def test_pause_records_the_status_in_one_place(self, store, tmp_path):
        """The pause lands in the COLUMN the watcher's pre-scan skip reads, and
        nowhere else: a second copy in the properties JSON is what let a paused
        folder go on being walked every sweep while one store said "active"."""
        sid = store.add_source(
            "test", "local_folder", str(tmp_path), properties={"sync_status": "active"},
        )
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/pause")
            assert resp.status == 200
        row = store.db.execute(
            "SELECT sync_status, properties FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["sync_status"] == "paused"
        assert "sync_status" not in json.loads(row["properties"])


class TestResumeSource:
    @pytest.mark.asyncio
    async def test_resume_clears_pause(self, store, tmp_path):
        vault = tmp_path / "vault"
        vault.mkdir()
        sid = store.add_source("test", "local_folder", str(vault),
                               properties={"scan_paused": True})

        watcher = MagicMock()
        watcher._folder_watcher = MagicMock()
        watcher._folder_watcher.scan_source = AsyncMock(return_value={"new": 0})

        async with TestClient(TestServer(_make_app(store, watcher))) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/resume")
            assert resp.status == 200

    @pytest.mark.asyncio
    async def test_resume_sensitive_path_blocked(self, store, tmp_path):
        sid = store.add_source("test", "local_folder", str(tmp_path))
        async with TestClient(TestServer(_make_app(store))) as client:
            with patch("kiro_crew.dashboard.handlers.knowledge.is_sensitive_path", return_value=True):
                resp = await client.post(f"/api/knowledge/sources/{sid}/resume")
            assert resp.status == 403


class TestListSourceFiles:
    @pytest.mark.asyncio
    async def test_returns_file_list(self, store):
        sid = store.add_source("test", "local_folder", "/tmp/vault")
        store.db.execute(
            "INSERT INTO folder_file_state (source_id, file_path, last_seen, status, item_ids) VALUES (?, ?, ?, ?, ?)",
            (sid, "/tmp/vault/a.md", "2026-01-01", "done", '["item1"]'))
        store.db.execute(
            "INSERT INTO folder_file_state (source_id, file_path, last_seen, status, error_message) VALUES (?, ?, ?, ?, ?)",
            (sid, "/tmp/vault/b.md", "2026-01-01", "failed", "parse error"))
        store.db.execute(
            "INSERT INTO folder_file_state (source_id, file_path, last_seen, status) VALUES (?, ?, ?, ?)",
            (sid, "/tmp/vault/c.md", "2026-01-01", "skipped"))
        store.db.commit()

        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.get(f"/api/knowledge/sources/{sid}/files")
            assert resp.status == 200
            data = await resp.json()
            assert data["total"] == 3
            assert data["done"] == 1
            assert data["failed"] == 1
            assert data["skipped"] == 1

    @pytest.mark.asyncio
    async def test_a_deduped_file_counts_as_done_so_the_scan_can_finish(self, store):
        sid = store.add_source("test", "local_folder", "/tmp/vault")
        for name, status in (("a.md", "done"), ("b.md", "deduped")):
            store.db.execute(
                "INSERT INTO folder_file_state (source_id, file_path, last_seen, status, item_ids)"
                " VALUES (?, ?, ?, ?, ?)",
                (sid, f"/tmp/vault/{name}", "2026-01-01", status, "[]"))
        store.db.commit()

        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.get(f"/api/knowledge/sources/{sid}/files")
            data = await resp.json()
        assert data["total"] == 2
        assert data["done"] == 2
        assert data["done"] + data["failed"] + data["skipped"] == data["total"]


class TestRetryFile:
    @pytest.mark.asyncio
    async def test_retry_resets_to_pending(self, store):
        sid = store.add_source("test", "local_folder", "/tmp/vault")
        store.db.execute(
            "INSERT INTO folder_file_state (source_id, file_path, last_seen, status, error_message) VALUES (?, ?, ?, ?, ?)",
            (sid, "/tmp/vault/a.md", "2026-01-01", "failed", "error"))
        store.db.commit()

        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/files/retry",
                                     json={"file_path": "/tmp/vault/a.md"})
            assert resp.status == 200

        row = store.db.execute(
            "SELECT status, error_message FROM folder_file_state WHERE source_id = ? AND file_path = ?",
            (sid, "/tmp/vault/a.md")).fetchone()
        assert row["status"] == "pending"
        assert row["error_message"] is None

    @pytest.mark.asyncio
    async def test_retry_sensitive_path_blocked(self, store):
        sid = store.add_source("test", "local_folder", "/tmp/vault")
        async with TestClient(TestServer(_make_app(store))) as client:
            with patch("kiro_crew.dashboard.handlers.knowledge.is_sensitive_path", return_value=True):
                resp = await client.post(f"/api/knowledge/sources/{sid}/files/retry",
                                         json={"file_path": "/home/user/.ssh/id_rsa"})
            assert resp.status == 403

    @pytest.mark.asyncio
    async def test_retry_missing_file_path(self, store):
        sid = store.add_source("test", "local_folder", "/tmp/vault")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/files/retry", json={})
            assert resp.status == 400


class TestSkipFile:
    @pytest.mark.asyncio
    async def test_skip_marks_skipped(self, store):
        sid = store.add_source("test", "local_folder", "/tmp/vault")
        store.db.execute(
            "INSERT INTO folder_file_state (source_id, file_path, last_seen, status) VALUES (?, ?, ?, ?)",
            (sid, "/tmp/vault/a.md", "2026-01-01", "failed"))
        store.db.commit()

        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.post(f"/api/knowledge/sources/{sid}/files/skip",
                                     json={"file_path": "/tmp/vault/a.md"})
            assert resp.status == 200

        row = store.db.execute(
            "SELECT status FROM folder_file_state WHERE source_id = ? AND file_path = ?",
            (sid, "/tmp/vault/a.md")).fetchone()
        assert row["status"] == "skipped"


class TestRenameSource:
    @pytest.mark.asyncio
    async def test_rename_updates_name(self, store):
        sid = store.add_source("Old Name", "local_file", "/tmp/doc.md")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}", json={"name": "New Name"})
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            assert data["name"] == "New Name"
        row = store.db.execute("SELECT name FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["name"] == "New Name"

    @pytest.mark.asyncio
    async def test_rename_trims_whitespace(self, store):
        sid = store.add_source("Old", "local_file", "/tmp/doc.md")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}", json={"name": "  Trimmed  "})
            assert resp.status == 200
        row = store.db.execute("SELECT name FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["name"] == "Trimmed"

    @pytest.mark.asyncio
    async def test_rename_empty_name_rejected(self, store):
        sid = store.add_source("Old", "local_file", "/tmp/doc.md")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}", json={"name": "   "})
            assert resp.status == 400
        row = store.db.execute("SELECT name FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["name"] == "Old"

    @pytest.mark.asyncio
    async def test_rename_non_string_rejected(self, store):
        sid = store.add_source("Old", "local_file", "/tmp/doc.md")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}", json={"name": 123})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_rename_unencodable_name_is_a_400_not_a_500(self, store):
        sid = store.add_source("Old", "local_file", "/tmp/doc.md")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}", json={"name": "\ud800"})
            assert resp.status == 400
            assert (await resp.json())["code"] == "text_not_encodable"
        assert store.db.execute("SELECT name FROM sources WHERE id = ?", (sid,)).fetchone()["name"] == "Old"

    @pytest.mark.asyncio
    async def test_item_update_unencodable_text_is_a_400_not_a_500(self, store):
        from kiro_crew.dashboard.handlers.knowledge import update_item

        sid = store.add_source("S", "local_file", "/tmp/doc.md")
        iid = store.add_item(title="t", content="c", item_type="note", source_id=sid)
        app = _make_app(store)
        app.router.add_patch("/api/knowledge/items/{id}", update_item)
        async with TestClient(TestServer(app)) as client:
            resp = await client.patch(f"/api/knowledge/items/{iid}", json={"title": "\ud800"})
            assert resp.status == 400
            assert (await resp.json())["code"] == "text_not_encodable"
            ok = await client.patch(f"/api/knowledge/items/{iid}", json={"tags": ["\ud800"]})
            assert ok.status == 200  # a list is stored as escaped JSON, as before
        assert store.get_item(iid)["title"] == "t"

    @pytest.mark.asyncio
    async def test_rename_too_long_rejected(self, store):
        sid = store.add_source("Old", "local_file", "/tmp/doc.md")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}", json={"name": "x" * 201})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_rename_unknown_id_404(self, store):
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch("/api/knowledge/sources/nonexistent", json={"name": "X"})
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_rename_invalid_json_400(self, store):
        sid = store.add_source("Old", "local_file", "/tmp/doc.md")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}", data="not json",
                                      headers={"Content-Type": "application/json"})
            assert resp.status == 400


class TestEditIgnorePatterns:
    @pytest.mark.asyncio
    async def test_a_folder_source_takes_trimmed_patterns_and_keeps_its_other_properties(
            self, store, tmp_path):
        sid = store.add_source("Notes", "local_folder", str(tmp_path),
                               properties={"recursive": True, "ignore_patterns": [".trash/*"]})
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}",
                                      json={"ignore_patterns": [" generated/** ", "", ".trash/*"]})
            assert resp.status == 200
            assert (await resp.json())["ignore_patterns"] == ["generated/**", ".trash/*"]
        row = store.db.execute("SELECT name, properties FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["name"] == "Notes"
        assert json.loads(row["properties"]) == {
            "recursive": True, "ignore_patterns": ["generated/**", ".trash/*"]}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("source_type,patterns", [
        ("local_file", ["*.md"]),
        ("local_folder", "sub/*"),
        ("local_folder", ["sub/*", 3]),
    ])
    async def test_a_non_folder_source_or_a_non_list_is_refused_unwritten(
            self, store, tmp_path, source_type, patterns):
        sid = store.add_source("Old", source_type, str(tmp_path / "x"))
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}",
                                      json={"name": "New", "ignore_patterns": patterns})
            assert resp.status == 400
        row = store.db.execute("SELECT name, properties FROM sources WHERE id = ?", (sid,)).fetchone()
        assert row["name"] == "Old"
        assert "ignore_patterns" not in json.loads(row["properties"] or "{}")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("patterns,limit", [
        (["p"] * 1001, "1000 patterns"),
        (["x" * 1025], "1024 characters"),
    ])
    async def test_too_many_or_too_long_patterns_are_refused_naming_the_limit(
            self, store, tmp_path, patterns, limit):
        sid = store.add_source("Notes", "local_folder", str(tmp_path))
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}",
                                      json={"ignore_patterns": patterns})
            assert resp.status == 400
            body = await resp.json()
            assert body["code"] == "ignore_patterns_too_large"
            assert limit in body["error"]
            create = await client.post("/api/knowledge/sources", json={
                "source_type": "local_folder", "uri": str(tmp_path / "other"),
                "properties": {"ignore_patterns": patterns}})
            assert create.status == 400
            assert limit in (await create.json())["error"]
        row = store.db.execute("SELECT properties FROM sources WHERE id = ?", (sid,)).fetchone()
        assert "ignore_patterns" not in json.loads(row["properties"] or "{}")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("patterns", ["sub/*", [{"p": "x" * 2000}], ["ok", 3]])
    async def test_create_refuses_ignore_patterns_that_are_not_a_list_of_strings(
            self, store, tmp_path, patterns):
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.post("/api/knowledge/sources", json={
                "source_type": "local_folder", "uri": str(tmp_path),
                "properties": {"ignore_patterns": patterns}})
            assert resp.status == 400
            assert (await resp.json())["error"] == "ignore_patterns must be a list of strings"
        assert store.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0

    @pytest.mark.asyncio
    async def test_a_source_deleted_before_the_write_is_a_404_not_a_success(
            self, store, tmp_path, monkeypatch):
        sid = store.add_source("Notes", "local_folder", str(tmp_path))
        # The row goes between the handler's read and its write.
        monkeypatch.setattr(store, "merge_source_properties", lambda *a, **k: None)
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.patch(f"/api/knowledge/sources/{sid}",
                                      json={"ignore_patterns": ["generated/**"]})
            assert resp.status == 404
            assert (await resp.json())["code"] == "source_not_found"


class TestFilePathType:
    """A non-empty file_path that is not a string is caller error, not a 500.

    The sensitive-path check hands it to ``Path()`` and ``is_sensitive_path``,
    which raise on a number, list, object or bool. An empty value of any type
    keeps its ``file_path required`` answer.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["retry", "skip"])
    @pytest.mark.parametrize("value", [5, 1.5, True, ["/tmp/vault/a.md"], {"p": "a"}])
    async def test_a_non_string_file_path_is_400(self, store, verb, value):
        sid = store.add_source("test", "local_folder", "/tmp/vault")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/files/{verb}", json={"file_path": value}
            )
            assert resp.status == 400
            body = json.loads(await resp.text())
        assert body == {"error": "file_path must be a string", "code": "invalid_field_type"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["retry", "skip"])
    @pytest.mark.parametrize("value", [None, 0, False, [], {}, ""])
    async def test_an_empty_file_path_of_any_type_is_still_required(self, store, verb, value):
        sid = store.add_source("test", "local_folder", "/tmp/vault")
        async with TestClient(TestServer(_make_app(store))) as client:
            resp = await client.post(
                f"/api/knowledge/sources/{sid}/files/{verb}", json={"file_path": value}
            )
            assert resp.status == 400
            body = json.loads(await resp.text())
        assert body == {"error": "file_path required"}
