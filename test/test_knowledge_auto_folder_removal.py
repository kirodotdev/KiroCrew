"""Folders an older Kiro Crew registered by itself, and nobody touched since, are removed.

``may_remove_auto_folder`` lists what ALLOWS a delete; any other row is kept. Only the
watcher's sweep removes (``remove_auto_registered_folders``), inside the store's
maintenance window; ``import_bundle`` keeps every row it reads. Files on disk are
never touched.

The baseline rows below are what each of the two removed auto-registration paths
wrote (the drop folder and a project's docs folder), scanned once by that build and
then parked by today's scan funnel. Each ``TestEachChangeKeepsTheRow`` case changes
exactly one thing and must see the row kept. Item stamps are written as fixed
values, so no case depends on the wall clock.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from knowledge_helpers import store_factory_fixture, store_fixture  # noqa: F401

AUTO = {"auto_added": True}
PARKED = {"auto_added": True, "auto_registration_retired": True}
SYNCED_AT = "2026-01-01T00:00:00"
EDITED_AT = "2026-02-01T00:00:00"

# What the drop-folder path wrote: autosource.ensure_drop_source.
DROP_NAME = "Workspace Documents"
DROP_PROPS = {"auto_added": True}
# What the project-docs path wrote: project_docs.project_source_properties(),
# doc_filter.project_doc_properties() merged in.
PROJECT_PROPS = {
    "auto_added": True,
    "source_kind": "project_docs",
    "max_files": 2000,
    "confine_to_root": True,
    "include_extensions": [".docx", ".md", ".org", ".pdf"],
    "ignore_patterns": [
        "*SKILL.md",
        "*.egg-info/*",
        "AGENTS.md",
        "CLAUDE.md",
        "KIRO.md",
        "GEMINI.md",
        "CHANGELOG.md",
        "CODE_OF_CONDUCT.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "AUTHORS.md",
        "NOTICE.md",
        "CODEOWNERS",
        "LICENSE*",
    ],
    "extra_skip_dirs": [
        "__snapshots__",
        "_vendor",
        "builtin_skills",
        "coverage",
        "examples",
        "fixtures",
        "htmlcov",
        "i18n",
        "locales",
        "migrations",
        "scratch",
        "site-packages",
        "skills",
        "snapshots",
        "temp",
        "test-data",
        "testdata",
        "tmp",
        "vendor",
    ],
    "min_file_bytes": 2048,
}
SHAPES = {
    "drop": (lambda uri: DROP_NAME, DROP_PROPS),
    "project": (lambda uri: f"{Path(uri).name} docs", PROJECT_PROPS),
}
# What a scan by the older build left on the row: the ingest finalize's hash and
# reader metadata, and the sweep's attempt stamp.
SCANNED = {
    "content_hash": "abc",
    "format": "md",
    "title": "note",
    "file_size": 12,
    "extension": ".md",
    "line_count": 1,
    "sweep_attempted_at": SYNCED_AT,
}


def _add(store, uri, props, status="active", stype="local_folder", name="s"):
    return store.add_source(name, stype, uri, properties={**props, "sync_status": status})


def _set_status(store, sid, status):
    store.db.execute("UPDATE sources SET sync_status = ? WHERE id = ?", (status, sid))
    store.db.commit()


def _set_props(store, sid, props):
    store.db.execute("UPDATE sources SET properties = ? WHERE id = ?", (json.dumps(props), sid))
    store.db.commit()


def _props(store, sid):
    return json.loads(
        store.db.execute("SELECT properties FROM sources WHERE id = ?", (sid,)).fetchone()[0]
    )


def _ids(store):
    return {r[0] for r in store.db.execute("SELECT id FROM sources").fetchall()}


def _stamp(store, item_id, created_at, updated_at):
    store.db.execute(
        "UPDATE items SET created_at = ?, updated_at = ? WHERE id = ?",
        (created_at, updated_at, item_id),
    )
    store.db.commit()


def _item(store, sid, title, namespace="default"):
    """An untouched item: both stamps pinned to one fixed value."""
    item_id = store.add_item(title, f"{title} body", "document", source_id=sid, namespace=namespace)
    _stamp(store, item_id, SYNCED_AT, SYNCED_AT)
    return item_id


def _scanned_item(store, sid, title):
    """An untouched item plus the ``folder_file_state`` row a folder scan writes for it."""
    item_id = _item(store, sid, title)
    store.db.execute(
        "INSERT INTO folder_file_state (source_id, file_path, item_ids, last_seen, status) "
        "VALUES (?, ?, ?, ?, 'done')",
        (sid, f"{title}.md", json.dumps([item_id]), SYNCED_AT),
    )
    store.db.commit()
    return item_id


def _edit(store, item_id):
    """A person's edit, its stamps pinned apart whatever the clock reads."""
    store.update_item(item_id, title="renamed by a person")
    _stamp(store, item_id, SYNCED_AT, EDITED_AT)


def _auto_row(store, uri, shape="drop"):
    """A row as one old path created it, scanned once by that build, then parked."""
    name_of, written = SHAPES[shape]
    sid = _add(store, uri, written, name=name_of(uri))
    store.merge_source_properties(
        sid, set_keys=SCANNED, sync_status="synced", last_synced=SYNCED_AT
    )
    assert store.retire_auto_registered_folder(sid)
    return sid


def _baseline(store, uri="/tmp/legacy", shape="drop"):
    sid = _auto_row(store, uri, shape)
    row = store.get_source_by_uri(uri)
    assert row["sync_status"] == "pending_confirmation"
    assert _props(store, sid) == {**SHAPES[shape][1], **SCANNED, "auto_registration_retired": True}
    return sid, _scanned_item(store, sid, "legacyneedle")


class _Sel:
    def __init__(self):
        self.events: list[dict] = []

    def log_tool_invocation(self, **kw):
        self.events.append(kw)


both_shapes = pytest.mark.parametrize("shape", ["drop", "project"])


class TestTheBaselineRow:
    @both_shapes
    def test_is_removed_with_its_items_and_the_file_stays(self, store, tmp_path, shape):
        folder = tmp_path / "legacy"
        folder.mkdir()
        (folder / "note.md").write_text("kept on disk", encoding="utf-8")
        sid, item_id = _baseline(store, uri=str(folder), shape=shape)
        mine = _add(store, "/tmp/mine", {}, status="pending_confirmation")
        kept = _item(store, mine, "my note")

        removed = store.remove_auto_registered_folders()

        assert removed == [{"id": sid, "uri": str(folder), "items": 1}]
        assert _ids(store) == {mine}
        assert store.get_item(item_id) is None
        assert store.search_items_fts("legacyneedle") == []
        assert store.get_item(kept) is not None
        assert (folder / "note.md").read_text(encoding="utf-8") == "kept on disk"

    def test_the_extraction_backfill_stamps_are_machine_only(self, store):
        sid, _ = _baseline(store)
        store.merge_source_properties(
            sid, set_keys={"extraction_backfill": 1, "extraction_backfill_since": SYNCED_AT}
        )
        assert [r["id"] for r in store.remove_auto_registered_folders()] == [sid]


class TestEachChangeKeepsTheRow:
    """The baseline with exactly one thing changed stays, items and all."""

    @staticmethod
    def _assert_kept(store, sid, item_id):
        assert store.remove_auto_registered_folders() == []
        assert sid in _ids(store)
        assert store.get_item(item_id) is not None

    @both_shapes
    def test_renamed_through_the_patch_routes_store_call(self, store, shape):
        sid, item_id = _baseline(store, shape=shape)
        store.update_source(sid, name="My notes")
        self._assert_kept(store, sid, item_id)

    @both_shapes
    def test_ignore_patterns_set_through_the_patch_routes_store_call(self, store, shape):
        sid, item_id = _baseline(store, shape=shape)
        # The store call the PATCH route's _set_ignore_patterns_row makes.
        assert store.merge_source_properties(sid, set_keys={"ignore_patterns": ["*.log"]})
        self._assert_kept(store, sid, item_id)

    @both_shapes
    def test_scan_paused_set(self, store, shape):
        sid, item_id = _baseline(store, shape=shape)
        _set_props(store, sid, {**_props(store, sid), "scan_paused": True})
        self._assert_kept(store, sid, item_id)

    @both_shapes
    def test_an_unknown_property_key(self, store, shape):
        sid, item_id = _baseline(store, shape=shape)
        store.merge_source_properties(sid, set_keys={"namespace": "work"})
        self._assert_kept(store, sid, item_id)

    @both_shapes
    def test_no_retired_marker(self, store, shape):
        sid, item_id = _baseline(store, shape=shape)
        store.merge_source_properties(sid, remove_keys=("auto_registration_retired",))
        self._assert_kept(store, sid, item_id)

    @both_shapes
    def test_not_auto_added(self, store, shape):
        sid, item_id = _baseline(store, shape=shape)
        store.merge_source_properties(sid, remove_keys=("auto_added",))
        self._assert_kept(store, sid, item_id)

    def test_a_project_value_the_path_did_not_write(self, store):
        sid, item_id = _baseline(store, shape="project")
        store.merge_source_properties(sid, set_keys={"confine_to_root": False})
        self._assert_kept(store, sid, item_id)

    def test_a_marker_that_is_not_a_boolean(self, store):
        sid, item_id = _baseline(store)
        store.merge_source_properties(sid, set_keys={"auto_added": 1})
        self._assert_kept(store, sid, item_id)

    def test_an_obsidian_vault(self, store):
        sid, item_id = _baseline(store)
        store.db.execute("UPDATE sources SET source_type = 'obsidian_vault' WHERE id = ?", (sid,))
        store.db.commit()
        self._assert_kept(store, sid, item_id)

    def test_the_agent_aggregate(self, store):
        sid = _add(
            store, "agent://", PARKED, status="pending_confirmation", stype="agent", name=DROP_NAME
        )
        store.merge_source_properties(sid, last_synced=SYNCED_AT)
        self._assert_kept(store, sid, _item(store, sid, "agentneedle"))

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

    def test_never_synced_here(self, store):
        sid = _add(store, "/tmp/legacy", PARKED, status="pending_confirmation", name=DROP_NAME)
        item_id = _item(store, sid, "legacyneedle")
        assert store.get_source_by_uri("/tmp/legacy")["last_synced"] is None
        self._assert_kept(store, sid, item_id)

    def test_an_edited_item(self, store):
        sid, item_id = _baseline(store)
        _edit(store, item_id)
        row = store.db.execute(
            "SELECT created_at <> updated_at FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        assert row[0] == 1
        self._assert_kept(store, sid, item_id)

    def test_an_owned_item_no_scan_listed(self, store):
        sid, scanned = _baseline(store)
        item_id = _item(store, sid, "unlistedneedle")
        self._assert_kept(store, sid, item_id)
        assert store.get_item(scanned) is not None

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
                    "name": DROP_NAME,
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
        assert store.import_bundle(bundle)["items_imported"] == 1
        row = store.get_source_by_uri("/tmp/adopted")
        assert (row["sync_status"], row["last_synced"]) == ("pending_confirmation", None)

        assert store.remove_auto_registered_folders() == []
        assert store.get_item(item_id) is not None

    def test_an_item_imported_under_a_parked_row_is_kept(self, store):
        """A bundle source with the uri of a local parked row files its items under that row."""
        sid, local_item = _baseline(store)
        bundle_sid, imported = str(uuid4()), str(uuid4())
        bundle = {
            "sources": [
                {
                    "id": bundle_sid,
                    "name": DROP_NAME,
                    "source_type": "local_folder",
                    "uri": "/tmp/legacy",
                    "sync_status": "synced",
                    "properties": json.dumps(PARKED),
                }
            ],
            "items": [
                {
                    "id": imported,
                    "title": "importedneedle",
                    "content": "body",
                    "item_type": "document",
                    "source_id": bundle_sid,
                    "created_at": SYNCED_AT,
                    "updated_at": SYNCED_AT,
                }
            ],
        }
        assert store.import_bundle(bundle)["items_imported"] == 1
        assert store.get_item(imported)["source_id"] == sid

        assert store.remove_auto_registered_folders() == []
        assert sid in _ids(store)
        assert {r["id"] for r in store.search_items_fts("importedneedle")} == {imported}
        assert store.get_item(local_item) is not None

    @pytest.mark.parametrize("holder_first", [True, False])
    def test_a_folder_holding_content_only_through_a_location_is_kept(self, store, holder_first):
        uris = ["/tmp/holder", "/tmp/owner"] if holder_first else ["/tmp/owner", "/tmp/holder"]
        made = {uri: _auto_row(store, uri) for uri in uris}
        holder, owner = made["/tmp/holder"], made["/tmp/owner"]
        item_id = _item(store, owner, "locationneedle")
        store.add_source_location(item_id, holder)

        assert store.remove_auto_registered_folders() == []
        assert _ids(store) == {holder, owner}
        assert {r["id"] for r in store.search_items_fts("locationneedle")} == {item_id}

    def test_a_paused_auto_folder_with_no_marker_is_kept(self, store):
        sid = _add(store, "/tmp/paused", AUTO, status="paused", name=DROP_NAME)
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

    def test_a_row_renamed_meanwhile_is_kept(self, store):
        sid, item_id = _baseline(store)
        real_delete = store.delete_source_cascade

        def rename_first(source_id, **kw):
            store.update_source(source_id, name="My notes")
            return real_delete(source_id, **kw)

        with patch.object(store, "delete_source_cascade", rename_first):
            assert store.remove_auto_registered_folders() == []
        assert store.get_item(item_id) is not None

    def test_a_window_that_never_drained_removes_nothing_until_one_does(self, store):
        sid, item_id = _baseline(store)
        drained = iter([False, True])
        waits = []

        @contextmanager
        def window(timeout):
            waits.append(timeout)
            yield next(drained)

        with patch.object(store, "maintenance_window", window):
            assert store.remove_auto_registered_folders() == []
            assert sid in _ids(store)
            assert store.get_item(item_id) is not None

            assert [r["id"] for r in store.remove_auto_registered_folders()] == [sid]
        assert len(waits) == 2
        assert store.get_item(item_id) is None

    def test_a_pass_with_nothing_to_remove_takes_no_window(self, store):
        """A sweep with no candidate never holds new ingests at the gate."""
        hand = _add(store, "/tmp/hand", {}, status="pending_confirmation")
        waits = []

        @contextmanager
        def window(timeout):
            waits.append(timeout)
            yield True

        with patch.object(store, "maintenance_window", window):
            assert store.remove_auto_registered_folders() == []
        assert waits == []
        assert hand in _ids(store)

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
    async def test_a_removal_before_a_failing_one_is_still_audited(self, store):
        from kiro_crew.knowledge.watcher import KnowledgeWatcher

        first, _ = _baseline(store, uri="/tmp/legacy-a")
        second, _ = _baseline(store, uri="/tmp/legacy-b")
        real_delete = store.delete_source_cascade
        calls = []

        def fail_the_second(source_id, **kw):
            calls.append(source_id)
            if len(calls) == 2:
                raise RuntimeError("disk gone")
            return real_delete(source_id, **kw)

        sel = _Sel()
        watcher = KnowledgeWatcher(store=store, pipeline=object(), interval=1)
        with (
            patch("kiro_crew.knowledge.watcher.sel", lambda: sel),
            patch.object(store, "delete_source_cascade", fail_the_second),
            pytest.raises(RuntimeError),
        ):
            await watcher._remove_auto_registered_folders()

        assert len(calls) == 2
        gone = {first, second} - _ids(store)
        assert gone == {calls[0]}
        removed = [
            e for e in sel.events if e["tool_name"] == "knowledge.source.auto_registered_removed"
        ]
        assert [e["resources"] for e in removed] == [f"source_id={calls[0]} items=1"]

    @pytest.mark.asyncio
    async def test_an_active_untouched_row_is_parked_then_removed(self, store, tmp_path):
        from kiro_crew.knowledge.watcher import KnowledgeWatcher

        folder = tmp_path / "legacy"
        folder.mkdir()
        sid = _add(store, str(folder), DROP_PROPS, name=DROP_NAME)
        store.merge_source_properties(sid, set_keys=SCANNED, last_synced=SYNCED_AT)
        item_id = _scanned_item(store, sid, "legacyneedle")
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


class TestImportKeepsEverySource:
    """A partial export of an auto folder arrives whole; the bundle never removes a row."""

    @staticmethod
    def _source_with_an_edit(store):
        sid, untouched = _baseline(store)
        edited = _item(store, sid, "editedneedle", namespace="private")
        _edit(store, edited)
        return sid, untouched

    @staticmethod
    def _assert_arrived(target, result, sid, item_id):
        assert result["items_imported"] == 1
        assert target.get_source_by_uri("/tmp/legacy") is not None
        assert target.get_item(item_id) is not None
        assert {r["id"] for r in target.search_items_fts("legacyneedle")} == {item_id}
        assert target.remove_auto_registered_folders() == []
        assert target.get_item(item_id) is not None

    def test_one_untouched_item_exported_alone(self, store, store_factory):
        sid, untouched = self._source_with_an_edit(store)
        bundle = store.export_item(untouched)
        assert [s["id"] for s in bundle["sources"]] == [sid]
        target = store_factory("target.db")

        self._assert_arrived(target, target.import_bundle(bundle), sid, untouched)

    def test_a_namespace_filtered_export(self, store, store_factory):
        sid, untouched = self._source_with_an_edit(store)
        bundle = store.export_all(namespace="default")
        assert [i["id"] for i in bundle["items"]] == [untouched]
        assert sid in {s["id"] for s in bundle["sources"]}
        target = store_factory("target.db")

        self._assert_arrived(target, target.import_bundle(bundle), sid, untouched)


def _entity_ids(store):
    return {r[0] for r in store.db.execute("SELECT id FROM entities").fetchall()}


class TestEntitiesAfterARemoval:
    def test_an_entity_nothing_references_is_kept(self, store):
        standalone = store.add_entity("imported alone", "concept")
        sid, item_id = _baseline(store)
        store.add_mention(item_id, store.add_entity("legacy only", "concept"))

        assert [r["id"] for r in store.remove_auto_registered_folders()] == [sid]

        assert _entity_ids(store) == {standalone}

    def test_only_entities_the_removed_items_alone_referenced_go(self, store):
        sid, item_id = _baseline(store)
        mine = _add(store, "/tmp/mine", {}, status="pending_confirmation")
        kept_item = _item(store, mine, "my note")
        mentioned = store.add_entity("legacy mention", "concept")
        shared = store.add_entity("shared", "concept")
        head = store.add_entity("relation head", "concept")
        tail = store.add_entity("relation tail", "concept")
        store.add_mention(item_id, mentioned)
        store.add_mention(item_id, shared)
        store.add_mention(kept_item, shared)
        store.add_entity_relation(head, tail, "links", source_item_id=item_id)

        assert [r["id"] for r in store.remove_auto_registered_folders()] == [sid]

        assert _entity_ids(store) == {shared}
