"""Folders an older Kiro Crew registered by itself, and nobody touched since, are removed.

``may_remove_auto_folder`` lists what ALLOWS a delete; any other row is kept. The
watcher's sweep removes every allowed row (``remove_auto_registered_folders``), and
``import_bundle`` drops one a bundle carries. Files on disk are never touched.

The baseline row below meets every condition. Each ``TestEachConditionKeepsTheRow``
case breaks exactly one of them and must see the row kept.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from knowledge_helpers import store_fixture  # noqa: F401

AUTO = {"auto_added": True}
PARKED = {"auto_added": True, "auto_registration_retired": True}
SYNCED_AT = "2026-01-01T00:00:00"


def _add(store, uri, props, status="active", stype="local_folder"):
    return store.add_source("s", stype, uri, properties={**props, "sync_status": status})


def _set_status(store, sid, status):
    store.db.execute("UPDATE sources SET sync_status = ? WHERE id = ?", (status, sid))
    store.db.commit()


def _ids(store):
    return {r[0] for r in store.db.execute("SELECT id FROM sources").fetchall()}


def _item(store, sid, title):
    return store.add_item(title, f"{title} body", "document", source_id=sid)


def _baseline(store, uri="/tmp/legacy", props=PARKED, stype="local_folder"):
    """A row the scan funnel parked after an older build synced it here, one item."""
    sid = _add(store, uri, props, status="pending_confirmation", stype=stype)
    store.merge_source_properties(sid, last_synced=SYNCED_AT)
    return sid, _item(store, sid, "legacyneedle")


class _Sel:
    def __init__(self):
        self.events: list[dict] = []

    def log_tool_invocation(self, **kw):
        self.events.append(kw)


class TestTheBaselineRow:
    def test_is_removed_with_its_items_and_the_file_stays(self, store, tmp_path):
        folder = tmp_path / "legacy"
        folder.mkdir()
        (folder / "note.md").write_text("kept on disk", encoding="utf-8")
        sid, item_id = _baseline(store, uri=str(folder))
        mine = _add(store, "/tmp/mine", {}, status="pending_confirmation")
        kept = _item(store, mine, "my note")

        removed = store.remove_auto_registered_folders()

        assert removed == [{"id": sid, "uri": str(folder), "items": 1}]
        assert _ids(store) == {mine}
        assert store.get_item(item_id) is None
        assert store.search_items_fts("legacyneedle") == []
        assert store.get_item(kept) is not None
        assert (folder / "note.md").read_text(encoding="utf-8") == "kept on disk"

    def test_an_obsidian_vault_is_removed_too(self, store):
        sid, _ = _baseline(store, stype="obsidian_vault")
        assert [r["id"] for r in store.remove_auto_registered_folders()] == [sid]


class TestEachConditionKeepsTheRow:
    """The baseline with exactly one condition broken stays, items and all."""

    @staticmethod
    def _assert_kept(store, sid, item_id):
        assert store.remove_auto_registered_folders() == []
        assert sid in _ids(store)
        assert store.get_item(item_id) is not None

    def test_not_auto_added(self, store):
        sid, item_id = _baseline(store, props={"auto_registration_retired": True})
        self._assert_kept(store, sid, item_id)

    def test_the_agent_aggregate(self, store):
        sid, item_id = _baseline(store, uri="agent://", stype="agent")
        self._assert_kept(store, sid, item_id)

    def test_properties_that_are_not_an_object(self, store):
        sid, item_id = _baseline(store)
        store.db.execute("UPDATE sources SET properties = '[]' WHERE id = ?", (sid,))
        store.db.commit()
        self._assert_kept(store, sid, item_id)

    @pytest.mark.parametrize("status", ["active", "paused", "synced"])
    def test_any_other_status(self, store, status):
        sid, item_id = _baseline(store)
        _set_status(store, sid, status)
        self._assert_kept(store, sid, item_id)

    def test_no_retired_marker(self, store):
        sid, item_id = _baseline(store, props=AUTO)
        self._assert_kept(store, sid, item_id)

    def test_scan_paused_set(self, store):
        sid, item_id = _baseline(store, props={**PARKED, "scan_paused": True})
        self._assert_kept(store, sid, item_id)

    def test_never_synced_here(self, store):
        sid = _add(store, "/tmp/legacy", PARKED, status="pending_confirmation")
        item_id = _item(store, sid, "legacyneedle")
        assert store.get_source_by_uri("/tmp/legacy")["last_synced"] is None
        self._assert_kept(store, sid, item_id)

    def test_an_edited_item(self, store):
        sid, item_id = _baseline(store)
        store.update_item(item_id, title="renamed by a person")
        row = store.db.execute(
            "SELECT created_at <> updated_at FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        assert row[0] == 1
        self._assert_kept(store, sid, item_id)

    def test_an_owned_item_shared_to_another_source(self, store):
        sid, item_id = _baseline(store)
        other = _add(store, "/tmp/other", {})
        store.add_source_location(item_id, other)
        self._assert_kept(store, sid, item_id)
        assert store.get_item(item_id)["source_id"] == sid

    def test_a_location_on_content_another_source_owns(self, store):
        sid, item_id = _baseline(store)
        other = _add(store, "/tmp/other", {})
        theirs = _item(store, other, "theirs")
        store.add_source_location(theirs, sid)
        self._assert_kept(store, sid, item_id)
        assert store.get_item(theirs) is not None


class TestReviewerCases:
    def test_an_adopted_folder_imported_from_a_backup_is_kept(self, store):
        sid, item_id = str(uuid4()), str(uuid4())
        bundle = {
            "sources": [
                {
                    "id": sid,
                    "name": "adopted",
                    "source_type": "local_folder",
                    "uri": "/tmp/adopted",
                    "sync_status": "synced",
                    "properties": json.dumps(PARKED),
                }
            ],
            "items": [
                {
                    "id": item_id,
                    "title": "adoptedneedle",
                    "content": "body",
                    "item_type": "document",
                    "source_id": sid,
                }
            ],
        }
        assert store.import_bundle(bundle)["auto_sources_dropped"] == 0
        row = store.get_source_by_uri("/tmp/adopted")
        assert (row["sync_status"], row["last_synced"]) == ("pending_confirmation", None)

        assert store.remove_auto_registered_folders() == []
        assert store.get_item(item_id) is not None

    @pytest.mark.parametrize("holder_first", [True, False])
    def test_a_folder_holding_content_only_through_a_location_is_kept(self, store, holder_first):
        uris = ["/tmp/holder", "/tmp/owner"] if holder_first else ["/tmp/owner", "/tmp/holder"]
        made = {}
        for uri in uris:
            made[uri] = _add(store, uri, PARKED, status="pending_confirmation")
            store.merge_source_properties(made[uri], last_synced=SYNCED_AT)
        holder, owner = made["/tmp/holder"], made["/tmp/owner"]
        item_id = _item(store, owner, "locationneedle")
        store.add_source_location(item_id, holder)

        assert store.remove_auto_registered_folders() == []
        assert _ids(store) == {holder, owner}
        assert {r["id"] for r in store.search_items_fts("locationneedle")} == {item_id}

    def test_a_paused_auto_folder_with_no_marker_is_kept(self, store):
        sid = _add(store, "/tmp/paused", AUTO, status="paused")
        store.merge_source_properties(sid, last_synced=SYNCED_AT)
        item_id = _item(store, sid, "pausedneedle")

        assert store.remove_auto_registered_folders() == []
        assert store.get_item(item_id) is not None


class TestTheSweep:
    def test_a_row_confirmed_meanwhile_is_kept(self, store):
        """The predicate is re-read under the write lock, not trusted from the first read."""
        sid, item_id = _baseline(store)
        real_delete = store.delete_source_cascade

        def confirm_first(source_id, **kw):
            store.merge_source_properties(source_id, sync_status="active")
            return real_delete(source_id, **kw)

        with patch.object(store, "delete_source_cascade", confirm_first):
            assert store.remove_auto_registered_folders() == []
        assert sid in _ids(store)
        assert store.get_item(item_id) is not None

    @pytest.mark.asyncio
    async def test_the_sweep_runs_it_and_audits_each_removal(self, store):
        from kiro_crew.knowledge.watcher import KnowledgeWatcher

        sid, _ = _baseline(store)
        sel = _Sel()
        watcher = KnowledgeWatcher(store=store, pipeline=object(), interval=1)
        with patch("kiro_crew.knowledge.watcher.sel", lambda: sel):
            await watcher._remove_auto_registered_folders()

        assert sid not in _ids(store)
        removed = [
            e for e in sel.events if e["tool_name"] == "knowledge.source.auto_registered_removed"
        ]
        assert len(removed) == 1, sel.events
        assert f"source_id={sid}" in removed[0]["resources"]

    @pytest.mark.asyncio
    async def test_an_active_untouched_row_is_parked_then_removed(self, store, tmp_path):
        from kiro_crew.knowledge.watcher import KnowledgeWatcher

        folder = tmp_path / "legacy"
        folder.mkdir()
        sid = _add(store, str(folder), AUTO)
        store.merge_source_properties(sid, last_synced=SYNCED_AT)
        item_id = _item(store, sid, "legacyneedle")
        sel = _Sel()
        watcher = KnowledgeWatcher(store=store, pipeline=object(), interval=1)
        watcher._folder_watcher._do_scan = AsyncMock()  # type: ignore[method-assign]
        with (
            patch("kiro_crew.knowledge.watcher.sel", lambda: sel),
            patch("kiro_crew.knowledge.folder_watcher.sel", lambda: sel),
        ):
            await watcher._scan()
            row = store.get_source_by_uri(str(folder))
            assert row["sync_status"] == "pending_confirmation"
            assert store.get_item(item_id) is not None

            await watcher._scan()

        watcher._folder_watcher._do_scan.assert_not_awaited()
        assert sid not in _ids(store)
        assert store.get_item(item_id) is None


class TestImport:
    @staticmethod
    def _bundle(sid, item_id, props=PARKED, status="pending_confirmation", synced=SYNCED_AT):
        source = {
            "id": sid,
            "name": "imported",
            "source_type": "local_folder",
            "uri": "/tmp/imported",
            "sync_status": status,
            "properties": json.dumps(props),
        }
        if synced is not None:
            source["last_synced"] = synced
        return {
            "sources": [source],
            "items": [
                {
                    "id": item_id,
                    "title": "importneedle",
                    "content": "body",
                    "item_type": "document",
                    "source_id": sid,
                    "created_at": SYNCED_AT,
                    "updated_at": SYNCED_AT,
                }
            ],
            "source_locations": [],
        }

    def test_a_row_the_sweep_would_remove_is_dropped_with_its_items(self, store):
        sid, item_id = str(uuid4()), str(uuid4())

        result = store.import_bundle(self._bundle(sid, item_id))

        assert result["auto_sources_dropped"] == 1
        assert result["items_imported"] == 0
        assert _ids(store) == set()
        assert store.get_item(item_id) is None
        assert store.search_items_fts("importneedle") == []

    def _shared(self, bundle, sid, item_id):
        bundle["sources"].append(
            {
                "id": "kept",
                "name": "kept",
                "source_type": "local_folder",
                "uri": "/tmp/kept",
                "sync_status": "active",
                "properties": "{}",
            }
        )
        bundle["source_locations"].append(
            {"id": str(uuid4()), "item_id": item_id, "source_id": "kept"}
        )

    def _location_only(self, bundle, sid, item_id):
        self._shared(bundle, sid, item_id)
        bundle["source_locations"].clear()
        theirs = {**bundle["items"][0], "id": str(uuid4()), "source_id": "kept"}
        bundle["items"].append(theirs)
        bundle["source_locations"].append(
            {"id": str(uuid4()), "item_id": theirs["id"], "source_id": sid}
        )

    def _edited(self, bundle, sid, item_id):
        bundle["items"][0]["updated_at"] = "2026-02-01T00:00:00"

    def _never_synced(self, bundle, sid, item_id):
        del bundle["sources"][0]["last_synced"]

    def _active(self, bundle, sid, item_id):
        bundle["sources"][0]["sync_status"] = "active"

    def _paused(self, bundle, sid, item_id):
        bundle["sources"][0]["sync_status"] = "paused"

    def _synced(self, bundle, sid, item_id):
        bundle["sources"][0]["sync_status"] = "synced"

    def _agent(self, bundle, sid, item_id):
        bundle["sources"][0]["source_type"] = "agent"

    @pytest.mark.parametrize(
        "breaker",
        [
            "_shared",
            "_location_only",
            "_edited",
            "_never_synced",
            "_active",
            "_paused",
            "_synced",
            "_agent",
        ],
    )
    def test_a_row_breaking_one_condition_arrives(self, store, breaker):
        sid, item_id = str(uuid4()), str(uuid4())
        bundle = self._bundle(sid, item_id)
        getattr(self, breaker)(bundle, sid, item_id)

        result = store.import_bundle(bundle)

        assert result["auto_sources_dropped"] == 0
        assert store.get_source_by_uri("/tmp/imported") is not None
        assert store.get_item(item_id) is not None
