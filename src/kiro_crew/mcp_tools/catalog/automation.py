"""Tool declarations of the ``automation`` domain of ``kirocrew-core``.

The handlers are in :mod:`kiro_crew.mcp_tools.automation`. The tools are listed only while
``channel_servers.wakes`` names a store; without one the tool list is the one built without
this domain, and the gateway refuses the tools' calls whatever is listed.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.mcp_tools.catalog import loaded_binding

logger = logging.getLogger("kiro_crew.mcp_tools.automation")

SCHEDULE = "schedule"
LIST = "list"
CANCEL = "cancel"
#: The name of the draft #59436, kept for the same call with a time once.
WAKE_ME = "wake_me"

_TEXT = {
    "type": "string",
    "maxLength": 2000,
    "description": "What to tell yourself then, with what you must check.",
}
_AT = {
    "type": "string",
    "maxLength": 40,
    "description": "A time once, as ISO 8601 with its UTC offset, such as 2026-05-04T09:00:00+02:00.",
}
_IN_SECONDS = {
    "type": "integer",
    "minimum": 15,
    "maximum": 31536000,
    "description": "Or once, this many seconds from now.",
}

_SCHEDULE_DESCRIPTION = (
    "Wake this chat later, with everything it knows now: your text comes back here as a new "
    "turn, once per time. Give one time rule: at or in_seconds for once, every_seconds for a "
    "repeat (at least 60), or cron (five fields) with timezone for a time of day. A busy chat "
    "gets it after its turn, and one that is due while Kiro Crew is off comes after the start. "
    "A chat may have 20 schedules. Times are kept to the minute. Use cron_add instead for work "
    "that needs no memory of this chat."
)


def schemas() -> list[dict[str, Any]]:
    """Descriptors for the schedule tools."""
    return [
        {
            "name": SCHEDULE,
            "description": _SCHEDULE_DESCRIPTION,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": _TEXT,
                    "at": _AT,
                    "in_seconds": _IN_SECONDS,
                    "every_seconds": {
                        "type": "integer",
                        "minimum": 60,
                        "maximum": 31536000,
                        "description": "Or again and again, this many seconds apart.",
                    },
                    "cron": {
                        "type": "string",
                        "maxLength": 100,
                        "description": "Or a cron line such as '0 9 * * *' for 9:00 every day.",
                    },
                    "timezone": {
                        "type": "string",
                        "maxLength": 50,
                        "description": "The IANA zone of a cron line, such as Europe/Berlin.",
                    },
                    "to": {
                        "type": "string",
                        "enum": ["self"],
                        "description": "Whom to wake: this chat.",
                    },
                },
                "required": ["text"],
            },
        },
        {
            "name": LIST,
            "description": "List the schedules that wake this chat, the next one first.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": CANCEL,
            "description": "Cancel one schedule of this chat, by the id schedule or list gave.",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "maxLength": 64}},
                "required": ["id"],
            },
        },
        {
            "name": WAKE_ME,
            "description": (
                "Wake this chat once at a later time: the same as schedule with at or "
                "in_seconds."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"text": _TEXT, "at": _AT, "in_seconds": _IN_SECONDS},
                "required": ["text"],
            },
        },
    ]


def _store_is_set() -> bool:
    """Whether ``channel_servers.wakes`` names a store the gateway can use, by the check it
    makes at its start. Anything unreadable is a no."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        entry = KiroCrewConfig.load().channel_servers.wakes
        if not entry:
            return False
        from kiro_crew.scheduling.chat_wakes import entry_error

        return not entry_error(entry)
    except Exception:
        logger.debug("channel_servers.wakes unreadable; the schedule tools are not listed")
        return False


def advertised() -> list[dict[str, Any]]:
    """The tools while a store for schedules is set, else nothing."""
    listed = loaded_binding("kiro_crew.mcp_tools.automation", "_store_is_set", _store_is_set)
    return schemas() if listed() else []
