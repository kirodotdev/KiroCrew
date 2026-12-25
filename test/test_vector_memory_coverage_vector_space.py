"""More coverage for ``vector_memory``'s vector-space lifecycle, lesson dedup and ranking.

Companion of ``test_vector_memory_coverage.py``: FAISS-absent degradation, SQLite ranking,
the episodic cap, lesson dedup (``TestLessonDedupPaths``), backfill, embedding-space
reconciliation, the lazy ``embed_fn`` rebind and the store's lifecycle.

Everything runs against a fresh SQLite file under ``tmp_path`` with a deterministic
in-process embedder -- no network, no model download, no FAISS requirement.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Callable

import pytest
from vector_memory_coverage_helpers import (
    _DIM,
    _episodic_texts,
    _fixed_embed,
    _lesson_texts,
    _raw_semantic_embedding,
    _recorder,
    _store,
)

from kiro_crew import vector_memory as vm
from kiro_crew.vector_memory import LessonWriteOutcome, VectorMemoryStore

# ── Additional coverage: vector-space lifecycle, lesson dedup, ranking ──


def _unit(index: int) -> list[float]:
    """A basis vector of width ``_DIM``, orthogonal to every other basis vector."""
    vec = [0.0] * _DIM
    vec[index % _DIM] = 1.0
    return vec


class _TableEmbedder:
    """Exact-text lookup embedder, so a test can pin two texts at a chosen cosine.

    Falls back to a deterministic, process-independent vector for any text not in
    the table (``hash()`` is salted per process and would make tests order- and
    run-dependent).
    """

    def __init__(self, table: dict[str, list[float]] | None = None) -> None:
        self.table = dict(table or {})
        self.calls: list[str] = []

    def __call__(self, text: str) -> list[float] | None:
        self.calls.append(text)
        if text in self.table:
            return list(self.table[text])
        vec = [0.0] * _DIM
        for word in text.lower().split():
            vec[sum(ord(ch) for ch in word) % _DIM] += 1.0
        if not any(vec):
            vec[0] = 1.0
        return vec


def _raw_episodic_embedding(store: VectorMemoryStore, mem_id: str) -> bytes | None:
    row = store.db.execute(
        "SELECT embedding FROM episodic_memories WHERE id = ?", (mem_id,)
    ).fetchone()
    return None if row is None else row["embedding"]


def _lesson_key(rule: str) -> str:
    import hashlib

    return f"lesson.{hashlib.md5(rule.encode(), usedforsecurity=False).hexdigest()[:12]}"


class TestFaissAbsentDegradation:
    """FAISS is an optional accelerator, so every entry point must no-op without it."""

    def test_build_save_and_load_are_noops(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(vm, "_HAS_FAISS", False)
        store = _store(tmp_path)
        assert store.build_faiss_index() == 0
        store.save_faiss_index()
        assert not (tmp_path / "memory.faiss").exists()
        assert store.load_faiss_index() is False

    def test_stats_report_an_empty_index(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_episodic("A fragment stored without any vector at all")
        stats = store.memory_stats()
        assert stats["episodic_active"] == 1
        assert stats["faiss_index_size"] == 0
        assert stats["embedded_count"] == 0
        assert stats["semantic_embedded"] == 0

    def test_stats_count_facts_with_a_vector_apart_from_experiences(self, tmp_path: Path) -> None:
        # The memory page's "X of Y embedded" adds both: search by meaning reads both.
        store = _store(tmp_path)
        try:
            store.embed_fn = _fixed_embed()
            store.set_semantic("pref.editor", "vim", 0.9, "user_explicit")
            store.embed_fn = None
            store.set_semantic("pref.shell", "zsh", 0.9, "user_explicit")
            stats = store.memory_stats()
        finally:
            store.close()
        assert stats["semantic_active"] == 2
        assert stats["semantic_embedded"] == 1
        assert stats["embedded_count"] == 0


class TestSqliteVectorSearchRanking:
    """The stdlib cosine scan is the ranking path on a stock (FAISS-less) install."""

    _EXACT = "Notes on the deployment pipeline rollout"
    _HALF = "Notes on the kitchen renovation schedule"
    _ORTHOGONAL = "Musings on the tidal patterns offshore"

    def _seed(self, store: VectorMemoryStore) -> None:
        vectors = {
            self._EXACT: _unit(0),
            self._HALF: [1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0],
            self._ORTHOGONAL: _unit(1),
        }
        for text, vec in vectors.items():
            assert store.write_episodic(text, embedding=vec)

    def test_results_are_ordered_by_similarity(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        self._seed(store)
        hits = store.search_episodic(query_embedding=_unit(0), limit=5, mmr=False)
        assert [h["text"] for h in hits] == [self._EXACT, self._HALF, self._ORTHOGONAL]
        # Ordering rather than exact floats: strictly decreasing raw cosine.
        assert hits[0]["cosine_sim"] > hits[1]["cosine_sim"] > hits[2]["cosine_sim"]

    def test_limit_truncates_the_ranked_set(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        self._seed(store)
        assert len(store.search_episodic(query_embedding=_unit(0), limit=1, mmr=False)) == 1

    def test_mmr_rerank_preserves_membership(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        self._seed(store)
        hits = store.search_episodic(query_embedding=_unit(0), limit=5, mmr=True)
        assert {h["text"] for h in hits} == {self._EXACT, self._HALF, self._ORTHOGONAL}

    def test_relevance_gate_drops_weak_short_matches(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        self._seed(store)
        kept = [
            h["text"]
            for h in store.search_episodic(
                query_embedding=_unit(0), limit=5, mmr=False, relevance_filter=True
            )
        ]
        assert kept == [self._EXACT]

    def test_relevance_gate_relaxes_for_long_text(self, tmp_path: Path) -> None:
        """The same cosine that fails the short-text gate passes the long-text one."""
        store = _store(tmp_path)
        long_text = "Long form retrospective paragraph about the rollout. " * 8
        assert len(long_text) > vm._EPISODIC_LONG_TEXT_CHARS
        assert store.write_episodic(long_text, embedding=[1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0])
        hits = store.search_episodic(
            query_embedding=_unit(0), limit=5, mmr=False, relevance_filter=True
        )
        assert [h["text"].strip() for h in hits] == [long_text.strip()]

    def test_a_zero_norm_query_does_not_divide(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        self._seed(store)
        hits = store.search_episodic(query_embedding=[0.0] * _DIM, limit=5, mmr=False)
        assert len(hits) == 3
        assert all(h["cosine_sim"] == 0.0 for h in hits)

    def test_a_hit_records_its_access_timestamp(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        self._seed(store)
        hit = store.search_episodic(query_embedding=_unit(0), limit=1, mmr=False)[0]
        row = store.db.execute(
            "SELECT last_accessed_at FROM episodic_memories WHERE id = ?", (hit["id"],)
        ).fetchone()
        assert row["last_accessed_at"] is not None

    def test_a_second_search_is_debounced_not_rewritten(self, tmp_path: Path) -> None:
        """Proven by DB state, with no wall-clock dependency: the row is untouched."""
        store = _store(tmp_path)
        self._seed(store)
        hit = store.search_episodic(query_embedding=_unit(0), limit=1, mmr=False)[0]
        store.db.execute(
            "UPDATE episodic_memories SET last_accessed_at = 'SENTINEL' WHERE id = ?",
            (hit["id"],),
        )
        store.db.commit()
        store.search_episodic(query_embedding=_unit(0), limit=1, mmr=False)
        row = store.db.execute(
            "SELECT last_accessed_at FROM episodic_memories WHERE id = ?", (hit["id"],)
        ).fetchone()
        assert row["last_accessed_at"] == "SENTINEL"


class TestEpisodicCapEnforcement:
    def test_the_cap_tombstones_the_least_important_entry(self, tmp_path: Path) -> None:
        store = _store(tmp_path, episodic_max=2)
        assert store.write_episodic("The least important fragment of the three", importance=0.1)
        assert store.write_episodic("The middling fragment of the three here", importance=0.5)
        assert store.write_episodic("The most important fragment of the three", importance=0.9)
        active = _episodic_texts(store)
        assert "The least important fragment of the three" not in active
        assert len(active) == 2

    def test_preserve_existing_refuses_rather_than_evicting(self, tmp_path: Path) -> None:
        store = _store(tmp_path, episodic_max=1)
        assert store.write_episodic("The only fragment that fits under the cap")
        assert not store.write_episodic(
            "A second fragment the cap must refuse", preserve_existing=True
        )
        assert _episodic_texts(store) == ["The only fragment that fits under the cap"]


class TestLessonDedupPaths:
    def test_a_substring_of_an_existing_lesson_is_dropped(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_lesson("Always pin dependency versions in the manifest")
        assert not store.write_lesson("pin dependency versions")
        assert len(store.get_lessons()) == 1

    def test_a_superstring_replaces_the_existing_lesson(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_lesson("pin dependency versions")
        assert store.write_lesson("Always pin dependency versions in the manifest")
        texts = _lesson_texts(store)
        assert len(texts) == 1
        assert "manifest" in texts[0]

    def test_topic_overlap_replaces_the_older_lesson(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_lesson("Rebase feature branches before pushing them")
        assert store.write_lesson("Rebase branches before pushing, never merge upward")
        texts = _lesson_texts(store)
        assert len(texts) == 1
        assert "never merge upward" in texts[0]

    def test_a_terse_lesson_does_not_supersede_a_detailed_one(self, tmp_path: Path) -> None:
        """The overlap ratio is measured against the LARGER keyword set.

        Against the smaller set a terse rule scores ~1.0 and deletes long guidance. No
        substring and no embedder here, so only the topic-overlap branch can fire.
        """
        detailed = (
            "Shell arguments must always be quoted when you interpolate them into a "
            "bash command, because unquoted globbing silently rewrites every "
            "filesystem path"
        )
        store = _store(tmp_path)
        assert store.write_lesson(detailed)
        assert store.write_lesson("Quote shell arguments")
        texts = _lesson_texts(store)
        assert detailed in texts
        assert "Quote shell arguments" in texts

    def test_a_negative_example_is_stored_as_its_own_field(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_lesson("Quote shell arguments", negative="bare interpolation")
        decoded = json.loads(store.get_lessons()[0]["value_json"])
        assert decoded["negative"] == "bare interpolation"

    def test_a_non_user_source_lowers_the_confidence(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_lesson("Quote every shell argument you interpolate", source="migration")
        assert store.get_lessons()[0]["confidence"] == 0.9

    def test_semantic_dedup_keeps_the_newer_rule_when_it_is_longer(self, tmp_path: Path) -> None:
        """Distinct wording, identical vectors: only the cosine path can dedup these."""
        short_rule = "Zebra crossings need beacons"
        long_rule = "Submarine hatches demand orange lanterns for visibility"
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({short_rule: _unit(0), long_rule: _unit(0)})
        assert store.write_lesson(short_rule)
        assert store.write_lesson(long_rule)
        assert _lesson_texts(store) == [long_rule]

    def test_semantic_dedup_keeps_the_newer_rule_when_it_is_shorter(self, tmp_path: Path) -> None:
        """Same pair, submitted in the other order -- the newer rule still wins.

        A length tie-break would keep the longer rule, but a correction is often the
        shorter one, so the stale lesson would stay in effect.
        """
        long_rule = "Submarine hatches demand orange lanterns for visibility"
        short_rule = "Zebra crossings need beacons"
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({short_rule: _unit(0), long_rule: _unit(0)})
        assert store.write_lesson(long_rule)
        assert store.write_lesson(short_rule)
        assert _lesson_texts(store) == [short_rule]

    def test_semantic_supersede_never_lets_an_inferred_lesson_displace_user_explicit(
        self, tmp_path: Path
    ) -> None:
        """Newest-wins must not invert source authority.

        An inferred near-duplicate often arrives after the user's correction. The
        ``user_explicit`` row must survive and the write reports deduped, not a supersede.
        """
        taught = "Zebra crossings need beacons"
        inferred = "Submarine hatches demand orange lanterns for visibility"
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({taught: _unit(0), inferred: _unit(0)})
        assert store.write_lesson(taught)  # source defaults to user_explicit
        result = store.write_lesson(inferred, source="consolidation")
        assert not result
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "semantic_similarity"
        assert result.superseded == ()
        assert result.winner == taught
        assert result.winner_repo_scope is None
        assert _lesson_texts(store) == [taught]

    def test_small_keyword_subset_cannot_bypass_semantic_source_authority(
        self, tmp_path: Path
    ) -> None:
        """The authority pre-pass and mutating topic branch classify the same pair."""
        taught = (
            "Shell arguments must always be quoted when you interpolate them into a "
            "bash command, because unquoted globbing silently rewrites every "
            "filesystem path"
        )
        inferred = "Quote shell arguments"
        store = _store(tmp_path)
        try:
            store.embed_fn = _TableEmbedder({taught: _unit(0), inferred: _unit(0)})
            taught_words = store._lesson_keywords(taught.lower())
            inferred_words = store._lesson_keywords(inferred.lower())
            overlap = len(taught_words & inferred_words)
            assert overlap / min(len(taught_words), len(inferred_words)) >= 0.5
            assert overlap / max(len(taught_words), len(inferred_words)) < 0.5
            assert taught.lower() not in inferred.lower() and inferred.lower() not in taught.lower()
            assert store.write_lesson(taught, source="user_explicit")
            before = store.get_lessons()
            events = store.get_events()

            result = store.write_lesson(inferred, source="consolidation")

            assert result.outcome is LessonWriteOutcome.DEDUPED
            assert result.reason == "semantic_similarity" and result.superseded == ()
            assert store.get_lessons() == before
            assert store.get_events() == events
            assert _lesson_texts(store) == [taught]
        finally:
            store.close()

    def test_semantic_supersede_lets_a_user_explicit_correction_replace_an_inferred_lesson(
        self, tmp_path: Path
    ) -> None:
        """The guard is one-directional: the user's correction still wins."""
        inferred = "Submarine hatches demand orange lanterns for visibility"
        taught = "Zebra crossings need beacons"
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({taught: _unit(0), inferred: _unit(0)})
        assert store.write_lesson(inferred, source="consolidation")
        assert store.write_lesson(taught)  # source defaults to user_explicit
        assert _lesson_texts(store) == [taught]

    def test_semantic_supersede_keeps_a_higher_confidence_import_lesson(
        self, tmp_path: Path
    ) -> None:
        """Authority is source AND confidence, not the ``user_explicit`` literal.

        ``onboarding_import`` stores user lessons at confidence 1.0 under source ``import``,
        above a consolidation write's 0.9, as in ``_write_semantic``'s same-key refusal.
        """
        imported = "Zebra crossings need beacons"
        inferred = "Submarine hatches demand orange lanterns for visibility"
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({imported: _unit(0), inferred: _unit(0)})
        key = f"lesson.{hashlib.sha256(imported.encode()).hexdigest()[:16]}"
        assert (
            store.set_semantic_if_absent(
                key,
                {"rule": imported, "category": "preference", "negative": None},
                1.0,
                "import",
            )
            == "imported"
        )
        # An import stores no vector; a write compares only against stored ones.
        store.backfill_missing_embeddings(pace=False)
        result = store.write_lesson(inferred, source="consolidation")
        assert not result
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "semantic_similarity"
        assert _lesson_texts(store) == [imported]

    def test_a_declined_write_deletes_no_row_it_scanned_before_the_decliner(
        self, tmp_path: Path
    ) -> None:
        """Semantic supersedes are deferred until the scan settles the write.

        Rows scan newest-first, so an eager delete of the newer inferred row would happen
        before the older user row declines the write. Declining must cost no row.
        """
        taught = "Zebra crossings need beacons"
        inferred = "Submarine hatches demand orange lanterns for visibility"
        submitted = "Quokkas patrol the western observation deck at dawn"
        # sub is >0.85 cosine to BOTH stored rows, but the stored rows sit only
        # 0.6 from each other -- so they coexist (neither write deduped the
        # other) while both match the submission in the semantic branch.
        vec_a = [1.0, 0.0] + [0.0] * (_DIM - 2)
        vec_b = [0.6, 0.8] + [0.0] * (_DIM - 2)
        vec_sub = [0.894, 0.447] + [0.0] * (_DIM - 2)
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({taught: vec_a, inferred: vec_b, submitted: vec_sub})
        assert store.write_lesson(taught)  # user_explicit, older
        assert store.write_lesson(inferred, source="consolidation")  # newer
        assert sorted(_lesson_texts(store)) == sorted([taught, inferred])
        result = store.write_lesson(submitted, source="consolidation")
        assert not result
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "semantic_similarity"
        # The decline cost nothing: the inferred row scanned before the
        # user-set decliner is still stored, and nothing was reported deleted.
        assert result.superseded == ()
        assert sorted(_lesson_texts(store)) == sorted([taught, inferred])

    def test_a_consolidation_write_containing_a_user_rule_is_declined_against_it(
        self, tmp_path: Path
    ) -> None:
        """A consolidation write containing a ``user_explicit`` rule is declined.

        The vectors are orthogonal, so no semantic rule claims the pair: the
        substring branch does. It must neither retire the user's own rule nor
        store the rewording beside it, and the result names the rule it kept.
        """
        taught = "Zebra crossings need beacons"
        submitted = "Zebra crossings need beacons after dusk"
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({taught: _unit(0), submitted: _unit(1)})
        assert store.write_lesson(taught)  # user_explicit
        result = store.write_lesson(submitted, source="consolidation")
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "higher_authority_overlap"
        assert result.winner == taught
        assert result.superseded == ()
        assert _lesson_texts(store) == [taught]

    @pytest.mark.parametrize(
        ("taught", "submitted"),
        [
            ("Use uv", "Reuse uvicorn workers for the API server"),
            ("Use sudo", "Never misuse sudoers edits on shared hosts"),
            ("go", "Pango rendering is pinned to version 1.50 for the Gopher theme"),
            ("lint", "Linting config lives in the tools folder"),
            ("Use tab", "Always use tabs"),
        ],
    )
    def test_a_user_rule_inside_a_word_of_a_consolidation_write_does_not_decline_it(
        self, tmp_path: Path, taught: str, submitted: str
    ) -> None:
        """A user rule that sits only inside a word of the write is not contained in it.

        "use uv" is in "reuse uvicorn" as characters, not as words. The vectors are
        orthogonal and the keyword sets share nothing, so no other rule claims the pair:
        the write is stored beside the user's rule, which stays.
        """
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({taught: _unit(0), submitted: _unit(1)})
        assert store.write_lesson(taught)  # user_explicit
        result = store.write_lesson(submitted, source="consolidation")
        assert result.outcome is LessonWriteOutcome.INSERTED
        assert result.reason is None
        assert result.superseded == ()
        assert sorted(_lesson_texts(store)) == sorted([taught, submitted])

    @pytest.mark.parametrize(
        ("taught", "submitted", "cosine", "reason"),
        [
            # A near-duplicate by cosine: the pre-pass no longer leaves the row to the scan.
            ("Use tab", "Always use tabs", 0.95, "semantic_similarity"),
            # Half the keywords shared ("config" of "config", "lint" / "linting").
            ("Config lint", "Config linting", 0.0, "higher_authority_overlap"),
        ],
    )
    def test_a_user_rule_inside_a_word_is_still_compared_by_keywords_and_cosine(
        self, tmp_path: Path, taught: str, submitted: str, cosine: float, reason: str
    ) -> None:
        """Not contained is not skipped: the rules for a row the write does not hold decide."""
        store = _store(tmp_path)
        near = [cosine, (1 - cosine**2) ** 0.5] + [0.0] * (_DIM - 2)
        store.embed_fn = _TableEmbedder({taught: _unit(0), submitted: near})
        assert store.write_lesson(taught)  # user_explicit
        result = store.write_lesson(submitted, source="consolidation")
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == reason
        assert result.winner == taught
        assert _lesson_texts(store) == [taught]

    @pytest.mark.parametrize(
        ("taught", "submitted"),
        [
            # Quotes and brackets end a word.
            ("Use uv", 'Prefer "use uv" over pip installs'),
            ("Use uv", "Pin versions (use uv)"),
            # Inside a word first, whole words later: every occurrence is tried.
            ("Use uv", "Reuse uvicorn workers and use uv for installs"),
            # Text with no spaces between words: a CJK neighbour ends a word.
            ("使用uv", "请始终使用uv安装依赖"),
        ],
    )
    def test_a_user_rule_standing_as_whole_words_still_declines_the_write(
        self, tmp_path: Path, taught: str, submitted: str
    ) -> None:
        """The whole-word test is ASCII only, so these writes are declined as before."""
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({taught: _unit(0), submitted: _unit(1)})
        assert store.write_lesson(taught)  # user_explicit
        result = store.write_lesson(submitted, source="consolidation")
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "higher_authority_overlap"
        assert result.winner == taught
        assert result.superseded == ()
        assert _lesson_texts(store) == [taught]

    @pytest.mark.parametrize("stored_source", ["user_explicit", "import"])
    def test_a_topic_overlap_write_is_declined_against_an_outranking_row(
        self, tmp_path: Path, stored_source: str
    ) -> None:
        """A consolidation write sharing half its keywords with a higher row is declined.

        ``user_explicit`` outranks by source; the onboarding import's 1.0 outranks
        the write's 0.9 by confidence. The row is neither retired nor joined by
        the rewording.
        """
        taught = "Quokkas patrol the deck"
        submitted = "Quokkas patrol the western observation deck at dawn"
        store = _store(tmp_path)
        if stored_source == "user_explicit":
            assert store.write_lesson(taught)
        else:
            key = f"lesson.{hashlib.sha256(taught.encode()).hexdigest()[:16]}"
            value = {"rule": taught, "category": "preference", "negative": None}
            assert store.set_semantic_if_absent(key, value, 1.0, "import") == "imported"
        result = store.write_lesson(submitted, source="consolidation")
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "higher_authority_overlap"
        assert result.winner == taught
        assert result.superseded == ()
        assert _lesson_texts(store) == [taught]

    @pytest.mark.parametrize(
        "taught, submitted",
        [
            ("Zebra crossings need beacons", "Zebra crossings need beacons after dusk"),
            ("Quokkas patrol the deck", "Quokkas patrol the western observation deck at dawn"),
        ],
        ids=["contains", "keyword-overlap"],
    )
    def test_a_migrated_lesson_matching_a_user_rule_is_stored_beside_it(
        self, tmp_path: Path, taught: str, submitted: str
    ) -> None:
        """The legacy import keeps the user's exception and never retires the user's rule."""
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({taught: _unit(0), submitted: _unit(1)})
        assert store.write_lesson(taught)  # user_explicit
        result = store.write_lesson(submitted, source="migration")
        assert result.outcome is LessonWriteOutcome.INSERTED
        assert result.superseded == ()
        assert sorted(_lesson_texts(store)) == sorted([taught, submitted])

    @pytest.mark.parametrize(
        "taught, submitted",
        [
            ("Zebra crossings need beacons", "Zebra crossings need beacons after dusk"),
            ("Quokkas patrol the deck", "Quokkas patrol the western observation deck at dawn"),
        ],
        ids=["contains", "keyword-overlap"],
    )
    def test_a_standing_write_over_a_user_finding_is_still_stored(
        self, tmp_path: Path, taught: str, submitted: str
    ) -> None:
        """The promotion case: a standing rule over the user's ``on_topic`` finding lands.

        Declining it would keep the guidance off every turn outside the finding's topic.
        """
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({taught: _unit(0), submitted: _unit(1)})
        assert store.write_lesson(taught, applies="on_topic")  # user_explicit
        result = store.write_lesson(submitted, source="consolidation", applies="always")
        assert result.outcome is LessonWriteOutcome.INSERTED
        assert result.superseded == ()
        assert sorted(_lesson_texts(store)) == sorted([taught, submitted])

    def test_a_semantic_match_the_pre_pass_skips_keeps_an_outranking_row(
        self, tmp_path: Path
    ) -> None:
        """The scan's semantic branch keeps a user rule the pre-pass left to the scan.

        The stored row is an ``on_topic`` finding that contains the standing
        submission, so the pre-pass skips it as lexical and the substring branch
        does not decline it; the keyword ratio is under 0.5, so only the cosine
        branch matches.
        """
        taught = "Quokkas patrol the western observation deck at dawn every single morning"
        submitted = "patrol the western observation deck"
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({taught: _unit(0), submitted: _unit(0)})
        assert store.write_lesson(taught, applies="on_topic")  # user_explicit
        result = store.write_lesson(submitted, source="consolidation")
        assert result.outcome is LessonWriteOutcome.INSERTED
        assert result.superseded == ()
        assert sorted(_lesson_texts(store)) == sorted([taught, submitted])

    def test_a_substring_covered_refusal_drops_the_deferred_semantic_deletes(
        self, tmp_path: Path
    ) -> None:
        """The semantic branch's newest-wins deletes must not outrun a refusal.

        A later stored superset can still refuse via ``substring_covered``, so semantic
        supersedes are deferred and a refusal runs none of them.
        """
        superset = "Quokkas patrol the western observation deck at dawn"
        near_dup = "Zebra crossings need beacons"
        submitted = "Quokkas patrol the western observation deck"
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder(
            {superset: _unit(1), near_dup: _unit(0), submitted: _unit(0)}
        )
        assert store.write_lesson(superset, source="consolidation")  # older
        assert store.write_lesson(near_dup, source="consolidation")  # newer
        result = store.write_lesson(submitted, source="consolidation")
        assert not result
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "substring_covered"
        # The refusal cost nothing from the semantic branch: the near-duplicate
        # scanned before the superset is still stored.
        assert result.superseded == ()
        assert sorted(_lesson_texts(store)) == sorted([superset, near_dup])

    def test_a_substring_covered_refusal_deletes_no_topic_overlap_row(self, tmp_path: Path) -> None:
        """A declined write must not cost a row the LEXICAL branches claimed.

        No embedder, so only substring and topic overlap fire: the newer row overlaps and
        the older one contains the submission, then declines via ``substring_covered``.
        The stored rows are asserted because a wrong run still returns ``deduped``.
        """
        superset = "Quokkas patrol the western observation deck at dawn every single morning"
        overlapping = "Quokkas patrol the deck"
        submitted = "Quokkas patrol the western observation deck at dawn"
        store = _store(tmp_path)
        assert store.write_lesson(superset, source="consolidation")  # older
        assert store.write_lesson(overlapping, source="consolidation")  # newer
        before = sorted(_lesson_texts(store))
        result = store.write_lesson(submitted, source="consolidation")
        assert not result
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "substring_covered"
        assert result.superseded == ()
        assert sorted(_lesson_texts(store)) == before

    def test_a_store_refusal_after_the_scan_deletes_nothing(self, tmp_path: Path) -> None:
        """The same guarantee for a value the STORE rejects, not a dedup rule.

        The queue drains only after ``set_semantic`` commits, so a rejection the
        ``write_lesson`` preflight cannot predict leaves the store untouched.
        """
        stored = "Quokkas patrol the deck"
        submitted = "Quokkas patrol the western observation deck at dawn"
        store = _store(tmp_path)
        assert store.write_lesson(stored, source="consolidation")
        before = sorted(_lesson_texts(store))
        store.set_semantic = (  # type: ignore[method-assign]
            lambda *a, **k: (vm.SemanticRejectCode.INJECTION, "blocked")
        )
        result = store.write_lesson(submitted, source="consolidation")
        assert not result
        assert result.outcome is LessonWriteOutcome.REFUSED
        assert result.reason == "injection_blocked"
        assert result.superseded == ()
        assert sorted(_lesson_texts(store)) == before

    def test_a_committed_write_still_executes_its_lexical_supersedes(self, tmp_path: Path) -> None:
        """Deferring must not disable dedup: a write that LANDS still replaces.

        The counterpart to the two refusals above -- same overlapping row, no
        superset to decline the write -- so the queued deletion runs and is
        reported.
        """
        overlapping = "Quokkas patrol the deck"
        submitted = "Quokkas patrol the western observation deck at dawn"
        store = _store(tmp_path)
        assert store.write_lesson(overlapping, source="consolidation")
        result = store.write_lesson(submitted, source="consolidation")
        assert result
        assert result.outcome is LessonWriteOutcome.INSERTED
        assert result.superseded == (overlapping,)
        assert _lesson_texts(store) == [submitted]

    def test_a_concurrent_write_on_a_queued_key_is_not_superseded(self, tmp_path: Path) -> None:
        """The drain deletes the version it SCANNED, never whatever is there now.

        No lock spans scan -> ``set_semantic`` -> drain and ``_lesson_key`` keys on rule
        and scope, so another writer can land on a queued key; a blind delete loses it.
        The writer is injected through ``set_semantic``, inside that window.
        """
        retired = "Quokkas patrol the deck"
        submitted = "Quokkas patrol the western observation deck at dawn"
        store = _store(tmp_path)
        assert store.write_lesson(retired, source="consolidation")
        retired_key = store.get_lessons()[0]["key"]

        real_set_semantic = store.set_semantic

        def _set_semantic_then_a_concurrent_write(*args: object, **kwargs: object) -> object:
            err = real_set_semantic(*args, **kwargs)
            # Lands on the queued key while the drain is still pending.
            real_set_semantic(
                retired_key,
                {"rule": retired, "category": "tool", "negative": "guard the gate"},
                1.0,
                "user_explicit",
            )
            return err

        store.set_semantic = _set_semantic_then_a_concurrent_write  # type: ignore[method-assign]
        result = store.write_lesson(submitted, source="consolidation")
        store.set_semantic = real_set_semantic  # type: ignore[method-assign]

        assert result
        assert result.outcome is LessonWriteOutcome.INSERTED
        # The queued row moved under the write, so it is neither deleted nor claimed.
        assert result.superseded == ()
        stored = sorted(_lesson_texts(store))
        assert submitted in stored
        assert any(text.startswith(retired) for text in stored), stored

    def test_the_rule_vector_is_persisted(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder()
        assert store.write_lesson("Quote every shell argument you interpolate")
        blob = _raw_semantic_embedding(store, store.get_lessons()[0]["key"])
        assert blob is not None and len(blob) == _DIM * 4

    def test_an_unpackable_stored_vector_does_not_stop_the_write(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_lesson("Quote every shell argument you interpolate")
        store.db.execute(
            "UPDATE semantic_memory SET embedding = ? WHERE key = ?",
            (b"\x00\x01\x02\x03\x04", store.get_lessons()[0]["key"]),
        )
        store.db.commit()
        store.embed_fn = _TableEmbedder()
        assert store.write_lesson("Rotate the signing credentials every ninety days")
        assert len(store.get_lessons()) == 2

    def test_a_lesson_write_embeds_no_stored_lesson(self, tmp_path: Path) -> None:
        """Legacy NULL-vector lessons keep no vector from a write: the sweep embeds them."""
        legacy = [
            "Alpha zeppelins hover",
            "Beta walruses migrate",
            "Gamma turbines whistle",
            "Delta glaciers retreat",
            "Epsilon orchids bloom",
            "Zeta harbours silt",
            "Eta volcanoes rumble",
        ]
        new_rule = "Theta lighthouses blink"
        store = _store(tmp_path)
        for rule in legacy:
            assert store.write_lesson(rule)
        assert all(e["embedding"] is None for e in store.get_lessons())

        table = {rule: _unit(i) for i, rule in enumerate(legacy)}
        table[new_rule] = _unit(7)
        embedder = _TableEmbedder(table)
        store.embed_fn = embedder
        assert store.write_lesson(new_rule)

        # One embed, for the submitted rule; no stored lesson was embedded or rewritten.
        assert embedder.calls == [new_rule]
        new_key = _lesson_key(new_rule)
        assert [e for e in store.get_lessons() if e["key"] != new_key and e["embedding"]] == []

    def test_a_vector_from_a_previous_space_is_left_null(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder()
        generation = store.space_generation
        pre_embedded = store.embed_lesson("Quote every shell argument you interpolate")
        assert pre_embedded is not None
        store.begin_space_change()
        assert store.write_lesson(
            "Quote every shell argument you interpolate",
            rule_emb=pre_embedded,
            rule_emb_generation=generation,
        )
        assert _raw_semantic_embedding(store, store.get_lessons()[0]["key"]) is None

    def test_embed_lesson_without_an_embedder_returns_none(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.embed_lesson("Quote every shell argument you interpolate") is None

    def test_lessons_context_is_empty_without_lessons(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.get_lessons_context() == ""

    def test_lessons_context_renders_imported_dict_lesson_as_prose(self, tmp_path: Path) -> None:
        """An imported lesson is injected as its rule, not as a Python dict repr.

        The onboarding import stores a mapping, ``learn_add`` a string, and both land in
        the same prompt block.
        """
        store = _store(tmp_path)
        store.set_semantic_if_absent(
            f"lesson.{hashlib.sha256(b'Prefer dark mode').hexdigest()[:16]}",
            {"rule": "Prefer dark mode", "category": "preference", "negative": None},
            1.0,
            "import",
        )
        ctx = store.get_lessons_context()
        assert "- Prefer dark mode" in ctx
        # The repr's own punctuation is the assertion: no dict may survive into
        # the prompt, and `category`/`negative` are storage fields the model has
        # no use for.
        assert "{'rule'" not in ctx
        assert "category" not in ctx
        assert "negative" not in ctx

    def test_lessons_context_renders_an_imported_not_clause(self, tmp_path: Path) -> None:
        """A dict-form lesson's NOT-clause is joined with the same separator.

        The string form spells a clause as ``<rule> — NOT: <negative>``, so the
        mapping form has to render identically — otherwise the same lesson reads
        two different ways depending on which writer stored it.
        """
        store = _store(tmp_path)
        store.set_semantic_if_absent(
            f"lesson.{hashlib.sha256(b'Pin dependency versions').hexdigest()[:16]}",
            {
                "rule": "Pin dependency versions",
                "category": "preference",
                "negative": "never use open ranges",
            },
            1.0,
            "import",
        )
        ctx = store.get_lessons_context()
        assert "- Pin dependency versions — NOT: never use open ranges" in ctx
        assert "{'rule'" not in ctx

    def test_lessons_context_skips_an_unrenderable_row(self, tmp_path: Path) -> None:
        """A shape with no usable rule is dropped, not stringified as a guess.

        This runs while a session's prompt is being built, where a raise costs
        the whole turn, so an unexpected value has to degrade to "omit it".
        """
        store = _store(tmp_path)
        store.set_semantic_if_absent(
            "lesson.emptyrule000", {"category": "preference"}, 1.0, "import"
        )
        store.set_semantic_if_absent("lesson.listshape000", ["not", "a", "lesson"], 1.0, "import")
        ctx = store.get_lessons_context()
        assert "category" not in ctx
        assert "not a lesson" not in ctx
        assert "['not'" not in ctx


class TestContradictionCandidateBanding:
    def test_no_embedder_yields_no_candidates(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_lesson("Quote every shell argument you interpolate")
        assert store.find_contradiction_candidates("Never quote a shell argument") == []

    def test_only_mid_band_similarities_are_returned(self, tmp_path: Path) -> None:
        near = "Alpha zeppelins hover above harbours"
        mid = "Beta walruses migrate through channels"
        far = "Gamma turbines whistle in the valley"
        probe = "Theta lighthouses blink at dusk"
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder(
            {
                near: _unit(0),
                mid: [1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
                far: _unit(1),
                probe: _unit(0),
            }
        )
        for rule in (near, mid, far):
            assert store.write_lesson(rule)
        candidates = store.find_contradiction_candidates(probe)
        # `near` is above the high threshold, `far` below the low one.
        assert [c["rule"] for c in candidates] == [mid]
        assert 0.4 <= candidates[0]["similarity"] < 0.85

    def test_a_caller_supplied_vector_avoids_a_second_embed(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        embedder = _TableEmbedder()
        store.embed_fn = embedder
        assert store.write_lesson("Quote every shell argument you interpolate")
        embedder.calls.clear()
        store.find_contradiction_candidates("Theta lighthouses blink", rule_emb=_unit(3))
        assert embedder.calls == []


@pytest.mark.skipif(not vm._HAS_NUMPY, reason="the episodic backfill sweep needs numpy")
class TestEpisodicBackfillSweep:
    def test_deferred_rows_are_filled_and_progress_is_reported(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder()
        for i in range(3):
            assert store.write_episodic(
                f"Deferred fragment number {i} awaiting its vector", defer_embedding=True
            )
        seen: list[tuple[int, int]] = []
        assert store.backfill_missing_embeddings(progress=_recorder(seen)) == 3
        assert seen[0] == (0, 3)
        assert seen[-1] == (3, 3)
        assert all(
            _raw_episodic_embedding(store, r["id"]) is not None for r in store.get_episodic_list()
        )

    def test_the_sweep_is_idempotent(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder()
        assert store.write_episodic("A deferred fragment awaiting its vector", defer_embedding=True)
        assert store.backfill_missing_embeddings() == 1
        assert store.backfill_missing_embeddings() == 0

    def test_backfilled_vectors_become_searchable(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder({"Deferred fragment awaiting its vector": _unit(0)})
        assert store.write_episodic("Deferred fragment awaiting its vector", defer_embedding=True)
        assert store.search_episodic(query_embedding=_unit(0), limit=5) == []
        assert store.backfill_missing_embeddings() == 1
        assert len(store.search_episodic(query_embedding=_unit(0), limit=5)) == 1


class TestPendingEmbeddingsProbe:
    """``has_pending_embeddings()`` must answer for each sub-sweep, without a model.

    The boot sweep skips the ~700MB embedding-model load when this returns False,
    so a predicate that misses a row class would strand those rows unembedded
    forever. One test per sub-sweep predicate.
    """

    def test_an_empty_store_has_nothing_pending(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.has_pending_embeddings() is False

    def test_a_deferred_episodic_row_is_pending(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_episodic("A deferred fragment awaiting its vector", defer_embedding=True)
        assert store.has_pending_embeddings() is True

    def test_an_embedded_episodic_row_is_not_pending(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_episodic("A fragment that already carries a vector", embedding=_unit(0))
        assert store.has_pending_embeddings() is False

    def test_a_soft_deleted_row_is_not_pending(self, tmp_path: Path) -> None:
        """``is_deleted = 0`` is in every sub-sweep predicate — mirror it here.

        A tombstoned row is never embedded by the sweep, so counting it as work
        would load the model on every boot for rows nothing will ever fill.
        """
        store = _store(tmp_path)
        assert store.write_episodic("A fragment that is about to be deleted", defer_embedding=True)
        mem_id = store.get_episodic_list()[0]["id"]
        assert store.delete_episodic(mem_id)
        assert store.has_pending_embeddings() is False

    def test_a_lesson_with_no_vector_is_pending(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_lesson("Always name the branch explicitly when pushing", "tool")
        # write_lesson embeds at write time only when embed_fn is bound; it is
        # not here, so the row lands NULL — exactly the state after a model swap.
        assert store.has_pending_embeddings() is True

    def test_a_non_lesson_semantic_row_with_no_vector_is_pending(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.set_semantic("user.editor", "vim", 0.9, "user_explicit") is None
        assert store.has_pending_embeddings() is True

    def test_the_probe_agrees_with_the_sweep_after_it_runs(self, tmp_path: Path) -> None:
        """The probe's contract: False means the sweep would embed nothing."""
        store = _store(tmp_path)
        assert store.write_episodic("A deferred fragment awaiting its vector", defer_embedding=True)
        assert store.write_lesson("Never force-push a shared branch", "tool")
        assert store.set_semantic("user.shell", "zsh", 0.9, "user_explicit") is None
        store.embed_fn = _fixed_embed()
        assert store.has_pending_embeddings() is True
        store.backfill_missing_embeddings()
        assert store.has_pending_embeddings() is False
        assert store.backfill_missing_embeddings() == 0


class TestEmbeddingSpaceReconciliation:
    def test_the_first_call_stamps_without_clearing(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_episodic("A fragment that already carries a vector", embedding=_unit(0))
        assert store.recorded_embedding_space() is None
        assert store.reconcile_embedding_space("sig-a") == 0
        assert store.recorded_embedding_space() == "sig-a"
        mem_id = store.get_episodic_list()[0]["id"]
        assert _raw_episodic_embedding(store, mem_id) is not None

    def test_a_matching_signature_is_a_noop(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.reconcile_embedding_space("sig-a")
        assert store.write_episodic("A fragment that already carries a vector", embedding=_unit(0))
        assert store.reconcile_embedding_space("sig-a") == 0
        mem_id = store.get_episodic_list()[0]["id"]
        assert _raw_episodic_embedding(store, mem_id) is not None

    def test_a_changed_signature_clears_episodic_and_lesson_vectors(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.embed_fn = _TableEmbedder()
        store.reconcile_embedding_space("sig-a")
        assert store.write_episodic("A fragment that already carries a vector", embedding=_unit(0))
        assert store.write_lesson("Quote every shell argument you interpolate")
        assert store.reconcile_embedding_space("sig-b") == 2
        mem_id = store.get_episodic_list()[0]["id"]
        assert _raw_episodic_embedding(store, mem_id) is None
        assert _raw_semantic_embedding(store, store.get_lessons()[0]["key"]) is None
        assert store.recorded_embedding_space() == "sig-b"

    def test_an_unknown_space_can_be_cleared_explicitly(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.write_episodic("A fragment that already carries a vector", embedding=_unit(0))
        assert store.reconcile_embedding_space("sig-a", clear_when_unknown=True) == 1
        mem_id = store.get_episodic_list()[0]["id"]
        assert _raw_episodic_embedding(store, mem_id) is None

    def test_a_surviving_stale_index_leaves_the_signature_unstamped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Stamping while a stale index survives would make the corruption permanent."""
        store = _store(tmp_path)
        store.reconcile_embedding_space("sig-a")
        assert store.write_episodic("A fragment that already carries a vector", embedding=_unit(0))

        def _refuse(self: Path, missing_ok: bool = False) -> None:
            raise OSError("read-only directory")

        monkeypatch.setattr(Path, "unlink", _refuse)
        assert store.reconcile_embedding_space("sig-b") == 1
        assert store.recorded_embedding_space() == "sig-a"

    def test_a_store_with_no_vectors_still_records_the_change(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.reconcile_embedding_space("sig-a")
        assert store.reconcile_embedding_space("sig-b") == 0
        assert store.recorded_embedding_space() == "sig-b"


class TestEmbeddingWidthAndGeneration:
    def test_non_positive_and_unchanged_widths_are_rejected(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.set_embedding_dim(0) is False
        assert store.set_embedding_dim(-1) is False
        assert store.set_embedding_dim(_DIM) is False

    def test_a_width_change_drops_the_in_memory_index(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        assert store.set_embedding_dim(_DIM * 2) is True
        assert store.memory_stats()["faiss_index_size"] == 0

    def test_the_generation_advances_on_a_space_change(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        before = store.space_generation
        store.begin_space_change()
        assert store.space_generation == before + 1

    def test_a_vector_produced_across_a_swap_is_discarded(self, tmp_path: Path) -> None:
        store = _store(tmp_path)

        def _swap_mid_embed(_text: str) -> list[float] | None:
            store.begin_space_change()
            return _unit(0)

        store.embed_fn = _swap_mid_embed
        assert store.write_episodic("A fragment embedded across a live model swap")
        mem_id = store.get_episodic_list()[0]["id"]
        assert _raw_episodic_embedding(store, mem_id) is None


class TestEmbedFnLazyRebind:
    """``embed_fn_factory`` recovers from a model that was absent at gateway boot.

    Driven through ``import_memory``, which calls ``_try_embed`` unconditionally.
    """

    def _import_one(self, store: VectorMemoryStore, text: str) -> None:
        store.import_memory({"episodic": [{"text": text}]})

    def test_a_working_candidate_is_bound(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        embedder = _TableEmbedder()
        store.embed_fn_factory = lambda: embedder
        self._import_one(store, "A fragment imported after a lazy rebind")
        assert store.embed_fn is embedder
        mem_id = store.get_episodic_list()[0]["id"]
        assert _raw_episodic_embedding(store, mem_id) is not None

    def test_a_factory_returning_none_leaves_it_unbound(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.embed_fn_factory = lambda: None
        self._import_one(store, "A fragment imported while the factory yields nothing")
        assert store.embed_fn is None

    def test_a_candidate_whose_probe_returns_none_is_not_bound(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.embed_fn_factory = lambda: (lambda _text: None)
        self._import_one(store, "A fragment imported while the probe returns nothing")
        assert store.embed_fn is None

    def test_a_candidate_whose_probe_returns_empty_is_not_bound(self, tmp_path: Path) -> None:
        """A zero-width probe response is a misconfiguration, not a success."""
        store = _store(tmp_path)
        store.embed_fn_factory = lambda: (lambda _text: [])
        self._import_one(store, "A fragment imported while the probe returns empty")
        assert store.embed_fn is None

    def test_a_candidate_whose_probe_raises_is_not_bound(self, tmp_path: Path) -> None:
        def _explode(_text: str) -> list[float] | None:
            raise RuntimeError("inference crashed")

        store = _store(tmp_path)
        store.embed_fn_factory = lambda: _explode
        self._import_one(store, "A fragment imported while the probe explodes")
        assert store.embed_fn is None

    def test_the_cooldown_suppresses_a_second_factory_call(self, tmp_path: Path) -> None:
        """At most one factory call per cooldown window, so a missing model is cheap."""
        calls: list[int] = []

        def _factory() -> Callable[[str], list[float] | None] | None:
            calls.append(1)
            return None

        store = _store(tmp_path)
        store.embed_fn_factory = _factory
        store.import_memory(
            {
                "episodic": [
                    {"text": "The first imported fragment triggering an attempt"},
                    {"text": "The second imported fragment inside the cooldown"},
                ]
            }
        )
        assert len(calls) == 1


class TestStoreLifecycle:
    def test_using_a_closed_store_raises(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.close()
        with pytest.raises(RuntimeError, match="not initialized"):
            store.db.execute("SELECT 1")

    def test_close_is_idempotent(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.close()
        store.close()

    def test_reopening_sees_the_prior_writes(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.set_semantic("pref.editor", "neovim", 0.95, "user_explicit")
        store.close()
        reopened = _store(tmp_path)
        entry = reopened.get_semantic("pref.editor")
        assert entry is not None and json.loads(entry["value_json"]) == "neovim"
        reopened.close()
