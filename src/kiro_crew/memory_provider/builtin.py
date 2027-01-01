"""Crew's own memory, spoken through the provider contract.

A thin adapter over the functions every built-in path already calls: lessons are
``lesson.*`` rows (``write_lesson``; deleted by key with ``delete_semantic``), facts and preferences are
the other semantic rows (``set_semantic`` / ``delete_semantic``), episodes are
episodic rows (``write_episodic`` / ``delete_episodic``). The prompt builders and
the recall route call those functions directly when Crew's memory answers, not
through this adapter; it serves what needs one contract for every provider: the
host item routes, migrations, export and import, and the conformance kit.

Item ids name the row they came from -- ``lesson:<key>``, ``fact:<key>``,
``episode:<id>``, ``lesson:jsonl.<row digest>[.<copy>]`` (Global V1's lessons file),
``doc:preferences`` / ``doc:projects`` (Global V1's Markdown documents,
one ``document`` item each) and ``doc:history.<date>`` (one ``summary`` per history day) --
so ``get`` and ``delete`` reach the same row ``list`` showed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Any

from kiro_crew.memory_provider.contract import (
    KINDS,
    LESSON_KINDS,
    MAX_BATCH,
    MAX_DOCUMENT_TEXT,
    PROVIDER_API_VERSION,
    BlockingProvider,
    Capabilities,
    Health,
    MemoryItem,
    NewItem,
    Page,
    ProviderConflict,
    ProviderError,
    ProviderNotSupported,
    ProviderRefused,
    ProviderScope,
    ProviderUnavailable,
    Revision,
    WriteResult,
    truncate_text,
)

logger = logging.getLogger("kiro_crew.memory_provider")

_LESSON_PREFIX = "lesson:"
_FACT_PREFIX = "fact:"
_EPISODE_PREFIX = "episode:"
#: ``jsonl`` is Global V1's lessons file and ``document`` its Markdown memory
#: (preferences, projects, history); both are authoritative beside the index.
_SECTIONS = ("lesson", "jsonl", "fact", "episode", "document")
#: The sections whose key can be a BLOB in a store restored from elsewhere; their cursor
#: then names it in hex (a lesson's key is read only when it is text).
_BLOB_KEY_SECTIONS = ("fact", "episode")
_HEX = re.compile(r"(?:[0-9a-f]{2})*")
#: The cursor key :func:`_file_page` writes in the lessons-file section.
_FILE_KEY = re.compile(r"[1-9][0-9]*\|[0-9a-f]{16}")
#: The largest integer the index binds as a ``LIMIT``/``OFFSET`` (SQLite's signed 64 bits).
_MAX_LIST_OFFSET = 2**63 - 1
_DOCUMENT_PREFIX = "doc:"
_JSONL_PREFIX = "lesson:jsonl."
_HISTORY_PREFIX = "doc:history."
#: Global V1's two Markdown documents, in the order a page lists them.
_DOCUMENT_NAMES_ORDERED = ("preferences", "projects")
_HISTORY_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_EPISODE_KINDS = frozenset(("episode", "summary", "note"))
_FACT_KINDS = frozenset(("preference", "fact", "index"))

CAPABILITIES = Capabilities(
    api_version=PROVIDER_API_VERSION,
    provider_name="Crew memory",
    provider_version="",
    egress="local",
    read_only=False,
    # ``context`` is listed because Crew's prompt builders render this memory
    # themselves; nothing calls the adapter's ``context``.
    ops=frozenset(("context", "search", "get", "list", "put", "delete", "put_batch", "revisions")),
    kinds=frozenset(KINDS),
    search_lexical=True,
    search_semantic=True,
    search_filters=frozenset(("kind",)),
    verbatim=True,
    preserves_timestamps=False,
    keeps_origin=False,
    idempotent=True,
    max_batch=MAX_BATCH,
    max_text=MAX_DOCUMENT_TEXT,
    revisions=True,
    ingest="items",
    multi_store=True,
    documents="readwrite",
    max_page=100,
)


def _timestamp(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _decoded(value: object) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _provenance(row: dict, *, confidence: bool = True) -> dict[str, str]:
    """The row's provenance in the reserved ``crew.*`` meta keys."""
    meta: dict[str, str] = {}
    source = row.get("source")
    if isinstance(source, str) and source:
        meta["crew.source"] = source
    if confidence and isinstance(row.get("confidence"), (int, float)):
        meta["crew.confidence"] = str(row["confidence"])
    for column, key in (
        ("session_key", "crew.session_key"),
        ("derived_from", "crew.derived_from"),
        ("written_by", "crew.written_by"),
    ):
        value = row.get(column)
        if isinstance(value, str) and value:
            meta[key] = value
    return meta


def _lesson_meta(value: dict) -> dict[str, str]:
    meta: dict[str, str] = {}
    if value.get("category") is not None:
        meta["crew.category"] = str(value["category"])
    if value.get("negative"):
        meta["negative"] = str(value["negative"])
    stamp = written_by_meta(value.get("written_by"))
    if stamp:
        meta["crew.written_by"] = stamp
    return meta


def written_by_meta(raw: object) -> str:
    """A lesson's stored ``written_by`` stamp as its ``crew.written_by`` meta value."""
    from kiro_crew.shared_crew.memory_changes import stamp_of

    stamp = stamp_of(raw)
    return json.dumps(stamp, sort_keys=True, separators=(",", ":")) if stamp else ""


def written_by_of_meta(meta: Mapping[str, str]) -> dict[str, str] | None:
    """The ``written_by`` stamp a ``crew.written_by`` meta value carries, if it is one."""
    from kiro_crew.shared_crew.memory_changes import stamp_of

    try:
        return stamp_of(json.loads(meta.get("crew.written_by") or "null"))
    except ValueError:
        return None


def _cursor_offset(raw: str) -> int | None:
    """The offset a list cursor spells, or None when it spells none the index can take.

    ``str.isdigit`` also passes ``"\u00b2"``, which ``int`` refuses, and the index
    refuses an offset past 64 bits; a longer run is not read at all.
    """
    if not raw.isdigit() or len(raw) > len(str(_MAX_LIST_OFFSET)):
        return None
    try:
        offset = int(raw)
    except ValueError:
        return None
    return offset if offset <= _MAX_LIST_OFFSET else None


def _list_cursor(cursor: str | None) -> tuple[str, str | bytes]:
    """The section a list cursor resumes in and the key it resumes after (``""``: the start).

    ``<section>><key>`` names the last row a page read, and ``<section>#<hex>`` one whose
    key SQLite holds as a BLOB (:func:`_keyset_cursor`), which resumes as bytes. A
    ``<section>:<offset>`` cursor from before lists paged by key reads its section again
    from the start, since rows edited or deleted since it was saved make the offset name
    another row; a move replays the key of a row it reads twice. Any other string lists
    the first page, as an offset the index could not take always did, and so does a key
    SQLite cannot bind (a lone surrogate from the route's query string), a lessons-file
    key that is not one :func:`_file_page` could write, or a document key that is not a
    document's id.
    """
    if not cursor:
        return _SECTIONS[0], ""
    name, mark, after = cursor.partition(">")
    file_key = _FILE_KEY.fullmatch(after) and _cursor_offset(after.partition("|")[0])
    keys = {"jsonl": file_key, "document": _is_document_id(after)}
    well_formed = not after or keys.get(name, True)
    if mark and name in _SECTIONS and _bindable(after) and well_formed:
        return name, after
    name, mark, raw = cursor.partition("#")
    if mark and name in _BLOB_KEY_SECTIONS and _HEX.fullmatch(raw):
        return name, bytes.fromhex(raw)
    name, _, raw = cursor.partition(":")
    if name in _SECTIONS and _cursor_offset(raw) is not None:
        return name, ""
    return _SECTIONS[0], ""


def _bindable(text: str) -> bool:
    """Whether SQLite can bind *text*: ``sqlite3`` sends it as strict UTF-8."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _file_page(
    file: list[tuple[MemoryItem, bool]], after: str, page: int
) -> tuple[list[MemoryItem], str]:
    """One page of the lessons-file section after *after*, and the key its cursor resumes from.

    *file* is every row of the lessons file in file order, each with whether the
    section lists it (a row the index holds is listed from the index instead). Crew's
    writers keep that order: they rewrite a row in place (under a new id, since the id
    digests the row), append one, or remove one. The key counts the file's rows read so
    far, listed or not, and holds a digest of their ids, each with how many identical
    rows the file holds, ``<count>|<digest>``. So the index taking a row or letting one
    go changes nothing a key holds, and removing one copy of a row read, whose twin then
    takes its id, does. A page resumes after those rows while they are as read. When
    they changed (a row among them edited or removed, or a copy of one added or
    removed), the ids alone cannot show where the rows read now end, so it reads the
    section again from its start: a move replays the rows it already sent, and an
    export drops the ones it already wrote (:func:`migration.iter_items`).
    """
    ids = [item.id for item, _listed in file]
    # An id less its copy number names the row's content; ``copies`` counts its rows.
    contents = [i.removeprefix(_JSONL_PREFIX).partition(".")[0] for i in ids]
    copies = Counter(contents)
    checked = [f"{i}*{copies[c]}" for i, c in zip(ids, contents)]
    count, _, digest = after.partition("|")
    start = _cursor_offset(count) or 0
    if start and _ids_digest(checked[:start]) != digest:
        start = 0
    rows: list[MemoryItem] = []
    end = start
    for item, listed in file[start:]:
        if len(rows) == page:
            break
        end += 1
        if listed:
            rows.append(item)
    if len(rows) < page:
        return rows, ""
    return rows, f"{end}|{_ids_digest(checked[:end])}"


def _ids_digest(ids: list[str]) -> str:
    return hashlib.sha256("\n".join(ids).encode()).hexdigest()[:16]


def _keyset_cursor(section: str, last: str | bytes) -> str:
    """The cursor after the row keyed *last*, a BLOB key in hex so it binds as a BLOB again."""
    return f"{section}#{last.hex()}" if isinstance(last, bytes) else f"{section}>{last}"


def _is_document_id(key: str) -> bool:
    """Whether *key* is an id the document section lists: a document's name or a real day."""
    if key.removeprefix(_DOCUMENT_PREFIX) in _DOCUMENT_NAMES_ORDERED:
        return key.startswith(_DOCUMENT_PREFIX)
    day = key.removeprefix(_HISTORY_PREFIX)
    if not key.startswith(_HISTORY_PREFIX) or not _HISTORY_DAY.fullmatch(day):
        return False
    try:
        date.fromisoformat(day)
    except ValueError:
        return False
    return True


def _document_rank(item_id: str) -> tuple[int, int, str]:
    """Where the document section lists *item_id*: the two documents, then the days by date.

    A document's id is its name and a day's is its date, so neither moves on an edit,
    and a page resumes after the last id read even when that document was removed.
    """
    name = item_id.removeprefix(_DOCUMENT_PREFIX)
    if name in _DOCUMENT_NAMES_ORDERED:
        return 0, _DOCUMENT_NAMES_ORDERED.index(name), ""
    return 1, 0, item_id


def _legacy_lesson(row: dict) -> dict | None:
    """A ``learn_add`` row stored as one string, read as the mapping ``write_lesson`` stores.

    The string is ``"<rule>"`` or ``"<rule> — NOT: <clause>"``. The prompt serves it as
    a rule and ``learn_list`` lists it, through the key-aware codec that splits the
    clause only when the row's key proves where the rule ends. A value that does not
    decode is ``None``, since both of them skip it.
    """
    from kiro_crew.vector_memory_runtime.lessons import (
        _decoded_lesson_value,
        _lesson_fields_for_row,
    )

    value = _decoded_lesson_value(row)
    if not isinstance(value, str):
        return None
    fields = _lesson_fields_for_row(value, str(row.get("key", "")))
    return None if fields is None else {"rule": fields[0], "negative": fields[1]}


def _lesson_item(row: dict) -> MemoryItem | None:
    value = _decoded(row.get("value_json", row.get("value")))
    if isinstance(value, str):
        value = _legacy_lesson(row)
    if not isinstance(value, dict) or not isinstance(value.get("rule"), str):
        return None
    scopes = (f"repo:{value['repo_scope']}",) if value.get("repo_scope") else ()
    kind = "finding" if value.get("applies") == "on_topic" else "rule"
    return MemoryItem(
        id=_LESSON_PREFIX + str(row.get("key", "")),
        kind=kind,
        text=truncate_text(value["rule"]),
        scopes=scopes,
        source=row.get("source") if isinstance(row.get("source"), str) else None,
        created_at=_timestamp(row.get("created_at")),
        updated_at=_timestamp(row.get("updated_at")),
        meta={**_provenance(row), **_lesson_meta(value)},
    )


def _fact_item(row: dict) -> MemoryItem:
    key = str(row.get("key", ""))
    value = _decoded(row.get("value_json", row.get("value")))
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    meta = _provenance(row)
    if not isinstance(value, str):
        # The text is the value's JSON; a write back decodes it to the same type.
        meta["crew.value_json"] = "1"
    return MemoryItem(
        id=_FACT_PREFIX + key,
        kind="preference" if key.startswith("pref.") else "fact",
        text=truncate_text(text),
        title=key,
        source=row.get("source") if isinstance(row.get("source"), str) else None,
        created_at=_timestamp(row.get("created_at")),
        updated_at=_timestamp(row.get("updated_at")),
        meta=meta,
    )


def _fact_value(item: NewItem) -> object:
    """The value a fact item stores: its text, or the JSON value its text spells."""
    if item.meta.get("crew.value_json") == "1":
        try:
            return json.loads(item.text)
        except ValueError:
            raise ProviderRefused("crew.value_json is set but the text is not JSON") from None
    return item.text


def _episode_tags(raw: object) -> list[str]:
    """An episode's tags: a list from search, JSON text from a stored row."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    return [t for t in raw if isinstance(t, str)] if isinstance(raw, list) else []


def _episode_importance(raw: object) -> float:
    """``crew.importance`` as the episode writer takes it: 0..1, else the writer's 0.5."""
    try:
        value = float(str(raw))
    except ValueError:
        return 0.5
    return min(1.0, max(0.0, value)) if math.isfinite(value) else 0.5


def _episode_item(row: dict) -> MemoryItem:
    tags = _episode_tags(row.get("tags"))
    # JSON, so a tag holding a comma survives export and a move back.
    meta = {"crew.tags": json.dumps(tags)} if tags else {}
    meta.update(_provenance(row, confidence=False))
    if isinstance(row.get("importance"), (int, float)):
        meta["crew.importance"] = str(row["importance"])
    conversation = row.get("conversation_id")
    if isinstance(conversation, str) and conversation:
        meta.setdefault("crew.session_key", conversation)
    created = _timestamp(row.get("created_at") or row.get("timestamp"))
    return MemoryItem(
        id=_EPISODE_PREFIX + str(row.get("id", "")),
        kind="episode",
        text=truncate_text(str(row.get("text", ""))),
        source=conversation if isinstance(conversation, str) else None,
        created_at=created,
        updated_at=created,
        meta=meta,
    )


def _episode_row(vectors: Any, episode_id: str) -> dict | None:
    """One live episode by its id, read by key (the columns ``get_episodic_list`` reads)."""
    columns = "id, conversation_id, text, tags, importance, created_at, last_accessed_at"
    relation, kind = "episodic_memories", ""
    if getattr(vectors, "algorithm_version", "") == "v2":
        columns += ", source, scope, surface, crew, session_key, derived_from"
        relation, kind = "memory_items", " AND kind = 'episode'"
    rows = vectors._fetch_all_locked(
        f"SELECT {columns} FROM {relation} WHERE is_deleted = 0 AND id = ?{kind}", (episode_id,)
    )
    return dict(rows[0]) if rows else None


def _lesson_identity(item: MemoryItem) -> tuple[str, str, tuple[str, ...], str]:
    return (item.text, item.kind, tuple(item.scopes), item.meta.get("negative", ""))


def _jsonl_item(item_id: str, lesson: Any) -> MemoryItem:
    scopes = (f"repo:{lesson.repo_scope}",) if lesson.repo_scope else ()
    created = _timestamp(lesson.ts)
    return MemoryItem(
        id=item_id,
        kind="finding" if lesson.applies == "on_topic" else "rule",
        text=truncate_text(lesson.rule),
        scopes=scopes,
        created_at=created,
        updated_at=created,
        meta=_lesson_meta(
            {
                "category": lesson.category,
                "negative": lesson.negative,
                "written_by": lesson.written_by,
            }
        ),
    )


def _day_timestamp(day: str) -> float | None:
    try:
        return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _document_items(snapshot: dict) -> list[MemoryItem]:
    """Global V1's Markdown memory: one ``document`` per file, one ``summary`` per day."""
    items: list[MemoryItem] = []
    for name in _DOCUMENT_NAMES_ORDERED:
        entry = snapshot.get(name) or {}
        text = entry.get("content") or ""
        if not text.strip():
            continue
        updated = _timestamp(entry.get("updated_at"))
        items.append(
            MemoryItem(
                id=f"{_DOCUMENT_PREFIX}{name}",
                kind="document",
                # Whole, never cut: a move or export refuses one over the cap
                # by name instead of carrying a shortened copy.
                text=text,
                title=name,
                created_at=updated,
                updated_at=updated,
                meta={"crew.doc": name},
            )
        )
    for entry in snapshot.get("history") or []:
        day = str(entry.get("date") or "")
        text = entry.get("content") or ""
        if not day or not text.strip():
            continue
        items.append(
            MemoryItem(
                id=f"{_HISTORY_PREFIX}{day}",
                kind="summary",
                text=text,
                title=day,
                created_at=_day_timestamp(day),
                updated_at=_timestamp(entry.get("updated_at")) or _day_timestamp(day),
                meta={"crew.source": "history"},
            )
        )
    return items


def _newer_than(item: MemoryItem, updated_after: float | None) -> bool:
    if updated_after is None:
        return True
    stamp = item.updated_at if item.updated_at is not None else item.created_at
    return stamp is not None and stamp > updated_after


def _lesson_scope(item: NewItem) -> str | None:
    for scope in item.scopes:
        if scope.startswith("repo:"):
            return scope[len("repo:") :] or None
    return None


def _fact_key(item: NewItem, vectors: Any) -> str:
    """The item's own key when the store would accept it, else a namespaced digest.

    A provider's title is display text (``Timezone``), so it is reused only when it
    passes the store's own key and prefix checks.
    """
    explicit = item.meta.get("key") or item.title
    if (
        explicit
        and not explicit.startswith("system.")
        and vectors._validate_key(explicit) is None
        and vectors._matches_allowlist(explicit)
    ):
        return explicit
    digest = hashlib.sha256(item.text.encode("utf-8")).hexdigest()[:16]
    return ("pref." if item.kind == "preference" else "user.") + digest


#: ``set_semantic_if_absent``'s answers in the contract's write vocabulary.
_ABSENT_OUTCOMES = {"imported": "inserted", "existing": "deduped"}


def _merge_lesson(vectors: Any, item: NewItem, store: str) -> WriteResult:
    """Add a lesson without retiring any: a copy or import never changes Crew's own.

    ``write_lesson`` supersedes overlapping rows, which is right for a user's own
    correction and wrong for memory arriving from elsewhere, so an overlap is
    reported as ``deduped`` and only a new rule is written, by the absent-only
    writer, as the onboarding import does.
    """
    from kiro_crew.onboarding_import import _lessons_overlap
    from kiro_crew.vector_memory import _lesson_key

    indexed = vectors.get_lessons()
    for row in indexed:
        stored = _lesson_item(row)
        if (
            stored is not None
            and _same_scope(_lesson_scope(item), _scope_of(stored))
            and _lessons_overlap(item.text, stored.text)
        ):
            return WriteResult("deduped", reason="overlaps_existing", winner=stored.text)
    repo_scope = _lesson_scope(item)
    if not indexed and getattr(vectors, "algorithm_version", "") != "v2":
        file_result = _merge_file_lesson(item, repo_scope, store)
        if file_result is not None:
            return file_result
    value: dict[str, object] = {
        "rule": item.text,
        "category": item.meta.get("crew.category", "knowledge"),
        "negative": item.meta.get("negative") or None,
        "applies": "on_topic" if item.kind == "finding" else "always",
    }
    if repo_scope:
        value["repo_scope"] = repo_scope
    writer = written_by_of_meta(item.meta)
    if writer:
        value["written_by"] = writer
    key = _lesson_key(item.text, repo_scope)
    # The onboarding import's source: memory from elsewhere never claims the authority
    # of a rule the person taught Crew directly.
    outcome = vectors.set_semantic_if_absent(key, value, 1.0, "import")
    return WriteResult(_ABSENT_OUTCOMES.get(outcome, "refused"), id=_LESSON_PREFIX + key)


def _scope_of(item: MemoryItem) -> str | None:
    return _lesson_scope(NewItem(kind=item.kind, text="", scopes=item.scopes))


def _same_scope(left: str | None, right: str | None) -> bool:
    """Whether two lessons address the same repository (both unscoped counts as one)."""
    from kiro_crew.project_scope import canonical_scope

    return canonical_scope(left) == canonical_scope(right)


def _merge_file_lesson(item: NewItem, repo_scope: str | None, store: str) -> WriteResult | None:
    """Add to Global V1's lessons file while it is still the store's lesson authority.

    The index answers for lessons only once it holds one, so writing the first
    indexed lesson would hide every lesson that lives only in the file. ``None``
    when the file holds none, so the caller writes to the index.
    """
    from datetime import datetime, timezone

    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import Lesson
    from kiro_crew.onboarding_import import _lessons_overlap

    lessons = ContextBuilder.get_lessons_for(memory_store=store or None)
    existing = lessons.load_all()
    if not existing:
        return None
    for lesson in existing:
        if _same_scope(repo_scope, lesson.repo_scope) and _lessons_overlap(item.text, lesson.rule):
            return WriteResult("deduped", reason="overlaps_existing", winner=lesson.rule)
    from kiro_crew.learn import _MAX_LESSONS_TOTAL

    # ``save`` evicts an old lesson at the cap; memory arriving from elsewhere never does.
    if len(existing) >= _MAX_LESSONS_TOTAL:
        return WriteResult("refused", reason="at_capacity")
    outcome = lessons.save(
        Lesson(
            ts=datetime.now(timezone.utc).isoformat(),
            rule=item.text,
            category=item.meta.get("crew.category", "knowledge"),
            negative=item.meta.get("negative") or None,
            repo_scope=repo_scope,
            applies="on_topic" if item.kind == "finding" else "always",
            written_by=written_by_of_meta(item.meta),
        ),
        # A new item met the cap in the provider content screen before ``put``;
        # a move or restore copies a lesson already stored, as the index branch does.
        new_lesson=False,
    )
    return WriteResult(outcome if outcome in ("inserted", "unchanged") else "refused")


class BuiltinMemoryProvider(BlockingProvider):
    """Crew's own memory for whichever store a call's scope names."""

    provider_id = "builtin"
    display_name = "Crew memory"

    def capabilities(self) -> Capabilities:
        return CAPABILITIES

    def blocking_health(self) -> Health:
        return Health(ok=True)

    def _vectors(self, scope: ProviderScope) -> Any:
        from kiro_crew.context import ContextBuilder

        store = "" if scope.store_id in ("", "default") else scope.store_id
        memory = ContextBuilder.get_memory_for(memory_store=store or None)
        vectors = memory.vector_store
        if vectors is None:
            raise ProviderUnavailable("Crew's memory index is not ready")
        return vectors

    def blocking_context(
        self, scope: ProviderScope, query: str, budget_chars: int
    ) -> list[MemoryItem]:
        # The prompt builders render Crew's own memory through its own renderers.
        raise ProviderNotSupported("context")

    def blocking_search(
        self, scope: ProviderScope, query: str, limit: int, kinds: frozenset[str] | None
    ) -> list[MemoryItem]:
        vectors = self._vectors(scope)
        wanted = kinds or frozenset(KINDS)
        needle = query.casefold().strip()
        found: list[MemoryItem] = []
        if wanted & LESSON_KINDS:
            for row in vectors.get_lessons():
                item = _lesson_item(row)
                if item and item.kind in wanted and needle in item.text.casefold():
                    found.append(item)
        if wanted & _FACT_KINDS and len(found) < limit:
            rows = vectors.get_all_semantic(limit=limit, q=query, exclude_lessons=True)
            found.extend(i for i in map(_fact_item, rows) if i.kind in wanted)
        if wanted & _EPISODE_KINDS and len(found) < limit:
            rows = vectors.get_episodic_list(limit=limit, offset=0, tag_filter=None, q=query)
            found.extend(map(_episode_item, rows))
        return found[:limit]

    def _file_item(self, scope: ProviderScope, vectors: Any, item_id: str) -> MemoryItem | None:
        """A listed file-backed item (Global V1's lessons file or a Markdown document) by id."""
        if item_id.startswith(_JSONL_PREFIX):
            rows = self._jsonl_lessons(scope, vectors)
        elif item_id.startswith(_DOCUMENT_PREFIX):
            rows = self._documents(scope, vectors)
        else:
            return None
        return next((row for row in rows if row.id == item_id), None)

    def blocking_get(self, scope: ProviderScope, item_id: str) -> MemoryItem | None:
        vectors = self._vectors(scope)
        if item_id.startswith((_JSONL_PREFIX, _DOCUMENT_PREFIX)):
            return self._file_item(scope, vectors, item_id)
        if item_id.startswith((_LESSON_PREFIX, _FACT_PREFIX)):
            key = item_id.split(":", 1)[1]
            row = vectors.get_semantic(key)
            if row is None:
                return None
            return _lesson_item(row) if key.startswith("lesson.") else _fact_item(row)
        if item_id.startswith(_EPISODE_PREFIX):
            row = _episode_row(vectors, item_id[len(_EPISODE_PREFIX) :])
            return _episode_item(row) if row is not None else None
        return None

    def blocking_list(
        self,
        scope: ProviderScope,
        cursor: str | None,
        kinds: frozenset[str] | None,
        status: str | None,
        updated_after: float | None = None,
    ) -> Page:
        """One page: lessons, then the lessons file, facts, episodes and documents.

        Lessons and facts list by key, episodes by id and documents by theirs (a
        document's name, then each day's date, :func:`_document_rank`), keys no edit
        changes; the lessons-file section keeps the file's order (:func:`_file_page`).
        The cursor is ``<section>>`` plus the key or id of the last row a page read, or
        in the lessons-file section the count and a digest of the rows read (see
        :func:`_list_cursor`), so a move that resumes after rows were edited or deleted
        still reads every row that was there when it paused and still is. Crew's own
        memory lists live rows only, so ``status=retired`` lists nothing and ``all``
        lists what ``active`` does.
        """
        if status not in (None, "", "active", "all"):
            return Page(())
        vectors = self._vectors(scope)
        wanted = kinds or frozenset(KINDS)
        section, after = _list_cursor(cursor)
        page = CAPABILITIES.max_page
        while True:
            if section == "lesson" and wanted & LESSON_KINDS:
                rows = vectors.get_lessons(limit=page, after_key=after)
                last = rows[-1]["key"] if rows else ""
                items = [i for i in map(_lesson_item, rows) if i and i.kind in wanted]
            elif section == "fact" and wanted & _FACT_KINDS:
                # The section's start ("") sets no bound, so a legacy fact keyed "" is read
                # too; an empty BLOB key (b"") bounds the read like any other key.
                rows = vectors.get_all_semantic(
                    limit=page, after_key=None if after == "" else after, exclude_lessons=True
                )
                last = rows[-1]["key"] if rows else ""
                items = [i for i in map(_fact_item, rows) if i.kind in wanted]
            elif section == "episode" and wanted & _EPISODE_KINDS:
                rows = vectors.get_episodic_list(limit=page, tag_filter=None, after_id=after)
                last = rows[-1]["id"] if rows else ""
                items = [i for i in map(_episode_item, rows) if i.kind in wanted]
            elif section == "jsonl" and wanted & LESSON_KINDS:
                file = [(item, listed) for item, _r, _n, listed in self._jsonl_file(scope, vectors)]
                rows, last = _file_page(file, after if isinstance(after, str) else "", page)
                items = [i for i in rows if i.kind in wanted]
            elif section == "document":
                floor = _document_rank(after) if isinstance(after, str) and after else (-1, 0, "")
                ranked = sorted(self._documents(scope, vectors), key=lambda i: _document_rank(i.id))
                rows = [i for i in ranked if _document_rank(i.id) > floor][:page]
                last = rows[-1].id if rows else ""
                items = [i for i in rows if i.kind in wanted]
            else:
                rows, last, items = [], "", []
            items = [i for i in items if _newer_than(i, updated_after)]
            if len(rows) == page:
                return Page(tuple(items), _keyset_cursor(section, last))
            following = _SECTIONS.index(section) + 1
            if following >= len(_SECTIONS):
                return Page(tuple(items), None)
            if items:
                return Page(tuple(items), f"{_SECTIONS[following]}>")
            section, after = _SECTIONS[following], ""

    def _jsonl_lessons(self, scope: ProviderScope, vectors: Any) -> list[MemoryItem]:
        """Global V1's file lessons the index does not already hold, in file order."""
        return [item for item, _row, _n in self._jsonl_rows(scope, vectors)]

    def _jsonl_rows(self, scope: ProviderScope, vectors: Any) -> list[tuple[MemoryItem, Any, int]]:
        """Each listed file lesson with its stored row and which equal copy it is."""
        return [
            (item, row, n) for item, row, n, listed in self._jsonl_file(scope, vectors) if listed
        ]

    def _jsonl_file(
        self, scope: ProviderScope, vectors: Any
    ) -> list[tuple[MemoryItem, Any, int, bool]]:
        """Every row of the lessons file in file order, and whether the section lists it.

        The id is a digest of the whole stored row plus that copy number, never a file
        position, so deleting one row leaves every other id naming its own row. A row
        the index already holds is not listed, since the index lists it.
        """
        if getattr(vectors, "algorithm_version", "") == "v2":
            return []
        from dataclasses import asdict

        from kiro_crew.context import ContextBuilder

        store = "" if scope.store_id in ("", "default") else scope.store_id
        # A file lesson the index already holds is listed once, from the index. The
        # match is the whole lesson (text, scope, applicability, negative clause), so
        # one project's lesson never hides another project's with the same words.
        indexed = {_lesson_identity(i) for i in map(_lesson_item, vectors.get_lessons()) if i}
        lessons = ContextBuilder.get_lessons_for(memory_store=store or None).load_all()
        copies: dict[str, int] = {}
        rows: list[tuple[MemoryItem, Any, int, bool]] = []
        for lesson in lessons:
            body = json.dumps(asdict(lesson), sort_keys=True, default=str)
            digest = hashlib.sha256(body.encode()).hexdigest()[:16]
            n = copies.get(digest, 0)
            copies[digest] = n + 1
            item_id = f"{_JSONL_PREFIX}{digest}" + (f".{n}" if n else "")
            item = _jsonl_item(item_id, lesson)
            rows.append((item, lesson, n, _lesson_identity(item) not in indexed))
        return rows

    def _memory(self, scope: ProviderScope) -> Any:
        from kiro_crew.context import ContextBuilder

        store = "" if scope.store_id in ("", "default") else scope.store_id
        return ContextBuilder.get_memory_for(memory_store=store or None)

    def _documents(self, scope: ProviderScope, vectors: Any) -> list[MemoryItem]:
        """Global V1's Markdown memory as items.

        A V2 store's anchors are member documents and stay out; its daily history is
        listed as ``summary`` items, as Global V1's is.
        """
        if getattr(vectors, "algorithm_version", "") == "v2":
            return _document_items({"history": vectors.read_history_entries()})
        return _document_items(self._memory(scope).markdown_snapshot())

    def _put_document(self, scope: ProviderScope, item: NewItem, explicit: bool) -> WriteResult:
        """Write one Global V1 Markdown document.

        An explicit edit (``put`` with the item's id) replaces the file. A move or an
        import never overwrites one that differs: it writes an empty file and refuses
        a different one with ``document_differs``, so the plan can show it.
        """
        name = item.meta.get("crew.doc")
        if name not in _DOCUMENT_NAMES_ORDERED:
            raise ProviderRefused('a document item needs meta["crew.doc"]')
        vectors = self._vectors(scope)
        if getattr(vectors, "algorithm_version", "") == "v2":
            raise ProviderNotSupported("a Memory V2 store keeps its documents as member files")
        memory = self._memory(scope)
        current = getattr(memory, f"read_{name}")() or ""
        if current == item.text:
            return WriteResult("unchanged", id=f"{_DOCUMENT_PREFIX}{name}")
        if current.strip() and not explicit:
            return WriteResult("refused", id=f"{_DOCUMENT_PREFIX}{name}", reason="document_differs")
        if not getattr(memory, f"write_{name}")(item.text, expected_baseline=current):
            raise ProviderConflict("the document changed while it was being written")
        outcome = "enriched" if current.strip() else "inserted"
        return WriteResult(outcome, id=f"{_DOCUMENT_PREFIX}{name}")

    def blocking_put(
        self,
        scope: ProviderScope,
        item: NewItem,
        idempotency_key: str,
        item_id: str | None = None,
        *,
        expected_revision: int | None = None,
        dry_run: bool = False,
    ) -> WriteResult:
        if dry_run:
            raise ProviderNotSupported("put with dry_run")
        if item.status != "active":
            # Crew's writers keep no draft or retired state: storing one would make
            # it live memory, so it is refused by name instead.
            return WriteResult("refused", reason=f"status_{item.status}_not_kept")
        if item.kind == "document":
            if item_id and item_id != f"{_DOCUMENT_PREFIX}{item.meta.get('crew.doc')}":
                raise ProviderRefused(f"{item_id!r} is not this document's id")
            return self._put_document(scope, item, explicit=item_id is not None)
        vectors = self._vectors(scope)
        if item.kind in LESSON_KINDS:
            if item_id is not None:
                raise ProviderNotSupported("put with item_id on a lesson")
            store = "" if scope.store_id in ("", "default") else scope.store_id
            result = _merge_lesson(vectors, item, store)
            if result.outcome == "inserted" and not result.id:
                # A lesson added to the lessons file: its id is the listed row's.
                rows = [r for r, *_ in self._jsonl_rows(scope, vectors) if r.text == item.text]
                if not rows:
                    raise ProviderError("the lesson was written but its id could not be read")
                return replace(result, id=rows[-1].id)
            return result
        if item.kind in _FACT_KINDS:
            if item_id and not item_id.startswith(_FACT_PREFIX):
                raise ProviderRefused(f"{item_id!r} is not a fact id")
            key = item_id[len(_FACT_PREFIX) :] if item_id else _fact_key(item, vectors)
            if not item_id:
                # A move or import is merge-only: a fact already under this key stays.
                value = _fact_value(item)
                outcome = vectors.set_semantic_if_absent(key, value, 0.9, "owner")
                if outcome == "existing" and vectors.get_semantic(key) is None:
                    # Only a deleted row holds the key. Crew never brings a deleted fact
                    # back on its own (its write path files that as a review proposal),
                    # so the import names it instead of reporting a duplicate.
                    return WriteResult("refused", id=_FACT_PREFIX + key, reason="deleted_in_crew")
                if outcome == "rejected":
                    # The insert says only that it refused; the check says why (a size, say).
                    refusal = vectors.validate_semantic(key, value, 0.9, "owner")
                    reason = refusal[1] if refusal else outcome
                    return WriteResult("refused", id=_FACT_PREFIX + key, reason=reason)
                return WriteResult(_ABSENT_OUTCOMES.get(outcome, "refused"), id=_FACT_PREFIX + key)
            existed = vectors.get_semantic(key) is not None
            refusal = vectors.set_semantic(
                key, _fact_value(item), 0.9, "owner", expected_revision=expected_revision
            )
            if refusal is not None:
                code, message = refusal
                if expected_revision is not None and str(getattr(code, "value", code)) == (
                    "conflict_skip"
                ):
                    # The row moved on since the editor read it: never overwrite.
                    raise ProviderConflict("the fact changed since it was read")
                return WriteResult("refused", reason=str(getattr(code, "value", code)) or message)
            return WriteResult("enriched" if existed else "inserted", id=_FACT_PREFIX + key)
        if item_id is not None:
            raise ProviderNotSupported("put with item_id on an episode")
        from kiro_crew import vector_memory as vm
        from kiro_crew.vector_memory_runtime.write_outcomes import EpisodicWriteOutcome

        # The store answers REFUSED for bad text and for a duplicate alike, so the
        # text bounds are checked here first and only a duplicate reads as deduped.
        text = item.text.strip()
        if not vm._EPISODIC_TEXT_MIN <= len(text) <= vm._EPISODIC_TEXT_MAX:
            return WriteResult("refused", reason="episode_length")
        # The store's injection screen answers REFUSED too; checked here with the same
        # predicate so it is reported as a refusal, never as a duplicate.
        if vm._contains_injection(text):
            from kiro_crew.vector_memory_runtime.write_outcomes import SemanticRejectCode

            # The same audited reject event the store's own screen logs.
            vectors._log_event(
                SemanticRejectCode.INJECTION.value,
                "episodic",
                "",
                None,
                vm._injection_audit_snippet(text),
                "owner",
            )
            return WriteResult("refused", reason="blocked_content")
        # Merge-only, as an import is: a full store refuses the episode instead of
        # retiring one of Crew's own.
        outcome = vectors.write_episodic_outcome(
            item.text,
            tags=_episode_tags(item.meta.get("crew.tags")) or None,
            importance=_episode_importance(item.meta.get("crew.importance")),
            source="owner",
            preserve_existing=True,
        )
        if outcome is EpisodicWriteOutcome.WRITTEN:
            # The store does not hand back the new row's id; dedup keeps the text
            # unique among live rows, so the newest live row holding it is this one.
            with vectors._db_lock:
                row = vectors.db.execute(
                    "SELECT id FROM episodic_memories WHERE text IN (?, ?) AND is_deleted = 0 "
                    "ORDER BY created_at DESC LIMIT 1",
                    (item.text, text),
                ).fetchone()
            if row is None:
                raise ProviderError("the episode was written but its id could not be read")
            return WriteResult("inserted", id=_EPISODE_PREFIX + str(row[0]))
        if outcome is EpisodicWriteOutcome.AT_CAPACITY:
            return WriteResult("refused", reason="at_capacity")
        return WriteResult("deduped")

    def blocking_revisions(self, scope: ProviderScope, item_id: str) -> list[Revision]:
        """The row's history from ``memory_revisions``, newest first (at most 200).

        Accepted changes only: a ``conflict`` row is a proposal awaiting review (an
        inferred forget, or an automated update the store did not apply), not a change
        the row took.
        """
        if item_id.startswith((_LESSON_PREFIX, _FACT_PREFIX)) and not item_id.startswith(
            _JSONL_PREFIX
        ):
            record_id = "key:" + item_id.split(":", 1)[1]
        elif item_id.startswith(_EPISODE_PREFIX):
            record_id = item_id[len(_EPISODE_PREFIX) :]
        else:
            return []
        vectors = self._vectors(scope)
        try:
            with vectors._db_lock:
                rows = vectors.db.execute(
                    "SELECT revision, operation, source, created_at FROM memory_revisions "
                    "WHERE record_id = ? AND status = 'accepted' ORDER BY id DESC LIMIT 200",
                    (record_id,),
                ).fetchall()
        except sqlite3.Error:
            # A store opened before the revisions table existed has no history to show.
            return []
        out: list[Revision] = []
        for row in rows:
            at = _timestamp(row[3])
            if at is None or not isinstance(row[0], int):
                continue
            out.append(Revision(row[0], at, str(row[1] or ""), str(row[2] or "")))
        return out

    def blocking_delete(self, scope: ProviderScope, item_id: str) -> WriteResult:
        vectors = self._vectors(scope)
        if item_id.startswith(_DOCUMENT_PREFIX):
            raise ProviderNotSupported("a Markdown document is edited in Crew's memory editor")
        if item_id.startswith(_JSONL_PREFIX):
            from kiro_crew.context import ContextBuilder

            found = next((r for r in self._jsonl_rows(scope, vectors) if r[0].id == item_id), None)
            if found is None:
                return WriteResult("unchanged", id=item_id, reason="not_found")
            store = "" if scope.store_id in ("", "default") else scope.store_id
            lessons = ContextBuilder.get_lessons_for(memory_store=store or None)
            ok = lessons.remove_row(found[1], found[2])
            return WriteResult("deleted" if ok else "unchanged", id=item_id)
        if item_id.startswith(_LESSON_PREFIX):
            key = item_id[len(_LESSON_PREFIX) :]
            row = vectors.get_semantic(key)
            if row is None or _lesson_item(row) is None:
                return WriteResult("unchanged", id=item_id, reason="not_found")
            # By the row's own key, never its text: a same-text lesson of another
            # scope, tier or clause is a different row and stays.
            ok = vectors.delete_semantic(key, "user_explicit")
        elif item_id.startswith(_FACT_PREFIX):
            ok = vectors.delete_semantic(item_id[len(_FACT_PREFIX) :], "owner")
        elif item_id.startswith(_EPISODE_PREFIX):
            ok = vectors.delete_episodic(item_id[len(_EPISODE_PREFIX) :])
        else:
            ok = False
        return WriteResult("deleted" if ok else "unchanged", id=item_id)


BUILTIN = BuiltinMemoryProvider()
