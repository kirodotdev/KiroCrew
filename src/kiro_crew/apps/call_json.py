"""The JSON bytes an app call is measured by and sent as.

The Connection call route (``apps/connection_calls.py``) and the Kiro call route
(``apps/kiro_calls.py``) bound a call's input in UTF-8 bytes, the unit the route
counts when it reads the body. ``json.dumps`` escapes every non-ASCII character by
default, which doubles Chinese text and refuses input the route's own limit admits,
so both measure here. A Connection call also sends these bytes; a Kiro call sends CBOR.
"""

from __future__ import annotations

import json
from typing import Any


def compact_json(value: Any) -> bytes:
    """*value* as compact JSON in UTF-8, its characters unescaped.

    Raises ``ValueError`` for NaN, an infinity or a lone surrogate (which no UTF-8
    body can carry), and ``TypeError`` for a value that is not JSON.
    """
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )


def json_size(value: Any) -> int:
    """The byte count of *value* for a log line.

    For a vendor's parsed answer, which may hold what :func:`compact_json` refuses: a
    number for the log must never fail a call that succeeded.
    """
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(text.encode("utf-8", "surrogatepass"))
