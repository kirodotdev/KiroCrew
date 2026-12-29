"""A confined folder read must still name the file the watcher approved."""

from unittest.mock import Mock

import pytest

from kiro_crew.knowledge import readers
from kiro_crew.knowledge.folder_watcher import FolderWatcher
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.store import KnowledgeStore


@pytest.mark.asyncio
async def test_confined_reader_refuses_a_different_descriptor_path(tmp_path, monkeypatch):
    root = tmp_path / "notes"
    root.mkdir()
    note = root / "note.md"
    note.write_text("ordinary note", encoding="utf-8")
    other = tmp_path / "other.md"
    other.touch()
    monkeypatch.setattr(readers, "open_shared", lambda path: other.open("rb"))
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    try:
        source = store.add_source(name="notes", source_type="local_folder", uri=str(root))
        pipeline = IngestionPipeline(store, Mock(), Mock(), readers.FileReader())
        result = await FolderWatcher(store, pipeline)._ingest_file(
            str(note), source, "default", {"confine_to_root": True}, [], root=str(root)
        )
        assert result == (None, "failed")
        error = store.db.execute(
            "SELECT error_message FROM folder_file_state WHERE source_id=? AND file_path=?",
            (source, str(note)),
        ).fetchone()[0]
        assert error == f"Refusing to read sensitive path: {note.resolve()}"
        assert not store.db.execute("SELECT 1 FROM items WHERE source_id=?", (source,)).fetchone()
    finally:
        store.close()
