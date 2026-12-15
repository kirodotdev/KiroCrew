"""Folders an older Kiro Crew registered by itself are removed, once.

A library written by a build that registered folders on its own can still hold those
rows: never scanned, still searched. The watcher's sweep removes every such row
nobody adopted (``remove_auto_registered_folders``), and
``import_bundle`` drops one a bundle carries. A folder a person added or confirmed
is kept, and files on disk are never touched.
"""

from __future__ import annotations

import json
from unittest.mock import patch
from uuid import uuid4

import pytest
from knowledge_helpers import store_fixture  # noqa: F401

AUTO = {"auto_added": True}
RETIRED = {"auto_added": True, "auto_registration_retired": True}


def _add(store, uri, props, status="active", stype="local_folder"):
    return store.add_source("s", stype, uri, properties={**props, "sync_status": status})


def _set_status(store, sid, status):
    store.db.execute("UPDATE sources SET sync_status = ? WHERE id = ?", (status, sid))
    store.db.commit()


def _ids(store):
    return {r[0] for r in store.db.execute("SELECT id FROM sources").fetchall()}


def _item(store, sid, title):
    return store.add_item(title, f"{title} body", "document", source_id=sid)


class TestRemoveAutoRegisteredFolders:
    def test_removes_exactly_the_unadopted_auto_rows(self, store, tmp_path):
        folder = tmp_path / "legacy"
        folder.mkdir()
        (folder / "note.md").write_text("kept on disk", encoding="utf-8")
        never_touched = _add(store, str(folder), AUTO)
        parked = _add(store, "/tmp/parked", RETIRED)
        _set_status(store, parked, "pending_confirmation")  # what the scan funnel leaves
        store.merge_source_properties(parked, last_synced="2026-01-01T00:00:00")
        vault = _add(store, "/tmp/vault", AUTO, stype="obsidian_vault")
        hand_added = _add(store, "/tmp/mine", {}, status="pending_confirmation")
        confirmed = _add(store, "/tmp/confirmed", RETIRED)  # Confirm made it active
        paused_after_confirm = _add(store, "/tmp/paused", RETIRED, status="paused")
        agent = _add(store, "agent://", AUTO, stype="agent")
        doomed = _item(store, never_touched, "legacy note")
        kept = _item(store, hand_added, "my note")

        removed = store.remove_auto_registered_folders()

        assert {r["id"] for r in removed} == {never_touched, parked, vault}
        assert [r["items"] for r in removed if r["id"] == never_touched] == [1]
        assert _ids(store) == {hand_added, confirmed, paused_after_confirm, agent}
        assert store.get_item(doomed) is None
        assert store.search_items_fts("legacy") == []
        assert store.get_item(kept) is not None
        assert (folder / "note.md").read_text(encoding="utf-8") == "kept on disk"

    def test_pending_marker_preserves_imported_content_but_removes_local_or_empty(self, store):
        imported = _add(store, "/tmp/imported", RETIRED, status="pending_confirmation")
        local = _add(store, "/tmp/local", RETIRED, status="pending_confirmation")
        empty = _add(store, "/tmp/empty", RETIRED, status="pending_confirmation")
        store.merge_source_properties(local, last_synced="2026-01-01T00:00:00")
        imported_item = _item(store, imported, "imported note")
        local_item = _item(store, local, "local note")

        removed = store.remove_auto_registered_folders()

        assert {r["id"] for r in removed} == {local, empty}
        assert _ids(store) == {imported}
        assert store.get_item(imported_item) is not None
        assert store.get_item(local_item) is None

    @pytest.mark.parametrize("adopted_first", [True, False])
    def test_imported_folder_keeps_location_only_content(self, store, adopted_first):
        rows = (
            ("adopted", RETIRED, "pending_confirmation"),
            ("auto", AUTO, "active"),
        )
        if not adopted_first:
            rows = rows[::-1]
        sources = {
            name: _add(store, f"/tmp/{name}", props, status=status) for name, props, status in rows
        }
        adopted, auto = sources["adopted"], sources["auto"]
        item_id = _item(store, auto, "locationneedle")
        store.add_source_location(item_id, adopted)
        assert store.get_source_by_uri("/tmp/adopted")["last_synced"] is None
        assert [
            row[0]
            for row in store.db.execute(
                "SELECT id FROM sources WHERE source_type IN (?, ?)",
                ("local_folder", "obsidian_vault"),
            )
        ] == list(sources.values())

        removed = store.remove_auto_registered_folders()

        assert {row["id"] for row in removed} == {auto}
        assert _ids(store) == {adopted}
        assert store.get_item(item_id)["source_id"] == adopted
        assert {row["id"] for row in store.search_items_fts("locationneedle")} == {item_id}

    def test_imported_content_is_rechecked_under_the_lock(self, store):
        sid = _add(store, "/tmp/rechecked", RETIRED, status="pending_confirmation")
        store.merge_source_properties(sid, last_synced="2026-01-01T00:00:00")
        item_id = _item(store, sid, "rechecked note")
        real_delete = store.delete_source_cascade

        def import_first(source_id, **kw):
            store.db.execute("UPDATE sources SET last_synced = NULL WHERE id = ?", (source_id,))
            store.db.commit()
            return real_delete(source_id, **kw)

        with patch.object(store, "delete_source_cascade", import_first):
            assert store.remove_auto_registered_folders() == []
        assert sid in _ids(store)
        assert store.get_item(item_id) is not None

    def test_runs_once(self, store):
        _add(store, "/tmp/first", AUTO)
        assert len(store.remove_auto_registered_folders()) == 1
        # A row that reads unadopted after the pass (a bundle restores an adopted
        # folder at pending_confirmation with its marker) is left alone.
        late = _add(store, "/tmp/late", RETIRED)
        _set_status(store, late, "pending_confirmation")
        assert store.remove_auto_registered_folders() == []
        assert late in _ids(store)

    def test_a_row_confirmed_meanwhile_is_kept(self, store):
        """The predicate is re-read under the write lock, not trusted from the scan."""
        sid = _add(store, "/tmp/race", AUTO)
        real_delete = store.delete_source_cascade

        def confirm_first(source_id, **kw):
            store.merge_source_properties(
                source_id, set_keys={"auto_registration_retired": True}, sync_status="active"
            )
            return real_delete(source_id, **kw)

        with patch.object(store, "delete_source_cascade", confirm_first):
            assert store.remove_auto_registered_folders() == []
        assert sid in _ids(store)

    @pytest.mark.asyncio
    async def test_the_sweep_runs_it_and_audits_each_removal(self, store):
        from kiro_crew.knowledge.watcher import KnowledgeWatcher

        sid = _add(store, "/tmp/swept", AUTO)
        events: list[dict] = []

        class _Sel:
            @staticmethod
            def log_tool_invocation(**kw):
                events.append(kw)

        watcher = KnowledgeWatcher(store=store, pipeline=object(), interval=1)
        with patch("kiro_crew.knowledge.watcher.sel", lambda: _Sel()):
            await watcher._remove_auto_registered_folders()

        assert sid not in _ids(store)
        removed = [
            e for e in events if e["tool_name"] == "knowledge.source.auto_registered_removed"
        ]
        assert len(removed) == 1, events
        assert f"source_id={sid}" in removed[0]["resources"]


class TestImportDropsUnadoptedAutoFolders:
    @staticmethod
    def _source(sid, uri, props, status):
        return {
            "id": sid,
            "name": "imported",
            "source_type": "local_folder",
            "uri": uri,
            "sync_status": status,
            "properties": json.dumps(props),
        }

    def test_pending_marker_uses_bundle_sync_provenance_and_items(self, store):
        imported, local, empty = (str(uuid4()) for _ in range(3))
        sources = [
            self._source(imported, "/tmp/imported", RETIRED, "pending_confirmation"),
            self._source(local, "/tmp/local", RETIRED, "pending_confirmation"),
            self._source(empty, "/tmp/empty", RETIRED, "pending_confirmation"),
        ]
        sources[1]["last_synced"] = "2026-01-01T00:00:00"
        items = [
            {
                "id": str(uuid4()),
                "title": title,
                "content": "body",
                "item_type": "document",
                "source_id": sid,
            }
            for sid, title in ((imported, "imported note"), (local, "local note"))
        ]

        result = store.import_bundle({"sources": sources, "items": items})

        assert result["auto_sources_dropped"] == 2
        assert result["items_imported"] == 1
        assert _ids(store) == {imported}
        assert store.get_item(items[0]["id"]) is not None
        assert store.get_item(items[1]["id"]) is None
        assert store.remove_auto_registered_folders() == []
        assert store.get_item(items[0]["id"]) is not None

    def test_import_keeps_adopted_folder_with_location_only_content(self, store):
        auto, adopted, item_id = (str(uuid4()) for _ in range(3))
        bundle = {
            "sources": [
                self._source(adopted, "/tmp/adopted", RETIRED, "pending_confirmation"),
                self._source(auto, "/tmp/auto", AUTO, "active"),
            ],
            "items": [
                {
                    "id": item_id,
                    "title": "locationneedle",
                    "content": "shared document body",
                    "item_type": "document",
                    "source_id": auto,
                }
            ],
            "source_locations": [{"id": str(uuid4()), "item_id": item_id, "source_id": adopted}],
        }

        result = store.import_bundle(bundle)

        assert result["auto_sources_dropped"] == 1
        assert result["items_imported"] == 1
        assert _ids(store) == {adopted}
        assert store.get_source_by_uri("/tmp/adopted")["sync_status"] == "pending_confirmation"
        assert store.get_item(item_id)["source_id"] == adopted
        assert {row["id"] for row in store.search_items_fts("locationneedle")} == {item_id}
        assert store.remove_auto_registered_folders() == []
        assert store.get_item(item_id)["source_id"] == adopted

    def test_shared_item_survives_under_a_kept_source_and_is_searchable(self, store):
        auto, kept, bound, item_id = (str(uuid4()) for _ in range(4))
        local_kept = _add(store, "/tmp/kept", {})
        refused = self._source(bound, "bedrock-kb://refused", {}, "active")
        refused["source_type"] = "bedrock_kb"
        bundle = {
            "sources": [
                self._source(auto, "/tmp/auto", AUTO, "active"),
                self._source(kept, "/tmp/kept", {}, "active"),
                refused,
            ],
            "items": [
                {
                    "id": item_id,
                    "title": "sharedneedle",
                    "content": "shared document body",
                    "item_type": "document",
                    "source_id": auto,
                }
            ],
            "source_locations": [
                {"id": str(uuid4()), "item_id": item_id, "source_id": sid}
                for sid in (auto, bound, kept)
            ],
        }

        result = store.import_bundle(bundle)

        assert result["auto_sources_dropped"] == 1
        assert result["sources_refused"] == 1
        assert result["items_imported"] == 1
        assert store.get_item(item_id)["source_id"] == local_kept
        assert {r["id"] for r in store.search_items_fts("sharedneedle")} == {item_id}
        assert [
            r[0]
            for r in store.db.execute(
                "SELECT source_id FROM source_locations WHERE item_id = ?", (item_id,)
            )
        ] == [local_kept]

    def test_shared_item_is_withheld_when_its_kept_source_holds_the_document(self, store):
        local_kept = _add(store, "/tmp/kept", {})
        local_item = store.add_item("a.md", "dupneedle body", "document", source_id=local_kept)
        state_sql = (
            "INSERT INTO folder_file_state (source_id, file_path, content_hash, "
            "text_hash, mtime, item_ids, last_seen, status, attempts) "
            "VALUES (?, '/tmp/kept/a.md', 'raw', 'text', 1.0, ?, '2026-01-01', 'done', 0)"
        )
        store.db.execute(state_sql, (local_kept, json.dumps([local_item])))
        store.db.commit()
        auto, kept, item_id = (str(uuid4()) for _ in range(3))
        bundle = {
            "sources": [
                self._source(auto, "/tmp/auto", AUTO, "active"),
                self._source(kept, "/tmp/kept", {}, "active"),
            ],
            "items": [
                {
                    "id": item_id,
                    "title": "a.md",
                    "content": "dupneedle body",
                    "item_type": "document",
                    "source_id": auto,
                }
            ],
            "source_locations": [{"id": str(uuid4()), "item_id": item_id, "source_id": kept}],
            "folder_file_state": [
                {
                    "source_id": kept,
                    "file_path": "/tmp/kept/a.md",
                    "content_hash": "raw",
                    "text_hash": "text",
                    "mtime": 1.0,
                    "item_ids": json.dumps([item_id]),
                    "last_seen": "2026-01-01",
                    "status": "done",
                    "attempts": 0,
                }
            ],
        }

        result = store.import_bundle(bundle)

        assert result["auto_sources_dropped"] == 1
        assert result["items_imported"] == 0
        assert store.get_item(item_id) is None
        assert {r["id"] for r in store.search_items_fts("dupneedle")} == {local_item}

    def test_drops_an_unadopted_one_with_its_items_and_keeps_an_adopted_one(self, store):
        auto, adopted = str(uuid4()), str(uuid4())
        bundle = {
            "version": 1,
            "sources": [
                self._source(auto, "/tmp/auto", AUTO, "active"),
                self._source(adopted, "/tmp/adopted", RETIRED, "synced"),
            ],
            "items": [
                {
                    "id": str(uuid4()),
                    "title": "t",
                    "content": "c",
                    "item_type": "document",
                    "source_id": auto,
                },
            ],
            "entities": [],
            "relations": [],
            "source_locations": [],
        }

        result = store.import_bundle(bundle)

        assert result["auto_sources_dropped"] == 1
        assert result["items_imported"] == 0
        assert _ids(store) == {adopted}
