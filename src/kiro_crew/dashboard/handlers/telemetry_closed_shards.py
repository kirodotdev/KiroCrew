"""Which metric shards a Telemetry panel cache miss can reuse instead of reading.

``telemetry._parse_startup_metrics`` keeps the accumulators of these shards
between misses, so a miss reads only the shards a process may still append to,
and compacts them first so they hold no per-cycle samples.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from kiro_crew.dashboard.handlers.usage import TimeWindow


def closed_shards(
    shards: list[Path],
    window: TimeWindow,
    span_ns: tuple[int, int | None] | None,
    today: date,
) -> tuple[list[Path], tuple[int, int | None] | None]:
    """The shards a miss reuses, and the span they are read with.

    Each is dated before *today*, UTC: the exporter names a shard by the day it
    appends, so none of these grows (one that does changes the fingerprint, and
    the reuse is dropped). The whole-shard view and a fixed range that ended
    before today read them with the request's own span, which does not move.
    A range that ends today has an end that moves with each minute, but it cuts
    none of their points, so they are read with no end. A rolling window's
    start moves with every poll, so it reuses only shards dated two days or
    more after the start's day, read from the midnight after that day. That
    cut drops none of their points: only a point stamped over a day before its
    shard's day would differ, and the exporter writes none.
    """
    first, closed_span = date.min, span_ns
    if span_ns is not None and window.rolling:
        start_day = datetime.fromtimestamp(window.start, timezone.utc).date()
        first = start_day + timedelta(days=2)
        closed_span = (_midnight_ns(first - timedelta(days=1)), None)
    elif span_ns is not None and span_ns[1] is not None and span_ns[1] >= _midnight_ns(today):
        closed_span = (span_ns[0], None)
    out = [p for p in shards if (day := _shard_day(p)) is not None and first <= day < today]
    return out, closed_span


def local_day_offsets(shards: list[Path]) -> tuple[timedelta | None, ...]:
    """The host's UTC offset at the first and last second of each shard's UTC day.

    ``telemetry._day_of`` files a point under its local day, which depends only
    on the offset at that instant, so a change of zone changes this key. A zone
    whose offset differs only inside such a day, and not at either end, would
    not change it.
    """
    days = sorted({day for p in shards if (day := _shard_day(p)) is not None})
    out: list[timedelta | None] = []
    for day in days:
        t0 = _midnight_ns(day) // 10**9
        for t in (t0, t0 + 86399):
            try:
                out.append(datetime.fromtimestamp(t, timezone.utc).astimezone().utcoffset())
            except (ValueError, OverflowError, OSError):  # a broken tz database, as _day_of
                out.append(None)
    return tuple(out)


def _shard_day(p: Path) -> date | None:
    parts = p.name.removesuffix(".gz").removesuffix(".jsonl").split("-")
    try:
        return datetime.strptime("-".join(parts[1:4]), "%Y-%m-%d").date()
    except ValueError:
        return None


def _midnight_ns(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()) * 10**9


def compact_lifetime_streams(
    other_cum: dict[str, dict[tuple[str, str, str], list[tuple[int, float]]]],
) -> int:
    """Keep two samples of each closed lifetime-total stream that has a process identity.

    ``telemetry._cumulative_series`` reduces such a stream to its largest
    value minus its earliest sample, so those two samples give the same answer
    whatever the live shards add. A stream with no identity (a legacy shard)
    runs reset detection over every sample in time order, so it keeps them all.
    Returns how many samples are left.
    """
    left = 0
    for streams in other_cum.values():
        for key, samples in streams.items():
            if key[1] and len(samples) > 2:
                first = min(samples, key=lambda t: t[0])  # the first by time, as a stable sort
                streams[key] = samples = [first, max(samples, key=lambda t: t[1])]
            left += len(samples)
    return left
