"""The one answer to "which approval mode is this chat's turn in".

:func:`effective_chat_mode` reads every place a mode lives (the gateway YOLO
grant, a chat's own YOLO, the slot's Trust and Reads flags, the KAS
approve-for-me keys) and returns one :class:`EffectiveMode`. Order, first match
wins: YOLO (the gateway grant that reaches the slot, then the chat's own) >
Trust > Reads > Approve for me > Normal.

It does not apply the slot, turn, card or Bot-limit gates
(``deny_override.slot_takes_chat_mode``, ``turn_follows_chat_mode``,
``_card_origin``, ``_no_auto_approve``): a caller that answers a card on the mode's
behalf applies those itself.

Approve for me is reported only where it can run (``approve_for_me.owner_allows``:
a KAS session the owner drives, permitted by policy); anywhere else the chat
reads as Normal, which is also what an "All chats: Approve for me" default falls
back to there.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

MODE_NORMAL = "normal"
MODE_TRUST_READS = "trust_reads"
MODE_APPROVE_FOR_ME = "approve_for_me"
MODE_TRUST = "trust"
MODE_YOLO = "yolo"

#: :attr:`EffectiveMode.yolo_scope` when the gateway-wide grant reaches the chat.
YOLO_GATEWAY = "gateway"
#: :attr:`EffectiveMode.yolo_scope` when the chat's own YOLO is live.
YOLO_CHAT = "chat"


@dataclass(frozen=True)
class EffectiveMode:
    """One chat's mode.

    *owner_set* is meaningful for ``MODE_TRUST`` only: the owner set it (a press,
    All chats, the start default, or a kept restore of one of those). *own_pick*
    says the chat's mode is its own pick, not the All chats default.
    """

    mode: str
    yolo_scope: str = ""
    owner_set: bool = False
    own_pick: bool = False


def _from_channel(slot: Any, channel_origin: bool) -> bool:
    return channel_origin or any(
        getattr(slot, name, False) is True
        for name in ("_turn_channel_origin", "_turn_channel_narrowed", "_turn_run_from_channel")
    )


def chat_yolo_reaches(
    slot: Any, *, channel_origin: bool = False, held: bool = False, any_turn: bool = False
) -> bool:
    """Whether the chat's own YOLO (``chat_yolo``) reaches a turn in *slot*.

    Only a person's chat (``slot_takes_chat_mode``, one mirrored to Slack included:
    never a cron, app or channel-bound slot), never a turn a channel opened or steered,
    and on a running turn only one that follows the chat's mode: the owner's own, a
    conductor's send, a cron delivery, a loop, a nudge, a sub-agent completion, a job's
    wake; never a card's, an app's or a teammate's (``turn_follows_chat_mode``).
    *any_turn* asks for work the chat started earlier, a sub-agent's or a workflow's,
    which its own start judged: whatever turn runs in the chat now says nothing of it. *held*
    is the stored-policy re-derive's read: it also counts a grant a ceiling install only
    masks (``chat_yolo.held``), so a re-derive inside the install writes no ``""`` (and
    no revocation) for it, and, as ``yolo_reaches``, never a job's wake that takes no
    grant.
    """
    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.deny_override import slot_takes_chat_mode, turn_follows_chat_mode

    try:
        read = chat_yolo.held if held else chat_yolo.live
        if not read(effective_session_key(slot)):
            return False
        from kiro_crew.dashboard.background_tasks import running_wake_takes_no_grant

        if held and running_wake_takes_no_grant(slot):
            return False
        if not slot_takes_chat_mode(slot):
            return False
        if any_turn:
            return not channel_origin
        if _from_channel(slot, channel_origin):
            return False
        return not getattr(slot, "running", False) or turn_follows_chat_mode(slot)
    except Exception:
        logger.debug("Could not read a chat's own YOLO", exc_info=True)
        return False


def effective_chat_mode(
    state: Any, slot: Any, turn: Any = None, *, channel_origin: bool = False
) -> EffectiveMode:
    """The approval mode *slot*'s turn is in. A memory read; never raises.

    *turn*, when given, supplies its ``_directive_channel_origin``. On an
    internal error the answer is Normal, the mode that approves nothing.
    """
    try:
        origin = channel_origin or getattr(turn, "_directive_channel_origin", False) is True
        own_pick = getattr(slot, "_mode_own_pick", False) is True
        from kiro_crew.safety_override import safety_override

        if safety_override().has_grant():
            if state.is_yolo_active() and state.yolo_reaches(slot, channel_origin=origin):
                return EffectiveMode(MODE_YOLO, YOLO_GATEWAY, own_pick=own_pick)
        elif chat_yolo_reaches(slot, channel_origin=origin):
            return EffectiveMode(MODE_YOLO, YOLO_CHAT, own_pick=own_pick)
        from kiro_crew.dashboard.slot_projection import live_trust_scope

        # An app's expiring scoped grant reads as Trust, as the picker shows it.
        scoped = bool(live_trust_scope(slot))
        if getattr(slot, "_trust", False) is True or scoped:
            owner = getattr(slot, "_trust_owner_set", False) is True
            return EffectiveMode(MODE_TRUST, owner_set=owner, own_pick=own_pick)
        if getattr(slot, "_trust_reads", False) is True:
            return EffectiveMode(MODE_TRUST_READS, own_pick=own_pick)
        from kiro_crew.dashboard import approve_for_me
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        if approve_for_me.reads_on(state, effective_session_key(slot)):
            return EffectiveMode(MODE_APPROVE_FOR_ME, own_pick=own_pick)
        return EffectiveMode(MODE_NORMAL, own_pick=own_pick)
    except Exception:
        logger.debug("Could not resolve a chat's approval mode", exc_info=True)
        return EffectiveMode(MODE_NORMAL)
