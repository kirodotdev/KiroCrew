"""The reader's descriptor-level refusal is audited like the name-level one."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.knowledge import ingestion as ingestion_mod
from kiro_crew.knowledge import readers as readers_mod
from kiro_crew.knowledge.chunker import HeadingAwareChunker
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore


@pytest.fixture()
def pipeline(tmp_path):
    store = KnowledgeStore(str(tmp_path / "knowledge.db"))
    extractor = MagicMock()
    extractor._pool = None
    extractor.extract_batch = AsyncMock(return_value=[])
    yield IngestionPipeline(
        store=store,
        extractor=extractor,
        chunker=HeadingAwareChunker(),
        reader=FileReader(),
        embedder=None,
    )
    store.close()


@pytest.mark.asyncio
async def test_descriptor_refusal_writes_one_denied_event_and_reraises(
    pipeline, tmp_path, monkeypatch
):
    doc = tmp_path / "notes.md"
    doc.write_text("# notes\nbody\n", encoding="utf-8")
    # The name passes every check; only the kernel's path for the open
    # descriptor names a sensitive file, as after a swap between check and open.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    sensitive = str(tmp_path / ".netrc")
    assert readers_mod.is_sensitive_path(sensitive)
    monkeypatch.setattr(readers_mod, "fd_real_path", lambda fd: sensitive)
    sel_spy = MagicMock()
    monkeypatch.setattr(ingestion_mod, "sel", lambda: sel_spy)

    with pytest.raises(PermissionError, match="Refusing to read sensitive path"):
        await pipeline.ingest_file(str(doc), source_id="src-1")

    sel_spy.log_tool_invocation.assert_called_once()
    kwargs = sel_spy.log_tool_invocation.call_args.kwargs
    assert kwargs["tool_name"] == "knowledge.ingest_denied"
    assert kwargs["outcome"] == "denied"
    assert kwargs["resources"] == "source_id=src-1 file=notes.md reason=descriptor_path"
