"""What the approval card of a Computer Use call says of the control the call acts on, and
which of these calls ask first in a chat on Approve for me (:func:`asks_first`).

The name is the app's own, read from the chat's last reading of that window in this
process (``computer_use/card_control.py``), never from the call. For a click at a point the
app is asked which control of that reading is there now. Only a call in the chat's own
session by its proven identity gets a name (:func:`_in_the_chat`), on a harness whose
sub-agent calls say whose they are: a sub-agent with a session of its own reads its windows
under one this card does not know, so its number is of a reading that is not the chat's.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.platform.governance import CU_MCP_SERVER

if TYPE_CHECKING:
    from kiro_crew.computer_use.card_control import Held, Judged, NamedControl

logger = logging.getLogger(__name__)

#: What the agent and the chat read of a call that was allowed and is not sent (:class:`NoRoom`).
NO_ROOM = (
    "too many allowed Computer Use calls never ran, so this one could not be held to the window"
    " the person was asked about. Close chats that used Computer Use and go on in a new one"
)


#: How long a card waits for the app to say which control is at the point of a click. One that takes
#: longer says that the control is not named.
LOOK_SECS = 0.5


class NoRoom(Exception):
    """What the person's yes is for cannot be kept, so the call was not sent."""


def _in_the_chat(event: Any, client: Any) -> bool:
    """Whether *event* is a Computer Use call in the chat's own session: the chat's, or that of a
    sub-agent which the engine runs there and which reads its windows there too."""
    from kiro_crew.browser_host_trust import chats_own_call

    return chats_own_call(event, client, CU_MCP_SERVER, or_helpers=True)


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


async def named_control(event: Any, client: Any, session_key: str) -> "NamedControl | None":
    """The control the card of *event* names, or ``None``. From memory, but for the control at the
    point of a click, which its app is asked for, for at most :data:`LOOK_SECS`. Never raises."""
    from kiro_crew.computer_use import card_control
    from kiro_crew.computer_use.types import TOOL_CLICK, TOOL_GET_STATE, TOOL_LAUNCH_APP

    # An app to open or a window to read is not looked for among those that were read.
    fresh = event.tool_name in (TOOL_LAUNCH_APP, TOOL_GET_STATE)
    if fresh or not _in_the_chat(event, client):
        return None
    try:
        args = _call(event)
        named = card_control.name_for(session_key, args.get("app"), args.get("element_index"))
    except Exception:
        logger.debug("a computer use call names no control", exc_info=True)
        return None
    if event.tool_name != TOOL_CLICK or args.get("element_index") is not None:
        return named
    try:
        from kiro_crew.computer_use.dispatch_pool import run_dispatch
        from kiro_crew.computer_use.tools import control_at_point

        look = functools.partial(control_at_point, args, session_key=session_key)
        found = await asyncio.wait_for(run_dispatch(look, lambda: None), LOOK_SECS)
    except Exception:
        logger.debug("the control at the point of a click is not known", exc_info=True)
        return named
    if found is None or (named is not None and not found.readings <= named.readings):
        return named  # the driver takes another window than the one read last
    return found


def card_fields(named: "NamedControl | None") -> dict[str, str]:
    """The card's fields for *named*. Text of another app: the caller redacts it, and a client
    shows it quoted."""
    if named is None or not named.app:
        return {}
    return {"computer_control": named.name, "computer_app": named.app}


def _yes(
    client: Any, event: Any, session_key: str, named: "NamedControl | Judged | None"
) -> "Held | None":
    """What tells the dispatcher that *event* was answered with a yes: always one for *named*,
    :class:`NoRoom` when it cannot be kept. A call that is for any needs one only while a call just
    like it, of an earlier turn, did not come yet. With no room it gets none, and the dispatcher
    refuses the call."""
    if named is not None:
        from kiro_crew.computer_use import card_control

        call = (session_key, event.tool_name, _call(event))
        held = card_control.hold(*call, named, client)
        if held is None:
            raise NoRoom(NO_ROOM)
        return held
    if not _in_the_chat(event, client):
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
    judged: "Judged | None" = None,
    /,
    **waivers: Any,
) -> Any:
    """Send a yes to *event*: the person's to a card, held to *named*, or the gateway's own, held
    to what :func:`asks_first` went by (*judged*), or else for any.

    Raises :class:`NoRoom`, and sends nothing, when what the yes is about cannot be kept."""
    held = _yes(client, event, session_key, judged if named is None else named)
    sent = False
    try:
        sent = await client.approve_tool(event.request_id, **waivers)
        return sent
    finally:
        if sent is False and held is not None:
            from kiro_crew.computer_use import card_control

            card_control.drop(session_key, held)


def _commits(event: Any, session_key: str) -> "tuple[bool, Judged | None]":
    """Whether *event*, a call in the chat's session, sends, deletes, pays or the like, and what
    says that it does not. With no room to keep that it counts."""
    from kiro_crew.computer_use import card_control, commit_rule

    call = (session_key, event.tool_name, _call(event))
    judged = commit_rule.judged(*call)
    if judged is None:
        return False, None
    asks = commit_rule.commits(*call) or not card_control.has_room(session_key)
    return asks, None if asks else judged


async def asks_first(turn: Any, event: Any) -> "tuple[bool, Judged | None]":
    """Whether *turn*'s chat is on Approve for me and *event* is a press for its person. The engine
    judges a sub-agent's call in the chat's own session as the chat's, so it counts as well.

    No verdict of the engine and no grant answers such a call. One that cannot be read
    counts: what it presses is not known. With a no comes what it was judged by: another call can
    read the window again before this one runs, and then it is judged again. Whoever lets the call
    through hands that to :func:`approve`.
    """
    from kiro_crew.dashboard import approve_for_me
    from kiro_crew.platform.governance_profiles import pinned_profile_snapshot, profile_pin

    session_key = turn.session_key
    if turn._grant or not _in_the_chat(event, turn.client):
        return False, None
    try:
        with pinned_profile_snapshot(await asyncio.to_thread(profile_pin)):
            on = approve_for_me.reads_on(turn.state, session_key)
    except Exception:
        # The engine's verdict is not taken then either (``_approve_for_me_allows``).
        logger.warning("could not read the approval mode of a chat", exc_info=True)
        return False, None
    if not on:
        return False, None
    try:
        return await asyncio.to_thread(_commits, event, session_key)
    except Exception:
        logger.warning("could not read what a computer use call presses; it asks", exc_info=True)
        return True, None
