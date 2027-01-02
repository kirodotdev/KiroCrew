"""The dashboard slot of a channel conversation whose turn is running now.

A channel conversation gets its dashboard slot from the reconcile pass
(:mod:`kiro_crew.dashboard.channel_slots`), which surfaces what it finds on disk. Slack
writes the person's message before its turn runs and surfaces the conversation then. A
Discord conversation writes the message when its turn is admitted, in a task, so a
change card the first message's turn asks for can arrive before the transcript or the
next pass, with no slot to live in (``guide._resolve_agent_caller`` resolves the caller
through the slot, and the card lives in it).

:func:`surface_running` runs the same pass with that conversation counted as active
now (:func:`stamped_listing`): a new conversation gets its slot, bound to the session
and under the agent the session runs, even when nothing is written yet; a closed tab
reopens, as the turn's write would reopen it. A slot surfaced before its conversation
had a title shows the channel's name until the title is stored, and its next save
adopts that title (``slot_persistence.metadata_line.adopt_stored_channel_title``). A
``temporary`` or ``incognito`` conversation gets none. Only ``guide_channel_origin``
calls it, for a turn the owner's own channel message opened.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The reconcile window when the config cannot be read (``DashboardConfig``'s default).
_DEFAULT_WINDOW_MINUTES = 30


def stamped_listing(
    sessions: list[dict[str, Any]], live_key: str, now: float
) -> tuple[str, list[dict[str, Any]]]:
    """``(stem, listing)``: *sessions* with *live_key*'s conversation active at *now*.

    The stem is ``""`` and the listing unchanged when there is no live key. Its row is
    added when no transcript is listed for it yet, else its ``modified`` is raised to
    *now*: the person's message is the conversation's newest activity, written or not.
    """
    if not live_key:
        return "", sessions
    from kiro_crew.history import _safe_key

    stem = _safe_key(live_key)
    out: list[dict[str, Any]] = []
    listed = False
    for row in sessions:
        if row.get("key", "") == stem:
            listed = True
            row = {**row, "modified": max(float(row.get("modified", 0) or 0), now)}
        out.append(row)
    if not listed:
        out.append({"key": stem, "modified": now})
    return stem, out


def running_agent(state: Any, session_key: str) -> str:
    """The agent *session_key* runs under, or ``""``."""
    sessions = getattr(state, "sessions", None)
    try:
        return str(sessions.get_agent(session_key) or "") if sessions is not None else ""
    except Exception:
        logger.debug("could not read the agent of %s", session_key, exc_info=True)
        return ""


async def surface_running(state: Any, session_key: str) -> bool:
    """Surface the dashboard slot of channel conversation *session_key*; whether it has one.

    For a conversation whose turn is running now. Nothing is surfaced with
    ``dashboard.surface_channel_sessions`` off or for a ``temporary`` or ``incognito``
    conversation.
    """
    from kiro_crew.dashboard.channel_slots import linked_channel_slot, reconcile_channel_slots
    from kiro_crew.dashboard.handlers._shared import _probe_persisted_session
    from kiro_crew.dashboard.slot_persistence.restore_inputs import _load_restore_cfg
    from kiro_crew.messaging.upload_gate import session_is_restricted

    if linked_channel_slot(state, session_key) is not None:
        return True
    cfg = await asyncio.to_thread(_load_restore_cfg)
    dashboard = getattr(cfg, "dashboard", None)
    if dashboard is not None and not getattr(dashboard, "surface_channel_sessions", True):
        return False
    if await session_is_restricted(
        state, session_key, persisted_probe=_probe_persisted_session, unknown_denies=False
    ):
        return False
    window = int(getattr(dashboard, "restore_window_minutes", _DEFAULT_WINDOW_MINUTES))
    try:
        await reconcile_channel_slots(state, window, live_key=session_key)
    except Exception:
        logger.warning("could not surface the running conversation %s", session_key, exc_info=True)
        return False
    return linked_channel_slot(state, session_key) is not None
