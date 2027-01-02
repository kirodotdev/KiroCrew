"""The mechanics of a gateway store kept as one signed JSON file under the data home.

The change-card store (:mod:`kiro_crew.dashboard.change_cards`) and the decision-card
store (:mod:`kiro_crew.dashboard.decision_cards`) each write one JSON file that in-sandbox
code can also write. Both trust nothing they read back unless the gateway signed it, and
both use the pieces here:

* :func:`canonical` -- the one serialization a record's MAC is computed over;
* :func:`read_capped` -- the file's text, refused past the store's size limit;
* :func:`write_locked` -- an atomic, owner-only write behind a file lock;
* :func:`derive_key` -- the MAC key: a vault subkey (the vault is ``HIDDEN`` in every
  sandbox mode), or the key a test passes in;
* :func:`record_mac` and :func:`verified` -- a record's keyed MAC, and the check that
  drops one record the gateway did not write without stopping the load of the rest.

Each store keeps its own policy: its MAC purpose string, its size limit, what it
checks beyond the MAC, and what it does with a record that was in flight.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from pathlib import Path
from typing import Any, Callable

#: The field of a stored record that carries its MAC.
MAC_FIELD = "mac"
#: The only shape a MAC this module writes can have: a lowercase hex SHA-256 digest.
MAC_RE = re.compile(r"[0-9a-f]{64}")


def canonical(value: Any) -> str:
    """The one serialization two bodies or snapshots are compared through."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def read_capped(path: Path, limit: int, what: str) -> str:
    """*path*'s text; ``OSError`` when it holds more than *limit* bytes.

    One open, and at most *limit* + 1 bytes read from it: the bound is what is read,
    not the size the file reports.
    """
    from kiro_crew.bounded_read import bounded_read

    with path.open("rb") as fh:
        data = bounded_read(fh, limit + 1)
    if len(data) > limit:
        raise OSError(f"{what} store exceeds its size limit")
    return data.decode("utf-8")


def stored_list(text: str, field: str) -> list[Any] | None:
    """The *field* list of a store file's text, or ``None`` when the text is not a store."""
    try:
        raw = json.loads(text)
    except ValueError:
        return None
    items = raw.get(field) if isinstance(raw, dict) else None
    return items if isinstance(items, list) else None


def write_locked(path: Path, payload: str) -> None:
    """Write *payload* to *path* atomically, owner-only, under ``<path>.lock``.

    Crash-durable once it returns: the staged file is synced before the replace, and the
    directory after it, because a store acknowledges a change as soon as this returns and
    a restart must not bring back the previous file. A failed file sync raises before the
    replace. The directory sync is best-effort: the replace has already published the
    file, so a filesystem that refuses a directory sync must not report a written store
    as unwritten (the caller would roll back a change the file already holds).
    """
    from kiro_crew.atomic_write import atomic_write, fsync_dir
    from kiro_crew.platform_compat import file_lock, open_create_or_existing

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    fd = open_create_or_existing(str(lock_path), os.O_RDWR, 0o600)
    try:
        with file_lock(fd, exclusive=True):
            atomic_write(path, payload, restrict_to_owner=True, fsync=True)
            fsync_dir(path.parent, best_effort=True)
    finally:
        os.close(fd)


def derive_key(
    source: Callable[[], bytes] | None, vault_dir: Path | None, purpose: str, what: str
) -> bytes:
    """The MAC key: *source*'s, else the vault subkey for *purpose*. Raises on failure."""
    if source is not None:
        key = source()
    else:
        from kiro_crew.secrets import SecretVault

        assert vault_dir is not None
        key = SecretVault(vault_dir).derive_subkey(purpose)
    if not isinstance(key, bytes) or len(key) < 16:
        raise ValueError(f"{what} store key unavailable")
    return key


def record_mac(key: bytes, rec: dict[str, Any]) -> str:
    """*rec*'s keyed MAC over its canonical JSON."""
    return hmac.new(key, canonical(rec).encode("utf-8"), hashlib.sha256).hexdigest()


def verified(key: bytes, item: Any) -> dict[str, Any] | None:
    """*item* without its MAC when *key* signed exactly that record, else ``None``.

    Only a MAC of the shape this module writes is compared: anything else (a non-ASCII
    string makes ``compare_digest`` raise) is one unverifiable record. So is a record
    whose canonical JSON cannot be encoded (a lone surrogate): neither is ever a reason
    to stop loading the rest.
    """
    if not isinstance(item, dict):
        return None
    rec = dict(item)
    mac = rec.pop(MAC_FIELD, None)
    if not isinstance(mac, str) or not MAC_RE.fullmatch(mac):
        return None
    try:
        expected = record_mac(key, rec)
    except Exception:
        return None
    return rec if hmac.compare_digest(mac, expected) else None
