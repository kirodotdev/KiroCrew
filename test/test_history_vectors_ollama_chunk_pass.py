"""With the Ollama provider selected, the chunk pass cuts nothing it can never fill.

``memory.embedding_provider = "ollama_http"`` wins over any model path
(``embeddings_shared.default_embedding_backend``), and the vector fill embeds only
on the in-process model (``history_vectors_fill.embeds_on_this_host``). A chunk cut
on such a host keeps its text in ``pending_text`` for a vector that never comes.
The tokenizer gate (``history_vectors_index._usable_model_path``) is the one the
chunk pass and the search's chunker signature both read, so it must name no model
file then, as it does for a refused or absent one.

Counts native tokenizer opens, ``tokenize`` calls and stored rows; no model loads.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from kiro_crew import history_index_worker, history_listing_memo
from kiro_crew import history_vectors_index as chunking
from kiro_crew.config.loader_locations import config_path
from kiro_crew.history import ConversationLog


@pytest.fixture(autouse=True)
def _no_listing_memo(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(history_listing_memo, "TTL_SECS", 0.0)


def _write(base: Path, key: str, *texts: str) -> None:
    lines = [json.dumps({"_type": "metadata", "title": f"session {key}"})]
    lines += [json.dumps({"role": "user", "content": text}) for text in texts]
    path = base / f"{key}.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    stamp = time.time() - 3600
    os.utime(path, (stamp, stamp))


def _provider(provider: str | None) -> None:
    memory = {} if provider is None else {"embedding_provider": provider, "ollama_model": "m"}
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"memory": memory}), encoding="utf-8")


@pytest.fixture
def native(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """The bundled model file on disk (downloaded before the switch), and a counting tokenizer."""
    from kiro_crew import embeddings

    model = tmp_path / "model.gguf"
    model.write_bytes(b"x" * 64)
    monkeypatch.setattr(embeddings, "resolve_custom_model", lambda: None)
    monkeypatch.setattr(embeddings, "default_model_path", lambda: model)
    monkeypatch.setattr(embeddings, "model_file_present", lambda p: p.exists())
    monkeypatch.setattr(embeddings, "_is_sensitive_model_path", lambda p: False)
    counts = {"opened": 0, "tokenize": 0}

    class _Llama:
        def __init__(self, *, model_path: str, vocab_only: bool, verbose: bool) -> None:
            counts["opened"] += 1

        def tokenize(self, data: bytes, *, add_bos: bool, special: bool) -> list[int]:
            counts["tokenize"] += 1
            return list(range(len(data.split())))

    monkeypatch.setattr(embeddings, "_load_llama_class", lambda: _Llama)
    monkeypatch.setattr(chunking, "configured_semantic_search", lambda: True)
    return counts


def _pending_rows(base: Path) -> int:
    db_path = base / ".index" / "session_vectors.db"
    if not db_path.exists():
        return 0
    with closing(sqlite3.connect(db_path)) as db:
        return db.execute("SELECT count(*) FROM pending_text").fetchone()[0]


def _run_pass(base: Path) -> None:
    step = history_index_worker._ChunkPass(ConversationLog(base_dir=base), 30.0)
    try:
        step.run({"remaining": 0})
    finally:
        step.close()


def _sessions(tmp_path: Path) -> Path:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    for index in range(20):
        _write(sessions, f"s{index}", *(f"message {index} {n} " * 40 for n in range(5)))
    return sessions


def test_an_ollama_host_cuts_no_chunk_it_cannot_fill(tmp_path: Path, native: dict) -> None:
    sessions = _sessions(tmp_path)
    _provider("ollama_http")

    _run_pass(sessions)

    assert native == {"opened": 0, "tokenize": 0}, (
        "the chunk pass opened the tokenizer and tokenized transcript text on a host "
        "whose embedder is the Ollama server, which the fill never embeds through"
    )
    assert _pending_rows(sessions) == 0, "chunk text was stored for a vector that never comes"
    assert chunking.tokenizer_signature() == "", "no model file is active on an Ollama host"


def test_the_in_process_provider_still_chunks(tmp_path: Path, native: dict) -> None:
    """The guard: with the bundled model as the provider, the pass chunks as before."""
    sessions = _sessions(tmp_path)
    _provider(None)

    _run_pass(sessions)

    assert native["opened"] == 1
    assert native["tokenize"] > 0
    assert _pending_rows(sessions) == 100


def test_switching_back_from_ollama_keeps_the_chunker_signature(native: dict) -> None:
    """Rows chunked before a switch to Ollama and back still read as current."""
    _provider(None)
    before = chunking.tokenizer_signature()
    _provider("ollama_http")
    during = chunking.tokenizer_signature()
    _provider(None)

    assert before
    assert during == ""
    assert chunking.tokenizer_signature() == before
