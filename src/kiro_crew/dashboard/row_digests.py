"""A fingerprint per window row, by which a save tells what its file already holds."""

from __future__ import annotations

import hashlib
import marshal

from kiro_crew.dashboard.state import _TRANSIENT_ROLES

_DIGEST_BYTES = 16


def is_written(m: dict) -> bool:
    """Whether a save writes *m* at all: not a reply still streaming, nor a ``done``.

    A row keeps its role for life: a finished reply is a new row, never a piece of the
    streaming one renamed. A save relies on that to know which rows its file holds.
    """
    return m.get("role", "assistant") not in _TRANSIENT_ROLES


def row_digest(m: dict) -> bytes:
    """blake2b of *m*'s ``marshal`` bytes, or ``b""`` when it cannot be marshalled.

    Version 0 writes no object references and no interning flags, so the bytes
    depend only on the values, their types and the dicts' key order. A key-order
    change reads as a change, which only costs a rebuild. The digest of a row no
    save writes is one byte longer (:func:`of_written_row`).
    """
    try:
        # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- dumps only, an in-process fingerprint; nothing is ever unmarshalled
        raw = marshal.dumps(m, 0)
    except ValueError:
        return b""
    return hashlib.blake2b(raw, digest_size=_DIGEST_BYTES).digest() + (
        b"" if is_written(m) else b"-"
    )


def row_digests(window: list[dict]) -> list[bytes]:
    """One digest per window message, over the raw message.

    The next save compares these to tell an unchanged row apart without
    rebuilding or redacting it, and the entry cache is keyed by them. Raw, not
    the built entry: a message mutated in place changes its digest. A message
    that cannot be marshalled gets ``b""``, which never matches or hits.
    """
    return [row_digest(m) for m in window]


def of_written_row(digest: bytes) -> bool:
    """Whether *digest* may be that of a row a save writes."""
    return len(digest) in (0, _DIGEST_BYTES)
