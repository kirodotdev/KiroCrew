"""Materialize supported active Files rows into an exclusively owned, empty staging home.

This is a memory import, not a machine backup. KMS generation, revision and service
clocks describe the cloud record; ``crew.*_at`` are the local item's clocks. The
snapshot contains neither credentials nor the original agent configurations. A member
gets a minimal local roster entry keyed by its immutable ID and a new private store.
The caller owns account/freshness checks, wire limits, and installation of the home.

:mod:`.kinds` names the kinds a row can be and which decoder rebuilds each; a row of
any other kind, or of a kind a pass does not send, refuses the whole snapshot.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import uuid
from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from kiro_crew import memory_record_metadata, memory_schema
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config.paths import peek_data_home
from kiro_crew.memory import (
    HISTORY_DIR_NAME,
    MEMORY_DIR_NAME,
    PREFERENCES_FILE,
    PROJECTS_FILE,
    WORKSPACE_DIR_NAME,
)
from kiro_crew.memory_cloud_sync import kinds, records
from kiro_crew.memory_cloud_sync.restore_episode import Episode, episode_from_record
from kiro_crew.memory_provider import builtin
from kiro_crew.memory_provider.contract import NewItem, was_cut
from kiro_crew.memory_provider.migration import screen_refuses
from kiro_crew.memory_stores import MEMORY_DB_FILE, MEMORY_STORES_DIR_NAME, memory_store_name_defect
from kiro_crew.owner_only_files import owner_only_opener
from kiro_crew.project_scope import scope_is_admissible
from kiro_crew.shared_crew.memory_changes import stamp_of
from kiro_crew.validation import ALLOWED_LESSON_APPLIES, ALLOWED_LESSON_CATEGORIES
from kiro_crew.vector_memory_constants import _contains_injection

_FIELDS = {
    "id",
    "content",
    "title",
    "summary",
    "memoryType",
    "metadata",
    "scopes",
    "status",
    "revision",
    "createdAt",
    "updatedAt",
}
_ENVELOPE = {
    records.META_FORMAT,
    records.META_STORE,
    records.META_ITEM_ID,
    records.META_KIND,
    records.META_CREATED_AT,
    records.META_UPDATED_AT,
}
# A single row can allocate an entire SQLite schema. Bound the disk amplification
# separately from the caller's NDJSON byte and row limits.
_MAX_MEMBERS = 128
_LOCAL_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", re.ASCII)


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _stamp(raw: str) -> str:
    _require(bool(_LOCAL_TIME.fullmatch(raw)), "Missing or unrepresentable local timestamp")
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).isoformat(timespec="microseconds")


def _unique_fields(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    _require(len(result) == len(pairs), "Duplicate field in stored JSON")
    return result


def _lesson_shape(value: object) -> None:
    # A string is the old SQLite (not JSONL) encoding. The provider's key-aware
    # decoder below must reproduce its rule and negative clause exactly.
    if isinstance(value, str):
        return
    if not isinstance(value, dict):
        raise ValueError("Unsupported lesson representation")
    _require(
        not value.keys()
        - {"rule", "negative", "repo_scope", "category", "applies", "written_by", "trigger"},
        "Unknown stored lesson field",
    )
    if "trigger" in value:
        from kiro_crew.lesson_triggers import parse_trigger

        parse_trigger(value["trigger"])
    for key in ("rule", "negative"):
        text = value.get(key)
        if key == "rule" or text is not None:
            _require(
                isinstance(text, str) and bool(text.strip()) and text == text.strip(),
                "Invalid lesson text or negative clause",
            )
    for key, allowed in (
        ("applies", ALLOWED_LESSON_APPLIES),
        ("category", ALLOWED_LESSON_CATEGORIES),
    ):
        if value.get(key) is not None:
            _require(value[key] in allowed, "Unsupported lesson category or tier")
    if value.get("repo_scope") is not None:
        _require(scope_is_admissible(value["repo_scope"]), "Invalid lesson repository scope")
    if value.get("written_by") is not None:
        _require(
            stamp_of(value["written_by"]) == value["written_by"], "Invalid lesson writer stamp"
        )


@dataclass(frozen=True)
class _Semantic:
    key: str
    raw: str
    source: str
    confidence: float
    created: str
    updated: str
    facets: memory_schema.MemoryFacets
    policy: dict

    def insert(self, db: sqlite3.Connection, lineage: str) -> None:
        params = memory_schema.semantic_insert_params(
            lineage, self.key, self.raw, self.confidence, self.source, self.created
        )
        db.execute(memory_schema.semantic_insert(lineage), (*params[:-1], self.updated))
        if lineage == memory_schema.LINEAGE_CREW and not self.facets.is_empty():
            db.execute(
                memory_schema.FACET_STAMP_SQL,
                memory_schema.facet_stamp_params(
                    memory_schema.semantic_item_id(self.key), self.facets
                ),
            )
        row = db.execute("SELECT * FROM semantic_memory WHERE key=?", (self.key,)).fetchone()
        memory_record_metadata.sync_record(
            db,
            kind="directive" if self.key.startswith("lesson.") else "fact",
            record_id=self.key,
            before=None,
            after=dict(row),
            source=self.source,
            now=self.updated,
            operation="restore",
            metadata=self.policy,
        )


def _semantic(
    kind: kinds.Kind, row: dict, meta: dict, created: str, updated: str
) -> tuple[str, _Semantic]:
    item_kind, item_id = meta[records.META_KIND], meta[records.META_ITEM_ID]
    # The kind admits the keys of the built-in namespaces only: the new home has
    # those, not the old home's custom policy.
    key = kind.key(item_id)
    lesson = kind is kinds.LESSON
    _require(created <= updated, "Unsupported native timestamp ordering")
    raw = meta[records.META_VALUE]
    value = json.loads(raw, object_pairs_hook=_unique_fields)
    # Validate the decoded tree too (escaped surrogates, exponent overflow, NaN).
    canonical = json.dumps(value, ensure_ascii=False, allow_nan=False)
    canonical.encode("utf-8")
    _require(
        value is not None and (not isinstance(value, str) or bool(value.strip())),
        "Empty stored value",
    )
    _require(
        not _contains_injection(canonical) and len(raw.encode("utf-8")) <= 4096,
        "Unrepresentable native semantic value",
    )
    confidence = float(meta["crew.confidence"])
    source = meta["crew.source"]
    _require(
        0 <= confidence <= 1 and source.strip() == source and bool(source) and source.isprintable(),
        "Invalid native provenance",
    )
    # The member fact projection exposes these two physical columns. The V1
    # schema has neither. A member lesson's repo scope also indexes the carve
    # filter; preserve both its authoritative JSON and that lookup column.
    private = meta[records.META_STORE] != records.GLOBAL_STORE
    facets = memory_schema.MemoryFacets(
        scope=(value.get("repo_scope") or "") if lesson and isinstance(value, dict) else "",
        session_key=meta.get("crew.session_key", "") if private and not lesson else "",
        derived_from=meta.get("crew.derived_from", "") if private and not lesson else "",
    )
    if "crew.facets" in meta:
        axes = json.loads(meta["crew.facets"], object_pairs_hook=_unique_fields)
        _require(
            private
            and isinstance(axes, dict)
            and axes.keys() == {"scope", "surface", "crew", "session_key", "derived_from"}
            and all(isinstance(v, str) for v in axes.values()),
            "Invalid Crew row facets",
        )
        facets = memory_schema.MemoryFacets(**axes)
    proof = (
        json.loads(meta["crew.record_meta"], object_pairs_hook=_unique_fields)
        if "crew.record_meta" in meta
        else {"observed_at": created}
    )
    if "crew.record_meta" in meta:
        _require(
            isinstance(proof, dict)
            and all(isinstance(proof.get(k), str) for k in ("status", "valid_from", "valid_until")),
            "Invalid semantic recall eligibility",
        )
    policy = memory_record_metadata.normalize_metadata(proof)
    native = dict(
        key=key,
        value_json=raw,
        source=source,
        confidence=confidence,
        session_key=(
            facets.session_key if private and (not lesson or "crew.session_key" in meta) else ""
        ),
        derived_from=(
            facets.derived_from if private and (not lesson or "crew.derived_from" in meta) else ""
        ),
    )
    if lesson:
        _lesson_shape(value)
        item = builtin._lesson_item(native)
    else:
        item = builtin._fact_item(native)
    extra = {
        k: v
        for k, v in meta.items()
        if k not in _ENVELOPE and k not in {records.META_VALUE, "crew.record_meta", "crew.facets"}
    }
    _require(
        item is not None
        and (item_kind, item_id, row["content"], row.get("title", ""), row["scopes"], extra)
        == (item.kind, item.id, item.text, item.title or "", list(item.scopes), item.meta),
        "Snapshot fields do not match the native semantic row",
    )
    return key, _Semantic(key, raw, source, confidence, created, updated, facets, policy)


@dataclass(frozen=True)
class _Document:
    filename: str
    content: str
    updated: str

    def write(self, directory: Path, *, replace: bool = False) -> None:
        """Create the file. *replace* publishes it whole over a running home's seeded anchor."""
        path = directory / self.filename
        target = path.with_name(f".{path.name}.{uuid.uuid4().hex}.load") if replace else path
        try:
            with open(target, "xb", opener=owner_only_opener) as out:
                out.write(self.content.encode("utf-8"))
                if replace:
                    out.flush()
                    os.fsync(out.fileno())
            stamp = datetime.fromisoformat(self.updated)
            micros = (stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(
                microseconds=1
            )
            os.utime(target, ns=(micros * 1000, micros * 1000))
            _require(
                datetime.fromtimestamp(target.stat().st_mtime, timezone.utc) == stamp,
                "Filesystem cannot represent the document timestamp",
            )
            if replace:
                replace_with_retry(target, path)
        except BaseException:
            if replace:
                target.unlink(missing_ok=True)
            raise


def _markdown(row: dict, meta: dict, filename: str, updated: str, expected: dict) -> _Document:
    _require(row["scopes"] == [], "Markdown records must not carry scopes")
    _require(
        {k: v for k, v in meta.items() if k not in _ENVELOPE} == expected,
        "Unrepresentable Markdown metadata",
    )
    return _Document(filename, row["content"], updated)


def _document(
    kind: kinds.Kind, row: dict, meta: dict, created: str, updated: str
) -> tuple[str, _Document]:
    # The file name is the kind's own key, never the record's title.
    name = kind.key(meta[records.META_ITEM_ID])
    _require(row["title"] == name and created == updated, "Invalid document identity or timestamps")
    filename = name + ".md"
    return filename, _markdown(row, meta, filename, updated, {"crew.doc": name})


def _history_day(
    kind: kinds.Kind, row: dict, meta: dict, created: str, updated: str
) -> tuple[str, _Document]:
    day = kind.key(meta[records.META_ITEM_ID])
    _require(
        row["title"] == day
        and date.fromisoformat(day).isoformat() == day
        and created == day + "T00:00:00.000000+00:00",
        "Invalid history identity or date",
    )
    filename = "history/" + day + ".md"
    return filename, _markdown(row, meta, filename, updated, {"crew.source": "history"})


def _episode(
    kind: kinds.Kind, row: dict, meta: dict, created: str, updated: str
) -> tuple[str, Episode]:
    episode = episode_from_record(row, meta, created, updated, _ENVELOPE)
    return "episode:" + episode.id, episode


_Record = _Semantic | _Document | Episode
_Restore = Callable[[kinds.Kind, dict, dict, str, str], tuple[str, _Record]]
# What rebuilds a row of each kind, and the key the row has within its store.
_RESTORES: Mapping[str, _Restore] = kinds.handlers(
    "restore",
    {
        kinds.RESTORE_SEMANTIC: _semantic,
        kinds.RESTORE_EPISODE: _episode,
        kinds.RESTORE_DOCUMENT: _document,
        kinds.RESTORE_HISTORY_DAY: _history_day,
    },
)


def _decode(row: dict) -> tuple[str, str, _Record]:
    _require(not row.keys() - _FIELDS and row["status"] == "active", "Unsupported Files row")
    meta = row["metadata"]
    kind, label = meta[records.META_KIND], meta[records.META_STORE]
    _require(meta[records.META_FORMAT] == records.FORMAT_VERSION, "Unsupported Crew format")
    known = kinds.classify(kind, meta[records.META_ITEM_ID])
    if known is None or known.restore is None or not known.sent:
        # A pass sends no such row, so nothing here knows how to rebuild it.
        raise ValueError("Unsupported Crew item kind")
    if label != records.GLOBAL_STORE:
        member = label.removeprefix(records.MEMBER_STORE_PREFIX)
        _require(
            member != label and member != "default" and memory_store_name_defect(member) is None,
            "Unsupported stable member ID",
        )
    _require(
        row["memoryType"] == ("USER_PREFERENCE" if kind == "preference" else "SEMANTIC"),
        "Cloud memory type disagrees with Crew kind",
    )
    _require(
        row.get("summary", "") in ("", row["content"], row["content"][:200]),
        "Independent cloud summary cannot be stored",
    )
    _require(
        not was_cut(row["content"])
        and not screen_refuses(NewItem(kind, row["content"], meta=meta), new_lesson=False),
        "Native content screen refused row",
    )
    _require(bool(row["content"].strip()), "Cannot store an empty memory")
    created, updated = (_stamp(meta[k]) for k in (records.META_CREATED_AT, records.META_UPDATED_AT))
    _require(known.needs <= meta.keys(), "Row lacks what its kind needs to be rebuilt")
    key, record = _RESTORES[known.restore](known, row, meta, created, updated)
    return label, key, record


def validate_restorable(payload: dict) -> None:
    """Check an outbound record using the same decoder as an active snapshot row."""
    row = {k: payload[k] for k in ("content", "metadata", "memoryType") if k in payload}
    # A snapshot row always carries a title and its scopes, empty when the record has none.
    row.update(status="active", title=payload.get("title", ""), scopes=payload.get("scopes", []))
    try:
        _decode(row)
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
        raise records.Unsendable("unrestorable") from None


def _create_global(db: sqlite3.Connection) -> None:
    # Use the native migration ladder without VectorMemoryStore.init(), which
    # consults (and can create) the process-wide data home and takes live locks.
    from kiro_crew.vector_memory_lifecycle import _MIGRATIONS

    now = datetime.now(timezone.utc).isoformat()
    for version, ddl, migrate in _MIGRATIONS:
        memory_schema.execute_script(db, ddl)
        if migrate is not None:
            migrate(db)
        db.execute("INSERT INTO schema_version VALUES (?,?)", (version, now))
    memory_record_metadata.ensure_schema(db)


def _write_store(path: Path, member: str | None, items: dict, cleanup: ExitStack) -> None:
    from kiro_crew.vector_memory_member import create_member_database

    if member is None:
        with open(path, "xb", opener=owner_only_opener):
            pass
        cleanup.callback(path.unlink, missing_ok=True)
    else:
        create_member_database(path, member_id=member, store_id=path.parent.name)
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        if member is None:
            _create_global(db)
        insert_rows(db, member, items)


def insert_rows(db: sqlite3.Connection, member: str | None, items: dict) -> None:
    """Write one store's decoded rows inside the caller's open transaction. No commit."""
    for item in items.values():
        if isinstance(item, (_Semantic, Episode)):
            item.insert(db, memory_schema.LINEAGE_CREW if member else memory_schema.LINEAGE_V1)
        elif member and isinstance(item, _Document) and item.filename.startswith("history/"):
            day = item.filename[len("history/") : -len(".md")]
            db.execute(
                "INSERT INTO memory_history(day,content,revision,updated_at) VALUES (?,?,1,?)",
                (day, item.content, item.updated),
            )
            db.execute(
                "INSERT INTO memory_fts(path,content) VALUES (?,?)",
                ("history:" + day, item.content),
            )


def global_documents(items: dict) -> list[_Document]:
    """The Global store's Markdown documents: the two anchors and every history day.

    The number of days is not held to the window one local read returns
    (``MemoryStore._HISTORY_SNAPSHOT_MAX_ENTRIES``). A home prunes its old days and
    the account keeps the records of them, so a Crew synced for more than a year has
    more days in its snapshot than that window; refusing them refused the whole
    restore. The snapshot's own size and each record's bounds still apply, and the
    restored home prunes by ``memory.history_max_days`` as any home does.
    """
    return [item for item in items.values() if isinstance(item, _Document)]


def member_anchors(items: dict) -> dict[str, _Document | str]:
    """A private store's two manual anchors: the snapshot's document, or the blank heading."""
    found: dict[str, _Document | str] = {}
    for name, filename in zip(kinds.DOCUMENT_NAMES, (PREFERENCES_FILE, PROJECTS_FILE), strict=True):
        anchor = items.get(filename)
        found[filename] = (
            anchor if isinstance(anchor, _Document) else kinds.new_member_document(name)
        )
    return found


def build_member_store(directory: Path, member: str, items: dict, cleanup: ExitStack) -> None:
    """Create one private store in the new, absent *directory*: its database and anchors."""
    directory.mkdir(mode=0o700)
    _write_store(directory / MEMORY_DB_FILE, member, items, cleanup)
    # Provision the same blank manual anchors as a new local member.
    # These are never populated from private file paths in cloud rows.
    manual = directory / MEMORY_DIR_NAME
    manual.mkdir(mode=0o700)
    for filename, anchor in member_anchors(items).items():
        if isinstance(anchor, _Document):
            anchor.write(manual)
            continue
        with open(manual / filename, "x", encoding="utf-8", opener=owner_only_opener) as out:
            out.write(anchor)


def member_roster(member: str, store: str) -> tuple[dict, dict]:
    """The minimal ``agents`` row and ``memory_stores`` declaration of a restored member."""
    # A blank label for `mate` would read as Bot and route to another
    # restored member named `bot`. The file has IDs, not display names.
    return (
        {"member_id": member, "display_name": member, "memory_store": store},
        {"memory_version": 2, "owner_member_id": member, "owner_member": member},
    )


class RestoreStores:
    """Use ``with RestoreStores(private_empty_home) as stores: stores.add(row)``.

    Only a clean context exit writes the stores. This object never switches the
    process's home or opens a live Crew store. The staging directory must remain
    under the caller's exclusive control.
    """

    def __init__(self, home: Path) -> None:
        self._groups: dict[str, dict[str, _Record]] = {records.GLOBAL_STORE: {}}
        self._state = "new"
        self._home = home.parent.resolve(strict=True) / home.name

    def __enter__(self) -> RestoreStores:
        _require(self._state == "new", "RestoreStores is single-use")
        self._begin()
        self._state = "open"
        return self

    def add(self, row: dict) -> None:
        _require(self._state == "open", "No active restore")
        self._state = "failed"
        try:
            label, key, record = _decode(row)
        except (KeyError, TypeError, RecursionError, OverflowError) as exc:
            raise ValueError("Malformed native record") from exc
        if label not in self._groups:
            _require(len(self._groups) <= _MAX_MEMBERS, "Too many private stores to materialize")
        group = self._groups.setdefault(label, {})
        _require(key not in group, "Duplicate native item in a store")
        group[key] = record
        self._state = "open"

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                _require(self._state == "open", "Restore aborted after invalid row")
                self._finish()
        except OverflowError as error:
            raise ValueError("Native value or timestamp is out of range") from error
        except sqlite3.Error as error:
            raise OSError("Could not materialize the staged SQLite database") from error
        finally:
            self._groups = {}
            self._state = "closed"

    def _empty_home(self) -> os.stat_result:
        st = self._home.lstat()
        _require(
            os.name == "posix"
            and not self._home.is_relative_to(peek_data_home().resolve())
            and stat.S_ISDIR(st.st_mode)
            and st.st_uid == getattr(os, "geteuid", lambda: -1)()
            and stat.S_IMODE(st.st_mode) == 0o700
            and not any(self._home.iterdir()),
            "Restore requires a private empty staging directory",
        )
        return st

    def _begin(self) -> None:
        self._identity = self._empty_home()

    def _finish(self) -> None:
        _require(os.path.samestat(self._identity, self._empty_home()), "Staging home changed")
        self._materialize()

    def _materialize(self) -> None:
        # Otherwise the config loader elects the first private member as default.
        agents: dict[str, dict] = {"default": {"memory_store": "default"}}
        declarations: dict[str, dict] = {"default": {"memory_version": 1}}
        global_items = self._groups[records.GLOBAL_STORE]
        with ExitStack() as cleanup:
            _write_store(self._home / MEMORY_DB_FILE, None, global_items, cleanup)
            docs = global_documents(global_items)
            if docs:
                workspace = self._home / WORKSPACE_DIR_NAME
                workspace.mkdir(mode=0o700)
                cleanup.callback(shutil.rmtree, workspace)
                directory = workspace / MEMORY_DIR_NAME
                directory.mkdir(mode=0o700)
                (directory / HISTORY_DIR_NAME).mkdir(mode=0o700)
                for doc in docs:
                    doc.write(directory)
            root = self._home / MEMORY_STORES_DIR_NAME
            if len(self._groups) > 1:
                root.mkdir(mode=0o700)
                cleanup.callback(shutil.rmtree, root)
            for label, items in self._groups.items():
                if label == records.GLOBAL_STORE:
                    continue
                member = label.removeprefix(records.MEMBER_STORE_PREFIX)
                name = f"member-{uuid.uuid4().hex}"
                build_member_store(root / name, member, items, cleanup)
                agents[member], declarations[name] = member_roster(member, name)
            path = self._home / "config.json"
            with open(path, "x", encoding="utf-8", opener=owner_only_opener) as stream:
                cleanup.callback(path.unlink, missing_ok=True)
                json.dump(
                    {
                        "agents": agents,
                        "default_agent": "default",
                        "memory_stores": declarations,
                        "memory": {"migrated": True},
                    },
                    stream,
                )
            cleanup.pop_all()
