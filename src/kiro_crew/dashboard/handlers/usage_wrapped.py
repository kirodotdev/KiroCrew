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
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter, defaultdict
from datetime import date
from typing import Any

from aiohttp import web

from kiro_crew import sel as _sel_mod
from kiro_crew.dashboard.handlers import usage as _usage
from kiro_crew.dashboard.handlers.usage_series import _credits_of, _row_from
from kiro_crew.jsonl_util import bounded_records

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


def _week_of(day: str) -> int:
    """The calendar-week bucket of a ``YYYY-MM-DD`` day: ``(day of year - 1) // 7``."""
    return (date.fromisoformat(day).timetuple().tm_yday - 1) // 7


def _is_housekeeping(obj: dict[str, Any], channel: str) -> bool:
    surface = obj.get("surface")
    return channel in HOUSEKEEPING_CHANNELS or (
        isinstance(surface, str) and surface.startswith("bg:")
    )


def year_totals(year: int) -> dict[str, Any]:
    """The Wrapped totals for ``year``, from every shard filed under that year."""
    duration_ms = 0.0
    credits = 0.0
    turns = 0
    on_their_own = 0
    models: Counter[str] = Counter()
    slots_by_day: dict[str, set[str]] = defaultdict(set)
    ms_by_week: dict[int, float] = defaultdict(float)
    shard_dir = _usage._token_usage_dir()
    paths = sorted(shard_dir.glob(f"{year:04d}-*.jsonl")) if shard_dir.is_dir() else []
    for path in paths:
        try:
            with path.open("rb") as fh:
                for line in bounded_records(fh, path, label="usage"):
                    try:
                        obj = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(obj, dict):
                        continue
                    row = _row_from(obj)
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
