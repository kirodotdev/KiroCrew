"""Year-in-review totals for the Wrapped cards.

``GET /api/usage/wrapped?year=YYYY`` folds one calendar year of the per-turn
usage shards (``<data home>/usage/tokens/YYYY-MM-DD.jsonl``, never pruned) into
the handful of numbers the Wrapped story and share images show. Rows are
admitted by the same guard the spend chart uses (``usage_series._row_from``: a
``tokens`` row with a parseable local day), and the channel is read from the
row's session key with ``usage_channel_of``, never from its ``surface`` field.

Housekeeping turns are left out of every total: the product tidying up after a
chat (a summary, memory consolidation, a wake judge) is not work the person's
crew did. Those turns are recognised two ways, because they are written two
ways: a ``background``/``consolidation`` channel key, or a ``bg:`` surface,
which background writers stamp while keeping the parent chat's key.

"Worked on their own" counts turns from channels no person typed into at that
moment, a closed set named in :data:`ON_THEIR_OWN_CHANNELS`.

Every page load could ask for these totals, and a year of shards is tens of
megabytes of JSON, so each shard is read once. Its rows are summed into fixed
15-minute UTC buckets, kept in memory under the shard's (size, mtime_ns), so
only a shard that changed (in practice today's) is read again. A bucket holds
no local time at all, so past days' buckets are also kept in
``<data home>/usage/wrapped-YYYY.json`` and a restarted gateway reads only the
shards that changed. Each ask folds the buckets into local days and weeks with
the zone in force at that moment, and derives model names and channels from
each bucket's raw row fields then, so an alias or channel rule that changes in
a release is applied to past days too. A year before :data:`BUCKETS_FROM_YEAR` is
folded from its rows on every ask instead.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
from collections import Counter, defaultdict
from datetime import date, datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, TypeGuard

from aiohttp import web

import kiro_crew
from kiro_crew import model_registry
from kiro_crew import sel as _sel_mod
from kiro_crew.atomic_write import atomic_write
from kiro_crew.dashboard.handlers import usage as _usage
from kiro_crew.dashboard.handlers.usage_series import _credits_of, _row_from, _str_field
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.usage_rows import _SHARD_DAY_MARGIN

logger = logging.getLogger(__name__)

#: Channels whose turns ran without a person asking at that moment.
ON_THEIR_OWN_CHANNELS: frozenset[str] = frozenset(
    {"cron", "subagent", "taskrunner", "heartbeat", "workflow", "workflow_pool"}
)
#: Channels that are the product's own housekeeping, left out of every total.
HOUSEKEEPING_CHANNELS: frozenset[str] = frozenset({"background", "consolidation"})
#: How many models the payload names before folding the rest into one bucket.
TOP_MODELS = 3
#: Seven-day buckets of the calendar year, from 1 January: 0..52, the last one
#: short (one day, or two in a leap year).
WEEKS = 53
#: The width of a bucket, in seconds. Every UTC offset in use today is a
#: multiple of 15 minutes and zones change offset on such a boundary, so a local
#: midnight never falls inside a bucket and all of its rows share one local day.
#: shortcut: a hand-written TZ rule switching at another minute can put a row
#: within 15 minutes of that switch on the neighbouring day.
BUCKET_SECS = 900
#: The first year read through buckets. Some zones switched at other minutes in
#: earlier decades (and no Kiro Crew usage row predates 2025), so an earlier
#: year is folded from its rows on every ask, with nothing cached.
BUCKETS_FROM_YEAR = 2025
#: The on-disk bucket format. Bump it whenever what a bucket counts changes (the
#: row guard, the housekeeping test, a field), so a cache an older build wrote is
#: read as a miss instead of as current totals.
CACHE_VERSION = 4

#: One shard's totals: ``{"buckets": {key: groups}}``. A key is a bucket's start
#: as UTC epoch seconds in text, or ``"N"`` + the wall time of a row stamped
#: with no zone (its local day is worked out at each fold, as for any row).
#: ``groups`` holds one entry per distinct raw row input in the bucket:
#: ``[slot, agent, bg, model, provider, turns, duration_ms, credits, first row]``.
#: Only the row's own fields are kept: the model name, the channel and the
#: housekeeping test are derived from them at each fold, so a release that
#: changes a model alias or a channel rule answers as a fresh read of the rows.
#: ``bg`` is 1 for a ``bg:`` surface; ``first row`` is the row number in the
#: shard that first had this input, so a tie between models ranks as a single
#: pass over the rows would.
Subtotal = dict[str, Any]
#: ``(size, mtime_ns)`` of a shard when its buckets were read.
Stamp = tuple[int, int]

_memo_lock = threading.Lock()
#: ``(shard dir, year) -> {shard file name: (stamp, subtotal)}``. Keyed by the
#: directory too, so a data home switch never answers from another home's shards.
_memo: dict[tuple[str, int], dict[str, tuple[Stamp, Subtotal]]] = {}
#: ``(shard dir, year) -> shard file names`` the disk cache holds right now.
_on_disk: dict[tuple[str, int], set[str]] = {}
#: What a slot classifier answered per input, in memory only, kept beside the
#: function that answered: ``usage_channel_of`` and ``is_session_slot`` read
#: only their arguments and the code's own constants, so a new release (a new
#: process) or a replaced function starts with nothing remembered. A year holds
#: tens of thousands of distinct sub-agent and cron slots, so classifying them
#: again on every ask would cost most of the fold.
_classified: dict[str, tuple[Any, dict[Any, Any]]] = {}


def _answers_of(name: str, fn: Any) -> dict[Any, Any]:
    cell = _classified.get(name)
    if cell is None or cell[0] is not fn:
        cell = _classified[name] = (fn, {})
    return cell[1]


#: The classifiers this release ships, captured at import: only their answers are
#: written to disk or read back, never a stand-in's.
_SHIPPED = {"channel": _usage.usage_channel_of, "session": _usage.is_session_slot}
#: ``shard dir -> number of answers on disk`` once the answers file was read or written.
_classes_on_disk: dict[str, int] = {}


def _classes_path(shard_dir: Path) -> Path:
    return shard_dir.parent / "wrapped-classes.json"


def _release() -> str:
    """The release the stored answers belong to; another release reads them as a miss."""
    return str(kiro_crew.__version__)


def _load_classes(shard_dir: Path) -> None:
    """Seed this process's slot answers from disk, when they were written by this release.

    A restarted gateway would otherwise classify every slot of the year again
    (tens of thousands of sub-agent and cron runs) before its first answer. A
    file from another release, or one that fails to load in any way, is ignored.
    """
    key = str(shard_dir)
    if key in _classes_on_disk:
        return
    _classes_on_disk[key] = 0
    if any(_usage_fn(name) is not fn for name, fn in _SHIPPED.items()):
        return
    try:
        raw = json.loads(_classes_path(shard_dir).read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("release") != _release():
            return
        channel = {
            (slot, agent): value
            for slot, agent, value in raw["channel"]
            if isinstance(slot, str) and isinstance(agent, str) and isinstance(value, str)
        }
        session = {
            slot: value
            for slot, value in raw["session"]
            if isinstance(slot, str) and isinstance(value, bool)
        }
    except Exception:  # noqa: BLE001 -- the file only saves classifying again
        logger.debug("ignoring an unusable Wrapped answers file", exc_info=True)
        return
    channels = _answers_of("channel", _SHIPPED["channel"])
    for who, class_ in channel.items():
        channels.setdefault(who, class_)
    sessions = _answers_of("session", _SHIPPED["session"])
    for slot_key, is_session in session.items():
        sessions.setdefault(slot_key, is_session)
    _classes_on_disk[key] = len(channel) + len(session)


def _usage_fn(name: str) -> Any:
    return _usage.usage_channel_of if name == "channel" else _usage.is_session_slot


def _save_classes(shard_dir: Path) -> None:
    """Write this process's slot answers when enough are new since the last write."""
    if any(_usage_fn(name) is not fn for name, fn in _SHIPPED.items()):
        return
    channel = _answers_of("channel", _SHIPPED["channel"])
    session = _answers_of("session", _SHIPPED["session"])
    count = len(channel) + len(session)
    # shortcut: answers for a handful of new slots are not written; they are
    # classified again after a restart, a few milliseconds.
    if count - _classes_on_disk.get(str(shard_dir), 0) < 256:
        return
    payload = {
        "release": _release(),
        "channel": [[slot, agent, value] for (slot, agent), value in channel.items()],
        "session": [[slot, value] for slot, value in session.items()],
    }
    try:
        atomic_write(_classes_path(shard_dir), json.dumps(payload))
    except (OSError, ValueError):
        logger.debug("could not write the Wrapped answers file", exc_info=True)
        return
    _classes_on_disk[str(shard_dir)] = count


def _week_of(day: str) -> int:
    """The calendar-week bucket of a ``YYYY-MM-DD`` day: ``(day of year - 1) // 7``."""
    return (date.fromisoformat(day).timetuple().tm_yday - 1) // 7


def _is_housekeeping(obj: dict[str, Any], channel: str) -> bool:
    surface = obj.get("surface")
    return channel in HOUSEKEEPING_CHANNELS or (
        isinstance(surface, str) and surface.startswith("bg:")
    )


def _bucket_key(obj: dict[str, Any], ts: float) -> str:
    """The bucket a row counts in: its UTC quarter hour, or its wall time when unzoned."""
    stamp = _usage._parse_row_dt(obj.get("ts"))
    if stamp is not None and stamp.tzinfo is None:
        return "N" + stamp.isoformat()
    return str(int(ts // BUCKET_SECS) * BUCKET_SECS)


def _shard_subtotal(path: Path) -> tuple[Subtotal, bool]:
    """Read one shard into buckets of raw row inputs, and whether the whole file was read.

    A read that fails part way keeps the rows read before the failure, as one
    pass over every shard always has; the caller uses that answer but does not
    keep it.
    """
    groups: dict[str, dict[tuple[str, str, int, str, str], list[Any]]] = defaultdict(dict)
    complete = True
    try:
        with path.open("rb") as fh:
            for index, line in enumerate(bounded_records(fh, path, label="usage")):
                try:
                    obj = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(obj, dict):
                    continue
                # Only the row's instant is kept; its day is folded at each ask.
                row = _row_from(obj, None)
                if row is None:
                    continue
                surface = obj.get("surface")
                bg = 1 if isinstance(surface, str) and surface.startswith("bg:") else 0
                raw = (
                    row.slot,
                    row.agent,
                    bg,
                    _str_field(obj, "model"),
                    _str_field(obj, "provider"),
                )
                bucket = groups[_bucket_key(obj, row.ts)]
                acc = bucket.get(raw)
                if acc is None:
                    acc = bucket[raw] = [0, 0.0, 0.0, index]
                acc[0] += 1
                ms = _credits_of(obj, "duration_ms")
                if ms > 0:
                    acc[1] += ms
                acc[2] += max(row.credits, 0.0)
    except (OSError, UnicodeDecodeError):
        complete = False
    buckets = {key: [[*raw, *acc] for raw, acc in bucket.items()] for key, bucket in groups.items()}
    return {"buckets": buckets}, complete


def _cache_path(shard_dir: Path, year: int) -> Path:
    return shard_dir.parent / f"wrapped-{year:04d}.json"


def _is_int(v: Any) -> TypeGuard[int]:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _valid_key(key: Any) -> bool:
    """A UTC quarter-hour start that converts to local time, or a parseable naive wall time."""
    if not isinstance(key, str):
        return False
    if key.startswith("N"):
        try:
            return datetime.fromisoformat(key[1:]).tzinfo is None
        except ValueError:
            return False
    if not (key.isascii() and key.isdigit()) or int(key) % BUCKET_SECS:
        return False
    try:
        datetime.fromtimestamp(int(key), tz=timezone.utc).astimezone()
    except (ValueError, OverflowError, OSError):
        return False
    return True


def _valid_group(g: Any) -> bool:
    return (
        isinstance(g, list)
        and len(g) == 9
        and all(isinstance(g[i], str) for i in (0, 1, 3, 4))
        and g[2] in (0, 1)
        and _is_int(g[5])
        and _is_num(g[6])
        and _is_num(g[7])
        and _is_int(g[8])
    )


def _valid_bucket(key: Any, b: Any) -> bool:
    return _valid_key(key) and isinstance(b, list) and all(_valid_group(g) for g in b)


def _valid_subtotal(v: Any) -> TypeGuard[Subtotal]:
    """Whether *v* has the exact shape :func:`_shard_subtotal` writes."""
    buckets = v.get("buckets") if isinstance(v, dict) else None
    return isinstance(buckets, dict) and all(_valid_bucket(k, b) for k, b in buckets.items())


def _load_cache(shard_dir: Path, year: int) -> dict[str, tuple[Stamp, Subtotal]]:
    """Past days' buckets kept on disk; a file that fails to load in any way is a miss."""
    try:
        return _read_cache(shard_dir, year)
    except Exception:  # noqa: BLE001 -- the file is only a saved re-read
        logger.debug("ignoring an unusable Wrapped bucket cache", exc_info=True)
        return {}


def _read_cache(shard_dir: Path, year: int) -> dict[str, tuple[Stamp, Subtotal]]:
    try:
        raw = json.loads(_cache_path(shard_dir, year).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(raw, dict) or raw.get("version") != CACHE_VERSION or raw.get("year") != year:
        return {}
    shards = raw.get("shards")
    if not isinstance(shards, dict):
        return {}
    out: dict[str, tuple[Stamp, Subtotal]] = {}
    for name, entry in shards.items():
        if not isinstance(entry, dict):
            continue
        size, mtime_ns, totals = entry.get("size"), entry.get("mtime_ns"), entry.get("totals")
        if _is_int(size) and _is_int(mtime_ns) and _valid_subtotal(totals):
            out[name] = ((size, mtime_ns), totals)
    return out


def _save_cache(shard_dir: Path, year: int, shards: dict[str, tuple[Stamp, Subtotal]]) -> bool:
    payload = {
        "version": CACHE_VERSION,
        "year": year,
        "shards": {
            name: {"size": stamp[0], "mtime_ns": stamp[1], "totals": totals}
            for name, (stamp, totals) in shards.items()
        },
    }
    try:
        atomic_write(_cache_path(shard_dir, year), json.dumps(payload, allow_nan=False))
    except (OSError, ValueError):
        # The cache only saves a re-read: the next restart reads the shards again.
        logger.debug("could not write the Wrapped bucket cache", exc_info=True)
        return False
    return True


def _year_shards(shard_dir: Path, year: int) -> list[Path]:
    """The shards that can hold a row of ``year``'s days, in name order.

    The year's own, and the neighbouring years' days a shard named in another zone can
    sit off by (``usage_rows._SHARD_DAY_MARGIN``); the folds keep rows by their own day.
    """
    if not shard_dir.is_dir():
        return []
    # Spelled, not computed: a date past year 1 or 9999 does not exist.
    # shortcut: "10000-01-02" sorts before "9999-...", so year 9999 reads no shard;
    # no real usage is dated there.
    first = f"{year - 1:04d}-12-{32 - _SHARD_DAY_MARGIN:02d}"
    last = f"{year + 1:04d}-01-{_SHARD_DAY_MARGIN:02d}"
    names = (f"{year - 1:04d}-12-*.jsonl", f"{year:04d}-*.jsonl", f"{year + 1:04d}-01-*.jsonl")
    return sorted(p for name in names for p in shard_dir.glob(name) if first <= p.stem <= last)


def _year_subtotals(shard_dir: Path, year: int) -> list[Subtotal]:
    """Every shard's buckets for ``year`` in file order, reading only changed shards."""
    paths = _year_shards(shard_dir, year)
    newest = paths[-1].name if paths else ""
    with _memo_lock:
        key = (str(shard_dir), year)
        memo = _memo.get(key)
        if memo is None:
            memo = _load_cache(shard_dir, year)
            _on_disk[key] = set(memo)
        kept: dict[str, tuple[Stamp, Subtotal]] = {}
        parts: list[Subtotal] = []
        past_changed = False
        for path in paths:
            try:
                st = path.stat()
            except OSError:
                continue
            stamp = (st.st_size, st.st_mtime_ns)
            hit = memo.get(path.name)
            if hit is not None and hit[0] == stamp:
                kept[path.name] = hit
                parts.append(hit[1])
                continue
            part, complete = _shard_subtotal(path)
            parts.append(part)
            if complete:
                kept[path.name] = (stamp, part)
                past_changed = past_changed or path.name != newest
        # The newest shard is still being written: it is never kept on disk.
        past = {n: v for n, v in kept.items() if n != newest}
        if (past_changed or past.keys() != _on_disk.get(key, set())) and _save_cache(
            shard_dir, year, past
        ):
            _on_disk[key] = set(past)
        _memo[key] = kept
    return parts


def _local_day(key: str, days: dict[str, str | None], zone: tzinfo | None) -> str | None:
    """A bucket's usage day in *zone*, the one in force now (memoised per fold)."""
    if key in days:
        return days[key]
    if key.startswith("N"):
        # The same conversion usage_store._parse_row_day gives a naive stamp.
        day: str | None = _usage._parse_row_day(key[1:], zone)
    else:
        try:
            moment = datetime.fromtimestamp(int(key), tz=timezone.utc)
            day = _usage.usage_day(moment, zone).isoformat()
        except (ValueError, OverflowError, OSError):
            day = None
    days[key] = day
    return day


def year_totals(year: int) -> dict[str, Any]:
    """The Wrapped totals for ``year``, from every shard filed under that year."""
    if year < BUCKETS_FROM_YEAR:
        return _rows_totals(year)
    try:
        return _bucket_totals(year)
    except Exception:  # noqa: BLE001 -- a fold that cannot finish answers from the rows
        logger.debug("folding the Wrapped buckets failed; reading the rows", exc_info=True)
        return _rows_totals(year)


def _fold_shard(
    part: Subtotal,
    shard: int,
    days: list[str | None],
    name_of: Any,
    channel_of: Any,
    session_of: Any,
    prefix: str,
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """One shard's contribution under the answers given, and the model pairs it read."""
    channels: dict[tuple[str, str], str] = _answers_of("channel", channel_of)
    sessions: dict[str, bool] = _answers_of("session", session_of)
    out: dict[str, Any] = {
        "turns": 0,
        "on": 0,
        "ms": 0.0,
        "cr": 0.0,
        "weeks": defaultdict(float),
        "models": {},
        "slots": defaultdict(set),
    }
    pairs: dict[tuple[str, str], None] = {}
    for day, groups in zip(days, part["buckets"].values()):
        if day is None or not day.startswith(prefix):
            continue
        for slot, agent, bg, raw_model, provider, n, ms, cr, first in groups:
            who = (slot, agent)
            channel = channels.get(who)
            if channel is None:
                channel = channel_of(slot, agent)
                channel = channels[who] = channel if channel != "unknown" else ""
            if bg or channel in HOUSEKEEPING_CHANNELS:
                continue
            out["turns"] += n
            if channel in ON_THEIR_OWN_CHANNELS:
                out["on"] += n
            if ms > 0:
                out["ms"] += ms
                out["weeks"][_week_of(day)] += ms
            out["cr"] += cr
            pair = (raw_model, provider)
            pairs[pair] = None
            model = name_of(pair)
            if model:
                seen = out["models"].get(model)
                if seen is None:
                    out["models"][model] = [n, (shard, first)]
                else:
                    seen[0] += n
                    seen[1] = min(seen[1], (shard, first))
            session = sessions.get(slot)
            if session is None:
                session = sessions[slot] = session_of(slot)
            if session:
                # A sub-agent run is a fragment of its parent chat, not a session.
                out["slots"][day].add(slot)
    return out, list(pairs)


#: One shard's last fold: ``(part, answers, pairs, names, contribution)``.
_Fold = tuple[Subtotal, tuple[Any, ...], list[tuple[str, str]], list[str], dict[str, Any]]
#: ``id(part) -> _Fold`` for the shards of the last ask. A fold is kept beside
#: every answer it depended on: the local day of each bucket under the zone in
#: force, the model name of each pair it read, and the two slot classifiers. In
#: memory only, and reused only while every one of those answers is the same on
#: this ask, so a zone, alias or rule change folds the shard again.
_folds: dict[int, _Fold] = {}


def _bucket_totals(year: int) -> dict[str, Any]:
    prefix = f"{year:04d}-"
    zone = _usage.usage_zone()
    day_of: dict[str, str | None] = {}
    # Derived from the raw inputs at every ask, as usage_series._row_from
    # derives them from each row.
    canon: dict[tuple[str, str], str] = {}
    canonicalize = model_registry.canonicalize_for_provider

    def name_of(pair: tuple[str, str]) -> str:
        name = canon.get(pair)
        if name is None:
            name = canon[pair] = canonicalize(*pair)
        return name

    shard_dir = _usage._token_usage_dir()
    _load_classes(shard_dir)
    channel_of = _usage.usage_channel_of
    session_of = _usage.is_session_slot
    duration_ms = 0.0
    credits = 0.0
    turns = 0
    on_their_own = 0
    model_turns: Counter[str] = Counter()
    model_first: dict[str, tuple[int, int]] = {}
    slots_by_day: dict[str, set[str]] = defaultdict(set)
    ms_by_week: dict[int, float] = defaultdict(float)
    folds: dict[int, _Fold] = {}
    for shard, part in enumerate(_year_subtotals(shard_dir, year)):
        days = [_local_day(key, day_of, zone) for key in part["buckets"]]
        answers = (shard, prefix, channel_of, session_of, days)
        last = _folds.get(id(part))
        if (
            last is not None
            and last[0] is part
            and last[1] == answers
            and [name_of(p) for p in last[2]] == last[3]
        ):
            pairs, got = last[2], last[4]
        else:
            got, pairs = _fold_shard(part, shard, days, name_of, channel_of, session_of, prefix)
        folds[id(part)] = (part, answers, pairs, [name_of(p) for p in pairs], got)
        turns += got["turns"]
        on_their_own += got["on"]
        duration_ms += got["ms"]
        credits += got["cr"]
        for week, ms in got["weeks"].items():
            ms_by_week[week] += ms
        for model, (n, rank) in got["models"].items():
            model_turns[model] += n
            if model not in model_first or rank < model_first[model]:
                model_first[model] = rank
        for day, slots in got["slots"].items():
            slots_by_day[day].update(slots)
    _folds.clear()
    _folds.update(folds)
    _save_classes(shard_dir)
    # Counted in the order the rows first named each model, as one pass over
    # the rows counts them, so most_common breaks a tie the same way.
    models: Counter[str] = Counter(
        {m: model_turns[m] for m in sorted(model_first, key=model_first.__getitem__)}
    )
    return _finish(
        year, turns, duration_ms, credits, on_their_own, models, slots_by_day, ms_by_week
    )


def _finish(
    year: int,
    turns: int,
    duration_ms: float,
    credits: float,
    on_their_own: int,
    models: Counter[str],
    slots_by_day: dict[str, set[str]],
    ms_by_week: dict[int, float],
) -> dict[str, Any]:
    sessions_by_day = {d: len(s) for d, s in slots_by_day.items()}
    busiest_day, busiest = max(
        sessions_by_day.items(), key=lambda kv: (kv[1], kv[0]), default=("", 0)
    )
    active_days = len(sessions_by_day)
    ranked = models.most_common(TOP_MODELS)
    rest = turns - sum(n for _, n in ranked)
    if rest > 0:
        # Fold unnamed turns and lower-ranked models into the client's Other bucket.
        ranked.append(("", rest))
    top: list[dict[str, Any]] = [{"model": m, "turns": n, "share": n / turns} for m, n in ranked]
    return {
        "year": year,
        "turns": turns,
        "hours": round(duration_ms / 3_600_000, 1),
        "credits": round(credits),
        "on_their_own": on_their_own,
        "on_their_own_share": on_their_own / turns if turns else 0.0,
        "models": top,
        "busiest_day": busiest_day,
        "busiest_sessions": busiest,
        "usual_sessions": round(sum(sessions_by_day.values()) / active_days) if active_days else 0,
        "weekly_hours": [round(ms_by_week.get(w, 0.0) / 3_600_000, 1) for w in range(WEEKS)],
    }


def _rows_totals(year: int) -> dict[str, Any]:
    """The totals from one pass over every row, caching nothing (years before buckets)."""
    duration_ms = 0.0
    credits = 0.0
    turns = 0
    on_their_own = 0
    models: Counter[str] = Counter()
    slots_by_day: dict[str, set[str]] = defaultdict(set)
    ms_by_week: dict[int, float] = defaultdict(float)
    zone = _usage.usage_zone()
    shard_dir = _usage._token_usage_dir()
    for path in _year_shards(shard_dir, year):
        try:
            with path.open("rb") as fh:
                for line in bounded_records(fh, path, label="usage"):
                    try:
                        obj = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(obj, dict):
                        continue
                    row = _row_from(obj, zone)
                    if row is None or not row.day.startswith(f"{year:04d}-"):
                        continue
                    if _is_housekeeping(obj, row.channel):
                        continue
                    turns += 1
                    ms = _credits_of(obj, "duration_ms")
                    if ms > 0:
                        duration_ms += ms
                        ms_by_week[_week_of(row.day)] += ms
                    credits += max(row.credits, 0.0)
                    if row.model:
                        models[row.model] += 1
                    # A sub-agent run is a fragment of its parent chat, not a session.
                    if _usage.is_session_slot(row.slot):
                        slots_by_day[row.day].add(row.slot)
                    if row.channel in ON_THEIR_OWN_CHANNELS:
                        on_their_own += 1
        except (OSError, UnicodeDecodeError):
            continue
    return _finish(
        year, turns, duration_ms, credits, on_their_own, models, slots_by_day, ms_by_week
    )


async def api_usage_wrapped(request: web.Request) -> web.Response:
    """GET /api/usage/wrapped?year=YYYY: one calendar year's Wrapped totals.

    ``year`` is required: a missing one, or one that is not four digits, is a
    400 with code ``invalid_year``. The totals are the whole
    install's usage with no slot filter, so an app token is answered 404 and
    the refusal is SEL-audited, as ``/api/usage/series`` does.
    """
    request_app = str(request.get("app", "") or "")
    if request_app:

        def _audit_denied() -> None:
            _sel_mod.sel().log_api_access(
                caller=request_app,
                operation="usage_wrapped",
                outcome="denied",
                source="app_isolation",
                error="dashboard-only endpoint",
            )

        await asyncio.to_thread(_audit_denied)
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    raw = request.query.get("year", "")
    # isdigit() also accepts non-ASCII digits such as "²", which int() rejects.
    if not (len(raw) == 4 and raw.isascii() and raw.isdigit()):
        return web.json_response(
            {"error": "year must be four digits", "code": "invalid_year"}, status=400
        )
    year = int(raw)
    return web.json_response(await asyncio.to_thread(year_totals, year))
