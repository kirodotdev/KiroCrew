"""Whether the owner's own typed turn holds a scheduled job's session right now.

A person can follow up on a job's results in its dashboard tab. That turn runs on
the job's session key (``cron:<job_id>``), which classifies to the ``cron``
surface, so the profile bound there -- written for a run nobody watches -- would
judge every call the person's turn makes, hooks included (#61406).
``governance_profiles.resolve_active_scope`` asks :func:`owner_turn_holds` and
judges such a turn as the ``dashboard`` surface instead.

Only the mark the dashboard's authenticated send path sets counts: the running
turn's ``_turn_owner_sent`` (``chat_send``'s ``is_host_owner_dashboard_request``,
false for an agent-origin send; ``turn_entry`` writes it from the turn's own
dispatch, never from the slot or the message). Everything else keeps the ``cron``
profile: the job's run (``run_mode.own_turn``), a turn that hands back a
sub-agent's report (``cron_turn_agents``), an unattended context
(``hooks.unattended_turn``), a per-run key the tab does not run on, a teammate's
or channel-steered turn, and any lookup that cannot answer.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def owner_turn_holds(session_key: str, state: Any = None) -> bool:
    """Whether the owner's dashboard-typed turn is what runs on cron key *session_key* now.

    *state* is the dashboard state (the live one when ``None``). Never raises; any
    doubt answers ``False``, so the ``cron`` profile governs.
    """
    if not isinstance(session_key, str) or not session_key.startswith("cron:"):
        return False
    try:
        return _holds(session_key, state)
    except Exception:  # noqa: BLE001 -- an unanswered check keeps the cron profile
        logger.debug(
            "could not tell who holds %s; keeping the cron profile", session_key, exc_info=True
        )
        return False


def _holds(session_key: str, state: Any) -> bool:
    from kiro_crew import cron_turn_agents
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.deny_override import chat_slot_of, live_dashboard_state, turn_is_owners
    from kiro_crew.hooks import _UNATTENDED_TURN

    if _UNATTENDED_TURN.get() or run_mode.own_turn(session_key):
        return False
    slot = chat_slot_of(live_dashboard_state(state), session_key)
    if slot is None or getattr(slot, "running", False) is not True:
        return False
    if effective_session_key(slot) != session_key:
        return False
    if cron_turn_agents.report_runs(getattr(slot, "key", "")):
        return False
    if getattr(slot, "_turn_owner_sent", False) is not True:
        return False
    if getattr(slot, "_turn_teammate_sent", False) is True:
        return False
    return turn_is_owners(slot)
