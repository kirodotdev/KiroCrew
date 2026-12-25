"""Tool declaration of the ``wakes`` domain of ``kirocrew-core``.

The handler is in :mod:`kiro_crew.mcp_tools.wakes`. The tool is listed only while
``channel_servers.wakes`` names a store; without one the tool list is the one built
without this domain, and the gateway refuses the tool's calls whatever is listed.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.mcp_tools.catalog import loaded_binding

logger = logging.getLogger("kiro_crew.mcp_tools.wakes")

TOOL_NAME = "wake_me"

_DESCRIPTION = (
    "Wake this chat once at a later time, with everything it knows now: your text comes "
    "back here as a new turn. Use it when you must go on with this work later, such as "
    "looking at a build in 30 minutes. A chat may have up to 20 wakes. A busy chat gets "
    "the wake after its turn, and one that is due while Kiro Crew is off comes after the "
    "start. Use cron_add instead for anything that repeats, for a plain reminder to the "
    "person, or for work that needs no memory of this chat. action set: text, and "
    "in_seconds or at. action list: the wakes that wait. action cancel: wake_id."
)


def schemas() -> list[dict[str, Any]]:
    """Descriptor for the wake tool."""
    return [
        {
            "name": TOOL_NAME,
            "description": _DESCRIPTION,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["set", "list", "cancel"]},
                    "text": {
                        "type": "string",
                        "maxLength": 2000,
                        "description": "What to tell yourself then, with what you must check.",
                    },
                    "in_seconds": {
                        "type": "integer",
                        "minimum": 10,
                        "maximum": 31536000,
                        "description": "How long from now.",
                    },
                    "at": {
                        "type": "string",
                        "maxLength": 40,
                        "description": (
                            "Or the time, as ISO 8601 with its UTC offset, such as "
                            "2026-05-04T09:00:00+02:00."
                        ),
                    },
                    "wake_id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "The wake to cancel, from set or list.",
                    },
                },
                "required": ["action"],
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
        from kiro_crew.channel_host.wakes import entry_error

        return not entry_error(entry)
    except Exception:
        logger.debug("channel_servers.wakes unreadable; the wake tool is not listed")
        return False


def advertised() -> list[dict[str, Any]]:
    """The tool while a store for wakes is set, else nothing."""
    listed = loaded_binding("kiro_crew.mcp_tools.wakes", "_store_is_set", _store_is_set)
    return schemas() if listed() else []
