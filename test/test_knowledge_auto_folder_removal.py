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
