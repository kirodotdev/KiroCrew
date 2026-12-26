"""The daily ``kirocrew.app.present`` pass: one row per installed app per UTC day.

The gateway starts :func:`start` at boot (``slack/gateway_runtime/process_entry.py``),
beside the daily heartbeat; no request path runs it. The first pass runs
:data:`FIRST_PASS_DELAY_SECS` after start. After that the task wakes at least every
:data:`MAX_SLEEP_SECS` and just after each UTC midnight, so a gateway that runs for
days records once more on every new day.

The UTC day a pass last recorded is kept next to the heartbeat's own daily stamp
(``beacon.APP_PRESENT_STAMP_FILE``), so any number of restarts on one day record one
row per app. While the recorder is off (telemetry disabled, an opt-out env var, a
policy pin) a pass records nothing and writes no stamp, so a later pass that day
records once recording is back on.

While a network destination is attached, a pass does not write the stamp itself: the
rows are only counted once a destination has received them, and a lost export (no
token, a 5xx, a dropped connection) is not resent, because the SDK has already reset
the delta. :func:`watch_exporter`, applied to every network exporter by
``provider._build_otlp_reader``, writes the stamp when an export that carried the
pass's rows succeeds. Until then each wake records the rows again. A destination that
already got the rows keeps them, so a day with one failed destination and one working
one stamps on the working one and a day with every export lost sends the rows once per
wake. With no network destination there is nothing to wait for and the pass stamps at
once. The pass also records the daily ``kirocrew.tips.arm`` point (``tips_arm``), with or
without apps. The day is stamped once exports have carried every metric the pass
recorded, each confirmed on its own, and a later pass records again only what no
export carried.

A pass never raises: a failed listing is retried on the next wake, and a raising
recorder is caught in :func:`feature_usage._emit`, so a pass whose recorder raised
still stamps when no destination is attached.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from kiro_crew.metrics import feature_usage, tips_arm

logger = logging.getLogger(__name__)

#: The first pass waits this long after gateway start, off the boot path.
FIRST_PASS_DELAY_SECS = 600.0
#: The longest wait between two checks of the stamp.
MAX_SLEEP_SECS = 3600.0
#: Passes one gateway process records for one UTC day while no export has carried the
#: rows. The last one stamps at once, so a destination that can never carry them (an
#: allowlist without app.present, a policy refusal) costs this many rows, not one per wake.
MAX_PASSES_PER_DAY = 6

#: Strong reference to the running task (the loop holds tasks weakly).
_TASK: "asyncio.Task[None] | None" = None

#: The pass whose rows no export has carried yet: (UTC day, wall-clock ns when its
#: last row was recorded). A successful export with an app.present point collected
#: at or after that instant carried every row of the pass.
#: shortcut: held in memory, so a restart before the export forgets it and the next
#: pass records again; persist it only if that shows up as duplicate rows in the lake.
_pending: "tuple[str, int] | None" = None
#: The metric families the day needs delivered (app rows, the arm point), and the ones an
#: export has already carried: (UTC day, families). The day is stamped once every needed
#: family is carried, and a later pass records only the families still missing, so a
#: destination that carries one family never gets the other's rows again.
_required: "frozenset[str]" = frozenset()
_confirmed: "tuple[str, frozenset[str]]" = ("", frozenset())
#: (UTC day, passes recorded that day by this process).
_passes: "tuple[str, int]" = ("", 0)
_pending_lock = threading.Lock()


def reset_for_testing() -> None:
    """Forget the pass waiting for an export and the day's pass count."""
    global _pending, _passes, _required, _confirmed
    with _pending_lock:
        _pending = None
        _required = frozenset()
        _confirmed = ("", frozenset())
        _passes = ("", 0)


def seconds_until_next_check(now: datetime | None = None) -> float:
    """Seconds until the next check: one second past the next UTC midnight, at most an hour."""
    now = now or datetime.now(timezone.utc)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return min(MAX_SLEEP_SECS, (midnight - now).total_seconds() + 1.0)


def _status(app: dict[str, Any]) -> str:
    enabled = app.get("enabled")
    if enabled is True:
        return "enabled"
    if enabled is False:
        return "disabled"
    return feature_usage.OTHER


def _backend(app: dict[str, Any], running: set[Any]) -> str:
    manifest = app.get("manifest")
    backend = manifest.get("backend") if isinstance(manifest, dict) else None
    if not isinstance(backend, dict) or not backend.get("entryPoint"):
        return "none"
    return "running" if app.get("name") in running else "stopped"


def record_today() -> int:
    """Record one row per installed app unless today's rows are recorded; the count recorded.

    Reads the install records: call off the event loop. Never raises.
    """
    try:
        from kiro_crew import beacon

        day = beacon.app_present_due_day()
        if not day:
            return 0
        from kiro_crew.metrics.provider import get_recorder

        if not get_recorder().enabled:
            return 0
        from kiro_crew.apps.backend import list_app_processes
        from kiro_crew.apps.manager import list_apps

        ids = feature_usage.refresh_public_app_ids()
        apps = list_apps()
        running = {p.get("app_name") for p in list_app_processes() if p.get("running")}
    except Exception:
        logger.debug("app presence pass failed; retrying on the next wake", exc_info=True)
        return 0
    done = _confirmed_families(day)
    recorded: set[str] = set()
    if feature_usage.TIPS_ARM not in done and tips_arm.record():
        recorded.add(feature_usage.TIPS_ARM)
    if apps and feature_usage.APP_PRESENT not in done:
        for app in apps:
            feature_usage.record_app_present(
                app.get("name"), _status(app), _backend(app, running), ids
            )
        recorded.add(feature_usage.APP_PRESENT)
    count = len(apps) if feature_usage.APP_PRESENT in recorded else 0
    if (
        recorded
        and _destination_attached()
        and _set_pending(day, recorded | done) < MAX_PASSES_PER_DAY
    ):
        return count
    beacon.mark_app_present_recorded(day)
    return count


def _destination_attached() -> bool:
    """Whether the live recorder exports to a network destination; False when unknown."""
    try:
        from kiro_crew.metrics.provider import live_recorder_state

        return live_recorder_state()[1]
    except Exception:
        logger.debug("export state unreadable; stamping the day at once", exc_info=True)
        return False


def _confirmed_families(day: str) -> "frozenset[str]":
    """The families an export has already carried for *day*."""
    with _pending_lock:
        return _confirmed[1] if _confirmed[0] == day else frozenset()


def _set_pending(day: str, names: "frozenset[str] | set[str]") -> int:
    """Wait for an export to carry the *names*; the passes this process made today."""
    global _pending, _passes, _required
    with _pending_lock:
        _pending = (day, time.time_ns())
        _required = frozenset(names)
        _passes = (day, (_passes[1] if _passes[0] == day else 0) + 1)
        return _passes[1]


def watch_exporter(exporter: Any) -> None:
    """Make every ``export`` of the network metric *exporter* stamp the day it carried.

    Wraps the instance's ``export`` in place, as ``otlp_governance.gate_exporter``
    does, so it sees the batch this destination is really sent, after any narrowing,
    and the result of the request itself. Never changes the batch or the result.
    """
    inner = exporter.export

    def export(metrics_data: Any, *args: Any, **kwargs: Any) -> Any:
        result = inner(metrics_data, *args, **kwargs)
        try:
            _note_export(metrics_data, result)
        except Exception:
            logger.debug("app presence export check failed", exc_info=True)
        return result

    exporter.export = export


def _note_export(metrics_data: Any, result: Any) -> None:
    global _pending, _confirmed
    with _pending_lock:
        pending = _pending
        required = _required
        confirmed = _confirmed[1] if pending and _confirmed[0] == pending[0] else frozenset()
    if pending is None:
        return
    from opentelemetry.sdk.metrics.export import MetricExportResult

    if result != MetricExportResult.SUCCESS:
        return
    day, recorded_ns = pending
    carried = _carried_families(metrics_data, recorded_ns, required - confirmed)
    if not carried:
        return
    with _pending_lock:
        if _pending != pending:
            return
        now_confirmed = _confirmed[1] if _confirmed[0] == day else frozenset()
        _confirmed = (day, now_confirmed | carried)
        if not required <= _confirmed[1]:
            return
        _pending = None
    from kiro_crew import beacon

    beacon.mark_app_present_recorded(day)


def _carried_families(
    metrics_data: Any, recorded_ns: int, wanted: "frozenset[str]"
) -> "frozenset[str]":
    """The *wanted* metrics *metrics_data* has a point of, collected at or after *recorded_ns*."""
    found: set[str] = set()
    for rm in getattr(metrics_data, "resource_metrics", None) or ():
        for sm in getattr(rm, "scope_metrics", None) or ():
            for metric in getattr(sm, "metrics", None) or ():
                if metric.name not in wanted:
                    continue
                points = getattr(metric.data, "data_points", None) or ()
                if any(p.time_unix_nano >= recorded_ns for p in points):
                    found.add(metric.name)
    return frozenset(found)


async def run_daily() -> None:
    """Run :func:`record_today` after the first delay, then on every wake, until cancelled."""
    await asyncio.sleep(FIRST_PASS_DELAY_SECS)
    while True:
        try:
            await asyncio.to_thread(record_today)
        except Exception:
            logger.debug("app presence pass failed", exc_info=True)
        await asyncio.sleep(seconds_until_next_check())


def start() -> None:
    """Start the daily task on the running loop; never raises."""
    global _TASK
    try:
        _TASK = asyncio.get_running_loop().create_task(run_daily(), name="app-present-daily")
    except Exception:
        logger.debug("app presence task did not start", exc_info=True)
