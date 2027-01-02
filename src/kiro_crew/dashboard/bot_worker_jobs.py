# SPDX-License-Identifier: Apache-2.0
"""A Bot's worker has background jobs only while its own chat is in Trust.

A card in a turn that a job's end starts in a Bot's chat is declined unasked
(``background_tasks.wake_asks_nobody``), and the mode that answers there is the one the
worker's chat holds. A person can put that chat on another mode than its Bot's, and a
channel session of bot messaging always starts on Normal. So the session's start reads
the chat (:func:`chat_in_trust`, from ``agent_sdk.background_tasks``) beside the Bot's
own mode, and a chat that leaves Trust while its session has jobs is reloaded without
them (:func:`note_trust_lost`): its commands then stay in the turn, where a card is shown.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

NOTICE = (
    "Session reloaded because this chat's approval mode changed: its commands run as "
    "background jobs only in Trust. The conversation is kept."
)


def chat_in_trust(session_key: str) -> bool:
    """Whether every open chat on *session_key* is in Trust; no open chat is not.
    Safe on any thread."""
    from kiro_crew.dashboard.chat_trust_restart import booted_gateway
    from kiro_crew.dashboard.slot_approval_seed import _slots_on

    gateway = booted_gateway()
    slots = _slots_on(gateway[0], session_key) if gateway is not None else []
    return bool(slots) and all(slot._trust is True for slot in slots)


def note_trust_lost(slot: Any) -> None:
    """Called by *slot*'s mode setter when it takes Trust away. Safe on any thread.

    Every way a chat leaves Trust writes through that setter: a person's pick, the Bot's
    saved or edited mode, a creator's mode, a channel seat, a policy that denies Trust.
    """
    from kiro_crew.agent_sdk.background_tasks import session_jobs_record
    from kiro_crew.dashboard.chat_trust_restart import booted_gateway
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if getattr(slot, "agent", "") != MATE_WORKER_AGENT:
        return
    if not session_jobs_record(effective_session_key(slot)):
        return
    target = booted_gateway()
    if target is None:
        return
    try:
        target[1].call_soon_threadsafe(_reload_without_jobs, target[0], slot)
    except RuntimeError:
        pass  # the loop is closed: the gateway is going, and its jobs with it


def _reload_without_jobs(state: Any, slot: Any) -> None:
    """On the loop, past the change that took Trust away: one that gave it back again in
    the same pass leaves the session as it is."""
    from kiro_crew.dashboard.crewmate_worker_reload import schedule_reload

    if state._slots.get(slot.key) is slot and slot._trust is not True:
        schedule_reload(state, slot, notice=NOTICE)
