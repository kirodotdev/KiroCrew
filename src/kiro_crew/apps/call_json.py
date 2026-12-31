"""The JSON bytes an app call is measured by and sent as.

The Connection call route (``apps/connection_calls.py``) and the Kiro call route
(``apps/kiro_calls.py``) bound a call's input in UTF-8 bytes, the unit the route
counts when it reads the body. ``json.dumps`` escapes every non-ASCII character by
default, which doubles Chinese text and refuses input the route's own limit admits,
so both measure here. A Connection call also sends these bytes; a Kiro call sends CBOR.
"""

from __future__ import annotations

import json
import math
from typing import Any


def compact_json(value: Any) -> bytes:
    """*value* as compact JSON in UTF-8, its characters unescaped.

    Raises ``ValueError`` for NaN, an infinity or a lone surrogate (which no UTF-8
    body can carry), and ``TypeError`` for a value that is not JSON.
    """
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )


def parse_reply(raw: bytes) -> tuple[Any, bool]:
    """A vendor's JSON and whether every number in it is finite.

    ``json.loads`` accepts ``NaN`` and ``Infinity`` and turns ``1e400`` into infinity,
    and none of them can be written back as JSON; it refuses an integer of more digits
    than Python converts, which reads as infinity here too. The caller finds its answer first and
    refuses it by the flag, so another message's bad number does not end the call.
    Raises ``ValueError`` for text that is not JSON and ``RecursionError`` for a deep one,
    which ends the call whichever message it is: its id cannot be read.
    """
    finite = True

    def constant(name: str) -> float:
        nonlocal finite
        finite = False
        return float(name)

    def number(text: str) -> float:
        nonlocal finite
        value = float(text)
        finite = finite and math.isfinite(value)
        return value

    def integer(text: str) -> float:
        nonlocal finite
        try:
            return int(text)
        except ValueError:
            finite = False
            return math.inf

    value = json.loads(raw, parse_constant=constant, parse_float=number, parse_int=integer)
    return value, finite


def answer_size(value: Any) -> int:
    """The bytes *value* takes as the route's JSON answer; raises when it has no such form.

    Escaped, as ``web.json_response`` writes it, so half of a surrogate pair in a
    vendor's text is a valid ``\\udXXX`` escape and passes. ``ValueError`` for a number
    that is not finite, ``RecursionError`` for a value nested too deep to write.
    """
    return len(json.dumps(value, allow_nan=False))
