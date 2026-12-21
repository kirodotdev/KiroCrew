"""Tool declaration of the ``permissions`` domain of ``kirocrew-core``.

The handler is in :mod:`kiro_crew.mcp_tools.permissions`, which reads the names here
as its own. This module imports none of it (see the package docstring).

The tool belongs to Slack shared access, which can be switched off: ``schemas()``
declares it and :func:`advertised` lists it only while sharing is on and somebody is
on the list. With sharing off, or an empty list, the full tool list is the one main
builds without this domain.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.mcp_tools.catalog import loaded_binding

logger = logging.getLogger("kiro_crew.mcp_tools.permissions")

#: The tool's name. ``slack.permission_cards.TOOL_NAME`` is the same word.
TOOL_NAME = "permissions"

#: What every caller but a turn the owner's own Slack message opened reads. The
#: gateway's copy is ``slack.permission_cards.NOT_OWNER_TURN_TEXT``; a test holds the
#: two equal. Kept here too so the handler can say it without loading the Slack code.
NOT_OWNER_TURN_TEXT = (
    "I take role and permission changes only from the owner's own Slack message. "
    "On the dashboard, use the Slack setup page."
)

#: The most characters the description may have: with people on the list it is in
#: every chat's tool list. Cut a sentence before raising this.
DESCRIPTION_MAX = 600

_DESCRIPTION = (
    "Change the role or permission lines of a person on the Slack shared list, only "
    "when the owner asks for it in their own Slack message. It posts a card; nothing "
    "is saved until the owner presses Save. A role or a permission is saved with this "
    "tool and never as a lesson. action list: the stored roles and lines. action "
    "propose: a role, or a line, for one person or for everyone; pass the person as "
    "the owner wrote them. For a line, call first without replaces to read the saved "
    "lines, compare, then call again. action move: old permission lessons, one item "
    "per lesson and person."
)


def schemas() -> list[dict[str, Any]]:
    """Descriptor for the permissions tool."""
    numbers = {"type": "array", "maxItems": 10, "items": {"type": "integer", "minimum": 1}}
    return [
        {
            "name": TOOL_NAME,
            "description": _DESCRIPTION,
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "propose", "move"]},
                    "person": {
                        "type": "string",
                        "maxLength": 120,
                        "description": (
                            "The @-mention or the name as the owner wrote it, or "
                            "everyone. Never an id you looked up for a name."
                        ),
                    },
                    "role": {"type": "string", "maxLength": 16, "description": "member or guest."},
                    "line": {
                        "type": "string",
                        "maxLength": 200,
                        "description": (
                            "One sentence that allows one thing, at most 120 "
                            'characters, such as "may ask for PRs in the docs repo".'
                        ),
                    },
                    "replaces": {
                        **numbers,
                        "description": (
                            "Numbers of the person's own saved lines the new line is "
                            "wider than; they go. Empty when none. With no line: the "
                            "lines to remove."
                        ),
                    },
                    "covered_by": {
                        **numbers,
                        "description": "Numbers of saved lines that already cover the new line.",
                    },
                    "items": {
                        "type": "array",
                        "maxItems": 20,
                        "description": "For move: one per lesson and person.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "lesson": {
                                    "type": "string",
                                    "maxLength": 2000,
                                    "description": "The lesson's id, or its whole text.",
                                },
                                "person": {
                                    "type": "string",
                                    "maxLength": 120,
                                    "description": "The person as the lesson writes them.",
                                },
                                "role": {"type": "string", "maxLength": 16},
                                "line": {"type": "string", "maxLength": 200},
                            },
                            "required": ["lesson", "person"],
                        },
                    },
                },
                "required": ["action"],
            },
        },
    ]


def _somebody_is_listed() -> bool:
    """Whether Slack shared access is on with at least one id on its list.

    Asks ``slack.shared_access.listed_ids``, the gateway's own reader, so the two
    never disagree. Any failure reads as nobody: off is main's tool list, and the
    gateway refuses the tool's calls whatever is listed here.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.slack import shared_access

        return bool(shared_access.listed_ids(KiroCrewConfig.load()))
    except Exception:
        logger.debug("slack.shared_access unreadable; the permissions tool is not listed")
        return False


def advertised() -> list[dict[str, Any]]:
    """The tool while somebody is on the Slack shared list, else nothing."""
    listed = loaded_binding(
        "kiro_crew.mcp_tools.permissions", "_somebody_is_listed", _somebody_is_listed
    )
    return schemas() if listed() else []
