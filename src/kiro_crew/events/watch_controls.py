"""What a person or an agent changes on a pull request watch on MCP events.

A watch row (``events.pr_watch`` typed, ``events.pr_watch_gated`` gated) is run by the
Event service. The popover, the monitor tools and the ``/api/autonudge`` and
``/api/monitors`` routes change it through ``autonudge_service.event_bridge``, which asks
here. Each change is a :class:`~kiro_crew.events.pr_watch.Step` built from the row's state
by a pure function below, then stored by :func:`change` under the row's lock, through the
same writer every other step of the row takes (``WatchRows._apply_watch``). So a stop drops
the row's wake in flight as any end does, and a wake still queued in the chat is dropped
at delivery (``dashboard.mcp_wake_held``); nothing here adds a rule of its own for that.

The changes keep the loop's rules:

- typed (``monitor_watch``): a stop is kept with a ``user_stop`` outcome, as
  ``monitor_records.stop_monitor`` keeps it; an edit takes the interval, the wake
  instructions and the four budgets, as ``update_monitor`` does.
- gated (``monitor_start``): Pause and Resume, as ``mutations.update`` with ``active``;
  an edit takes the message, the interval, the cycle cap, the runtime budget and the judge
  brief; Run now sends one wake at once, as ``firing.fire_now`` fires without the gate.
"""

from __future__ import annotations

import asyncio
import functools
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from kiro_crew.events import pr_watch_gated as gated_rows
from kiro_crew.events.api import SOURCE_WATCH
from kiro_crew.events.pr_watch import FLIGHT, STATE, Step, watch_of
from kiro_crew.monitoring.models import (
    MONITOR_STOP_AGENT,
    MONITOR_STOP_USER,
    MonitorBudgets,
    MonitorOutcome,
)

#: The stop reason a paused gated row reads with, as the loop's Pause stores it.
MANUAL_STOP_REASON = "manual"
#: The interval bounds a loop's edit keeps (``autonudge_service.model``).
MIN_INTERVAL_SECS = 15
MAX_INTERVAL_SECS = 86_400
#: The budgets a typed edit may change, as ``update_monitor``'s ``budget_patch``.
BUDGET_FIELDS = frozenset(
    {"max_runtime_secs", "max_agent_turns", "max_tokens", "max_provider_errors"}
)


#: The row source's key for the arguments it was armed with, once an edit changed them.
ARMED = "armed_arguments"


def armed_interval(row: Mapping[str, Any]) -> int:
    """The interval watch row *row* was armed with: what arming it again must name."""
    source_info = row.get("source") or {}
    arguments = source_info.get(ARMED) or source_info.get("arguments") or {}
    return int(arguments.get("interval_secs") or 0)


def _redacted(text: str) -> str:
    """*text* as the arm stores it: the URL redactor, then the credential redactor."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


class Refused(ValueError):
    """A change the watch does not take, in words for the caller."""


def _gated(state: Mapping[str, Any]) -> Any:
    from kiro_crew.events import pr_watch_gated

    return pr_watch_gated._loop_of(state) if pr_watch_gated.is_gated(state) else None


# ── typed ────────────────────────────────────────────────────────────────


def typed_stopped(
    state: Mapping[str, Any], *, by_agent: bool, reason: str = "", now: float
) -> Step | None:
    """A person's or the agent's stop of a live typed row: kept with a ``user_stop``
    outcome, as ``stop_monitor`` keeps it. None when it is not a live typed row."""
    monitor = watch_of(state)
    if monitor is None or monitor.outcome is not None or _gated(state) is not None:
        return None
    monitor.outcome = MonitorOutcome.USER_STOP
    monitor.stopped_reason = MONITOR_STOP_AGENT if by_agent else MONITOR_STOP_USER
    monitor.stopped_at = now
    monitor.user_stop_reason = reason
    monitor.wake_in_flight = False
    from kiro_crew.events.pr_watch import _dumped

    kept = {**state, STATE: _dumped(monitor)}
    kept.pop(FLIGHT, None)
    return Step(kept, stopped=monitor)


def typed_stop_promoted(state: Mapping[str, Any]) -> Step | None:
    """A person's stop of a typed row its agent already stopped: the record says a person
    stopped it, as ``stop_monitor`` promotes an ``agent_stop``, so the agent cannot arm it
    again by itself. None for any other row."""
    from kiro_crew.events.pr_watch import _dumped

    monitor = watch_of(state)
    if (
        monitor is None
        or _gated(state) is not None
        or monitor.outcome is not MonitorOutcome.USER_STOP
        or monitor.stopped_reason != MONITOR_STOP_AGENT
    ):
        return None
    monitor.stopped_reason = MONITOR_STOP_USER
    return Step({**state, STATE: _dumped(monitor)})


def typed_edited(
    state: Mapping[str, Any],
    *,
    cadence_secs: int | None = None,
    wake_instructions: str | None = None,
    budget_patch: Mapping[str, int] | None = None,
) -> Step:
    """An edit of a live typed row, as ``update_monitor`` applies it. Raises
    :class:`Refused` for a row that is not a live typed one or a budget it does not know."""
    from kiro_crew.events.pr_watch import _dumped
    from kiro_crew.monitoring.limits import validate_runtime_secs

    monitor = watch_of(state)
    if monitor is None or monitor.outcome is not None or _gated(state) is not None:
        raise Refused("no live monitor watch to update")
    if cadence_secs is not None:
        monitor.cadence_secs = max(MIN_INTERVAL_SECS, min(MAX_INTERVAL_SECS, int(cadence_secs)))
    if budget_patch:
        unknown = set(budget_patch) - BUDGET_FIELDS
        if unknown:
            raise Refused("unknown structured monitor budget fields: " + ", ".join(sorted(unknown)))
        values = {name: getattr(monitor.budgets, name) for name in BUDGET_FIELDS}
        values.update({name: int(value) for name, value in budget_patch.items()})
        monitor.budgets = MonitorBudgets(**values)
        if "max_runtime_secs" in budget_patch:
            validate_runtime_secs(monitor.budgets.max_runtime_secs)
    if wake_instructions is not None:
        monitor.wake_instructions = _redacted(wake_instructions.strip())
    return Step({**state, STATE: _dumped(monitor)})


# ── gated ────────────────────────────────────────────────────────────────


def gated_paused(state: Mapping[str, Any], *, now: float) -> Step | None:
    """A person's Pause of a live gated row: it sends no wake until Resume. A wake already
    sent stays, as a fire already dispatched runs on the loop. None when nothing changes."""
    loop = _gated(state)
    if loop is None or loop.monitor.outcome is not None or gated_rows.is_paused(state):
        return None
    from kiro_crew.events.pr_watch_gated import PAUSED, _kept

    return Step({**_kept(state, loop), PAUSED: {"at": now}})


def gated_resumed(state: Mapping[str, Any], *, fresh_run: bool, now: float) -> Step | None:
    """Resume of a paused gated row, as ``mutations.update(active=True)`` revives a loop:
    the streaks start again and, with *fresh_run*, only the counter behind a spent bound
    is reset. The next page ticks. None when it is not paused."""
    from kiro_crew.events import pr_watch_gated as gated

    loop = _gated(state)
    if loop is None or loop.monitor.outcome is not None or not gated_rows.is_paused(state):
        return None
    loop.consecutive_start_failures = loop.consecutive_failed_cycles = 0
    if fresh_run and loop.max_cycles and loop.cycle_count >= loop.max_cycles:
        loop.cycle_count = 0
    if fresh_run and loop.max_runtime_secs and gated._elapsed(loop) >= loop.max_runtime_secs:
        loop.created_ts = now
        gated._ANCHORS.pop(loop.id, None)
    kept = {k: v for k, v in gated._kept(state, loop).items() if k != gated.PAUSED}
    kept[gated.LAST_TICK] = 0
    return Step(kept)


def gated_edited(
    state: Mapping[str, Any],
    *,
    message: str | None = None,
    idle_secs: int | None = None,
    max_cycles: int | None = None,
    max_runtime_secs: int | None = None,
    judge: Mapping[str, Any] | None = None,
) -> Step:
    """An edit of a live gated row, as ``mutations.update`` applies it to a gated loop: a
    cap at or below the cycles spent is refused."""
    from kiro_crew.events import pr_watch_gated as gated

    loop = _gated(state)
    if loop is None or loop.monitor.outcome is not None:
        raise Refused("no live gated watch to update")
    reaimed = judge is not None
    if message is not None:
        text = _redacted(message.strip())
        if not text:
            raise Refused("the message is empty")
        if len(text) > gated.MESSAGE_CHARS_MAX:
            raise Refused(gated.message_too_long(gated.MESSAGE_CHARS_MAX))
        reaimed = reaimed or text != loop.message
        loop.message = text
    if max_cycles is not None:
        if max_cycles and max_cycles <= loop.cycle_count:
            raise Refused(
                f"max_cycles {max_cycles} is at or below the {loop.cycle_count} cycles already spent"
            )
        loop.max_cycles = int(max_cycles)
    if max_runtime_secs is not None:
        loop.max_runtime_secs = float(max_runtime_secs)
    if judge is not None:
        # Already scrubbed by the caller, as the arm scrubs it (``scrubbed_judge_spec``).
        loop.judge = dict(judge)
    if idle_secs is not None:
        loop.monitor.cadence_secs = max(MIN_INTERVAL_SECS, min(MAX_INTERVAL_SECS, int(idle_secs)))
    if reaimed:
        # A new message or brief is a new question, as ``mutations.update`` re-aims a
        # loop: the judged baseline, the streak and the labelled history were facts
        # about the old one, and kept they would screen the new one quiet unasked.
        loop.judge_quiet_streak = 0
        loop.judge_cursors, loop.judge_pr_seen, loop.judge_last_verdict = {}, {}, {}
        loop.judge_recent_verdicts = []
        loop.monitor.short_reading_digest = ""
        loop.monitor.short_reading_held = 0
    return Step(gated._kept(state, loop))


async def gated_fired(
    state: Mapping[str, Any], *, now: float, compose: Callable[[str, str], Awaitable[str]] | None
) -> Step | None:
    """Run now on a live, unpaused gated row with no wake in flight: one wake at once,
    without the gate, as ``fire_now`` fires a loop. Charged when its turn starts, as any
    wake of the row. None when it cannot fire now."""
    from kiro_crew.events import pr_watch_gated as gated

    loop = _gated(state)
    if (
        loop is None
        or loop.monitor.outcome is not None
        or gated.is_paused(state)
        or gated.is_held(state)
    ):
        return None
    if isinstance(state.get(FLIGHT), dict):
        return None
    if (loop.max_cycles and loop.cycle_count >= loop.max_cycles) or (
        loop.max_runtime_secs and gated._elapsed(loop) >= loop.max_runtime_secs
    ):
        # A press must not buy a turn past a spent bound, as ``fire_now`` refuses it.
        return None
    kept = dict(state)
    kept[gated.LAST_TICK] = now
    return await gated._wake(kept, loop, now, compose)


# ── storing ──────────────────────────────────────────────────────────────


def _terminal(row: Mapping[str, Any]) -> bool:
    from kiro_crew.events import mcp_source

    return bool(mcp_source._terminal(dict(row)))


async def change(
    source: Any,
    row_id: str,
    build: Callable[[dict[str, Any]], Awaitable[Step | None]],
    *,
    ended: bool = False,
) -> dict[str, Any] | None:
    """Build one step from *row_id*'s row as it is now and store it, under the row's lock,
    through the row's own writer. The row as stored after, or None when it is no live
    watch row (gone, another kind, or ended unless *ended*). A *build* that answers None
    stores nothing. A write that fails raises, and nothing reads the step as stored."""
    events = source._events
    async with source._lock(row_id):
        row = await asyncio.to_thread(events.get, row_id)
        if row is None or _kind(row) != SOURCE_WATCH or (_terminal(row) and not ended):
            return None
        step = await build(row)
        if step is None:
            return row
        ended = await source._apply_watch(row, step)
        stored: dict[str, Any] | None = await asyncio.to_thread(events.get, row_id)
        if stored is not None and not ended:
            await retime(source, stored)
            stored = await asyncio.to_thread(events.get, row_id)
        return stored


async def retime(source: Any, row: Mapping[str, Any]) -> None:
    """After an interval edit: the server reads the new ``interval_secs``. The row's id
    and digest stay, so its wake count and its arming stay the same row; only the
    arguments the holder polls with change."""
    monitor = watch_of(row["state"])
    if monitor is None:
        return
    source_info = dict(row["source"])
    arguments = dict(source_info.get("arguments") or {})
    if arguments.get("interval_secs") == monitor.cadence_secs:
        return
    # The arguments it was armed with name the row (its id digests them): kept, so arming
    # the same watch again (a Restart) finds this row, not a second one.
    source_info.setdefault(ARMED, dict(source_info.get("arguments") or {}))
    arguments["interval_secs"] = monitor.cadence_secs
    source_info["arguments"] = arguments
    subscription = {key: row[key] for key in ("id", "made_by", "to", "grant")}
    subscription["source"] = source_info
    await asyncio.to_thread(functools.partial(source._events.put, subscription=subscription))
    holders = getattr(source, "holders", None)
    if holders is None:
        return
    holder = await source._held().ensure(row["made_by"], source_info["server"])
    holder.add(
        row["id"],
        source_info["event"],
        arguments,
        row["state"].get("cursor"),
        opened=bool(row["state"].get("accepted")),
    )


async def cleared(source: Any, row: Mapping[str, Any]) -> bool:
    """Delete the row with all it still owed, as ``cancel`` deletes it."""
    return bool(await source.cancel(row["made_by"], row["to"], row["id"]))


async def ended_cadence(source: Any, row_id: str, cadence_secs: int) -> dict[str, Any] | None:
    """Keep an edited interval on a typed row that already ended (a Restart whose first
    reading ended it): only its record changes, so nothing polls it again. The row as
    stored after, or None when it is gone; a live or gated row is left as it is."""
    from kiro_crew.events.pr_watch import _dumped

    events = source._events
    async with source._lock(row_id):
        row = await asyncio.to_thread(events.get, row_id)
        if row is None or _kind(row) != SOURCE_WATCH or not _terminal(row):
            return row
        monitor = watch_of(row["state"])
        if monitor is None or _gated(row["state"]) is not None:
            return row
        monitor.cadence_secs = max(MIN_INTERVAL_SECS, min(MAX_INTERVAL_SECS, int(cadence_secs)))
        await asyncio.to_thread(
            functools.partial(events.take, row_id, state={**row["state"], STATE: _dumped(monitor)})
        )
    await source._watch_changed(row_id)
    stored: dict[str, Any] | None = await asyncio.to_thread(events.get, row_id)
    return stored


async def cleared_if_ended(source: Any, row_id: str) -> bool:
    """Clear an ended row: deleted only while it is still ended, checked under the lock
    the delete takes, so a Restart that armed it again in between keeps it running.

    shortcut: the ended-row half of ``McpSource._end``, kept here because that method
    deletes without this check; fold the check into ``_end`` once ``mcp_source.py``
    (at its 1,600-line target) is split."""
    from kiro_crew.events import pr_watch, pr_watch_gated

    events = source._events
    async with source._lock(row_id):
        row = await asyncio.to_thread(events.get, row_id)
        if row is None or _kind(row) != SOURCE_WATCH or not _terminal(row):
            return False
        await asyncio.to_thread(functools.partial(events.delete, id=row_id))
        if source.holders is not None:
            source.holders.remove(row_id)
            source._release_later(row)
    pr_watch.release(row.get("state") or {})
    pr_watch_gated.release(row.get("state") or {})
    for kept in (source._checked, source._audited, source._drained):
        kept.pop(row_id, None)
    await source._watch_changed(row_id)
    return True


def _kind(row: Mapping[str, Any]) -> str:
    from kiro_crew.events.mcp_source import source_kind

    return str(source_kind(dict(row)))


def now() -> float:
    """The wall clock the changes stamp."""
    return time.time()
