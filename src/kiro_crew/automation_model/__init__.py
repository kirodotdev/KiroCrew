"""The internal automation model: one trigger, one action, a creator, an owner, a target.

Every way work starts unattended today (a cron job, a monitor loop or watch, a
registered webhook callback) is READ as an :class:`Automation` through a
projection here. Nothing is stored in this shape and no tool, route or page
changes: the existing stores stay the source of truth, and each projection is a
pure read of one record. It is the seam a later Automation service builds on.

Imports nothing outside itself and the standard library
(``test/test_event_core_boundaries.py``); projections read records by
attribute or key, never by importing the service that owns them.
"""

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
from kiro_crew.automation_model.projections import (
    from_cron_job,
    from_hook_registration,
    from_nudge_loop,
)

__all__ = [
    "ACTION_COMMAND",
    "ACTION_NOTIFY",
    "ACTION_SCRIPT",
    "ACTION_TURN",
    "PRINCIPAL_BOT",
    "PRINCIPAL_PERSON",
    "PRINCIPAL_SESSION",
    "TRIGGER_EVENT",
    "TRIGGER_TIME",
    "TRIGGER_WATCH",
    "Action",
    "Automation",
    "Principal",
    "Trigger",
    "from_cron_job",
    "from_hook_registration",
    "from_nudge_loop",
]
