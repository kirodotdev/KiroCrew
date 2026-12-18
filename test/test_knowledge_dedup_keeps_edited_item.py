"""A duplicate document whose item the person edited is not deleted by a dedup collapse.

The dashboard's item PATCH (``update_item``) is the only writer that moves an item's
``updated_at`` after insert, so ``created_at <> updated_at`` marks an item the person
edited or archived. A re-read of a file already keeps such a group
(``delete_group_unless_edited``); the dedup collapse must too.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.knowledge import dedup as dedup_module
from kiro_crew.knowledge.dedup import dedup_document, dedup_sweep
from kiro_crew.knowledge.embedder import floats_to_bytes
from kiro_crew.knowledge.store import KnowledgeStore

VEC = [1.0, 0.0, 0.0, 0.0]


@pytest.fixture
def store(tmp_path, opened):
    return opened(KnowledgeStore(str(tmp_path / "k.db")))


def _add_upload(store, name, content_hash="H1"):
    sid = store.add_source(name=name, source_type="local_file", uri=f"upload://{name}")
    iid = store.add_item(
        title=name,
        content="body",
        item_type="document",
        source_id=sid,
        content_hash=content_hash,
        embedding=floats_to_bytes(VEC),
    )
    store.db.execute(
        "UPDATE items SET embedding_sig = 'sig1', created_at = '2026-01-01T00:00:00', "
        "updated_at = '2026-01-01T00:00:00' WHERE id = ?",
        (iid,),
    )
    store.db.execute("UPDATE sources SET updated_at = '2026-01-01T00:00:00' WHERE id = ?", (sid,))
    store.db.commit()
    return sid, iid


def _add_folder_file(store, file_path, content_hash="H1"):
    row = store.db.execute(
        "SELECT id FROM sources WHERE source_type = 'local_folder' AND name = 'Projects'"
    ).fetchone()
    sid = (
        row["id"]
        if row
        else store.add_source(name="Projects", source_type="local_folder", uri="/tmp/Projects")
    )
    iid = store.add_item(
        title=file_path.rsplit("/", 1)[-1],
        content="body",
        item_type="document",
        source_id=sid,
        content_hash=content_hash,
        embedding=floats_to_bytes(VEC),
    )
    store.db.execute(
        "UPDATE items SET embedding_sig = 'sig1', created_at = '2026-02-01T00:00:00', "
        "updated_at = '2026-02-01T00:00:00' WHERE id = ?",
        (iid,),
    )
    store.db.execute(
        "INSERT INTO folder_file_state "
        "(source_id, file_path, content_hash, mtime, item_ids, last_seen, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (sid, file_path, "bytehash", 1000.0, json.dumps([iid]), "2026-02-01T00:00:00", "done"),
    )
    store.db.commit()
    return sid, iid


def _item(store, item_id):
    return store.db.execute(
        "SELECT title, summary, tags, status FROM items WHERE id = ?", (item_id,)
    ).fetchone()


def test_edited_loser_item_survives_a_sweep(store):
    _, upload_item = _add_upload(store, "Doc.docx")
    _add_folder_file(store, "/p/Doc.docx")
    store.update_item(upload_item, title="Doc (my notes)", tags=["mine"])
    dedup_sweep(store, apply=True)
    row = _item(store, upload_item)
    assert row is not None, "the edited item was deleted by the dedup collapse"
    assert row["title"] == "Doc (my notes)"
    assert json.loads(row["tags"]) == ["mine"]


@pytest.mark.parametrize("size", [20, 200 * 1024])
def test_edited_summary_of_any_size_survives_a_sweep(store, size):
    _, upload_item = _add_upload(store, "Doc.docx")
    _add_folder_file(store, "/p/Doc.docx")
    store.update_item(upload_item, summary="s" * size)
    dedup_sweep(store, apply=True)
    row = _item(store, upload_item)
    assert row is not None, "the edited item was deleted by the dedup collapse"
    assert len(row["summary"]) == size


def test_archived_loser_item_is_kept_not_deleted(store):
    _, upload_item = _add_upload(store, "Doc.docx")
    _add_folder_file(store, "/p/Doc.docx")
    store.update_item(upload_item, status="archived")
    dedup_sweep(store, apply=True)
    row = _item(store, upload_item)
    assert row is not None and row["status"] == "archived"


def test_edit_made_while_the_sweep_runs_survives(store, monkeypatch):
    _, upload_item = _add_upload(store, "Doc.docx")
    _add_folder_file(store, "/p/Doc.docx")
    real = dedup_module.find_duplicates

    def find_then_edit(*args, **kwargs):
        actions = real(*args, **kwargs)
        # The person's PATCH lands after the pass chose the loser, before it deletes.
        store.update_item(upload_item, title="Doc (my notes)")
        return actions

    monkeypatch.setattr(dedup_module, "find_duplicates", find_then_edit)
    results = dedup_sweep(store, apply=True)
    row = _item(store, upload_item)
    assert row is not None, "an item edited during the sweep was deleted"
    assert row["title"] == "Doc (my notes)"
    assert results == [], "a kept pair was reported as collapsed"


def test_edited_winner_still_collapses_the_plain_loser(store):
    # The other order: the edit is on the copy that wins, so the plain copy collapses.
    _, upload_item = _add_upload(store, "Doc.docx")
    _, folder_item = _add_folder_file(store, "/p/Doc.docx")
    store.update_item(folder_item, title="Doc (my notes)")
    results = dedup_sweep(store, apply=True)
    assert len(results) == 1
    assert _item(store, upload_item) is None
    assert _item(store, folder_item)["title"] == "Doc (my notes)"


def test_plain_third_copy_still_collapses_beside_an_edited_one(store):
    _, edited_item = _add_upload(store, "Doc.docx")
    _, plain_item = _add_upload(store, "Doc copy.docx")
    _add_folder_file(store, "/p/Doc.docx")
    store.update_item(edited_item, title="Doc (my notes)")
    dedup_sweep(store, apply=True)
    assert _item(store, edited_item) is not None
    assert _item(store, plain_item) is None


def test_an_edited_copy_does_not_shield_a_plain_one_from_collapse(store, monkeypatch):
    # Three uploads, oldest first. The edited one would lose to the middle one; that
    # pair must not make the middle copy a protected survivor of the newest one.
    _, edited_item = _add_upload(store, "Doc.docx")
    middle_sid, middle_item = _add_upload(store, "Doc copy.docx")
    newest_sid, newest_item = _add_upload(store, "Doc copy 2.docx")
    for sid, stamp in ((middle_sid, "2026-01-15T00:00:00"), (newest_sid, "2026-02-01T00:00:00")):
        store.db.execute("UPDATE sources SET updated_at = ? WHERE id = ?", (stamp, sid))
    store.db.commit()
    store.update_item(edited_item, title="Doc (my notes)")
    real = dedup_module.enumerate_docs
    monkeypatch.setattr(
        dedup_module, "enumerate_docs", lambda s: sorted(real(s), key=lambda d: d.recency)
    )
    results = dedup_sweep(store, apply=True)
    assert _item(store, edited_item)["title"] == "Doc (my notes)"
    assert _item(store, middle_item) is None, "the plain duplicate was not collapsed"
    assert _item(store, newest_item) is not None
    assert [r["loser_source_id"] for r in results] == [middle_sid]


def test_targeted_dedup_of_a_new_file_keeps_an_edited_older_copy(store):
    _, upload_item = _add_upload(store, "Doc.docx")
    store.update_item(upload_item, title="Doc (my notes)")
    folder_sid, _ = _add_folder_file(store, "/p/Doc.docx")
    dedup_document(store, folder_sid, file_path="/p/Doc.docx", apply=True)
    row = _item(store, upload_item)
    assert row is not None, "the edited item was deleted by the targeted dedup"
    assert row["title"] == "Doc (my notes)"


def test_a_bundle_import_keeps_whether_an_item_was_edited(store, tmp_path, opened):
    _, plain_item = _add_upload(store, "Plain.docx", content_hash="H1")
    _, edited_item = _add_upload(store, "Edited.docx", content_hash="H2")
    store.update_item(edited_item, title="Edited (my notes)")
    target = opened(KnowledgeStore(str(tmp_path / "imported.db")))
    target.import_bundle(store.export_all())
    stamps = {
        r["id"]: r["created_at"] != r["updated_at"]
        for r in target.db.execute("SELECT id, created_at, updated_at FROM items")
    }
    assert stamps == {plain_item: False, edited_item: True}


def test_unedited_duplicates_collapse_as_before(store):
    _, upload_item = _add_upload(store, "Doc.docx")
    _add_folder_file(store, "/p/Doc.docx")
    results = dedup_sweep(store, apply=True)
    assert len(results) == 1
    assert _item(store, upload_item) is None
