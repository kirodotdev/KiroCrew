"""Which chat asked for an owner action, and whether its owner can be asked there.

The request route reads the asking chat only from the session the transport attests
(:func:`kiro_crew.member_memory_auth.session_key_is_attested`): ``kirocrew-core`` sends the
key its strict gate verified, or none. The answer is one of:

* :data:`OWNER_CHAT`: a dashboard chat the owner created and drives, on a turn the owner
  sent there (``deny_override.slot_is_owners`` and ``turn_is_owners``): a card is shown in it;
* :data:`CHANNEL`: a messaging channel conversation, or one whose turn runs a session it
  resumed: the channel's own owner prompt asks;
* :data:`ABSENT`: no owner is present to ask: a sub-agent, a scheduled run, a chat's
  background turn, a session with no live chat, or a call with no verified session at
  all. Only a standing grant can cover it;
* :data:`NOT_OWNER`: a chat that is not the owner's to answer for: an app's own chat, or a
  turn a teammate sent;
* :data:`UNATTRIBUTABLE`: a session was named, but the transport does not attest it.

:func:`turn_sender` says who sent the asking turn, for the audit row of a yes no person
gave in it (a standing grant, the chat's mode, a question-free read).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from kiro_crew.owner_actions.model import SYSTEM, UNKNOWN_CALLER, Answerer

OWNER_CHAT = "owner_chat"
CHANNEL = "channel"
ABSENT = "absent"
NOT_OWNER = "not_owner"
UNATTRIBUTABLE = "unattributable"


@dataclass(frozen=True)
class AskingChat:
    """The verified asking chat: its class, its session key and its dashboard slot key."""

    kind: str
    session_key: str = ""
    slot_key: str = ""
    why: str = ""


def _classify_slot(state: Any, session_key: str) -> AskingChat:
    from kiro_crew.dashboard.deny_override import slot_is_owners, turn_is_owners
    from kiro_crew.dashboard.session_control import UNATTENDED_SLOT_PREFIXES, caller_slot_key
    from kiro_crew.messaging.link import channel_driver, channel_namespace_of

    if session_key.startswith("subagent:"):
        return AskingChat(ABSENT, session_key, why="a sub-agent")
    if channel_namespace_of(session_key):
        return AskingChat(CHANNEL, session_key, why="a channel conversation")
    slot_key = caller_slot_key(state, session_key)
    slot = state.get_slot(slot_key) if slot_key else None
    driver = channel_driver(session_key)
    if (
        channel_namespace_of(driver)
        and not getattr(slot, "turn_running", False)
        and not getattr(slot, "_app", "")
    ):
        # A channel conversation resumed this session and its turn runs it now: the
        # person is there, not in the tab.
        return AskingChat(
            CHANNEL, driver, slot_key if slot is not None else "", why="a channel conversation"
        )
    if not slot_key or slot is None:
        return AskingChat(ABSENT, session_key, why="no open chat")
    if slot_key.startswith(UNATTENDED_SLOT_PREFIXES):
        return AskingChat(ABSENT, session_key, slot_key, why="a scheduled run")
    if getattr(slot, "_app", ""):
        return AskingChat(NOT_OWNER, session_key, slot_key, why="an app's own chat")
    linked = str(getattr(slot, "linked_session_key", "") or "")
    if getattr(slot, "_turn_channel_origin", False) and channel_namespace_of(linked):
        return AskingChat(CHANNEL, linked, slot_key, why="a channel conversation")
    if not getattr(slot, "turn_running", False):
        return AskingChat(ABSENT, session_key, slot_key, why="no running turn")
    if slot_is_owners(slot) and turn_is_owners(slot):
        return AskingChat(OWNER_CHAT, session_key, slot_key)
    if getattr(slot, "_turn_user_sent", False) is True:
        # A person sent the turn, and it was not the owner: a teammate.
        return AskingChat(NOT_OWNER, session_key, slot_key, why="a teammate's turn")
    return AskingChat(ABSENT, session_key, slot_key, why="a background turn")


def asking_slot(state: Any, chat: AskingChat) -> Any:
    """The dashboard slot of *chat*, or for a sub-agent the chat that started it; ``None``
    for none. Never raises."""
    from kiro_crew.dashboard.session_control import caller_slot_key

    try:
        if chat.session_key.startswith("subagent:"):
            # The one resolver of a sub-agent's chat, which routes its cards there too.
            from kiro_crew.dashboard.handlers.files import _subagent_parent_session_key

            parent = _subagent_parent_session_key(state, chat.session_key)
            slot_key = caller_slot_key(state, parent) if parent else ""
        else:
            slot_key = chat.slot_key
        return state.get_slot(slot_key) if slot_key else None
    except Exception:  # noqa: BLE001 - a chat that cannot be read has no slot
        return None


def run_follows_owner(state: Any, chat: AskingChat) -> bool:
    """For a sub-agent's *chat*: whether a mode may answer for its live run, by the run's
    own origin (``answering_mode.run_takes_mode``): its spawn tree started from a turn
    that follows the mode of the owner's dashboard chat. Never one a card's, an app's, a
    channel's or a teammate's turn started, whatever turn that chat runs now. ``False``
    for a run it cannot find. Never raises."""
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.deny_override import live_run_on

    try:
        info = live_run_on(state, chat.session_key)
        if info is None:
            return False
        root = answering_mode.followed_session(info, state)
        return (
            bool(root)
            and str(root).startswith("dashboard:")
            and answering_mode.run_takes_mode(info, root)
        )
    except Exception:  # noqa: BLE001 - a run that cannot be read follows nobody
        return False


def turn_sender(state: Any, chat: AskingChat) -> Answerer:
    """Who sent the turn *chat* asks in (for a sub-agent, its chat's turn).

    The machine owner, by the subject of their own token, on their own turn
    (:data:`OWNER_CHAT`, or ``slot_is_owners`` and ``turn_is_owners`` on the chat a sub-agent
    runs for); on any other turn a person sent, the principal id of the person whose row
    opened it (``decisions.running_turn_initiator``: a row's author stamp carries no
    subject); :data:`SYSTEM` for a turn no person sent; ``unknown`` for a session the
    transport does not attest. A sub-agent's is the machine owner only for a run their
    own turn's mode reaches (:func:`run_follows_owner`), else :data:`SYSTEM`, whatever
    turn its chat runs now. Never raises.
    """
    from kiro_crew.dashboard.deny_override import slot_is_owners, turn_is_owners
    from kiro_crew.shared_crew.decisions import running_turn_initiator
    from kiro_crew.shared_crew.owner import owner_subject

    if chat.kind == UNATTRIBUTABLE:
        return Answerer(caller=UNKNOWN_CALLER)
    if chat.session_key.startswith("subagent:"):
        if not run_follows_owner(state, chat):
            return SYSTEM
        return Answerer(caller=owner_subject() or UNKNOWN_CALLER, host_owner=True)
    owners_turn = chat.kind == OWNER_CHAT
    slot = asking_slot(state, chat)
    person = (
        slot is not None
        and getattr(slot, "turn_running", False) is True
        and getattr(slot, "_turn_user_sent", False) is True
    )
    if person and not owners_turn:
        owners_turn = slot_is_owners(slot) and turn_is_owners(slot)
    if not person and not owners_turn:
        return SYSTEM
    if owners_turn:
        return Answerer(caller=owner_subject() or UNKNOWN_CALLER, host_owner=True)
    try:
        principal = running_turn_initiator(slot)
        caller = principal.subject or ("" if principal.is_unknown else principal.id)
    except Exception:  # noqa: BLE001 - an unreadable row names nobody
        caller = ""
    return Answerer(caller=caller or UNKNOWN_CALLER, host_owner=False)


async def asking_chat(request: Any) -> AskingChat:
    """The chat *request* (an internal-secret request from ``kirocrew-core``) asks for."""
    from kiro_crew.dashboard.handlers._shared import _read_session_key
    from kiro_crew.member_memory_auth import session_key_is_attested

    session_key = _read_session_key(request)
    if not session_key:
        return AskingChat(ABSENT, why="no verified session")
    if not await asyncio.to_thread(session_key_is_attested, request, session_key):
        return AskingChat(UNATTRIBUTABLE, session_key, why="an unattested session")
    return _classify_slot(request.app["state"], session_key)


__all__ = [
    "ABSENT",
    "CHANNEL",
    "NOT_OWNER",
    "OWNER_CHAT",
    "UNATTRIBUTABLE",
    "AskingChat",
    "asking_chat",
    "asking_slot",
    "run_follows_owner",
    "turn_sender",
]
