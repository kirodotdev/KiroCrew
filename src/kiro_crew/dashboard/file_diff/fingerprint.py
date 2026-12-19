"""Content checksums shown to an audience whose credential pass may have masked the content.

A plain checksum (a CRC-32, a SHA-256) of text is a fingerprint of it: someone who knows
the rest of a file can test guesses for a masked low-entropy secret against it offline.
For such an audience the checksums the viewer shows are keyed with a secret that never
leaves the gateway process, so two sides that hold the same bytes still show the same
value (the keyed value is stable inside the process) and no value can be recomputed
outside it. The owner without a credential pass sees the plain checksum.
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


def shown(checksum: str, *, redacted: bool) -> str:
    """*checksum* as an audience sees it: as it is, or keyed to the same length when *redacted*."""
    if not redacted or not checksum or checksum == "-":
        return checksum
    return keyed(checksum.encode("ascii", errors="replace"))[: len(checksum)]
