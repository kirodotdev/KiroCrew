"""A session's spend: the key a slot's spend is filed under, the per-slot spend the
Sessions table and Spend tab read, the per-day credits, and one slot's per-turn usage.

An owner of :mod:`kiro_crew.dashboard.handlers.usage`: callers and tests import and
patch these names through that facade, which mirrors a patch into every module of the
family that holds the name.
"""

from __future__ import annotations

import json
import math
import re
import time
from typing import Any

from kiro_crew import usage_rows as _usage_rows
from kiro_crew.dashboard.handlers.usage_store import (
    _SESSIONS_HISTORY_DAYS,
    SPEND_WINDOW_DAYS,
    _parse_row_day,
    _parse_row_ts,
    _shards_in_window,
    is_session_slot,
    usage_zone,
)
from kiro_crew.jsonl_util import bounded_records

# Bare dashboard slot key: chat-<seq>-<epoch>. The shard's ``slot`` field uses
# this shape (without a ``dashboard:`` prefix), while the session manager keys
# are ``dashboard:chat-<seq>-<epoch>``. Normalization aligns them.
_BARE_CHAT_SLOT_RE = re.compile(r"^chat-\d+-\d+$")


# ── per-slot spend (shared by the Sessions table and Spend tab) ────────────


def spend_key_for_slot(slot: str) -> str:
    """The key a slot's spend is filed under in :func:`slot_spend`'s result.

    One owner for this rule. Shards record a bare dashboard slot key
    (``chat-69-1785905004``) while sessions are addressed as
    ``dashboard:chat-69-…``; a caller that re-derived the prefix would be a second
    owner, and a second owner of an identity rule is exactly how the spend join
    and the session list drifted apart before.
    """
    return f"dashboard:{slot}" if _BARE_CHAT_SLOT_RE.fullmatch(slot) else slot


_SLOT_SPEND_CACHE: dict[str, dict[str, float]] = {}


_SLOT_SPEND_CACHE_SIG: tuple[object, ...] = ()


_SLOT_SPEND_CACHE_AT: float = 0.0


# The shard signature alone cannot key this cache. The result also depends on
# ``cutoff = now - days*86400``, which moves continuously, so on an idle machine
# (no shard write) a row that ages PAST the cutoff would keep being counted
# until some shard changed -- up to a day, since ``_shards_in_window`` only
# re-picks the shard set when the date rolls. A short TTL bounds that drift to
# seconds against a 7-day window while still sparing the 5s poll a re-read.
_SLOT_SPEND_TTL_S = 60.0


def slot_spend(days: int = SPEND_WINDOW_DAYS) -> dict[str, dict[str, float]]:
    """Per-session spend over the last *days*: ``{session_key: {"credits", "turns"}}``.

    This is the ONE aggregation path that both the Sessions table and the Spend
    tab's per-conversation view must go through. It uses the same per-row
    ``ts_epoch`` cutoff as :func:`cost_breakdown`, so a row inside the boundary
    shard but older than the cutoff is NOT counted; and it normalizes bare
    dashboard slot keys (``chat-69-1785905004``) to the full session key form
    (``dashboard:chat-69-1785905004``) so a direct lookup by session key works.

    Cached against shard size + mtime AND a short TTL, so polling every few
    seconds does not re-read the window while the moving cutoff still takes
    effect. Safe to call from a thread (the offloaded sampling thread in
    session_memory).
    """
    global _SLOT_SPEND_CACHE, _SLOT_SPEND_CACHE_SIG, _SLOT_SPEND_CACHE_AT

    now = time.time()
    paths = _shards_in_window(days)
    sig: tuple[object, ...] = tuple(
        (str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in paths if p.exists()
    )
    if (
        sig == _SLOT_SPEND_CACHE_SIG
        and _SLOT_SPEND_CACHE_SIG
        and now - _SLOT_SPEND_CACHE_AT < _SLOT_SPEND_TTL_S
    ):
        return _SLOT_SPEND_CACHE

    cutoff = now - (days * 86400)
    out: dict[str, dict[str, float]] = {}

    for path in paths:
        try:
            with path.open("rb") as fh:
                for line in bounded_records(fh, path, label="usage"):
                    try:
                        obj = json.loads(line)
                    except (ValueError, RecursionError):  # past the nesting limit
                        continue
                    if not isinstance(obj, dict) or obj.get("_type") != "tokens":
                        continue
                    # Per-row timestamp cutoff: the shard file date is a coarse
                    # filter (a shard can span midnight), so rows older than the
                    # cutoff must still be excluded individually.
                    ts_epoch = _parse_row_ts(str(obj.get("ts") or ""))
                    if ts_epoch is None or ts_epoch < cutoff:
                        continue
                    slot = str(obj.get("slot") or "")
                    if not slot or not is_session_slot(slot):
                        continue
                    credits = _finite_number(obj.get("credits"))
                    if credits is None:
                        continue
                    # Normalize bare dashboard keys to the full session-key form.
                    key = spend_key_for_slot(slot)
                    cur = out.setdefault(key, {"credits": 0.0, "turns": 0.0})
                    cur["credits"] += float(credits)
                    cur["turns"] += 1
        except (OSError, UnicodeDecodeError):
            continue

    _SLOT_SPEND_CACHE, _SLOT_SPEND_CACHE_SIG = out, sig
    _SLOT_SPEND_CACHE_AT = now
    return out


def _finite_number(raw: object) -> float | None:
    """*raw* as a finite float, or ``None`` for a bool, a non-number or a non-finite value.

    ``float`` comes before the finite test, because ``math.isfinite`` on an int
    wider than a double raises rather than answers.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


#: The per-turn spend fields :func:`daily_spend` sums: credits, and the dollar
#: ``cost`` a dollar-billed harness reports.
_DAILY_SPEND_FIELDS: tuple[str, ...] = ("credits", "cost")


def daily_spend(days: int = _SESSIONS_HISTORY_DAYS) -> dict[str, dict[str, float]]:
    """Credits and dollar cost spent per usage day (:func:`usage_zone`) over the last *days*.

    ``{"YYYY-MM-DD": {"credits": ..., "cost": ...}}``. A day is present when it
    has at least one counted row, and each field is present when at least one of
    that day's rows carries a finite number for it. Rows are admitted by the same
    tests :func:`slot_spend` applies (a ``tokens`` row, inside the per-row epoch
    cutoff) and keyed by :func:`_parse_row_day`, the day in :func:`usage_zone` the
    shard partition itself uses. There is deliberately NO slot filter: every turn the backend
    billed counts, background slots included, so a day's figure is the day's
    whole spend rather than only its conversations.

    A row whose addition would push a day's total past the finite range is
    dropped from that field, so the payload can never carry ``Infinity``.
    """
    cutoff = time.time() - (days * 86400)
    zone = usage_zone()
    out: dict[str, dict[str, float]] = {}
    for path in _shards_in_window(days):
        try:
            with path.open("rb") as fh:
                for line in bounded_records(fh, path, label="usage"):
                    try:
                        obj = json.loads(line)
                    except (ValueError, RecursionError):  # past the nesting limit
                        continue
                    if not isinstance(obj, dict) or obj.get("_type") != "tokens":
                        continue
                    ts_raw = obj.get("ts")
                    ts_epoch = _parse_row_ts(str(ts_raw or ""))
                    if ts_epoch is None or ts_epoch < cutoff:
                        continue
                    values = {f: _finite_number(obj.get(f)) for f in _DAILY_SPEND_FIELDS}
                    if all(v is None for v in values.values()):
                        continue
                    day = _parse_row_day(ts_raw, zone)
                    if day is None:
                        continue
                    sums = out.setdefault(day, {})
                    for field, value in values.items():
                        if value is None:
                            continue
                        total = sums.get(field, 0.0) + value
                        if math.isfinite(total):
                            sums[field] = total
        except (OSError, UnicodeDecodeError):
            # Same policy as every other shard reader here: a corrupt or
            # unreadable shard costs its own rows, not the whole window.
            continue
    return {day: sums for day, sums in out.items() if sums}


def daily_credits(days: int = _SESSIONS_HISTORY_DAYS) -> dict[str, float]:
    """Credits spent per usage day (:func:`usage_zone`) over the last *days*.

    ``{"YYYY-MM-DD": credits}`` for every day that has at least one row with a
    finite numeric ``credits``: the ``credits`` half of :func:`daily_spend`.
    """
    return {day: sums["credits"] for day, sums in daily_spend(days).items() if "credits" in sums}


#: The numeric per-turn fields of a usage-turns row, owned by
#: :data:`kiro_crew.usage_rows.TURN_USAGE_FIELDS` and bound here for the usage facade.
TURN_USAGE_FIELDS: tuple[str, ...] = _usage_rows.TURN_USAGE_FIELDS


def slot_turn_usage(
    slot: str,
    days: float = SPEND_WINDOW_DAYS,
    *,
    app: str | None = None,
    until: float | None = None,
) -> list[dict[str, Any]]:
    """Per-turn usage rows for ONE session, oldest first.

    :func:`kiro_crew.usage_rows.slot_turn_rows` over this store's shards
    (:func:`_shards_in_window`, which honours the ``_TOKEN_USAGE_DIR`` override) at this
    module's clock, so a patch of either through the usage facade moves the window.
    """
    return _usage_rows.slot_turn_rows(
        slot, days, app=app, until=until, list_shards=_shards_in_window, now=time.time()
    )
