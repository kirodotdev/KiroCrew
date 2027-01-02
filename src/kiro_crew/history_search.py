"""The composed session catalog projection, and the facade of the transcript-search family.

Query parsing and the shared search memos live in owner modules.  The projection
is deliberately composed with a ConversationLog facade instead of inheriting
from it: calls back through the facade preserve the narrow monkeypatch seams
used by the history race and cost tests while keeping one owner for each cache,
lock, and path.

What a query means lives in :mod:`kiro_crew.history_search_query`, pure parsing with
no storage side effects, and what every search over one directory shares in
:mod:`kiro_crew.history_search_memo`. Every name they define stays importable from
here; the family block at the end of this file says what new work goes where.
"""

from __future__ import annotations

import heapq
import importlib as _importlib
import itertools
import json
import math
import os
import sys as _sys
import time as _time
from collections.abc import Callable, Container, Iterable, Iterator, Sequence
from collections.abc import Set as AbstractSet
from operator import itemgetter
from pathlib import Path
from typing import IO, TYPE_CHECKING

from kiro_crew import _facade_mirror, history_listing_memo, history_patience, history_state_line
from kiro_crew._sqlite_compat import is_cjk_char, script_runs  # noqa: F401 - facade re-exports
from kiro_crew.cron_service.identity import is_stateless_cron_run_key
from kiro_crew.history_archive_text import iter_rotated_texts, row_identity
from kiro_crew.history_cache import _GroupRecencyMemo
from kiro_crew.history_derivation import is_incognito_transcript
from kiro_crew.history_index import (
    INDEX_FILENAME,
    ChunkDecodeError,
    IndexRow,
    SessionSearchIndex,
    fold_texts,
)
from kiro_crew.history_late_results import oldest_first
from kiro_crew.history_patience import FolderNotAnswering, read_each
from kiro_crew.history_search_listing import (  # noqa: F401 - facade re-exports
    _CREW_CATALOG_FIELDS,
    _FALLBACK_SCAN_CHARS,
    _FALLBACK_TITLE_CHARS,
    _MALFORMED,
    _NOT_LOOKED_UP,
    _UNREADABLE,
    ListingRow,
    _apply_metadata,
    _cached_head,
    _catalog_title,
    _epoch_seconds,
    _has_user_content,
    _parse_metadata_line,
    _project_crew_fields,
    _unreadable_session_files_lock,
    _unreadable_session_files_warned,
    _warn_unreadable_session_file,
    installed_snippet,
    listing_row,
    same_chat,
)
from kiro_crew.history_search_memo import (  # noqa: F401 - facade re-exports
    _DIGEST_HEX_CHARS,
    _MEMO_ENTRY_OVERHEAD,
    _SEARCH_COUNT_MEMO_BYTES,
    _SEARCH_FOLD_BUDGET_BYTES,
    _SEARCH_SNIPPET_BUDGET_BYTES,
    _SEARCH_SNIPPET_MEMO_BYTES,
    _SHARED_MEMO_DIRS,
    _ContentCounts,
    _Flight,
    _flights,
    _flights_lock,
    _LiveDigests,
    _memo_entry_cost,
    _memo_group,
    _MemoGate,
    _MemoPair,
    _memos_for,
    _MemoValue,
    _needle_memo_key,
    _new_memo,
    _phrase_memo_key,
    _pinned,
    _shared_memos,
    _shared_memos_lock,
)
from kiro_crew.history_search_query import (  # noqa: F401 - facade re-exports
    _CJK_CHAR_WEIGHT,
    _CJK_SEGMENTER_BACKOFF_SECS,
    _CJK_WORDS_MEMO_RUNS,
    _FORGE_CHAIN_ONLY_WORDS,
    _FORGE_LEAD_PUNCT,
    _FORGE_MR_WORDS,
    _FORGE_REF_WEIGHT,
    _FORGE_REF_WORDS,
    _FORGE_REQUEST_WORDS,
    _FORGE_SIGIL_RE,
    _FORGE_TRAIL_PUNCT,
    _FORGE_TYPE_WORDS,
    _FORGE_URL_RE,
    _FORGE_URL_REPO_RE,
    _FORGE_WORD_NUM_RE,
    _MAX_SEARCH_REF_SPELLINGS,
    _SEARCH_MAX_FORGE_REFS,
    _SEARCH_MAX_SCORING_EXTRAS,
    _SHORT_NEEDLE_MAX_CHARS,
    _TITLE_SCOPE_PREFIX,
    CJK_SEGMENT_MAX_RUN_CHARS,
    CJK_SEGMENT_MAX_RUNS,
    SEARCH_MAX_TOKENS,
    BoundedSpelling,
    CjkSegmenter,
    QueryOperators,
    SearchNeedle,
    TitleScope,
    _cjk_slot,
    _cjk_words,
    _cjk_words_lock,
    _cjk_words_memo,
    _CjkSegmenterSlot,
    _excludes,
    _forge_lead_in,
    _forge_spellings,
    _forge_type_suffix,
    _ForgeRef,
    _is_cjk_char,
    _is_short_term,
    _lead_names_a_type,
    _lead_names_merge_request,
    _parse_forge_ref,
    _provider_search_ref,
    _saturates,
    _script_runs,
    _snippet_tiers,
    _source_offset,
    _valid_words,
    count_needle,
    exclusion_needles,
    find_spelling,
    is_han_run,
    logger,
    needles_match_text,
    parse_search_query,
    register_cjk_segmenter,
    register_search_ref_resolver,
    reset_cjk_segmenter_for_tests,
    reset_search_ref_resolver_for_tests,
    snippet_needle_tiers,
    snippet_needles,
    spelling_is_bounded,
    split_query_operators,
    split_title_scope,
    tiered_first_hit,
)
from kiro_crew.history_search_rank import (  # noqa: F401 - facade re-exports
    _BM25_B,
    _BM25_K1,
    _LENGTH_SMOOTHING_CHARS,
    UNKNOWN_DF_IDF,
    WordWeights,
    inverse_document_frequency,
    saturated_frequency,
)
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.search_coverage import (  # noqa: F401 - re-exported for callers
    SearchRows,
    search_coverage,
    search_coverage_note,
    search_window_hint,
    semantic_coverage_note,
    semantic_incomplete,
)
from kiro_crew.search_fold import (  # noqa: F401 - facade re-exports
    fold_clusters,
    fold_text,
    letter_start,
)
from kiro_crew.search_folder_scope import FolderScope
from kiro_crew.search_scan_window import (  # noqa: F401 - facade re-exports
    _facade_search_scan_window,
    configured_search_scan_window,
)
from kiro_crew.search_shown_text import (
    WITHHELD,
    on_shown_title,
    rules_added,
    shown_text,
    shown_title_folded,
)

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_vectors import SessionVectorStore
    from kiro_crew.history_vectors_search import Routed, VectorLeg


SEARCH_MIN_CHARS = 2  # shortest query string that triggers backend search
_TITLE_BOOST = 10  # field-boost multiplier for title matches in search_sessions
_PHRASE_BOOST = 4  # extra weight per exact whole-query hit in a multi-word search


#: An override for the scan window, for a test or an embedder. ``None`` reads
#: ``session.search_scan_window`` at each search; see :func:`configured_search_scan_window`.
_SEARCH_SCAN_WINDOW: int | None = None

#: Seconds a session's transcript must have gone unmodified before the backfill
#: pass indexes it. A session that is being written changes on every turn, and
#: every change re-reads, re-folds and re-walks the whole file — O(n^2) work
#: over the session's life. Deferring until the file goes quiet indexes it once
#: instead. Until then the session is simply not vouched for, so search scans
#: it directly — the same superset guarantee un-indexed sessions already have.
_INDEX_QUIET_WINDOW_SECS = 120.0
# Recency boost bounds for search_sessions: a session modified now scores
# ×(1 + _RECENCY_MAX_BOOST); the extra weight halves every
# _RECENCY_HALF_WEIGHT_DAYS of age and decays toward ×1.0 — never a penalty
# that could bury an old exact match, only a bounded tiebreaker toward
# recent work. 1.5 is sized to the canonical complaint: a year-old session
# matching TWICE must lose to today's session matching once (2 hits × ~1.11
# aged boost ≈ 2.2 < 1 hit × 2.5 fresh ceiling), while a decisively better
# old match (3+ hits) still wins — a 1.0 ceiling left the stated 2:1 case
# unfixed.
_RECENCY_MAX_BOOST = 1.5
_RECENCY_HALF_WEIGHT_DAYS = 30.0


#: ``search_sessions(snippets=...)`` for a caller that builds the excerpts of the rows it keeps.
EXCERPT_LATER = "later"


def search_candidate_cap(query: str = "") -> int:
    """Upper bound on ranked candidates a caller that filters rows pulls for *query*.

    For a content search, the ceiling of ``session.search_scan_window``, not its
    current value: the ranking reads the window itself and scores only that many
    sessions, so asking for the ceiling takes every ranked match it scanned
    (bounded I/O) and post-filtering can't starve a caller whose hits rank past a
    small page. Reading the window here as well would be a second config read that
    a change landing between the two could make smaller than the scan.

    A ``title:`` query with nothing after its term reads titles only and is not
    held to the window, so for it the window itself is the cap. The ranking reads
    no window on that path, so this is still the one read for the search. Any
    text after the term, exclusions alone included, reads transcripts within the
    window and takes the ceiling like any content search.
    """
    from kiro_crew.config.sections_limits import SEARCH_SCAN_WINDOW_MAX

    scope = split_title_scope(query)
    if scope is not None and not scope.rest:
        return _facade_search_scan_window()
    return SEARCH_SCAN_WINDOW_MAX


def _searchable(metas: list[dict]) -> list[dict]:
    """*metas* without stateless cron runs, which no search window holds.

    Such a job writes a transcript on every fire, so in a newest-first listing a
    job firing every few minutes takes the window's slots from the conversations
    search exists to find. A ``new_chat_per_run`` run that opened its own chat tab
    is tagged ``cron_run="tab"`` and is a conversation, so it stays. An untagged
    run is left out too: runs written before the ``ephemeral`` tag existed carry no
    tag, and they are the pile the run-transcript prune never removes.
    """
    return [
        meta
        for meta in metas
        if not is_stateless_cron_run_key(meta["key"]) or meta.get("cron_run") == "tab"
    ]


def _visible_count(metas: Iterable[dict]) -> int:
    """How many of *metas* are not incognito or temporary sessions."""
    return sum(1 for meta in metas if not is_incognito_transcript(meta.get("memory_mode")))


def _copy_rows(rows: list[dict]) -> list[dict]:
    """A private copy of a search result, keeping its coverage counts."""
    if isinstance(rows, SearchRows):
        return rows.copy_rows()
    return [dict(row) for row in rows]


def _history_lock_timeout() -> type[BaseException]:
    """The facade's lock-timeout class, looked up late to avoid an import cycle.

    ``history`` imports this module to build its catalog projection, so the class
    cannot be imported at module scope. Same reason as
    :func:`_facade_search_scan_window` above.
    """
    from kiro_crew import history as history_facade

    return history_facade.HistoryLockTimeout


def _jsonl_stem(name: str) -> str:
    """``Path(name).stem`` for a directory entry name ending in ``.jsonl``.

    The final suffix is everything from the last dot, unless that dot starts
    the name, so only a name longer than the six-character suffix loses it.
    """
    return name[:-6] if len(name) > 6 else name


class SessionCatalogProjection:
    """List, aggregate, search, and snippet-project conversation sessions."""

    def __init__(self, log: "ConversationLog") -> None:
        self._log = log
        self._index: "SessionSearchIndex | None" = None
        self._vectors: "SessionVectorStore | None" = None
        self._vector_leg: "VectorLeg | None" = None
        #: ``digest + needle key -> (count, cost)`` over the folded text of a
        #: session the index vouches for, and ``digest + repr(snippet tiers) ->
        #: (snippet, cost)`` for the same sessions; each ``None`` when switched
        #: off. Shared with every projection over this directory.
        self._count_memo: "_GroupRecencyMemo[_MemoValue] | None"
        self._snippet_memo: "_GroupRecencyMemo[_MemoValue] | None"
        self._count_memo, self._snippet_memo = _memos_for(str(log._dir))
        #: Whether the last index pass found the folder unlistable, so a failure
        #: that lasts many passes is logged once rather than on every pass.
        self._listing_failed = False

    @property
    def search_index(self) -> "SessionSearchIndex":
        """The candidate index, opened on first search rather than on construction.

        Lazy because a ``ConversationLog`` is built for many reasons that never
        search — every test fixture, every append-only writer — and opening a
        SQLite file per instance would cost handles nothing asks for. Owned here
        rather than on the log because the index exists only to serve this
        projection; the delete path reaches it through the log's catalog
        projection.

        Kept in a ``.index`` subdirectory OF the session directory, so a pod, a
        temporary home, or a test's ``tmp_path`` indexes its own sessions instead
        of sharing one file with whatever else lives beside it. A subdirectory
        rather than a sibling of the transcripts because the index is derived
        data: anything walking the session directory should be able to ignore it
        by name, and losing it costs one backfill.
        """
        if self._index is None:
            self._index = SessionSearchIndex(self._log._dir / ".index" / INDEX_FILENAME)
        return self._index

    @property
    def vector_store(self) -> "SessionVectorStore":
        """The semantic chunk store beside the index; it opens no file until used."""
        if self._vectors is None:
            from kiro_crew.history_vectors_index import vector_store_for

            self._vectors = vector_store_for(self._log._dir)
        return self._vectors

    @property
    def vector_leg(self) -> "VectorLeg":
        """The meaning leg over :attr:`vector_store`; it loads nothing until a meaning query."""
        if self._vector_leg is None:
            from kiro_crew.history_vectors_search import VectorLeg

            self._vector_leg = VectorLeg(self.vector_store)
        return self._vector_leg

    @staticmethod
    def _canonical_key(key: str) -> str:
        """Collapse stacked ``dashboard_`` prefixes to a single one.

        Files like ``dashboard_dashboard_chat-1-123`` are duplicates of
        ``dashboard_chat-1-123`` caused by resume round-trips.  Return
        the canonical (single-prefix) form so callers can deduplicate.
        """
        if not key.startswith("dashboard_"):
            return key
        stripped = key
        while stripped.startswith("dashboard_"):
            stripped = stripped[len("dashboard_") :]
        return f"dashboard_{stripped}" if stripped else key

    @staticmethod
    def _scan_head_title(path: "str | Path") -> tuple[object, bool | None]:
        """``(title, has_messages)`` from the first 21 lines of the transcript.

        The title is the first user message read by ``_catalog_title`` (plain text
        for a Slack session, then cut to 80 characters), ``None`` when the head
        holds none, ``_UNREADABLE`` when reading the head raised an I/O error, or
        ``_MALFORMED`` when reading or interpreting it raised anything else (a JSON
        line that is not an object). Neither outcome is cached; only the I/O error is
        retried by the next indexed listing, since the other reads the same until the
        file changes.

        ``has_messages`` is what :meth:`ConversationLog.has_messages` answers, read
        from the same lines: True once a record is not a metadata line (an
        unparseable one counts, as there), False when the file ends first, None
        when 21 lines held only metadata and the answer lies further down.
        """
        try:
            with history_patience.asked(path), open(path, encoding="utf-8") as f:
                return SessionCatalogProjection._scan_head_lines(f)
        except OSError:
            return _UNREADABLE, None
        except Exception:
            return _MALFORMED, None

    @staticmethod
    def _scan_head_lines(f: "IO[str]") -> tuple[object, bool | None]:
        """:meth:`_scan_head_title` read from the open text handle *f*, from its start.

        ``listing_row`` passes the handle it read the metadata line from, so a cold
        read of an untitled transcript opens the file once.
        """
        content = False
        try:
            f.seek(0)
            ended = True
            for i, ln in enumerate(f):
                if i > 20:
                    ended = False
                    break
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    d = json.loads(ln)
                except json.JSONDecodeError:
                    content = content or not history_state_line.tears(ln.encode())
                    continue
                content = content or d.get("_type") != "metadata"
                if d.get("role") == "user" and d.get("content"):
                    return _catalog_title(Path(f.name).stem, d["content"], cut=True), True
        except OSError:
            return _UNREADABLE, None
        except Exception:
            return _MALFORMED, None
        if content:
            return None, True
        return None, (False if ended else None)

    def newest_session_stems(self, max_entries: int) -> tuple[list[tuple[str, float]], bool]:
        """Return up to *max_entries* ``(stem, mtime)`` pairs, newest first.

        A bounded catalog read for callers that walk the archive under a cap.
        It stats each transcript and keeps only the newest *max_entries* in a
        heap, so what it holds is bounded by *max_entries* however large the
        directory is. It reads no file content: no title, no metadata line.
        Symlinked handoff aliases are skipped, as in :meth:`list_sessions`.
        Stacked ``dashboard_`` duplicates are NOT folded here; a caller that
        folds keys and keeps the first one it sees gets the newest copy, which
        is what :meth:`list_sessions` keeps. The second value is True when more
        transcripts existed than were returned.
        """
        if max_entries < 1 or not self._log._dir.exists():
            return [], False
        counted = 0

        def _stats() -> Iterator[tuple[float, str]]:
            nonlocal counted
            for path in self._log._dir.glob("*.jsonl"):
                try:
                    if path.is_symlink():
                        continue
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                counted += 1
                yield mtime, path.stem

        newest = heapq.nlargest(max_entries, _stats())
        return [(stem, mtime) for mtime, stem in newest], counted > max_entries

    def _listing_row(self, path: str, key: str, entry: "os.DirEntry[str] | None") -> ListingRow:
        """The one place a catalog row is read: the scan and the listing index share it."""
        return listing_row(
            self._log, path, key, entry, self._scan_head_title, self._scan_head_lines
        )

    def list_sessions(self, *, keys: Iterable[str] | None = None) -> list[dict]:
        return self._list_sessions_status(keys=keys)[0]

    def list_sessions_status(self) -> tuple[list[dict], bool]:
        """Return sessions plus whether the listing was complete: not if the directory could not
        be read, or a transcript's stat or read raised an I/O error other than a missing file."""
        sessions, complete, _error = self._list_sessions_status()
        return sessions, complete

    def _index_pass_window(self) -> tuple[list[dict], bool]:
        """The search window an index pass reconciles against, and whether the folder listed.

        A folder that could not be listed proves no session left, so a pass that
        gets ``False`` must drop nothing as departed. The failure is logged once
        until a listing succeeds again.
        """
        sessions, _complete, error = self._list_sessions_status()
        if error is not None:
            if not self._listing_failed:
                logger.warning(
                    "Session folder could not be listed (%s); index passes drop no "
                    "session until a listing succeeds",
                    error,
                )
            self._listing_failed = True
            return [], False
        self._listing_failed = False
        return _searchable(sessions)[: _facade_search_scan_window()], True

    def _list_sessions_status(
        self, *, keys: Iterable[str] | None = None
    ) -> tuple[list[dict], bool, OSError | None]:
        """Return metadata for session files, newest first, and the folder's read error.

        The third value is the ``OSError`` that kept the folder from being read
        (the listing is then empty and incomplete), else ``None``.

        Deduplicates stacked ``dashboard_`` prefix files, keeping the
        most recently modified version. Uses the metadata cache
        when available, falling back to reading only the first line for
        title extraction. Explicit *keys* read only those files, so a caller
        holding one transcript lock can refresh its row without a directory scan.
        """
        sessions: list[dict] = []
        try:
            dir_stat = self._log._dir.stat()
        except FileNotFoundError:
            return sessions, True, None
        except OSError as exc:
            return sessions, False, exc
        memo_dir = os.fspath(self._log._dir)
        memo_key = (dir_stat.st_mtime_ns, self._log._dir_write_epoch())
        if keys is None:
            memoized = history_listing_memo.lookup(memo_dir, memo_key)
            if memoized is not None:
                return memoized, True, None
        built_at = history_listing_memo.clock()
        reusable = True
        complete = True
        # Deduplicate stacked dashboard_ prefixes by canonical key, keeping newer
        by_canon: dict[str, dict] = {}
        if keys is None:
            # One scandir pass: the entry's d_type answers is_symlink without an
            # lstat, and the order is the same directory order glob() used
            # (glob iterates scandir), so ties in the final mtime sort resolve
            # exactly as before. The suffix test is glob("*.jsonl")'s match:
            # pathlib matches dot-names and directories, and folds case only
            # where the platform's paths do (Windows). Entries carry their
            # path as a string and their stem from the name, so a listing
            # builds no ``Path`` per file.
            base = os.fspath(self._log._dir)
            try:
                with os.scandir(base) as it:
                    entries: list[tuple[str, str, os.DirEntry[str] | None]] = [
                        (e.path, _jsonl_stem(e.name), e)
                        for e in it
                        if os.path.normcase(e.name).endswith(".jsonl")
                    ]
            except OSError as exc:
                return [], False, exc
        else:
            entries = []
            for key in keys:
                p = self._log._path(key)
                entries.append((os.fspath(p), p.stem, None))
        # Explicit keys can be read under the transcript lock their caller holds, so here,
        # on its own thread.
        if keys is None:
            try:
                rows = read_each(
                    lambda found: self._listing_row(*found), entries, name=itemgetter(0)
                )
            except FolderNotAnswering as exc:
                return [], False, exc
        else:
            rows = [(found, self._listing_row(*found)) for found in entries]
        if len(rows) < len(entries):
            complete = False
        for (_path, key, _entry), read in rows:
            # A transcript whose stat or read failed may hold what its row lacks.
            if read.status == "unreadable" or read.volatile:
                complete = False
            # A listing that holds a row whose read raised is not reused.
            reusable = reusable and read.reusable
            meta = read.row
            if meta is None:
                continue
            # Deduplicate: keep newer entry per canonical key
            canon = self._log._canonical_key(key)
            existing = by_canon.get(canon)
            if existing is None or meta["modified"] >= existing["modified"]:
                by_canon[canon] = meta
        sessions = list(by_canon.values())
        sessions.sort(key=lambda s: s.get("modified", 0), reverse=True)
        # Only a complete listing that no in-process write raced is reusable.
        if keys is None and complete and reusable and self._log._dir_write_epoch() == memo_key[1]:
            history_listing_memo.store(memo_dir, memo_key, built_at, sessions)
        return sessions, complete, None

    def agent_usage(self) -> dict[str, tuple[int, float]]:
        """Return ``{agent_name: (session_count, last_used_mtime)}`` per agent.

        Built on top of :meth:`list_sessions` (not a fresh directory glob) so it
        inherits that method's canonical-session dedup and symlink-skip — counts
        are therefore per logical conversation, not per raw ``.jsonl`` file.
        Sessions whose metadata never recorded an agent are ignored.
        """
        usage: dict[str, tuple[int, float]] = {}
        for meta in self._log.list_sessions_indexed():
            agent = meta.get("agent")
            if not agent:
                continue
            count, last_used = usage.get(agent, (0, 0.0))
            usage[agent] = (count + 1, max(last_used, meta.get("modified", 0.0)))
        return usage

    def search_sessions(
        self,
        query: str,
        limit: int = 50,
        *,
        keys: Container[str] | None = None,
        snippets: bool | str = True,
        by_meaning: bool = True,
        meaning_accept: Callable[[dict], bool] | None = None,
        folders: FolderScope | None = None,
        window: int = 0,
        visible_only: bool = False,
    ) -> list[dict]:
        """Return session metadata for files whose message content matches *query*.

        Ranking, gating, *keys*, *window* and *visible_only* are documented on
        :meth:`_search_sessions`.
        ``snippets=False`` skips the per-row excerpt read for a caller that
        builds its own excerpts for the rows it keeps; a row the meaning leg found
        still carries its chunk, which the caller has no offsets to rebuild.
        :data:`EXCERPT_LATER` skips it too, and marks each row that has one.
        ``by_meaning=False`` keeps
        the keyword ranking for a caller that lists where the query's own words
        occur, so the meaning leg (:mod:`kiro_crew.history_vectors_search`) never
        reorders or crowds its rows. *meaning_accept* is a caller's own filter on the
        window rows it will keep: the meaning leg fills its ``SEMANTIC_MAX_ROWS`` from those
        alone, so a hit the caller would keep is never cut for ones it drops. It does
        not filter keyword rows. *folders* narrows the search to one folder subtree;
        see :meth:`_search_sessions`.

        Unrestricted callers asking the same *query* and *limit* while one such
        search is running wait for it and get its rows, rather than each paying
        the same cold pass in turn on one GIL. A caller joins only while no write
        has landed in this process since the running search began, so a search
        that starts after a write never returns rows computed before it.
        """
        restricted = keys is not None or meaning_accept is not None or folders is not None
        # An excerpt under added rules is made for its own request: they can change.
        restricted = restricted or rules_added()
        if restricted or not query or limit <= 0:
            # A filtered call never shares a flight: its slot key would have to
            # carry the filter, and a callable filter cannot be compared.
            return self._search_sessions(
                query,
                limit,
                keys=keys,
                snippets=snippets,
                by_meaning=by_meaning,
                meaning_accept=meaning_accept,
                folders=folders,
                window=window,
                visible_only=visible_only,
            )
        slot = (str(self._log._dir), query, limit, snippets, by_meaning, window, visible_only)
        epoch = self._log._dir_write_epoch()
        with _flights_lock:
            running = _flights.get(slot)
            if running is None or running.epoch != epoch:
                flight = _Flight(epoch)
                _flights[slot] = flight
                running = None
        if running is not None:
            running.done.wait()
            if running.result is not None:
                return _copy_rows(running.result)
            return self._search_sessions(
                query,
                limit,
                keys=keys,
                snippets=snippets,
                by_meaning=by_meaning,
                meaning_accept=meaning_accept,
                folders=folders,
                window=window,
                visible_only=visible_only,
            )
        try:
            rows = self._search_sessions(
                query,
                limit,
                keys=keys,
                snippets=snippets,
                by_meaning=by_meaning,
                meaning_accept=meaning_accept,
                folders=folders,
                window=window,
                visible_only=visible_only,
            )
            # A private copy, so a caller editing the rows it was handed cannot
            # change what a waiting caller receives.
            flight.result = _copy_rows(rows)
            return rows
        finally:
            with _flights_lock:
                if _flights.get(slot) is flight:
                    del _flights[slot]
            flight.done.set()

    def warm_search(self) -> None:
        """Do the query-independent part of a first search ahead of it.

        Takes the window from the log's listing index, building the index when no
        build ran yet. The build fills the log's per-file metadata caches as a
        scan does, and a built index answers with no transcript read. Then opens
        the search index with one shortlist read. Together these are most of what
        a first query costs beyond any later new query. Blocking; run off the loop.
        """
        if not self._log._dir.exists():
            return
        window = _searchable(self._log.list_sessions_indexed())[: _facade_search_scan_window()]
        self._index_shortlist(window, [])

    def _search_sessions(
        self,
        query: str,
        limit: int = 50,
        *,
        keys: Container[str] | None = None,
        snippets: bool | str = True,
        by_meaning: bool = True,
        meaning_accept: Callable[[dict], bool] | None = None,
        folders: FolderScope | None = None,
        window: int = 0,
        visible_only: bool = False,
    ) -> list[dict]:
        """Return session metadata for files whose message content matches *query*.

        This is the ONE ranking every transcript-search consumer shares — the
        dashboard history filter, the ``search_chat_history`` MCP tool, and
        Discord session resume — so the recency weighting and CJK adjacency
        floor below apply to all of them by design: "the best match for this
        query" should not depend on which surface asked.

        The query is parsed by :func:`parse_search_query` into needles, and a
        session matches only when **every** REQUIRED needle appears somewhere in
        its title or content — an AND over the whole document, not a single
        whole-query substring. That is what makes a natural multi-word query
        work: ``"ack contention hypotheses"`` finds a session discussing all
        three, which a whole-phrase match missed because those exact words never
        sit adjacent. A single-token query is unchanged by this — one token IS
        the phrase. CJK terms gate on their individual characters (CJK text has
        no spaces to split on, so the run itself would demand the user's exact
        sentence), rank on their character bigrams, and require at least one
        bigram hit (the adjacency floor) — see :func:`parse_search_query` for
        the recall/precision split.

        A term naming a forge item (``#4411``, ``pr 4411``, ``pull/4411``, a PR
        URL, ``owner/repo#4411``) gates on ANY spelling of that item rather than
        on the literal term, so the session that discussed the pull request is
        found whichever form its transcript used. A bare number additionally
        RANKS on those spellings while still gating on the plain digits.

        Each needle is matched case-insensitively as a SUBSTRING (so ``"cont"``
        hits ``"contention"``, which keeps search-as-you-type responsive) using
        :func:`fold_text` (NFKC, then full Unicode case folding via :meth:`str.casefold`,
        so e.g. German ``ß`` folds to ``ss`` and ``e`` plus U+0301 matches ``é``).  Matching only on parsed ``content`` avoids false
        positives from JSON structural elements (e.g. the word ``"user"``
        matching every ``"role": "user"`` line).

        Ranking (higher is better)::

            score = ((title_hits * _TITLE_BOOST)
                  + content_hits
                  + saturated_hits) * recency

        where ``content_hits`` sums, per needle, its BM25 term-frequency factor
        (:func:`~kiro_crew.history_search_rank.saturated_frequency`) times its
        weight times its idf over the window, and ``title_hits`` sums its title
        count times the same weight and idf. The idf comes from
        :class:`~kiro_crew.history_search_rank.WordWeights`: a needle few visible
        sessions hold counts for more than one most of them hold, and because a
        needle's content factor levels off, a long transcript repeating a common
        word cannot outscore a session holding a rarer one. A multi-needle
        query also earns ``_PHRASE_BOOST`` times the same saturation of the exact
        whole query's count, and ``_PHRASE_BOOST`` per title occurrence: at
        comparable term frequency, the session holding the words TOGETHER as
        typed ranks above one holding them far apart.

        A short ASCII needle (``5``, ``s3``; one or two characters, see
        ``_SHORT_NEEDLE_MAX_CHARS``) contributes to ``saturated_hits`` instead of
        ``content_hits``: ``log1p`` of its length-normalized body count. As a
        substring it matches timestamps, ids and hashes far more often than prose
        about the thing does, and its frequency measures digit density rather
        than relevance. The index cannot look it up, so its idf is never known.
        Its title hits carry ``UNKNOWN_DF_IDF``, like any needle the index cannot
        count, and its place in the AND gate is unchanged.

        ``recency`` is a bounded multiplicative boost — ``1 +
        _RECENCY_MAX_BOOST / (1 + age_days / _RECENCY_HALF_WEIGHT_DAYS)`` — so
        at comparable relevance today's session outranks last year's, while a
        decisively better old match still wins (the boost tops out at ×2.5 and
        never drops below ×1).

        Rows sort by the number of ``verbatim`` needles they hold first and by
        score second. Only a pure-Han run the dictionary split into words carries
        one (see :func:`parse_search_query`): the run is the user's own term, and
        the split words are how a session WITHOUT it still matches. So a session
        holding the run as typed ranks above one holding its words apart, however
        often those words repeat. Every other query sorts by score alone.

        Title matches get a strong field boost - titles are short and
        intentional, so a hit there is strong evidence. Sessions missing any
        required needle are dropped. Ties break by recency (existing
        ``list_sessions`` order - newest first). Caps results at *limit*.
        Only the ``session.search_scan_window`` most recent files are scored, so
        I/O stays bounded even with thousands of sessions. The rows come back as
        :class:`SearchRows`, which say when that window left sessions out.

        *keys*, when given, restricts scoring to those session keys (as
        ``list_sessions`` spells them) inside that same window. It is applied
        BEFORE ranking and the *limit* cap, so sessions outside it can never
        crowd an allowed one off the page; an app-token caller passes the keys
        it owns. Membership is re-judged under the transcript lock through snippet
        extraction for each output row; a failed check or lock timeout drops the row.

        A ``"quoted phrase"`` must appear as typed, and a session holding any
        ``-excluded`` term in its title or content is dropped before scoring; see
        :func:`split_query_operators` for which quotes and hyphens count.

        A query that starts with ``title:`` (see :func:`split_title_scope`) is
        scoped to titles: only sessions whose title matches its term qualify, and
        any text after the term is searched as above among them. With nothing after
        the term, :meth:`_search_titles` answers from titles alone. When that
        text holds only ``-exclusions``, the title matches are judged within the
        scan window like any other title-scoped query, and the ones whose title or
        content holds an excluded term are dropped, newest first. A bare
        ``title:`` names no title yet and matches nothing.

        *folders*, when given, keeps only the sessions filed in one of its folders
        (:class:`~kiro_crew.search_folder_scope.FolderScope`), and it is applied
        BEFORE the scan window is taken: the window then counts that folder's
        sessions alone, so an old session in the folder is still scored however
        many newer sessions other folders hold. A session with no folder never
        matches a scoped search.

        *window* N scores the N-th scan window past the newest one, W being the
        scan window, after the *folders* and ``title:`` narrowing above: sessions
        ``N * W`` to ``(N + 1) * W`` of that list, so every window reads at most W
        transcripts and together they score each session once.

        *visible_only* is for a caller that drops incognito and temporary rows
        from what it returns. It removes those sessions before any window is cut,
        so window N is visible sessions ``N * W`` to ``(N + 1) * W``, window 0
        included, and *start*, *searched* and *eligible* count visible sessions
        only: no visible session falls between two windows, and neither the rows
        nor the counts depend on how many private sessions the store holds.
        Without it (the owner's dashboard, which shows private rows) every window
        is positional over all sessions, private ones included, and the counts
        count every session, so window N's range follows on from window N - 1's
        with no session left between them. An app's ``title:`` counts (newest
        window only) still leave private sessions out.

        A *keys* search has no older window: judging ownership past window 0
        is the very read the window exists to bound. An older window reads
        without the content index (which covers the newest window), so it is
        slower than the newest window. It ranks by keyword only (the meaning
        index covers the newest window too) and prunes no shared memo, since
        those prunes keep what the newest window holds. A ``title:`` query with
        nothing after its term already read every title, so its older windows
        are empty.
        """
        if not query or limit <= 0 or not self._log._dir.exists():
            return []
        if window and keys is not None:
            # Before any *keys* membership test: an app's ownership check reads a
            # transcript per key, so an older window would judge every session.
            return SearchRows()
        title_filter: Callable[[str], bool] | None = None
        scope = split_title_scope(query)
        if scope is not None:
            if not scope.term:
                return []
            title_filter = on_shown_title(scope.title_filter())
            if not scope.rest:
                if window:
                    return SearchRows()
                return self._search_titles(title_filter, limit, keys, folders, visible_only)
            # The rest is the query from here on: it is what the content gate
            # and the snippet look for, and the term only narrows the window.
            query = scope.rest
        from kiro_crew import _schprobe

        probe_start = _schprobe.now()
        needles, phrase, adjacency_floor = parse_search_query(query)
        _schprobe.mark("s_parse", probe_start)
        _schprobe.count("needles", len(needles))
        if not needles and title_filter is not None:
            # Exclusions alone match nothing on their own, but under a title scope
            # they remove sessions from the title matches.
            needles = exclusion_needles(split_query_operators(query))
        if not needles:
            # Whitespace or exclusions alone: no needles to require, so nothing can match.
            # Returning [] keeps this from degenerating into "match everything",
            # and skips reading every session file to reach that conclusion.
            return []
        required = [n for n in needles if n.required]
        # True when the phrase carries more than the single needle does, so an
        # exact-phrase bonus is meaningful. Not a token-count test: dedup
        # collapses "a a" to one needle while its phrase is still two words, and
        # a single CJK term expands to several needles while the phrase is what
        # rewards its characters appearing together.
        multi = bool(required) and [n.text for n in required] != [phrase]
        gate = _MemoGate(needles, phrase, multi)
        # Pinned for the whole query: a memo full of other terms evicts those,
        # never the terms this query is reading and filling right now.
        snippet_group = repr(_snippet_tiers(needles, phrase))
        with (
            _pinned(self._count_memo, gate.memo_keys),
            _pinned(self._snippet_memo, [snippet_group]),
        ):
            return self._search_parsed(
                query,
                limit,
                keys,
                needles,
                phrase,
                adjacency_floor,
                gate,
                title_filter,
                snippets=snippets,
                by_meaning=by_meaning and not window,
                meaning_accept=meaning_accept,
                folders=folders,
                window_index=window,
                visible_only=visible_only,
            )

    def _search_titles(
        self,
        title_filter: Callable[[str], bool],
        limit: int,
        keys: Container[str] | None,
        folders: FolderScope | None = None,
        visible_only: bool = False,
    ) -> list[dict]:
        """A ``title:`` query with nothing after its term: match on titles alone.

        Reads no transcript: ``list_sessions`` already carries every title, so
        this skips the index shortlist, the content folds and the snippets a
        content search pays for. For the same reason it is not held to the scan
        window, so a known chat older than the newest ``_SEARCH_SCAN_WINDOW``
        sessions is still found by its name. Rows keep ``list_sessions`` order,
        newest first, and carry no snippet. *keys* restricts the rows exactly as
        in :meth:`_search_parsed`, re-judged under the lock for each output row,
        and *folders* narrows them to one folder subtree.
        """
        # An app caller's *keys* keep the direct scan, as app-scoped listings do.
        # Stateless cron runs are left out, as every other search leaves them.
        sessions = _searchable(
            (self._log.list_sessions if keys is not None else self._log.list_sessions_indexed)()
        )
        if folders is not None:
            sessions = folders.narrow(sessions, self._log._canonical_key)
        if visible_only:
            sessions = [m for m in sessions if not is_incognito_transcript(m.get("memory_mode"))]
        picked = [
            (meta, False)
            for meta in sessions
            # The title first: it is a string test, while an app caller's *keys*
            # judges ownership per key.
            if title_filter(meta.get("title") or "")
            and (keys is None or meta["key"] in keys)
            and _has_user_content(self._log, meta, indexed=keys is None)
        ]
        return self._result_rows(picked[:limit], keys, "")

    def _search_parsed(
        self,
        query: str,
        limit: int,
        keys: Container[str] | None,
        needles: list[SearchNeedle],
        phrase: str,
        adjacency_floor: bool,
        gate: "_MemoGate",
        title_filter: Callable[[str], bool] | None = None,
        *,
        snippets: bool | str = True,
        by_meaning: bool = True,
        meaning_accept: Callable[[dict], bool] | None = None,
        folders: FolderScope | None = None,
        window_index: int = 0,
        visible_only: bool = False,
    ) -> list[dict]:
        """The scoring and snippet half of :meth:`_search_sessions`.

        *title_filter*, when given (a ``title:`` query's term), makes the window
        the *window_index*-th scan-window count of sessions whose title it accepts, chosen
        from every session after the memo prune. Judging a title reads no
        transcript, so an older session that ``title:x`` finds is still searched
        for ``title:x more``, and the cap still bounds the transcripts scored.
        Like *keys*, it skips the content-memo prune, which must see every
        window session's row; the per-session cache prune still sees the usual
        window. What an older match adds to the caches and memos stays inside
        their byte budgets, and the next unrestricted search under pressure
        releases it.
        """
        multi = gate.multi
        # False for a title scope followed by exclusions alone: every surviving
        # session scores zero, and the rank tiebreak leaves them newest first.
        ranks_on_terms = any(not needle.excluded for needle in needles)
        now = _time.time()
        # (verbatim runs hit, score, -rank, meta, needs_snippet)
        scored: list[tuple[int, float, int, dict, bool]] = []
        lister = self._log.list_sessions if keys is not None else self._log.list_sessions_indexed
        sessions = _searchable(lister())
        scan_window = _facade_search_scan_window()
        start = window_index * scan_window
        # The unscoped newest window's keys: the window the chunk pass indexes, so
        # meaning coverage is judged over it, and the one the memo prunes keep.
        indexable = {m["key"] for m in sessions[:scan_window]}
        if not window_index:
            self._log._prune_search_memos(indexable)
        if folders is not None:
            # After the prune, which must see the unscoped window, and before the
            # window is cut, so the window counts this folder's sessions alone.
            sessions = folders.narrow(sessions, self._log._canonical_key)
        if visible_only:
            # After the prune, which must see the unscoped positional window, and
            # before any window is cut: every window is then a slice of the visible
            # sessions alone, so no visible session falls between two windows and
            # nothing a caller sees depends on how many private sessions there are.
            sessions = [m for m in sessions if not is_incognito_transcript(m.get("memory_mode"))]
        # How much of the store the query could reach, for the results' note: a
        # count over the very list the windows slice, so window N's range follows
        # on from window N - 1's with no session left between them. A caller that
        # drops incognito and temporary rows passes *visible_only*, so the list
        # holds visible sessions alone and the counts reveal no private session;
        # without it the caller is the owner, who sees private rows anyway.
        # Unknown (0) for *keys* alone: judging ownership past the window is the
        # very read the window exists to bound.
        eligible = len(sessions) if keys is None else 0
        if title_filter is not None:
            sessions = [m for m in sessions if title_filter(m.get("title") or "")]
            if keys is not None:
                sessions = [m for m in sessions if m["key"] in keys]
                # Counts of an app's title matches name a topic, so they leave
                # out incognito and temporary sessions, which it may not see.
                eligible = _visible_count(sessions)
            else:
                eligible = len(sessions)
        window = sessions[start : start + scan_window]
        if keys is not None and title_filter is None:
            # After the prune, which must see the whole window: the memos are
            # shared with every unrestricted search. Only the newest window gets
            # here: a *keys* search of an older one returned before any read.
            window = [m for m in window if m["key"] in keys]
        searched = min(eligible, start + scan_window)
        from kiro_crew import _schprobe

        _schprobe.count("window_in", len(window))
        probe_start = _schprobe.now()
        # A never-used session still counts as searched, but is neither a hit nor a weight.
        window = [
            meta for meta in window if _has_user_content(self._log, meta, indexed=keys is None)
        ]
        _schprobe.mark("s_has_content", probe_start)
        _schprobe.count("window", len(window))
        probe_start = _schprobe.now()
        # Each title is folded once per search, for the shortlist and the loop below.
        folded_titles = [shown_title_folded(meta.get("title")) for meta in window]
        # The content index covers the newest window, so it vouches for no session of
        # an older one: asking it would cost a stat per session for nothing.
        allowed, rowids, postings = (
            (None, {}, None)
            if window_index
            else self._index_shortlist(window, needles, folded_titles)
        )
        _schprobe.mark("s_shortlist_all", probe_start)
        _schprobe.count("vouched", len(rowids))
        _schprobe.count("allowed", -1 if allowed is None else len(allowed))
        probe_start = _schprobe.now()
        self._release_vouched_texts(rowids)
        if keys is None and title_filter is None and folders is None and not window_index:
            # Only an unrestricted search of the newest window sees every live
            # session's row; one restricted by *keys*, a title or a folder, or one
            # of an older window, would prune entries other callers still reach.
            self._prune_content_memos(rowids)
        needle_keys = gate.needle_keys
        phrase_key = gate.phrase_key
        # Each needle is weighted by how few visible sessions hold it; see
        # history_search_rank for why only exactly answered needles are counted.
        weights = WordWeights(needles, postings, SessionSearchIndex.answers_presence_exactly)
        # (rank, meta, title_folded, doc_chars, (content, title) hits per needle,
        #  phrase hits in content)
        candidates: list[tuple[int, dict, str, int, list[tuple[int, int]], int]] = []
        for rank, meta in enumerate(window):
            key = meta["key"]
            visible = not is_incognito_transcript(meta.get("memory_mode"))
            title_folded = folded_titles[rank]
            vouched = weights.has_postings and key in rowids
            if allowed is not None and key not in allowed:
                # The index vouches for this session's current text and proved it
                # cannot satisfy the gate, so it is skipped without the read and
                # per-line parse that dominate a scan. This is the speedup; every
                # line below is the unchanged exact evaluation, run on far fewer
                # sessions.
                if visible:
                    weights.add_indexed(key, title_folded, rowids[key].doc_chars)
                continue
            content = _ContentCounts(self, key, rowids, gate, title_folded)
            hits: list[tuple[int, int]] = []
            disqualified = False
            for needle, needle_key in zip(needles, needle_keys):
                in_content = content.count(needle, needle_key)
                in_title = count_needle(needle, title_folded)
                if needle.excluded and (in_content or in_title):
                    disqualified = True
                    break
                if needle.required and not in_content and not in_title:
                    # AND semantics: one absent required needle disqualifies the
                    # session, so stop counting the rest.
                    disqualified = True
                    break
                hits.append((in_content, in_title))
            if visible and vouched:
                weights.add_indexed(key, title_folded, content.doc_chars)
            elif visible:
                weights.add_scanned(
                    title_folded,
                    content.doc_chars,
                    lambda pos: (
                        hits[pos][0]
                        if pos < len(hits)
                        else content.count(needles[pos], needle_keys[pos])
                    ),
                )
            if disqualified:
                continue
            phrase_hits = content.count_phrase(phrase, phrase_key) if multi else 0
            candidates.append((rank, meta, title_folded, content.doc_chars, hits, phrase_hits))
        _schprobe.mark("s_gate_loop", probe_start)
        _schprobe.count("candidates", len(candidates))
        probe_start = _schprobe.now()
        mean_doc_chars = weights.mean_doc_chars
        idf = weights.idf()
        for rank, meta, title_folded, doc_chars, hits, phrase_hits in candidates:
            length_norm = math.sqrt(1 + doc_chars / 1024)
            content_hits = 0.0
            saturated_hits = 0.0
            title_hits = 0.0
            adjacency_hits = 0
            verbatim_runs = 0
            for pos, (in_content, in_title) in enumerate(hits):
                needle = needles[pos]
                if needle.verbatim:
                    # Ranks by the sort key below, not by score: its repeats
                    # already score through the words it is made of.
                    verbatim_runs += bool(in_content or in_title)
                    continue
                if needle.adjacency:
                    adjacency_hits += in_content + in_title
                if needle.saturate_body:
                    # A short substring's body frequency is mostly
                    # incidental text. Saturate the length-NORMALIZED count (hit
                    # density), so order among body-only matches is kept
                    # (1 < 10 < 1000 hits at equal length; one stray hit in a
                    # long transcript still loses to one in a short one) while
                    # thousands of digit hits cannot outrank a title. Kept
                    # apart from content_hits: it is already normalized, and
                    # dividing it again would compound the two penalties.
                    saturated_hits += math.log1p(in_content / length_norm) * needle.weight
                else:
                    content_hits += (
                        saturated_frequency(in_content, doc_chars, mean_doc_chars)
                        * needle.weight
                        * idf[pos]
                    )
                title_hits += in_title * needle.weight * idf[pos]
            if ranks_on_terms and not (content_hits or saturated_hits or title_hits):
                continue
            if adjacency_floor and not adjacency_hits:
                # Adjacency floor: a CJK query whose characters ALL appear but
                # never once adjacently (no bigram hit anywhere) is a character
                # scatter, not a word hit. Individual han/kana characters are
                # common enough that ranking alone cannot keep such noise off a
                # result page whose real hits number fewer than *limit* — so
                # scatter-only sessions are excluded, not merely down-ranked. A
                # document containing the query's words apart still qualifies:
                # each word is itself a bigram hit. The parse WAIVES the floor
                # (adjacency_floor=False) when its bigram set was truncated —
                # judging "no adjacency anywhere" against a partial set would
                # hide long-query matches — and when a required dictionary word
                # of 2+ characters already proves adjacency (see
                # parse_search_query).
                continue
            if multi:
                # Reward the words appearing together, in order, as typed.
                content_hits += (
                    saturated_frequency(phrase_hits, doc_chars, mean_doc_chars) * _PHRASE_BOOST
                )
                title_hits += title_folded.count(phrase) * _PHRASE_BOOST
            score = title_hits * _TITLE_BOOST + content_hits + saturated_hits
            # Recency boost: multiplicative and bounded to (1.0, 2.5], so a
            # fresh session with comparable relevance outranks a stale one, but
            # an old session with a decisively better match still wins — the
            # boost can at most double a score, never zero one out. Halves its
            # extra weight every _RECENCY_HALF_WEIGHT_DAYS of age.
            age_days = max(0.0, now - meta.get("modified", 0.0)) / 86400
            score *= 1.0 + _RECENCY_MAX_BOOST / (1.0 + age_days / _RECENCY_HALF_WEIGHT_DAYS)
            # Verbatim runs first: a session holding more of the query's split
            # runs exactly as typed outranks every session holding fewer, at any
            # score. Zero for every query with no dictionary split, so their
            # order is the score order it always was. Negate rank so a smaller
            # (newer) rank wins ties after the descending sort.
            scored.append((verbatim_runs, score, -rank, meta, (content_hits or saturated_hits) > 0))
        scored.sort(reverse=True)
        _schprobe.mark("s_rank", probe_start)
        probe_start = _schprobe.now()

        # Snippets are attached AFTER the sort+slice, so the cost is proportional
        # to the rows actually returned rather than to every session that
        # matched. A snippet cannot come from the folded cache (it needs the
        # original text, so offsets line up), so building one per match put a
        # full re-read back on the hot path — dominating the query once the fold
        # itself was memoized.
        picked = [
            (meta, needs_snippet and snippets) for _v, _s, _r, meta, needs_snippet in scored[:limit]
        ]
        if by_meaning and title_filter is None:
            from kiro_crew.history_vectors_search import meaning_route

            meaning = meaning_route(
                self,
                query,
                needles,
                window,
                scored,
                limit,
                meaning_accept,
                rowids,
                indexable=indexable,
            )
            if meaning is not None:
                routed, semantic = meaning
                needs = {meta["key"]: needs_snippet for *_rest, meta, needs_snippet in scored}
                return SearchRows(
                    self._result_rows(
                        [
                            (r.meta, r.hit is None and needs.get(r.meta["key"], False) and snippets)
                            for r in routed
                        ],
                        keys,
                        query,
                        routed={r.meta["key"]: r for r in routed},
                    ),
                    searched=searched,
                    eligible=eligible,
                    semantic=semantic if keys is None else None,
                    start=start,
                    size=scan_window,
                )
        _schprobe.mark("s_meaning", probe_start)
        probe_start = _schprobe.now()
        result_rows = self._result_rows(picked, keys, query)
        _schprobe.mark("s_result_rows", probe_start)
        return SearchRows(
            result_rows,
            searched=searched,
            eligible=eligible,
            start=start,
            size=scan_window,
        )

    def _result_rows(
        self,
        picked: Sequence[tuple[dict, bool | str]],
        keys: Container[str] | None,
        query: str,
        *,
        routed: "dict[str, Routed] | None" = None,
    ) -> list[dict]:
        """The output rows for ranked *picked* ``(meta, needs_snippet)`` pairs.

        A row flagged for a snippet gets the excerpt of *query* from its transcript.
        With *keys*, each row is re-judged under its transcript lock first.

        With *routed* (the meaning leg answered), every row carries ``match``, and a
        row the vector leg found carries its chunk as the snippet, read under the
        transcript lock through the derivation guard: a session whose privacy now
        refuses the read is dropped, as the chunk pass drops it.
        """
        if routed is not None:
            from kiro_crew.history_vectors_search import meaning_snippet
        out: list[dict] = []
        for meta, needs_snippet in picked:
            entry = routed.get(meta["key"]) if routed is not None else None
            ranked = meta
            if keys is not None:
                # Scoring-time folds may race ownership and affect ranking/inclusion
                # only; the lock-held re-judge keeps foreign rows/snippets out of output.
                try:
                    with self._log._locked(meta["key"]):
                        if meta["key"] not in keys:
                            continue
                        # The scored title/count may predate the owned incarnation.
                        current = self._log.list_sessions(keys=(meta["key"],))
                        if not current:
                            continue
                        meta = current[0]
                        if entry is not None and entry.hit is not None:
                            snippet = meaning_snippet(self._log, meta["key"], entry.hit)
                            if snippet is None:
                                continue
                        else:
                            snippet = (
                                self._log._content_snippet(meta["key"], query)
                                if needs_snippet
                                else ""
                            )
                except _history_lock_timeout():
                    continue
            elif entry is not None and entry.hit is not None:
                snippet = meaning_snippet(self._log, meta["key"], entry.hit)
                if snippet is None:
                    continue
            else:
                read = needs_snippet and needs_snippet != EXCERPT_LATER
                snippet = self._log._content_snippet(meta["key"], query) if read else ""
            if needs_snippet == EXCERPT_LATER:
                snippet = WITHHELD
            elif snippet and rules_added() and not same_chat(self._log, ranked):
                snippet = WITHHELD
            if entry is None:
                out.append({**meta, "snippet": snippet} if snippet else meta)
                continue
            row = {**meta, "match": entry.match}
            if snippet:
                row["snippet"] = snippet
            out.append(row)
        return out

    def index_session(self, key: str) -> bool:
        """Index *key*'s current text, returning ``True`` when a row was written.

        See :func:`kiro_crew.history_index_hold.index_session`: the read and the
        row's derivation take no lock, the write takes it.
        """
        # Imported here: only the index worker indexes, and the MCP servers that
        # load this module for search never need it.
        from kiro_crew.history_index_hold import index_session

        return index_session(self, key)

    def backfill_index(self, *, budget_secs: float = 5.0) -> dict[str, int]:
        """Index window sessions no row vouches for, within *budget_secs*.

        Returns counts so a caller can decide whether to run again soon. The
        budget is wall-clock and checked between sessions, so one very large
        session can overrun it — bounding that would mean abandoning a session
        half-indexed, and a row that describes half a file is exactly the kind of
        lie this design refuses to store.

        A session whose file changed within the last ``_INDEX_QUIET_WINDOW_SECS``
        is deferred, not indexed: it is still being written, and indexing it now
        buys a row the next turn invalidates. Deferred sessions are reported in
        their own ``deferred`` count, NOT in ``remaining`` — the caller's pass
        cadence keys on ``remaining``, and a deferral cannot be serviced by
        coming straight back, only by waiting out the window. They are picked up
        by the caller's idle-paced passes once quiet.

        Rows for sessions that have left the search window are dropped in the
        same pass. They are unreachable by search (the window is the only thing
        scored) so keeping them would grow the index without bound while
        answering nothing. A folder that could not be listed proves no session
        gone, so that pass drops nothing.
        """
        index = self.search_index
        if not index.available:
            return {"indexed": 0, "dropped": 0, "remaining": 0, "deferred": 0}
        window, listed = self._index_pass_window()
        window_keys = {meta["key"] for meta in window}
        stats: dict[str, os.stat_result] = {}
        for meta in window:
            try:
                stats[meta["key"]] = self._log._path(meta["key"]).stat()
            except OSError:
                continue
        fresh = index.fresh_keys(stats)
        quiet_cutoff_ns = _time.time_ns() - int(_INDEX_QUIET_WINDOW_SECS * 1e9)
        pending: list[str] = []
        deferred = 0
        for meta in window:
            key = meta["key"]
            if key in fresh:
                continue
            st = stats.get(key)
            if st is not None and st.st_mtime_ns > quiet_cutoff_ns:
                deferred += 1
                continue
            pending.append(key)
        departed = index.indexed_keys() - window_keys if listed else set()
        index.drop(departed)
        deadline = _time.monotonic() + budget_secs
        indexed = 0
        for key in pending:
            if _time.monotonic() > deadline:
                break
            if self.index_session(key):
                indexed += 1
        return {
            "indexed": indexed,
            "dropped": len(departed),
            "remaining": len(pending) - indexed,
            "deferred": deferred,
        }

    def _index_shortlist(
        self, window: list[dict], needles: list[SearchNeedle], folded: list[str] | None = None
    ) -> tuple[set[str] | None, "dict[str, IndexRow]", dict[int, set[str]] | None]:
        """Narrow *window* to the sessions that could satisfy the gate.

        Returns ``(allowed, rowids, postings)``. ``allowed`` is ``None`` when the
        index cannot narrow this query — no needle was long enough to look up, or
        the index is unavailable — in which case the caller scores every session
        exactly as it always did. ``rowids`` addresses the folded text of the
        sessions the index vouches for. ``postings`` maps each looked-up needle's
        position to the indexed sessions whose content holds it, from the same
        snapshot, or is ``None`` when nothing was looked up.

        Three unions make ``allowed`` a provable SUPERSET of the true hit set,
        and all three are load-bearing:

        * per NEEDLE, not per query, because the gate is satisfied field-wise —
          one needle may be found in the title while another is found in the
          content, so intersecting pre-combined content answers would drop that
          session;
        * a needle found in a session's TITLE is satisfied there, and titles are
          not indexed (they are already in memory from ``list_sessions``);
        * a session the index does not vouch for — never indexed, or its file has
          moved on — stays in play unconditionally, because no row describes its
          current text.
        """
        from kiro_crew import _schprobe

        probe_start = _schprobe.now()
        index = self.search_index
        if not index.available:
            _schprobe.count("index_unavailable")
            return (None, {}, None)
        index._ensure_open()
        _schprobe.mark("s_index_open", probe_start)
        probe_start = _schprobe.now()
        stats: dict[str, os.stat_result] = {}
        for meta in window:
            try:
                stats[meta["key"]] = self._stat_key(meta["key"])
            except OSError:
                continue
        _schprobe.mark("s_stats", probe_start)
        probe_start = _schprobe.now()
        # One snapshot for both answers: read separately, a row dropped by the
        # backfill between them leaves its session vouched-for AND out of every
        # candidate set, which silently loses a hit the scan path would return.
        rowids, per_needle = index.shortlist(stats, needles)
        _schprobe.mark("s_index_shortlist", probe_start)
        _schprobe.count("index_fresh_rows", len(rowids))
        _schprobe.count("needles_looked_up", -1 if per_needle is None else len(per_needle))
        # Then re-stamp. The stats above were taken BEFORE the snapshot, so on their
        # own they can vouch for a row whose file has since grown -- not as a race,
        # but as an ordering error: the vouch would rest on an observation older than
        # the index read it certifies, and the session's superseded text would decide
        # whether it matches. Re-stating after the snapshot makes a vouch mean "as of
        # a moment no earlier than this read", which is the guarantee the scan path
        # gives by stat'ing and then folding. A key that moved is dropped here and
        # picked up by ``unvouched`` below, so it is scanned rather than skipped.
        for key in list(rowids):
            before = stats.get(key)
            try:
                after = self._stat_key(key)
            except OSError:
                del rowids[key]
                continue
            if (
                before is None
                or after.st_mtime_ns != before.st_mtime_ns
                or after.st_size != before.st_size
                or after.st_dev != before.st_dev
                or after.st_ino != before.st_ino
            ):
                del rowids[key]
        if per_needle is None:
            return (None, rowids, None)
        unvouched = {meta["key"] for meta in window} - set(rowids)
        allowed: set[str] | None = None
        # The fold does not depend on the needle, so it is done once for the whole query
        # (or by the caller: *folded* holds one fold per *window* row, in order).
        if folded is None:
            folded = [shown_title_folded(meta.get("title")) for meta in window]
        folded_titles = list(zip((meta["key"] for meta in window), folded, strict=True))
        for pos, content_keys in per_needle.items():
            needle = needles[pos]
            in_title = {key for key, title in folded_titles if count_needle(needle, title)}
            satisfied = content_keys | in_title | unvouched
            allowed = satisfied if allowed is None else (allowed & satisfied)
        return (allowed, rowids, per_needle)

    def _stat_key(self, key: str) -> os.stat_result:
        """``self._log._path(key).stat()`` without building a ``Path`` per call.

        A key that is already a safe file name names ``<dir>/<key>.jsonl``
        whenever that file exists, which is the only case ``_path`` returns it
        without its legacy fallback; any failure defers to ``_path``, which
        owns that fallback.
        """
        from kiro_crew import history as history_facade

        if history_facade._safe_key(key) == key:
            try:
                return os.stat(os.path.join(self._log._dir, key + ".jsonl"))
            except OSError:
                pass
        return self._log._path(key).stat()

    def _folded_for(self, key: str, rowids: "dict[str, IndexRow]") -> tuple[int, str]:
        """Folded text for *key*, from the index when it vouches for the file.

        One index read replaces a whole-file read plus a ``json.loads`` per line —
        the ~85% of a scan that measured as pure overhead, since the bytes parsed
        are dominated by the ``meta`` blob that carries no searchable text. It
        also keeps the in-memory fold memo and its byte budget out of the picture
        for indexed sessions, so a warm query stops growing RSS with the corpus.

        Falls back to :meth:`_folded_content` — the original path, memo and all —
        whenever the row is missing, unreadable, or belongs to a different
        session, so a degraded or recycled index costs speed and never results.
        """
        from kiro_crew import _schprobe

        row = rowids.get(key)
        if row is not None:
            probe_start = _schprobe.now()
            doc = self.search_index.document(row.rowid, key)
            _schprobe.mark("s_doc_index", probe_start)
            if doc is not None:
                _schprobe.count("doc_from_index")
                _schprobe.count("doc_index_chars", len(doc[1]))
                return doc
        _schprobe.count("doc_from_file")
        probe_start = _schprobe.now()
        try:
            return self._log._folded_content(key)
        finally:
            _schprobe.mark("s_doc_file", probe_start)

    def _folded_content(self, key: str) -> tuple[int, str]:
        """Return ``(doc_chars, casefolded_content)`` for *key*, memoized by
        cache identity plus invalidation generation.

        ``doc_chars`` counts the ORIGINAL (unfolded) characters, because it
        feeds the length normalizer in :meth:`search_sessions` and folding can
        change a string's length (``ß`` -> ``ss``).

        The folded blob joins the messages' string ``content`` fields in file
        order with ``FOLD_SEPARATOR``. A user cannot type that character, so it
        prevents a match spanning two messages while still allowing one
        ``count`` call over the whole session instead of one per message. It is
        deliberately not ``\\x00``, which additionally ends the string for
        SQLite's tokenizers — see the constant for what that cost.

        Returns ``(0, "")`` for a missing/unreadable file or a session with no
        textual content. A read failure is deliberately NOT cached — see below.
        """
        path = self._log._path(key)
        try:
            identity = self._log._cache_identity(path.stat())
        except OSError:
            self._log._folded_cache.pop(key, None)
            self._log._snippet_cache.pop(key, None)
            return (0, "")
        cached = self._log._folded_cache.get(key)
        # The hit wants the LATEST generation (a moved counter means a write
        # landed, so a miss is the correct answer), so it is read at check
        # time rather than snapshotted earlier — matching ``_snippet_texts``.
        if cached and cached[0] == identity and cached[1] == self._log._cache_gen(key):
            return (cached[2], cached[3])
        # Cold: serialize against this key's writers for the whole
        # stat -> read -> store sequence.
        #
        # The cache identity catches normal atomic housekeeping rewrites even
        # when they restore the pre-write mtime. The generation protects this
        # fill window too: a local writer can invalidate while a cache miss is
        # being built, so the store must not publish under its older generation.
        #
        # ``_file_lock`` is the same process-wide, path-keyed RLock every writer
        # takes first in ``_locked`` — shared across every ``ConversationLog``
        # instance over this file — so holding it here orders this fold against
        # append / rewrite / metadata edits for this key, whichever instance
        # performs them. It is acquired ONLY on the miss path: a warm search
        # never contends, and two threads racing the same cold key fold once
        # (the re-check below). What the lock CANNOT fix is invalidation reach:
        # a writer's ``_invalidate_cache`` pops only its own instance's caches,
        # so an entry already sitting warm in THIS instance survives a rewrite
        # performed through a different instance. That
        # is why entries carry the generation and the warm-hit checks above and
        # below require it to match.
        with self._log._file_lock(key):
            # Snapshot the fill baseline under the lock and BEFORE the stat.
            # An unmoved generation proves the stat → read → publish window
            # stayed write-free for this process. A writer that ran
            # between the lock-free probe and the acquire already bumped the
            # counter, and the fold below is ordered AFTER it, so its result is
            # current for this newer generation.
            gen = self._log._cache_gen(key)
            try:
                identity = self._log._cache_identity(path.stat())
            except OSError:
                self._log._folded_cache.pop(key, None)
                self._log._snippet_cache.pop(key, None)
                return (0, "")
            cached = self._log._folded_cache.get(key)
            if cached and cached[0] == identity and cached[1] == self._log._cache_gen(key):
                return (cached[2], cached[3])
            built = self._log._build_folded(key, identity, gen)
            if built is None:
                # The read failed rather than finding no content. Caching that
                # would be keyed by an mtime the file still has, so a session
                # made transiently unopenable (fd exhaustion, or a Windows
                # indexer / AV holding a just-written file — the same window
                # ``_METADATA_READ_ATTEMPTS`` exists for) would stay
                # unsearchable until something wrote to it again. Fail open:
                # report empty for this query and retry on the next one.
                return (0, "")
            self._log._publish_if_current(
                self._log._folded_cache, key, (identity, gen, built[0], built[1]), key=key, gen=gen
            )
            return built

    def _prune_content_memos(self, rowids: "dict[str, IndexRow]") -> None:
        """Free count and snippet entries whose content no window session has.

        Only runs for a memo whose budget is binding (it refused or evicted since
        the last prune), like :meth:`_prune_search_memos`. *rowids* holds every
        window session the index vouches for, so a digest absent from it belongs
        to text that has changed or left the window, and no search can ask for
        it again until that exact text returns.
        """
        live: _LiveDigests | None = None
        for memo in (self._count_memo, self._snippet_memo):
            if memo is not None and memo.refused_since_prune():
                if live is None:
                    live = _LiveDigests({row.digest for row in rowids.values()})
                memo.retain(live)

    def _release_vouched_texts(self, rowids: "dict[str, IndexRow]") -> None:
        """Free the fold and snippet entries of sessions the index now vouches for.

        A session folds into these caches only while no index row matches its
        file: before the indexer reached it, or while it is being written. Once
        a row matches, scoring, snippets and the meaning route's literal check
        read the index instead (``_folded_for``), so the entry
        is never read again, yet it stays in the window and the prune keeps it.
        Left there it holds its budget for the life of the process, and because
        the caches refuse admission when full, the next session written to is
        the one that cannot be cached.
        """
        if rowids:
            self._log._folded_cache.drop(rowids)
            self._log._snippet_cache.drop(rowids)

    def _prune_search_memos(self, live_keys: set[str]) -> None:
        """Free budget held by sessions that have left the scan window.

        Only runs for a memo that is currently refusing admissions, so an
        uncontended cache never pays the scan. Entries outside *live_keys* are
        unreachable by any future unrestricted search (it walks only the
        ``_SEARCH_SCAN_WINDOW`` most recent sessions), so dropping them cannot
        cost it a hit — which is what makes this safe where an LRU eviction would
        not be. A ``title:`` or folder-scoped search reaches past that window; the
        entries it adds there go on the next prune, by design.

        Called before the walk, so a refusal raised *during* a walk is released
        on the NEXT query rather than that one: the prune needs the scan window,
        which the walk computes. The lag is one query (~20 ms for a keystroke
        caller) and self-clearing; what it prevents is budget staying pinned by
        aged-out sessions for the life of the process.
        """
        for cache in (self._log._folded_cache, self._log._snippet_cache):
            if cache.refused_since_prune():
                cache.retain(live_keys)

    def _build_folded(
        self,
        key: str,
        identity: tuple[int, int, int, int],
        gen: int,
    ) -> tuple[int, str] | None:
        """Parse *key* and fold its content — the cache-miss half of
        :meth:`_folded_content`.

        Returns ``None`` when the file could not be read, which the caller must
        distinguish from ``(0, "")`` (a session with no textual content): the
        former must not be cached.

        Reads the file via :meth:`_iter_message_texts` rather than going through
        :meth:`_read_messages`, for two reasons.

        Memory: that method memoizes the PARSED message dicts, and a search
        touches every session in the scan window, so routing the fold through it
        pins the whole corpus's parsed form in gateway RSS as a side effect of
        searching. On a 136 MB / 125-session corpus that is ~330 MB of parsed
        dicts versus ~37 MB for the folded strings this actually needs.

        Correctness: ``_msg_cache`` is filled by callers that do not hold this
        key's write lock. Reading the file makes the fold a function of the file
        alone, rather than coupling it to another cache's fill timing.

        The caller holds ``_file_lock``, which orders this read against writers
        in THIS process — the lock table is class-level and path-keyed, so that
        includes writers using other ``ConversationLog`` instances. A writer in
        another process holds only the cross-process flock, so it can still
        interleave. The cache identity catches the normal atomic rewrite even
        when it restores mtime; the process-local generation covers writers
        through another in-process instance. *gen* is the invalidation-generation
        snapshot the caller took alongside its stat; the snippet store below
        publishes under it and records it in the entry.

        Separated from :meth:`_folded_content` so the memoization is observable:
        a caller (or a test) can count how often the expensive fold actually
        runs, independent of how many queries were served.
        """
        texts: list[str] = []
        from kiro_crew import _schprobe

        _schprobe.count("files_folded")
        try:
            size = os.path.getsize(self._log._path(key))
        except OSError:
            size = 0
        _schprobe.count("files_folded_bytes", size)
        try:
            texts = list(self._log._iter_message_texts(key))
        except OSError:
            return None
        if not texts:
            return (0, "")
        # Hand the same list to the snippet memo. The caller has already stat'ed
        # under ``_file_lock`` and passes that identity and its generation
        # snapshot, so both memos are keyed by one observation of the file and
        # cannot disagree about which revision they hold. Storing here is why
        # the second corpus costs no extra read. The publish guard here is
        # generation-stamp hygiene: the lock already orders this store against
        # in-process writers, so its job is refusing to stamp an entry with an
        # already-superseded generation — the recorded generation is what the
        # warm-hit checks compare against.
        self._log._publish_if_current(
            self._log._snippet_cache, key, (identity, gen, texts), key=key, gen=gen
        )
        return (sum(len(t) for t in texts), fold_texts(texts))

    def _iter_message_texts(
        self, key: str, *, roles: AbstractSet[str] | None = None, raw: bool = False
    ) -> Iterator[str]:
        """Yield each message's non-empty string ``content`` in *key*'s files, redacted unless *raw*.

        One definition of "what counts as searchable text in a session file",
        shared by the fold and the snippet so their skip rules cannot drift apart
        as the on-disk format evolves. Yields the ``rotate`` archive segments'
        texts (:func:`~kiro_crew.history_archive_text.iter_rotated_texts`), then
        the live file's, in file order; skips blank lines,
        unparseable lines, non-object lines, the metadata header, a host-sandbox
        refusal row and a live row whose ``row_identity`` the archive yielded, so
        a row an interrupted rotation left in both is counted once. With *roles*,
        a row whose ``role`` is not in it is skipped too: the meaning leg reads
        only what ``search_chat_history`` may show. What a later row carries of a
        text is part of that text (``history_late_results.oldest_first``).

        A generator rather than a list so a caller can stop early — closing it
        closes the file — which is what lets :meth:`_content_snippet` read only as
        far as its first match. Propagates ``OSError``: callers distinguish "could
        not read" from "no text", and that distinction is load-bearing (a read
        failure must not be cached).
        """
        # A host-sandbox refusal row is the host owner's runbook, which a search
        # excerpt would hand any reader without the row's type to redact by.
        from kiro_crew.dashboard.host_sandbox_refusal import is_refusal_row

        # The size-rotated head first: it is older than every row the live file
        # still holds, and the chat's own paging corpus serves it too.
        archived: set[str | bytes] = set()
        for identity, text in iter_rotated_texts(self._log._dir, key, roles=roles):
            archived.add(identity)
            yield text if raw else shown_text(text)
        path = self._log._path(key)
        with open(path, "rb") as handle:
            line, data = "", {}

            def rows() -> Iterator[dict]:
                nonlocal line, data
                for line in bounded_records(handle, path, label="history_search"):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except (ValueError, RecursionError):  # past the nesting limit
                        continue
                    if isinstance(data, dict) and data.get("_type") != "metadata":
                        yield data

            for row in oldest_first(rows(), handle, path):
                if is_refusal_row(row):
                    continue
                if roles is not None and str(row.get("role", "")).lower() not in roles:
                    continue
                content = row.get("content")
                if isinstance(content, str) and content:
                    if archived and row_identity(data, line) in archived:
                        # A rotation that stopped before its live rewrite left
                        # this row in the archive too, which already yielded it.
                        continue
                    # Search folds, indexes, ranks and excerpts the redacted
                    # text the results show, never the text before it.
                    yield content if raw else shown_text(content)

    #: Characters of context kept before / after a snippet's match.
    _SNIPPET_LEAD = 40
    _SNIPPET_TRAIL = 100
    #: Hard cap on a returned snippet.
    _SNIPPET_MAX = 200

    def _snippet_texts(self, key: str) -> Iterator[str]:
        """Yield *key*'s message texts for snippet extraction, memo first.

        Prefers ``_snippet_cache`` — filled by :meth:`_build_folded` from the same
        read that produced the fold — and falls back to re-reading the file.

        The memo is validated against the file's current cache identity AND the current
        invalidation generation (:meth:`_cache_gen`), so it degrades to the
        file read rather than serving a stale snippet. The generation clause
        covers a rewrite through a different in-process ``ConversationLog``
        instance (its ``_invalidate_cache`` pops only its own instance's caches).
        Both checks are cheap relative to the parse they avoid, and unlike the
        fold this path does NOT need ``_file_lock``: a snippet is display-only,
        so a racing rewrite can produce at most one stale preview line. The fold
        — which decides whether a row appears at all — keeps the lock.

        Falls back for four reasons, all of which must stay non-fatal: the entry
        was refused admission by the byte budget, the fold cached ``(0, "")`` for
        a session with no text and so stored nothing, the file changed since
        the fold, or the entry's generation was superseded by a write.
        Propagates ``OSError`` from the fallback read, which
        :meth:`_content_snippet` already treats as "no snippet".
        """
        cached = self._log._snippet_cache.get(key)
        if cached is not None:
            try:
                identity_now = self._log._cache_identity(self._stat_key(key))
                if cached[0] == identity_now and cached[1] == self._log._cache_gen(key):
                    return iter(cached[2])
            except OSError:
                # Let the fallback read raise the OSError the caller handles,
                # rather than deciding here what a vanished file means.
                pass
        # The index holds the same texts the memo would have, for every session
        # it vouches for — and unlike the memo it is not rationed by a byte
        # budget, so it answers for the whole window rather than the first ~80
        # sessions. This is where the last of the per-query file reads goes:
        # snippets are built for the returned rows only, and taking one from the
        # file costs a whole-transcript read and parse: 858 ms of a 947 ms query
        # once matching itself is indexed. Freshness is re-checked
        # inside ``iter_raw_texts`` against this stat, so a file that moved on since
        # the scoring pass falls through to the read below.
        if self._index is not None and self._index.available:
            try:
                st = self._stat_key(key)
            except OSError:
                st = None
            if st is not None:
                texts = self._index.iter_raw_texts(key, st)
                if texts is not None:
                    return self._texts_or_file(key, texts)
        return self._log._iter_message_texts(key)

    def _texts_or_file(self, key: str, texts: Iterator[str]) -> Iterator[str]:
        """Yield *texts*, continuing from the transcript if a stored chunk is unreadable."""
        served = 0
        try:
            for text in texts:
                served += 1
                yield text
            return
        except ChunkDecodeError:
            pass
        yield from itertools.islice(self._log._iter_message_texts(key), served, None)

    def _content_snippet(self, key: str, query: str) -> str:
        """Return a match-centered window of *key*'s content around *query*.

        Streams the file and stops at the FIRST matching message, so a query that
        hits early reads only as far as the hit — rather than parsing the whole
        transcript, which on the largest sessions dominated the query. Sharing
        :meth:`_iter_message_texts` with the fold (instead of reading the file
        directly) also keeps search from pinning a parsed transcript in
        ``_msg_cache`` for every row it returns, and keeps the two halves of a
        query agreeing on what counts as searchable text.

        The window is confined to the matching message, which keeps a snippet from
        reading as one sentence when it actually spans two — consistent with
        :meth:`_folded_content`, where the
        :data:`~kiro_crew.history_index.FOLD_SEPARATOR` join stops a match from
        bridging messages in the first place.

        Display-only and best effort: :func:`fold_text` is used for the search so it
        agrees with the hit detection in :meth:`search_sessions` (``.lower()``
        misses matches ``casefold`` finds, e.g. ``ß`` / ``İ``, which would yield
        an empty snippet despite a nonzero hit count), but folding can change a
        string's length (the window start is mapped back to its source character, its
        end may be off by a character or two).

        For a multi-word query the exact phrase is tried first and each needle
        is tried as a fallback (via :func:`snippet_needle_tiers`, highest-signal
        first), mirroring :meth:`search_sessions`' AND-over-needles matching —
        otherwise every session that matched on scattered words would come back
        with no snippet at all. Within a tier needles are tried per message, so
        the first MESSAGE containing any of them wins rather than the best
        needle overall; that preserves the streaming early-exit above. A query
        with more than one tier reads on past a lower-tier hit until a message
        holds a top-tier needle: the phrase, a verbatim run or a longer word. So
        a lone character, or a two-letter ASCII term inside an unrelated word, in
        an early message cannot take the snippet from the query's real words
        later on. A query whose terms are all that short stays one tier.

        Returns ``''`` when no needle is locatable in any single message, or
        when the file cannot be read (display-only — never raises at the caller).

        For a session the index vouches for, the result is memoized under the
        row's content digest, and a memoized snippet is built only from the
        stored text that the same read confirms still carries that digest.
        """
        tiers = snippet_needle_tiers(query)
        if not tiers:
            return ""
        memo = self._snippet_memo
        index = self._index
        if rules_added():
            return installed_snippet(self._log, key, tiers)
        if memo is None or index is None or not index.available:
            return self._build_snippet(key, tiers)
        try:
            st = self._stat_key(key)
        except OSError:
            return self._build_snippet(key, tiers)
        digest = index.fresh_digest(key, st)
        if digest is None:
            return self._build_snippet(key, tiers)
        # Keyed by the tiers, not the query: the snippet is a function of the
        # text and the tiers, and one query's tiers change when a segmenter
        # starts or stops answering.
        mkey = digest + repr(tiers)
        hit = memo.get(mkey)
        if hit is not None:
            return hit[0]  # type: ignore[return-value]
        texts = index.iter_raw_texts(key, st, digest)
        if texts is None:
            return self._build_snippet(key, tiers)
        try:
            snippet = self._snippet_from(texts, tiers)
        except ChunkDecodeError:
            return self._build_snippet(key, tiers)
        memo[mkey] = (snippet, _memo_entry_cost(mkey, snippet))
        return snippet

    def _build_snippet(self, key: str, tiers: list[list[str]]) -> str:
        """The match-centered window :meth:`_content_snippet` returns, uncached."""
        try:
            return self._snippet_from(self._log._snippet_texts(key), tiers)
        except OSError:
            return ""

    def _snippet_from(self, texts: Iterable[str], tiers: list[list[str]]) -> str:
        """The window around the best anchor :func:`tiered_first_hit` finds.

        An ``OSError`` while reading *texts* keeps the best hit read so far (none
        reports as no snippet); any other error propagates.
        """
        found = tiered_first_hit(texts, tiers)
        if found is None:
            return ""
        text, pos, needle = found
        start = letter_start(text, max(0, pos - self._log._SNIPPET_LEAD))
        end = letter_start(text, min(len(text), pos + len(needle) + self._log._SNIPPET_TRAIL))
        frag = " ".join(text[start:end].split())
        prefix = "…" if start > 0 else ""
        suffix = "…" if end < len(text) else ""
        shown = prefix + frag + suffix
        cap = self._log._SNIPPET_MAX
        # The cap cuts text, so one character stays free for the "…" that says the text goes on.
        return shown if len(shown) <= cap else shown[: letter_start(shown, cap - 1)] + "…"


# --------------------------------------------------------------------------- #
# This module is the facade of the transcript-search family. Every name it defined,
# or bound from the rest of kiro_crew, before the owners existed is still reachable
# here -- bound, or, for the one global an owner rebinds at run time
# (``_SERVED_ONLY``), served from that owner --
# and a write through it (``monkeypatch.setattr``, ``mock.patch``) reaches every
# owner that binds the same object (:mod:`kiro_crew._facade_mirror`).
# ``SessionCatalogProjection`` stays here. Owners never import this module at run
# time. New work goes to the owner of its responsibility:
#
#   ``history_search_query`` -- query parsing: needles, forge references, provider
#                               spellings, the one-string match rule
#   ``history_search_memo``  -- the shared count and snippet memos, their byte
#                               ceilings, the single-flight table, memo-gated counts
#   ``history_search_listing`` -- one catalog row from one transcript, shared by the
#                               directory scan and the listing index
#   ``history_search_rank``  -- how much each query word counts: idf over the window,
#                               term-frequency saturation
#
# ``test/test_history_search_bindings.py`` pins the binding and the reach.
# --------------------------------------------------------------------------- #
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.history_search_query",
    "kiro_crew.history_search_memo",
    "kiro_crew.history_search_listing",
    "kiro_crew.history_search_rank",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Globals an owner rebinds at run time: the facade serves them and never binds them.
_SERVED_ONLY = frozenset({"_search_ref_resolver"})
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(
    _facade_mirror.install(
        _sys.modules[__name__],
        _OWNERS,
        excluded=(),
        surface=frozenset(globals()) | _SERVED_ONLY,
    ).served
)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.history_search_query import _search_ref_resolver  # noqa: F401
