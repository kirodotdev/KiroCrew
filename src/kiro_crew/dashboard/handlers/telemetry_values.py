"""Coerce untrusted metric shard scalars for ``telemetry``'s aggregation.

Moved out of ``telemetry.py`` unchanged, to keep that file under its line cap;
``telemetry`` imports these names back, so ``telemetry._finite`` still resolves.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any


def _finite(raw: Any) -> float | None:
    """Coerce a shard scalar to a finite float, or None.

    THE single entry point for untrusted shard reads — the scalar branch in
    ``_aggregate`` and every field ``_Hist.add`` consumes. Shards are
    external input and Python's ``json`` accepts ``Infinity``/``NaN``
    literals, so a bare ``float(...)`` admits values that poison sums and an
    ``int(float(...))`` timestamp conversion raises ``OverflowError``. The
    invariant: every scalar passes through here, and anything non-numeric or
    non-finite becomes None.
    """
    try:
        v = float(raw)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: json accepts arbitrary-precision integers, and
        # float(10**400) overflows rather than returning inf.
        return None
    if not math.isfinite(v):
        return None
    return v


# OTel histogram count fields are uint64 on the wire; anything beyond this
# scale is garbage, and the bound keeps accumulated counts far below float
# range so downstream stats (float division in ``stats()``) cannot overflow.
_INT_BOUND = 2**63


def _finite_int(raw: Any) -> int | None:
    """Coerce a shard integer field (count, bucket count, ns) EXACTLY, or None.

    Integer inputs never roundtrip through float -- ``int(float(2**53 + 1))``
    silently rounds to 2**53 and the API would emit corrupted counts.
    Booleans (JSON ``true``/``false``) are garbage in an integer field, a
    negative value is invalid for uint64-wire counts, and a fractional value
    would silently truncate -- all three reject rather than coerce. Values
    beyond the uint64-scale bound are rejected either way.
    """
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        i = raw
    elif isinstance(raw, str):
        # protobuf JSON encodes uint64/int64 as STRINGS; parse them exactly
        # ("9007199254740993" through float would round to ...992). A
        # non-integer string falls through to the float path (e.g. "3.0").
        try:
            i = int(raw)
        except ValueError:
            f = _finite(raw)
            if f is None or not f.is_integer():
                return None
            i = int(f)
    else:
        f = _finite(raw)
        if f is None or not f.is_integer():
            return None
        i = int(f)
    return i if 0 <= i <= _INT_BOUND else None


def _bound_ns(seconds: float) -> int:
    """The first whole epoch nanosecond at or after *seconds*.

    Exact: the float's own value is scaled as a fraction, so no float product
    rounds the bound. A ``[start, end)`` cut in seconds is the same cut as
    ``[_bound_ns(start), _bound_ns(end))`` over integer nanoseconds.
    """
    return math.ceil(Fraction(seconds) * 10**9)
