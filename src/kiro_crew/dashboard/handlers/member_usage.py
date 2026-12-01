"""``GET /api/members/{slug}/usage?member=<name>&days=<1|7|30>`` — the Goals tab's Usage section.

What a Bot used over a period, summed from the per-turn usage rows
(``<data home>/usage/tokens``) of two kinds of session: the Bot's own thread slot
(its typed turns, and its heartbeat and check-in wakes, which run there) and the
worker sessions bound to the items of that slot's ``workstreams`` fold. Only rows at
or after the thread binding's ``created_ts`` count, so a memory-store change (a new
slot, a rewritten binding) starts the count again.

Each figure follows the Daily History rule (``usage_series._report_cell``): a figure
nothing measured is ``None`` (the page reads "Not reported"), never ``0``. Worker
session keys are read from the fold STATE, never from its render, and never leave
this module.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from typing import Any

from aiohttp import web

from kiro_crew import members as members_mod
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers.member_goals import _deny, _owner_member
from kiro_crew.dashboard.handlers.usage import (
    SPEND_WINDOW_DAYS,
    _parse_row_ts,
    _shards_in_window,
    _usage_number,
)
from kiro_crew.dashboard.handlers.usage_series import _add, _report_cell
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


def _sum_rows(slots: set[str], since: float, days: int) -> dict[str, float]:
    """The period sums of the token rows whose slot is in *slots*. FILE I/O."""
    sums = dict.fromkeys(_SUMMED, 0.0)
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
                    if members_mod._slot_part(str(row.get("slot") or "")) not in slots:
                        continue
                    ts = _parse_row_ts(str(row.get("ts") or ""))
                    if ts is None or ts < since:
                        continue
                    for name, field in _SUMMED.items():
                        value = _usage_number(row.get(field))
                        if value is not None and value > 0:
                            sums[name] = _add(sums[name], value)
        except (OSError, UnicodeDecodeError):
            continue
    return sums


def usage_figures(sums: dict[str, float]) -> dict[str, Any]:
    """The answer's figures from the period sums; ``None`` is "Not reported"."""
    cell = _report_cell("", [sums["credits"], sums["cost"], 0, 0])
    counts = {name: int(sums[name]) or None for name in _SUMMED if name not in cell}
    return {"credits": cell["credits"], "cost": cell["cost"], **counts}


def read_usage(cfg: KiroCrewConfig, slug: str, member: str, days: int) -> dict[str, Any] | None:
    """The Usage section's answer, or ``None`` when there is none to show. FILE I/O.

    ``None`` when the thread binding does not name this Bot and this slot (the
    ``_read_work_spend`` rule) or anything cannot be read. A fold with no warm
    cell reads ``pending`` and asks one background prime, as Credits used does.
    """
    from kiro_crew.crew_log import projection, slot_prime
    from kiro_crew.crew_log.projection_catalogue import WORKSTREAMS_FOLD_NAME
    from kiro_crew.crew_log.projection_workstreams import _workstreams_bound_tasks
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
        since = max(_period_start(days, time.time()), bound_at)
        sums = _sum_rows(slots, since, days)
        return {"status": "reported", "partial": _partial(state), **usage_figures(sums)}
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
