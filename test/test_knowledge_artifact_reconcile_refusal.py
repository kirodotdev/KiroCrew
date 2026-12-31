"""A harness refusal from the extraction pool ends the artifact reconcile's ingests.

The refusal says nothing about the artifact in hand, and no artifact can be
extracted until the harness is fixed. Trying each one would log a traceback per
artifact and, for a signed-out Kiro CLI, start a refused worker per artifact, at
every start.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import MagicMock

import pytest
from llm_pool_helpers import FakeWorker, _make_pool_with_fake_workers

from kiro_crew.artifacts import ArtifactStore
from kiro_crew.knowledge import artifact_ingest, llm_pool
from kiro_crew.knowledge.artifact_ingest import ArtifactKnowledgeSync, ensure_artifact_source
from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.knowledge.ingestion import IngestionPipeline
from kiro_crew.knowledge.readers import FileReader
from kiro_crew.knowledge.store import KnowledgeStore

KINDS = {"markdown", "text"}
ARTIFACTS = 5


def _one_chunk(text, **_kw):
    return [
        {"content": text, "chunk_index": 0, "section_title": None, "line_start": 0, "line_end": 0}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refusal",
    [
        llm_pool.KnowledgeKiroCliSignedOut,
        lambda: llm_pool.KnowledgeSpecUnconfirmed("knowledge_spec_unconfirmed: test"),
    ],
    ids=["kiro_cli_signed_out", "spec_unconfirmed"],
)
async def test_the_first_refusal_defers_the_rest_with_one_warning(
    tmp_path, opened, monkeypatch, caplog, refusal
):
    starts = []

    class _RefusedWorker(FakeWorker):
        def __init__(self, **_kw):
            super().__init__()

        async def start(self):
            starts.append(1)
            raise refusal()

    monkeypatch.setattr(llm_pool, "is_claude_code", lambda _p: True)
    monkeypatch.setattr(llm_pool, "CCWorker", _RefusedWorker)
    monkeypatch.setattr(llm_pool, "_get_sandbox_mode", lambda *a, **k: "off")
    pool = _make_pool_with_fake_workers(pool_size=1)
    pool._workers[0]._alive = False  # dead, so an acquire starts a replacement

    kstore = opened(KnowledgeStore(str(tmp_path / "knowledge.db")))
    chunker = MagicMock()
    for name in ("chunk", "chunk_markdown", "chunk_code", "chunk_slides"):
        getattr(chunker, name).side_effect = _one_chunk
    pipeline = IngestionPipeline(
        store=kstore,
        extractor=EntityExtractor(pool=pool),
        chunker=chunker,
        reader=FileReader(),
        embedder=None,
    )
    art_store = ArtifactStore(root=tmp_path / "artifacts")
    for i in range(ARTIFACTS):
        art_store.create(name=f"Doc {i}", content=f"body number {i}", kind="markdown")
    sid, _ = ensure_artifact_source(kstore)
    sync = ArtifactKnowledgeSync(
        art_store=art_store, pipeline=pipeline, kinds=KINDS, loop=asyncio.get_running_loop()
    )

    with caplog.at_level(logging.INFO, logger=artifact_ingest.logger.name):
        await sync.reconcile_now(sid)

    ours = [r for r in caplog.records if r.name == artifact_ingest.logger.name]
    assert len(starts) == 1, "each further artifact started a refused worker"
    assert [r.levelno for r in ours if r.levelno >= logging.WARNING] == [
        logging.WARNING
    ], "one warning for the pass, not an error per artifact"
    assert not any(r.exc_info for r in ours)
    messages = [r.getMessage() for r in ours]
    assert any(f"0 ingested, 0 removed, {ARTIFACTS - 1} deferred" in m for m in messages)
    assert not any(
        "per-run budget" in m for m in messages
    ), "the budget did not defer these artifacts"
