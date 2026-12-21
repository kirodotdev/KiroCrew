"""Read-only eligibility proof for a stopped, freshly provisioned personal home."""

from __future__ import annotations

import gzip
import io
import json
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import Any, NoReturn

from kiro_crew.memory_cloud_sync import kinds
from kiro_crew.memory_cloud_sync.launch_sources import LoadRefused

RECEIPT = "launch-import.json"
_MAX_DB_BYTES = 32 << 20
_MAX_CONFIG_BYTES = 8 << 20


def _euid() -> int:
    # getattr: os.geteuid is absent on Windows; -1 owns no file, so the check refuses there.
    return getattr(os, "geteuid", lambda: -1)()


def _regular(st: os.stat_result) -> bool:
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == _euid()


def _stamp(st: os.stat_result) -> tuple[int, ...]:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _refuse(code: str = "not_empty") -> NoReturn:
    raise LoadRefused(code)


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    from kiro_crew.pinned_fs import pin_parent

    if not path.is_absolute() or ".." in path.parts:
        _refuse()
    fd = pin_parent(str(path), what="memory restore directory", refusal=ValueError)
    try:
        yield fd
    finally:
        os.close(fd)


def _entries(path: Path) -> set[str]:
    try:
        with _directory(path) as fd, os.scandir(fd) as entries:
            names: set[str] = set()
            for entry in entries:
                if len(names) >= 2048:
                    _refuse()
                names.add(entry.name)
            return names
    except FileNotFoundError:
        return set()


def _read(path: Path, limit: int) -> tuple[bytes, int] | None:
    """No link at any component; never block opening a FIFO or read a device."""
    from kiro_crew.bounded_read import bounded_read

    try:
        with _directory(path.parent) as directory:
            st = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            if not _regular(st) or st.st_size > limit:
                _refuse()
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                if _stamp(st) != _stamp(os.fstat(fd)):
                    _refuse()
                data = bounded_read(stream, limit + 1)
                if len(data) != st.st_size or _stamp(os.fstat(fd)) != _stamp(st):
                    _refuse()
                return data, st.st_mtime_ns
    except FileNotFoundError:
        return None


def _config_bytes(home: Path, config: Any) -> tuple[bytes | None, bytes | None]:
    from kiro_crew.config import loosening_provenance as lp
    from kiro_crew.config.loader_document import _content_digest_of
    from kiro_crew.sandbox_precreate import _EMPTY_CEILING_DOCUMENT

    if config._base_unreadable or config._overlay_unreadable or config.degraded_sections:
        _refuse()
    enforcing = lp.enforcement_active()
    blobs = []
    for leaf in (lp.LEAF_CONFIG, lp.LEAF_CONFIG_LOCAL):
        if (
            _read(home / lp.RECORD_DIR_LEAF / lp._INFLIGHT_SUBDIR / (leaf + ".sha256"), 128)
            is not None
        ):
            _refuse("unavailable")
        endorsed = home / lp.RECORD_DIR_LEAF / lp.ENDORSED_SUBDIR / leaf
        if str(endorsed) in lp._unrestored:
            _refuse("unavailable")
        held = _read(endorsed, _MAX_CONFIG_BYTES)
        current = _read(home / leaf, _MAX_CONFIG_BYTES)
        disk = None if current is None else current[0]
        if held is not None and held[0] != disk:
            _refuse("unavailable")  # Never turn an unapproved edit into a trusted save.
        if held is None and disk is not None:
            # The namespace sandbox creates its empty overlay seal after boot
            # adoption. It overrides no settings and stays in the original home;
            # bind its bytes without copying or endorsing it. Never extend this
            # exception to the base, which we DO publish as endorsed.
            if leaf == lp.LEAF_CONFIG or (enforcing and disk != _EMPTY_CEILING_DOCUMENT):
                _refuse("unavailable")
        blobs.append(disk if held is None else held[0])
    normalized = [
        (
            None
            if b is None
            else b.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").encode()
        )
        for b in blobs
    ]
    if getattr(config, "_content_digest", None) != _content_digest_of(normalized):
        _refuse("unavailable")  # config and the layout must describe precisely these files
    return blobs[0], blobs[1]


def _schema(db: Any) -> dict[str, tuple[str, str | None]]:
    result: dict[str, tuple[str, str | None]] = {}
    for typ, name, ddl in db.execute("SELECT type,name,sql FROM sqlite_schema LIMIT 256"):
        if len(result) >= 255:
            _refuse()
        # The Global runtime bootstraps schema_version before the migration ladder
        # with the same columns and constraints but different whitespace.
        result[name] = (typ, "".join(ddl.split()) if name == "schema_version" and ddl else ddl)
    return result


def _reference(scratch: Path, member: bool = False) -> tuple:
    """The native DDL is the allowlist. Never execute a view or virtual table
    just because a database with unrecognized DDL used a recognized table name."""
    from kiro_crew import memory_record_metadata
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.memory_cloud_sync.restore_stores import _write_store

    path = scratch / ("reference-member.db" if member else "reference-global.db")
    with ExitStack() as cleanup:
        _write_store(path, "reference" if member else None, {}, cleanup)
        with closing(sqlite3.connect(path)) as db:
            required = _schema(db)
            with db:
                memory_record_metadata.reconcile(db, full=True)
            permitted = _schema(db)
            # FTS has initialization records even in an empty DB. Compare with
            # the current SQLite library's baseline, not a hardcoded blob.
            fts = (
                {
                    tab: list(db.execute(f"SELECT * FROM {tab} ORDER BY 1"))
                    for tab in ("memory_fts_data", "memory_fts_config")
                }
                if member
                else {}
            )
            return required, permitted, fts


_BOOT_EVENT = (
    1,
    "migration",
    "system",
    "auto_migrate",
    None,
    "semantic=0 episodic=0 skipped=0",
    "auto",
)


def _boot_event_time(db: Any) -> str | None:
    from datetime import datetime, timezone

    events = list(db.execute("SELECT * FROM memory_events LIMIT 2"))
    sequence = list(db.execute("SELECT name, seq, typeof(seq) FROM sqlite_sequence LIMIT 2"))
    if not events and not sequence:
        return None
    if (
        len(events) != 1
        or events[0][:-1] != _BOOT_EVENT
        or sequence != [("memory_events", 1, "integer")]
    ):
        _refuse("not_empty")
    stamp = events[0][-1]
    try:
        parsed = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        _refuse("not_empty")
    if parsed.tzinfo != timezone.utc or parsed.isoformat() != stamp:
        _refuse("not_empty")
    return stamp


def _empty_repair_cursor(key: str, value: str) -> bool:
    """Zero-result scans of an empty store are derived and cannot bind a new generation.

    Populated scans and unknown metadata still refuse. On the imported data the
    repair job must run anew, rather than inheriting the old empty-store cursor.
    """
    from kiro_crew import memory_self_repair as repair

    if key not in (repair._EMPTY_KEY, repair._DUPLICATE_KEY, repair._DUPLICATE_SCAN_KEY):
        return False
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return False
    if not isinstance(parsed, dict):
        return False
    if key == repair._EMPTY_KEY:
        return parsed.get("kind") in (0, 1, 2) and parsed == {
            "tag": repair._EMPTY_RULES,
            "kind": parsed["kind"],
            "after": "",
            "repaired": 0,
        }
    if key == repair._DUPLICATE_SCAN_KEY:
        return parsed in ({}, {"after": "", "keepers": {}, "count": 0, "ids": []})
    at = parsed.get("at")
    return (
        isinstance(at, (int, float))
        and not isinstance(at, bool)
        and at > 0
        and parsed == {"at": at, "count": 0, "ids": []}
    )


def _empty_database(
    path: Path, reference: tuple, *, store: str = "default", owner: str = ""
) -> None:
    from kiro_crew import memory_schema
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.vector_memory_lifecycle import _MIGRATIONS

    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        required, permitted, fts = reference
        actual = _schema(db)
        if required.keys() - actual.keys() or actual.items() - permitted.items():
            _refuse()
        tables = {name for name, (typ, _) in actual.items() if typ == "table"}
        member = store != "default"
        for tab, expected_rows in fts.items():
            if list(db.execute(f"SELECT * FROM {tab} ORDER BY 1 LIMIT 4")) != expected_rows:
                _refuse("not_empty")
        # All names came from the native reference, never from arbitrary SQL.
        # An additive table from a newer runtime is safe only while empty.
        bookkeeping = {
            "member_database",
            "schema_version",
            "memory_meta",
            "memory_reconcile_state",
            "memory_fts",
            *fts,
        }
        if not member:
            _boot_event_time(db)
            bookkeeping.update(("memory_events", "sqlite_sequence"))
        for table in tables - bookkeeping:
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                _refuse("not_empty")
        lineage = memory_schema.LINEAGE_CREW if member else memory_schema.LINEAGE_V1
        if memory_schema.detect_lineage(db) != lineage or db.execute(
            "PRAGMA quick_check(1)"
        ).fetchone() != ("ok",):
            _refuse()
        versions = list(
            db.execute("SELECT version, applied_at FROM schema_version ORDER BY version LIMIT 5")
        )
        expected = [memory_schema.CREW_SCHEMA_VERSION] if member else [v for v, _, _ in _MIGRATIONS]
        if [v for v, _ in versions] != expected:
            _refuse()
        meta = [
            row
            for row in db.execute("SELECT key,value,updated_at FROM memory_meta ORDER BY key")
            if not _empty_repair_cursor(row[0], row[1])
        ]
        allowed_meta = [(memory_schema.LINEAGE_META_KEY, lineage)] if member else []
        if [(k, v) for k, v, _ in meta] != allowed_meta:
            _refuse("not_empty")
        if member and list(db.execute("SELECT * FROM member_database LIMIT 2")) != [
            (1, memory_schema.MEMBER_DATABASE_FORMAT, owner, store)
        ]:
            _refuse()
        if "memory_reconcile_state" in tables:
            from kiro_crew.memory_record_metadata import _RECONCILED, _layout, _version

            seeded = {(rel, _version(), _layout(db, rel, pk)) for rel, _, pk in _RECONCILED}
            if set(db.execute("SELECT * FROM memory_reconcile_state")) - seeded:
                _refuse()


def _reserved_bindings(home: Path) -> set[str]:
    # records_dir() may migrate live data. Read *only the filenames* in both
    # layouts; never read a DM record, resolve its key, or start a migration.
    from kiro_crew.member_records import LEGACY_PARENT, MEMBER_RECORDS_LEAF
    from kiro_crew.members import DM_BINDINGS_DIR_NAME

    return _entries(home / MEMBER_RECORDS_LEAF / DM_BINDINGS_DIR_NAME) | _entries(
        home / LEGACY_PARENT / DM_BINDINGS_DIR_NAME
    )


def _store_copy(scratch: Path, path: Path, reference: tuple, *, backup: bool = False) -> None:
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        target = Path(tmp) / "memory.db"
        for suffix in (("",) if backup else ("", "-wal", "-shm", "-journal")):
            item = _read(path.with_name(path.name + suffix), _MAX_DB_BYTES)
            if item is None:
                if not suffix:
                    _refuse()
                continue
            if suffix == "-journal":
                _refuse()
            if suffix == "-shm":
                continue
            data = item[0]
            if backup and path.suffix == ".gz":
                with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
                    data = compressed.read(_MAX_DB_BYTES + 1)
                    if len(data) > _MAX_DB_BYTES:
                        _refuse()
            target.with_name(target.name + suffix).write_bytes(data)
        _empty_database(target, reference)


def _member_backups(root: Path, scratch: Path) -> None:
    """A stopped empty store may have left its lifetime lock and a seed-only hot backup."""
    import hashlib
    import re
    import zipfile

    from kiro_crew import member_memory_backup as backup
    from kiro_crew.memory_cloud_sync.restore_stores import member_anchors
    from kiro_crew.memory_stores import validate_memory_store_name

    reference = None
    anchors = {"memory/" + leaf: str(value).encode() for leaf, value in member_anchors({}).items()}
    for store in _entries(root):
        if store == ".namespace.lock":
            _read(root / store, 0)
            continue
        validate_memory_store_name(store)
        for leaf in _entries(root / store):
            if leaf in (backup._STORE_USE_LOCK, ".restore.lock"):
                _read(root / store / leaf, 0)
                continue
            if not re.fullmatch(r"memory\.\d{8}T\d{12}Z-[0-9a-f]{32}\.zip", leaf):
                _refuse()
            item = _read(root / store / leaf, _MAX_DB_BYTES)
            if item is None:
                _refuse()
            with zipfile.ZipFile(io.BytesIO(item[0])) as bundle:
                names = bundle.namelist()
                if (
                    len(names) != len(set(names))
                    or set(names) - {backup.MANIFEST, "memory.db", *anchors}
                    or sum(row.file_size for row in bundle.infolist()) > _MAX_DB_BYTES
                ):
                    _refuse()
                manifest = json.loads(bundle.read(backup.MANIFEST))
                owner = manifest["member_id"]
                hashes = backup._manifest_valid(manifest, store, owner)
                if set(names) != hashes.keys() | {backup.MANIFEST}:
                    _refuse()
                for name, expected in hashes.items():
                    data = bundle.read(name)
                    if hashlib.sha256(data).hexdigest() != expected:
                        _refuse()
                    if name in anchors:
                        if data != anchors[name]:
                            _refuse()
                    elif name == "memory.db":
                        if reference is None:
                            reference = _reference(scratch, member=True)
                        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
                            path = Path(tmp) / "memory.db"
                            path.write_bytes(data)
                            _empty_database(path, reference, store=store, owner=owner)
                    else:
                        _refuse()


def inspect(home: Path, config: Any, scratch: Path, owner: str) -> dict:
    from kiro_crew import memory_backup
    from kiro_crew.memory import PREFERENCES_FILE, PROJECTS_FILE, MemoryStore, memory_dir
    from kiro_crew.memory_cloud_sync import instance
    from kiro_crew.memory_files import LocalMemoryFiles
    from kiro_crew.memory_provider.resolver import builtin_background_allowed
    from kiro_crew.memory_stores import MEMBER_BACKUPS_DIR_NAME

    # Never overwrite a base home retired by an earlier version of the importer.
    if _entries(home / "memory-generation"):
        _refuse()
    if (
        not config.memory.migrated
        or not builtin_background_allowed(None, config)
        or memory_dir() != home / "workspace/memory"
        or set(config.memory_stores) - {"default"}
        or set(config.agents) - {"default"}
        or type(MemoryStore()._files) is not LocalMemoryFiles
        or _reserved_bindings(home)
    ):
        _refuse()
    base, overlay = _config_bytes(home, config)
    roster = {"agents", "default_agent", "memory_stores"}
    if not base or roster.intersection(json.loads(overlay or b"{}")):
        _refuse()
    original = json.loads(base)
    if original.get("default_agent", "default") != "default" or set(
        original.get("memory_stores", {})
    ) - {"default"}:
        _refuse()
    default_agent = original.get("agents", {}).get("default", {})
    default_store = original.get("memory_stores", {}).get("default", {})
    if (
        default_agent.get("memory_store", "default") != "default"
        or default_agent.get("member_id", "") not in ("", "default")
        or default_store.get("owner_member_id")
        or default_store.get("owner_member")
        or default_store.get("former_owner")
        or default_store.get("memory_version", 1) != 1
    ):
        _refuse()
    sync = home / "memory_cloud_sync"
    entries = _entries(sync)
    if "instance.json" in entries:
        _read(sync / "instance.json", _MAX_CONFIG_BYTES)
    own = instance.recorded(sync)
    known = {"instance.json", "upload.claim", "status.json"}
    if own:
        if own.source_id or own.owner_binding not in (None, owner):
            _refuse()
        checkpoint = "CREW-" + own.id + ".json"
        previous = _read(sync / checkpoint, _MAX_CONFIG_BYTES)
        if previous and json.loads(previous[0]).get("rows") != []:
            _refuse()
        known.add(checkpoint)
    if entries - known:
        _refuse()
    stores = home / "memory_stores"
    if _entries(stores) - {MEMBER_BACKUPS_DIR_NAME}:
        _refuse()
    locks = stores / MEMBER_BACKUPS_DIR_NAME
    _member_backups(locks, scratch)
    for path in (home / "lessons.jsonl", home / "workspace/lessons.jsonl"):
        _read(path, 0)
    docs = home / "workspace/memory"
    seeds = {
        f: kinds.blank_documents(False, n)[0].encode()
        for f, n in zip((PREFERENCES_FILE, PROJECTS_FILE), kinds.DOCUMENT_NAMES, strict=True)
    }
    if _entries(docs) - seeds.keys() - {".write.lock", "history"} or _entries(docs / "history") - {
        ".append.lock"
    }:
        _refuse()
    for path in (docs / ".write.lock", docs / "history/.append.lock"):
        _read(path, 0)
    for leaf, seed in seeds.items():
        found = _read(docs / leaf, len(seed))
        if found and found[0] != seed:
            _refuse()
    reference = _reference(scratch)
    _store_copy(scratch, home / "memory.db", reference)
    backups = home / "backups"
    for leaf in _entries(backups):
        if leaf == ".restore.lock":
            _read(backups / leaf, 0)
            continue
        if not leaf.startswith("memory.") or not leaf.endswith((".db", ".db.gz")):
            _refuse()
        memory_backup.snapshot_time(backups / leaf)
        _store_copy(scratch, backups / leaf, reference, backup=True)
    return original
