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
    PRINCIPAL_BOT,
    PRINCIPAL_PERSON,
    PRINCIPAL_SESSION,
    TRIGGER_EVENT,
    TRIGGER_TIME,
    TRIGGER_WATCH,
    Action,
    Automation,
    Principal,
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
    """A cron job: a time trigger; a command, script, notification or agent turn.

    Owner: its Bot (``member_id``), else the person who made it (``created_by``).
    Creator: the Bot that made it through ``cron_add`` (``owner_member_id``), else
    ``created_by``, else the session that made it (``session_key``), else the owner.
    Target is ``""``: the session a run lands in is chosen at fire time.
    """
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
    created_by = str(_get(job, "created_by", "") or "")
    maker_bot = str(_get(job, "owner_member_id", "") or "")
    maker_session = str(_get(job, "session_key", "") or "")
    owner = Principal(PRINCIPAL_BOT, member) if member else Principal(PRINCIPAL_PERSON, created_by)
    if maker_bot:
        creator = Principal(PRINCIPAL_BOT, maker_bot)
    elif created_by:
        creator = Principal(PRINCIPAL_PERSON, created_by)
    elif maker_session:
        creator = Principal(PRINCIPAL_SESSION, maker_session)
    else:
        creator = owner
    job_id = str(_get(job, "id", ""))
    return Automation(
        id=f"cron:{job_id}",
        store=STORE_CRON,
        record_id=job_id,
        creator=creator,
        owner=owner,
        target="",
        trigger=trigger,
        action=action,
        enabled=bool(_get(job, "enabled", True)),
    )


def from_nudge_loop(loop: Any) -> Automation:
    """A monitor loop or watch: a watch trigger and an agent turn in its bound session.

    Target: the bound session (``slot_key``). The store keeps no owner apart from
    that binding, so the owner is that session. Creator: the session itself when it
    armed the loop (``self_armed``); an outside arm records no maker, so creator =
    owner.
    """
    monitor = _get(loop, "monitor")
    watched = _get(monitor, "kind", "") if monitor is not None else ""
    loop_id = str(_get(loop, "id", ""))
    slot = str(_get(loop, "slot_key", ""))
    owner = Principal(PRINCIPAL_SESSION, slot)
    return Automation(
        id=f"watch:{loop_id}",
        store=STORE_AUTONUDGE,
        record_id=loop_id,
        creator=owner,
        owner=owner,
        target=slot,
        trigger=Trigger(
            TRIGGER_WATCH,
            {
                "subject": watched or ("work-ledger" if _get(loop, "default_patrol") else "prompt"),
                "every_secs": _get(loop, "idle_secs"),
                "max_cycles": _get(loop, "max_cycles", 0),
                "max_runtime_secs": _get(loop, "max_runtime_secs", 0),
            },
        ),
        action=Action(ACTION_TURN, {"message": _get(loop, "message", "")}),
        enabled=bool(_get(loop, "active", True)),
    )


def from_hook_registration(hook_id: str, row: Mapping[str, Any]) -> Automation:
    """A ``register_hook`` row: an inbound webhook event and a turn in ``hook:<id>``.

    Target: the row's ``session_key``. Owner: the Bot of the registering session
    (``execution_context.member_id``), else that target session. The row records
    no separate maker, so creator = owner.
    """
    session = str(row.get("session_key", "") or f"hook:{hook_id}")
    context = row.get("execution_context")
    member = str(_get(context, "member_id", "") or "") if context is not None else ""
    owner = Principal(PRINCIPAL_BOT, member) if member else Principal(PRINCIPAL_SESSION, session)
    return Automation(
        id=f"hook:{hook_id}",
        store=STORE_HOOKS,
        record_id=hook_id,
        creator=owner,
        owner=owner,
        target=session,
        trigger=Trigger(TRIGGER_EVENT, {"source": "webhooks", "session_key": session}),
        action=Action(ACTION_TURN),
    )
