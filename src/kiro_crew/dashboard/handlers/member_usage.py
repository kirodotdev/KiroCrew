"""``GET /api/members/{slug}/usage?member=<name>&days=<1|7|30>`` — the Bot's Usage card.

What a Bot used over a period, summed from the per-turn usage rows
(``<data home>/usage/tokens``) of three kinds of session: the Bot's own thread slot
(its typed turns, and its heartbeat and check-in wakes, which run there), the
worker sessions bound to the items of that slot's ``workstreams`` fold, and the
runs of the scheduled jobs bound to the Bot's ``member_id`` (a ``cron:<id>`` key, or
a reply typed in a tab linked to one, by the row's ``transcript``). Only rows at
or after the thread binding's ``created_ts`` count, so a memory-store change (a new
slot, a rewritten binding) starts the count again.

Each figure follows the Daily History rule (``usage_series._report_cell``): a figure
nothing measured is ``None`` (the page reads "Not reported"), never ``0``. The same
rows are also summed per model, keyed by the canonical id the usage series uses, and
per gateway-local calendar date of the row's ``ts``. Worker
session keys are read from the fold STATE, never from its render, and neither they
nor job ids leave this module.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

from aiohttp import web

from kiro_crew import members as members_mod
from kiro_crew import model_registry
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers.member_goals import _deny, _owner_member
from kiro_crew.dashboard.handlers.usage import (
    SPEND_WINDOW_DAYS,
    _parse_row_day,
    _parse_row_ts,
    _shards_in_window,
    _usage_number,
)
from kiro_crew.dashboard.handlers.usage_series import _add, _day_axis, _report_cell, _str_field
from kiro_crew.jsonl_util import bounded_records

logger = logging.getLogger(__name__)

#: The periods the section offers, in days; 1 is "Today", since local midnight.
USAGE_PERIODS = (1, 7, 30)

#: Row fields summed, by the name each figure has in the answer.
_SUMMED = {
    "credits": "credits",
    "cost": "cost",
    "model_calls": "turns",
    "input_tokens": "input",
    "output_tokens": "output",
}


def _period_start(days: int, now: float) -> float:
    """The epoch the period starts at: local midnight for Today, else *days* back."""
    if days == 1:
        # Naive, so ``timestamp`` takes midnight's own offset on a DST-change day.
        midnight = datetime.fromtimestamp(now)
        return midnight.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return now - days * 86400


def _partial(state: dict[str, Any]) -> bool:
    """Whether the fold dropped boards, units or tasks, so a worker may be missing."""
    if any(isinstance(state.get(k), int) and state[k] > 0 for k in ("omitted", "units_omitted")):
        return True
    boards = state.get("boards")
    return any(
        isinstance(board, dict)
        and isinstance(board.get("tasks_omitted"), int)
        and board["tasks_omitted"] > 0
        for board in (boards.values() if isinstance(boards, dict) else ())
    )


def _sum_rows(
    slots: set[str], jobs: set[str], since: float, days: int
) -> tuple[
    dict[str, float], dict[str, dict[str, float]], dict[str, dict[str, float]], float | None
]:
    """The period sums of the token rows whose slot is in *slots* or that ran *jobs*,
    the same rows' credits and cost per canonical model id and per local date, and
    the epoch of the newest of those rows (``None`` with none). FILE I/O.

    A job's row is keyed ``cron:<id>`` or ``cron:<id>:<run or agent>``, or is a reply
    whose ``transcript`` is such a key. A row matching several counts once. Newest
    is by the parsed epoch: a ``ts`` string carries a local offset that changes at
    a DST change, so comparing the strings can pick the older row.
    """
    exact = {f"cron:{job}" for job in jobs}
    prefixes = tuple(f"{key}:" for key in exact)

    def ran_a_job(key: str) -> bool:
        return key in exact or key.startswith(prefixes)

    sums = dict.fromkeys(_SUMMED, 0.0)
    by_model: dict[str, dict[str, float]] = {}
    by_day: dict[str, dict[str, float]] = {}
    newest: float | None = None
    for path in _shards_in_window(days):
        try:
            with path.open("rb") as fh:
                for line in bounded_records(fh, path, label="usage"):
                    try:
                        row = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(row, dict) or row.get("_type") != "tokens":
                        continue
                    slot = members_mod._slot_part(str(row.get("slot") or ""))
                    if not (
                        slot in slots
                        or ran_a_job(slot)
                        or ran_a_job(str(row.get("transcript") or ""))
                    ):
                        continue
                    stamp = str(row.get("ts") or "")
                    ts = _parse_row_ts(stamp)
                    if ts is None or ts < since:
                        continue
                    newest = ts if newest is None else max(newest, ts)
                    model = model_registry.canonicalize_for_provider(
                        _str_field(row, "model"), _str_field(row, "provider")
                    )
                    model_sums = by_model.setdefault(model, {"credits": 0.0, "cost": 0.0})
                    day = _parse_row_day(stamp) or ""
                    day_sums = by_day.setdefault(day, {"credits": 0.0, "cost": 0.0})
                    for name, field in _SUMMED.items():
                        value = _usage_number(row.get(field))
                        if value is not None and value > 0:
                            sums[name] = _add(sums[name], value)
                            for part in (model_sums, day_sums):
                                if name in part:
                                    part[name] = _add(part[name], value)
        except (OSError, UnicodeDecodeError):
            continue
    return sums, by_model, by_day, newest


def usage_figures(sums: dict[str, float]) -> dict[str, Any]:
    """The answer's figures from the period sums; ``None`` is "Not reported"."""
    cell = _report_cell("", [sums["credits"], sums["cost"], 0, 0])
    counts = {name: int(sums[name]) or None for name in _SUMMED if name not in cell}
    return {"credits": cell["credits"], "cost": cell["cost"], **counts}


def model_figures(by_model: dict[str, dict[str, float]]) -> list[dict[str, Any]]:
    """One ``{model, credits, cost}`` per model, each pair decided as the totals are.

    Credit models first by credits descending, then dollar-only ones (credits
    ``None``) by cost descending, then by id: credits and dollars never compare.
    """
    entries = []
    for model, sums in by_model.items():
        cell = _report_cell("", [sums["credits"], sums["cost"], 0, 0])
        entries.append({"model": model, "credits": cell["credits"], "cost": cell["cost"]})
    entries.sort(
        key=lambda e: (
            e["credits"] is None,
            -(e["cost"] if e["credits"] is None else e["credits"]),
            e["model"],
        )
    )
    return entries


def day_figures(
    by_day: dict[str, dict[str, float]], since: float, now: float
) -> list[dict[str, Any]]:
    """One ``{day, credits, cost}`` per local date from *since*'s through *now*'s,
    oldest first, a quiet date included; each pair decided as the totals are.
    A date after today (a row stamped after *now*) counts on today.
    """
    today = datetime.fromtimestamp(now).date()
    dates = (today - datetime.fromtimestamp(since).date()).days + 1
    key = today.isoformat()
    on_today = dict(by_day.get(key, {"credits": 0.0, "cost": 0.0}))
    for day, later in by_day.items():
        if day > key:
            for name in ("credits", "cost"):
                on_today[name] = _add(on_today[name], later[name])
    by_day = {**by_day, key: on_today}
    entries = []
    for day in _day_axis(dates, today):
        sums = by_day.get(day, {"credits": 0.0, "cost": 0.0})
        cell = _report_cell("", [sums["credits"], sums["cost"], 0, 0])
        entries.append({"day": day, "credits": cell["credits"], "cost": cell["cost"]})
    return entries


def read_usage(cfg: KiroCrewConfig, slug: str, member: str, days: int) -> dict[str, Any] | None:
    """The Usage section's answer, or ``None`` when there is none to show. FILE I/O.

    ``None`` when the thread binding does not name this Bot and this slot (the
    ``_read_work_spend`` rule) or anything cannot be read. A fold with no warm
    cell reads ``pending`` and asks one background prime, as Credits used does.
    ``partial`` when the fold dropped rows or the job store is present but unusable.
    ``last_used`` is the newest counted row's time as a UTC ISO string, ``None``
    when the period counts no row; ``models`` is :func:`model_figures`, ``[]`` then;
    ``by_day`` is :func:`day_figures`.
    """
    from kiro_crew.crew_log import projection, slot_prime
    from kiro_crew.crew_log.projection_catalogue import WORKSTREAMS_FOLD_NAME
    from kiro_crew.crew_log.projection_workstreams import _workstreams_bound_tasks
    from kiro_crew.cron_service.readers import member_job_ids_from_disk
    from kiro_crew.dashboard.handlers.members import _member_thread_slot

    try:
        slot, _store = _member_thread_slot(cfg, member, slug)
        binding = members_mod.read_dm_binding(slug)
        if binding is None or binding.get("member") != member or binding.get("slot_key") != slot:
            return None
        bound_at = _parse_row_ts(str(binding.get("created_ts") or ""))
        if bound_at is None:
            return None
        try:
            checkpoint, _revision = projection.read_slot_state(
                slot, WORKSTREAMS_FOLD_NAME, cold=False
            )
        except projection.SlotFoldNotReady:
            slot_prime.schedule(slot, WORKSTREAMS_FOLD_NAME, for_reader=True)
            return {"status": "pending"}
        state = checkpoint.state
        slots = {members_mod._slot_part(slot)}
        slots.update(members_mod._slot_part(key) for key in _workstreams_bound_tasks(state))
        jobs, jobs_read = member_job_ids_from_disk(cfg.agents[member].member_id)
        now = time.time()
        since = max(_period_start(days, now), bound_at)
        sums, by_model, by_day, newest = _sum_rows(slots, jobs, since, days)
        partial = _partial(state) or not jobs_read
        last_used = None if newest is None else datetime.fromtimestamp(newest, timezone.utc)
        return {
            "status": "reported",
            "partial": partial,
            **usage_figures(sums),
            "last_used": last_used and last_used.isoformat(),
            "models": model_figures(by_model),
            "by_day": day_figures(by_day, since, now),
        }
    except Exception:
        logger.debug("no usage for %r", slug, exc_info=True)
        return None


async def api_member_usage(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/usage?member=<name>&days=<1|7|30> — the Bot's usage.

    The goals GET's own owner-or-teammate gate; an app caller is refused.
    """
    who = await _owner_member(
        request, "members.goals.usage", request.query.get("member", ""), write=False
    )
    if isinstance(who, web.Response):
        return who
    slug, member, cfg = who
    raw = request.query.get("days", str(SPEND_WINDOW_DAYS))
    if raw not in {str(d) for d in USAGE_PERIODS}:
        return _deny(400, "invalid_days", "days is 1, 7 or 30")
    days = int(raw)
    usage = await asyncio.to_thread(read_usage, cfg, slug, member, days)
    return web.json_response({"slug": slug, "member": member, "days": days, "usage": usage})
