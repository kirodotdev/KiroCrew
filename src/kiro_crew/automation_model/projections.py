"""Read an existing record as an :class:`Automation` (pure, no writes, no imports of owners).

- :func:`from_cron_job`: a ``crons.json`` job (Schedules, ``cron_add``, check-ins, apps).
- :func:`from_nudge_loop`: an ``autonudge.json`` loop (``monitor_start``,
  ``monitor_watch``, the conductor patrol).
- :func:`from_hook_registration`: a ``hooks.json`` row (``register_hook``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kiro_crew.automation_model.model import (
    ACTION_COMMAND,
    ACTION_NOTIFY,
    ACTION_SCRIPT,
    ACTION_TURN,
    SCOPE_BOT,
    SCOPE_OWNER,
    SCOPE_SESSION,
    TRIGGER_EVENT,
    TRIGGER_TIME,
    TRIGGER_WATCH,
    Action,
    Automation,
    Trigger,
)

STORE_CRON = "crons.json"
STORE_AUTONUDGE = "autonudge.json"
STORE_HOOKS = "hooks.json"


def _get(record: Any, name: str, default: Any = None) -> Any:
    if isinstance(record, Mapping):
        return record.get(name, default)
    return getattr(record, name, default)


def from_cron_job(job: Any) -> Automation:
    """A cron job: a time trigger; a command, script, notification or agent turn."""
    schedule = _get(job, "schedule")
    trigger = Trigger(
        TRIGGER_TIME,
        {
            "kind": _get(schedule, "kind", ""),
            "every_secs": _get(schedule, "every_secs"),
            "at_ts": _get(schedule, "at_ts"),
            "cron_expr": _get(schedule, "cron_expr"),
            "timezone": _get(job, "timezone", "") or "",
        },
    )
    if _get(job, "command"):
        action = Action(ACTION_COMMAND, {"command": _get(job, "command")})
    elif _get(job, "script"):
        action = Action(ACTION_SCRIPT, {"script": _get(job, "script")})
    elif _get(job, "notify_only") is True:
        action = Action(ACTION_NOTIFY, {"message": _get(job, "message", "")})
    else:
        action = Action(
            ACTION_TURN,
            {"message": _get(job, "message", ""), "agent": _get(job, "agent", "") or ""},
        )
    member = str(_get(job, "member_id", "") or "")
    job_id = str(_get(job, "id", ""))
    return Automation(
        id=f"cron:{job_id}",
        store=STORE_CRON,
        record_id=job_id,
        owner=member or str(_get(job, "created_by", "") or ""),
        scope=SCOPE_BOT if member else SCOPE_OWNER,
        trigger=trigger,
        action=action,
        enabled=bool(_get(job, "enabled", True)),
    )


def from_nudge_loop(loop: Any) -> Automation:
    """A monitor loop or watch: a watch trigger and an agent turn in its own session."""
    monitor = _get(loop, "monitor")
    watched = _get(monitor, "kind", "") if monitor is not None else ""
    loop_id = str(_get(loop, "id", ""))
    slot = str(_get(loop, "slot_key", ""))
    return Automation(
        id=f"watch:{loop_id}",
        store=STORE_AUTONUDGE,
        record_id=loop_id,
        owner=slot,
        scope=SCOPE_SESSION,
        trigger=Trigger(
            TRIGGER_WATCH,
            {
                "subject": watched or ("work-ledger" if _get(loop, "default_patrol") else "prompt"),
                "every_secs": _get(loop, "idle_secs"),
                "max_cycles": _get(loop, "max_cycles", 0),
                "max_runtime_secs": _get(loop, "max_runtime_secs", 0),
            },
        ),
        action=Action(ACTION_TURN, {"message": _get(loop, "message", ""), "session": slot}),
        enabled=bool(_get(loop, "active", True)),
    )


def from_hook_registration(hook_id: str, row: Mapping[str, Any]) -> Automation:
    """A ``register_hook`` row: an inbound webhook event and a turn in ``hook:<id>``."""
    session = str(row.get("session_key", "") or f"hook:{hook_id}")
    return Automation(
        id=f"hook:{hook_id}",
        store=STORE_HOOKS,
        record_id=hook_id,
        owner=session,
        scope=SCOPE_SESSION,
        trigger=Trigger(TRIGGER_EVENT, {"source": "webhooks", "session_key": session}),
        action=Action(ACTION_TURN, {"session": session}),
    )
