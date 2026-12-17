"""Keep a bucket-interpolated percentile inside the range its samples recorded.

``telemetry._pct_from_buckets`` interpolates across the whole bucket that holds
the target rank, while each OTEL histogram point carries the exact ``min`` and
``max`` the panel prints beside p50 and p90 (ten turns of 125-140 s read 150 s).
"""

from __future__ import annotations

from typing import Any


def clipped(estimate: float, group: dict[str, Any]) -> float:
    """``estimate`` clamped into the exact ``[min, max]`` of ``group``'s samples.

    ``group`` is one ``_Hist`` boundary generation. ``group["bounded"]`` is true
    only when every data point added to it carried a finite ``min`` and ``max``,
    ``min <= max``: a point without them may hold samples outside the range the
    other points recorded, so the estimate is returned unchanged, as it is when
    no bucket count backs it (count-only points, which read 0.0). An estimate
    already inside the range is returned as is, and clamping keeps p50 at or
    below p90.
    """
    if not group.get("bounded") or sum(group["buckets"]) <= 0:
        return estimate
    return min(max(estimate, group["min"]), group["max"])
