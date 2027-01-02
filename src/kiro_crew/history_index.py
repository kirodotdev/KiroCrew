"""SQLite FTS5 candidate index for session content search.

Why an index at all
-------------------
``SessionCatalogProjection.search_sessions`` scores the ``_SEARCH_SCAN_WINDOW``
most recent session files on every query. Each is read whole and
``json.loads``-ed line by line to recover its ``content`` strings, then folded.
Measured on a real 2.96 GB / 1362-file corpus that is 6.7 s per keystroke, of
which ~85% is read + parse — and the parse is nearly all waste: message lines
carry a ``meta`` blob (``file_changes`` before/after text, tool ``input`` /
``output``) that dominates the bytes while contributing nothing searchable. One
52 MB session held 47.3 MB of ``meta`` against 2.4 MB of ``content``, and across
the corpus only ~6% of the bytes on disk are searchable text at all.

The in-memory fold/snippet memos cannot cover a corpus this size: their byte
budgets hold about 100 of the 500 files before refusing admission, so a warm
query re-reads the rest and lands within 30% of cold. Covering the window in
memory would mean holding the corpus resident.

What this is, and what it is NOT
--------------------------------
This index is a **candidate filter and a text source**, never a ranker. The
existing ranking is substring COUNTS per needle per field (see
:func:`kiro_crew.history_search.parse_search_query` and the score expression in
``search_sessions``), which BM25 cannot express — re-ranking through FTS5 would
silently reorder every existing result. Instead:

1. Needles the tokenizers can answer are looked up and intersected, yielding a
   SUPERSET of the true content hits. A superset because needles that cannot be
   looked up are simply not applied as filters — not because the lookup is
   approximate: ``trigram`` matches substrings exactly, the same relation
   ``str.count`` tests.
2. The unchanged scoring code then runs on those candidates only, taking their
   folded text from this store instead of from the JSONL.
3. For a needle whose candidate set is exact
   (:meth:`SessionSearchIndex.answers_presence_exactly`), the same lookup also
   says how many vouched-for sessions hold it, which the ranking's idf needs
   without reading the sessions the lookup ruled out.

A session the index does not vouch for is scanned exactly as before, so the
index can be empty, partial, stale, or absent without changing one result.

Two tokenizers, because one cannot serve both scripts
-----------------------------------------------------
``trigram`` indexes 3-character windows, so it answers substring lookups for
needles of 3+ characters — including ``"pull request 4411"`` and ``"runtime.py"``,
whose spaces and punctuation a word tokenizer would split on. It cannot answer a
1- or 2-character term: there is no entry, and MATCH returns zero rows, which for
a candidate filter is the one failure that loses results.

That gap is exactly where CJK lives. ``parse_search_query`` expands a multi-char
CJK run into one REQUIRED needle per character (plus scoring-only bigrams), so
every Chinese query's gate is made of 1-character needles and trigram can filter
none of it. ``unicode61`` is no help on the raw text either: it treats a whole run
of CJK as ONE token, so a 2-character query does not match a document whose run
merely STARTS with those characters — a longer run is a different token, and a
query for characters in the middle of one matches nothing at all.

So a second column carries the document's DISTINCT CJK characters, space
separated, indexed with ``unicode61``: each character becomes its own token and a
single-character lookup is a token lookup. It is bounded by the character
inventory rather than document length (a few thousand entries at most), which is
why it costs almost nothing next to the trigram index.

When a dictionary splits the run into words instead, a word of three or more
characters is a trigram lookup like any other needle, and a two-character word
looks up both of its characters here (an AND); the scorer's substring check then
decides adjacency, exactly as it does for every needle.

The title boundary
------------------
``search_sessions`` gates on title OR content, and this index holds content
only. Titles are short and already in memory from ``list_sessions``, so the
caller unions the index's candidates with the keys whose TITLE satisfies the
gate (``needles_match_text``). Indexing titles here instead would mean storing
the title inside the searchable document, which would then have to be excluded
again from the text the scorer reads — a second projection to keep in sync for
no gain.

Freshness is not a write hook
-----------------------------
Session files are mutated through at least eight paths — append, metadata edit,
rotation, compaction, consolidation, clear-closed, delete, and the dashboard's
own per-turn ``_save_slot_to_history`` rewrite, which notably does NOT call
``_invalidate_cache``. Hanging correctness on hooking all of them invites a
silent miss the day a ninth appears.

Freshness is therefore decided by comparing the caller's ``os.stat`` against the
``(mtime_ns, size)`` recorded with each row; a row is trusted only when both
match. A mismatch downgrades that session to the scan path, so the index is
never *wrong*, only sometimes *incomplete* — the failure direction worth having.
``st_size`` rides along with ``st_mtime_ns`` specifically to catch the
mtime-preserving rewrites this codebase performs (``_restore_mtime``), which a
timestamp alone cannot see.

Rows are written by the background backfill, off the event loop and budgeted.
There is deliberately no append-time write here: the session just appended to is
one stale file on the scan path, and one file was never the cost that mattered.
Making appends incremental means splitting a session across several rows so only
the tail is re-indexed — the next step, not this one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import threading
import unicodedata
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Iterator, NamedTuple, Sequence

from kiro_crew._sqlite_compat import fts5_available, is_cjk_char, sqlite3
from kiro_crew.owner_only_files import mkdirs_owner_only, prepare_owner_only_sqlite
from kiro_crew.search_fold import fold_text
from kiro_crew.sqlite_quarantine import is_damaged_database_error
from kiro_crew.sqlite_wal import enable_wal, wal_truncated

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.history_search import SearchNeedle

#: Shortest needle the trigram tokenizer can answer. Below this there is no
#: index entry and MATCH returns nothing, so such needles are left to the exact
#: scoring pass (which still applies them in full) rather than used as filters.
_MIN_TRIGRAM_CHARS = 3


def _is_unicode61_token_char(ch: str) -> bool:
    """Whether the ``unicode61`` tokenizer keeps *ch* as part of a token.

    It keeps letters and numbers and treats punctuation and symbols as
    separators, so a ``session_cjk`` MATCH on any other character finds nothing.
    """
    return unicodedata.category(ch)[0] in "LN"


#: Separator joining one session's message texts into the single folded blob
#: that both the FTS column and the scoring pass read.
#:
#: It must satisfy two constraints at once, and the obvious choice fails the
#: second. A user cannot type it, so it keeps a match from spanning two
#: messages; and it must not END the text for SQLite. ``\x00`` does: FTS5's
#: tokenizers walk the blob as a NUL-terminated C string, so everything after
#: the first separator went UNTOKENIZED while the column still stored it in
#: full. Every session was therefore searchable by its FIRST MESSAGE only, and
#: because ``_index_shortlist`` reads a vouched-for session's empty postings as
#: proof it cannot match, the scan that would have found the hit was skipped
#: too — the session became unfindable rather than merely slow to find.
#: This depends on the SQLite build: the trigram tokenizer stops at a NUL on
#: 3.40.0 and 3.45.1, but tokenizes past it on 3.53.1.
#:
#: ``\x1f`` (ASCII UNIT SEPARATOR) keeps the first property and drops the
#: terminator behaviour. Both producers below MUST use this constant: the
#: scorer reads whichever blob is cheaper to obtain and must not be able to
#: tell which one it got.
FOLD_SEPARATOR = "\x1f"

#: Any surrogate code point. A ``str`` decoded from JSON holds one only when the
#: escape had no partner: a valid pair decodes to the single astral character.
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def fold_texts(texts: Sequence[str]) -> str:
    """Return the folded blob for one session's message *texts*.

    A NUL inside a message's own content would end the text for SQLite exactly
    as the old separator did, so it is replaced with ``FOLD_SEPARATOR`` first;
    ``doc_chars`` counts the original characters, not the fold's. The fold is
    :func:`~kiro_crew.search_fold.fold_text`, the one the query side uses,
    so text stored decomposed matches a composed query and the reverse.
    Both producers call this so their blobs cannot drift apart.

    A lone UTF-16 surrogate (a JSON ``\\udXXX`` escape with no partner) cannot be
    encoded as UTF-8, so SQLite refuses to bind any string holding one. Each is
    replaced with U+FFFD, again one character for one, so the fold is storable
    and both producers still fold identically.
    """
    folded = fold_text(FOLD_SEPARATOR.join(t.replace("\x00", FOLD_SEPARATOR) for t in texts))
    return storable_text(folded)


def storable_text(text: str) -> str:
    """*text* with each lone UTF-16 surrogate replaced by U+FFFD, one character
    for one, so SQLite can bind it (it refuses a string UTF-8 cannot encode)."""
    if text.isascii():
        return text
    try:
        # Cheaper than a regex scan on the common path; only a failure pays for one.
        text.encode("utf-8")
    except UnicodeEncodeError:
        return _LONE_SURROGATE.sub("\ufffd", text)
    return text


def content_digest(texts: Sequence[str]) -> bytes:
    """Content digest of one session's message *texts*.

    The fold, every count the scorer takes, and every snippet are pure functions
    of the message list and the query, so a digest of the list is a memo key
    that never needs invalidating: a changed session gets a different digest.
    The list is hashed in its JSON form so message boundaries are part of the
    identity; ``surrogatepass`` keeps a lone surrogate from raising.
    """
    payload = json.dumps(list(texts), ensure_ascii=False).encode("utf-8", "surrogatepass")
    return hashlib.blake2b(payload, digest_size=16).digest()


class IndexRow(NamedTuple):
    """What the search path needs to know about one vouched-for row."""

    rowid: int
    doc_chars: int
    #: :func:`content_digest` of the row's texts, as 32 hex characters.
    digest: str


#: Version of the stored term representation. A bump makes existing rows
#: unreadable rather than subtly mismatched: the store drops and rebuilds
#: instead of serving rows indexed under different tokenization rules.
#:
#: 3: ``FOLD_SEPARATOR`` replaced ``\x00``, and a NUL inside a message is
#: replaced too (see :func:`fold_texts`). Rows written under 2 hold a blob
#: whose postings stop at the first message, so they must be rebuilt, not read.
#:
#: 4: the raw texts live in ``session_text`` as compressed chunks of whole
#: messages, so a snippet decompresses only as far as its match; the entry
#: carries a digest of the folded document that keys the search memos.
#:
#: 5: a row's text includes the chat's size-rotated archive head. Rows written
#: under 4 hold the live file only, and the live file's stat still vouches for
#: them, so they must be rebuilt.
#:
#: 6: a row's text is each message after ``redact``, the text the results show.
#: Rows written under 5 hold the text before it, and the file's stat still
#: vouches for them, so they must be rebuilt. The loaded rule digest is kept in
#: ``index_meta`` beside it, and rows stored under other rules are rebuilt too.
#:
#: 7: the fold normalizes with NFKC before it case-folds, and the query fold does
#: the same. Rows written under 6 hold a casefold-only blob that a normalized
#: query can miss, and the file's stat still vouches for them, so they must be
#: rebuilt.
_INDEX_VERSION = 7

#: Looks an FTS hit's entry up by its rowid. No version bump: an older build opens a
#: file that has it, and a file without it is searched the same way, only slower.
_ENTRY_ROWID_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS session_entry_fts_rowid ON session_entry(fts_rowid)"
)


def _ensure_entry_rowid_index(conn: sqlite3.Connection) -> None:
    """Build ``_ENTRY_ROWID_INDEX_SQL`` inside the caller's write transaction.

    Built by ``sync``, under the write lock it takes anyway, never on open: an open
    must not wait for the index worker's lock. Once it exists this costs a catalog
    lookup; building it reads each entry once. A failed build is undone alone, so
    the row the sync writes is still stored and the next sync tries again.
    """
    conn.execute("SAVEPOINT entry_rowid_index")
    try:
        conn.execute(_ENTRY_ROWID_INDEX_SQL)
    except sqlite3.Error:
        conn.execute("ROLLBACK TO entry_rowid_index")
    conn.execute("RELEASE entry_rowid_index")


#: Uncompressed characters a ``session_text`` chunk collects before it is closed.
#: A message is never split, so one longer message forms its own chunk.
_TEXT_CHUNK_CHARS = 32 * 1024

_BUSY_TIMEOUT_MS = 10_000
_CONNECT_TIMEOUT_SECS = 30

#: Attempts, and the pause between them, for the WAL truncation that makes a
#: dropped session's bytes unreadable. A checkpoint reports BUSY rather than
#: raising when a reader still holds the WAL, and that is a transient state, so a
#: couple of short retries turn an ordinary overlap into a success instead of a
#: refused deletion. What they must never do is turn a persistent BUSY into a
#: reported success.
_LOGGER = logging.getLogger(__name__)

_SQLITE_INT_MIN = -(1 << 63)
_SQLITE_INT_MAX = (1 << 63) - 1

#: Prefix keeps an out-of-range decimal in SQLite's TEXT storage class even
#: though the existing columns have INTEGER affinity.  In-range values stay as
#: integers so every row written before this encoding remains compatible.
_WIDE_STAT_ID_PREFIX = "i:"

#: Name of the index file, kept beside the session directory it describes so a
#: pod or a test home gets its own rather than sharing the live one.
INDEX_FILENAME = "session_index.db"


def loaded_rules_marker() -> str:
    """The loaded redaction rule digest, as hex, or ``unknown`` when it was not read.

    Rows hold the text results show, redacted under these rules, so a change of
    rules invalidates them the way a version bump does. The owner's redaction
    switch is left out: the index worker process never sees it, and search does
    not read it, so keying on it would make the two processes drop each other's rows.
    """
    from kiro_crew.dashboard import display_battery

    digest = display_battery.LOADED_DIGEST
    return digest.hex() if digest is not None else "unknown"


def _stored_rules(conn: sqlite3.Connection) -> str | None:
    """The rule marker the rows were written under; ``None`` for an index without one."""
    try:
        row = conn.execute("SELECT value FROM index_meta WHERE name = 'redaction_rules'").fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def cjk_inventory(folded: str) -> str:
    """Space-separated distinct CJK characters of *folded*, in first-seen order.

    The projection the ``unicode61`` column indexes. Order is stable only to keep
    the value diffable while debugging; nothing depends on it.

    ``dict.fromkeys`` dedupes the whole string first — a C-level pass whose
    result is bounded by the number of DISTINCT characters, never by transcript
    length — and ``is_cjk_char`` then classifies only those survivors, a few
    thousand calls at most. The naive orderings both lose on what may be
    megabytes of transcript on the index write path: classifying per character
    holds the GIL for a Python-level walk of the full text, and projecting with
    ``_CJK_PATTERN.findall`` materializes one list element per CJK occurrence,
    which on a CJK-heavy transcript is a transient allocation proportional to
    the whole document.
    """
    return " ".join(ch for ch in dict.fromkeys(folded) if is_cjk_char(ch))


def _sqlite_stat_identity(value: int) -> int | str:
    """Losslessly encode one ``st_dev``/``st_ino`` value for SQLite.

    SQLite INTEGER parameters are signed 64-bit, while Windows ``st_dev`` is an
    unsigned volume identifier and Python 3.12 may expose a filesystem's full
    128-bit file identifier as ``st_ino``.  A modulo conversion would alias
    distinct files.  Keep signed-range values unchanged for compatibility with
    existing rows; prefix wider decimal values so INTEGER affinity stores them
    as exact TEXT rather than coercing them to an imprecise REAL.
    """
    if _SQLITE_INT_MIN <= value <= _SQLITE_INT_MAX:
        return value
    return f"{_WIDE_STAT_ID_PREFIX}{value}"


class PreparedRow(NamedTuple):
    """Everything :meth:`SessionSearchIndex.sync` stores, derived from the texts."""

    folded: str
    doc_chars: int
    chunks: list[tuple[int, bytes]]
    digest: bytes
    cjk: str


def prepare_row(texts: Sequence[str]) -> PreparedRow:
    """Derive one session's index row from its message *texts* (the slow, lock-free part)."""
    folded = fold_texts(texts)
    return PreparedRow(
        folded,
        sum(len(t) for t in texts),
        _chunk_texts(texts),
        content_digest(texts),
        cjk_inventory(folded),
    )


class SessionSearchIndex:
    """Candidate index over session folded text, with stat-based freshness.

    One instance per session directory. Every method degrades to a no-op or a
    "cannot help" value when the index is unavailable, so callers need no
    feature test beyond :attr:`available`.
    """

    #: Set once a store failure has been reported, so a broken index warns instead
    #: of only ever looking slow -- and warns once rather than per session.
    _sync_failure_warned = False

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._local = threading.local()
        self._schema_lock = threading.Lock()
        self._schema_ready = False
        self.available = fts5_available()
        if self.available:
            # A corrupt or unwritable index must degrade to the scan path, never
            # break search. Latched so we stop retrying per query.
            self.available = self._open_or_rebuild()

    def _try_open(self) -> Exception | None:
        try:
            self._ensure_open()
        except Exception as exc:
            return exc
        return None

    def _create_owner_only(self) -> OSError | None:
        """Create the rebuilt database empty and ``0600`` before SQLite opens it.

        SQLite gives its -wal and -shm the database file's mode, so the whole
        rebuilt index is owner-only even in a folder that owner-only preparation
        skips (a ``.index`` the operator redirected). A file that already exists
        was made by another process's rebuild and is opened as it is.
        """
        try:
            fd = os.open(
                self._db_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
        except FileExistsError:
            return None
        except OSError as exc:
            return exc
        os.close(fd)
        return None

    def _open_or_rebuild(self) -> bool:
        """Open the index, replacing a damaged file with an empty one; whether it opened.

        The index is derived data (every row comes from a transcript still on
        disk), so a file SQLite calls damaged is removed and the next backfill
        refills a new one. Removed, not kept as a ``.corrupt`` copy the way
        ``knowledge.db`` is: this file holds a copy of every message, and
        ``delete_session`` refuses a delete it cannot scrub from the index, so a
        kept copy would hold the text of chats the user deletes afterwards. Only
        the index and its own sidecars are touched, never a transcript. Data
        sidecars go first and the database last; when one will not go (another
        program holds it open on Windows), the rest stay in place and the index
        stays off as before; so does a damaged index whose database or sidecar
        name is a symlink or has another hard link. The new file is created
        owner-only. Any failure logs one warning that names the file.
        """
        error = self._try_open()
        if error is not None and is_damaged_database_error(error):
            # The index worker opens the same file from its own process; when it
            # has just replaced the damaged file, this open finds its new index,
            # which must not be removed in turn.
            # shortcut: a re-check, not a lock; a replace between it and the
            # unlinks below costs one more backfill, never a transcript.
            error = self._try_open()
        if error is None:
            return True
        if not is_damaged_database_error(error):
            _LOGGER.warning(
                "session search index %s could not be opened (%s); search scans transcripts instead",
                self._db_path,
                error,
            )
            return False
        parts = [
            self._db_path.with_name(self._db_path.name + s)
            for s in ("-wal", "-journal", "-shm", "")
        ]
        # Removing a name that is not the file's only one would leave the file,
        # and every message in it, where no delete reaches it again; the index
        # stays off instead, so a delete keeps refusing.
        shared = []
        present = False
        for part in parts:
            try:
                st = os.lstat(part)
            except FileNotFoundError:
                continue
            except OSError as exc:
                shared.append(f"{part.name} ({exc})")
                continue
            if stat.S_ISLNK(st.st_mode):
                shared.append(f"{part.name} is a symlink")
            elif st.st_nlink > 1:
                shared.append(f"{part.name} has another hard link")
            elif part == self._db_path:
                present = True
        if shared:
            _LOGGER.warning(
                "session search index %s is damaged (%s) and was kept in place: %s; "
                "search scans transcripts instead",
                self._db_path,
                error,
                "; ".join(shared),
            )
            return False
        if not present:
            # Gone since the damaged open: another process is rebuilding it.
            reopen_error = self._create_owner_only() or self._try_open()
            if reopen_error is None:
                return True
            _LOGGER.warning(
                "session search index %s was damaged (%s) and removed elsewhere, but a new one did not open "
                "(%s); search scans transcripts instead",
                self._db_path,
                error,
                reopen_error,
            )
            return False
        for part in parts:
            try:
                part.unlink(missing_ok=True)
            except OSError as exc:
                _LOGGER.warning(
                    "session search index %s is damaged (%s) and was kept in place (%s); "
                    "search scans transcripts instead",
                    self._db_path,
                    error,
                    exc,
                )
                return False
        reopen_error = self._create_owner_only() or self._try_open()
        if reopen_error is not None:
            _LOGGER.warning(
                "session search index %s was damaged (%s) and removed, but a new one did not open (%s); "
                "search scans transcripts instead",
                self._db_path,
                error,
                reopen_error,
            )
            return False
        _LOGGER.warning(
            "session search index %s was damaged (%s); removed it and started an empty index, "
            "which the next backfill refills from the transcripts",
            self._db_path,
            error,
        )
        return True

    # ------------------------------------------------------------------ setup

    def _ensure_open(self) -> sqlite3.Connection:
        """Return this THREAD's connection, opening it on first use.

        One connection per thread, as ``KnowledgeStore`` does — not one shared
        connection, which is a correctness bug rather than a style choice. Three
        different threads reach this store: the gateway's backfill loop through
        ``asyncio.to_thread``, the search path through ``run_in_executor``, and
        ``delete_session`` on whichever thread deletes. On a SHARED connection a
        second ``BEGIN IMMEDIATE`` raises ``cannot start a transaction within a
        transaction`` — a nesting error that ``busy_timeout`` cannot help with,
        because nothing is waiting on a lock — and one thread's rollback can abort
        another's in-flight write, tearing a row that was supposed to move
        atomically.

        With a connection each, writers contend the normal way (WAL plus
        ``busy_timeout``) and a reader never blocks behind a writer at all.
        """
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        # Owner-only from creation: the index holds a copy of every message.
        mkdirs_owner_only(self._db_path.parent)
        prepare_owner_only_sqlite(self._db_path)
        conn = sqlite3.connect(
            str(self._db_path),
            timeout=_CONNECT_TIMEOUT_SECS,
            isolation_level=None,
        )
        try:
            conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
            enable_wal(conn, timeout_secs=_BUSY_TIMEOUT_MS / 1000)
            # This store keeps a copy of each session's message text, so a deleted
            # session's content must not survive as readable bytes in a freed page.
            # secure_delete zeroes pages as they are released; drop() truncates the
            # WAL afterwards, which is where their pre-image would otherwise remain.
            conn.execute("PRAGMA secure_delete=ON")
            # Schema work runs once per store, not once per thread: the version gate
            # DROPs tables, and two threads doing that concurrently would race.
            with self._schema_lock:
                if not self._schema_ready:
                    self._init_schema(conn)
                    self._schema_ready = True
        except BaseException:
            # A failed open must not keep the file open: on Windows that handle
            # alone stops a damaged file from being removed.
            conn.close()
            raise
        self._local.conn = conn
        return conn

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        """Create the schema, dropping rows written under an older version.

        The version gate drops rather than migrates: rows are a pure derivative
        of files still on disk, so a rebuild costs one backfill pass and removes
        any chance of mixing term representations inside one index.
        """
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        rules = loaded_rules_marker()
        if version and (version != _INDEX_VERSION or _stored_rules(conn) != rules):
            for table in ("session_fts", "session_cjk", "session_entry", "session_text"):
                conn.execute(f"DROP TABLE IF EXISTS {table}")
            version = 0
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS session_fts "
            "USING fts5(folded, tokenize='trigram')"
        )
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS session_cjk "
            "USING fts5(chars, tokenize='unicode61')"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS session_entry("
            " session_key TEXT PRIMARY KEY,"
            " fts_rowid   INTEGER NOT NULL,"
            " mtime_ns    INTEGER NOT NULL,"
            " size        INTEGER NOT NULL,"
            " dev         INTEGER NOT NULL,"
            " ino         INTEGER NOT NULL,"
            " doc_chars   INTEGER NOT NULL,"
            " digest      BLOB    NOT NULL)"
        )
        # One row per chunk of whole messages: ``first_msg`` is the position of
        # the chunk's first message, ``texts`` a zlib-compressed JSON list.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS session_text("
            " fts_rowid INTEGER NOT NULL,"
            " first_msg INTEGER NOT NULL,"
            " texts     BLOB    NOT NULL,"
            " PRIMARY KEY (fts_rowid, first_msg)) WITHOUT ROWID"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS index_meta(name TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        # Written only when it differs. An index already at these rules has nothing
        # to write, and a write here waits on the index worker's write lock (held
        # for a large chat's whole sync); past busy_timeout the open fails and
        # ``available`` stays off for the life of the caller's log. The CREATE ...
        # IF NOT EXISTS statements above take no write lock once the tables exist.
        if _stored_rules(conn) != rules:
            conn.execute(
                "INSERT OR REPLACE INTO index_meta(name, value) VALUES ('redaction_rules', ?)",
                (rules,),
            )
        if not version:
            conn.execute(f"PRAGMA user_version={_INDEX_VERSION}")

    # ------------------------------------------------------------ bookkeeping

    def fresh_keys(self, stats: dict[str, os.stat_result]) -> dict[str, int]:
        """Return ``{key: fts_rowid}`` for rows matching the caller's stat.

        *stats* maps session key to the ``os.stat_result`` the caller already
        took. A key absent from the result is one the caller must scan: either
        never indexed, or indexed against a different revision of the file.

        The search path calls :meth:`shortlist` instead, which answers this and
        the candidate question from ONE snapshot. This stays for callers that
        need freshness alone.
        """
        if not self.available or not stats:
            return {}
        try:
            rows = self._fresh_from(self._ensure_open(), stats)
        except Exception:
            return {}
        return {key: row.rowid for key, row in rows.items()}

    @staticmethod
    def _fresh_from(
        conn: sqlite3.Connection, stats: dict[str, os.stat_result]
    ) -> dict[str, IndexRow]:
        """Freshness for *stats*, read through an already-open connection."""
        rows = conn.execute(
            "SELECT session_key, fts_rowid, mtime_ns, size, dev, ino, doc_chars, digest"
            " FROM session_entry"
        ).fetchall()
        fresh: dict[str, IndexRow] = {}
        for key, rowid, mtime_ns, size, dev, ino, doc_chars, digest in rows:
            st = stats.get(key)
            if st is None:
                continue
            if (
                st.st_mtime_ns == mtime_ns
                and st.st_size == size
                and _sqlite_stat_identity(st.st_dev) == dev
                and _sqlite_stat_identity(st.st_ino) == ino
            ):
                fresh[key] = IndexRow(rowid, int(doc_chars), bytes(digest).hex())
        return fresh

    def sync(
        self,
        key: str,
        *,
        mtime_ns: int,
        size: int,
        dev: int,
        ino: int,
        texts: Sequence[str],
        prepared: PreparedRow | None = None,
    ) -> None:
        """Record *key*'s message *texts* as of the given stat.

        *prepared*, from :func:`prepare_row` over the same *texts*, skips deriving
        the row here: a caller that holds the transcript lock only for this write
        derives it beforehand, outside the lock.

        Both projections the search path needs are derived here rather than by
        the caller, so the folded document can never drift from the raw texts it
        came from: the fold is :func:`fold_texts` and
        ``doc_chars`` counts the ORIGINAL characters, matching
        ``SessionCatalogProjection._build_folded`` exactly. The scorer must not be
        able to tell which source its text came from.

        The raw texts are stored compressed and unindexed, in chunks of whole
        messages (see :meth:`iter_raw_texts`): they exist only so snippet building
        stops re-reading and re-parsing the JSONL, and chunking lets a snippet
        decompress the one chunk holding its match instead of the whole session.

        Everything moves in one transaction. A half-written session would
        otherwise be vouched for by the entry while its text was missing.
        """
        if not self.available:
            return
        try:
            # Deriving the rows sits inside the guard too: a text this cannot
            # encode would otherwise escape to the backfill and stop it at this
            # session, leaving every older one unindexed.
            row = prepared if prepared is not None else prepare_row(texts)
            folded, doc_chars, chunks, digest, cjk = row
            stored_dev = _sqlite_stat_identity(dev)
            stored_ino = _sqlite_stat_identity(ino)
            conn = self._ensure_open()
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                _ensure_entry_rowid_index(conn)
                old = conn.execute(
                    "SELECT fts_rowid FROM session_entry WHERE session_key=?", (key,)
                ).fetchone()
                if old is not None:
                    conn.execute("DELETE FROM session_fts WHERE rowid=?", (old[0],))
                    conn.execute("DELETE FROM session_cjk WHERE rowid=?", (old[0],))
                    conn.execute("DELETE FROM session_text WHERE fts_rowid=?", (old[0],))
                cur = conn.execute("INSERT INTO session_fts(folded) VALUES (?)", (folded,))
                rowid = cur.lastrowid
                # Same rowid in both FTS tables so one entry addresses both.
                conn.execute(
                    "INSERT INTO session_cjk(rowid, chars) VALUES (?,?)",
                    (rowid, cjk),
                )
                # A freed rowid can be reused; clear anything a crash left behind.
                conn.execute("DELETE FROM session_text WHERE fts_rowid=?", (rowid,))
                conn.executemany(
                    "INSERT INTO session_text(fts_rowid, first_msg, texts) VALUES (?,?,?)",
                    [(rowid, first, blob) for first, blob in chunks],
                )
                conn.execute(
                    "INSERT INTO session_entry("
                    " session_key, fts_rowid, mtime_ns, size, dev, ino,"
                    " doc_chars, digest)"
                    " VALUES (?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(session_key) DO UPDATE SET"
                    "  fts_rowid=excluded.fts_rowid, mtime_ns=excluded.mtime_ns,"
                    "  size=excluded.size, dev=excluded.dev, ino=excluded.ino,"
                    "  doc_chars=excluded.doc_chars, digest=excluded.digest",
                    (key, rowid, mtime_ns, size, stored_dev, stored_ino, doc_chars, digest),
                )
        except Exception:
            # Losing one row costs one scanned file on the next query, so this must
            # not raise. It must not be INVISIBLE either: a schema or parameter
            # mismatch here presents only as "nothing is ever indexed", which reads
            # as a performance mystery rather than an error. Warned once per process,
            # matching how the search memos report their first refusal.
            if not SessionSearchIndex._sync_failure_warned:
                SessionSearchIndex._sync_failure_warned = True
                _LOGGER.warning(
                    "session search index could not store %r; search falls back to "
                    "scanning the transcripts (further failures are silent)",
                    key,
                    exc_info=True,
                )

    def iter_raw_texts(
        self, key: str, st: os.stat_result, digest: str | None = None
    ) -> Iterator[str] | None:
        """*key*'s original message texts, but only if the row matches *st*.

        Freshness is re-checked here rather than trusted from the caller because
        the snippet pass runs after the scoring pass, without the lock the fold
        took — so the file may have moved on in between. A stale answer would
        show a preview line absent from the session's current text.

        The compressed chunks are fetched in one read transaction, so freshness
        and text describe the same row; only the decompression is deferred, which
        is what lets a caller that stops at its first match skip the rest. A
        chunk that fails to decode raises :class:`ChunkDecodeError`.

        With *digest*, the row must also still carry that content digest, so a
        caller memoizing under it reads exactly the text it names.
        """
        chunks = self._fresh_chunks(key, st, digest)
        if chunks is None:
            return None
        return _iter_chunks(chunks)

    def fresh_digest(self, key: str, st: os.stat_result) -> str | None:
        """*key*'s content digest in hex, but only if its row matches *st*."""
        if not self.available:
            return None
        try:
            row = (
                self._ensure_open()
                .execute(
                    "SELECT mtime_ns, size, dev, ino, digest FROM session_entry"
                    " WHERE session_key=?",
                    (key,),
                )
                .fetchone()
            )
        except Exception:
            return None
        if (
            row is None
            or row[0] != st.st_mtime_ns
            or row[1] != st.st_size
            or row[2] != _sqlite_stat_identity(st.st_dev)
            or row[3] != _sqlite_stat_identity(st.st_ino)
        ):
            return None
        return bytes(row[4]).hex()

    def _fresh_chunks(
        self, key: str, st: os.stat_result, digest: str | None = None
    ) -> list[bytes] | None:
        """Compressed text chunks of *key* in message order, if its row matches *st*
        (and, given *digest*, still carries that content digest)."""
        if not self.available:
            return None
        try:
            conn = self._ensure_open()
            conn.execute("BEGIN")
            try:
                row = conn.execute(
                    "SELECT mtime_ns, size, dev, ino, fts_rowid, digest FROM session_entry"
                    " WHERE session_key=?",
                    (key,),
                ).fetchone()
                if row is None:
                    return None
                if (
                    row[0] != st.st_mtime_ns
                    or row[1] != st.st_size
                    or row[2] != _sqlite_stat_identity(st.st_dev)
                    or row[3] != _sqlite_stat_identity(st.st_ino)
                ):
                    return None
                if digest is not None and bytes(row[5]).hex() != digest:
                    return None
                blobs = conn.execute(
                    "SELECT texts FROM session_text WHERE fts_rowid=? ORDER BY first_msg",
                    (row[4],),
                ).fetchall()
            finally:
                conn.execute("COMMIT")
        except Exception:
            return None
        return [b[0] for b in blobs]

    def drop(self, keys: Iterable[str], *, erase: bool = True) -> bool:
        """Remove *keys*, reporting whether the removal is known to have happened.

        *erase* ``False`` is for a row about to be written again from the same
        chat (a reindex): its text is not being erased, so the WAL truncate
        below, which waits on every reader of the index, is skipped.

        Returns ``False`` on any failure INSTEAD of swallowing it, because one
        caller is a deletion funnel: this store holds a copy of each session's
        message text, so a failure reported as success lets a permanent delete
        complete while the text it deleted stays readable on disk. Keys that were
        never indexed are absent, which is success.

        After a successful removal the WAL is checkpointed with TRUNCATE. With
        ``secure_delete`` on (set at open) the freed pages are zeroed in the
        database file, but the pre-image of those pages lives in the WAL until it
        is truncated — both steps are needed for the bytes to be GONE rather than
        merely unreferenced. The checkpoint's own verdict is read, so a BUSY
        checkpoint is reported as failure rather than as erasure.
        """
        if not self.available:
            return False
        keys = list(keys)
        if not keys:
            return True
        try:
            conn = self._ensure_open()
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                for key in keys:
                    row = conn.execute(
                        "SELECT fts_rowid FROM session_entry WHERE session_key=?", (key,)
                    ).fetchone()
                    if row is None:
                        continue
                    conn.execute("DELETE FROM session_fts WHERE rowid=?", (row[0],))
                    conn.execute("DELETE FROM session_cjk WHERE rowid=?", (row[0],))
                    conn.execute("DELETE FROM session_text WHERE fts_rowid=?", (row[0],))
                    conn.execute("DELETE FROM session_entry WHERE session_key=?", (key,))
            # Outside the transaction: a checkpoint cannot run inside one.
            return self._truncate_wal(conn) if erase else True
        except Exception:
            return False

    def _truncate_wal(self, conn: sqlite3.Connection) -> bool:
        """Truncate the WAL, reporting whether it actually happened (:func:`wal_truncated`)."""
        return wal_truncated(conn)

    def store_exists(self) -> bool:
        """Whether an index file is on disk, regardless of :attr:`available`.

        A caller that must not destroy a transcript while a copy of its text could
        still be readable has to tell "there is no index" from "there is an index
        this process cannot open". The first is safe; the second is not. An
        unreadable path answers ``True``, because unprovable absence is not absence.
        """
        try:
            return self._db_path.exists()
        except OSError:
            return True

    def indexed_keys(self) -> set[str]:
        """Every key currently carrying a row, for reconciling against disk."""
        if not self.available:
            return set()
        try:
            rows = self._ensure_open().execute("SELECT session_key FROM session_entry").fetchall()
        except Exception:
            return set()
        return {r[0] for r in rows}

    # ----------------------------------------------------------------- lookup

    @staticmethod
    def _lookups(needles: Sequence["SearchNeedle"]) -> list[tuple[int, str, str]]:
        """``(needle position, table, MATCH expression)`` for each lookupable needle.

        Only REQUIRED needles are considered: a scoring-only needle does not
        gate, so filtering on one would drop rows that legitimately match.

        A needle carrying alternative spellings (a forge reference) is satisfied
        by ANY of them, so it becomes one OR group — and only when EVERY spelling
        is long enough to look up, since a group missing one spelling would
        exclude documents that satisfy the needle through it.

        One entry per needle rather than one combined expression: the caller has
        to union each needle's content hits with that needle's TITLE hits before
        intersecting, because the gate is per-needle across title OR content. A
        pre-intersected set cannot be corrected for titles afterwards.
        """
        out: list[tuple[int, str, str]] = []
        for pos, needle in enumerate(needles):
            if not needle.required:
                continue
            spellings = (needle.text, *needle.alts)
            text = needle.text
            if (
                len(spellings) == 1
                and len(text) < _MIN_TRIGRAM_CHARS
                and all(map(is_cjk_char, text))
            ):
                # A one- or two-character CJK word: every one of its characters
                # must be in the document. Space-separated characters are an
                # implicit AND over the per-character tokens; adjacency is left to
                # the scorer's substring check, so this stays a superset.
                if all(map(_is_unicode61_token_char, text)):
                    out.append((pos, "session_cjk", " ".join(text)))
                # Otherwise the needle holds a kana punctuation or symbol mark
                # (the middle dot U+30FB, U+309B, U+30A0). unicode61 treats it as
                # a separator, so MATCH would return no rows and drop real hits;
                # it is left to the exact scoring pass instead.
                continue
            if any(len(s) < _MIN_TRIGRAM_CHARS for s in spellings):
                continue
            out.append((pos, "session_fts", _or_group(spellings)))
        return out

    @staticmethod
    def answers_presence_exactly(needle: "SearchNeedle") -> bool:
        """Whether this needle's candidate set is EXACTLY the sessions holding it.

        :meth:`_lookups` only promises a superset, which is all the gate needs.
        Counting how many sessions contain a needle needs the exact set, and two
        lookups give more: a two-character CJK word matches its characters
        anywhere in the document, and a digit-bounded number matches inside a
        longer number. Every other lookup is a substring test on the same folded
        text ``count_needle`` reads.
        """
        if needle.digit_bounded or not SessionSearchIndex._lookups([needle]):
            return False
        return not (len(needle.text) == 2 and all(map(is_cjk_char, needle.text)))

    @staticmethod
    def _candidates_from(
        conn: sqlite3.Connection, lookups: list[tuple[int, str, str]]
    ) -> dict[int, set[str]]:
        """Run *lookups* through an already-open connection."""
        out: dict[int, set[str]] = {}
        for pos, table, expr in lookups:
            # An IN list, not a join: joined, SQLite may pick a plan that scans every
            # entry once per hit (seconds on a large index). This reads each entry at
            # most once, and by ``_ENTRY_ROWID_INDEX_SQL`` once a sync has built it.
            rows = conn.execute(
                "SELECT session_key FROM session_entry WHERE fts_rowid IN"
                f" (SELECT rowid FROM {table} WHERE {table} MATCH ?)",
                (expr,),
            ).fetchall()
            out[pos] = {r[0] for r in rows}
        return out

    def shortlist(
        self, stats: dict[str, os.stat_result], needles: Sequence["SearchNeedle"]
    ) -> tuple[dict[str, IndexRow], dict[int, set[str]] | None]:
        """Freshness and candidates, read from ONE database snapshot.

        Reading them separately races the backfill, and the race silently drops a
        result. A row present when freshness is read and dropped before the
        candidate lookups leaves its session BOTH vouched for (so the caller does
        not treat it as unvouched) and absent from every candidate set (so the
        caller excludes it) — losing a session the scan path would have returned.
        The backfill drops rows for sessions that left ITS window snapshot, and a
        session at the window boundary is routinely in one snapshot and out of the
        other, so this is an ordinary interleaving rather than a rare one.

        Swapping the two calls does not fix it, it only moves the hole to a row
        that ARRIVES between them: that session would be absent from candidates
        and present in freshness, and excluded just the same. One snapshot is the
        fix. WAL gives a read transaction a stable view, so both answers describe
        the same index state and the caller's ``unvouched`` set is derived from it.

        Returns ``({}, None)`` when unavailable or on error, which degrades the
        caller to a full scan rather than to a wrong answer.
        """
        if not self.available:
            return ({}, None)
        lookups = self._lookups(needles)
        try:
            conn = self._ensure_open()
            conn.execute("BEGIN")
            try:
                fresh = self._fresh_from(conn, stats) if stats else {}
                candidates = self._candidates_from(conn, lookups) if lookups else None
                return (fresh, candidates)
            finally:
                conn.execute("COMMIT")
        except Exception:
            return ({}, None)

    def document(
        self, rowid: int, session_key: str, digest: str | None = None
    ) -> tuple[int, str] | None:
        """Return ``(doc_chars, folded)`` for *rowid*, but only if it is still *session_key*'s.

        The rowid alone is not an identity. SQLite reuses a freed rowid, and the
        backfill frees them: when the oldest in-window session departs it drops the
        row holding the current max ``fts_rowid``, and the next ``sync`` can reuse
        that number for a different session. A caller holding a rowid from an
        earlier snapshot would then be handed ANOTHER session's text and score its
        own session against it -- silently dropping or misranking a hit the scan
        path returns, which is exactly the equivalence guarantee this index exists
        to preserve.

        So the key is part of the lookup, matching the guard :meth:`iter_raw_texts`
        already applies on the snippet path. A mismatch answers ``None``, which
        sends the caller back to reading the transcript.

        With *digest*, the row must also still carry that content digest, read
        in the same statement as the text, so a caller memoizing results under
        the digest never files them against text the digest does not name.
        """
        if not self.available:
            return None
        try:
            row = (
                self._ensure_open()
                .execute(
                    "SELECT e.doc_chars, f.folded, e.digest FROM session_fts f"
                    " JOIN session_entry e ON e.fts_rowid = f.rowid"
                    " WHERE f.rowid=? AND e.session_key=?",
                    (rowid, session_key),
                )
                .fetchone()
            )
        except Exception:
            return None
        if row is None:
            return None
        if digest is not None and bytes(row[2]).hex() != digest:
            return None
        return (int(row[0]), row[1] or "")

    # ------------------------------------------------------------ maintenance

    def optimize(self) -> bool:
        """Merge segments and reclaim the pages a delete left behind.

        Returns whether the whole job ran, the WAL truncate included.

        Two separate jobs, both on this slow cadence rather than per write.

        Merging: FTS5 removes a row by writing a delete marker into a new segment,
        so a long-lived index pays for its own history on every query until
        segments merge.

        Reclaiming: a dropped row's trigram postings survive the DELETE. Only the
        content table's pages are zeroed by ``secure_delete``; the tombstoned
        postings sit in segment pages that are not freed, so 3-character fragments
        of a deleted session's text stay readable in the file. Measured on a small
        index seeded with noise plus one doomed session carrying a unique word:

            optimize only        fragments 2 -> 2
            VACUUM only          fragments 2 -> 2
            optimize + VACUUM    fragments 2 -> 0
            rebuild              fragments 2 -> 0

        So the merge alone does NOT reclaim them and neither does ``VACUUM`` alone;
        the pair does, and only once a checkpoint follows. In WAL mode ``VACUUM``
        writes the rewritten database into the WAL, so the old pages stay in the main
        file until a checkpoint replaces them -- measured per file, the fragments sit
        in the db after the VACUUM and are gone after the truncate. All three rewrite
        the whole index, which at the measured 513 MB is not something an interactive
        delete can pay -- so :meth:`drop` does the part that is cheap and bounded
        (zeroing the content pages, truncating the WAL) and this pass bounds the
        fragments' lifetime to one maintenance interval.
        """
        if not self.available:
            return False
        try:
            conn = self._ensure_open()
            with conn:
                conn.execute("INSERT INTO session_fts(session_fts) VALUES('optimize')")
                conn.execute("INSERT INTO session_cjk(session_cjk) VALUES('optimize')")
            # Outside the transaction: neither VACUUM nor a checkpoint runs inside one.
            conn.execute("VACUUM")
            return self._truncate_wal(conn)
        except Exception:
            # A failed pass runs again at the next maintenance interval.
            return False

    def optimize_if_written(self, last: tuple[int, int, int] | None) -> tuple[int, int, int] | None:
        """Run :meth:`optimize` unless no commit landed since the one that returned *last*.

        Returns the marker to pass to the next call. An index nobody has written
        since a complete optimize holds no tombstone and no freed page, so
        rewriting it again would only cost the disk. The marker pairs the
        ``PRAGMA data_version`` read BEFORE the optimize (another connection's
        commit while it runs still counts as a change) with this connection's
        ``total_changes`` after it (its own writes do not). ``None`` after a
        failed or partial optimize, or when the marker cannot be read, so the
        next call optimizes.
        """
        before = self._change_marker()
        if before is not None and before == last:
            return last
        if not self.optimize():
            return None
        after = self._change_marker()
        if before is None or after is None or after[0] != before[0]:
            return None
        return before[0], before[1], after[2]

    def _change_marker(self) -> tuple[int, int, int] | None:
        """``(connection id, PRAGMA data_version, total_changes)`` for this thread's connection.

        ``data_version`` moves when ANOTHER connection commits and ``total_changes``
        counts this connection's own writes; both restart on a new connection,
        hence its identity. ``None`` when it cannot be read.
        """
        if not self.available:
            return None
        try:
            conn = self._ensure_open()
            version = conn.execute("PRAGMA data_version").fetchone()[0]
            return id(conn), int(version), conn.total_changes
        except Exception:
            return None

    def close(self) -> None:
        """Release the CALLING thread's connection.

        Per-thread by construction, so this cannot close another thread's handle;
        a thread that never opened one has nothing to close. Connections belonging
        to threads that have exited are released when their ``threading.local``
        storage is collected.
        """
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None


def _or_group(spellings: Sequence[str]) -> str:
    """FTS5 MATCH expression satisfied by any one of *spellings*."""
    quoted = " OR ".join('"' + s.replace('"', '""') + '"' for s in spellings)
    return f"({quoted})"


class ChunkDecodeError(ValueError):
    """A stored text chunk could not be decoded back into message texts."""


def _chunk_texts(texts: Sequence[str]) -> list[tuple[int, bytes]]:
    """``(first message position, compressed JSON list)`` for each chunk of *texts*.

    Chunks hold whole messages and close once they reach ``_TEXT_CHUNK_CHARS``
    characters, so their concatenation in ``first_msg`` order is *texts*.
    """
    out: list[tuple[int, bytes]] = []
    start = 0
    size = 0
    for pos, text in enumerate(texts):
        size += len(text)
        if size >= _TEXT_CHUNK_CHARS:
            out.append((start, _encode_chunk(texts[start : pos + 1])))
            start = pos + 1
            size = 0
    if start < len(texts) or not texts:
        out.append((start, _encode_chunk(texts[start:])))
    return out


def _encode_chunk(texts: Sequence[str]) -> bytes:
    # ``surrogatepass`` on both sides keeps a lone surrogate in a message: the raw
    # texts must round-trip exactly, or a snippet would differ from the scan
    # path's. Bytes without one are plain UTF-8, so stored rows read unchanged.
    payload = json.dumps(list(texts), ensure_ascii=False).encode("utf-8", "surrogatepass")
    return zlib.compress(payload, 6)


def _decode_chunk(blob: bytes) -> list[str] | None:
    try:
        texts = json.loads(zlib.decompress(blob).decode("utf-8", "surrogatepass"))
    except Exception:
        return None
    return texts if isinstance(texts, list) else None


def _iter_chunks(blobs: list[bytes]) -> Iterator[str]:
    for blob in blobs:
        part = _decode_chunk(blob)
        if part is None:
            raise ChunkDecodeError("undecodable session_text chunk")
        yield from part
