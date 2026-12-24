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
rows are also summed per model, keyed by the canonical id the usage series uses. Worker
session keys are read from the fold STATE, never from its render, and neither they
nor job ids leave this module.

The credits of the sub-agent runs those sessions start are a separate figure,
``subagent_credits``, beside the others and never in them: a sub-agent row counts
when its ``root_session_key`` (the session its run tree started from) is the thread
slot or a worker session. A row written before the rows carried that key counts for
no Bot.

A shard's rows are parsed once and kept, keyed by the shard's stat, so a repeat open
with nothing new parses no row, and after a new turn only the shard that grew is read
again (:func:`_shard_rows`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew import members as members_mod
from kiro_crew import model_registry
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers.member_goals import _deny, _owner_member
from kiro_crew.dashboard.handlers.usage import (
    SPEND_WINDOW_DAYS,
    _parse_row_ts,
    _shards_in_window,
    _usage_number,
    usage_zone,
)
from kiro_crew.dashboard.handlers.usage_series import _add, _report_cell, _round, _str_field
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.usage_rows import MAX_FIELD_CHARS, MAX_ROWS

logger = logging.getLogger(__name__)

#: The periods the section offers, in days; 1 is "Today", since midnight in the usage
#: zone (the configured ``timezone``, else the machine's).
USAGE_PERIODS = (1, 7, 30)

#: Row fields summed, by the name each figure has in the answer.
_SUMMED = {
    "credits": "credits",
    "cost": "cost",
    "model_calls": "turns",
    "input_tokens": "input",
    "output_tokens": "output",
}


#: ``path -> (stat key, rows)``: each usage shard's ``tokens`` rows, reduced to what
#: :func:`_sum_rows` reads. A shard only grows, so a changed stat reads it whole again.
#: Bounded: only shards of the longest period are kept, at most :data:`MAX_ROWS` rows
#: in all. A shard that does not fit, has a field longer than :data:`MAX_FIELD_CHARS`,
#: a number past :data:`_MAX_KEPT_NUMBER` or could not be read to its end is read on
#: each request instead, as before, and its rows are summed as they are read.
_SHARD_ROWS: dict[str, tuple[tuple[int, int, int], tuple[tuple[Any, ...], ...]]] = {}
_SHARD_ROWS_LOCK = threading.Lock()
#: Largest number a kept row holds: an int has no size of its own, so a shard with a
#: larger one is read on each request rather than kept.
_MAX_KEPT_NUMBER = 10**18


def _read_shard(path: Path, read: list[bool]) -> Iterator[tuple[Any, ...]]:
    """*path*'s ``tokens`` rows as ``(slot, transcript, root, ts, model, provider,
    values)``, one at a time. FILE I/O.

    *root* is the row's ``root_session_key``, ``""`` with none; it and *slot* are
    without the layer prefix. *values* are the :data:`_SUMMED` fields in order. A row
    with no parseable ``ts`` never counts and is left out. A read error ends the
    rows, as :func:`_sum_rows` counted the ones before it, and sets ``read[0]`` to
    False.
    """
    try:
        with path.open("rb") as fh:
            for line in bounded_records(fh, path, label="usage"):
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(row, dict) or row.get("_type") != "tokens":
                    continue
                ts = _parse_row_ts(str(row.get("ts") or ""))
                if ts is None:
                    continue
                yield (
                    members_mod._slot_part(str(row.get("slot") or "")),
                    str(row.get("transcript") or ""),
                    members_mod._slot_part(str(row.get("root_session_key") or "")),
                    ts,
                    _str_field(row, "model"),
                    _str_field(row, "provider"),
                    tuple(_usage_number(row.get(field)) for field in _SUMMED.values()),
                )
    except (OSError, UnicodeDecodeError):
        read[0] = False


def _fits(row: tuple[Any, ...]) -> bool:
    """Whether a row is within the bounds a kept row holds."""
    slot, transcript, root, _ts, _model, _provider, values = row
    return (
        len(slot) <= MAX_FIELD_CHARS
        and len(transcript) <= MAX_FIELD_CHARS
        and len(root) <= MAX_FIELD_CHARS
        and all(v is None or abs(v) <= _MAX_KEPT_NUMBER for v in values)
    )


def _shard_rows(path: Path, window: set[str]) -> Iterator[tuple[Any, ...]]:
    """*path*'s rows (:func:`_read_shard`), from :data:`_SHARD_ROWS` when its stat is
    unchanged, else as they are read. *window* is the paths of the longest period's
    shards. FILE I/O.

    Read rows are also gathered to be kept, until one does not fit or the gathered
    rows pass the room left in :data:`MAX_ROWS`; from then on nothing is gathered.
    """
    try:
        st = path.stat()
    except OSError:
        return
    key = (st.st_ino, st.st_size, st.st_mtime_ns)
    name = str(path)
    with _SHARD_ROWS_LOCK:
        held = _SHARD_ROWS.get(name)
        room = MAX_ROWS - sum(len(e[1]) for n, e in _SHARD_ROWS.items() if n != name)
    if held is not None and held[0] == key:
        yield from held[1]
        return
    gathered: list[tuple[Any, ...]] | None = [] if name in window else None
    seen: dict[str, str] = {}
    read = [True]
    for row in _read_shard(path, read):
        yield row
        if gathered is None:
            continue
        if len(gathered) >= room or not _fits(row):
            gathered, seen = None, {}
            continue
        slot, transcript, root, *rest = row
        gathered.append(
            (
                seen.setdefault(slot, slot),
                seen.setdefault(transcript, transcript),
                seen.setdefault(root, root),
                *rest,
            )
        )
    with _SHARD_ROWS_LOCK:
        for old in [n for n in _SHARD_ROWS if n == name or n not in window]:
            del _SHARD_ROWS[old]
        kept = sum(len(entry[1]) for entry in _SHARD_ROWS.values())
        if gathered is not None and read[0] and kept + len(gathered) <= MAX_ROWS:
            _SHARD_ROWS[name] = (key, tuple(gathered))


def _period_start(days: int, now: float) -> float:
    """The epoch the period starts at: midnight for Today, else *days* back.

    Today's midnight is the usage zone's (:func:`usage_zone`), the day the Daily History
    files the same rows under."""
    if days == 1:
        # Naive with no zone set, and a zone-aware wall time otherwise, so ``timestamp``
        # takes midnight's own offset on a DST-change day; fold 0 is a repeated
        # midnight's first.
        midnight = datetime.fromtimestamp(now, usage_zone())
        return midnight.replace(hour=0, minute=0, second=0, microsecond=0, fold=0).timestamp()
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


def _started_by(root: str, slots: set[str]) -> bool:
    """Whether a row whose ``root_session_key`` is *root* (:func:`_read_shard`) is a
    sub-agent's whose run tree started in one of *slots*.

    The writer stamps ``root_session_key`` on a sub-agent row only, so a nested run
    names the top session, never the run that spawned it. A row with no stamp, or
    one stamped with a session that is not in *slots*, is not the Bot's.
    """
    return bool(root) and root in slots


def _sum_rows(
    slots: set[str], jobs: set[str], since: float, days: int
) -> tuple[dict[str, float], dict[str, dict[str, float]], float | None, float]:
    """The period sums of the token rows whose slot is in *slots* or that ran *jobs*,
    the same rows' credits and cost per canonical model id, the epoch of the
    newest of those rows (``None`` with none), and the credits of the sub-agent
    rows started in *slots* (:func:`_started_by`), which no other figure counts.
    FILE I/O.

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
    newest: float | None = None
    subagent_sum = 0.0
    window = {str(path) for path in _shards_in_window(max(USAGE_PERIODS))}
    for path in _shards_in_window(days):
        for slot, transcript, root, ts, model, provider, values in _shard_rows(path, window):
            own = slot in slots or ran_a_job(slot) or ran_a_job(transcript)
            if not own and not _started_by(root, slots):
                continue
            if ts < since:
                continue
            if not own:
                credits = dict(zip(_SUMMED, values))["credits"]
                if credits is not None and credits > 0:
                    subagent_sum = _add(subagent_sum, credits)
                continue
            newest = ts if newest is None else max(newest, ts)
            model = model_registry.canonicalize_for_provider(model, provider)
            model_sums = by_model.setdefault(model, {"credits": 0.0, "cost": 0.0})
            for name, value in zip(_SUMMED, values):
                if value is not None and value > 0:
                    sums[name] = _add(sums[name], value)
                    if name in model_sums:
                        model_sums[name] = _add(model_sums[name], value)
    return sums, by_model, newest, subagent_sum


def usage_figures(sums: dict[str, float]) -> dict[str, Any]:
    """The answer's figures from the period sums; ``None`` is "Not reported"."""
    cell = _report_cell("", [sums["credits"], sums["cost"], 0, 0])
    counts = {name: int(sums[name]) or None for name in _SUMMED if name not in cell}
    return {"credits": cell["credits"], "cost": cell["cost"], **counts}


def subagent_credits(credits: float) -> float | None:
    """The credits the Bot's sub-agent runs spent, when a counted row reported some.

    ``None`` (the card shows no row) unless a counted stamped row reported a
    positive credit charge: a zero row can be a run that ended with no usage
    event, which measured nothing, and dollar-only billing has no credits.
    """
    return _round(credits) if credits > 0 else None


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


def read_usage(cfg: KiroCrewConfig, slug: str, member: str, days: int) -> dict[str, Any] | None:
    """The Usage section's answer, or ``None`` when there is none to show. FILE I/O.

    ``None`` when the thread binding does not name this Bot and this slot (the
    ``_read_work_spend`` rule) or anything cannot be read. A fold with no warm
    cell reads ``pending`` and asks one background prime, as Credits used does.
    ``partial`` when the fold dropped rows or the job store is present but unusable.
    ``last_used`` is the newest counted row's time as a UTC ISO string, ``None``
    when the period counts no row; ``models`` is :func:`model_figures`, ``[]`` then.
    ``subagent_credits`` is :func:`subagent_credits`: no other figure counts those rows.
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
        since = max(_period_start(days, time.time()), bound_at)
        sums, by_model, newest, subagent_sum = _sum_rows(slots, jobs, since, days)
        partial = _partial(state) or not jobs_read
        last_used = None if newest is None else datetime.fromtimestamp(newest, timezone.utc)
        return {
            "status": "reported",
            "partial": partial,
            **usage_figures(sums),
            "subagent_credits": subagent_credits(subagent_sum),
            "last_used": last_used and last_used.isoformat(),
            "models": model_figures(by_model),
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
