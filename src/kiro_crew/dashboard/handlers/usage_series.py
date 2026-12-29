"""Stacked spend-over-time series for the Usage tab's area chart.

``GET /api/usage/series`` answers one question the per-day totals cannot:
*what is today's spend made of, and how did that composition drift?* The
reply is a dense day axis plus one zero-filled series per bucket of a chosen
dimension, shaped so the browser can stack the series directly (and, for the
cumulative view, run a prefix sum over each one). Rows come from the same
per-turn shards every other usage reader scans
(``<data home>/usage/tokens/YYYY-MM-DD.jsonl``), admitted by the same row
guard: a ``tokens`` row with a parseable local day.

Dimensions (``by``): ``channel`` (where the session came from: ``dashboard``,
``bot``, ``cron``, ``background``, ``telegram`` …), ``agent``, ``model``, and
``cohort`` — the ISO week in which the row's session was first seen inside the
window, keyed by that week's Monday. Cohort is the one dimension that is a
property of the session rather than of the row, so it is assigned in a second
pass once every row's session is known. A session that started before the
window counts from its first row inside it; the shards it started in have been
retired, so there is nothing to read a truer answer from, and the chart labels
its oldest cohort layer as sessions "started by" a date rather than a week of
starts.

The channel is derived from the row's session key with
:func:`~kiro_crew.usage_rows.usage_channel_of` (the
telemetry label, except that a Bot's own chat and the workers it opened read
``bot``), never read from the row's own ``surface`` field — the same rule, for
the same reason, as the Spend panel's ``cost_breakdown``: historical rows can carry a wrong but non-empty
``surface`` (``dashboard`` for a Telegram turn), and the row schema has no
writer marker that would tell such a row from a trustworthy one. The key is
authoritative, and it also keeps the layer set closed (one label per channel,
not one per background job), so this chart and that table bucket spend by the
same vocabulary.

The value stacked is the row's ``credits`` by default, the unit the kiro-cli
backend (and its KAS relay) bills in. A harness that bills in dollars (Claude
Code) writes rows with zero credits and a dollar ``cost``, so ``metric=cost``
stacks that instead. The Usage tab asks for credits when the configured default
harness (``agent.acp_backend``) reports credits (``api/acpBackend.ts``) and for
cost otherwise; turns a crew member ran on a different harness
(``agent.member_acp_backend``) still land in the same store and count
whatever they recorded in the metric shown.

Bucketing is top-N by total over the window, with the remainder folded into
one ``other`` series so a dimension with hundreds of distinct values (agents,
session cohorts on a busy install) still renders as a legible stack. A row
whose dimension value is empty or absent — a row with no session key, a row
that predates ``agent``, a turn whose surface never set a model — lands in an
explicit ``unattributed`` series rather than being guessed at or dropped:
dropping it would make the stack's top edge disagree with the Daily History
credits for the same day. Series are returned in stack order, bottom first:
value dimensions largest-first, cohorts oldest-first, then ``other``, then
``unattributed``.

The rows, and the report ``kirocrew usage`` prints from them, come from
:mod:`kiro_crew.usage_rows`: the shard walk, the row parser and the bounded, cached
scan live there, outside the handlers package, so the CLI reads them without loading
it. :func:`load_rows` here reads them through the usage facade's shard lister, so the
chart follows the facade's ``_TOKEN_USAGE_DIR`` override and clock. When the row cap
trips, the payload says so (``truncated``, ``dropped_rows``, and ``complete_from``:
the first day every row of which was kept) instead of presenting a shortened window as
the whole one.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from aiohttp import web

from kiro_crew import sel as _sel_mod
from kiro_crew import usage_rows as _rows
from kiro_crew.dashboard.handlers import usage as _usage
from kiro_crew.usage_rows import (  # noqa: F401 - sibling handlers read the row helpers here
    _ROW_FIELDS,
    UNATTRIBUTED_KEY,
    WINDOW_DAYS,
    _add,
    _credits_of,
    _day_axis,
    _report_cell,
    _round,
    _Row,
    _Scan,
    _shard_rows,
    _str_field,
    _sum,
    usage_day,
    usage_zone,
)

#: Dimensions a caller may stack by. Everything but ``cohort`` is a row field.
SERIES_DIMENSIONS: tuple[str, ...] = ("channel", "agent", "model", "cohort")
DEFAULT_DIMENSION = "channel"
#: What a caller may stack: a row's ``credits`` (kiro-cli and KAS bill in them)
#: or its dollar ``cost`` (a harness that bills in dollars, such as Claude Code).
SERIES_METRICS: tuple[str, ...] = ("credits", "cost")
DEFAULT_METRIC = "credits"
#: Buckets kept apart before the rest folds into ``other``. Matches the number
#: of distinguishable hues the dashboard's session palette generates, so the
#: chart never needs more colours than the theme can give it.
TOP_BUCKETS = 7
#: The series that folds every bucket past the top ones. Reserved like
#: ``usage_rows.UNATTRIBUTED_KEY``: no real channel, agent, model or week date can
#: collide with it (dimension values are free text but a user-facing name wrapped in
#: double underscores is not one anyone writes).
OTHER_KEY = "__other__"


def _row_from(obj: dict[str, Any], zone: tzinfo | None) -> _Row | None:
    """The admitted row *obj* holds, its channel from the usage facade's ``usage_channel_of``.

    :func:`kiro_crew.usage_rows._row_from` with the facade's classifier, read on each
    call, so a patch of it through the facade reaches every row the chart and the
    Wrapped card read. The row's day is cut in *zone* (:func:`usage_zone`).
    """
    return _rows._row_from(obj, _usage.usage_channel_of, zone)


def load_rows() -> _Scan:
    """Every retained row in the window, through the usage facade's lister and classifier.

    :func:`kiro_crew.usage_rows.load_rows` over ``usage._shards_in_window`` and
    ``usage.usage_channel_of``, so a patch of the lister, of its directory, of its
    clock or of the classifier through the facade reaches the chart. The scan and its
    cache are ``usage_rows``'s.
    """
    return _rows.load_rows(_usage._shards_in_window, _usage.usage_channel_of)


def _week_monday(ts: float, zone: tzinfo | None) -> str:
    """The Monday of the ISO week containing the usage day of ``ts`` in *zone*."""
    day = usage_day(datetime.fromtimestamp(ts), zone)
    return (day - timedelta(days=day.isoweekday() - 1)).isoformat()


def _cohort_of_slot(rows: list[_Row]) -> dict[str, str]:
    """Each session's cohort: the ISO week of its first row inside the window."""
    zone = usage_zone()
    first_seen: dict[str, float] = {}
    for row in rows:
        if not row.slot:
            continue
        seen = first_seen.get(row.slot)
        if seen is None or row.ts < seen:
            first_seen[row.slot] = row.ts
    return {slot: _week_monday(ts, zone) for slot, ts in first_seen.items()}


def _bucket_key(row: _Row, by: str, cohorts: dict[str, str]) -> str:
    if by == "cohort":
        return cohorts.get(row.slot, "") if row.slot else ""
    return getattr(row, _ROW_FIELDS[by])


def build_series(
    rows: list[_Row],
    *,
    by: str = DEFAULT_DIMENSION,
    metric: str = DEFAULT_METRIC,
    days: int = WINDOW_DAYS,
    top: int = TOP_BUCKETS,
    dropped: int = 0,
    complete_from: str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Aggregate ``rows`` into the stacked-series payload. Pure; see the module doc.

    ``metric`` picks the value stacked: each row's ``credits`` or its dollar
    ``cost``. ``dropped`` is how many admitted rows the retention cap refused and
    ``complete_from`` the first day it left whole; both pass through as the
    payload's truncation disclosure.
    """
    today = today or usage_day(datetime.now(), usage_zone())
    dates = _day_axis(days, today)
    index = {d: i for i, d in enumerate(dates)}
    window_rows = [r for r in rows if r.day in index]
    cohorts = _cohort_of_slot(window_rows) if by == "cohort" else {}

    per_bucket: dict[str, list[float]] = {}
    unattributed = [0.0] * days
    for row in window_rows:
        value = row.cost if metric == "cost" else row.credits
        if value == 0.0:
            continue
        key = _bucket_key(row, by, cohorts)
        target = unattributed if not key else per_bucket.setdefault(key, [0.0] * days)
        target[index[row.day]] = _add(target[index[row.day]], value)

    ranked = sorted(per_bucket.items(), key=lambda kv: (-_sum(kv[1]), kv[0]))
    kept, folded = ranked[:top], ranked[top:]
    if by == "cohort":
        kept.sort(key=lambda kv: kv[0])

    series: list[dict[str, Any]] = [
        {
            "key": key,
            "kind": "bucket",
            "values": [_round(v) for v in values],
            "total": _round(_sum(values)),
        }
        for key, values in kept
    ]
    if folded:
        other = [0.0] * days
        for _key, values in folded:
            for i, v in enumerate(values):
                other[i] = _add(other[i], v)
        series.append(
            {
                "key": OTHER_KEY,
                "kind": "other",
                "values": [_round(v) for v in other],
                "total": _round(_sum(other)),
                "members": len(folded),
            }
        )
    if any(unattributed):
        series.append(
            {
                "key": UNATTRIBUTED_KEY,
                "kind": "unattributed",
                "values": [_round(v) for v in unattributed],
                "total": _round(_sum(unattributed)),
            }
        )
    return {
        "dates": dates,
        "metric": metric,
        "series": series,
        "total": _round(_sum(s["total"] for s in series)),
        "truncated": dropped > 0,
        "dropped_rows": dropped,
        "complete_from": complete_from if dropped else None,
    }


def _query_choice(
    request: web.Request, name: str, allowed: tuple[str, ...], default: str
) -> str | None:
    """The query value when it is one of ``allowed``; the default when absent; ``None`` otherwise."""
    raw = (request.query.get(name) or "").strip()
    if not raw:
        return default
    return raw if raw in allowed else None


async def api_usage_series(request: web.Request) -> web.Response:
    """GET /api/usage/series?by=channel|agent|model|cohort&metric=credits|cost.

    Dashboard-only: the payload is the whole install's spend with no slot
    filter, so an app token — scoped to its own rows on ``/api/usage/turns`` —
    is answered 404 here, indistinguishable from a route it was never granted,
    and the refusal is SEL-audited like every app-caller decision. An unknown
    ``by`` or ``metric`` is a 400, because silently substituting the default
    would render a chart of something other than what was asked for.
    """
    request_app = str(request.get("app", "") or "")
    if request_app:

        def _audit_denied() -> None:
            _sel_mod.sel().log_api_access(
                caller=request_app,
                operation="usage_series",
                outcome="denied",
                source="app_isolation",
                error="dashboard-only endpoint",
            )

        await asyncio.to_thread(_audit_denied)
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    by = _query_choice(request, "by", SERIES_DIMENSIONS, DEFAULT_DIMENSION)
    if by is None:
        return web.json_response(
            {
                "error": f"by must be one of {', '.join(SERIES_DIMENSIONS)}",
                "code": "invalid_dimension",
            },
            status=400,
        )
    metric = _query_choice(request, "metric", SERIES_METRICS, DEFAULT_METRIC)
    if metric is None:
        return web.json_response(
            {
                "error": f"metric must be one of {', '.join(SERIES_METRICS)}",
                "code": "invalid_metric",
            },
            status=400,
        )
    scan = await asyncio.to_thread(load_rows)
    return web.json_response(
        build_series(
            scan.rows,
            by=by,
            metric=metric,
            dropped=scan.dropped,
            complete_from=scan.complete_from,
        )
    )
