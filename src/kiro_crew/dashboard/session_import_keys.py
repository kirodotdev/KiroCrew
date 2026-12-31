"""The caller's import key on ``POST /api/chat/slots/import``: one session per key.

A caller that may retry an import it never heard back from (a timeout, a reset
connection, its own write of the answer failing) sends an ``import_key`` in the
bundle. The first import with a key records which session it created; an import
that comes back with that key creates nothing and answers that session, whatever
bundle it carries. Without a key nothing here runs.

The key rides in the bundle and not in an ``Idempotency-Key`` header on purpose:
that header is ``crew_api_idempotency``'s contract (a different body is ``422``,
the first answer is replayed), and this key means something else (the answer is
the session, and a deleted session imports again).

A record is kept :data:`TTL_SECS` from its write. A retry comes within minutes or
hours of the import it repeats; an older key imports as new.

The record is written BEFORE the session's transcript is saved, so no crash can
leave a session without its record. The other order is harmless: a record whose
session never landed, or was deleted since, is found to name nothing, and the
import runs again. "Names nothing" is read off the transcript itself, by its
``created_at``, so a later session that reuses the key's slot name is never
mistaken for the one this key made.

Records live one file per key under ``member-records/session-import-keys/``, which
no sandbox reads or writes, so an agent cannot plant a record that points a
caller's retry at some other session. The file name is the SHA-256 of the
caller's app scope and the key; the key itself is never written.

shortcut: one gateway process per data home, as ``crew_api_idempotency`` assumes;
gateways that share a data home need a lock across processes.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry

logger = logging.getLogger("kiro_crew.dashboard.session_transfer")

#: The record kind under ``member-records/``; one of ``member_records.RECORD_KINDS``.
KIND: Final = "session-import-keys"
#: The bundle field that carries the key.
BODY_FIELD: Final = "import_key"
#: How long a record is kept from its write.
TTL_SECS: Final = 30 * 24 * 60 * 60
#: The longest gap between two sweeps of expired records while records are written.
SWEEP_EVERY_SECS: Final = 60 * 60
MAX_KEY_CHARS: Final = 128
_KEY_RE: Final = re.compile(r"[A-Za-z0-9:_-]{1,%d}" % MAX_KEY_CHARS)
#: A record is a few short strings; anything far larger is not one of ours.
_MAX_RECORD_BYTES: Final = 64 * 1024
_FIELDS: Final = frozenset(
    {"session_key", "history_key", "created_at", "resume_mode", "title", "messages", "recorded_at"}
)

#: The metadata keys of the line ``_write_import_prefix`` writes; the full save
#: writes more (the title at least).
_PREFIX_ONLY_KEYS: Final = frozenset({"_type", "created_at"})

#: What :func:`find_existing` can say about a recorded session.
PRESENT: Final = "present"
GONE: Final = "gone"
UNVERIFIABLE: Final = "unverifiable"


class RecordUnreadable(OSError):
    """A record file exists but is not one :meth:`ImportKeyStore.save` wrote.

    An ``OSError`` so the route answers it as it answers an unreadable disk: 503,
    never a second import over a record that may name a live session.
    """


class ImportKeyInvalid(ValueError):
    """The key sent is not one this route accepts; ``code`` is the wire code."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def parse_import_key(body: Any) -> str:
    """The key *body* carries, ``""`` when it has none. Raises :class:`ImportKeyInvalid`.

    A field that is present must be a valid key, ``null`` included: a caller that
    meant to send a key and sent a null must not get an unkeyed import.
    """
    if not isinstance(body, dict) or BODY_FIELD not in body:
        return ""
    value = body[BODY_FIELD]
    if not isinstance(value, str) or not _KEY_RE.fullmatch(value):
        raise ImportKeyInvalid(
            f"{BODY_FIELD} must be 1-{MAX_KEY_CHARS} characters of A-Z a-z 0-9 : _ -",
            "transfer_bad_import_key",
        )
    return value


def _digest(scope: str, key: str) -> str:
    return hashlib.sha256(f"{scope}\0{key}".encode()).hexdigest()


@dataclass
class ImportKeyStore:
    """The recorded keys, and a lock per key while an import holds it.

    *directory* is given by a test; the gateway's own is the member record
    directory, found on first use. :meth:`load`, :meth:`save` and :meth:`forget`
    block; the route calls them off the event loop, except the cancellation arm's
    :meth:`forget`, which is one unlink.
    """

    directory: Path | None = None
    clock: Callable[[], float] = time.time
    #: One lock per digest, with the number of imports holding or waiting on it,
    #: so an idle key keeps no entry.
    _locks: dict[str, tuple[asyncio.Lock, int]] = field(default_factory=dict)
    #: A record write still running in its worker thread, per digest. The key's
    #: lock is released only once it finishes, so a cancelled import's late rename
    #: cannot land over the record of the retry that came after it.
    _pending: dict[str, asyncio.Future] = field(default_factory=dict)
    _swept_at: float | None = None
    #: The running sweep, kept so it is not collected mid-run.
    _sweep_task: asyncio.Future | None = None

    def _dir(self) -> Path:
        if self.directory is None:
            from kiro_crew import member_records

            self.directory = member_records.records_dir(KIND)
        return self.directory

    def _path(self, digest: str) -> Path:
        return self._dir() / f"{digest}.json"

    @contextlib.asynccontextmanager
    async def hold(self, scope: str, key: str) -> AsyncIterator[str]:
        """Serialise every import of one key; yields the key's digest.

        Held from the lookup to the response, so a second import of the key waits
        for the first to land or fail and then reads what it recorded: two
        concurrent imports of one key make one session.
        """
        digest = _digest(scope, key)
        async with self._hold_digest(digest):
            yield digest
        self._maybe_sweep()

    @contextlib.asynccontextmanager
    async def _hold_digest(self, digest: str) -> AsyncIterator[None]:
        """The per-digest lock every write and removal of that record runs under."""
        lock, users = self._locks.get(digest, (asyncio.Lock(), 0))
        self._locks[digest] = (lock, users + 1)
        try:
            await lock.acquire()
        except BaseException:
            self._drop(digest)
            raise
        try:
            yield
        finally:
            pending = self._pending.pop(digest, None)
            if pending is not None and not pending.done():
                pending.add_done_callback(lambda _f: self._release(digest, lock))
            else:
                self._release(digest, lock)

    def track_write(self, digest: str, write: asyncio.Future) -> None:
        """Keep *digest*'s lock held past its holder until *write* finishes."""
        self._pending[digest] = write

    def _release(self, digest: str, lock: asyncio.Lock) -> None:
        lock.release()
        self._drop(digest)

    def _drop(self, digest: str) -> None:
        lock, users = self._locks[digest]
        if users <= 1:
            del self._locks[digest]
        else:
            self._locks[digest] = (lock, users - 1)

    def load(self, digest: str) -> dict[str, Any] | None:
        """The record for *digest*, or ``None`` when there is none. **Blocking.**

        A record past :data:`TTL_SECS` reads as none and is left for the sweep. Raises :class:`RecordUnreadable` for a file that is not the shape
        :meth:`save` writes: reading it as absent would import a second session
        while the first may be intact.
        """
        path = self._path(digest)
        try:
            raw = read_bytes_with_retry(path, max_bytes=_MAX_RECORD_BYTES)
        except FileNotFoundError:
            return None
        try:
            record = json.loads(raw.decode("utf-8"))
            if not isinstance(record, dict) or set(record) != _FIELDS:
                raise ValueError("not an import key record")
            if (
                not all(
                    isinstance(record[name], str)
                    for name in ("session_key", "history_key", "created_at", "resume_mode", "title")
                )
                or not record["session_key"]
            ):
                raise ValueError("not an import key record")
            recorded_at = _recorded_at(record)
        except (ValueError, TypeError, RecursionError):
            logger.warning("session_transfer: import key record %s is unreadable", path.name)
            raise RecordUnreadable(f"import key record {path.name} is unreadable") from None
        if self._expired(recorded_at):
            # Read-only: a lookup may be cancelled while this worker runs and the
            # key's lock released, so an unlink here could remove the record a
            # retry has just written. The locked sweep or the next save replaces it.
            return None
        return record

    def _expired(self, recorded_at: float) -> bool:
        return recorded_at + TTL_SECS <= self.clock()

    def _maybe_sweep(self) -> None:
        """Start a sweep when the last one is :data:`SWEEP_EVERY_SECS` old."""
        if self._sweep_task is not None and not self._sweep_task.done():
            return
        if self._swept_at is not None and self._swept_at + SWEEP_EVERY_SECS > self.clock():
            return
        self._swept_at = self.clock()
        self._sweep_task = asyncio.ensure_future(self._sweep_quietly())

    async def _sweep_quietly(self) -> None:
        # Never fails an import: a sweep that cannot run leaves old records,
        # which only cost disk.
        try:
            await self.sweep()
        except Exception:
            logger.debug("session_transfer: import key sweep failed", exc_info=True)

    async def sweep(self) -> None:
        """Remove every record past :data:`TTL_SECS`. Best-effort.

        Each removal re-reads its record under that key's lock, the lock every
        write of it holds, so a record an import has just replaced is never
        removed for the expired one it replaced.
        """
        for digest in await asyncio.to_thread(self._expired_digests):
            async with self._hold_digest(digest):
                await asyncio.to_thread(self._remove_if_expired, digest)

    def _stamp(self, path: Path) -> float | None:
        """A record's write time, ``None`` when it is gone. **Blocking.**

        An unreadable file is aged by its modification time: its own stamp cannot
        be read, and left in place it would answer 503 for its key forever.
        """
        try:
            return _recorded_at(
                json.loads(read_bytes_with_retry(path, max_bytes=_MAX_RECORD_BYTES))
            )
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, RecursionError):
            try:
                return path.stat().st_mtime
            except OSError:
                return None

    def _expired_digests(self) -> list[str]:
        """The digests whose record looks expired now. **Blocking.**"""
        try:
            paths = list(self._dir().glob("*.json"))
        except OSError:
            return []
        out = []
        for path in paths:
            stamp = self._stamp(path)
            if stamp is not None and self._expired(stamp):
                out.append(path.stem)
        return out

    def _remove_if_expired(self, digest: str) -> None:
        """Remove *digest*'s record if it is still expired. **Blocking.**"""
        path = self._path(digest)
        stamp = self._stamp(path)
        if stamp is not None and self._expired(stamp):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def save(self, digest: str, record: dict[str, Any]) -> None:
        """Write *record* for *digest*, synced. **Blocking.** Raises on failure."""
        payload = dict(record, recorded_at=self.clock())
        atomic_write(
            self._path(digest),
            json.dumps(payload, sort_keys=True),
            fsync=True,
            restrict_to_owner=True,
        )
        # The rename must be durable before the transcript save starts, or a power
        # loss can keep the later transcript and lose this record's name.
        # The parent too: the first write creates this kind's directory, and its
        # name in ``member-records/`` must be as durable as the record in it.
        fsync_dir(self._dir())
        fsync_dir(self._dir().parent)

    def forget(self, digest: str, session_key: str) -> None:
        """Remove *digest*'s record while it still names *session_key*. **Blocking.**

        Best-effort: a record left behind names a session that is gone, which the
        next lookup reads as gone.
        """
        try:
            record = self.load(digest)
        except OSError:
            return
        if record is None or record["session_key"] != session_key:
            return
        with contextlib.suppress(OSError):
            self._path(digest).unlink(missing_ok=True)


def _recorded_at(record: Any) -> float:
    """The write time a record carries. Raises ``ValueError`` for anything else."""
    if not isinstance(record, dict):
        raise ValueError("not an import key record")
    stamp = record.get("recorded_at")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        raise ValueError("not an import key record")
    return float(stamp)


#: The attribute a dashboard state carries its store on.
_STATE_ATTR: Final = "_session_import_key_store"


def store_for(state: Any) -> ImportKeyStore:
    """The store of one dashboard *state*, kept on it: its locks live on that
    state's loop, and it goes when the state does."""
    store = getattr(state, _STATE_ATTR, None)
    if store is None:
        store = ImportKeyStore()
        setattr(state, _STATE_ATTR, store)
    return store


def find_existing(state: Any, record: dict[str, Any]) -> str:
    """Whether the session *record* names is still there. **Blocking.**

    One of :data:`PRESENT`, :data:`GONE` or :data:`UNVERIFIABLE`. Read off the
    transcript, because a closed session has left the live slots and is still the
    caller's session, while a deleted one has no file. The ``created_at`` match is
    what tells the recorded session from a later one at the same slot name.
    Unverifiable fails closed: answering gone would make the duplicate the key
    exists to prevent.
    """
    log = getattr(state, "conversation_log", None)
    path_fn = getattr(log, "_path", None)
    meta_fn = getattr(log, "get_metadata_status", None)
    if path_fn is None or meta_fn is None:
        # No transcript store to read: the live slot is the only witness.
        slot = state._slots.get(record["session_key"])
        if slot is not None and getattr(slot, "created_at", "") == record["created_at"]:
            return PRESENT
        return GONE
    path = path_fn(record["history_key"])
    try:
        path.stat()
    except FileNotFoundError:
        return GONE
    except OSError:
        return UNVERIFIABLE
    meta, readable = meta_fn(record["history_key"])
    if not readable:
        return UNVERIFIABLE
    created_at = str(meta.get("created_at", "") or "")
    if not created_at:
        # A file that vanished between the stat and the read reads as empty.
        try:
            path.stat()
        except FileNotFoundError:
            return GONE
        except OSError:
            pass
        return UNVERIFIABLE
    if created_at != record["created_at"]:
        return GONE
    if not set(meta) - _PREFIX_ONLY_KEYS:
        # Only the import's frozen-prefix line: the gateway stopped before the save
        # that writes the window and the full metadata, so the session is partial
        # and the key imports it again.
        return GONE
    return PRESENT
