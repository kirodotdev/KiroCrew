"""What the approval card of a Computer Use call says of the control the call acts on.

The name is the app's own, read from the chat's last reading of that window in this
process (``computer_use/card_control.py``), never from the call. Only the chat's own call
by its proven identity gets one, on a harness whose sub-agent calls say whose they are: a
sub-agent reads its windows under a session this card does not know, so its number is of
a reading that is not the chat's.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.platform.governance import CU_MCP_SERVER

if TYPE_CHECKING:
    from kiro_crew.computer_use.card_control import Held, NamedControl

logger = logging.getLogger(__name__)

#: What the agent and the chat read of a call that was allowed and is not sent (:class:`NoRoom`).
NO_ROOM = (
    "too many allowed Computer Use calls never ran, so this one could not be held to the window"
    " the person was asked about. Close chats that used Computer Use and go on in a new one"
)


class NoRoom(Exception):
    """What the person's yes is for cannot be kept, so the call was not sent."""


def _call(event: Any) -> "dict[str, Any]":
    """The arguments of *event*, as its server validates them. Raises for a call it refuses."""
    from kiro_crew.agent_sdk import mcp_call_arguments
    from kiro_crew.validation import (
        MCP_COMPUTER_SCHEMAS,
        coerce_mcp_tool_args,
        validate_tool_args,
    )

    schema = MCP_COMPUTER_SCHEMAS[event.tool_name]
    args = mcp_call_arguments(event, CU_MCP_SERVER, event.tool_name)
    # Text that stands for a number is read as one, as the server's own entry does.
    return validate_tool_args(coerce_mcp_tool_args(dict(args), schema, scalar_strings=True), schema)


def named_control(event: Any, client: Any, session_key: str) -> "NamedControl | None":
    """The control the card of *event* names, or ``None``. Memory only; never raises."""
    from kiro_crew.browser_host_trust import chats_own_call
    from kiro_crew.computer_use import card_control
    from kiro_crew.computer_use.types import TOOL_GET_STATE, TOOL_LAUNCH_APP

    # An app to open or a window to read is not looked for among those that were read.
    fresh = event.tool_name in (TOOL_LAUNCH_APP, TOOL_GET_STATE)
    if fresh or not chats_own_call(event, client, CU_MCP_SERVER):
        return None
    try:
        args = _call(event)
        return card_control.name_for(session_key, args.get("app"), args.get("element_index"))
    except Exception:
        logger.debug("a computer use call names no control", exc_info=True)
        return None


def card_fields(named: "NamedControl | None") -> dict[str, str]:
    """The card's fields for *named*. Text of another app: the caller redacts it, and a client
    shows it quoted."""
    if named is None or not named.app:
        return {}
    return {"computer_control": named.name, "computer_app": named.app}


def _yes(client: Any, event: Any, session_key: str, named: "NamedControl | None") -> "Held | None":
    """What tells the dispatcher that *event* was answered with a yes: always one for *named*,
    :class:`NoRoom` when it cannot be kept. A call without a card needs one only while a call just
    like it, of an earlier turn, did not come yet. With no room it gets none, and the dispatcher
    refuses the call."""
    if named is not None:
        from kiro_crew.computer_use import card_control

        call = (session_key, event.tool_name, _call(event))
        held = card_control.hold(*call, named.readings, client)
        if held is None:
            raise NoRoom(NO_ROOM)
        return held
    from kiro_crew.browser_host_trust import chats_own_call

    if not chats_own_call(event, client, CU_MCP_SERVER):
        return None
    try:
        from kiro_crew.computer_use import card_control

        call = (session_key, event.tool_name, _call(event))
        since_before = card_control.waits_since_before(*call)
        return card_control.hold(*call, None, client) if since_before else None
    except Exception:
        logger.debug("a computer use call gets no yes of its own", exc_info=True)
        return None


async def approve(
    client: Any,
    event: Any,
    session_key: str,
    named: "NamedControl | None" = None,
    /,
    **waivers: Any,
) -> Any:
    """Send a yes to *event*: the person's to a card, held to the readings of *named*, or the
    gateway's own, which is for any.

    Raises :class:`NoRoom`, and sends nothing, when what the card was about cannot be kept."""
    held = _yes(client, event, session_key, named)
    sent = False
    try:
        sent = await client.approve_tool(event.request_id, **waivers)
        return sent
    finally:
        if sent is False and held is not None:
            from kiro_crew.computer_use import card_control

            card_control.drop(session_key, held)
