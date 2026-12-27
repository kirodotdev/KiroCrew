"""Small, lineage-independent record history; callers own the SQL transaction.

These extension tables never convert a V1 row to the member schema. Old binaries
can still read/write their original tables. Reconciliation records such writes as
untracked instead of inventing provenance. Vectors and access counters are derived
data and do not change a content revision.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from kiro_crew import memory_v2
from kiro_crew._sqlite_compat import sqlite3

logger = logging.getLogger(__name__)

V1_ACCEPTED_REVISION_LIMIT = 20


@dataclass(frozen=True)
class CorrectionEvidence:
    """Verified transcript replacement, bound to a pre-extraction fact revision."""

    key: str
    old_value_json: str
    new_value_json: str
    revision: int
    source_ref: str
    observed_at: str


def verified_correction(
    *, key: str, before: dict, value: object, quote: object, messages: list[dict], session_key: str
) -> CorrectionEvidence | None:
    """Recognize explicit literal replacement; ambiguous natural language stays pending.

    The caller supplies the actual pre-model snapshot and user transcript, never
    a model-supplied revision or a model's description of who said something.
    """
    if not isinstance(quote, str) or not 10 <= len(quote) <= 1024:
        return None
    try:
        old = json.loads(before["value_json"])
        revision = before["record_revision"]
    except (KeyError, ValueError, TypeError):
        return None
    if not isinstance(revision, int) or revision < 1 or isinstance(value, (dict, list)):
        return None
    old_text, new_text = str(old), str(value)
    if old_text == new_text or not old_text or not new_text:
        return None
    if old_text not in quote or new_text not in quote:
        return None
    old_literal, new_literal = re.escape(old_text), re.escape(new_text)
    # Validate the complete user statement, not just the model-selected quote:
    # a substring can omit "do not", an enclosing example, or a later refusal.
    # Mixed prose stays a proposal; this recognizer is deliberately not an NLU
    # classifier that attempts to infer a sentence's surrounding authority.
    replacements = (
        rf"(?:please\s+)?replace\s+['\"]?{old_literal}['\"]?\s+with\s+['\"]?{new_literal}['\"]?\s*[.!。]?",
        rf"(?:(?:I|we)\s+)?changed?\s+from\s+{old_literal}\s+to\s+{new_literal}\s*[.!。]?",
        rf"(?:please\s+)?use\s+{new_literal}\s+instead\s+of\s+{old_literal}\s*[.!。]?",
        rf"(?:请把|请将|将|把|我已将)?\s*{old_literal}\s*(?:改为|改成|替换为|更正为)\s*{new_literal}\s*[.!。]?",
    )
    if not any(re.fullmatch(pattern, quote.strip(), re.I) for pattern in replacements):
        return None
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.get("role") != "user":
            continue
        # Never authorize an earlier correction across a newer user turn. The
        # latter may withdraw it; unsupported or injected content stays pending.
        content = message.get("content", "")
        if (
            not isinstance(content, str)
            or content.startswith(("[Cron notification", "[Subagent completion", "[auto-nudge"))
            or quote not in content
        ):
            return None
        statement = content.strip()
        if len(statement) > 1024 or not any(
            re.fullmatch(pattern, statement, re.I) for pattern in replacements
        ):
            return None
        try:
            observed = _timestamp(message.get("ts"), "observed_at")
            current_updated = _timestamp(before.get("updated_at"), "updated_at")
        except ValueError:
            return None
        if not observed or (current_updated and observed < current_updated):
            return None
        source_ref = f"{session_key}#message:{index}: {statement}"
        try:
            normalize_metadata({"source_ref": source_ref})
        except ValueError:
            # The evidence is stored as the record's source_ref and must pass
            # the same validation there; evidence it cannot hold leaves the
            # correction pending, like any unverified one.
            return None
        return CorrectionEvidence(
            key,
            before["value_json"],
            # ensure_ascii=False matches the representation set_semantic
            # persists and compares against when it verifies a correction; an
            # escaped dump can never equal the raw value_json, so a non-ASCII
            # correction would stall as a conflict proposal.
            json.dumps(value, ensure_ascii=False),
            revision,
            source_ref,
            observed,
        )
    return None


_KINDS = {"fact", "directive", "episode"}
_STATUSES = {"active", "superseded", "expired", "forgotten"}
_FIELDS = (
    "category",
    "subject",
    "predicate",
    "scope",
    "status",
    "valid_from",
    "valid_until",
    "observed_at",
    "source_ref",
)
_NOT_AN_OBJECT = "Memory metadata must be an object"
# How much of an unknown field name an error or a log line repeats.
_FIELD_NAME_CHARS = 40
_FIELD_NAMES_SHOWN = 3
_EMAIL = re.compile(
    r"(?<![\w.+-])[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+(?![\w-])"
)
_DERIVED = {"embedding", "last_accessed_at", "access_count", "id", "kind", "metadata"}
# A physical rewrite changes this clock without changing the remembered content.
# Keep it in revision snapshots as provenance, but not in the idempotency digest.
_HASH_DERIVED = _DERIVED | {"updated_at"}
# Who proposed a change, how sure it was and when it was seen are not the change:
# consolidation proposes as a new source every session, so one change re-proposed
# each time must still match the pending row.
_PROPOSAL_PROVENANCE = _HASH_DERIVED | {"source", "confidence", "source_ref", "observed_at"}


#: Every additive object, by name: :func:`ensure_schema` builds them and
#: :func:`schema_is_current` reads whether they all exist, from the one list.
_SCHEMA_OBJECTS: tuple[tuple[str, str], ...] = (
    (
        "memory_record_meta",
        """CREATE TABLE IF NOT EXISTS memory_record_meta (
            record_id TEXT PRIMARY KEY, kind TEXT NOT NULL,
            revision INTEGER NOT NULL, category TEXT NOT NULL DEFAULT '',
            subject TEXT NOT NULL DEFAULT '', predicate TEXT NOT NULL DEFAULT '',
            scope TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active',
            valid_from TEXT NOT NULL DEFAULT '', valid_until TEXT NOT NULL DEFAULT '',
            observed_at TEXT NOT NULL DEFAULT '', source_ref TEXT NOT NULL DEFAULT '',
            content_hash TEXT NOT NULL, email_addresses TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL)""",
    ),
    (
        "memory_revisions",
        """CREATE TABLE IF NOT EXISTS memory_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, record_id TEXT NOT NULL,
            revision INTEGER NOT NULL, base_revision INTEGER NOT NULL,
            status TEXT NOT NULL, operation TEXT NOT NULL, source TEXT NOT NULL,
            before_json TEXT, after_json TEXT, metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL)""",
    ),
    (
        # One token per life of a record. A fact deleted and later saved again
        # under the same key keeps its id; the token is what tells the two lives
        # apart, so a pin taken on the first never resolves to the second.
        "memory_record_incarnation",
        """CREATE TABLE IF NOT EXISTS memory_record_incarnation (
            record_id TEXT PRIMARY KEY, token TEXT NOT NULL)""",
    ),
    (
        "idx_memory_revision_record",
        "CREATE INDEX IF NOT EXISTS idx_memory_revision_record "
        "ON memory_revisions(record_id, id)",
    ),
    (
        "idx_memory_fact_identity",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_fact_identity "
        "ON memory_record_meta(scope, subject, predicate) "
        "WHERE kind IN ('fact', 'directive') AND subject <> '' AND predicate <> '' "
        "AND status = 'active'",
    ),
)


def ensure_schema(db: sqlite3.Connection) -> None:
    """Create additive tables/indexes without executescript's implicit COMMIT."""
    rebuilt = not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='memory_record_meta'"
    ).fetchone()
    for _name, statement in _SCHEMA_OBJECTS:
        db.execute(statement)
    if rebuilt:
        # A table made anew holds no metadata for rows the marker calls checked.
        invalidate_marker(db)


def schema_is_current(db: sqlite3.Connection) -> bool:
    """Whether every object :func:`ensure_schema` creates already exists. Reads only."""
    names = [name for name, _statement in _SCHEMA_OBJECTS]
    placeholders = ", ".join("?" for _ in names)
    found = db.execute(
        f"SELECT count(*) FROM sqlite_schema WHERE name IN ({placeholders})", names
    ).fetchone()[0]
    return found == len(names)


def identity_key(db: sqlite3.Connection, key: str, metadata: dict | None) -> str:
    """Return the key of the active fact holding *metadata*'s identity, else *key*.

    ``idx_memory_fact_identity`` makes the identity unique among active facts,
    so a write naming an identity another key holds must land on that key; a
    new key would INSERT a second holder. *metadata* must be normalized.
    """
    if not (metadata and metadata.get("subject") and metadata.get("predicate")):
        return key
    holder = db.execute(
        "SELECT record_id FROM memory_record_meta WHERE scope=? AND subject=? "
        "AND predicate=? AND status='active' AND kind IN ('fact','directive')",
        (metadata.get("scope", ""), metadata["subject"], metadata["predicate"]),
    ).fetchone()
    return holder[0].removeprefix("key:") if holder else key


def record_id_for(kind: str, record_id: str) -> str:
    if kind not in _KINDS or not isinstance(record_id, str) or not record_id:
        raise ValueError("Memory record kind and id are required")
    return record_id if kind == "episode" or record_id.startswith("key:") else f"key:{record_id}"


def kinds_in_record_id_space(kind: str) -> tuple[str, ...]:
    """Metadata kinds whose record ids share *kind*'s identity space."""
    if kind not in _KINDS:
        raise ValueError("Memory record kind is required")
    return ("episode",) if kind == "episode" else ("fact", "directive")


def record_identity_or_none(kind: str, record_id: Any) -> str | None:
    """The record id for a row, or ``None`` when its identity is NULL or empty.

    SQLite lets a TEXT PRIMARY KEY hold NULL and older importers wrote such
    rows; ``reconcile`` leaves them untouched rather than let one stop the
    store from opening. Read paths share that contract through this helper so a
    legacy row carries no metadata but never raises.
    """
    if not isinstance(record_id, str) or not record_id:
        return None
    return record_id_for(kind, record_id)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


#: The only column of a memory row that holds binary data by design.
_BINARY_COLUMNS = frozenset({"embedding"})


def binary_columns(row: dict | sqlite3.Row) -> list[str]:
    """The columns of *row* that hold a BLOB where text belongs, in name order.

    Kiro Crew writes text (or a number) in every column of a memory row but its
    embedding, so a BLOB anywhere else is a row edited by hand or restored from a
    damaged copy. JSON, the journal's hash and the model prompt have no form for
    bytes, and no text stands for them faithfully, so the paths that read whole rows
    (the open-time journal, the lesson reads, consolidation, the Records list) leave
    such a row out and do not change it. A write that names the row's key still
    reaches :func:`sync_record`, which cannot journal the bytes, so that write fails
    and rolls back: the row stays as stored until a person repairs it.
    """
    return sorted(
        name
        for name, value in dict(row).items()
        if name not in _BINARY_COLUMNS and isinstance(value, (bytes, bytearray, memoryview))
    )


def snapshot(row: dict | sqlite3.Row | None) -> dict | None:
    """Keep original content/provenance, excluding only derived vector/access data."""
    if row is None:
        return None
    return {key: value for key, value in dict(row).items() if key not in _DERIVED}


def content_hash(row: dict | sqlite3.Row | None) -> str:
    content = (
        None
        if row is None
        else {key: value for key, value in dict(row).items() if key not in _HASH_DERIVED}
    )
    return hashlib.sha256(_json(content).encode("utf-8")).hexdigest()


def get_record_metadata(db: sqlite3.Connection, record_id: str) -> dict:
    cursor = db.execute("SELECT * FROM memory_record_meta WHERE record_id = ?", (record_id,))
    row = cursor.fetchone()
    if row is None:
        return {}
    result = dict(zip((column[0] for column in cursor.description), row))
    result["email_addresses"] = json.loads(result["email_addresses"])
    return result


#: The statement that creates the incarnation table, for an open path that admits
#: writes but does not run :func:`ensure_schema` (an existing member database).
INCARNATION_TABLE_SQL = dict(_SCHEMA_OBJECTS)["memory_record_incarnation"]


def _new_life_id() -> str:
    """A fresh random id for one life of a record. Tests that compare two runs byte
    for byte replace it with a seeded source."""
    return secrets.token_hex(8)


def has_incarnation_table(db: sqlite3.Connection) -> bool:
    """Whether *db* keeps life ids at all; a store without the table cannot pin."""
    return bool(
        db.execute("SELECT 1 FROM sqlite_schema WHERE name='memory_record_incarnation'").fetchone()
    )


def assign_life(db: sqlite3.Connection, record_id: str) -> str:
    """The life id of *record_id*, minting one for a record that has none. The caller commits."""
    db.execute(
        "INSERT OR IGNORE INTO memory_record_incarnation (record_id, token) VALUES (?, ?)",
        (record_id, _new_life_id()),
    )
    return incarnation_of(db, record_id)


def _begin_life(db: sqlite3.Connection, record_id: str, token: str) -> None:
    """Record *token* as the id of *record_id*'s current life.

    Minted at insert and at revival, kept by every edit, and copied with the
    database into a backup, so a restored backup cannot give a later, unrelated
    record the id an old pin holds.
    """
    try:
        db.execute(
            "INSERT OR REPLACE INTO memory_record_incarnation (record_id, token) VALUES (?, ?)",
            (record_id, token),
        )
    except sqlite3.OperationalError as exc:
        # A database opened on a path that could not add the table: the write
        # still lands, and a pin on this record reads it as a token-less life.
        if "no such table" not in str(exc):
            raise
        logger.warning("memory metadata: no incarnation table; life id not kept for %s", record_id)
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='memory_record_life_note'").fetchone():
        # The trigger's notes name lives that ended before this one.
        db.execute("DELETE FROM memory_record_life_note WHERE record_id = ?", (record_id,))


def incarnation_of(db: sqlite3.Connection, record_id: str) -> str:
    """The token of *record_id*'s current life, or ``""`` for a record whose life began
    before tokens were kept (or that has no metadata row). Reads only, in one statement:
    a life the trigger began is its latest note, ahead of the table, and an
    OperationalError names no life; a store without the notes reads the table alone."""
    for sql in (
        "SELECT COALESCE((SELECT token FROM memory_record_life_note WHERE record_id = :id "
        "ORDER BY rowid DESC LIMIT 1), (SELECT token FROM memory_record_incarnation "
        "WHERE record_id = :id))",
        "SELECT token FROM memory_record_incarnation WHERE record_id = :id",
    ):
        try:
            row = db.execute(sql, {"id": record_id}).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table: memory_record_life_note" in str(exc):
                continue
            return ""
        return "" if row is None or row[0] is None else str(row[0])
    return ""


def _timestamp(value: Any, field: str) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an ISO date or timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO date or timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except OverflowError as exc:
        # An offset can move a date at the edge of the calendar past it in UTC
        # ("9999-12-31T23:59:59-05:00"): an invalid value, not a crash.
        raise ValueError(f"{field} is out of the supported date range") from exc


def describe_fields(names: list[str]) -> str:
    """Field names for an error or a log line: escaped, truncated and bounded.

    An unknown name is untrusted text (model output or a request body), so a
    message repeats at most ``_FIELD_NAME_CHARS`` characters of each and at most
    ``_FIELD_NAMES_SHOWN`` names, escaped by ``repr`` so it stays on one line.
    """
    shown = [
        repr(name[:_FIELD_NAME_CHARS]) + ("..." if len(name) > _FIELD_NAME_CHARS else "")
        for name in names[:_FIELD_NAMES_SHOWN]
    ]
    more = len(names) - len(shown)
    return ", ".join(shown) + (f" (+{more} more)" if more else "")


def normalize_metadata(metadata: dict | None) -> dict:
    """Validate a patch; canonical identity is explicit, never inferred from text.

    An unknown field is refused by name, so the error says which field the
    schema does not know.
    """
    if metadata is None:
        return {}
    if not isinstance(metadata, dict):
        raise ValueError(_NOT_AN_OBJECT)
    unknown = [str(key) for key in metadata if key not in _FIELDS]
    if unknown:
        plural = "s" if len(unknown) > 1 else ""
        raise ValueError(f"Unknown memory metadata field{plural} {describe_fields(unknown)}")
    result = {}
    for key, value in metadata.items():
        if key in {"valid_from", "valid_until", "observed_at"}:
            result[key] = _timestamp(value, key)
        elif not isinstance(value, str) or len(value) > 1024:
            raise ValueError(f"{key} must be text of at most 1024 characters")
        else:
            result[key] = value.strip() if key == "scope" else " ".join(value.split())
            if key in {"subject", "predicate", "category"}:
                result[key] = result[key].casefold()
            # Casefolding can lengthen text ("ß" -> "ss"). The bound holds for the
            # normalized value too, so a later pass over it (``sync_record``
            # normalizes again) cannot refuse what this pass accepted.
            if len(result[key]) > 1024:
                raise ValueError(f"{key} must be text of at most 1024 characters")
            # json.loads accepts a lone surrogate, which SQLite cannot encode:
            # refuse it here as this field's invalid value, not at the INSERT.
            try:
                result[key].encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError(
                    f"{key} contains unpaired surrogate characters and cannot be stored as UTF-8"
                ) from None
    if "status" in result and result["status"] not in _STATUSES:
        raise ValueError("Unknown memory status")
    if (
        result.get("valid_from")
        and result.get("valid_until")
        and result["valid_from"] >= result["valid_until"]
    ):
        raise ValueError("valid_until must be later than valid_from")
    return result


def normalize_extracted_metadata(metadata: object) -> tuple[dict, list[str]]:
    """Normalize metadata a consolidation MODEL authored; returns ``(fields, dropped)``.

    The write-side policy for metadata the model, not a caller, wrote. A field
    name outside the schema carries nothing this table can store, so it is
    dropped and returned for the caller to count and log rather than failing
    the item or the span; unknown names never reach stored metadata. The known
    fields are validated exactly as :func:`normalize_metadata` validates a
    caller's patch, so a known field with an invalid value, or metadata that is
    not an object, still raises ``ValueError`` for the caller to skip that one
    item.
    """
    if metadata is None:
        return {}, []
    if not isinstance(metadata, dict):
        raise ValueError(_NOT_AN_OBJECT)
    dropped = [str(key) for key in metadata if key not in _FIELDS]
    known = {key: value for key, value in metadata.items() if key in _FIELDS}
    return normalize_metadata(known), dropped


def _emails(row: dict | None) -> list[str]:
    if not row:
        return []
    parts = [str(row.get("text", "")), str(row.get("key", ""))]
    raw = value = row.get("value_json", "")
    try:
        value = json.loads(value) if isinstance(value, str) else value
    except (ValueError, RecursionError):
        # RecursionError: a value nested past the interpreter's limit does not
        # decode either; its stored text is still searched below.
        pass
    try:
        parts.append(_json(value))
    except (TypeError, ValueError, RecursionError):
        # A value that decodes but cannot be written back (too deep, or not JSON
        # data): search its stored text instead of failing the whole write.
        parts.append(raw if isinstance(raw, str) else "")
    # Preserve display spelling; casefold only deduplicates the search metadata.
    found = {match.group().casefold(): match.group() for match in _EMAIL.finditer(" ".join(parts))}
    return [found[key] for key in sorted(found)]


def _append_revision(
    db,
    *,
    record_id,
    revision,
    base_revision,
    status,
    operation,
    source,
    before,
    after,
    metadata,
    now,
) -> int:
    cursor = db.execute(
        "INSERT INTO memory_revisions (record_id, revision, base_revision, status, "
        "operation, source, before_json, after_json, metadata_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            record_id,
            revision,
            base_revision,
            status,
            operation,
            source,
            _json(snapshot(before)) if before is not None else None,
            _json(snapshot(after)) if after is not None else None,
            _json(metadata),
            now,
        ),
    )
    return int(cursor.lastrowid or 0)


def limit_v1_accepted_history(db: sqlite3.Connection, record_id: str | None = None) -> None:
    """Keep V1's latest accepted snapshots within the caller's transaction.

    Callers establish V1 ownership before using this helper. A normal write
    examines only its record; opening a V1 store also bounds existing journals.
    Proposal statuses, current metadata and monotonic IDs are never changed.

    The open-time pass deletes only for records already over the limit. Under
    implicit transactions any DML begins a write and takes the write lock, even
    one that matches no row, so a steady-state open must issue none.
    """
    record_ids = (
        [record_id]
        if record_id is not None
        else [
            row[0]
            for row in db.execute(
                "SELECT record_id FROM memory_revisions WHERE status = 'accepted' "
                "GROUP BY record_id HAVING count(*) > ?",
                (V1_ACCEPTED_REVISION_LIMIT,),
            )
        ]
    )
    for accepted_record_id in record_ids:
        db.execute(
            "DELETE FROM memory_revisions WHERE record_id = ? AND status = 'accepted' "
            "AND id NOT IN (SELECT id FROM memory_revisions "
            "WHERE record_id = ? AND status = 'accepted' "
            "ORDER BY id DESC LIMIT ?)",
            (accepted_record_id, accepted_record_id, V1_ACCEPTED_REVISION_LIMIT),
        )


def sync_record(
    db: sqlite3.Connection,
    *,
    kind: str,
    record_id: str,
    before: dict | None,
    after: dict | None,
    source: str = "user_explicit",
    now: str | None = None,
    metadata: dict | None = None,
    operation: str = "update",
    force_revision: bool = False,
    limit_v1_history: bool = False,
    new_value: bool = False,
) -> dict:
    """Record an accepted mutation atomically with the caller's physical write.

    No commit, savepoint, embedding or external I/O. Raises on invalid metadata
    or a duplicate explicit canonical fact identity, allowing caller rollback.
    An identical retry does not advance revision unless the caller explicitly
    resolves proposals with ``force_revision=True``. Each retained revision has
    prior provenance even when the current source changes. V1 callers bound
    accepted history; V2 callers retain every revision. ``new_value`` is set
    only by a fact write that asserts a different value; it alone drops an
    inherited validity window that has already closed.
    """
    record_id = record_id_for(kind, record_id)
    now = _timestamp(now or datetime.now(timezone.utc).isoformat(), "now")
    old = get_record_metadata(db, record_id)
    patch = normalize_metadata(metadata)
    current = {key: old.get(key, "") for key in _FIELDS}
    current["status"] = old.get("status", "active")
    current["category"] = old.get("category") or (
        "episode" if kind == "episode" else record_id.removeprefix("key:").split(".")[0]
    )
    current["observed_at"] = old.get("observed_at") or now
    current["source_ref"] = old.get("source_ref") or str(
        (after or before or {}).get("source") or source
    )
    if new_value and old.get("valid_until") and old["valid_until"] <= now:
        # A window that closed before this write cannot bound the new value it
        # writes; inheriting it would hide that value from every recall.
        current["valid_from"] = current["valid_until"] = ""
    current.update(patch)
    if after is None or after.get("is_deleted"):
        current["status"] = patch.get(
            "status",
            (
                old.get("status")
                if old.get("status") in {"superseded", "expired", "forgotten"}
                else "forgotten"
            ),
        )
    elif before and before.get("is_deleted") and "status" not in patch:
        current["status"] = "active"
    if (
        current["valid_from"]
        and current["valid_until"]
        and current["valid_from"] >= current["valid_until"]
    ):
        raise ValueError("valid_until must be later than valid_from")
    digest = content_hash(after)
    emails = _emails(after)
    if (
        not force_revision
        and old
        and old["content_hash"] == digest
        and all(old[key] == current[key] for key in _FIELDS)
    ):
        return old
    revision = int(old.get("revision", 0)) + 1
    result = dict(
        current,
        record_id=record_id,
        kind=kind,
        revision=revision,
        content_hash=digest,
        email_addresses=emails,
        updated_at=now,
    )
    columns = (
        "record_id",
        "kind",
        "revision",
        *_FIELDS,
        "content_hash",
        "email_addresses",
        "updated_at",
    )
    values = tuple(_json(emails) if key == "email_addresses" else result[key] for key in columns)
    # Read before the UPDATE, whose trigger notes a new life for a record it revives.
    kept = incarnation_of(db, record_id) if operation == "restore" else ""
    updated = db.execute(
        "UPDATE memory_record_meta SET "
        + ", ".join(f"{key}=?" for key in columns[1:])
        + " WHERE record_id=?",
        (*values[1:], record_id),
    )
    if updated.rowcount == 0:
        # A plain INSERT deliberately preserves every constraint failure. In
        # particular, two active records cannot silently share one canonical
        # fact identity under the partial unique index above.
        db.execute(
            f"INSERT INTO memory_record_meta ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            values,
        )
    if current["status"] == "active" and old.get("status", "") != "active":
        # A new life gets a new random id; an undelete keeps the life it had.
        _begin_life(db, record_id, kept or _new_life_id())
    _append_revision(
        db,
        record_id=record_id,
        revision=revision,
        base_revision=revision - 1,
        status="accepted",
        operation=operation,
        source=source,
        before=before,
        after=after,
        metadata={"before": old, "after": result},
        now=now,
    )
    if limit_v1_history:
        limit_v1_accepted_history(db, record_id)
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='member_database'").fetchone():
        # The index is published in the same transaction as content and revisions.
        # By rowid through memory_schema.MEMBER_FTS_PATH_INDEX_SQL: `path` is UNINDEXED.
        db.execute(
            "DELETE FROM memory_fts WHERE rowid IN "
            "(SELECT id FROM memory_fts_content WHERE c0=?)",
            (record_id,),
        )
        if after and not after.get("is_deleted") and current["status"] == "active":
            # A fact's value_json writes a line break as an escape; index its visible text.
            value = memory_v2.visible_text(str(after.get("value_json") or ""))
            body = " ".join((str(after.get("key") or ""), str(after.get("text") or ""), value))
            db.execute("INSERT INTO memory_fts (path,content) VALUES (?,?)", (record_id, body))
    return result


def _proposed_change(after_json: str, metadata_json: str) -> str:
    """A proposal's stored after/metadata JSON without its provenance."""
    return _json(
        [
            {
                key: value
                for key, value in json.loads(part).items()
                if key not in _PROPOSAL_PROVENANCE
            }
            for part in (after_json, metadata_json)
        ]
    )


def propose_conflict(
    db: sqlite3.Connection,
    *,
    kind: str,
    record_id: str,
    before: dict,
    after: dict,
    source: str,
    metadata: dict | None = None,
    operation: str = "update",
) -> int:
    """Persist a deduplicated proposal without replacing the current fact."""
    record_id = record_id_for(kind, record_id)
    current = get_record_metadata(db, record_id)
    patch = normalize_metadata(metadata)
    revision = int(current.get("revision", 0))
    change = _proposed_change(_json(snapshot(after)), _json(patch))
    for row in db.execute(
        "SELECT id, after_json, metadata_json FROM memory_revisions WHERE record_id=? "
        "AND base_revision=? AND status='conflict' AND operation=? ORDER BY id",
        (record_id, revision, operation),
    ):
        if _proposed_change(row[1], row[2]) == change:
            return int(row[0])
    return _append_revision(
        db,
        record_id=record_id,
        revision=revision,
        base_revision=revision,
        status="conflict",
        operation=operation,
        source=source,
        before=before,
        after=after,
        metadata=patch,
        now=datetime.now(timezone.utc).isoformat(),
    )


def eligible(metadata: dict, *, now: str | None = None) -> bool:
    """Half-open UTC validity interval; undated legacy records remain eligible."""
    stamp = _timestamp(now or datetime.now(timezone.utc).isoformat(), "now")
    return (
        metadata.get("status", "active") == "active"
        and (not metadata.get("valid_from") or metadata["valid_from"] <= stamp)
        and (not metadata.get("valid_until") or stamp < metadata["valid_until"])
    )


def ineligible_record_ids(rows) -> set[str]:
    """Record ids among metadata *rows* that :func:`eligible` rejects right now.

    A row whose status is not ``active`` is ineligible at every instant, so it is
    settled without parsing any timestamp; only active rows carrying a validity
    window are evaluated, against one ``now`` taken for the whole set.
    """
    blocked: set[str] = set()
    now: str | None = None
    for row in rows:
        if row["status"] != "active":
            blocked.add(row["record_id"])
            continue
        if now is None:
            now = datetime.now(timezone.utc).isoformat()
        if not eligible(dict(row), now=now):
            blocked.add(row["record_id"])
    return blocked


# (relation, record kind, primary-key column). Both relations carry a TEXT primary
# key, so a row is named by it and not by rowid, which VACUUM may renumber.
_RECONCILED = (("semantic_memory", "fact", "key"), ("episodic_memories", "episode", "id"))
_MARKER_DDL = (
    "CREATE TABLE IF NOT EXISTS memory_reconcile_state "
    "(relation TEXT PRIMARY KEY, version TEXT NOT NULL, layout TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS memory_reconcile_dirty "
    "(relation TEXT NOT NULL, ident TEXT NOT NULL, PRIMARY KEY (relation, ident))",
)


def _hashed_columns(db: sqlite3.Connection, relation: str, pk: str) -> list[str]:
    names = [row[1] for row in db.execute(f"PRAGMA table_info({relation})")]
    return [n for n in names if n not in _HASH_DERIVED or n == pk]


def _triggers(db: sqlite3.Connection, relation: str, pk: str) -> dict[str, str]:
    """The triggers that journal a possibly-content-changing write as dirty.

    An UPDATE that touches only derived columns (vectors, access counters,
    ``updated_at``) does not fire, so a read-heavy session adds nothing to the set.
    A hard DELETE is not journaled: the full pass never swept an orphan either.
    In the crew lineage the relation is a view over ``memory_items``, which carries
    the triggers, narrowed to the view's rows by ``kind``.
    """
    from kiro_crew import memory_schema

    is_view = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='view' AND name=?", (relation,)
    ).fetchone()
    target, scope = relation, ""
    columns = _hashed_columns(db, relation, pk)
    if is_view:
        target = "memory_items"
        columns.append("kind")
        kinds = (
            f"= '{memory_schema.KIND_EPISODE}'"
            if relation == "episodic_memories"
            else f"IN ('{memory_schema.KIND_DIRECTIVE}', '{memory_schema.KIND_FACT}')"
        )
        scope = f"WHEN NEW.kind {kinds} "
    # Not ``INSERT OR IGNORE``: the statement that fires a trigger overrides its
    # conflict clause, so a writer's own ``OR FAIL`` would turn a repeat into an error.
    note = (
        f"INSERT INTO memory_reconcile_dirty SELECT '{relation}', NEW.{pk} WHERE NEW.{pk} "
        f"IS NOT NULL AND NOT EXISTS (SELECT 1 FROM memory_reconcile_dirty "
        f"WHERE relation = '{relation}' AND ident = NEW.{pk});"
    )
    return {
        f"memory_reconcile_{relation}_ins": (
            f"CREATE TRIGGER memory_reconcile_{relation}_ins AFTER INSERT ON {target} "
            f"{scope}BEGIN {note} END"
        ),
        f"memory_reconcile_{relation}_upd": (
            f"CREATE TRIGGER memory_reconcile_{relation}_upd AFTER UPDATE OF "
            f"{', '.join(columns)} ON {target} {scope}BEGIN {note} END"
        ),
    }


def _layout(db: sqlite3.Connection, relation: str, pk: str) -> str:
    return hashlib.sha256("\n".join(_triggers(db, relation, pk).values()).encode()).hexdigest()


# A record that becomes active from another status starts a new life inside the
# writer's own UPDATE: the first trigger notes a new random id for it, so a build that
# never writes life ids (0.14.3 and older) still ends the old life a pin holds. A build
# that writes one (sync_record here, or any build with the table) INSERTs it, and the
# second trigger drops the notes; an undelete's revision (operation "restore" in every
# release) drops the note of its own write, so it keeps the life it had. The bodies only
# INSERT into or DELETE from the notes, so a copy that keeps them uploads as before.
_LIFE_NOTES_SQL = (
    "CREATE TABLE IF NOT EXISTS memory_record_life_note "
    "(id INTEGER PRIMARY KEY, record_id TEXT, revision INTEGER, token TEXT)"
)
_LIFE_TRIGGERS = {
    "memory_reconcile_new_life": (
        "CREATE TRIGGER memory_reconcile_new_life AFTER UPDATE OF status ON memory_record_meta "
        "WHEN NEW.status = 'active' AND OLD.status <> 'active' BEGIN "
        "INSERT INTO memory_record_life_note (record_id, revision, token) "
        "VALUES (NEW.record_id, NEW.revision, lower(hex(randomblob(8)))); END"
    ),
    "memory_reconcile_life_kept": (
        "CREATE TRIGGER memory_reconcile_life_kept AFTER INSERT ON memory_record_incarnation "
        "BEGIN DELETE FROM memory_record_life_note WHERE record_id = NEW.record_id; END"
    ),
    "memory_reconcile_life_restored": (
        "CREATE TRIGGER memory_reconcile_life_restored AFTER INSERT ON memory_revisions "
        "WHEN NEW.operation = 'restore' AND NEW.status = 'accepted' BEGIN "
        "DELETE FROM memory_record_life_note "
        "WHERE record_id = NEW.record_id AND revision = NEW.revision; END"
    ),
}


def install_life_trigger(db: sqlite3.Connection) -> None:
    """Install the triggers that start and keep a life, on a store that keeps life ids.

    Named like the change-noting triggers, so :func:`strip_reconcile_state` drops them
    from a copy that leaves the host, and the next full pass or member open puts them
    back; the notes are life ids and stay. The caller commits.
    """
    if has_incarnation_table(db):
        db.execute(_LIFE_NOTES_SQL)
        db.execute("DROP TRIGGER IF EXISTS memory_reconcile_new_life")
        db.execute("DROP TRIGGER IF EXISTS memory_reconcile_life_kept")
        db.execute("DROP TRIGGER IF EXISTS memory_reconcile_life_restored")
        for sql in _LIFE_TRIGGERS.values():
            db.execute(sql)


def life_trigger_is_current(db: sqlite3.Connection) -> bool:
    """Whether *db* keeps life ids and carries this build's triggers and notes. Reads only."""
    installed = dict(db.execute("SELECT name, sql FROM sqlite_schema WHERE type='trigger'"))
    notes = db.execute("SELECT 1 FROM sqlite_schema WHERE name='memory_record_life_note'")
    current = all(installed.get(name) == sql for name, sql in _LIFE_TRIGGERS.items())
    return current and notes.fetchone() is not None and has_incarnation_table(db)


def _version() -> str:
    from kiro_crew import __version__

    return __version__


def invalidate_marker(db: sqlite3.Connection) -> None:
    """Make the next :func:`reconcile` run the full pass (restore, repair)."""
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='memory_reconcile_state'").fetchone():
        db.execute("DELETE FROM memory_reconcile_state")


def strip_reconcile_state(db: sqlite3.Connection) -> None:
    """Remove the triggers, marker and dirty-row notes: a copy that leaves the host carries none.

    The next start on a restored copy finds no marker and runs the full pass. The
    snapshot redactor rewrites keys in place, which would fire the triggers and
    collide with a note already held for the original key.
    """
    for (name,) in db.execute(
        "SELECT name FROM sqlite_schema WHERE type='trigger' AND name LIKE 'memory_reconcile_%'"
    ).fetchall():
        db.execute(f"DROP TRIGGER IF EXISTS {name}")
    db.execute("DROP TABLE IF EXISTS memory_reconcile_state")
    db.execute("DROP TABLE IF EXISTS memory_reconcile_dirty")


def _marker_is_trusted(db: sqlite3.Connection) -> bool:
    """Whether the stored marker, triggers and layout all match this binary and file."""
    try:
        state = dict(
            (r, (v, lay))
            for r, v, lay in db.execute(
                "SELECT relation, version, layout FROM memory_reconcile_state"
            )
        )
        installed = dict(
            db.execute(
                "SELECT name, sql FROM sqlite_schema WHERE type='trigger' AND name LIKE 'memory_reconcile_%'"
            )
        )
        dirty_ok = db.execute("SELECT 1 FROM sqlite_schema WHERE name='memory_reconcile_dirty'")
        if dirty_ok.fetchone() is None:
            return False
        for relation, _kind, pk in _RECONCILED:
            if state.get(relation) != (_version(), _layout(db, relation, pk)):
                return False
            if any(installed.get(n) != sql for n, sql in _triggers(db, relation, pk).items()):
                return False
        if has_incarnation_table(db) and not life_trigger_is_current(db):
            return False
    except sqlite3.DatabaseError:
        return False
    return True


#: How much of a row's key a warning about that row repeats.
_KEY_CHARS_SHOWN = 120
#: How many rows left out for binary data one warning names; it counts the rest.
_BINARY_ROWS_NAMED = 20
#: How many adopted lessons one log line names; it counts the rest.
_ADOPTED_LESSONS_NAMED = 20


class _Adopted:
    """The live lessons one pass adopts with no history: how many, and the first few keys."""

    def __init__(self) -> None:
        self.count = 0
        self.shown: list[str] = []

    def add(self, key: str) -> None:
        self.count += 1
        if len(self.shown) < _ADOPTED_LESSONS_NAMED:
            self.shown.append(repr(key[:_KEY_CHARS_SHOWN]))


def _reconcile_row(
    db: sqlite3.Connection, kind: str, pk: str, row: dict, adopted: _Adopted | None = None
) -> bool:
    """Journal *row* when its content changed; *adopted* counts a live lesson seen first."""
    identity = row[pk]
    actual_kind = "directive" if str(row.get("key", "")).startswith("lesson.") else kind
    record_id = record_id_for(actual_kind, identity)
    previous = get_record_metadata(db, record_id)
    if previous.get("content_hash") == content_hash(row):
        return False
    last = (
        db.execute(
            "SELECT after_json FROM memory_revisions WHERE record_id=? AND status='accepted' ORDER BY id DESC LIMIT 1",
            (record_id,),
        ).fetchone()
        if previous
        else None
    )
    prior = json.loads(last[0]) if last and last[0] else None
    if not previous and actual_kind == "directive" and not row.get("is_deleted"):
        if adopted is not None:
            adopted.add(str(identity))
    sync_record(
        db,
        kind=actual_kind,
        record_id=record_id,
        before=prior,
        after=row,
        source="legacy_untracked" if previous else "legacy_import",
        operation="legacy_sync" if previous else "backfill",
    )
    return True


def _install_marker(db: sqlite3.Connection) -> None:
    for statement in _MARKER_DDL:
        db.execute(statement)
    for relation, _kind, pk in _RECONCILED:
        for name, sql in _triggers(db, relation, pk).items():
            db.execute(f"DROP TRIGGER IF EXISTS {name}")
            db.execute(sql)
        db.execute(
            "INSERT OR REPLACE INTO memory_reconcile_state VALUES (?, ?, ?)",
            (relation, _version(), _layout(db, relation, pk)),
        )
    install_life_trigger(db)
    db.execute("DELETE FROM memory_reconcile_dirty")


#: Noted rows a start re-checks without clearing them (and so without a write).
_DIRTY_KEEP = 500


def _take_write_lock(db: sqlite3.Connection) -> bool:
    """Begin a write transaction without waiting: a busy store is left for the next start."""
    if db.in_transaction:
        return True
    timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
    db.execute("PRAGMA busy_timeout=0")
    try:
        db.execute("BEGIN IMMEDIATE")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        db.execute(f"PRAGMA busy_timeout={int(timeout)}")


def marker_wanted_for_empty_store(db: sqlite3.Connection) -> bool:
    """Whether a store with no marker holds no rows, so its first schema pass can mark it.

    Reads only. A populated store is not marked here: its first start scans it.
    """
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='memory_reconcile_state'").fetchone():
        return False
    for relation, _kind, _pk in _RECONCILED:
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name=?", (relation,)).fetchone() and (
            db.execute(f"SELECT 1 FROM {relation} LIMIT 1").fetchone()
        ):
            return False
    return True


def full_pass_needed(db: sqlite3.Connection) -> bool:
    """Whether :func:`reconcile` would scan every row of a populated store. Reads only."""
    return not marker_wanted_for_empty_store(db) and not _marker_is_trusted(db)


def install_marker_if_empty(db: sqlite3.Connection) -> None:
    """Mark a store that has no rows yet, inside the caller's schema transaction."""
    if marker_wanted_for_empty_store(db):
        _install_marker(db)


def _store_damaged_lessons_as_binary(db: sqlite3.Connection) -> None:
    """Store a lesson's text that is not UTF-8 as the BLOB it is, byte for byte.

    Python cannot read such a value, so one of them fails every query that meets its
    row. As a BLOB its row is left out like any other (:func:`binary_columns`). Lessons
    only: the reads of facts and episodes do not leave such a row out.

    A damaged ``embedding`` is cleared instead: as a BLOB its bytes would be scored as a
    vector. It is computed from the lesson's text, and the embedding backfill fills it.
    """
    db.create_function("is_utf8", 1, lambda raw: raw.decode("utf-8", "ignore").encode() == raw)
    # A named store keeps its lessons in memory_items, under a view of the same name.
    named = "SELECT 1 FROM sqlite_schema WHERE type = 'view' AND name = 'semantic_memory'"
    table = "memory_items" if db.execute(named).fetchone() else "semantic_memory"
    for column in [c[1] for c in db.execute("PRAGMA table_info(semantic_memory)") if c[1] != "key"]:
        stored = "NULL" if column in _BINARY_COLUMNS else f"CAST({column} AS BLOB)"
        changed = db.execute(
            f"UPDATE {table} SET {column} = {stored} WHERE key LIKE 'lesson.%' "
            f"AND typeof({column}) = 'text' AND NOT is_utf8(CAST({column} AS BLOB))"
        ).rowcount
        if changed and stored == "NULL":
            logger.warning("Memory reconcile cleared %d damaged lesson vector(s)", changed)


def reconcile(db: sqlite3.Connection, *, full: bool = False) -> int:
    """:func:`_reconcile`, and once more over every row after a text it could not read.

    The pass that failed is undone first, so the second one counts and names every row
    it journals. Only a caller's own transaction needs a savepoint for that.
    """
    nested = db.in_transaction
    if nested:
        db.execute("SAVEPOINT reconcile_pass")
    try:
        return _reconcile(db, full=full)
    except sqlite3.OperationalError as exc:
        utf8 = db.execute("PRAGMA encoding").fetchone()[0] == "UTF-8"
        if not utf8 or "Could not decode to UTF-8" not in str(exc):
            raise
    if nested:
        db.execute("ROLLBACK TO reconcile_pass")
    else:
        db.rollback()
    _store_damaged_lessons_as_binary(db)
    return _reconcile(db, full=True)


def _reconcile(db: sqlite3.Connection, *, full: bool = False) -> int:
    """Backfill metadata, or journal writes made by an older compatible binary.

    A completed full pass installs triggers that note every row whose content may
    change, the three that start and keep a record's life when it turns active,
    and a marker (binary version, trigger layout). While the marker and
    triggers are intact, only the noted rows are checked; anything else (first run,
    a new version, a restore, a missing or foreign marker, ``full=True``) re-checks
    every row. Like the pass it replaced, the scan holds no write lock, so a store
    with nothing to journal opens while another connection writes. The marker (or
    the clearing of the noted rows) is written only if the write lock is free right
    now (it is never waited for) and no other connection committed since the scan
    began (``data_version``): a write that landed during the scan might not be
    covered, so the next start repeats the pass instead.
    """
    version_before = db.execute("PRAGMA data_version").fetchone()[0]
    # Judged before the tables are (re)created: a dropped notes table lost writes.
    incremental = not full and _marker_is_trusted(db)
    if incremental and not db.execute("SELECT 1 FROM memory_reconcile_dirty").fetchone():
        return 0
    changed = 0
    noted = 0
    for relation, kind, pk in _RECONCILED:
        if incremental:
            idents = [
                r[0]
                for r in db.execute(
                    "SELECT ident FROM memory_reconcile_dirty WHERE relation=?", (relation,)
                )
            ]
            noted += len(idents)
            names = [c[1] for c in db.execute(f"PRAGMA table_info({relation})")]
            rows: Iterable[Any] = (
                r
                for ident in idents
                for r in db.execute(f"SELECT * FROM {relation} WHERE {pk}=?", (ident,)).fetchall()
            )
        else:
            cursor = db.execute(f"SELECT * FROM {relation}")
            names = [column[0] for column in cursor.description]
            rows = cursor
        skipped = 0
        binary: list[str] = []
        binary_rows = 0
        adopted = _Adopted()
        for values in rows:
            row = dict(zip(names, values))
            if not isinstance(row[pk], str) or not row[pk]:
                # SQLite lets a TEXT PRIMARY KEY hold NULL, and older importers
                # wrote such rows. They cannot carry metadata; one of them must
                # not stop the whole store from opening, so leave it untouched.
                skipped += 1
            elif columns := binary_columns(row):
                # Edited by hand: the journal has no faithful form for the bytes, so
                # the row is left out of it and untouched (binary_columns). Its
                # metadata stays as it was; a repair is noted and journalled then.
                binary_rows += 1
                if len(binary) < _BINARY_ROWS_NAMED:
                    binary.append(f"{row[pk][:_KEY_CHARS_SHOWN]!r} ({', '.join(columns)})")
            elif _reconcile_row(db, kind, pk, row, adopted):
                changed += 1
        if skipped:
            logger.warning(
                "Memory reconcile skipped %d %s row(s) with no %s",
                skipped,
                relation,
                "id" if kind == "episode" else "key",
            )
        if adopted.count:
            # A lesson stored by a path that kept no history never ran the write-time
            # copy check, so a copy of an older lesson can be among these. Keys only;
            # a WARNING, so a pass run in the reconcile child sends it back too.
            logger.warning(
                "Memory reconcile adopted %d lesson(s) that had no history, so the "
                "write-time copy check never ran on them: %s%s",
                adopted.count,
                ", ".join(adopted.shown),
                (
                    f"; and {adopted.count - len(adopted.shown)} more"
                    if adopted.count > len(adopted.shown)
                    else ""
                ),
            )
        if binary_rows:
            # Names the row and its columns, never the value.
            logger.warning(
                "Memory reconcile left out %d %s row(s) holding binary data where text "
                "belongs: %s%s. Memory leaves such a row out and does not change it; "
                "rewrite that column as text, or delete the row, to repair it.",
                binary_rows,
                relation,
                "; ".join(binary),
                f"; and {binary_rows - len(binary)} more" if binary_rows > len(binary) else "",
            )
    if incremental and not db.in_transaction and noted <= _DIRTY_KEEP:
        # shortcut: up to _DIRTY_KEEP noted rows are re-checked on each start, so a
        # start after ordinary use issues no write; raise the cap if a start's
        # re-check ever shows in a profile.
        return changed
    if not _take_write_lock(db):
        return changed  # a writer holds the lock; the notes stay for the next start
    if db.execute("PRAGMA data_version").fetchone()[0] != version_before:
        return changed
    if incremental:
        db.execute("DELETE FROM memory_reconcile_dirty")
    else:
        _install_marker(db)
    return changed
