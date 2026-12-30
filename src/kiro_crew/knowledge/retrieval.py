"""HybridRetriever -- FTS5 keyword + graph + optional vector, fused with RRF."""

from __future__ import annotations

import importlib.util
import json
import logging
import math
import struct
import sys
import threading
from collections import defaultdict
from collections.abc import Iterator
from typing import Any, NamedTuple

from .._sqlite_compat import fts5_cjk_match_groups, is_cjk_char, sqlite3
from .audience import EVERYTHING, Scope, cite_readable_holders, hidden_item_sql, readable_walk
from .embedder import embedder_signature
from .store import KnowledgeStore

# Optional dep: numpy is declared in setup.cfg but the pure-Python path below
# stays the reference implementation. Probed, not imported: ``mcp_core`` imports
# this module, and an eager ``import numpy`` would start OpenBLAS's
# one-thread-per-core pool in every mcp-core / mcp-cron / mcp-dashboard server.
# The numpy scorers import it on first use.
_HAS_NUMPY = importlib.util.find_spec("numpy") is not None

logger = logging.getLogger(__name__)


def _has_json1(db: sqlite3.Connection) -> bool:
    """Whether this SQLite connection can read a JSON array with ``json_each``.

    JSON1 (which ``json_each`` belongs to) is compiled into SQLite by default
    from 3.38, and the bundled ``pysqlite3-binary`` carries it — but the tree
    also falls back to the host's stdlib ``sqlite3`` on platforms without a
    ``pysqlite3`` wheel, and a minimal build can omit JSON1. So the capability
    is probed against the live connection rather than assumed, and the graph
    leg uses a chunked IN-list when it is absent.
    """
    try:
        db.execute("SELECT value FROM json_each('[]')").fetchall()
        return True
    except sqlite3.OperationalError:
        return False


# IN-list chunk size for the graph leg's mentions count when JSON1 is absent.
# Kept under the oldest supported SQLite's ``SQLITE_MAX_VARIABLE_NUMBER`` of 999
# (pre-3.32) so one statement per chunk never trips the bound-variable limit.
_MENTIONS_IN_CHUNK = 900

# IN-list chunk size for reading a search's fused candidates, under the same
# bound: a scoped Library search asks for up to 20,000 rows.
_CANDIDATE_IN_CHUNK = 900

# Entity-name candidates drawn from one spaceless CJK run. Each candidate costs a
# `find_entity` query, so the run is capped: an entity name longer than this is
# still reachable by the whole-word candidate the whitespace split already emits.
_CJK_SUBRUN_MAX_LEN = 6
_CJK_SUBRUN_MAX_CANDIDATES = 24

# Sentence marks cut from the end of a graph candidate that names no entity as
# typed. Only these: "C++" and "C#" carry their signs as part of the name.
_TRAILING_MARKS = "?!.,;:"


def _cjk_subruns(word: str) -> list[str]:
    """Contiguous CJK substrings of ``word``, longest first, bounded.

    A spaceless CJK run carries several words with no boundary to split on, so an
    entity named for a word inside the run cannot be found by the whitespace
    split. Returns nothing for input with no CJK, leaving non-CJK queries with
    exactly the candidate list they had before.
    """
    if len(word) < 2 or not any(is_cjk_char(ch) for ch in word):
        return []
    out: list[str] = []
    for size in range(min(len(word), _CJK_SUBRUN_MAX_LEN), 1, -1):
        for i in range(len(word) - size + 1):
            piece = word[i:i + size]
            if piece != word and all(is_cjk_char(ch) for ch in piece):
                out.append(piece)
                if len(out) >= _CJK_SUBRUN_MAX_CANDIDATES:
                    return out
    return out


# Recall for natural-language queries.
# Common English stopwords + connective phrasing are dropped before FTS5
# matching so a query like "VoC related to Budget Planning" does not require the
# literal tokens "related"/"to" to appear in a matching document.
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "about", "be", "been", "by", "do",
    "does", "did", "for", "from", "how", "in", "into", "is", "it", "its", "of",
    "on", "or", "related", "that", "the", "their", "them", "then", "there",
    "these", "this", "those", "to", "was", "were", "what", "when", "where",
    "which", "who", "why", "will", "with", "i", "we", "you",
})

# Weight applied to the vector leg in RRF fusion so semantically-strong matches
# dominate when the keyword leg returns weak/literal junk.
VECTOR_RRF_WEIGHT = 2.0
DEFAULT_KEYWORD_RRF_WEIGHT = 1.0
DEFAULT_GRAPH_RRF_WEIGHT = 1.0
DEFAULT_SEARCH_WEIGHTS: tuple[float, float, float] = (
    DEFAULT_KEYWORD_RRF_WEIGHT,
    DEFAULT_GRAPH_RRF_WEIGHT,
    VECTOR_RRF_WEIGHT,
)
DEFAULT_SEARCH_WEIGHT_SUM = sum(DEFAULT_SEARCH_WEIGHTS)
DEFAULT_RRF_K = 60
SEARCH_WEIGHT_MIN = 0.0
SEARCH_WEIGHT_MAX = 10.0


def normalize_search_weights(weights):
    from kiro_crew.knowledge.search_preview import normalize_search_weights as f

    return f(weights)


def read_search_weights(source):
    from kiro_crew.knowledge.search_preview import read_search_weights as f

    return f(source)


# Opt OUT of the vector leg's embedding-space predicate, for a caller holding a
# bare ``callable(str) -> list[float]`` with no declarable vector-space identity
# (ad-hoc probes and the tests of the dimension guard itself). It has to be NAMED
# and PASSED rather than reachable by omission: the predicate fails OPEN, so an
# absent signature scores every space against every query and nothing goes red.
# Spelled with characters a signature cannot contain -- they are lowercase hex
# digests -- so it can never collide with a real one.
ANY_EMBEDDING_SPACE = "<any-embedding-space>"


def _stored_item_ids(raw: str | bytes | None) -> Any:
    """A state row's ``item_ids`` JSON column, decoded as stored.

    An empty column, or one whose value ``json`` reports as malformed, yields
    ``[]`` so a single bad row costs its own citation locator rather than the
    whole enrichment pass. The decoded value is handed back unchecked -- callers
    only iterate it.
    """
    if not raw:
        return []
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []


def _state_rows_naming(
    db: sqlite3.Connection,
    table: str,
    columns: tuple[str, ...],
    key: str,
    source_ids: list[str],
    item_ids: list[str],
) -> Iterator[tuple[sqlite3.Row, Any]]:
    """``(row, item_id)`` for each id a ``table`` state row of ``source_ids`` lists.

    ``table`` is one of the per-document state tables, keyed ``(source_id,
    key)``; each row carries ``columns`` and lists its items in ``item_ids``.
    Rows come in ``key`` order within each source on both paths, so a caller
    filling a map keeps the same last-row-wins for an id two rows list.

    With JSON1 the rows are matched against ``item_ids`` (passed as ONE JSON
    parameter) in SQL, so only the pairs naming one of those ids leave SQLite
    and a large source costs no full read per search. An ``item_ids`` that is
    not valid JSON lists nothing on both paths. Without JSON1 every row is read
    and decoded, and every listed id is yielded -- a superset the caller only
    reads for its own ids.
    """
    if not source_ids:
        return
    picked = ", ".join(f"s.{c}" for c in columns)
    if _has_json1(db):
        wanted = json.dumps(item_ids)
        for sid in source_ids:
            for row in db.execute(
                f"SELECT {picked}, j.value AS item_id FROM {table} AS s, "  # noqa: S608
                "json_each(CASE WHEN json_valid(s.item_ids) THEN s.item_ids ELSE '[]' END) AS j "
                "WHERE s.source_id = ? AND j.value IN (SELECT value FROM json_each(?)) "
                f"ORDER BY s.{key}",
                (sid, wanted),
            ).fetchall():
                yield row, row["item_id"]
        return
    for sid in source_ids:
        for row in db.execute(
            f"SELECT {picked}, s.item_ids FROM {table} AS s "  # noqa: S608
            f"WHERE s.source_id = ? ORDER BY s.{key}",
            (sid,),
        ).fetchall():
            for item_id in _stored_item_ids(row["item_ids"]):
                yield row, item_id


def vector_leg(embedder) -> tuple[Any, str | None]:
    """The vector leg's ``(query embedder, stored-signature)`` pair, resolved together.

    A query vector may only be scored against item vectors from the SAME
    embedding space, and the signature is the only thing that establishes it —
    so the two values are resolved in one place and handed to
    :class:`HybridRetriever` together, rather than each call site wiring an
    embedder and separately remembering to wire its identity. ``None`` in (no
    embedder, or the model is not available yet) gives ``(None, None)``: the leg
    is off and search answers from FTS5 + graph.
    """
    if embedder is None:
        return None, None
    # The leg is about to run, after the keyword and graph legs. Let a model
    # that is not in memory (first search after start) start loading now, so
    # the load overlaps those legs instead of following them. A hint only: the
    # leg's own embed still waits, fails or falls back the same way.
    prefetch = getattr(embedder, "prefetch", None)
    if callable(prefetch):
        try:
            prefetch()
        except Exception:  # noqa: BLE001 -- the embed below reports any real failure
            logger.debug("vector leg: model prefetch failed", exc_info=True)
    return embedder.embed, embedder_signature(embedder)


class HybridRetriever:
    """FTS5 keyword + graph traversal + optional vector search, fused with RRF."""

    def __init__(
        self,
        store: KnowledgeStore,
        embedder=None,
        *,
        embed_sig: str | None = None,
        weights: tuple[float, float, float] | None = None,
    ):
        """store: KnowledgeStore instance. embedder: optional callable(str) -> list[float].

        ``embed_sig`` is the :func:`~kiro_crew.knowledge.embedder.embed_signature`
        value the query vectors belong to; only items stamped with it are scored
        (see :meth:`_vector_search`). Resolve the pair through :func:`vector_leg`,
        which cannot hand back one without the other.

        Wiring an embedder REQUIRES a signature, because the predicate it feeds
        fails OPEN: an omitted one scores every stored vector, including
        old-space vectors of the same width, and no assertion anywhere goes red
        for it. So the mistake is a ``ValueError`` at construction — a cost paid
        once per call site, by a caller that already holds the embedder the
        signature is read from — and the deliberate unfiltered case is spelled
        :data:`ANY_EMBEDDING_SPACE`. Without an embedder the leg is off and the
        signature is moot, so ``None`` stands there.
        """
        if embedder is not None and not embed_sig:
            raise ValueError(
                "HybridRetriever(embedder=...) requires embed_sig: an unpinned vector leg "
                "scores stored vectors from any embedding space, including a foreign one of "
                "the same width. Resolve the pair with retrieval.vector_leg(embedder), or "
                "pass embed_sig=ANY_EMBEDDING_SPACE to score every space deliberately."
            )
        self.store = store
        self.embedder = embedder
        self.embed_sig = embed_sig
        self.weights = DEFAULT_SEARCH_WEIGHTS if weights is None else normalize_search_weights(weights)

    def search(
        self,
        query: str,
        limit: int = 10,
        source_id: str | None = None,
        namespace: str | None = None,
        status: str | None = "active",
        scope: Scope = EVERYTHING,
        *,
        weights: tuple[float, float, float] | None = None,
    ) -> list[dict]:
        """Hybrid search with RRF fusion. Returns [{id, title, summary, content, score, source, match_type}].

        ``scope`` is what the reader may not read
        (:class:`kiro_crew.knowledge.audience.Scope`). Unlike the two
        seed scopes below it IS a boundary: every leg, the graph leg included,
        leaves out an item that every holder of it hides, and the rows are
        checked once more before they are returned.

        ``source_id`` scopes the SEED legs only (FTS5 keyword + vector
        similarity): it stops other sources from dominating the seeds when
        vocabularies collide across a heterogeneous corpus. The graph leg is
        deliberately left unfiltered so cross-source entity connections can
        still contribute traversal context to the fused ranking.

        ``namespace`` scopes the SAME seed legs to items in one namespace
        (``items.namespace``), the organisational label the store and the
        dashboard browse filter already use. It is a relevance/organisation
        filter, NOT a security boundary: like ``source_id`` it narrows the
        seeds, and the graph leg stays unfiltered for the same reason. The two
        filters compose (both applied when both are given).

        ``status`` keeps EVERY leg, the graph leg included, to items whose
        ``items.status`` is that value. It decides whether an item is in search
        at all rather than how it ranks, so it is not a seed-only scope like
        the two above. The default ``"active"`` is what takes an item the
        Library archives out of agent search; ``None`` searches every status,
        which the Library's own "All statuses" filter asks for.

        Returns at most ``limit`` ranked rows, plus at most ONE extra trailing
        row -- the keyword leg's protected top hit (see below).
        """
        # A lone surrogate (a JSON "\ud83d" escape, a query cut mid-emoji)
        # cannot be bound to SQLite and raised from every leg; swap it for
        # U+FFFD so the rest of the query still searches.
        query = query.encode("utf-8", "replace").decode("utf-8")
        w = self.weights if weights is None else normalize_search_weights(weights)
        hidden = scope
        kw = (
            self._keyword_search(
                query,
                limit=limit * 2,
                source_id=source_id,
                namespace=namespace,
                status=status,
                scope=hidden,
            )
            if w[0] > 0.0
            else []
        )
        gr = (
            self._graph_search(query, limit=limit * 2, status=status, scope=hidden)
            if w[1] > 0.0
            else []
        )
        vec = (
            self._vector_search(
                query,
                limit=limit * 2,
                source_id=source_id,
                namespace=namespace,
                status=status,
                scope=hidden,
            )
            if w[2] > 0.0
            else None
        )
        return self._fuse_and_build(kw, gr, vec, limit=limit, weights=w, scope=hidden)

    def _fuse_and_build(
        self,
        kw: list[tuple[str, int]],
        gr: list[tuple[str, int]],
        vec: list[tuple[str, int]] | None,
        *,
        limit: int,
        weights: tuple[float, float, float],
        scope: Scope = EVERYTHING,
        ranks_out: dict[str, int] | None = None,
    ) -> list[dict]:
        kw_w = weights[0]
        hidden = scope
        fused = self._rrf_fuse(kw, gr, vec, k=DEFAULT_RRF_K, weights=weights)

        # Resolve every fused candidate up front: both the recency tie-break below
        # and the result rows read the same item, so one read serves both. It takes
        # only the columns they use, one statement per chunk of ids, rather than a
        # `get_item` per candidate, which also base64-encodes the stored vector.
        all_ids = [item_id for item_id, _ in fused]
        items_cache: dict[str, dict] = {}
        for start in range(0, len(all_ids), _CANDIDATE_IN_CHUNK):
            chunk = all_ids[start : start + _CANDIDATE_IN_CHUNK]
            placeholders = ",".join("?" * len(chunk))
            for row in self.store.db.execute(
                "SELECT id, title, summary, content, source_id, updated_at "
                f"FROM items WHERE id IN ({placeholders})",  # noqa: S608
                chunk,
            ).fetchall():
                items_cache[row["id"]] = dict(row)

        # Tie-break by recency (newer docs win)
        def _sort_key(item_score: tuple[str, float]) -> tuple[float, str]:
            item_id, score = item_score
            updated = items_cache.get(item_id, {}).get("updated_at", "")
            return (score, updated)

        fused.sort(key=_sort_key, reverse=True)
        if ranks_out is not None:
            ranks_out.update(
                {
                    item_id: idx
                    for idx, (item_id, _) in enumerate(
                        ((i, s) for i, s in fused if i in items_cache), start=1
                    )
                }
            )

        # Track which lists each item appeared in
        kw_ids = {i for i, _ in kw}
        gr_ids = {i for i, _ in gr}
        vec_ids = {i for i, _ in (vec or [])}

        def _row(item_id: str, score: float) -> dict | None:
            """A result row for one fused candidate, or None when the item does not resolve."""
            item = items_cache.get(item_id)
            if not item:
                return None
            types = []
            if item_id in kw_ids:
                types.append("keyword")
            if item_id in gr_ids:
                types.append("graph")
            if item_id in vec_ids:
                types.append("vector")
            return {
                "id": item_id,
                "title": item["title"],
                "summary": item.get("summary"),
                "content": item["content"],
                "score": score,
                "source": item.get("source_id"),
                "match_type": "+".join(types),
            }

        picks = fused[:limit]

        # The keyword leg's own best match is protected from fusion truncation.
        # The vector leg carries VECTOR_RRF_WEIGHT, so it can crowd a
        # keyword-only document past `limit` even when that document is the
        # single right answer -- the case where the query carries an exact error
        # string, a ticket id or a rare technical term, and the caller otherwise
        # sees related-but-wrong rows with no sign the right one was found and
        # dropped. No weight setting avoids this, so the winner is appended as
        # one extra trailing row instead: nothing already ranked is removed,
        # reordered or demoted, so the rescue cannot regress a query the ranking
        # already answers. Only rank 1 is protected -- promoting lower keyword
        # ranks into the window would have to displace ranked rows, which is the
        # regression this shape exists to avoid. The row keeps its real fused
        # score, which downstream confidence floors depend on, and it is appended
        # before the enrichment passes below so it stays as citable as any ranked
        # row.
        if kw and kw_w > 0.0:
            top_kw_id = kw[0][0]
            if all(item_id != top_kw_id for item_id, _ in picks):
                picks += [(i, s) for i, s in fused if i == top_kw_id]

        results = []
        for item_id, score in picks:
            row = _row(item_id, score)
            if row is not None:
                results.append(row)
        if hidden and results:
            # The legs already left hidden items out; this is the last check,
            # read after the rows, so a write between a leg and here cannot leak.
            hidden_sql, hidden_params = hidden_item_sql("i", hidden)
            ids = [r["id"] for r in results]
            denied: set[str] = set()
            for start in range(0, len(ids), _CANDIDATE_IN_CHUNK):
                chunk = ids[start : start + _CANDIDATE_IN_CHUNK]
                denied.update(
                    row["id"]
                    for row in self.store.db.execute(
                        f"SELECT i.id FROM items i WHERE i.id IN ({','.join('?' * len(chunk))}) "  # noqa: S608
                        f"AND {hidden_sql}",
                        [*chunk, *hidden_params],
                    ).fetchall()
                )
            results = [r for r in results if r["id"] not in denied]
            cite_readable_holders(self.store.db, results, hidden, key="source")

        self._attach_source_locations(results, hidden)
        self._attach_citation_sources(results)
        return results

    def _attach_source_locations(self, results: list[dict], scope: Scope = EVERYTHING) -> None:
        """Enrich results in place with citation metadata (section + line range).

        Batch-fetches ``source_locations`` for every result item_id in one query
        (avoids N+1) and adds ``section_title``, ``chunk_range`` and ``anchor``.
        Item == chunk is the norm, so the first location row per item_id is used,
        leaving out a row of a *hidden* source (one the reader may not read).
        Results without a stored location are left unchanged (degrade to
        name-only display downstream).
        """
        if not results:
            return
        item_ids = [r["id"] for r in results]
        placeholders = ",".join("?" for _ in item_ids)
        try:
            rows = self.store.db.execute(
                "SELECT item_id, source_id, chunk_range, section_title, anchor "
                f"FROM source_locations WHERE item_id IN ({placeholders})",  # noqa: S608
                item_ids,
            ).fetchall()
        except sqlite3.OperationalError:
            return
        hidden_set = scope.source_ids(self.store.db)
        loc_by_item: dict[str, sqlite3.Row] = {}
        for row in rows:
            if row["source_id"] in hidden_set:
                continue
            loc_by_item.setdefault(row["item_id"], row)
        for result in results:
            loc = loc_by_item.get(result["id"])
            if loc:
                result["section_title"] = loc["section_title"]
                result["chunk_range"] = loc["chunk_range"]
                result["anchor"] = loc["anchor"]

    def _attach_citation_sources(self, results: list[dict]) -> None:
        """Enrich results in place with source identity + a per-document locator.

        Adds ``source_type``, ``source_name`` and ``source_uri`` (resolved once
        per distinct source id). Then attaches the most specific locator the
        source type affords, reusing the ingest-time reverse maps:

        - folder/vault sources -> ``file_path`` (the specific file within the
          folder, from ``folder_file_state``), since the source uri is only the
          folder root.
        - the aggregate artifact source -> ``artifact_slug`` + ``artifact_name``
          (from ``artifact_item_state``), so a citation can name the artifact
          and deep-link to ``/artifacts/<slug>``.
        - the aggregate agent source -> ``source_uri`` is REPLACED with the
          document's own stored locator (from ``agent_item_state``), since the
          aggregate row's ``agent://`` is a control uri, not a citation. Rows
          written before the locator was stored carry NULL and keep the
          aggregate uri.
        - every other source type -> nothing extra; ``source_uri`` is already the
          document locator (uploads, quip, etc.).

        Results whose source is missing or unmapped degrade cleanly -- the extra
        keys are simply absent.
        """
        if not results:
            return
        source_ids = {r["source"] for r in results if r.get("source")}
        if not source_ids:
            return
        sid_list = list(source_ids)
        placeholders = ",".join("?" for _ in sid_list)
        meta: dict[str, sqlite3.Row] = {}
        try:
            for row in self.store.db.execute(
                "SELECT id, name, source_type, uri "
                f"FROM sources WHERE id IN ({placeholders})",  # noqa: S608
                sid_list,
            ).fetchall():
                meta[row["id"]] = row
        except sqlite3.OperationalError:
            return

        folder_sids = [sid for sid in sid_list if sid in meta
                       and meta[sid]["source_type"] in ("local_folder", "obsidian_vault")]
        artifact_sids = [sid for sid in sid_list if sid in meta
                         and meta[sid]["source_type"] == "artifact"]
        agent_sids = [sid for sid in sid_list if sid in meta
                      and meta[sid]["source_type"] == "agent"]

        result_ids = sorted({r["id"] for r in results})

        item_to_file: dict[str, str] = {}
        for row, item_id in _state_rows_naming(
            self.store.db, "folder_file_state", ("file_path",), "file_path",
            folder_sids, result_ids,
        ):
            item_to_file[item_id] = row["file_path"]

        item_to_artifact: dict[str, tuple] = {}
        for row, item_id in _state_rows_naming(
            self.store.db, "artifact_item_state", ("slug", "name"), "slug",
            artifact_sids, result_ids,
        ):
            item_to_artifact[item_id] = (row["slug"], row["name"])

        item_to_agent_uri: dict[str, str] = {}
        for row, item_id in _state_rows_naming(
            self.store.db, "agent_item_state", ("source_uri",), "slug",
            agent_sids, result_ids,
        ):
            if row["source_uri"]:  # a legacy NULL row: the aggregate uri stands
                item_to_agent_uri[item_id] = row["source_uri"]

        for result in results:
            sid = result.get("source")
            row = meta.get(sid) if isinstance(sid, str) else None
            if row is not None:
                result["source_type"] = row["source_type"]
                result["source_name"] = row["name"]
                result["source_uri"] = row["uri"]
            file_path = item_to_file.get(result["id"])
            if file_path:
                result["file_path"] = file_path
            artifact = item_to_artifact.get(result["id"])
            if artifact:
                result["artifact_slug"], result["artifact_name"] = artifact
            agent_uri = item_to_agent_uri.get(result["id"])
            if agent_uri:
                result["source_uri"] = agent_uri

    def preview_search(self, query, *args, **kwargs):
        from kiro_crew.knowledge.search_preview import run_preview_search
        return run_preview_search(self, query, *args, **kwargs)

    def _keyword_search(
        self,
        query: str,
        limit: int = 20,
        source_id: str | None = None,
        namespace: str | None = None,
        status: str | None = "active",
        scope: Scope = EVERYTHING,
    ) -> list[tuple[str, int]]:
        """FTS5 search. Returns [(item_id, rank)] where rank is position (1=best).

        ``source_id`` narrows matches to items of one source via a
        parameterized WHERE clause (never string interpolation). ``namespace``
        narrows to items carrying that ``items.namespace`` label the same way,
        and ``status`` to items of that ``items.status`` (``None``: any); all
        compose when given together.
        """
        # A legacy database still holds the pre-CJK-segmentation term
        # representation. Migrating it is a reader's job, not the constructor's,
        # so the cost lands on this worker thread rather than on gateway boot.
        self.store.ensure_fts_index_current()
        safe_query = self._sanitize_fts5_query(query)
        if not safe_query:
            return []
        sql = (
            "SELECT i.id FROM items_fts fts "
            "JOIN items i ON i.rowid = fts.rowid "
            "WHERE items_fts MATCH ?"
        )
        params: list[object] = [safe_query]
        if source_id is not None:
            # An item belongs to a source by ownership (items.source_id) OR by
            # location (source_locations: the surviving copy of a cross-source
            # dedup collapse still lives in the other source's files).
            sql += (
                " AND (i.source_id = ? OR i.id IN"
                " (SELECT sl.item_id FROM source_locations sl WHERE sl.source_id = ?))"
            )
            params.extend([source_id, source_id])
        if namespace is not None:
            # namespace lives directly on items (organisational label), so this
            # is a plain column match -- no source_locations join.
            sql += " AND i.namespace = ?"
            params.append(namespace)
        if status is not None:
            sql += " AND i.status = ?"
            params.append(status)
        if scope:
            hidden_sql, hidden_params = hidden_item_sql("i", scope)
            sql += f" AND NOT {hidden_sql}"
            params.extend(hidden_params)
        sql += " ORDER BY fts.rank LIMIT ?"
        params.append(limit)
        try:
            rows = self.store.db.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        return [(row["id"], rank + 1) for rank, row in enumerate(rows)]

    @staticmethod
    def _sanitize_fts5_query(query: str) -> str:
        """Escape user input for safe FTS5 MATCH usage.

        Each token is individually double-quoted (with internal quotes doubled)
        so it is treated as a literal FTS5 string -- the user's input never
        contributes FTS5 operators (parameterized quoting). Stopwords are dropped
        and the remaining tokens OR-joined
        so natural-language queries need not have every
        literal token appear in a matching document.

        A CJK run is one whitespace token but several words, so it expands to its
        adjacent-character phrases instead of being matched whole; queries with
        no CJK produce exactly the expression they did before.
        """
        raw_tokens = [t for t in query.split() if t]
        if not raw_tokens:
            return ""
        tokens = [t for t in raw_tokens if t.lower() not in _STOPWORDS]
        # If the query is *all* stopwords, fall back to the raw tokens rather
        # than returning an empty match (which would drop the keyword leg).
        if not tokens:
            tokens = raw_tokens
        # Quoting and CJK segmentation come from the shared primitive so the tree
        # has exactly one FTS5 dialect; the stopword drop and OR join above stay
        # this surface's own recall policy.
        return " OR ".join(fts5_cjk_match_groups(" ".join(tokens)))

    def _graph_search(
        self,
        query: str,
        limit: int = 20,
        status: str | None = "active",
        scope: Scope = EVERYTHING,
    ) -> list[tuple[str, int]]:
        """Find entities matching query terms, traverse graph, rank items by mention count.

        Only items of ``status`` are counted (``None``: any); the entity
        traversal itself does not read items.
        """
        words = query.split()
        # Try individual words and consecutive pairs
        candidates = list(words)
        for i in range(len(words) - 1):
            candidates.append(f"{words[i]} {words[i + 1]}")
        # A spaceless CJK run is one whitespace word but several entity-name
        # candidates, so an entity named for a word *inside* the run is
        # unreachable by the whitespace split alone. Add the run's own substrings,
        # longest first so the most specific entity name is tried before a
        # shorter prefix of it. Bounded per run: entity lookup is a query each.
        for word in words:
            candidates.extend(_cjk_subruns(word))

        entity_ids = set()
        for term in candidates:
            ent = self.store.find_entity(term, scope=scope)
            if not ent:
                # Only after a miss, so "Yahoo!" does not also bring "Yahoo".
                bare = term.rstrip(_TRAILING_MARKS)
                if bare and bare != term:
                    ent = self.store.find_entity(bare, scope=scope)
            if ent:
                entity_ids.add(ent["id"])

        if scope:
            # Seeds and the walk come from readable entities and relations only:
            # a hidden relation must not pull Global documents into the results.
            # Every scoped search walks this way, so a source made for one bot
            # while the search runs is never walked unfiltered.
            # Indexed, a hop at a time, like get_neighbors: no full-table read.
            all_entity_ids = readable_walk(self.store.db, scope, entity_ids, 2)
            if not all_entity_ids:
                return []
        elif not entity_ids:
            return []
        else:
            # Expand via graph neighbors (depth=2)
            all_entity_ids = set(entity_ids)
            for eid in entity_ids:
                for neighbor in self.store.get_neighbors(eid, depth=2):
                    all_entity_ids.add(neighbor["id"])

        # Count item mentions.
        #
        # ``item_id`` breaks count ties: without it equal counts come back in
        # whatever order the query plan produces, so an index change would
        # reorder results that do not otherwise differ.
        #
        # A hub entity's two-hop neighbourhood can be larger than SQLite's
        # bound-variable limit (``SQLITE_MAX_VARIABLE_NUMBER`` -- 32766 on 3.32+,
        # 999 before). One placeholder per id would raise ``too many SQL
        # variables`` out of the *whole* search, not just the graph leg. So the
        # ids travel as ONE JSON parameter read back through ``json_each`` (the
        # same few bound variables however many ids there are), with a chunked
        # IN-list fallback where JSON1 is unavailable. Any ``OperationalError``
        # the leg still raises degrades to no graph results -- the keyword and
        # vector legs ``_keyword_search`` / ``_attach_*`` already catch the same
        # way -- so the search answers rather than failing outright.
        try:
            item_counts = self._count_item_mentions(
                all_entity_ids, limit, status, scope
            )
        except sqlite3.OperationalError:
            logger.warning(
                "graph leg mentions count failed; serving keyword+vector only",
                exc_info=True,
            )
            return []

        sorted_items = sorted(item_counts.items(), key=lambda x: x[1], reverse=True)
        return [(item_id, rank + 1) for rank, (item_id, _) in enumerate(sorted_items)]

    def _count_item_mentions(
        self,
        all_entity_ids: set[str],
        limit: int,
        status: str | None = "active",
        scope: Scope = EVERYTHING,
    ) -> dict[str, int]:
        """Top-``limit`` items by mention count over ``all_entity_ids``.

        Ranked ``ORDER BY cnt DESC, item_id`` and capped at ``limit`` -- the
        same order and cap the single-statement query produced. ``json_each``
        keeps it one statement; the chunked path merges per-item counts across
        chunks in Python before applying the identical order and cap, so a
        neighbourhood over the variable limit returns the same rows.

        A ``status`` keeps only the items of that status, before the cap. It is
        checked once per counted item, in ``HAVING``, rather than by joining
        ``items``: with that join SQLite drives the count from
        ``idx_items_status`` and so reads every item of the status, not only
        the counted ones.
        """
        entity_ids = sorted(all_entity_ids)
        # The same per-item HAVING check carries the reader's hidden sources, so
        # an item only hidden sources hold is not counted, before the cap.
        conds: list[str] = []
        status_params: tuple[str, ...] = ()
        if status is not None:
            conds.append("i.status = ?")
            status_params = (status,)
        if scope:
            hidden_sql, hidden_params = hidden_item_sql("i", scope)
            conds.append(f"NOT {hidden_sql}")
            status_params = (*status_params, *hidden_params)
        having = (
            ""
            if not conds
            else " HAVING EXISTS (SELECT 1 FROM items i"
            " WHERE i.id = mentions.item_id AND " + " AND ".join(conds) + ")"
        )
        if _has_json1(self.store.db):
            rows = self.store.db.execute(
                "SELECT item_id, COUNT(*) as cnt FROM mentions "  # noqa: S608
                "WHERE entity_id IN (SELECT value FROM json_each(?)) "
                f"GROUP BY item_id{having} ORDER BY cnt DESC, item_id LIMIT ?",
                (json.dumps(entity_ids), *status_params, limit),
            ).fetchall()
            return {row["item_id"]: row["cnt"] for row in rows}

        # No JSON1: sum counts across IN-list chunks small enough to stay under
        # the bound-variable limit, then rank and cap in Python.
        merged: dict[str, int] = defaultdict(int)
        chunk = _MENTIONS_IN_CHUNK
        for start in range(0, len(entity_ids), chunk):
            batch = entity_ids[start:start + chunk]
            placeholders = ",".join("?" * len(batch))
            rows = self.store.db.execute(
                f"SELECT item_id, COUNT(*) as cnt FROM mentions "  # noqa: S608
                f"WHERE entity_id IN ({placeholders}) GROUP BY item_id{having}",
                (*batch, *status_params),
            ).fetchall()
            for row in rows:
                merged[row["item_id"]] += row["cnt"]
        top = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        return dict(top)

    def _vector_candidates_sql(
        self, source_id: str | None, namespace: str | None, status: str | None
    ) -> tuple[str, list[object]]:
        """The vector leg's candidate rows: stored vectors of this space, in the seed scopes."""
        sql = "SELECT id, embedding FROM items WHERE embedding IS NOT NULL"
        params: list[object] = []
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        if self.embed_sig != ANY_EMBEDDING_SPACE:
            sql += " AND embedding_sig = ?"
            params.append(self.embed_sig)
        if source_id is not None:
            # Ownership OR location — same membership rule as _keyword_search.
            sql += (
                " AND (source_id = ? OR id IN"
                " (SELECT sl.item_id FROM source_locations sl WHERE sl.source_id = ?))"
            )
            params.extend([source_id, source_id])
        if namespace is not None:
            # namespace lives directly on items — plain column match.
            sql += " AND namespace = ?"
            params.append(namespace)
        return sql, params

    def has_vector_candidates(
        self,
        source_id: str | None = None,
        namespace: str | None = None,
        status: str | None = "active",
    ) -> bool:
        """Whether the vector leg has any stored vector to score, so a query embed can matter."""
        sql, params = self._vector_candidates_sql(source_id, namespace, status)
        return self.store.db.execute(sql + " LIMIT 1", params).fetchone() is not None

    def _vector_search(
        self,
        query: str,
        limit: int = 20,
        source_id: str | None = None,
        namespace: str | None = None,
        status: str | None = "active",
        scope: Scope = EVERYTHING,
    ) -> list[tuple[str, int]] | None:
        """Brute-force cosine similarity against stored embeddings. Returns None if no embedder.

        ``scope`` is applied to the scored ids, not the candidate query,
        so every reader shares the one cached matrix of the library.

        Candidate selection pins ``embedding_sig`` to the query's own embedding
        space (``embed_sig``, which the constructor requires alongside an
        embedder). This is the READ-SIDE REFUSAL that makes an embedding-model
        change safe: a vector from another space that happens to have the SAME
        WIDTH is invisible to the dimension guard below, so without the predicate
        it is cosine-scored against this query and returned with a confident
        score. A NULL signature — an item never stamped — is likewise unproven
        and drops out until the sig-gated rebuild re-stamps it. The KB degrades
        to FTS5 + graph rather than serving stale vectors.

        :data:`ANY_EMBEDDING_SPACE` is the one value that drops the predicate,
        and only a caller with no declarable identity may pass it.

        ``source_id`` narrows candidates to items of one source via a
        parameterized WHERE clause (never string interpolation). ``namespace``
        narrows to items carrying that ``items.namespace`` label the same way,
        and ``status`` to items of that ``items.status`` (``None``: any); all
        compose when given together.

        Scoring runs as one matrix-vector product when numpy is importable and
        as a per-row Python loop otherwise (:meth:`_score_rows_numpy` /
        :meth:`_score_rows_python`). Both share the same admission rules — a blob
        that decodes to nothing is skipped silently, a blob of another
        dimensionality is counted and skipped, a zero-norm vector scores 0.0 and
        so never ranks — and produce the same ranking; the Python loop is the
        reference the numpy path is held to.
        """
        if self.embedder is None:
            return None
        # No stored vector can match: the leg is empty, so the query is not embedded.
        if not self.has_vector_candidates(source_id, namespace, status):
            return []

        query_vec = self.embedder(query)
        if not query_vec:
            return None
        sql, params = self._vector_candidates_sql(source_id, namespace, status)

        cached = None
        if _HAS_NUMPY:
            try:
                cached = _cached_matrix(self.store, sql, params, len(query_vec))
            except ImportError:
                # Same broken-numpy case as below; the reference scorer answers.
                cached = None
        if cached is not None:
            ids, mat, norms = cached
            scored = _score_cached(ids, mat, norms, query_vec)
            scored.sort(key=lambda x: x[1], reverse=True)
            scored = self._visible_top(scored, limit, scope)
            return [(item_id, rank + 1) for rank, (item_id, _) in enumerate(scored[:limit])]

        rows = self.store.db.execute(sql, params).fetchall()

        scored_numpy = None
        if _HAS_NUMPY:
            # ``_HAS_NUMPY`` only proves numpy is on disk. A numpy that is
            # present but cannot load (a wheel built for another interpreter, a
            # missing BLAS library) raises here before any row is scored, and
            # the pure-Python reference path answers instead.
            try:
                scored_numpy = self._score_rows_numpy(rows, query_vec)
            except ImportError:
                logger.warning(
                    "Knowledge vector search: numpy failed to import; using the Python scorer"
                )
        if scored_numpy is not None:
            scored, mismatched = scored_numpy
        else:
            scored, mismatched = self._score_rows_python(rows, query_vec)

        if mismatched:
            # One log line per search (not per item) — gives operators a signal
            # that a model swap / re-index left the index degraded, without
            # instrumenting the pure static helper.
            logger.warning(
                "Knowledge vector search: skipped %d/%d items with mismatched "
                "embedding dimension (query=%d) — search may be degraded; re-index needed",
                mismatched,
                len(rows),
                len(query_vec),
            )

        scored.sort(key=lambda x: x[1], reverse=True)
        scored = self._visible_top(scored, limit, scope)
        return [(item_id, rank + 1) for rank, (item_id, _) in enumerate(scored[:limit])]

    def _visible_top(
        self, ranked: list[tuple[str, float]], limit: int, hidden: Scope
    ) -> list[tuple[str, float]]:
        """The first *limit* rows of *ranked* that the reader may see, in order.

        Only the best candidates are checked, a window at a time, so a search
        pays for the rows it returns rather than for every hidden item. A
        window binds at most ``_CANDIDATE_IN_CHUNK`` ids, under SQLite's
        variable limit however large *limit* is.
        """
        if not hidden:
            return ranked
        hidden_sql, hidden_params = hidden_item_sql("i", hidden)
        kept: list[tuple[str, float]] = []
        window = min(max(limit * 4, 64), _CANDIDATE_IN_CHUNK)
        for start in range(0, len(ranked), window):
            chunk = ranked[start : start + window]
            ids = [item_id for item_id, _ in chunk]
            denied = {
                row[0]
                for row in self.store.db.execute(
                    f"SELECT i.id FROM items i WHERE i.id IN ({','.join('?' * len(ids))}) "  # noqa: S608
                    f"AND {hidden_sql}",
                    [*ids, *hidden_params],
                ).fetchall()
            }
            kept.extend(pair for pair in chunk if pair[0] not in denied)
            if len(kept) >= limit:
                break
        return kept

    @staticmethod
    def _score_rows_python(
        rows: list, query_vec: list[float]
    ) -> tuple[list[tuple[str, float]], int]:
        """Cosine-score ``rows`` against ``query_vec`` one row at a time (stdlib only).

        The reference scorer: the query norm is derived once per search (it is
        the same for every row, so the loop never recomputes it — the same
        hoisting ``vector_memory._stored_similarity_scorer`` does for lessons)
        and each row costs one blob decode, one dot product and one norm. Returns ``(scored, mismatched)`` where ``scored`` holds
        ``(item_id, similarity)`` for every row with a positive similarity, in
        row order, and ``mismatched`` counts rows skipped for having another
        dimensionality than the query.
        """
        scored: list[tuple[str, float]] = []
        mismatched = 0
        q_len = len(query_vec)
        q_norm = _l2_norm(query_vec)
        for row in rows:
            item_vec = _bytes_to_floats(row["embedding"])
            if not item_vec:
                continue
            if len(item_vec) != q_len:
                # Incomparable dims (embedding model/dimension changed between
                # ingestion and query). Skip the item entirely so all-zero
                # "ghost" results can't fill the top-K when vector search is the
                # only signal.
                mismatched += 1
                continue
            if q_norm == 0.0:
                continue
            item_norm = _l2_norm(item_vec)
            if item_norm == 0.0:
                continue
            sim = sum(x * y for x, y in zip(query_vec, item_vec)) / (q_norm * item_norm)
            if sim > 0.0:
                scored.append((row["id"], sim))
        return scored, mismatched

    @staticmethod
    def _score_rows_numpy(
        rows: list, query_vec: list[float]
    ) -> tuple[list[tuple[str, float]], int]:
        """Cosine-score ``rows`` against ``query_vec`` as matrix-vector products.

        Same admission rules and return shape as :meth:`_score_rows_python`. A
        struct-packed blob of the query's byte width — the whole corpus, in
        practice — is viewed in place as float32 with ``np.frombuffer`` (no
        per-row ``struct.unpack`` → ``list`` round trip); anything else — a
        legacy JSON blob, an odd length — goes through :func:`_bytes_to_floats`
        exactly as the Python path does, so both paths admit and reject the same
        rows, and every similarity is written back at its row's own position so
        row order (the tie-break of the final sort) is the Python path's.
        Arithmetic is float64 like the Python path (``einsum`` accumulates in
        float64 straight from the float32 view; the reference sums float32
        values in Python floats), which keeps the two rankings aligned rather
        than merely close.

        Rows are decoded and scored :data:`_SCORE_BATCH_ROWS` at a time, in row
        order: a batch's decoded JSON lists and its contiguous float32 copy are
        released before the next batch is read, so working memory is a few MB
        however large the library is and whatever mix of encodings it holds; the
        blobs themselves are already resident in ``rows``.
        """
        import numpy as np

        q_len = len(query_vec)
        q_bytes = q_len * 4
        q = np.asarray(query_vec, dtype=np.float64)
        q_norm = math.sqrt(float(np.einsum("i,i->", q, q)))
        scored: list[tuple[str, float]] = []
        mismatched = 0
        ids: list[str] = []
        # A packed blob (bytes) or an already decoded vector (list), per row.
        vectors: list[bytes | list[float]] = []
        for row in rows:
            blob = row["embedding"]
            if (
                isinstance(blob, bytes)
                and len(blob) == q_bytes
                and len(blob) >= _BINARY_BLOB_MIN_BYTES
                and not _looks_like_json(blob)
            ):
                ids.append(row["id"])
                vectors.append(blob)
            else:
                item_vec = _bytes_to_floats(blob)
                if not item_vec:
                    continue
                if len(item_vec) != q_len:
                    mismatched += 1
                    continue
                ids.append(row["id"])
                vectors.append(item_vec)
            if len(ids) >= _SCORE_BATCH_ROWS:
                if q_norm > 0.0:
                    scored.extend(_score_batch(ids, vectors, q, q_norm, q_len))
                ids, vectors = [], []
        if ids and q_norm > 0.0:
            scored.extend(_score_batch(ids, vectors, q, q_norm, q_len))
        return scored, mismatched

    @staticmethod
    def _rrf_fuse(*ranked_lists, k: int = 60, weights=None) -> list[tuple[str, float]]:
        """Reciprocal Rank Fusion across all non-None ranked lists.

        Optional per-list ``weights`` (aligned positionally with
        ``ranked_lists``) let a leg contribute more to the fused score. The
        vector leg is weighted higher so semantic matches dominate when keyword
        matches are weak. When ``weights`` is None every
        leg is weighted 1.0.
        """
        scores: dict[str, float] = defaultdict(float)
        for i, rlist in enumerate(ranked_lists):
            if rlist is None:
                continue
            weight = 1.0 if weights is None else weights[i]
            for item_id, rank in rlist:
                scores[item_id] += weight * (1.0 / (k + rank))
        return sorted(scores.items(), key=lambda x: x[1], reverse=True)

    @staticmethod
    def _cosine_similarity(a: list[float], b: list[float]) -> float:
        """Cosine similarity. Returns 0.0 for zero vectors.

        Vectors of differing dimensionality are incomparable and return 0.0:
        a freshly embedded query vector is compared against item vectors read
        from the DB, so an embedding-dimension change between ingestion and query
        would otherwise let ``zip`` silently truncate the dot product (while the
        norms use the full vectors), yielding a meaningless similarity. This
        mirrors the length guard already enforced in ``vector_memory.py``.

        One-off helper for callers holding two vectors; the search loop itself
        goes through :meth:`_score_rows_python` / :meth:`_score_rows_numpy`,
        which hoist the query-side work out of the per-row loop.
        """
        if len(a) != len(b):
            return 0.0
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = _l2_norm(a)
        norm_b = _l2_norm(b)
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return dot / (norm_a * norm_b)


def _l2_norm(vec: list[float]) -> float:
    """Euclidean norm of ``vec`` in Python floats (the reference arithmetic)."""
    return math.sqrt(sum(x * x for x in vec))


def _score_batch(
    ids: list[str],
    vectors: list[bytes | list[float]],
    q: Any,
    q_norm: float,
    q_len: int,
) -> list[tuple[str, float]]:
    """``(item_id, similarity)`` for the positively scoring rows of one batch, in order.

    Packed blobs are joined into one contiguous float32 view and decoded lists
    into one float64 array; each group is scored in a single :func:`_cosine_rows`
    call and the results land back at the rows' own positions.
    """
    import numpy as np

    sims = np.zeros(len(vectors), dtype=np.float64)
    packed_at = [i for i, v in enumerate(vectors) if isinstance(v, bytes)]
    if packed_at:
        packed = np.frombuffer(
            b"".join([vectors[i] for i in packed_at]),  # type: ignore[misc]
            dtype=np.float32,
        ).reshape(len(packed_at), q_len)
        sims[packed_at] = _cosine_rows(packed, q, q_norm)
    decoded_at = [i for i, v in enumerate(vectors) if not isinstance(v, bytes)]
    if decoded_at:
        decoded = np.asarray([vectors[i] for i in decoded_at], dtype=np.float64)
        sims[decoded_at] = _cosine_rows(decoded, q, q_norm)
    return [(item_id, float(sim)) for item_id, sim in zip(ids, sims) if sim > 0.0]


def _cosine_rows(mat: Any, q: Any, q_norm: float) -> Any:
    """Cosine of every row of ``mat`` against ``q`` (numpy path), accumulated in float64.

    ``einsum``, not ``mat @ q``: the matvec is a few hundred rows by ~1k dims,
    and BLAS hands one that size to its thread pool, whose wake-up on a busy
    host costs more than the arithmetic (measured 20 ms vs 0.1 ms for
    500x1024). einsum stays single-threaded, and with ``dtype=float64`` it
    accumulates a float32 ``mat`` in double without materialising a float64
    copy of it. A zero-norm row is 0.0 by contract (never divides by zero), and
    0.0 is below the positive-similarity admission bar, so it never ranks.
    """
    import numpy as np

    norms = np.sqrt(np.einsum("ij,ij->i", mat, mat, dtype=np.float64))
    dots = np.einsum("ij,j->i", mat, q, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(norms > 0.0, dots / (norms * q_norm), 0.0)


# A struct-packed blob must be at least this long to be admitted as binary;
# shorter byte strings are too easily something else (the guard predates the
# JSON sniff below and is kept as-is so admission does not widen).
_BINARY_BLOB_MIN_BYTES = 16

# Rows per batch in the numpy scorer: 1024 rows x 1024 dims is a 4 MB float32
# copy, so working memory is bounded by this and not by the size of the library.
_SCORE_BATCH_ROWS = 1024

# ── Vector matrix cache ──
#
# Reading every stored embedding out of SQLite (~4 KB a row; 90 MB for a
# 22k-item library), decoding it and scoring it in 1,024-row batches is most
# of the vector leg, and six concurrent searches would hold six copies of the
# blobs at once. So the matrix is
# built once per (database, candidate query) and reused until a write changes
# the rows that feed it: the store's ``vector_generation`` value, read in the
# same snapshot as the rows, moves on every insert, delete or vector-relevant
# update of ``items`` and ``source_locations`` and on nothing else. A result
# of another width, or one float32 cannot hold exactly, takes the reference
# path below, unchanged.
_MATRIX_CACHE_MAX_ENTRIES = 2
# The cap on everything the cache retains (matrices, norms, ids), across all
# entries. A library past it is scored the streaming way rather than held.
_MATRIX_CACHE_MAX_BYTES = 512 * 1024 * 1024


class _MatrixEntry(NamedTuple):
    generation: int
    #: ``None`` (with no matrix or norms) marks an uncacheable result.
    ids: list[str] | None
    matrix: Any
    norms: Any
    retained_bytes: int


_matrix_cache: dict[tuple, _MatrixEntry] = {}
_matrix_cache_lock = threading.Lock()
_matrix_build_locks: dict[str, threading.Lock] = {}
# _build_matrix's answer for a result it will not cache: too big to hold, mixed
# widths, or legacy vectors float32 cannot hold exactly. Remembered per
# fingerprint (as an entry with no matrix), so such a library is read once by
# the reference path per search, not a second time by a build that cannot win.
_UNCACHEABLE: Any = object()


def _vector_generation(store: Any) -> int | None:
    reader = getattr(store, "vector_generation", None)
    return reader() if callable(reader) else None


def _cached_matrix(store: Any, sql: str, params: list, q_len: int):
    """``(ids, float32 matrix, float64 row norms)`` for ``sql``, or ``None``."""
    db_path = getattr(store, "_db_path", None)
    if not isinstance(db_path, str) or not db_path or db_path.startswith((":memory:", "file:")):
        return None
    key = (db_path, sql, tuple(params), q_len)
    gen = _vector_generation(store)
    if gen is None:
        return None
    with _matrix_cache_lock:
        hit = _matrix_cache.get(key)
        if hit is not None and hit.generation == gen:
            return None if hit.ids is None else (hit.ids, hit.matrix, hit.norms)
        build_lock = _matrix_build_locks.setdefault(db_path, threading.Lock())
    # One build per database at a time: concurrent first searches on the same
    # library wait for one read instead of each reading the whole table, and a
    # build on one library never holds up a search on another.
    with build_lock:
        gen = _vector_generation(store)
        with _matrix_cache_lock:
            hit = _matrix_cache.get(key)
            if hit is not None and hit.generation == gen:
                return None if hit.ids is None else (hit.ids, hit.matrix, hit.norms)
        # The generation is read in the build's own snapshot, so the entry is
        # stamped with exactly the rows it holds: a write that lands during the
        # read moves the live generation past it and the next search rebuilds.
        snap_gen, built = _build_matrix(store, sql, params, q_len)
        with _matrix_cache_lock:
            _matrix_cache.pop(key, None)
            if built is None or snap_gen is None:
                return None if built is None or built is _UNCACHEABLE else built[:3]
            if built is _UNCACHEABLE:
                entry = _MatrixEntry(snap_gen, ids=None, matrix=None, norms=None, retained_bytes=0)
            else:
                ids, matrix, norms, retained = built
                entry = _MatrixEntry(snap_gen, ids, matrix, norms, retained_bytes=retained)
            while _matrix_cache and (
                len(_matrix_cache) >= _MATRIX_CACHE_MAX_ENTRIES
                or sum(e.retained_bytes for e in _matrix_cache.values()) + entry.retained_bytes
                > _MATRIX_CACHE_MAX_BYTES
            ):
                _matrix_cache.pop(next(iter(_matrix_cache)))
            _matrix_cache[key] = entry
        return None if built is _UNCACHEABLE else built[:3]


def _read_snapshot(store: Any, sql: str, params: list) -> tuple[int | None, list]:
    """``(vector generation, rows as plain tuples)`` from one read snapshot."""
    conn = store.db
    own_txn = not conn.in_transaction
    if own_txn:
        conn.execute("BEGIN")
    try:
        gen = _vector_generation(store)
        cur = conn.cursor()
        # Plain tuples: a sqlite3.Row per candidate costs more than the scoring.
        cur.row_factory = None
        rows = cur.execute(sql, params).fetchall()
    finally:
        if own_txn:
            conn.execute("COMMIT")
    return gen, rows


def _build_matrix(store: Any, sql: str, params: list, q_len: int):
    """``(generation, built)``: ``built`` is ``(ids, matrix, norms, retained)``,
    :data:`_UNCACHEABLE` or ``None`` (no candidate rows)."""
    import numpy as np

    q_bytes = q_len * 4
    packed = _read_packed(store, sql, params, q_bytes)
    if packed is not None:
        gen, packed_ids, packed_joined = packed
        if not packed_ids:
            return gen, None
        retained = len(packed_ids) * (q_bytes + 8) + sum(map(sys.getsizeof, packed_ids))
        if retained > _MATRIX_CACHE_MAX_BYTES:
            return gen, _UNCACHEABLE
        return gen, _finish_matrix(packed_ids, packed_joined, q_len, retained)
    gen, rows = _read_snapshot(store, sql, params)
    if not rows:
        return gen, None
    # Everything the entry retains counts against the cap: matrix, norms, ids.
    retained = len(rows) * (q_bytes + 8)
    if retained > _MATRIX_CACHE_MAX_BYTES:
        return gen, _UNCACHEABLE
    fast = _join_packed(rows, q_bytes)
    if fast is not None:
        fast_ids, joined = fast
        del rows
        retained = len(fast_ids) * (q_bytes + 8) + sum(map(sys.getsizeof, fast_ids))
        if retained > _MATRIX_CACHE_MAX_BYTES:
            return gen, _UNCACHEABLE
        return gen, _finish_matrix(fast_ids, joined, q_len, retained)
    ids: list[str] = []
    parts: list[bytes] = []
    for item_id, blob in rows:
        if (
            isinstance(blob, bytes)
            and len(blob) == q_bytes
            and len(blob) >= _BINARY_BLOB_MIN_BYTES
            and not _looks_like_json(blob)
        ):
            parts.append(blob)
        else:
            # Same admission as _score_rows_numpy: decode, skip an empty one,
            # and leave a library holding another width to the reference path
            # (which logs the mismatch).
            item_vec = _bytes_to_floats(blob)
            if not item_vec:
                continue
            if len(item_vec) != q_len:
                return gen, _UNCACHEABLE
            as32 = np.asarray(item_vec, dtype=np.float32)
            if not np.array_equal(as32.astype(np.float64), np.asarray(item_vec, dtype=np.float64)):
                # A legacy JSON vector that float32 cannot hold exactly would
                # score differently here; keep the reference path for it.
                return gen, _UNCACHEABLE
            parts.append(as32.tobytes())
        ids.append(item_id)
    del rows
    n = len(ids)
    if n == 0:
        return gen, None
    retained = n * (q_bytes + 8) + sum(map(sys.getsizeof, ids))
    if retained > _MATRIX_CACHE_MAX_BYTES:
        return gen, _UNCACHEABLE
    return gen, _finish_matrix(ids, b"".join(parts), q_len, retained)


def _read_packed(store: Any, sql: str, params: list, q_bytes: int):
    """``(generation, ids, joined vectors)`` in ONE statement, or ``None``.

    Fetching the candidates row by row re-takes the GIL once per row, ~22k
    times on a 22k-item library, and while other threads are busy each one
    waits: the first search after start spent seconds there under agent-turn
    load, against ~0.15 s idle. Here SQLite joins the vectors itself
    (``group_concat`` keeps a BLOB's bytes as they are) and lists the ids
    beside them in the same pass, so both follow one row order; Python takes
    one row. The same snapshot reads the generation, as in
    :func:`_read_snapshot`.

    ``None`` sends the build to the row path, which admits exactly what this
    does not: a non-BLOB value (a legacy JSON vector), a blob of another
    width, a packed blob that parses as a JSON list, a SQLite without the
    JSON functions, or a result past SQLite's length limit.
    """
    import numpy as np

    if q_bytes < _BINARY_BLOB_MIN_BYTES:
        return None
    conn = store.db
    own_txn = not conn.in_transaction
    if own_txn:
        conn.execute("BEGIN")
    try:
        gen = _vector_generation(store)
        cur = conn.cursor()
        cur.row_factory = None
        try:
            # group_concat reads a BLOB as text in the database's encoding,
            # which keeps its bytes only when that encoding is UTF-8.
            if cur.execute("PRAGMA encoding").fetchone()[0] != "UTF-8":
                return None
            # The count of rows that are not packed at this width is read in
            # the same pass, so a library holding any falls back without a
            # second read deciding it.
            count, ids_json, joined, misfits = cur.execute(
                "SELECT count(*), json_group_array(id), "  # noqa: S608
                "CAST(group_concat(embedding, '') AS BLOB), "
                "total(typeof(embedding) <> 'blob' OR length(embedding) <> ?) "
                f"FROM ({sql})",
                (q_bytes, *params),
            ).fetchone()
        except (sqlite3.OperationalError, sqlite3.DataError):
            # DataError is SQLITE_TOOBIG: the joined vectors or ids passed
            # SQLite's length limit, which the row path never builds.
            return None
    finally:
        if own_txn:
            conn.execute("COMMIT")
    if count == 0:
        return gen, [], b""
    if misfits or not isinstance(joined, bytes):
        return None
    ids = json.loads(ids_json)
    if len(ids) != count:
        return None
    lead = np.frombuffer(joined, dtype=np.uint8)[::q_bytes]
    json_leads = np.frombuffer(bytes(sorted(_JSON_LEAD_BYTES)), dtype=np.uint8)
    for i in np.nonzero(np.isin(lead, json_leads))[0].tolist():
        if _parses_as_json_list(joined[i * q_bytes : (i + 1) * q_bytes]):
            return None
    return gen, ids, joined


def _join_packed(rows: list, q_bytes: int) -> tuple[list[str], bytes] | None:
    """``(ids, all blobs joined)`` when every row is a packed vector of ``q_bytes``.

    The common library is all packed float32 of one width, and for it the
    per-row admission of :func:`_build_matrix` costs more than the scoring. Here
    the widths are checked by one ``min`` over the lengths (the joined length is
    the sum, so ``min == q_bytes`` holds only when every blob is exactly that
    long) and the JSON sniff runs only on the rows whose first byte
    :func:`_looks_like_json` would look past. ``None`` sends any other result
    to the per-row loop, which admits exactly the same rows.
    """
    import numpy as np

    if q_bytes < _BINARY_BLOB_MIN_BYTES:
        return None
    ids, blobs = zip(*rows)
    try:
        joined = b"".join(blobs)
    except TypeError:
        return None  # a TEXT value: a legacy JSON vector
    if len(joined) != len(blobs) * q_bytes or min(map(len, blobs)) != q_bytes:
        return None
    lead = np.frombuffer(joined, dtype=np.uint8)[::q_bytes]
    json_leads = np.frombuffer(bytes(sorted(_JSON_LEAD_BYTES)), dtype=np.uint8)
    for i in np.nonzero(np.isin(lead, json_leads))[0].tolist():
        if not isinstance(blobs[i], bytes) or _parses_as_json_list(blobs[i]):
            return None
    return list(ids), joined


def _parses_as_json_list(blob: bytes) -> bool:
    """Whether :func:`_bytes_to_floats` would take ``blob`` as a JSON list.

    A packed blob that merely starts like JSON fails the parse there and is
    decoded as binary, which is the same float32 values this view holds. A JSON
    list ends in ``]`` followed only by whitespace, and in every encoding
    ``json.loads`` accepts those trail as ``]`` amid whitespace and NUL bytes, so
    a blob whose last other byte is not ``]`` is dismissed without a parse.
    """
    if blob.rstrip(b" \t\n\r\x00")[-1:] != b"]" or not _looks_like_json(blob):
        return False
    try:
        return isinstance(json.loads(blob), list)
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
        return False


def _finish_matrix(ids: list[str], joined: bytes, q_len: int, retained: int):
    import numpy as np

    # The matrix is a read-only view of the one joined buffer.
    mat = np.frombuffer(joined, dtype=np.float32).reshape(len(ids), q_len)
    norms = np.sqrt(np.einsum("ij,ij->i", mat, mat, dtype=np.float64))
    norms.setflags(write=False)
    return ids, mat, norms, retained


def _score_cached(ids: list[str], mat: Any, norms: Any, query_vec: list[float]):
    """Same arithmetic as :func:`_cosine_rows`, with the row norms precomputed."""
    import numpy as np

    q = np.asarray(query_vec, dtype=np.float64)
    q_norm = math.sqrt(float(np.einsum("i,i->", q, q)))
    if q_norm == 0.0:
        return []
    dots = np.einsum("ij,j->i", mat, q, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        sims = np.where(norms > 0.0, dots / (norms * q_norm), 0.0)
    keep = np.nonzero(sims > 0.0)[0]
    return [(ids[i], float(sims[i])) for i in keep.tolist()]


def clear_vector_matrix_cache() -> None:
    """Drop every cached matrix. A test-only reset."""
    with _matrix_cache_lock:
        _matrix_cache.clear()


# The whitespace JSON allows before a value (RFC 8259), as text.
_JSON_WHITESPACE = " \t\n\r"

# A JSON-encoded embedding is a list, so in any encoding ``json.loads`` accepts
# (UTF-8/16/32, with or without a BOM, after optional whitespace) the blob's
# FIRST byte is one of: ``[`` itself, an ASCII whitespace byte, NUL (the
# big-endian UTF-16/32 lead byte of an ASCII character), or a BOM lead byte
# (0xEF for UTF-8, 0xFE/0xFF for UTF-16/32). A struct-packed float32 blob
# beginning with any other byte cannot be JSON and is dismissed on that byte
# alone; only the rare one that starts with one of these pays the full sniff.
_JSON_LEAD_BYTES = frozenset(b"[ \t\n\r\x00\xef\xfe\xff")


def _looks_like_json(blob: bytes) -> bool:
    """Whether ``blob`` can possibly be a legacy JSON-encoded embedding list.

    A cheap sniff run BEFORE ``json.loads``: a struct-packed float32 blob almost
    never starts like a JSON list, so for the common binary row the failed parse
    (and the exception it raises) is skipped entirely. The check mirrors
    ``json.loads`` own admission — the encoding it would pick
    (:func:`json.detect_encoding`), the whitespace it would skip — so every blob
    ``json.loads`` decodes to a list passes here. Sniffing is admission-only: a
    blob that passes still has to parse, and one that fails to parse falls
    through to the binary decoder exactly as it always did, so the decoded value
    is the same as before for every input.

    The full sniff decodes the whole blob rather than a fixed prefix: JSON puts no
    bound on leading whitespace, so any cutoff would misroute a valid list padded
    past it. Only a blob whose first byte JSON could start with reaches this
    decode — a few percent of packed rows — and a lenient decode of a 4 KB blob
    is still far cheaper than the failed parse it replaces.
    """
    if not blob or blob[0] not in _JSON_LEAD_BYTES:
        return False
    try:
        text = blob.decode(json.detect_encoding(blob), errors="ignore")
    except LookupError:
        return False
    return text.lstrip(_JSON_WHITESPACE)[:1] == "["


def _bytes_to_floats(blob: bytes | str | None) -> list[float]:
    """Decode embedding blob (binary struct or JSON-encoded list of floats).

    ``str`` is a legacy JSON embedding stored as TEXT; ``None`` and ``b""`` are
    an unset column and decode to ``[]``.
    """
    if not blob:
        return []
    # Legacy JSON format: a ``str`` column value, or bytes that start like a JSON
    # list. Only then is a parse attempted — see _looks_like_json.
    if not isinstance(blob, bytes) or _looks_like_json(blob):
        try:
            result = json.loads(blob)
            if isinstance(result, list):
                return result
        except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
            pass
    # Try binary format (struct packed floats, must be >8 bytes to avoid false positives)
    if isinstance(blob, bytes) and len(blob) >= _BINARY_BLOB_MIN_BYTES and len(blob) % 4 == 0:
        try:
            n = len(blob) // 4
            return list(struct.unpack(f"{n}f", blob))
        except struct.error:
            pass
    return []
