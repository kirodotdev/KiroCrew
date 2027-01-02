"""Cross-source document de-duplication for the Knowledge Base.

When the same document is ingested from more than one source -- e.g. uploaded
directly AND synced via a folder -- this collapses the duplicates down to a single
canonical copy so retrieval stops returning the same content twice.

Two-tier match (a pair is a duplicate if EITHER tier matches):
  Tier 1 (exact): identical whole-doc extracted-text ``content_hash``. Name-independent.
  Tier 2 (fuzzy): a filename near-match AND a doc-level embedding cosine >= threshold,
    compared only between docs sharing the same ``embedding_sig``. The filename gate is
    an AND -- it can only reduce false collapses, never create new ones.

Priority (which copy survives): a persistent source (a folder / obsidian_vault / quip
-- something that re-syncs) beats a transient one (a one-shot upload or chat capture);
within a class the newest ``mtime`` wins; on an ``mtime`` tie the oldest-resident copy
wins (stable, deterministic).

Action: the losing DOCUMENT is hard-deleted (its KB entry and chunk rows). Never a
source row -- a source may hold many documents, so deleting one would take the rest
with it. The underlying file on disk is never touched.

Granularity: the unit is always one document -- a ``folder_file_state`` row for folder
sources, and one content-hash group of ``items`` for everything else (uploads, chat
captures, and the aggregate artifact / agent-added sources, which hold many documents
each). All chunk rows of a document share one ``content_hash``.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import MINYEAR, date, datetime
from difflib import SequenceMatcher

from kiro_crew import _sqlite_compat
from kiro_crew.knowledge.audience import EVERYTHING, Scope, holder_audiences
from kiro_crew.sel import sel

from .embedder import bytes_to_floats

logger = logging.getLogger(__name__)

# Source types whose documents persist and re-sync on the next scan; they outrank
# transient one-shot sources (a manual upload or a chat capture) when the same
# document exists in both. A file-backed artifact source will join this set when
# that source type lands.
PERSISTENT_SOURCE_TYPES = frozenset({"local_folder", "obsidian_vault", "quip"})

# Tier-2 fuzzy match floor. Validated against a live KB: true duplicates and
# version-drift copies land at cosine >= 0.95, while same-topic-but-different docs
# top out around 0.89 -- so 0.95 separates them with margin.
DEFAULT_FUZZY_THRESHOLD = 0.95

# Scheduled-sweep guard for a pathological single-signature bucket. The fuzzy
# near-stem adjacency build is O(d^2) in the number of DISTINCT cross-source stems
# that share one embedding_sig (see _near_stem_adjacency). When a settled Library
# has re-embedded so the whole corpus lands in one signature, that build holds the
# GIL in the gateway's worker thread for a noticeable time (about 20 s at 4,000
# documents in one signature). Above this many distinct stems in a single signature
# bucket, the SCHEDULED sweep skips that bucket's near-stem adjacency (and logs one
# warning); exact-content duplicates and equal-stem fuzzy matches in the bucket are
# unaffected, as is the O(n) per-ingest ``dedup_document`` path.
#
# The cap is chosen so the worst case it still ALLOWS is a few seconds, not the
# multi-second stall a pathological Library hits: measured single-signature build
# times are about 3 s at 2,000 distinct stems and about 19 s at 4,000, so a cap at
# 4,000 would still permit a ~19 s stall. 2,000 bounds the allowed build to about
# 3 s while sitting well above a normal Library (hundreds to low thousands of
# documents), so no realistic Library changes behaviour; only a pathological
# single-signature corpus does. CLI/MCP backfill passes ``max_fuzzy_bucket=None``
# so a human-invoked full sweep is never capped.
SCHEDULED_FUZZY_BUCKET_CAP = 2000

# Filename near-match floor: ratio on the normalized stem for names that are not
# exactly equal after normalization (tolerates minor edits/typos).
_FILENAME_RATIO_FLOOR = 0.9

# Copy/duplicate filename modifiers stripped before comparison: " (1)", " (copy)",
# " - copy", " copy 2", "copy of ".
_COPY_MODIFIER_RE = re.compile(
    r"(?:\s*\(\d+\)"                   # " (1)"
    r"|\s*\(copy\)"                    # " (copy)"
    r"|\bcopy\s+of\s+"                 # "copy of " -- must precede the bare-copy branch
    r"|\s*-?\s*\bcopy\b(?:\s+\d+)?)",  # " copy", " - copy", " copy 2"
    re.IGNORECASE)
# Date-like tokens are stripped from the stem (so "Report Apr 2026" and
# "Report Dec 2025" reduce to the same stem) and then compared SEPARATELY by
# _dates_compatible -- the stem must match AND the dates must be close. Stripping
# alone is deliberately not the guard: a placeholder would make every dated
# instance of a series look identical.
_DATE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\d{4}[-_./]?\d{2}[-_./]?\d{2}"   # 20260414 / 2026-04-14
    r"|\d{1,2}[-_./]\d{1,2}(?:[-_./]\d{2,4})?"             # 4/14 / 04-14-2026
    r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*\d{0,4})"
    r"(?![A-Za-z0-9])",
    re.IGNORECASE)
_SEP_RE = re.compile(r"[\s\-_.]+")

_MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

# Two dated filenames count as the same document only if their closest date pair
# is within this many days. A few days apart (a re-save, an off-by-N-day revision,
# a cross-month-boundary nudge) is the same doc; a month or more apart is a
# distinct instance in a series (e.g. monthly program updates) and must NOT be
# collapsed. Month-only dates are pinned to mid-month (day 15), so adjacent months
# land ~30 days apart and are correctly rejected, while same-month dates pass.
_DATE_MATCH_MAX_DAYS = 7

# Date extractors used ONLY to block an over-eager fuzzy filename match -- they can
# never create a new match. ISO (2026-04-14), US numeric (04_14 / 04-14-2026), and
# month-name (Apr 2026 / Dec25 / April 29 / Apr 14 2026) forms. The (?<![A-Za-z0-9])
# / (?![A-Za-z0-9]) boundaries (rather than \b) treat "_" as a separator, so
# underscore-delimited names like "Status_Apr_2026" are not invisible to the gate.
_ISO_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d{4})[-_./]?(\d{2})[-_./]?(\d{2})(?![A-Za-z0-9])")
_NUM_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d{1,2})[-_./](\d{1,2})(?:[-_./](\d{2,4}))?(?![A-Za-z0-9])")
_MONTH_NAME_RE = re.compile(
    r"(?<![A-Za-z0-9])(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    r"(?P<gap>\s*)(?P<n1>\d{1,4})?(?:[\s,]+(?P<n2>\d{2,4}))?",
    re.IGNORECASE)

# A second, stricter reading of the same names, used ONLY as an extra gate after
# the match above has passed, so it can reject a pair and never admit one. The
# patterns above take a month as its first three letters followed by any
# letters, so "Marketing", "Decision", "Novel" or "Marché" read as months: the
# word is stripped from the stem and taken as a date both names share, which
# can open the date gate for a monthly series or merge two different titles.
# Here a month is a real spelling that ends at a letter boundary.
_REAL_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?"
    r"|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"(?![^\W\d_])"
)
_REAL_DATE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\d{4}[-_./]?\d{2}[-_./]?\d{2}"
    r"|\d{1,2}[-_./]\d{1,2}(?:[-_./]\d{2,4})?"
    r"|" + _REAL_MONTH + r"\.?\s*\d{0,4})"
    r"(?![A-Za-z0-9])",
    re.IGNORECASE)
_REAL_MONTH_NAME_RE = re.compile(
    r"(?<![A-Za-z0-9])(" + _REAL_MONTH + r")\.?"
    r"(?P<gap>\s*)(?P<n1>\d{1,4})?(?:[\s,]+(?P<n2>\d{2,4}))?",
    re.IGNORECASE)


def _norm_year(value: int) -> int:
    """Map a 2-digit year to 20xx; leave 4-digit years untouched."""
    return 2000 + value if value < 100 else value


def _valid_iso_match(match: re.Match[str]) -> bool:
    """Return whether an ISO-shaped token has an accepted month and day."""
    return 1 <= int(match.group(2)) <= 12 and 1 <= int(match.group(3)) <= 31


@dataclass
class DocRef:
    """A single de-dup unit: a folder file, or a whole upload/chat source."""

    source_id: str
    source_type: str
    filename: str
    item_ids: list[str]
    content_hash: str | None
    embedding_sig: str | None
    recency: float          # mtime epoch (folder) or updated_at epoch (otherwise)
    resident_since: float   # earliest item created_at epoch (tiebreak)
    file_path: str | None = None  # set only for folder-file docs
    inlines: bool = False  # a folder file with an AsciiDoc include record
    edited: bool = False  # an item was edited or archived; never a loser (_has_edited_item)
    embedding: list[float] | None = field(default=None, repr=False)
    #: The audiences of every source that holds this document's items, owner and
    #: locations alike (None is Global); read once, on first use (``_readers``).
    readers: frozenset[str | None] | None = field(default=None, repr=False, compare=False)
    _norm_stem: str | None = field(default=None, repr=False, compare=False)

    def norm_stem(self) -> str:
        """``normalize_filename(self.filename)``, computed once and cached.

        The fuzzy tier compares normalized stems for every candidate pair, so
        normalizing on each comparison is O(n^2) string work. Caching it on the
        document makes it O(n). Cleared automatically whenever a fresh DocRef is
        built, since the cache lives on the instance.
        """
        if self._norm_stem is None:
            self._norm_stem = normalize_filename(self.filename)
        return self._norm_stem

    @property
    def key(self) -> tuple[str, str]:
        """Identity within the corpus, used for the collapse bookkeeping.

        The second element must distinguish DOCUMENTS, not sources: a document
        without a file path is identified by its content hash. Falling back to
        ``""`` for those would give every document in one source the same key, so
        removing one would mark them all removed and protect them all from
        deletion.
        """
        return (self.source_id, self.file_path or self.content_hash or "")


def _collapse_whitespace_runs(text: str) -> str:
    """Replace each maximal run of whitespace characters with one space.

    ``_COPY_MODIFIER_RE`` holds two adjacent whitespace quantifiers, so its cost
    grows with the cube of a whitespace run. After this pass no run is longer
    than one character, which bounds that work for any document name.
    """
    out: list[str] = []
    in_run = False
    for ch in text:
        if ch.isspace():
            if not in_run:
                out.append(" ")
                in_run = True
        else:
            out.append(ch)
            in_run = False
    return "".join(out)


def normalize_filename(name: str, date_re: re.Pattern[str] = _DATE_TOKEN_RE) -> str:
    """Lowercase, drop the extension, strip copy/date modifiers, collapse separators.

    Dates are stripped (not placeheld) so the stem captures only the title; the
    date itself is compared separately by _dates_compatible.
    """
    # A Windows local_folder source stores file_path as a backslash OS path, so
    # normalise the separator before taking the basename, or the folder prefix
    # survives into the stem and two copies of one note never collapse.
    stem = name.replace("\\", "/").rsplit("/", 1)[-1]
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    stem = _collapse_whitespace_runs(stem.lower())
    stem = _COPY_MODIFIER_RE.sub(" ", stem)
    stem = date_re.sub(" ", stem)
    stem = _SEP_RE.sub(" ", stem).strip()
    return stem


def _extract_dates(
    name: str, month_re: re.Pattern[str] = _MONTH_NAME_RE
) -> list[tuple[int | None, int, int | None]]:
    """Pull every date-like token from a filename as (year|None, month, day|None).

    Used ONLY to block a fuzzy filename match when two otherwise-similar names
    carry materially different dates; it can never create a new match.
    """
    # Normalise a Windows backslash OS path to the basename first (see
    # normalize_filename), or a date in a folder NAME would be read as the
    # file's date and wrongly block (or, with a shared folder date, wrongly
    # allow) a fuzzy collapse.
    stem = name.replace("\\", "/").rsplit("/", 1)[-1]
    out: list[tuple[int | None, int, int | None]] = []

    iso_spans: list[tuple[int, int]] = []
    for m in _ISO_DATE_RE.finditer(stem):
        iyear, imonth, iday = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if _valid_iso_match(m):
            out.append((iyear, imonth, iday))
            iso_spans.append(m.span())

    # A valid ISO date's month/day suffix is not a second, yearless date, so a
    # numeric match that falls WHOLLY inside a valid ISO span is dropped -- keeping
    # it would let reports from different years pass the date gate. The scan runs
    # on the original stem (not a masked copy) so a numeric date that only partly
    # overlaps an over-matched ISO span keeps its own explicit year, and an invalid
    # ISO-shaped token still reaches the generic numeric guard.
    for m in _NUM_DATE_RE.finditer(stem):
        ns, ne = m.span()
        if any(ns >= istart and ne <= iend for istart, iend in iso_spans):
            continue
        g1, g2 = int(m.group(1)), int(m.group(2))
        nyear: int | None = _norm_year(int(m.group(3))) if m.group(3) else None
        nmonth, nday = (g2, g1) if g1 > 12 and g2 <= 12 else (g1, g2)  # tolerate DD/MM
        if 1 <= nmonth <= 12 and 1 <= nday <= 31:
            out.append((nyear, nmonth, nday))

    for m in month_re.finditer(stem):
        mmonth = _MONTH_MAP[m.group(1).lower()[:3]]
        n1, n2, gap = m.group("n1"), m.group("n2"), m.group("gap")
        myear: int | None = None
        mday: int | None = None
        if n1 and n2:                       # "Apr 14 2026" -> day + year
            mday, myear = int(n1), _norm_year(int(n2))
        elif n1 and len(n1) == 4:           # "Apr 2026" -> 4-digit year
            myear = int(n1)
        elif n1 and not gap:                # "Dec25"/"Apr26" -> glued 2-digit year
            myear = _norm_year(int(n1))
        elif n1:                            # "April 29" -> spaced day
            mday = int(n1)
        if mday is not None and not (1 <= mday <= 31):
            mday = None
        out.append((myear, mmonth, mday))

    return out


def _date_distance_days(d1: tuple[int | None, int, int | None],
                        d2: tuple[int | None, int, int | None]) -> int:
    """Day-distance between two extracted dates. Missing year => assume the other's
    (or a common year if both lack one); missing day => mid-month (15)."""
    y1, m1, dd1 = d1
    y2, m2, dd2 = d2
    ry1 = y1 if y1 is not None else y2
    ry2 = y2 if y2 is not None else y1
    if ry1 is None:
        ry1 = 2000
    if ry2 is None:
        ry2 = 2000
    # A four-digit run read as an ISO date can name year 0000 (a zero-padded
    # counter such as "Scan_00000105"), which `date()` refuses; clamp so the
    # distance still compares month and day instead of failing the whole sweep.
    ry1 = max(ry1, MINYEAR)
    ry2 = max(ry2, MINYEAR)
    day1 = min(dd1 or 15, 28)
    day2 = min(dd2 or 15, 28)
    return abs((date(ry1, m1, day1) - date(ry2, m2, day2)).days)


def _dates_compatible(a: str, b: str, month_re: re.Pattern[str] = _MONTH_NAME_RE) -> bool:
    """False only when BOTH names carry dates and the closest pair is more than
    _DATE_MATCH_MAX_DAYS apart. If either name has no date, dates don't block."""
    da, db = _extract_dates(a, month_re), _extract_dates(b, month_re)
    if not da or not db:
        return True
    closest = min(_date_distance_days(x, y) for x in da for y in db)
    return closest <= _DATE_MATCH_MAX_DAYS


def filename_near_match(a: str, b: str) -> bool:
    """True if two filenames are "very close": their date-free stems are equal (or
    a high difflib ratio), AND -- when both carry dates -- those dates are within
    _DATE_MATCH_MAX_DAYS. The date gate stops distinct instances of a series that
    share an identical stem (e.g. "...Apr 2026" vs "...Dec25") from collapsing."""
    return _stems_near_match(normalize_filename(a), normalize_filename(b), a, b)


# A difflib ratio is 2*M/(La+Lb) with M <= min(La, Lb), so ratio <= 2*min/(La+Lb).
# For ratio >= _FILENAME_RATIO_FLOOR the two lengths must satisfy
# min/max >= floor/(2-floor). Any candidate outside that length band cannot clear
# the floor, so the bucketed sweep can skip it without changing any result.
_FILENAME_LEN_RATIO = _FILENAME_RATIO_FLOOR / (2.0 - _FILENAME_RATIO_FLOOR)


def _stems_near_match(na: str, nb: str, a: str, b: str) -> bool:
    """``filename_near_match`` on already-normalized stems ``na``/``nb``.

    Takes the raw names ``a``/``b`` too, only for the date-compatibility gate.
    Lets a caller that normalizes each stem once (the O(n) bucketed sweep) reuse
    the result instead of re-normalizing per pair.
    """
    if not na or not nb:
        return False
    if na == nb or SequenceMatcher(None, na, nb).ratio() >= _FILENAME_RATIO_FLOOR:
        # The real-month check runs second and can only reject, so dedup never
        # merges a pair the existing match keeps apart: a merge deletes the
        # loser's items. One corrected grammar in place of the existing one
        # would merge pairs it keeps apart today, since its over-broad month
        # match strips words like "Marketing" and so shortens their stems.
        return _dates_compatible(a, b) and _real_month_gate(a, b)
    return False


def _real_month_gate(a: str, b: str) -> bool:
    """The same filename and date test with only real month spellings read as
    months (see ``_REAL_MONTH``).

    Runs only after the test above has passed, so it can only reject a pair:
    the merges it allows are a subset of what that test allows on its own.
    """
    ra = normalize_filename(a, _REAL_DATE_TOKEN_RE)
    rb = normalize_filename(b, _REAL_DATE_TOKEN_RE)
    if not ra or not rb:
        return False
    if ra != rb and SequenceMatcher(None, ra, rb).ratio() < _FILENAME_RATIO_FLOOR:
        return False
    return _dates_compatible(a, b, _REAL_MONTH_NAME_RE)


def _cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _iso_to_epoch(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return 0.0


def _doc_embedding(store, doc: DocRef) -> list[float] | None:
    """Mean-pool the stored chunk embeddings of a document into one vector."""
    if doc.embedding is not None:
        return doc.embedding
    if not doc.item_ids:
        return None
    placeholders = ",".join("?" * len(doc.item_ids))
    rows = store.db.execute(
        f"SELECT embedding FROM items WHERE id IN ({placeholders}) "  # noqa: S608
        "AND embedding IS NOT NULL",
        doc.item_ids).fetchall()
    vecs = [bytes_to_floats(r["embedding"]) for r in rows if r["embedding"]]
    vecs = [v for v in vecs if v]
    if not vecs:
        return None
    dim = len(vecs[0])
    if any(len(v) != dim for v in vecs):
        return None
    pooled = [sum(v[i] for v in vecs) / len(vecs) for i in range(dim)]
    doc.embedding = pooled
    return pooled


ItemMeta = dict[str, tuple[str | None, str | None, str, bool]]


def _item_meta(store, item_ids: list[str] | None = None) -> ItemMeta:
    """``item_id -> (content_hash, embedding_sig, created_at, edited)`` in one read.

    With no *item_ids* it covers every item, which is what ``enumerate_docs``
    needs: one query for the whole Library instead of one per document.
    """
    sql = ("SELECT id, content_hash, embedding_sig, created_at, "
           "created_at <> updated_at AS edited FROM items")
    args: list[str] = []
    if item_ids is not None:
        if not item_ids:
            return {}
        sql += f" WHERE id IN ({','.join('?' * len(item_ids))})"
        args = list(item_ids)
    return {r["id"]: (r["content_hash"], r["embedding_sig"], r["created_at"],
                      bool(r["edited"]))
            for r in store.db.execute(sql, args)}


def _build_doc(*, source_id, source_type, filename, item_ids, file_path,
               recency, meta: ItemMeta, inlines=False) -> DocRef | None:
    if not item_ids:
        return None
    # Sorted ids give the order the former ``WHERE id IN (...)`` read returned
    # rows in (the primary-key index), so the first non-empty hash is the same.
    rows = [meta[i] for i in sorted(set(item_ids)) if i in meta]
    if not rows:
        return None
    content_hash = next((h for h, _, _, _ in rows if h), None)
    embedding_sig = next((s for _, s, _, _ in rows if s), None)
    resident_since = min((_iso_to_epoch(c) for _, _, c, _ in rows), default=0.0)
    return DocRef(
        source_id=source_id, source_type=source_type, filename=filename,
        item_ids=list(item_ids), content_hash=content_hash, embedding_sig=embedding_sig,
        recency=recency or 0.0, resident_since=resident_since, file_path=file_path,
        inlines=inlines, edited=any(e for _, _, _, e in rows))


def _includers(store, source_id: str | None = None) -> set[tuple[str, str]]:
    """``(source_id, file_path)`` of every folder file with an include record."""
    sql = "SELECT source_id, file_path FROM folder_include_targets"
    args: tuple[str, ...] = ()
    if source_id is not None:
        sql += " WHERE source_id = ?"
        args = (source_id,)
    try:
        return {(r["source_id"], r["file_path"]) for r in store.db.execute(sql, args)}
    except Exception:  # pragma: no cover - table absent on an old schema
        return set()


def _doc_labels(store) -> dict[str, str]:
    """``item_id -> document display name`` for aggregate-source documents.

    An aggregate source's name ("Artifacts", "Auto-added") says nothing about
    which document a chunk belongs to, and the fuzzy tier gates on the filename,
    so the per-document name recorded in the item-state tables is what has to be
    carried. Keyed by item id rather than by content hash on purpose: the state
    tables hash the text as submitted, while ``items.content_hash`` hashes the
    reader's OUTPUT, and those differ whenever the reader transforms the input
    (html prose extraction). Item ids are exact either way.
    """
    labels: dict[str, str] = {}
    for table in ("artifact_item_state", "agent_item_state"):
        try:
            rows = store.db.execute(
                f"SELECT item_ids, name FROM {table}").fetchall()  # noqa: S608
        except Exception:
            # A table that cannot be read adds no labels; the loop goes on to the next.
            continue
        for r in rows:
            if not r["name"]:
                continue
            try:
                ids = json.loads(r["item_ids"] or "[]")
            except (TypeError, ValueError):
                continue
            for iid in ids:
                labels[iid] = r["name"]
    return labels


def enumerate_docs(store) -> list[DocRef]:
    """Build the de-dup unit list: one DocRef per DOCUMENT."""
    docs: list[DocRef] = []
    folder_source_ids: set[str] = set()
    meta = _item_meta(store)
    folder_rows = store.db.execute(
        "SELECT ffs.source_id, ffs.file_path, ffs.item_ids, ffs.mtime, s.source_type "
        "FROM folder_file_state ffs JOIN sources s ON s.id = ffs.source_id "
        "WHERE ffs.status = 'done'").fetchall()
    includers = _includers(store)
    for r in folder_rows:
        folder_source_ids.add(r["source_id"])
        item_ids = json.loads(r["item_ids"] or "[]")
        doc = _build_doc(
            source_id=r["source_id"], source_type=r["source_type"],
            filename=r["file_path"].rsplit("/", 1)[-1], item_ids=item_ids,
            file_path=r["file_path"], recency=r["mtime"], meta=meta,
            inlines=(r["source_id"], r["file_path"]) in includers)
        if doc:
            docs.append(doc)

    # Every other source type: one DocRef per DOCUMENT, grouped by the
    # whole-document content_hash that every chunk of a document carries.
    #
    # A source is not a dedup unit. For an aggregate source (artifacts,
    # agent-added) one unit per source carries only its FIRST item's hash, so a
    # match makes the whole library the loser and cascade-deletes every document
    # in it -- and the carve-out that would guard against that costs those
    # documents any de-duplication at all. With no source-level unit, no guard is
    # needed and every source type behaves the same way.
    labels = _doc_labels(store)

    # An aggregate source keeps a row per document, and THAT is the unit -- not
    # (source, content_hash). Two distinct artifacts can hold identical text, and
    # grouping by hash fuses them into one reference spanning both documents' items:
    # a later collapse then treats them as a single thing, so removing one takes the
    # other's indexed copy with it. Enumerating from the state rows keeps them
    # independent, which is the whole point of a per-document unit.
    claimed: set[str] = set()
    for table, name_col in (("artifact_item_state", "slug"),
                            ("agent_item_state", "name")):
        try:
            state_rows = store.db.execute(
                f"SELECT st.source_id, st.slug, st.item_ids, st.updated_at, "  # noqa: S608
                f"st.content_hash AS row_hash, st.{name_col} AS label, s.source_type "
                f"FROM {table} st JOIN sources s ON s.id = st.source_id").fetchall()
        except Exception:  # pragma: no cover - table absent on an old schema
            continue
        for r in state_rows:
            try:
                ids = [i for i in json.loads(r["item_ids"] or "[]") if i]
            except (TypeError, ValueError):
                ids = []
            if not ids:
                continue  # a row that owns nothing is not a document to dedup
            claimed.update(ids)
            if table == "agent_item_state" and not r["row_hash"]:
                # Recovered crash residue (``_adopt_agent_sole_copy_residue``):
                # the group may mix chunks of several attempts and none is proven
                # complete, so no single hash describes it and a match on any one
                # of them could delete a version nothing else holds. It stays
                # claimed, so the hash fallback below does not enumerate it
                # either, until the document's next add replaces the group.
                continue
            doc = _build_doc(
                source_id=r["source_id"], source_type=r["source_type"],
                filename=(r["label"] or r["slug"]), item_ids=ids, file_path=None,
                recency=_iso_to_epoch(r["updated_at"]), meta=meta)
            if doc:
                docs.append(doc)

    # Anything an aggregate row does not claim (legacy items, source types with no
    # per-document registry) still needs covering, so it falls back to the hash
    # grouping -- now only over the unclaimed remainder.
    rows = store.db.execute(
        "SELECT i.source_id, s.source_type, s.name AS source_name, s.updated_at, "
        "group_concat(i.id) AS item_ids "
        "FROM items i JOIN sources s ON s.id = i.source_id "
        "WHERE i.content_hash IS NOT NULL AND i.content_hash != '' "
        "GROUP BY i.source_id, i.content_hash").fetchall()
    for r in rows:
        if r["source_id"] in folder_source_ids:
            continue  # its documents are enumerated per-file above
        item_ids = [i for i in (r["item_ids"] or "").split(",")
                    if i and i not in claimed]
        if not item_ids:
            continue
        filename = next((labels[i] for i in item_ids if i in labels), r["source_name"])
        doc = _build_doc(
            source_id=r["source_id"], source_type=r["source_type"],
            filename=filename, item_ids=item_ids, file_path=None,
            recency=_iso_to_epoch(r["updated_at"]), meta=meta)
        if doc:
            docs.append(doc)
    return docs


def _readers(store, doc: DocRef) -> frozenset[str | None]:
    """Who reads *doc* now: the audiences of all its holders (``audience.holder_audiences``)."""
    if doc.readers is None:
        doc.readers = holder_audiences(store.db, doc.item_ids)
    return doc.readers


def _is_persistent(source_type: str) -> bool:
    return source_type in PERSISTENT_SOURCE_TYPES


# Extraction-quality ranking, used ONLY to choose the survivor when a CROSS-FORMAT
# duplicate collapses (e.g. the same document ingested as both .docx and .pdf). A
# higher rank means cleaner extracted text and therefore better retrieval recall:
# raw text/markdown is verbatim, .docx preserves heading structure and paragraph
# boundaries, .html is decent, .pdf loses structure and carries page-header/footer/
# line-wrap chrome, and .pptx text is fragmentary. Extensions absent from the map get
# DEFAULT_FORMAT_RANK. This never changes WHICH pairs collapse -- only which copy of
# an already-matched pair survives.
FORMAT_RECALL_RANK = {
    "txt": 100, "text": 100, "md": 100, "markdown": 100,
    "docx": 80,
    "html": 70, "htm": 70,
    "pptx": 40,
    "pdf": 30,
}
DEFAULT_FORMAT_RANK = 60


def _file_ext(name: str) -> str:
    """Lowercased filename extension without the dot ('' if the name has none)."""
    # Normalise a Windows backslash OS path to the basename first (see
    # normalize_filename), so a '.' in a folder name is not read as an extension.
    stem = name.replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in stem:
        return ""
    return stem.rsplit(".", 1)[-1].lower()


def _format_rank(filename: str) -> int:
    return FORMAT_RECALL_RANK.get(_file_ext(filename), DEFAULT_FORMAT_RANK)


def pick_winner(a: DocRef, b: DocRef) -> tuple[DocRef, DocRef]:
    """Return (winner, loser): persistent > transient; then -- for a CROSS-FORMAT
    pair only -- the better-recall format (so a .docx beats a .pdf of the same
    content regardless of which was added more recently); then newest recency; then
    oldest-resident; then a stable key order as the final deterministic tiebreak.

    The format-rank step is gated on the two docs having different extensions, so
    same-format pairs fall straight through to the original recency ordering with an
    unchanged winner. It sits ABOVE recency because a collapsing cross-format pair is
    near-identical content (cosine >= the fuzzy floor AND a compatible filename date),
    so 'which format extracts cleaner' is a better signal than 'which file happened to
    land in the folder last'."""
    pa, pb = _is_persistent(a.source_type), _is_persistent(b.source_type)
    if pa != pb:
        return (a, b) if pa else (b, a)
    if _file_ext(a.filename) != _file_ext(b.filename):
        ra, rb = _format_rank(a.filename), _format_rank(b.filename)
        if ra != rb:
            return (a, b) if ra > rb else (b, a)
    if a.recency != b.recency:
        return (a, b) if a.recency > b.recency else (b, a)
    if a.resident_since != b.resident_since:
        return (a, b) if a.resident_since < b.resident_since else (b, a)
    return (a, b) if a.key <= b.key else (b, a)


def _match_reason(store, a: DocRef, b: DocRef, threshold: float) -> str | None:
    """Return "exact" / "fuzzy:<cosine>" if a and b are duplicate documents, else None.

    A collapse hands the winner's text to every holder of the loser, owner and
    locations alike, so two documents pair only when the same audiences read
    both: otherwise one bot's text would reach Global or another bot
    (``knowledge/audience.py``). Each audience keeps its own copy. The holders
    are read only for a pair whose content matches, so a sweep pays for them per
    match, not per document.
    """
    reason = _content_match_reason(store, a, b, threshold)
    if reason is None or _readers(store, a) != _readers(store, b):
        return None
    return reason


def _content_match_reason(store, a: DocRef, b: DocRef, threshold: float) -> str | None:
    """:func:`_match_reason` on content alone, before who reads each document."""
    if a.key == b.key:
        return None
    # De-duplication is a CROSS-SOURCE operation. Within one source there is no
    # second holder to hand the surviving copy to, so a collapse destroys the loser's
    # items outright, and the marker it leaves behind names the very source the row
    # already lives in -- so the revive hook, which fires when the MARKED source goes
    # away, can never run. Together with the mtime gate that keeps an unedited file
    # from being re-read, removing the survivor takes the content out of the Library
    # while the duplicate file is still on disk, with nothing able to bring it back.
    # Two identical files in one watched folder (a LICENSE and a vendored copy of it)
    # are two files; indexing both is honest, and the space a collapse would save is
    # not worth losing the document. Duplicates WITHIN an aggregate are refused
    # earlier and more cheaply by the pre-ingest gate's find_document_by_hash, which
    # writes no state row at all -- so nothing legitimate is given up here.
    if a.source_id == b.source_id:
        return None
    # Two references to ONE physical item set are not two documents. Their keys can
    # differ (the first element is the source), so the key test above does not catch
    # it, and their hashes are necessarily equal because both were read from the same
    # rows -- an exact match whose collapse would delete the surviving copy's items.
    if set(a.item_ids) & set(b.item_ids):
        return None
    if a.content_hash and b.content_hash and a.content_hash == b.content_hash:
        return "exact"
    # A fuzzy collapse moves the loser's claim onto items under the WINNER's hash,
    # and nothing records that hash. An includer must be able to release its claim
    # when one of its targets leaves the walk, and it releases by its own text
    # hash, so it is never paired by the fuzzy tier. The exact tier is safe: both
    # hashes are the same.
    if a.inlines or b.inlines:
        return None
    if not _stems_near_match(a.norm_stem(), b.norm_stem(), a.filename, b.filename):
        return None
    if not a.embedding_sig or a.embedding_sig != b.embedding_sig:
        return None
    ea, eb = _doc_embedding(store, a), _doc_embedding(store, b)
    cos = _cosine(ea, eb)
    if cos >= threshold:
        return f"fuzzy:{cos:.4f}"
    return None


@dataclass
class DedupAction:
    winner: DocRef
    loser: DocRef
    reason: str


def find_duplicates(store, docs: list[DocRef], threshold: float,
                    *, max_fuzzy_bucket: int | None = None) -> list[DedupAction]:
    """Greedy pairwise collapse. Each loser is removed from further consideration, and a
    document that has already won a collapse is protected from later becoming a loser --
    so a deleted document's designated survivor is never itself deleted, and content
    always survives in exactly one copy. A document with an edited item is never a
    loser either; it stays in play, so a plain copy can still collapse onto another.

    Candidates are generated per document and consumed immediately, instead of
    comparing (or storing) every one of the ``n*(n-1)/2`` pairs. A ``_CandidateIndex``
    built once in O(n) memory yields, for each ``i`` in order, the ``j > i`` that
    could match: documents sharing ``i``'s ``content_hash`` (the exact tier) or,
    within ``i``'s ``embedding_sig`` bucket, documents whose filename stem near-matches
    (the fuzzy tier). Every surfaced pair is still fully re-checked by
    ``_match_reason``, and no pair that would collapse is ever skipped, so the action
    list is identical to the dense O(n^2) scan -- same pairs, same order. The whole
    pair graph is never retained, so a corpus of thousands of same-stem cross-source
    files cannot exhaust memory. See ``_CandidateIndex``.

    ``max_fuzzy_bucket`` is the one exception to "identical to the dense scan": on a
    scheduled pass it drops the near-filename-match tier for a single ``embedding_sig``
    bucket with more distinct stems than the cap (exact-content and identical-stem
    matches are kept). Left ``None`` -- the default, used by the CLI/MCP backfill --
    the result is exactly the dense scan's.
    """
    actions: list[DedupAction] = []
    removed: set[tuple[str, str]] = set()
    survivors: set[tuple[str, str]] = set()  # designated winners; must not be deleted
    index = _CandidateIndex(docs, max_fuzzy_bucket=max_fuzzy_bucket)
    for i in range(len(docs)):
        if docs[i].key in removed:
            continue
        for j in index.candidates_after(i):
            if docs[j].key in removed:
                continue
            reason = _match_reason(store, docs[i], docs[j], threshold)
            if not reason:
                continue
            winner, loser = pick_winner(docs[i], docs[j])
            if loser.key in survivors:
                # Deleting this loser would orphan an earlier loser whose survivor it
                # is. Leave the pair uncollapsed (a stray duplicate is far better than
                # deleting every copy).
                continue
            if loser.edited:
                continue  # the winner does not carry the person's edit
            actions.append(DedupAction(winner=winner, loser=loser, reason=reason))
            removed.add(loser.key)
            survivors.add(winner.key)
            if docs[i].key in removed:
                break  # docs[i] itself lost; stop pairing it
    return actions


class _CandidateIndex:
    """Generates, per document, the higher-indexed documents worth comparing to it.

    Built once in O(n) memory. ``candidates_after(i)`` returns the sorted ``j > i``
    that are the UNION of the only two ways ``_match_reason`` can return a reason:

      * exact tier -- ``j`` shares ``i``'s non-empty ``content_hash`` (a hash bucket);
      * fuzzy tier -- ``j`` shares ``i``'s non-empty ``embedding_sig`` AND their
        filename stems near-match. Equal stems share a stem bucket; non-equal stems
        are linked through an adjacency map built once per sig bucket with a chain of
        exact upper bounds on ``SequenceMatcher.ratio()`` (length band, then a
        character-multiset bound, then ``max(ratio(a,b), ratio(b,a))``).

    A candidate is dropped when ``_match_reason``'s own cheap guards would reject it
    anyway -- same source, or shared item id. Those checks are exact and
    name-independent, so dropping changes no result. The list for a single ``i`` is
    the only pair collection that exists at once: the full ``n*(n-1)/2`` graph is
    never materialized, so thousands of same-stem cross-source files cannot exhaust
    memory the way retaining every pair would.
    """

    def __init__(self, docs: list[DocRef], *, max_fuzzy_bucket: int | None = None) -> None:
        self._docs = docs
        self._item_sets = [set(d.item_ids) for d in docs]

        # Exact tier: content hash -> ascending member indices.
        self._by_hash: dict[str, list[int]] = {}
        for idx, d in enumerate(docs):
            if d.content_hash:
                self._by_hash.setdefault(d.content_hash, []).append(idx)

        # Fuzzy tier: (sig -> stem -> ascending member indices). The stem map is
        # O(n) in size. The per-sig adjacency map (stem -> near-but-not-equal stems)
        # stores only stem->stem links, never document pairs, but its link count is
        # worst-case quadratic in the number of DISTINCT near-matching stems that
        # share a signature and span more than one source (see _near_stem_adjacency).
        self._sig_stems: dict[str, dict[str, list[int]]] = {}
        # Per sig, the set of source ids each stem's documents come from. A stem whose
        # documents all live in one source can only pair with another stem in a
        # DIFFERENT source: _can_match rejects same-source pairs. So the adjacency
        # matcher is run only when two stems' combined source set has more than one
        # source, which keeps a watched folder of similarly named same-source files
        # (dated notes, numbered exports) out of the quadratic SequenceMatcher work.
        self._sig_stem_sources: dict[str, dict[str, set[str]]] = {}
        for idx, d in enumerate(docs):
            if not d.embedding_sig:
                continue
            s = d.norm_stem()
            if not s:
                continue
            self._sig_stems.setdefault(d.embedding_sig, {}).setdefault(s, []).append(idx)
            self._sig_stem_sources.setdefault(d.embedding_sig, {}).setdefault(
                s, set()).add(d.source_id)
        self._sig_adjacency: dict[str, dict[str, list[str]]] = {}
        for sig, stems in self._sig_stems.items():
            distinct_stems = len(stems)
            if max_fuzzy_bucket is not None and distinct_stems > max_fuzzy_bucket:
                # Pathological single-signature bucket on a SCHEDULED pass: the
                # near-stem adjacency build is O(distinct_stems^2) and would hold the
                # GIL for a noticeable time. Skip it for this bucket (equal-stem and
                # exact-content matches still collapse); warn once naming the count
                # and threshold so the skip is observable.
                logger.warning(
                    "Scheduled knowledge dedup: skipping the near-filename-match pass "
                    "for an embedding-signature group of %d distinct document names "
                    "(above the %d cap) to avoid stalling the gateway; exact-content "
                    "and identical-name duplicates in this group are still collapsed. "
                    "Run `kiro-crew knowledge dedup` manually for a full near-match "
                    "pass.", distinct_stems, max_fuzzy_bucket)
                self._sig_adjacency[sig] = {}
                continue
            self._sig_adjacency[sig] = _near_stem_adjacency(
                list(stems), self._sig_stem_sources[sig])

    def _can_match(self, a: int, b: int) -> bool:
        da, db = self._docs[a], self._docs[b]
        if da.source_id == db.source_id:
            return False
        return not (self._item_sets[a] & self._item_sets[b])

    def candidates_after(self, i: int) -> list[int]:
        d = self._docs[i]
        found: set[int] = set()

        if d.content_hash:
            for j in self._by_hash.get(d.content_hash, ()):
                if j > i and self._can_match(i, j):
                    found.add(j)

        if d.embedding_sig:
            buckets = self._sig_stems.get(d.embedding_sig)
            if buckets is not None:
                stem = d.norm_stem()
                near = self._sig_adjacency.get(d.embedding_sig, {}).get(stem, ())
                for other_stem in (stem, *near):
                    for j in buckets.get(other_stem, ()):
                        if j > i and self._can_match(i, j):
                            found.add(j)

        return sorted(found)


def _near_stem_adjacency(
        stems: list[str], stem_sources: dict[str, set[str]]) -> dict[str, list[str]]:
    """Map each stem to the OTHER, non-equal stems whose filename near-matches it.

    ``stem_sources`` maps each stem to the set of ``source_id``s its documents come
    from. A stem pair is only worth comparing when the UNION of the two stems' source
    sets holds more than one source: ``_match_reason`` rejects same-source pairs
    before any filename work, so a pair of stems that live entirely in one source can
    never collapse. Skipping those keeps a watched folder of similarly named files
    (dated meeting notes, numbered exports), all in one source, out of the
    ``SequenceMatcher`` work and out of the adjacency map -- the regression this guard
    fixes, where such a folder went quadratic in both CPU and stored links.

    Candidates are found with a chain of filters, each an EXACT upper bound or
    necessary condition on the value ``_match_reason`` tests, so no near-match is
    dropped:

      1. length band ``2*min/(la+lb) >= floor`` (``real_quick_ratio``, an upper
         bound) -- found by sorting the stems by length and walking a window;
      2. a character-multiset bound ``2*|A&B|/(la+lb) >= floor`` -- an upper bound on
         ``ratio`` (difflib's matched count ``M <= |Counter(a) & Counter(b)|``),
         symmetric and cheaper than running the matcher;
      3. ``max(ratio(sa, sb), ratio(sb, sa)) >= floor``.

    Step 3 takes the MAX of both argument orders on purpose. ``SequenceMatcher.ratio``
    is NOT symmetric, and ``_match_reason`` compares the stems in doc-index order,
    not length order -- so a single-order gate could drop a pair ``_match_reason``
    collapses. autojunk (names >= 200 chars) only lowers ``ratio``, so the chain
    still holds. The map is symmetric (each near pair is linked both ways) so a
    lookup from either stem finds the other.
    """
    adjacency: dict[str, list[str]] = {}
    distinct = sorted(set(stems), key=len)
    counts = {s: Counter(s) for s in distinct}
    for p, sa in enumerate(distinct):
        la = len(sa)
        max_len = la / _FILENAME_LEN_RATIO if _FILENAME_LEN_RATIO else float("inf")
        ca = counts[sa]
        sources_a: set[str] = stem_sources.get(sa, set())
        for q in range(p + 1, len(distinct)):
            sb = distinct[q]
            lb = len(sb)
            if lb > max_len:
                break  # length-sorted: every later stem is out of band too
            # Same-source-only pairs are rejected by _match_reason anyway; never pay
            # for the matcher (or store a link) when both stems share one source.
            if len(sources_a | stem_sources.get(sb, frozenset())) <= 1:
                continue
            if (sum((ca & counts[sb]).values()) * 2.0) / (la + lb) < _FILENAME_RATIO_FLOOR:
                continue
            if max(SequenceMatcher(None, sa, sb).ratio(),
                   SequenceMatcher(None, sb, sa).ratio()) < _FILENAME_RATIO_FLOOR:
                continue
            adjacency.setdefault(sa, []).append(sb)
            adjacency.setdefault(sb, []).append(sa)
    return adjacency


def _source_is_now_empty(store, source_id: str) -> bool:
    """True when nothing is left in *source_id* -- no items, no document state.

    Decides whether the source row itself is now meaningless. A folder or
    vault source is never empty in this sense: the row is user-registered
    configuration and a watched folder with no matching files is legitimately
    empty, not orphaned.

    Answers False on any read error rather than propagating. The caller has
    already committed a document's item deletion by this point, so raising here
    would abort the sweep mid-collapse and leave the audit event unwritten; a
    source that keeps an empty row is the strictly safer failure.
    """
    try:
        row = store.db.execute(
            "SELECT source_type FROM sources WHERE id = ?", (source_id,)).fetchone()
        if not row or row["source_type"] in PERSISTENT_SOURCE_TYPES:
            return False
        if store.db.execute(
                "SELECT 1 FROM items WHERE source_id = ? LIMIT 1",
                (source_id,)).fetchone():
            return False
        # A source that OWNS no items can still HOLD documents: after a collapse it
        # is a location of the surviving copy. Cascade-deleting it here would drop
        # that location row and leave the document reachable from one source again,
        # so deleting the other one would destroy it.
        if store.db.execute(
                "SELECT 1 FROM source_locations WHERE source_id = ? LIMIT 1",
                (source_id,)).fetchone():
            return False
        for table in ("folder_file_state", "artifact_item_state", "agent_item_state"):
            if store.db.execute(
                    f"SELECT 1 FROM {table} WHERE source_id = ? LIMIT 1",  # noqa: S608
                    (source_id,)).fetchone():
                return False
    except Exception:
        logger.debug("dedup: could not determine whether source %s is empty",
                     source_id, exc_info=True)
        return False
    return True


def _has_edited_item(store, doc: DocRef) -> bool:
    """Whether the person edited or archived an item of *doc*, read from the store now.

    ``update_item`` (the dashboard's item PATCH) is the only writer that moves an
    item's ``updated_at`` after insert, so a stamp apart from ``created_at`` is
    the person's change. ``DocRef.edited`` is the same test taken when the corpus
    was read; this one runs under the collapse's write lock, for an edit since.
    """
    if not doc.item_ids:
        return False
    marks = ",".join("?" * len(doc.item_ids))
    row = store.db.execute(
        f"SELECT 1 FROM items WHERE id IN ({marks}) "  # noqa: S608
        "AND created_at <> updated_at LIMIT 1", doc.item_ids).fetchone()
    return row is not None


def _move_holders_and_delete_in_txn(store, loser: DocRef, winner: DocRef) -> None:
    """Point every holder of *loser*'s copy at *winner*'s items, then drop that copy.

    The caller holds the write lock and commits. Attach and delete are one unit, so
    no crash or concurrent writer sees the document reachable from neither copy.
    """
    # EVERY source that can reach the loser's copy has to be moved onto the winner's
    # items, not just the loser itself. Collapses chain: a third source that lost an
    # earlier round to this loser is still a location of the loser's items, and if it
    # is left behind the delete below sees a remaining holder and DETACHES instead of
    # destroying -- leaving a second live copy of the same text, searchable, with the
    # sweep reporting the duplicate as collapsed.
    holders = {loser.source_id}
    for item_id in loser.item_ids:
        holders.update(store.sources_holding_item(item_id))

    # Attach BEFORE deleting: the winner's items must already be reachable from every
    # one of those sources when the loser's copy goes. The location insert is OR
    # IGNORE, so re-attaching a pair that already exists (commonly the winner's own
    # source) is a no-op.
    for item_id in winner.item_ids:
        for holder in holders:
            store.add_source_location_in_txn(item_id, holder)

    # No owner_source_id: every holder now points at the winner, so there is nothing
    # left to preserve these items for and they are destroyed outright. Passing an
    # owner here is what caused the co-owned case to survive -- it means "this ONE
    # source's copy is gone" and degrades to a detach whenever anyone else still
    # holds the item. Safe to delete unconditionally because item_ids means "the
    # items this row owns" and no second state row may name them, so the only other
    # references were the location claims just migrated.
    store.delete_items_batch_in_txn(loser.item_ids)


def _collapse_doc(store, loser: DocRef, winner: DocRef) -> bool:
    """Collapse a duplicate DOCUMENT onto the copy that won. Never a file on disk.

    One document, several locations. The winner's items are the single stored copy;
    the loser's source becomes a LOCATION of them, so the document stays reachable
    from both and deleting either source leaves it intact (``delete_source_cascade``
    re-points ownership rather than destroying an item another source holds).

    The loser's own items go, because they are a redundant second copy of the same
    text -- keeping them would return the document twice in search, which has no
    result-collapse step. What is recorded instead is the RELATIONSHIP:
    ``merged_into_source_id`` names the winner's source, so deleting the winner can
    clear the marker and let this document be ingested again.

    The marker is a source id and never the winner's item ids. ``item_ids`` means
    "the items this row owns", and dedup derives a document's hash and embedding from
    whatever it points at -- so a row naming the winner's items would be enumerated
    as a second document over one physical item set, and collapsing that pair would
    delete the surviving copy.

    A source is still removed once provably empty -- no items and no document-state
    rows -- which keeps a one-shot upload from lingering as an empty row in the
    Sources UI. A source that still holds documents is never touched.

    A loser holding an item the person edited is left whole and the call answers
    False: the winner does not carry the edit. The check, the attach and the delete
    share one write lock (``update_item`` takes it too), so an edit made after the
    sweep chose its pairs is kept as well.
    """
    store.db.execute("BEGIN IMMEDIATE")
    try:
        edited = _has_edited_item(store, loser)
        if not edited:
            _move_holders_and_delete_in_txn(store, loser, winner)
        store.db.execute("COMMIT")
    except Exception:
        _sqlite_compat.rollback_if_open(store.db)
        raise
    if edited:
        logger.info("dedup: kept %r, an item of it was edited (duplicate of %r)",
                    loser.filename, winner.filename)
        return False
    store.mark_graph_stale()
    if loser.file_path is not None:
        store.db.execute(
            "UPDATE folder_file_state SET status = 'deduped', item_ids = '[]', "
            "merged_into_source_id = ? WHERE source_id = ? AND file_path = ?",
            (winner.source_id, loser.source_id, loser.file_path))
        store.db.commit()
        return True
    for table in ("artifact_item_state", "agent_item_state"):
        try:
            rows = store.db.execute(
                f"SELECT slug, item_ids FROM {table} WHERE source_id = ?",  # noqa: S608
                (loser.source_id,)).fetchall()
        except Exception:
            # The item deletion above is already committed, so raising here would
            # abort the sweep mid-collapse. Skipping one marker table costs a
            # re-ingest on the next pass; an exception costs the whole sweep.
            logger.debug("dedup: could not read %s for source %s", table,
                         loser.source_id, exc_info=True)
            continue
        for r in rows:
            try:
                ids = json.loads(r["item_ids"] or "[]")
            except (TypeError, ValueError):
                continue
            if not ids or not set(ids) & set(loser.item_ids):
                continue
            # The row takes the hash of the items it gave up, which is what its claim
            # is matched by: a row can name its items under another hash (a kept read).
            store.db.execute(
                f"UPDATE {table} SET status = 'deduped', item_ids = '[]', "  # noqa: S608
                "merged_into_source_id = ?, content_hash = COALESCE(?, content_hash) "
                "WHERE source_id = ? AND slug = ?",
                (winner.source_id, loser.content_hash, loser.source_id, r["slug"]))
    store.db.commit()
    if _source_is_now_empty(store, loser.source_id):
        store.delete_source_cascade(loser.source_id)
    return True


def _action_dict(action: DedupAction) -> dict:
    return {
        "loser": action.loser.filename,
        "loser_source_id": action.loser.source_id,
        "loser_file_path": action.loser.file_path,
        "winner": action.winner.filename,
        "winner_source_id": action.winner.source_id,
        "reason": action.reason,
        "items_deleted": len(action.loser.item_ids),
    }


def _audit_collapse(action: DedupAction) -> None:
    """Emit the SEL audit event + info log for a single collapse."""
    sel().log_tool_invocation(
        session_key="knowledge-dedup", agent="knowledge-dedup",
        tool_name="knowledge.dedup.collapse", outcome="ok",
        resources=(
            f"loser_source_id={action.loser.source_id} "
            # A loser is always one document, never a source: without a file
            # path it is named by its label (an artifact slug, an upload name).
            f"loser_file={action.loser.file_path or action.loser.filename} "
            f"winner_source_id={action.winner.source_id} reason={action.reason} "
            f"items_deleted={len(action.loser.item_ids)}"),
    )
    logger.info(
        "KB dedup collapsed %r into %r (%s, %d items)",
        action.loser.filename, action.winner.filename, action.reason,
        len(action.loser.item_ids))


def dedup_sweep(store, *, threshold: float = DEFAULT_FUZZY_THRESHOLD,
                apply: bool = False, certain_only: bool = False,
                max_fuzzy_bucket: int | None = None,
                scope: Scope = EVERYTHING) -> list[dict]:
    """Find (and optionally collapse) all cross-source duplicate documents.

    O(n^2) full-corpus pass intended for the one-time backfill (CLI/MCP) and the
    end-of-folder-scan sweep. For the per-ingest hot path use ``dedup_document``,
    which is O(n). Returns one result dict per matched pair describing the loser, the
    surviving winner, the match reason, and how many chunk rows would be (or were)
    deleted. ``apply=False`` is a dry-run preview that mutates nothing; ``apply=True``
    performs the hard deletes and emits a SEL audit event per collapse. Idempotent: a
    second run after an apply finds nothing.

    ``certain_only`` applies ONLY exact-content matches and reports fuzzy ones without
    acting. A collapse deletes the loser's own copy, so a wrong fuzzy match costs that
    document its unique text -- and a filename-plus-cosine match is a judgement, not a
    fact: two same-named weekly reports can clear the threshold while saying different
    things. Every result is still returned either way, so nothing is hidden.

    ``max_fuzzy_bucket`` guards the SCHEDULED pass against a pathological
    single-signature bucket: above that many distinct filename stems in one
    ``embedding_sig`` group, the near-filename-match pass for that group is skipped
    (and logged once) so the O(d^2) adjacency build cannot stall the gateway;
    exact-content and identical-name duplicates there still collapse. ``None`` (the
    default, used by the CLI/MCP backfill) never caps -- a human-invoked full sweep
    always does the complete near-match pass.

    ``scope`` leaves out every document of a source it hides, so a bot's sweep
    (``agent-dedup``) neither names nor deletes another bot's documents.
    """
    hidden = scope.source_ids(store.db)
    docs = [d for d in enumerate_docs(store) if d.source_id not in hidden]
    actions = find_duplicates(store, docs, threshold, max_fuzzy_bucket=max_fuzzy_bucket)
    results: list[dict] = []
    for action in actions:
        if apply and not (certain_only and not action.reason.startswith("exact")):
            if not _collapse_doc(store, action.loser, action.winner):
                continue  # edited after the pairs were chosen, so it was kept
            _audit_collapse(action)
        results.append(_action_dict(action))
    return results


def _build_doc_for(store, source_id: str, file_path: str | None,
                   content_hash: str | None = None) -> DocRef | None:
    """Build the DocRef for a single just-ingested document.

    Identified by *file_path* for a folder source, else by *content_hash* -- the
    caller knows which document it just wrote, so it says so. Falling back to
    "the whole source" misrepresents any source holding more than one document:
    its hash would be whichever item came back first, and a pair it won
    hard-deleted a legitimate copy against a hash describing a different
    document. With neither given, the newest document in the source is used,
    which is only a guess and exists for the manual CLI path.
    """
    s = store.db.execute(
        "SELECT name, source_type, updated_at FROM sources WHERE id = ?",
        (source_id,)).fetchone()
    if not s:
        return None
    if file_path is not None:
        row = store.db.execute(
            "SELECT item_ids, mtime FROM folder_file_state "
            "WHERE source_id = ? AND file_path = ?", (source_id, file_path)).fetchone()
        if not row:
            return None
        item_ids = json.loads(row["item_ids"] or "[]")
        return _build_doc(
            source_id=source_id, source_type=s["source_type"],
            filename=file_path.rsplit("/", 1)[-1], item_ids=item_ids,
            file_path=file_path, recency=row["mtime"],
            meta=_item_meta(store, item_ids),
            inlines=(source_id, file_path) in _includers(store, source_id))
    if not content_hash:
        row = store.db.execute(
            "SELECT content_hash FROM items WHERE source_id = ? "
            "AND content_hash IS NOT NULL AND content_hash != '' "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (source_id,)).fetchone()
        if not row:
            return None
        content_hash = row["content_hash"]
    item_ids = [r["id"] for r in store.db.execute(
        "SELECT id FROM items WHERE source_id = ? AND content_hash = ?",
        (source_id, content_hash)).fetchall()]
    if not item_ids:
        return None
    labels = _doc_labels(store)
    filename = next((labels[i] for i in item_ids if i in labels), s["name"])
    return _build_doc(
        source_id=source_id, source_type=s["source_type"], filename=filename,
        item_ids=item_ids, file_path=None, recency=_iso_to_epoch(s["updated_at"]),
        meta=_item_meta(store, item_ids))


def dedup_document(store, source_id: str, *, file_path: str | None = None,
                   content_hash: str | None = None,
                   threshold: float = DEFAULT_FUZZY_THRESHOLD,
                   apply: bool = False) -> list[dict]:
    """Dedup one just-ingested document against the existing corpus.

    O(n) per ingest (the one new document vs the rest) -- the targeted counterpart to
    the O(n^2) ``dedup_sweep`` used for the one-time backfill. A Tier-1 exact match
    keys off the indexed ``content_hash``; Tier-2 compares the new document's embedding
    against the others. Returns the collapse actions that involved this document.

    Identify the document with *file_path* (folder sources) or *content_hash*
    (everything else). A source id alone is not enough when the source holds more
    than one document.
    """
    new_doc = _build_doc_for(store, source_id, file_path, content_hash)
    if new_doc is None:
        return []
    results: list[dict] = []
    new_doc_won = False  # once the new doc absorbs a duplicate it must not be deleted
    for other in enumerate_docs(store):
        if other.key == new_doc.key:
            continue
        reason = _match_reason(store, new_doc, other, threshold)
        if not reason:
            continue
        winner, loser = pick_winner(new_doc, other)
        if loser.key == new_doc.key and new_doc_won:
            # The new doc already absorbed an earlier duplicate; deleting it now would
            # orphan that copy. Leave this pair uncollapsed.
            continue
        if loser.edited:
            continue  # the winner does not carry the person's edit
        action = DedupAction(winner=winner, loser=loser, reason=reason)
        if apply:
            if not _collapse_doc(store, loser, winner):
                continue  # edited since it was read, so it was kept
            _audit_collapse(action)
        results.append(_action_dict(action))
        if loser.key == new_doc.key:
            break  # the new document itself was collapsed; stop comparing
        new_doc_won = True
    return results
