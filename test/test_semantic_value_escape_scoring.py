"""A stored word that follows a JSON string escape matches its own fact in recall.

``set_semantic`` stores a value as ``json.dumps`` text, which writes a line break
as backslash-n. The V1 scorer and its term index read the value's words from that
text, so each test goes through ``store.recall``, the entry recall uses, and checks
the resident set, the per-call scan and a patched set against a rebuilt one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import memory_v2
from kiro_crew.memory_index import recall_rows, store_index
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime import semantic, text_scoring

_ESCAPED = {
    "newline": "alpha\nbravo",
    "tab": "alpha\tbravo",
    "crlf": "alpha\r\nbravo",
    "control": "alpha\u001bbravo",
    "dict": {"note": "alpha\nbravo"},
}
_CONTROLS = {
    "plain": "alpha bravo",
    "backslash_path": "C:\\new\\bravo",
    "quoted": 'they said "bravo"',
    "listed": ["alpha", "bravo"],
}


def _store(path: Path, values: dict) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=path, embedding_dim=8)
    store.init()
    store.embed_fn = None
    for name, value in values.items():
        assert store.set_semantic(f"project.case_{name}.fact", value, 1.0, "user_explicit") is None
    return store


def _recalled(store: VectorMemoryStore, query: str) -> set[str]:
    facts = (store.recall(query).get("retrieval") or {}).get("facts") or []
    return {str(fact.get("key") or fact.get("id")) for fact in facts}


def _scan_only(store: VectorMemoryStore) -> None:
    store._semantic_scoring_set = lambda: None  # type: ignore[method-assign]


@pytest.mark.parametrize("rung", ["resident", "scan"])
@pytest.mark.parametrize("name", sorted(_ESCAPED))
def test_a_word_after_an_escape_recalls_its_fact(tmp_path: Path, opened, rung, name) -> None:
    store = opened(_store(tmp_path / "mem.db", {name: _ESCAPED[name]}))
    if rung == "scan":
        _scan_only(store)
    assert any(f"case_{name}" in key for key in _recalled(store, "bravo"))


@pytest.mark.parametrize("rung", ["resident", "scan"])
@pytest.mark.parametrize("name", sorted(_CONTROLS))
def test_unescaped_values_keep_their_matches(tmp_path: Path, opened, rung, name) -> None:
    store = opened(_store(tmp_path / "mem.db", {name: _CONTROLS[name]}))
    if rung == "scan":
        _scan_only(store)
    assert any(f"case_{name}" in key for key in _recalled(store, "bravo"))


def test_a_literal_backslash_n_stays_two_words(tmp_path: Path, opened) -> None:
    store = opened(_store(tmp_path / "mem.db", {"backslash_path": "C:\\new\\bravo"}))
    assert any("case_backslash_path" in key for key in _recalled(store, "new"))
    assert not _recalled(store, "nnew")


def test_a_patched_set_scores_escapes_like_a_rebuilt_one(tmp_path: Path, opened) -> None:
    path = tmp_path / "mem.db"
    store = opened(_store(path, _CONTROLS))
    store.recall("bravo")
    assert store._semantic_scoring is not None
    assert store._semantic_scoring.derived["term_index"] is not None
    for name, value in _ESCAPED.items():
        assert store.set_semantic(f"project.case_{name}.fact", value, 1.0, "user_explicit") is None
    assert (
        store.set_semantic("project.case_plain.fact", "alpha\nbravo", 1.0, "user_explicit") is None
    )
    assert store._semantic_scoring is not None, "the writes patch the resident set"
    reference = opened(VectorMemoryStore(db_path=path, embedding_dim=8))
    reference.init()
    reference.embed_fn = None

    for query in ("bravo", "alpha", "new", "nbravo"):
        assert store._semantic_candidates_v1(query) == reference._semantic_candidates_v1(query)
    patched_index, _ = store._semantic_scoring.derived["term_index"]
    rebuilt_index, _ = reference._semantic_scoring.derived["term_index"]
    rows = {str(row["key"]): i for i, row in enumerate(store._semantic_scoring.rows)}
    rebuilt = {str(row["key"]): i for i, row in enumerate(reference._semantic_scoring.rows)}
    assert rows.keys() == rebuilt.keys()
    terms = {"bravo", "alpha", "nbravo", "tbravo"}
    got, want = patched_index.query(terms), rebuilt_index.query(terms)
    for key, i in rows.items():
        assert got.matched(2 * i + 1) == want.matched(2 * rebuilt[key] + 1), key


def test_an_ascii_escaped_letter_reads_as_its_character() -> None:
    """``write_value`` stores a fact with ``json.dumps(value, ensure_ascii=False)``, so the store
    never writes ``\\u00e9`` for one; the text is fed to the helper directly, as a value dumped
    with the ``json.dumps`` defaults reads. Its word is ``café``, and a query for it matches."""
    stored = json.dumps("café bravo")
    assert "\\u00e9" in stored
    words = text_scoring._row_stem_tokens_uncached(semantic._scoring_value_text(stored))
    assert text_scoring._row_stem_tokens_uncached("café") <= words


def test_an_escaped_backslash_before_u_stays_text(tmp_path: Path, opened) -> None:
    """A value holding a backslash and ``u00e9`` is stored as ``\\\\u00e9``: the pair of
    backslashes decodes to one and ``u00e9`` stays a word, not the letter ``é``."""
    store = opened(_store(tmp_path / "mem.db", {"slash_u": "path\\u00e9x"}))
    assert any("case_slash_u" in key for key in _recalled(store, "u00e9x"))
    assert not _recalled(store, "pathéx")


def test_a_rebuild_seeded_by_the_replaced_set_reads_each_value_through_the_decoder(
    tmp_path: Path, opened
) -> None:
    """A text the replaced set indexed is reused for an equal text in the rebuilt set. A value
    with a line break is indexed as its decoded text; a value holding a backslash and ``n``
    decodes to the characters ``\\n``, which is also how the first value is stored. The
    seed reads values through the same decoder, so the second value keeps its own words."""
    path = tmp_path / "mem.db"
    store = opened(_store(path, {"newline": "alpha\nbravo"}))
    store.recall("bravo")
    assert store._semantic_scoring is not None
    assert store._semantic_scoring.derived["term_index"] is not None
    writer = opened(VectorMemoryStore(db_path=path, embedding_dim=8))
    writer.init()
    writer.embed_fn = None
    assert (
        writer.set_semantic("project.case_slash_n.fact", "alpha\\nbravo", 1.0, "user_explicit")
        is None
    )
    reference = opened(VectorMemoryStore(db_path=path, embedding_dim=8))
    reference.init()
    reference.embed_fn = None

    for query in ("bravo", "nbravo"):
        assert _recalled(store, query) == _recalled(reference, query)
    assert any("case_slash_n" in key for key in _recalled(store, "nbravo"))
    assert not any("case_newline" in key for key in _recalled(store, "nbravo"))


@pytest.mark.parametrize("name", sorted(_ESCAPED))
def test_the_member_algorithm_matches_a_word_after_an_escape(tmp_path: Path, opened, name) -> None:
    """The member algorithm (``_memory_version`` 2) scores the visible text of a value, which
    ``json.dumps`` writes again with the line break escaped. Its recall reads the same words."""
    store = opened(_store(tmp_path / "mem.db", {name: _ESCAPED[name], "plain": "alpha bravo"}))
    store._memory_version = 2
    assert store.algorithm_version == "v2"
    found = _recalled(store, "bravo")
    assert any(f"case_{name}" in key for key in found)
    assert any("case_plain" in key for key in found)
    assert not _recalled(store, "nbravo")


@pytest.mark.parametrize("algorithm", ["v1", "v2"])
@pytest.mark.parametrize("name", ["newline", "tab", "crlf"])
def test_the_fact_gate_names_a_row_whose_word_follows_an_escape(
    tmp_path: Path, opened, algorithm, name
) -> None:
    """``get_semantic_context`` with ``relevance_rule="enforce"`` (the config default) keeps a
    fact only when its label and visible value hold enough of the query's words. The store has
    no embedder, so word evidence is the only evidence the gate has, and the row is named when
    the word after the escape is read."""
    store = opened(_store(tmp_path / "mem.db", {name: _ESCAPED[name]}))
    if algorithm == "v2":
        store._memory_version = 2
    assert store.algorithm_version == algorithm
    assert f"case_{name}." in store.get_semantic_context("bravo", relevance_rule="enforce")


@pytest.mark.parametrize("algorithm", ["v1", "v2"])
def test_the_fact_gate_names_a_plain_row_and_leaves_out_a_row_without_the_word(
    tmp_path: Path, opened, algorithm
) -> None:
    """Controls for the gate test above, with the same store and no embedder: a row with the
    word is named, and a row without it is not."""
    store = opened(_store(tmp_path / "mem.db", {"plain": "alpha bravo", "other": "alpha charlie"}))
    if algorithm == "v2":
        store._memory_version = 2
    context = store.get_semantic_context("bravo", relevance_rule="enforce")
    assert "case_plain." in context
    assert "case_other." not in context


def _member_store(path: Path, values: dict) -> VectorMemoryStore:
    store = _store(path, values)
    store._memory_version = 2
    return store


def _indexed(store: VectorMemoryStore, mode: str = "on") -> store_index.StoreIndex:
    """The store's memory index, built in this thread so a test waits on nothing."""
    pytest.importorskip("usearch")
    store._index_settings = store_index.IndexSettings(mode=mode)
    index = store_index.index_for(store)
    assert index is not None and index._ensure_log()
    index.in_child = False
    index._building = True
    index._build()
    assert index._ready, index._failed
    return index


def _keys(rows: list) -> list[str]:
    return [str(row["key"]) for row in rows]


@pytest.mark.parametrize("name", sorted(_ESCAPED))
def test_the_memory_index_names_the_rows_the_scan_admits(tmp_path: Path, opened, name) -> None:
    """With ``memory.index.mode: on`` the member algorithm reads only the rows the index names.
    The index cuts a row's words from the text admission reads, so both give the same rows."""
    values = {name: _ESCAPED[name], "plain": "alpha bravo", "other": "alpha charlie"}
    store = opened(_member_store(tmp_path / "mem.db", values))
    scanned = _keys(store._semantic_candidates_v2("bravo"))
    assert f"project.case_{name}.fact" in scanned
    _indexed(store)
    named = recall_rows.fact_candidates(store, "bravo", None)
    assert named.answers and named.ids == {f"project.case_{name}.fact", "project.case_plain.fact"}
    assert _keys(store._semantic_candidates_v2("bravo")) == scanned
    assert recall_rows.fact_candidates(store, "nbravo", None).ids == set()


def test_shadow_counts_no_miss_for_a_word_after_an_escape(tmp_path: Path, opened) -> None:
    store = opened(_member_store(tmp_path / "mem.db", _ESCAPED))
    index = _indexed(store, "shadow")
    assert len(store._semantic_candidates_v2("bravo")) == len(_ESCAPED)
    assert index.shadow["semantic"] == [len(_ESCAPED), 0]


def test_an_index_built_from_the_escaped_text_is_rebuilt(
    tmp_path: Path, opened, monkeypatch
) -> None:
    """A build whose words were cut from the escaped text holds ``nbravo`` for the row. It
    records another ``DOC_WORDS``, so it is not read as current: recall scans until the rebuild."""
    store = opened(_member_store(tmp_path / "mem.db", {"newline": "alpha\nbravo"}))

    def escaped(key: str, value_json: str, identity: dict | None) -> str:
        return f"{key.replace('.', ' ').replace('_', ' ')} {memory_v2.visible_json(value_json)}"

    with monkeypatch.context() as earlier:
        earlier.setattr(store_index, "fact_search_text", escaped)
        earlier.setattr(store_index, "DOC_WORDS", "w1")
        index = _indexed(store)
        assert recall_rows.fact_candidates(store, "bravo", None).ids == set()
    scheduled: list[bool] = []
    index._schedule_build = lambda: scheduled.append(True)  # type: ignore[method-assign]
    assert recall_rows.fact_candidates(store, "bravo", None).ids is None
    assert scheduled
    assert _keys(store._semantic_candidates_v2("bravo")) == ["project.case_newline.fact"]
    index._building = True
    index._build()
    assert recall_rows.fact_candidates(store, "bravo", None).ids == {"project.case_newline.fact"}
