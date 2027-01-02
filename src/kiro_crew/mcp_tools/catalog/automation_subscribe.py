"""Tool declaration of ``subscribe``: wake this chat on each event of a local MCP server.

The handler is in :mod:`kiro_crew.mcp_tools.automation_subscribe`. Listed only while
``mcp_gateway.event_subscriptions.enabled`` is on.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.mcp_tools.catalog import loaded_binding

logger = logging.getLogger(__name__)


def schemas(remote: bool = False) -> list[dict[str, Any]]:
    """The declaration; *remote* (remote events on) drops "local" from what it reaches."""
    servers = "MCP servers" if remote else "local MCP servers"
    return [
        {
            "name": "subscribe",
            "description": (
                f"Wake THIS chat on each event of one of this session's {servers}, "
                "even after this session's harness has stopped and across a gateway "
                "restart. Find the server and event with list(kind=sources): a page of "
                "this session's servers that offer events, with their names (pass `next` "
                "as after); with server, after goes on from that server's `events_next`. "
                "A server that cannot be checked now is left out: list again later. "
                "Read the event's arguments with list(kind=event, server, event), and pass them "
                "as `arguments`. Each event wakes this chat once, 48 a day per "
                "subscription, as an untrusted turn that names the event as outside data "
                "and repeats your `text`, the only part that instructs. Wrong arguments are "
                "refused in the server's own words. The same subscription again "
                "keeps it and replaces its text; to change only the text of one, pass its "
                "`id` and the `revision` list gave, and a stale revision is refused "
                "(revision_conflict). For an MCP resource, use "
                "resource_subscribe. Answers the subscription id, or a refusal with a reason."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "server": {
                        "type": "string",
                        "maxLength": 128,
                        "description": "The MCP server's name as this session knows it.",
                    },
                    "event": {
                        "type": "string",
                        "maxLength": 128,
                        "description": "The event name, as list gave it.",
                    },
                    "arguments": {
                        "type": "object",
                        "description": "The event's arguments, per its inputSchema.",
                    },
                    "text": {
                        "type": "string",
                        "maxLength": 2000,
                        "description": "What to do when woken: carried by every wake.",
                    },
                    "id": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "To update: the subscription id, as list gave it.",
                    },
                    "revision": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "With id: the revision list gave it.",
                    },
                    "to": {
                        "type": "string",
                        "enum": ["self", "bot"],
                        "description": (
                            "Default self: this chat. bot: this Bot, whichever chat its "
                            "thread is in; only from the Bot's own thread."
                        ),
                    },
                },
                "required": ["server", "event", "text"],
            },
        }
    ]


def _switch_on() -> bool:
    """Whether MCP event subscriptions are on (fails to off; never raises)."""
    try:
        from kiro_crew.config import KiroCrewConfig

        return bool(KiroCrewConfig.load().mcp_gateway.event_subscriptions.enabled)
    except Exception:
        logger.debug("event subscriptions switch unreadable; subscribe not listed", exc_info=True)
        return False


def _remote_on() -> bool:
    """Whether remote servers' events are on too (fails to off; never raises)."""
    try:
        from kiro_crew.config import KiroCrewConfig

        subs = KiroCrewConfig.load().mcp_gateway.resource_subscriptions
        return bool(subs.enabled and subs.remote_enabled)
    except Exception:
        logger.debug("remote subscriptions switch unreadable; text says local", exc_info=True)
        return False


def advertised() -> list[dict[str, Any]]:
    """``schemas()`` while the switch is on, else nothing."""
    switch_on = loaded_binding("kiro_crew.mcp_tools.automation_subscribe", "_switch_on", _switch_on)
    return schemas(remote=_remote_on()) if switch_on() else []
