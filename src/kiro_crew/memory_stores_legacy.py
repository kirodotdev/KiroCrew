"""The upgrade that gives a member store made before durable ids its member identity.

An owner of :mod:`kiro_crew.memory_stores`, which stays the import path: it reads that
module's own names at call time (``_facade()``), and a patch through it reaches the
names defined here (:mod:`kiro_crew._facade_mirror`).
"""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from types import ModuleType

# Logs under the facade's name, which log filters and caplog assertions key on.
logger = logging.getLogger("kiro_crew.memory_stores")


def _facade() -> ModuleType:
    """The facade, read from ``sys.modules`` when called; it imports this module first."""
    return sys.modules["kiro_crew.memory_stores"]


#: Ownership manifest an earlier member-store layout wrote beside ``memory.db``.
#: Read as corroborating evidence by the upgrade below, never written, never
#: required, and left in place afterwards.
LEGACY_MEMBER_MANIFEST = "member-memory.json"

#: ``memory_meta`` key under which that same layout stamped the owning member
#: into the database itself, beside :data:`~kiro_crew.memory_schema.STORE_NAME_META_KEY`.
#: The current schema does not write it; the upgrade reads it as one more
#: label that has to name the member bound today.
LEGACY_OWNER_MEMBER_META_KEY = "owner_member"

#: What an operator does about a V2 store the upgrade refuses to touch. One
#: string so the boot log and ``kirocrew doctor`` say the same thing.
LEGACY_MEMBER_STORE_REMEDY = (
    "edit config.json so exactly one Bot has memory_store set to this store "
    "and an empty member_id, and make the store's owner_member name that member"
)

_CREATE_TABLE_RE = re.compile(r"CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(\w+)", re.IGNORECASE)


def _legacy_member_manifest_owner(directory: Path) -> tuple[bool, str]:
    """``(present, owner_member)`` from the store's old manifest; malformed is an error."""
    import json

    manifest = directory / LEGACY_MEMBER_MANIFEST
    try:
        raw = manifest.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, ""
    except OSError as exc:
        raise _facade().UnknownMemoryStore(
            f"{LEGACY_MEMBER_MANIFEST} is unreadable: {exc}"
        ) from exc
    except UnicodeDecodeError as exc:
        # A ValueError, not an OSError: without this arm it escapes the
        # per-store refusal and ends the upgrade scan for every other store.
        raise _facade().UnknownMemoryStore(f"{LEGACY_MEMBER_MANIFEST} is not UTF-8") from exc
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        # RecursionError: nesting past the interpreter's limit, a hand-edited file.
        raise _facade().UnknownMemoryStore(f"{LEGACY_MEMBER_MANIFEST} is not valid JSON") from exc
    owner = value.get("owner_member") if isinstance(value, dict) else None
    if not isinstance(owner, str) or not owner:
        raise _facade().UnknownMemoryStore(f"{LEGACY_MEMBER_MANIFEST} names no owner_member")
    return True, owner


def _require_private_member_database(path: Path) -> None:
    """Refuse *path* unless it is a regular file with exactly one name.

    A symlink would let the upgrade act on a file outside the store directory,
    and a hard link means the same inode is ALSO some other store's database:
    writing identity through one name relabels the other, silently. Same rule
    as the namespace lock, applied before every read and every write the
    upgrade makes, since the two are not one open.
    """
    import stat

    try:
        info = path.lstat()
    except FileNotFoundError:
        raise _facade().UnknownMemoryStore(f"{_facade().MEMORY_DB_FILE} is missing") from None
    if not stat.S_ISREG(info.st_mode):
        raise _facade().UnknownMemoryStore(f"{_facade().MEMORY_DB_FILE} is not a regular file")
    if info.st_nlink != 1:
        raise _facade().UnknownMemoryStore(
            f"{_facade().MEMORY_DB_FILE} is hard-linked to another file"
        )


def _legacy_member_database_identity(path: Path, store: str, alias: str) -> str:
    """The member id an unfinished upgrade already wrote into *path*, or ``""``.

    Read-only. Refuses a file that is not a member-lineage database, one whose
    own ``memory_meta`` stamps (``store_name``, and the old layout's
    ``owner_member``) name another store or member, or one whose
    ``member_database`` row names another store: that file belongs to someone
    else and adopting it would hand this member their memory. A database copied
    or restored into the wrong store directory carries the stamps of where it
    came from, which is what makes the misplacement detectable here.
    """
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.memory_schema import MEMBER_DATABASE_FORMAT, STORE_NAME_META_KEY

    _require_private_member_database(path)
    from kiro_crew.sqlite_uri import read_only_uri

    try:
        connection = sqlite3.connect(read_only_uri(path.resolve()), uri=True)
    except sqlite3.Error as exc:
        raise _facade().UnknownMemoryStore(
            f"{_facade().MEMORY_DB_FILE} is unreadable: {exc}"
        ) from exc
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type IN ('table', 'view')"
            )
        }
        if "memory_items" not in tables:
            raise _facade().UnknownMemoryStore(
                f"{_facade().MEMORY_DB_FILE} does not hold the member memory schema"
            )
        if "memory_meta" in tables:
            stamps = dict(
                connection.execute(
                    "SELECT key, value FROM memory_meta WHERE key IN (?, ?)",
                    (STORE_NAME_META_KEY, LEGACY_OWNER_MEMBER_META_KEY),
                )
            )
            for key, expected in (
                (STORE_NAME_META_KEY, store),
                (LEGACY_OWNER_MEMBER_META_KEY, alias),
            ):
                if key in stamps and stamps[key] != expected:
                    raise _facade().UnknownMemoryStore(
                        f"{_facade().MEMORY_DB_FILE} records {key} {stamps[key]!r}, not {expected!r}"
                    )
        if "member_database" not in tables:
            return ""
        row = connection.execute(
            "SELECT format_version, member_id, store_id FROM member_database WHERE singleton=1"
        ).fetchone()
    except sqlite3.Error as exc:
        raise _facade().UnknownMemoryStore(
            f"{_facade().MEMORY_DB_FILE} is unreadable: {exc}"
        ) from exc
    finally:
        connection.close()
    if row is None:
        return ""
    if row[0] != MEMBER_DATABASE_FORMAT or not isinstance(row[1], str) or not row[1]:
        raise _facade().UnknownMemoryStore(
            f"{_facade().MEMORY_DB_FILE} carries an unsupported member identity"
        )
    if row[2] != store:
        raise _facade().UnknownMemoryStore(
            f"{_facade().MEMORY_DB_FILE} already records the identity of store {row[2]!r}"
        )
    return row[1]


def _is_stripped_member_declaration(config, name: str, record: object) -> bool:
    """Whether *record* is a member store's declaration that lost its identity fields.

    A write that rebuilds ``config.json`` from a schema without the member
    fields (an older CLI still on ``PATH`` that predates them) leaves a member
    store's record as a plain V1 declaration: ``memory_version`` falls back to
    1 and ``owner_member_id`` / ``owner_member`` are gone, while its bound Crew
    Member loses ``member_id``. The store's ``memory.db`` still carries its
    ``member_database`` row, so every resolver refuses the store -- V1 cannot
    open a member database and the record does not declare V2.

    True only when the record is a non-default V1 declaration with no
    ``owner_member_id``, exactly one Crew Member with an empty ``member_id`` is
    bound to it, and its ``memory.db`` is a regular single-name file whose
    ``member_database`` row names THIS store. An ordinary V1 named store has no
    such row, so it is never a candidate and never warned about. Read-only;
    every failure reads as "not stripped".
    """
    from kiro_crew.vector_memory import read_member_database_identity

    if name == _facade().DEFAULT_MEMORY_STORE or getattr(record, "memory_version", 1) == 2:
        return False
    if getattr(record, "owner_member_id", ""):
        return False
    bound = [
        agent for agent in config.agents.values() if getattr(agent, "memory_store", None) == name
    ]
    if len(bound) != 1 or getattr(bound[0], "member_id", "") != "":
        return False
    try:
        _facade().validate_memory_store_name(name)
        database = _facade()._named_store_dir(name) / _facade().MEMORY_DB_FILE
        _require_private_member_database(database)
        _member_id, store = read_member_database_identity(database, full=True)
    except Exception:
        return False
    return store == name


def _legacy_member_store_candidates(config) -> dict[str, tuple[str, str, str]]:
    """Every member record with no ``owner_member_id``: ``name -> (alias, member_id, reason)``.

    Two shapes are candidates: a V2 record written before identities existed,
    and a member declaration stripped back to V1 by an older build's save
    (:func:`_is_stripped_member_declaration`). The second has its identity in
    the database already, so it resumes with that id exactly as an interrupted
    upgrade does.

    A candidate is UPGRADABLE when *reason* is ``""``; *alias* is then the one
    Crew Member bound to it and *member_id* is the identity an interrupted
    earlier upgrade already wrote into its database (``""`` when none). Every
    other outcome carries the reason it was refused. Read-only: config, the old
    manifest and the database are inspected, nothing is written, and no name is
    guessed -- a store this cannot attribute to exactly one member stays
    unrepaired with its reason rather than adopting a plausible owner.
    """
    candidates: dict[str, tuple[str, str, str]] = {}
    bindings: dict[str, list[str]] = {}
    for alias, agent in config.agents.items():
        store = getattr(agent, "memory_store", None)
        if isinstance(store, str):
            bindings.setdefault(store, []).append(alias)
    for name, record in config.memory_stores.items():
        owner_id = getattr(record, "owner_member_id", "")
        if owner_id:
            continue
        if getattr(record, "memory_version", 1) != 2 and not _is_stripped_member_declaration(
            config, name, record
        ):
            continue
        bound = bindings.get(name, [])
        try:
            _facade().validate_memory_store_name(name)
            # The loader keeps a hand-edited non-string (``[]``, ``null``,
            # ``false``) as written so the resolvers refuse it and doctor can
            # show it; it is a damaged identity, not a missing one, so the
            # upgrade must not read it as pre-identity and overwrite it.
            if not isinstance(owner_id, str):
                raise _facade().UnknownMemoryStore("its owner_member_id is not a string")
            if name == _facade().DEFAULT_MEMORY_STORE:
                raise _facade().UnknownMemoryStore("the default store cannot be a member store")
            if len(bound) != 1:
                raise _facade().UnknownMemoryStore(
                    "no Bot is bound to it"
                    if not bound
                    else f"{len(bound)} Bots are bound to it: {', '.join(sorted(bound))}"
                )
            alias = bound[0]
            agent = config.agents[alias]
            if not isinstance(agent.member_id, str):
                raise _facade().UnknownMemoryStore("its Bot's member_id is not a string")
            directory = _facade()._named_store_dir(name)
            # Every owner label the old build left behind must name the member
            # bound today. Accepting a manifest that merely agrees with the
            # record would adopt a store both labels say is someone else's --
            # the labels are writer-populated and a later rebinding can leave
            # them naming a member other than the one now bound.
            record_owner = getattr(record, "owner_member", "")
            if record_owner and record_owner != alias:
                raise _facade().UnknownMemoryStore(
                    f"its record names owner_member {record_owner!r}, not {alias!r}"
                )
            present, owner = _legacy_member_manifest_owner(directory)
            if present and owner != alias:
                raise _facade().UnknownMemoryStore(
                    f"{LEGACY_MEMBER_MANIFEST} names owner {owner!r}, not {alias!r}"
                )
            member_id = _legacy_member_database_identity(
                directory / _facade().MEMORY_DB_FILE, name, alias
            )
            # An identity the bound member already carries is this store's own
            # half-finished upgrade, not a conflict: the member's identity is
            # published before the store record's, so an interruption between
            # the two leaves exactly this shape. Refusing it would strand the
            # store for good, and the remedy -- blanking the member_id -- would
            # put the two identities into disagreement. Any OTHER holder is a
            # real conflict and still refuses.
            resuming = bool(member_id) and agent.member_id == member_id
            if agent.member_id and not resuming:
                raise _facade().UnknownMemoryStore(
                    f"its Bot {alias!r} already carries member_id {agent.member_id!r}"
                )
            if member_id:
                claimed = any(
                    other_alias != alias and getattr(other, "member_id", "") == member_id
                    for other_alias, other in config.agents.items()
                ) or any(
                    other_name != name and getattr(other, "owner_member_id", "") == member_id
                    for other_name, other in config.memory_stores.items()
                )
                if claimed:
                    raise _facade().UnknownMemoryStore(
                        f"{_facade().MEMORY_DB_FILE} records identity {member_id!r}, "
                        "which another member or store already holds"
                    )
        except _facade().UnknownMemoryStore as exc:
            candidates[name] = ("", "", str(exc))
        else:
            candidates[name] = (alias, member_id, "")
    return candidates


def legacy_member_store_states(config) -> dict[str, str]:
    """``store -> reason`` for every member record still lacking ``owner_member_id``.

    Covers the pre-identity V2 records and the stripped member declarations
    :func:`_legacy_member_store_candidates` admits.
    ``""`` means the upgrade will repair it on the next start; anything else is
    why it is left alone, in the words the boot log uses. Read-only, for
    ``kirocrew doctor``.
    """
    return {
        name: reason
        for name, (_alias, _id, reason) in _legacy_member_store_candidates(config).items()
    }


def _complete_legacy_member_database(path: Path, *, member_id: str, store: str) -> None:
    """Add the member tables and identity row to an older member database, in place.

    Every existing row survives: only tables the file lacks are created, and the
    ``member_database`` row is inserted when absent. One transaction, so a crash
    leaves either the old file or the finished one.
    """
    from kiro_crew import memory_record_metadata as record_meta
    from kiro_crew._sqlite_compat import rollback_if_open, sqlite3
    from kiro_crew.memory_schema import (
        CREW_SCHEMA_VERSION,
        LINEAGE_CREW,
        LINEAGE_META_KEY,
        MEMBER_DATABASE_FORMAT,
        MEMBER_SCHEMA_SQL,
    )
    from kiro_crew.vector_memory import _now_iso

    _require_private_member_database(path)
    db = sqlite3.connect(path, isolation_level=None)
    try:
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("BEGIN IMMEDIATE")
        try:
            present = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_schema WHERE type IN ('table', 'view')"
                )
            }
            for statement in MEMBER_SCHEMA_SQL.split(";"):
                statement = statement.strip()
                if not statement:
                    continue
                match = _CREATE_TABLE_RE.match(statement)
                if match is None:
                    raise _facade().UnknownMemoryStore(
                        "member schema holds a statement that is not a table"
                    )
                if match.group(1) not in present:
                    db.execute(statement)
            record_meta.ensure_schema(db)
            now = _now_iso()
            db.execute(
                "CREATE TABLE IF NOT EXISTS schema_version "
                "(version INTEGER PRIMARY KEY, applied_at TEXT)"
            )
            db.execute(
                "INSERT OR IGNORE INTO schema_version VALUES (?,?)", (CREW_SCHEMA_VERSION, now)
            )
            if db.execute("SELECT 1 FROM member_database WHERE singleton=1").fetchone() is None:
                db.execute(
                    "INSERT INTO member_database VALUES (1,?,?,?)",
                    (MEMBER_DATABASE_FORMAT, member_id, store),
                )
            updated = db.execute(
                "UPDATE memory_meta SET value=?, updated_at=? WHERE key=? AND value<>?",
                (LINEAGE_CREW, now, LINEAGE_META_KEY, LINEAGE_CREW),
            ).rowcount
            if (
                updated == 0
                and db.execute(
                    "SELECT 1 FROM memory_meta WHERE key=?", (LINEAGE_META_KEY,)
                ).fetchone()
                is None
            ):
                db.execute(
                    "INSERT INTO memory_meta (key,value,updated_at) VALUES (?,?,?)",
                    (LINEAGE_META_KEY, LINEAGE_CREW, now),
                )
            db.execute("COMMIT")
        except BaseException:
            rollback_if_open(db)
            raise
    finally:
        db.close()


def complete_legacy_member_directory(directory: Path, *, member_id: str, store: str) -> None:
    """Finish an older member directory in place: its database identity, then its documents.

    Idempotent, so a caller that is interrupted repeats it. Shared by the
    start-of-process store upgrade and by restoring a snapshot that layout wrote.
    """
    from kiro_crew import platform_compat
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.memory import PREFERENCES_FILE, PROJECTS_FILE
    from kiro_crew.vector_memory import read_member_database_identity

    database = directory / _facade().MEMORY_DB_FILE
    _complete_legacy_member_database(database, member_id=member_id, store=store)
    if read_member_database_identity(database, full=True) != (member_id, store):
        raise _facade().UnknownMemoryStore("the completed database does not read back its identity")
    manual = directory / "memory"
    platform_compat.make_owner_only_dir(manual)
    if not (manual / PREFERENCES_FILE).exists():
        atomic_write(manual / PREFERENCES_FILE, "# Member Preferences\n", fsync=True)
    if not (manual / PROJECTS_FILE).exists():
        atomic_write(manual / PROJECTS_FILE, "# Member Projects\n", fsync=True)


def _publish_legacy_member_identity(
    alias: str, store: str, member_id: str, *, restore_version: bool = False
) -> None:
    """Write the allocated identity onto the member and its store under the config lock.

    Re-checked against the document on disk, so a concurrent writer that already
    published the same identity is a no-op and one that changed the binding or
    published a different identity refuses rather than overwrites. With
    *restore_version* the store's declaration was stripped back to V1 (see
    :func:`_is_stripped_member_declaration`) and ``memory_version: 2`` is
    written back with the identity; a declaration that already reads V2 on disk
    is accepted too, since that is this same write completed concurrently.
    """
    from kiro_crew.config.loader import _invalidate_config_cache, update_config_locked

    def mutate(data: dict) -> dict | None:
        agents = data.get("agents")
        stores = data.get("memory_stores")
        if not isinstance(agents, dict) or not isinstance(stores, dict):
            raise _facade().UnknownMemoryStore("agent or memory store configuration is unreadable")
        current = agents.get(alias)
        entry = stores.get(store)
        if not isinstance(current, dict) or not isinstance(entry, dict):
            raise _facade().UnknownMemoryStore("the member or its store was removed concurrently")
        if current.get("memory_store", _facade().DEFAULT_MEMORY_STORE) != store:
            raise _facade().UnknownMemoryStore("the member's memory binding changed concurrently")
        version = entry.get("memory_version", 1)
        if version != 2 and not (restore_version and version == 1):
            raise _facade().UnknownMemoryStore("the store declaration changed concurrently")
        published_member = current.get("member_id")
        published_store = entry.get("owner_member_id")
        if (
            published_member == member_id
            and published_store == member_id
            and entry.get("memory_version") == 2
        ):
            return None
        # Refuse a value that DISAGREES, not one that is merely present: the
        # member's identity is written before the store's, so a half-published
        # pair carrying this very id is an interrupted write of it, and
        # completing it is the whole point. A damaged non-string disagrees and
        # still refuses.
        if (published_member and published_member != member_id) or (
            published_store and published_store != member_id
        ):
            raise _facade().UnknownMemoryStore(
                "a different member identity was published concurrently"
            )
        for other, other_agent in agents.items():
            if other != alias and isinstance(other_agent, dict):
                if other_agent.get("memory_store") == store:
                    raise _facade().UnknownMemoryStore(
                        f"memory store {store!r} was bound to another member"
                    )
                if other_agent.get("member_id") == member_id:
                    raise _facade().UnknownMemoryStore(
                        f"member identity {member_id!r} was taken concurrently"
                    )
        for other, other_store in stores.items():
            if (
                other != store
                and isinstance(other_store, dict)
                and other_store.get("owner_member_id") == member_id
            ):
                raise _facade().UnknownMemoryStore(
                    f"member identity {member_id!r} was taken concurrently"
                )
        current["member_id"] = member_id
        entry["owner_member_id"] = member_id
        entry["memory_version"] = 2
        if not entry.get("owner_member"):
            entry["owner_member"] = alias
        return data

    update_config_locked(mutate=mutate)
    _invalidate_config_cache()


def migrate_legacy_member_stores(config) -> list[str]:
    """Give every attributable pre-identity V2 store its member identity; return their names.

    A member store created by an earlier build carries ``memory_version: 2`` with
    no ``owner_member_id``, a Crew Member with no ``member_id``, and a database
    with the crew tables but no ``member_database`` row -- a shape today's
    resolvers refuse outright, leaving no repair path. This is that path, run at
    every start: for each candidate that exactly one member is bound to (see
    :func:`_legacy_member_store_candidates` for the full criteria) it allocates
    the id the way member creation does, completes the database in place with the
    learned rows intact, adds the manual documents, publishes the identity to
    ``config.json`` under the config lock and mirrors it onto *config*.

    A member declaration an older build's save stripped back to V1 (see
    :func:`_is_stripped_member_declaration`) goes through the same path: its
    database already records the identity, so only the config half --
    ``memory_version: 2``, ``owner_member_id``, ``owner_member`` and the
    member's ``member_id`` -- is written back, and the database is not touched.

    One store's failure never touches another: each is its own try, refused ones
    are logged once with the reason and :data:`LEGACY_MEMBER_STORE_REMEDY`, and
    the second run over a repaired install finds nothing to do.
    """
    repaired: list[str] = []
    with _facade().memory_store_namespace_lock():
        for name, (alias, existing_id, reason) in _legacy_member_store_candidates(config).items():
            if reason:
                logger.warning(
                    "memory store %r has no member identity and was left unrepaired: %s. "
                    "To repair it, %s.",
                    name,
                    reason,
                    LEGACY_MEMBER_STORE_REMEDY,
                )
                continue
            try:
                restore_version = config.memory_stores[name].memory_version != 2
                member_id = existing_id or _facade()._allocate_member_id(
                    config, alias, refuse_damaged=False
                )
                if not restore_version:
                    # A stripped declaration's database is already a complete
                    # member database (that is what made it a candidate), so
                    # only the config half is missing; its bytes stay untouched.
                    complete_legacy_member_directory(
                        _facade()._named_store_dir(name), member_id=member_id, store=name
                    )
                _publish_legacy_member_identity(
                    alias, name, member_id, restore_version=restore_version
                )
            except Exception:
                logger.warning(
                    "memory store %r could not be given its member identity; it stays "
                    "unavailable until the next start. To repair it by hand, %s.",
                    name,
                    LEGACY_MEMBER_STORE_REMEDY,
                    exc_info=True,
                )
                continue
            config.agents[alias].member_id = member_id
            config.memory_stores[name].owner_member_id = member_id
            config.memory_stores[name].memory_version = 2
            if not config.memory_stores[name].owner_member:
                config.memory_stores[name].owner_member = alias
            repaired.append(name)
            logger.info(
                "memory store %r now carries member identity %r for %r", name, member_id, alias
            )
    return repaired


def repair_legacy_member_stores() -> list[str]:
    """The start-of-process entry to :func:`migrate_legacy_member_stores`; never raises.

    Cheap when there is nothing to do: an install with no pre-identity V2 record
    and no stripped member declaration takes no lock; only a V1 named store bound
    to exactly one identity-less member has its database opened, read-only, to
    tell a stripped member store from an ordinary V1 one. A config whose memory
    section degraded is left alone -- writing identities into a document the
    loader could not fully read would be a guess.
    """
    try:
        from kiro_crew.config.load_memo import own_copy
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

        config = own_copy(KiroCrewConfig.load())
        if not any(
            (
                getattr(record, "memory_version", 1) == 2
                and not getattr(record, "owner_member_id", "")
            )
            or _is_stripped_member_declaration(config, name, record)
            for name, record in config.memory_stores.items()
        ):
            return []
        if set(getattr(config, "degraded_sections", ())) & {"memory", DEGRADED_WHOLE_CONFIG}:
            logger.warning(
                "memory stores without a member identity were left unrepaired: the memory "
                "configuration is unreadable"
            )
            return []
        return migrate_legacy_member_stores(config)
    except Exception:
        logger.warning("member memory upgrade did not run", exc_info=True)
        return []
