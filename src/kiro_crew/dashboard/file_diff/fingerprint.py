"""Content checksums shown to an audience whose credential pass may have masked the content.

A plain checksum (a CRC-32, a SHA-256) of text is a fingerprint of it: someone who knows
the rest of a file can test guesses for a masked low-entropy secret against it offline.
For such an audience the checksums the viewer shows are keyed with a secret that never
leaves the gateway process, so two sides that hold the same bytes still show the same
value (the keyed value is stable inside the process) and no value can be recomputed
outside it. The owner without a credential pass sees the plain checksum.

The engine keys a diff's checksums with :func:`diff_key` of its diff id rather than
with the process secret itself: both sides of one diff share the key, so equal bytes
still read equal, and another diff (an archive the user controls and lists, whose
listing names any checksum they choose) has another key, so its listing cannot turn
a chosen checksum into a value to compare with a masked member's.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

#: New in every gateway process. A value derived from it is meaningful only to this
#: process, which is all a comparison of two sides computed here needs.
_KEY = secrets.token_bytes(32)


def keyed(data: bytes) -> str:
    """The keyed SHA-256 of *data*, as hex."""
    return hmac.new(_KEY, data, hashlib.sha256).hexdigest()


def diff_key(diff_id: str) -> bytes:
    """The key of one diff's checksums: the same for its two sides, another for any other diff."""
    return hmac.new(
        _KEY, b"file diff checksum key\0" + diff_id.encode("ascii"), hashlib.sha256
    ).digest()


def shown(checksum: str, *, redacted: bool, key: bytes | None = None) -> str:
    """*checksum* as an audience sees it: as it is, or keyed to the same length when *redacted*.

    *key* is the diff's (:func:`diff_key`); without one the process secret keys it.
    """
    if not redacted or not checksum or checksum == "-":
        return checksum
    data = checksum.encode("ascii", errors="replace")
    value = keyed(data) if key is None else hmac.new(key, data, hashlib.sha256).hexdigest()
    return value[: len(checksum)]
