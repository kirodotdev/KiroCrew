"""Encrypted vault for agent-inaccessible secret storage.

Storage layout:
    <config_dir>/.vault/secrets.enc   — JSON envelope with per-entry AES-256-GCM ciphertext
    <config_dir>/.vault/.vault_key     — 256-bit key file (mode 0600, O_CREAT|O_EXCL)

Agent isolation:
    The whole ``.vault`` directory is a keystone leaf in _CREW_SECRET_LEAVES
    (security.py), so the verb-independent sensitive-path backstop blocks every
    Kiro Crew-mediated read of these files — tool reads (is_sensitive_path) and
    shell commands (is_sensitive_bash_command), including a scripted
    ``python -c "open('~/.kiro/crew/.vault/...')"``. This is the same
    application-level trust model as ``.local_secret`` and SSH keys; direct
    OS-level UID isolation is out of scope.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry
from kiro_crew.platform_compat import file_lock, restrict_to_owner
from kiro_crew.secrets import items as _items
from kiro_crew.secrets.items import ITEM_TYPE_SECRET


def _note_reads(names: Iterable[str]) -> None:
    """Audit a read of each stored secret in *names* (:mod:`kiro_crew.secrets.read_audit`).

    Imported here rather than at module level: the MCP tool listing loads this
    module, and its package import count has a ceiling.
    """
    from kiro_crew.secrets.read_audit import note_reads as _note

    _note(names)


class SecretValue:
    """Opaque wrapper that prevents accidental secret leakage in logs/repr."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Return the plaintext secret."""
        return self._value

    def __repr__(self) -> str:
        return "SecretValue(****)"

    def __str__(self) -> str:
        return "****"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SecretValue):
            return NotImplemented
        return self._value == other._value

    def __hash__(self) -> int:
        raise TypeError("SecretValue is not hashable")


def entry_revision(entry: dict[str, Any]) -> str:
    """A short digest naming one stored entry.

    The entry is ciphertext under a fresh nonce, so two writes of the same value
    get different revisions, and the digest says nothing about the value.
    """
    blob = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def entry_item_type(entry: Any) -> str:
    """The item type a stored entry carries; ``secret`` when it carries none.

    The type sits in the entry in the clear so a listing can group items
    without decrypting, and it is bound into the ciphertext's AAD so a
    hand-edit of that field makes the entry fail to decrypt rather than be
    read as another type.
    """
    if isinstance(entry, dict):
        item_type = entry.get("type")
        if isinstance(item_type, str) and item_type:
            return item_type
    return ITEM_TYPE_SECRET


def parse_rotate_by(value: object) -> Optional[str]:
    """*value* when it is a calendar date written ``YYYY-MM-DD``, else None.

    The date an owner means to rotate an entry by. It is advisory metadata the
    Secrets panel flags once it has passed; nothing reads it to refuse a use.
    """
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return None
    if not all(c in "0123456789" for c in value[:4] + value[5:7] + value[8:]):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def entry_rotate_by(entry: Any) -> Optional[str]:
    """The rotate-by date a stored entry carries, or None when it has none.

    The date sits in the clear beside the ciphertext, as ``updated_at`` does, so
    a listing reads it without decrypting. It is not bound into the AAD: a
    hand-edit can change when the panel flags the entry, never what it holds.
    """
    return parse_rotate_by(entry.get("rotate_by")) if isinstance(entry, dict) else None


#: How many names :meth:`SecretVault.add_item_under_free_name` tries before it gives up.
_FREE_NAME_TRIES = 100


class SecretVault:
    """Encrypted per-entry vault backed by a local key file.

    Thread-safe for concurrent async callers via an asyncio.Lock around
    mutating operations. Agent isolation is enforced by the ``.vault``
    keystone leaf in security.py, not by any in-process guard.
    """

    _ENVELOPE_VERSION = 1
    _BACKEND = "file"
    _SCOPE = "kiro_crew"

    def __init__(self, config_dir: str | Path) -> None:
        self._config_dir = Path(config_dir) / ".vault"
        self._store_path = self._config_dir / "secrets.enc"
        self._key_path = self._config_dir / ".vault_key"
        self._lock = asyncio.Lock()

    def _store_exists(self) -> bool:
        """Whether ``secrets.enc`` exists. Raises when that cannot be determined.

        ``Path.exists`` answers False for a file it may not look at (always on
        CPython 3.14, which delegates to ``os.path.exists``), so an unreadable
        store -- macOS "Operation not permitted" -- read as empty and a delete
        over it was a silent no-op that let a sign-out report success while the
        credential stayed on disk. Only a missing file is absent.
        """
        try:
            os.stat(self._store_path)
        except FileNotFoundError:
            return False
        return True

    # ── Public API ──

    def get(self, name: str) -> Optional[SecretValue]:
        """Retrieve a secret by name, or None if not stored.

        On a typed item this is the type's DEFAULT field (a login's password, a
        note's text), so a consumer that reads ``secret://NAME`` keeps working
        when the entry under that name becomes a login. The full item is
        :meth:`get_items_many`.
        """
        entries = self._load_entries()
        if name not in entries:
            return None
        key = self._get_or_create_key()
        value = self._default_field(name, entries[name], key)
        _note_reads((name,))
        return value

    def get_with_revision(self, name: str) -> Optional[tuple[SecretValue, str]]:
        """The secret and its :func:`entry_revision`, read from one snapshot, or None.

        Pairs with :meth:`delete_if_revision`: a reader that later deletes what it
        read deletes only that entry, never one another writer stored since.
        Same default-field rule as :meth:`get`.
        """
        entries = self._load_entries()
        if name not in entries:
            return None
        entry = entries[name]
        value = self._default_field(name, entry, self._get_or_create_key())
        _note_reads((name,))
        return value, entry_revision(entry)

    def revision_of(self, name: str) -> Optional[str]:
        """The :func:`entry_revision` of *name*, or None; nothing is decrypted."""
        entry = self._load_entries().get(name)
        return entry_revision(entry) if entry is not None else None

    def _default_field(self, name: str, entry: Any, key: bytes) -> SecretValue:
        item_type = entry_item_type(entry)
        plaintext = self._decrypt_entry(name, entry, key).decode("utf-8")
        return SecretValue(_items.resolve_field(item_type, plaintext, None))

    # ── Typed items ──

    def get_items_many(self, names: list[str]) -> dict[str, Optional[tuple[str, SecretValue]]]:
        """``(item_type, plaintext)`` per requested name from ONE store snapshot.

        The typed sibling of :meth:`get_many`, with the same cost model (one
        store load, one key read, lock-free) and the same per-name found/missing
        semantics. The plaintext is the whole encrypted content: the value of a
        ``secret``, the JSON object of a ``login`` or ``note`` (decode it with
        :func:`kiro_crew.secrets.items.decode_item`).
        """
        entries = self._load_entries()
        result: dict[str, Optional[tuple[str, SecretValue]]] = {}
        key: Optional[bytes] = None
        for name in names:
            if name not in entries:
                result[name] = None
                continue
            entry = entries[name]
            if key is None:
                key = self._get_or_create_key()
            plaintext = self._decrypt_entry(name, entry, key)
            result[name] = (entry_item_type(entry), SecretValue(plaintext.decode("utf-8")))
        _note_reads(name for name, found in result.items() if found is not None)
        return result

    def get_items_readable(
        self, names: list[str]
    ) -> tuple[dict[str, tuple[str, SecretValue]], set[str]]:
        """Like :meth:`get_items_many`, but an entry that fails to decrypt is
        returned in the second value instead of raising.

        Only a per-entry failure lands there (a tag that does not verify, a
        malformed entry). The key is read once, first, so a missing or
        unreadable key file raises as it does everywhere else: that is one fix
        (restore the key) for every entry, never a reason to call each one
        unreadable. So does a key that opens no stored entry at all. A name
        not stored is in neither value.
        """
        from cryptography.exceptions import InvalidTag  # see _encrypt_entry

        entries = self._load_entries()
        found: dict[str, tuple[str, SecretValue]] = {}
        unreadable: set[str] = set()
        wanted = [name for name in names if name in entries]
        if not wanted:
            return found, unreadable
        key = self._get_or_create_key()
        # A key of the wrong length (a truncated restore) fails AESGCM for every
        # entry with a ValueError the loop below would read as per-entry damage.
        if len(key) != 32:
            raise ValueError(
                "Vault key file has the wrong length. Restore the original .vault_key file."
            )

        def opens(name: str) -> bool:
            try:
                self._decrypt_entry(name, entries[name], key)
            except (InvalidTag, ValueError):
                return False
            return True

        for name in wanted:
            entry = entries[name]
            try:
                plaintext = self._decrypt_entry(name, entry, key).decode("utf-8")
            except (InvalidTag, ValueError):
                unreadable.add(name)
                continue
            found[name] = (entry_item_type(entry), SecretValue(plaintext))
        # When no wanted entry opened, a different key of the right length
        # fails them all the same way; only an entry that still opens under
        # this key shows the failures are per-entry damage.
        if not found and not any(opens(name) for name in entries if name not in unreadable):
            raise ValueError(
                "Vault key does not open any stored entry. Restore the original .vault_key file."
            )
        _note_reads(found)
        return found, unreadable

    def list_items(self) -> list[dict[str, str]]:
        """Every stored entry's ``name``, ``type``, ``revision`` and, when recorded, ``updated_at``.

        Read without decrypting: all four sit in the clear in the store. Content
        a listing may show (a login's username and URLs) is
        :func:`kiro_crew.secrets.items.public_view` over :meth:`get_items_many`.
        """
        out: list[dict[str, str]] = []
        for name, entry in self._load_entries().items():
            row = {"name": name, "type": entry_item_type(entry), "revision": entry_revision(entry)}
            updated_at = entry.get("updated_at") if isinstance(entry, dict) else None
            if isinstance(updated_at, str) and updated_at:
                row["updated_at"] = updated_at
            out.append(row)
        return out

    def rotate_by_dates(self) -> dict[str, str]:
        """``name -> rotate-by date`` for every entry that carries one. Read without decrypting."""
        dates: dict[str, str] = {}
        for name, entry in self._load_entries().items():
            rotate_by = entry_rotate_by(entry)
            if rotate_by is not None:
                dates[name] = rotate_by
        return dates

    async def set_item_with_revision(
        self,
        name: str,
        item_type: str,
        fields: Mapping[str, Any],
        *,
        rotate_by: Optional[str] = None,
    ) -> str:
        """Store a typed item under *name*; return the :func:`entry_revision` written.

        When *name* already holds an item of the same type, each
        :data:`~kiro_crew.secrets.items.KEPT_WHEN_ABSENT` field *fields* leaves
        out keeps its stored value; that read and the write happen under the
        store's lock, so no other write lands between them. The result is then
        validated and canonicalized by :func:`kiro_crew.secrets.items.validate_item`
        (an invalid item raises :class:`~kiro_crew.secrets.items.ItemError` and
        nothing is written). A ``secret`` item is stored exactly as
        :meth:`set_with_revision` stores a value, so the two write paths produce
        the same entry.

        *rotate_by*, a date :func:`parse_rotate_by` accepts, is stored beside the
        ciphertext. Without one the entry carries none, so a new value saved
        without a date clears the previous entry's date.
        """
        async with self._lock:
            return await asyncio.to_thread(
                self._set_item_sync, name, item_type, dict(fields), parse_rotate_by(rotate_by)
            )

    def _set_item_sync(
        self, name: str, item_type: str, fields: dict[str, Any], rotate_by: Optional[str] = None
    ) -> str:
        from cryptography.exceptions import InvalidTag  # see _encrypt_entry

        written: dict[str, str] = {}

        def _mutate(entries: dict) -> dict:
            merged = fields
            previous = entries.get(name)
            if previous is not None and entry_item_type(previous) == item_type:
                try:
                    stored = self._decrypt_entry(name, previous, self._get_or_create_key())
                    prior = _items.decode_item(item_type, stored.decode("utf-8"))
                except (InvalidTag, ValueError):
                    # An unreadable stored item has nothing to keep: the write
                    # replaces it with what the request carries.
                    prior = {}
                merged = _items.keep_absent_fields(item_type, fields, prior)
            plaintext = _items.encode_item(item_type, merged)
            entry = self._encrypt_entry(name, plaintext.encode("utf-8"), item_type)
            if rotate_by is not None:
                entry["rotate_by"] = rotate_by
            written.update(entry)
            return {**entries, name: entry}

        self._write_store(_mutate)
        return entry_revision(written)

    async def add_item_under_free_name(
        self,
        base: str,
        item_type: str,
        fields: Mapping[str, Any],
        reserved: Callable[[str], bool] = lambda _name: False,
    ) -> str:
        """Store a NEW typed item under *base*, else ``base (2)``, ``base (3)``, ...

        Never overwrites: the first name no entry holds and *reserved* does not
        refuse is picked inside the store's cross-process lock, so a writer that
        took *base* a moment earlier keeps it. The item is validated before the
        lock is taken (an invalid one raises
        :class:`~kiro_crew.secrets.items.ItemError` and nothing is written).
        Raises ``ValueError`` and writes nothing when no free name is found in
        :data:`_FREE_NAME_TRIES` tries. Returns the name used.
        """
        plaintext = _items.encode_item(item_type, fields).encode("utf-8")
        async with self._lock:
            return await asyncio.to_thread(
                self._add_item_sync, base, item_type, plaintext, reserved
            )

    def _add_item_sync(
        self, base: str, item_type: str, plaintext: bytes, reserved: Callable[[str], bool]
    ) -> str:
        used: list[str] = []

        def _mutate(entries: dict) -> dict:
            for n in range(1, _FREE_NAME_TRIES + 1):
                name = base if n == 1 else f"{base} ({n})"
                if name not in entries and not reserved(name):
                    break
            else:
                raise ValueError("no free vault name")
            used.append(name)
            return {**entries, name: self._encrypt_entry(name, plaintext, item_type)}

        self._write_store(_mutate)
        return used[0]

    def get_many(self, names: list[str]) -> dict[str, Optional[SecretValue]]:
        """Batch-retrieve secrets, loading the store and key exactly once.

        Returns a mapping from each requested name to its :class:`SecretValue`,
        or ``None`` for names not present in the store — the same
        per-name found/missing semantics as :meth:`get`, but without re-reading
        ``secrets.enc`` (``_load_entries``) and the key file
        (``_get_or_create_key``) once per name. On the spawn path K secret
        references would otherwise cost K full store loads plus K key reads.

        Like :meth:`get`, this is lock-free by design: ``_load_entries`` reads
        the store atomically (writers commit via ``os.replace``, so a torn read
        is impossible, and the Windows window in which a read cannot open the
        file during that replace is retried), and a whole key file is immutable once created.
        All names resolve against the SAME on-disk snapshot, which is the intended
        behaviour for a single spawn.

        The vault key is only loaded when at least one requested name is
        present, so a call for names none of which exist on a fresh vault does
        not create a key file (matching :meth:`get`, which returns before
        ``_get_or_create_key`` for a missing name).
        """
        entries = self._load_entries()
        result: dict[str, Optional[SecretValue]] = {}
        key: Optional[bytes] = None
        for name in names:
            # Membership, then index: a corrupt store can hold a JSON ``null``
            # entry, and ``entries.get(name)`` would misclassify it as MISSING
            # (wrong remediation: "store the secret") instead of MALFORMED
            # (the store is corrupt) — ``_decrypt_entry`` raises the
            # descriptive fail-closed ValueError for it.
            if name not in entries:
                result[name] = None
                continue
            entry = entries[name]
            if key is None:
                key = self._get_or_create_key()
            result[name] = self._default_field(name, entry, key)
        _note_reads(name for name, found in result.items() if found is not None)
        return result

    async def set(self, name: str, value: str) -> None:
        """Store or overwrite a secret."""
        async with self._lock:
            await asyncio.to_thread(self._set_sync, name, value)

    def set_sync(self, name: str, value: str) -> None:
        """Store or overwrite a secret, synchronously.

        For callers already off the event loop (worker threads, sync storage
        layers). Safe without the asyncio lock: every mutation serializes on the
        cross-process flock inside ``_write_store``, which also covers threads
        in this process (each acquisition uses its own fd).
        """
        self._set_sync(name, value)

    def set_many_sync(self, values: dict[str, str]) -> None:
        """Store every ``name -> value`` in *values* in ONE store write, synchronously.

        Either all land or none does: entries that must agree with each other
        (an OAuth client and the token pair it issued) are never left half-replaced.
        Same locking rationale as ``set_sync``.
        """
        self._write_store(
            lambda entries: {
                **entries,
                **{n: self._encrypt_entry(n, v.encode("utf-8")) for n, v in values.items()},
            }
        )

    def set_many_if_absent_sync(
        self, values: dict[str, str], *, unless_present: Iterable[str] = ()
    ) -> bool:
        """Store every ``name -> value`` in *values* in ONE store write, only if none is held.

        Nothing is written when any name in *values* or *unless_present* is already
        stored: the check runs inside the cross-process store lock, as in
        :meth:`set_if_absent`, so an entry another writer stored first always wins
        and is never overwritten. True when this call wrote the entries. Same locking
        rationale as ``set_sync``.
        """
        guarded = {*values, *unless_present}
        written = False

        def _mutate(entries: dict) -> dict:
            nonlocal written
            if any(name in entries for name in guarded):
                return entries
            written = True
            return {
                **entries,
                **{n: self._encrypt_entry(n, v.encode("utf-8")) for n, v in values.items()},
            }

        self._write_store(_mutate)
        return written

    def delete_sync(self, name: str) -> None:
        """Remove a secret synchronously. No-op if it does not exist.

        Same locking rationale as ``set_sync``. Failures (e.g. an unwritable
        store) propagate to the caller.
        """
        self._delete_sync(name)

    async def set_if_absent(self, name: str, value: str) -> Optional[dict[str, str]]:
        """Store ``value`` under ``name`` ONLY if the key is not already present.

        Returns the exact encrypted entry dict that was written on a fresh write,
        or ``None`` if the key was already present (left untouched). A non-None
        return means "this call wrote the entry"; ``None`` means "a value was
        already present". The presence check happens INSIDE the cross-process
        store lock (see ``_write_store``), so a concurrent writer that stored the
        key between a caller's earlier ``list_names()`` and this call always wins
        — this call becomes a no-op rather than clobbering the newer value. Used
        by the .env→vault importer, which must never overwrite a credential a
        dashboard/other writer saved to the vault in the meantime.

        The returned entry dict (when non-None) is the unique ciphertext
        fingerprint for what this call stored — because ``_encrypt_entry`` uses a
        random nonce per call, two encryptions of the same plaintext produce
        different dicts. The importer's rollback path passes this dict to
        ``_compare_and_delete_sync`` so it can identify and delete the exact entry
        this run wrote, without risking deletion of a concurrent writer's entry
        that may coincidentally hold the same plaintext.
        """
        async with self._lock:
            return await asyncio.to_thread(self._set_if_absent_sync, name, value)

    def _set_if_absent_sync(self, name: str, value: str) -> Optional[dict[str, str]]:
        written_entry: Optional[dict[str, str]] = None

        def _mutate(entries: dict) -> dict:
            nonlocal written_entry
            if name in entries:
                # Concurrent writer already populated it under the lock — do not
                # overwrite. Return entries unchanged so the write is a no-op.
                return entries
            entry = self._encrypt_entry(name, value.encode("utf-8"))
            written_entry = entry
            return {**entries, name: entry}

        self._write_store(_mutate)
        return written_entry

    def _set_sync(self, name: str, value: str) -> None:
        self._write_store(
            lambda entries: {**entries, name: self._encrypt_entry(name, value.encode("utf-8"))}
        )

    async def set_with_revision(self, name: str, value: str) -> str:
        """Store or overwrite a secret; return the :func:`entry_revision` of what was written.

        The revision is read from the entry this call encrypted, inside the same
        store lock as the write, so it names this write and never a concurrent
        one that lands after it.
        """
        async with self._lock:
            return await asyncio.to_thread(self._set_with_revision_sync, name, value)

    def _set_with_revision_sync(self, name: str, value: str) -> str:
        written: dict[str, str] = {}

        def _mutate(entries: dict) -> dict:
            entry = self._encrypt_entry(name, value.encode("utf-8"))
            written.update(entry)
            return {**entries, name: entry}

        self._write_store(_mutate)
        return entry_revision(written)

    def set_if_revision_sync(self, name: str, value: str, revision: str | None) -> str | None:
        """Store *value* only while *name* still holds *revision*; the new revision or None.

        ``revision=None`` means "only if absent". The check and the write run under
        one store lock, so a value another writer committed since is never
        overwritten: the caller re-reads instead. Used where a stale overwrite would
        lose a single-use credential (an OAuth refresh token).
        """
        written: dict[str, str] = {}

        def _mutate(entries: dict) -> dict:
            current = entry_revision(entries[name]) if name in entries else None
            if current != revision:
                return entries
            new = self._encrypt_entry(name, value.encode("utf-8"))
            written.update(new)
            return {**entries, name: new}

        self._write_store(_mutate)
        return entry_revision(written) if written else None

    async def delete_if_revision(self, name: str, revision: str) -> bool:
        """Remove *name* only while its stored entry still has *revision*.

        The check and the delete run under one store lock, so a value another
        writer stored since cannot be deleted in its place. ``False`` when the
        name is absent or holds a different entry.
        """
        async with self._lock:
            return await asyncio.to_thread(self._delete_if_revision_sync, name, revision)

    def _delete_if_revision_sync(self, name: str, revision: str) -> bool:
        if not self._store_exists():
            return False
        deleted = False

        def _mutate(entries: dict) -> dict:
            nonlocal deleted
            entry = entries.get(name)
            if not isinstance(entry, dict) or entry_revision(entry) != revision:
                return entries
            deleted = True
            return {k: v for k, v in entries.items() if k != name}

        self._write_store(_mutate)
        return deleted

    async def delete(self, name: str) -> None:
        """Remove a secret. No-op if it does not exist."""
        async with self._lock:
            await asyncio.to_thread(self._delete_sync, name)

    def _delete_sync(self, name: str) -> None:
        # Early return when no store exists — prevents creating an empty
        # store (and hitting the mixed-key guard on a fresh vault).
        if not self._store_exists():
            return
        self._write_store(lambda entries: {k: v for k, v in entries.items() if k != name})

    def _compare_and_delete_sync(self, name: str, expected_entry: dict[str, str]) -> bool:
        """Delete ``name`` ONLY if its stored encrypted entry equals ``expected_entry``.

        The comparison is by exact ciphertext identity: ``entries[name] ==
        expected_entry``. Because ``_encrypt_entry`` uses a random nonce per call,
        two encryptions of the same plaintext produce different dicts, so this
        comparison uniquely fingerprints the exact entry written by a particular
        ``set_if_absent`` call. A concurrent writer that stored a new value (even
        the same plaintext) will have a different ciphertext and a different dict,
        so its entry is never deleted.

        The comparison and deletion happen inside a single ``_write_store`` call,
        i.e. under one cross-process flock acquisition, so no concurrent writer
        can replace the value between the check and the delete.

        Returns ``True`` if the entry was deleted, ``False`` if it was absent or
        the stored entry differed from ``expected_entry`` (concurrent overwrite —
        leave it alone).

        Used by the rollback path in the .env importer: ``expected_entry`` is the
        exact dict returned by ``set_if_absent``, so only the entry this run
        wrote can be deleted — a concurrent writer's entry is always safe.
        """
        deleted = False

        def _mutate(entries: dict) -> dict:
            nonlocal deleted
            if name not in entries:
                return entries
            if entries[name] != expected_entry:
                # Stored entry differs (different ciphertext) — a concurrent
                # writer replaced our entry. Do not delete.
                return entries
            deleted = True
            return {k: v for k, v in entries.items() if k != name}

        self._write_store(_mutate)
        return deleted

    def _replace_entry_sync(
        self, name: str, value: str
    ) -> tuple[Optional[dict[str, str]], dict[str, str]]:
        """Store *value* under *name*; return ``(replaced_entry, written_entry)``.

        Both entries are read inside the one store lock that performs the write,
        so the pair describes exactly this write: *replaced_entry* is the
        encrypted entry it displaced (``None`` when the name was absent) and
        *written_entry* is the entry it stored. Handing both to
        :meth:`_restore_entry_if_sync` undoes this write and nothing a later
        writer stored. No plaintext of the replaced value leaves the store.
        """
        replaced: Optional[dict[str, str]] = None
        written: dict[str, str] = {}

        def _mutate(entries: dict) -> dict:
            nonlocal replaced
            current = entries.get(name)
            replaced = dict(current) if isinstance(current, dict) else None
            written.update(self._encrypt_entry(name, value.encode("utf-8")))
            return {**entries, name: dict(written)}

        self._write_store(_mutate)
        return replaced, dict(written)

    def _restore_entry_if_sync(
        self,
        name: str,
        expected_entry: dict[str, str],
        restored_entry: Optional[dict[str, str]],
    ) -> bool:
        """Put *restored_entry* back under *name* while it still holds *expected_entry*.

        *restored_entry* ``None`` removes the name instead. The comparison is by
        exact ciphertext identity (see :meth:`_compare_and_delete_sync`) and runs
        under the same store lock as the write, so an entry another writer
        stored since is never overwritten or removed. ``False`` when the stored
        entry is absent or differs.
        """
        restored = False

        def _mutate(entries: dict) -> dict:
            nonlocal restored
            if entries.get(name) != expected_entry:
                return entries
            restored = True
            if restored_entry is None:
                return {k: v for k, v in entries.items() if k != name}
            return {**entries, name: dict(restored_entry)}

        if not self._store_exists():
            return False
        self._write_store(_mutate)
        return restored

    def list_names(self) -> list[str]:
        """Return all stored secret names."""
        return list(self._load_entries().keys())

    def derive_subkey(self, purpose: str) -> bytes:
        """Derive a purpose-scoped 32-byte key from the vault key (HMAC-SHA256).

        Lets other agent-fenced mechanisms (e.g. the cron grant-pin HMAC) key
        themselves without a second key file and its own birth/corruption
        handling — the vault key's exclusive-create birth, fsync durability,
        and owner-only ACL are inherited. Distinct purposes yield independent
        keys, and the vault key itself is never handed out.
        """

        return hmac.new(self._get_or_create_key(), purpose.encode(), hashlib.sha256).digest()

    # ── Key management ──

    def _get_or_create_key(self) -> bytes:
        """Load (or create) the 256-bit vault key.

        The key file is protected from agent reads by the ``.vault`` keystone
        leaf. On POSIX, mode 0600 is set atomically at creation. On Windows,
        restrict_to_owner applies the SID-based dual-grant lockdown.

        Refuses to create a new key when secrets.enc already exists (prevents
        mixed-key vault from a restored backup without its key).

        Only a 32-byte key is ever returned. A missing or short key file (a first
        use racing another, or a kill between create and write) is settled under
        the key's own lock, so one caller creates the key and the others read it.
        """
        key = self._read_key()
        if key is not None and len(key) == 32:
            return key
        # Not the store's lock: a first secret save already holds that one here.
        with self._exclusive_file_lock(".vault_key.lock"):
            key = self._read_key()
            if key is not None and len(key) == 32:
                return key
            # Refuse to create a new key if a store already exists — that would
            # make existing entries undecryptable.
            if self._store_exists():
                if key is not None:
                    raise ValueError(
                        "Vault key file has the wrong length. Restore the original .vault_key file."
                    )
                raise ValueError(
                    f"Vault store exists at {self._store_path} but key is missing at "
                    f"{self._key_path}. Cannot create a new key without losing existing "
                    f"secrets. Restore the original .vault_key file."
                )
            if key is not None:
                # No store, so nothing was encrypted under this key: replace it.
                try:
                    os.unlink(self._key_path)
                except FileNotFoundError:
                    pass  # already moved aside by the sign-in store's recovery
            return self._create_key()

    def _read_key(self) -> Optional[bytes]:
        """The key file's bytes, or None when there is no key file."""
        try:
            os.stat(self._key_path)
        except FileNotFoundError:
            return None
        try:
            # Enforce restrictive permissions on every read (catches restored
            # backups or manual copies with wrong mode).
            restrict_to_owner(self._key_path)
            return self._key_path.read_bytes()
        except FileNotFoundError:
            return None  # a short key replaced since the stat

    def _create_key(self) -> bytes:
        """Create the key file; the caller holds the key lock and found no key."""
        self._config_dir.mkdir(parents=True, exist_ok=True)
        key = os.urandom(32)
        # Atomic exclusive create with restrictive permissions.
        # O_BINARY prevents Windows newline translation corrupting the key.
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        fd = os.open(str(self._key_path), flags, 0o600)
        try:
            # Lock down ACL before writing key material — on Windows the
            # 0o600 mode is a no-op, so restrict_to_owner must run first
            # to prevent another local account from reading the key between
            # create and write.
            restrict_to_owner(self._key_path)
            written = os.write(fd, key)
            if written != len(key):
                raise OSError(f"Short write: {written}/{len(key)} bytes")
            # Durably persist the key before returning — a power loss after
            # set() returns must never leave the store undecryptable.
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            # Remove incomplete key file to avoid corrupted state.
            try:
                os.unlink(str(self._key_path))
            except OSError:
                pass
            raise
        os.close(fd)
        # best_effort: the key file is created, written and fsynced by this point, and
        # the failure cleanup above has already been left behind. Raising here would
        # report a key that IS on disk as never created, and the caller's recovery for
        # that is to mint a second one over it.
        fsync_dir(self._config_dir, best_effort=True)
        return key

    # ── Crypto helpers ──

    def _aad_for(self, name: str, item_type: str = ITEM_TYPE_SECRET) -> bytes:
        """Per-entry AAD = b'v1' + scope + NUL + name [+ NUL + type].

        Binds the ciphertext to its name (no transplant between names) and, for
        a typed item, to its type (no re-labelling a note as a login). A
        ``secret`` keeps the original AAD so every entry stored before item
        types existed decrypts unchanged.
        """
        aad = b"v1" + self._SCOPE.encode() + b"\x00" + name.encode()
        if item_type != ITEM_TYPE_SECRET:
            aad += b"\x00" + item_type.encode()
        return aad

    def _encrypt_entry(
        self, name: str, plaintext: bytes, item_type: str = ITEM_TYPE_SECRET
    ) -> dict[str, str]:
        # Imported HERE, not at module top. `kiro_crew.secrets` is reached from
        # the tool-approval hook's import chain (hooks.on_tool_call ->
        # slack.gateway -> autonudge -> irq -> cron_script -> secrets), so a
        # top-level import made every tool approval depend on the `cryptography`
        # native wheel loading. Only touching a vault entry needs AES-GCM.
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        # The AAD joins name and type with NUL, so a name holding one could take the
        # AAD of another (name, type) pair. Refused before anything is stored; an
        # entry already under such a name still reads, as reads are unchanged.
        if "\x00" in name:
            raise _items.ItemError(
                "invalid_name", "A vault entry name must not contain a NUL character"
            )
        key = self._get_or_create_key()
        aesgcm = AESGCM(key)
        nonce = os.urandom(12)
        ct = aesgcm.encrypt(nonce, plaintext, self._aad_for(name, item_type))
        entry = {"nonce": nonce.hex(), "ct": ct.hex()}
        if item_type != ITEM_TYPE_SECRET:
            # A ``secret`` entry keeps its original two-field shape: callers
            # fingerprint entries by exact dict equality (set_if_absent /
            # _compare_and_delete_sync), and the importer's rollback relies on it.
            entry["type"] = item_type
            entry["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return entry

    def _decrypt_entry(self, name: str, entry: dict[str, str], key: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # see _encrypt_entry

        aesgcm = AESGCM(key)
        item_type = entry_item_type(entry)
        # A corrupt / hand-edited store can make ``entry`` any shape (a string,
        # a list, a dict missing ``nonce``/``ct``, or one whose values are not
        # valid hex). Guard the extraction so callers see the module's
        # fail-closed descriptive ValueError instead of a raw TypeError /
        # KeyError / non-hex ValueError. The message names the entry but NEVER
        # includes ciphertext or plaintext material.
        try:
            nonce = bytes.fromhex(entry["nonce"])
            ct = bytes.fromhex(entry["ct"])
        except (TypeError, KeyError, ValueError, AttributeError) as exc:
            # No entry name in the message: names are caller-supplied strings
            # that may contain anything, and this error propagates into spawn
            # logs. The resolution caller already names the env-var key.
            raise ValueError(
                f"Vault store corrupt: an entry is malformed ({type(exc).__name__})."
            ) from None
        return aesgcm.decrypt(nonce, ct, self._aad_for(name, item_type))

    # ── Store I/O ──

    def _load_entries(self) -> dict[str, dict[str, str]]:
        """Load and decode the on-disk entry map (empty if no store yet)."""
        if not self._store_exists():
            return {}

        # On Windows a read that meets a writer's ``os.replace`` in flight fails
        # with ``PermissionError``; the helper retries that one sharing-violation
        # window off the event loop and leaves every other failure as it is.
        raw = read_bytes_with_retry(self._store_path).decode("utf-8")
        envelope = json.loads(raw)

        # A corrupt / hand-edited store can carry a non-object top-level value
        # (a list, a string, null, a number). Guard before ``.get`` so it fails
        # closed with a descriptive ValueError rather than a raw AttributeError,
        # matching the ``entries`` guard below. No store content is echoed.
        if not isinstance(envelope, dict):
            raise ValueError(
                f"Vault store corrupt: top-level value must be an object, "
                f"got {type(envelope).__name__}."
            )

        if envelope.get("backend") != self._BACKEND:
            raise ValueError(
                f"Vault backend mismatch: expected {self._BACKEND!r}, "
                f"got {envelope.get('backend')!r}"
            )

        entries = envelope.get("entries", {})
        # A corrupt / hand-edited store can carry a non-mapping ``entries``
        # (a list, a string, null). Fail closed with a descriptive ValueError
        # rather than letting ``dict(entries)`` raise a raw ValueError/TypeError
        # deep in an unrelated caller. No store content is echoed.
        if not isinstance(entries, dict):
            raise ValueError(
                f"Vault store corrupt: 'entries' must be an object, "
                f"got {type(entries).__name__}."
            )
        return dict(entries)

    @contextmanager
    def hold_cross_process_lock(self) -> Iterator[None]:
        """Acquire and hold the vault's cross-process flock (.secrets.enc.lock).

        Public context manager so callers that need to keep the vault immutable
        across multiple operations (e.g. a re-verify + atomic .env rewrite that
        must not be interrupted by a concurrent vault DELETE) can hold the lock
        for the entire critical section.

        The lock is the same advisory flock used internally by every vault write
        (``_write_store``), so holding it here prevents any concurrent
        ``set`` / ``set_if_absent`` / ``delete`` from mutating the store until
        the caller's ``with`` block exits.

        Deadlock prevention: callers MUST NOT call any mutating vault method
        (``set``, ``set_if_absent``, ``delete``) while holding this lock,
        because those methods call ``_write_store`` → ``_cross_process_lock``
        which re-acquires the same flock — causing a deadlock on POSIX (flock is
        not re-entrant across the same fd on most kernels). Read-only access
        (``get``, ``list_names``) is safe because those methods do NOT acquire
        the flock.
        """
        with self._exclusive_file_lock(".secrets.enc.lock"):
            yield

    @contextmanager
    def _exclusive_file_lock(self, name: str) -> Iterator[None]:
        """Hold an exclusive flock on the lock file *name* in the vault folder."""
        self._config_dir.mkdir(parents=True, exist_ok=True)
        from kiro_crew.platform_compat import open_create_or_existing

        lock_fd = open_create_or_existing(str(self._config_dir / name), os.O_WRONLY, 0o600)
        try:
            with file_lock(lock_fd, exclusive=True):
                yield
        finally:
            os.close(lock_fd)

    @contextmanager
    def _cross_process_lock(self) -> Iterator[None]:
        """Acquire a cross-process lock via platform_compat.file_lock.

        Delegates to :meth:`hold_cross_process_lock` so there is exactly one
        flock-acquire implementation.
        """
        with self.hold_cross_process_lock():
            yield

    def _write_store(self, mutate) -> None:
        """Atomically read-modify-write the store under cross-process lock.

        mutate: callable(entries_dict) -> new_entries_dict

        Uses platform_compat.file_lock (fails closed on all platforms) and
        atomic_write (temp + os.replace) from the shared helpers. Re-reads
        under the lock so a concurrent writer's entries are never clobbered.
        """
        with self._cross_process_lock():
            entries = mutate(self._load_entries())

            envelope = {
                "version": self._ENVELOPE_VERSION,
                "backend": self._BACKEND,
                "entries": entries,
            }

            content = json.dumps(envelope, indent=2)
            atomic_write(
                self._store_path,
                content,
                mode=0o600,
                fsync=True,
                restrict_to_owner=True,
            )
            # best_effort, and it is this call site's own decision, not a weakening of
            # the helper: atomic_write has already COMMITTED the entry. A raise here
            # would abort set_if_absent before it returns its fingerprint, so a
            # migration would omit an entry that is on disk from its rollback set and
            # let it shadow the plaintext it was migrating away from. The directory
            # entry is the least of what is at stake once the value is stored.
            fsync_dir(self._config_dir, best_effort=True)
