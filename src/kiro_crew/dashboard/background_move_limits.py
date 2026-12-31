"""Whether Kiro Crew's own limits would stop the job a tool call moves to, asked before
Kiro Crew moves the call by itself (``acp.kas_steer_move``, through
``bt.STORE.stops_at_once``).

The limits, and the stops this has to agree with, are in ``dashboard.background_tasks``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_grant_end
from kiro_crew.dashboard import background_tasks as limits


def stops_at_once(state: Any) -> Callable[[str, str], bool]:
    """``bt.STORE.stops_at_once``: the stops of ``limits._on_any_change``, for a call.

    The time-limited grant that approved the call (or, for a cron run or a sub-agent, may
    have) is over, and no Trust of the chat approves it. How many jobs run stops none. A call
    left in its turn goes on.
    """

    def stops(session_id: str, tool_call_id: str) -> bool:
        own = bt.STORE.session_key_of(session_id)
        if background_grant_end.trust_holds(state, own, tool_call_id):
            return False
        noted = limits._GRANT_CALLS.get(tool_call_id)
        card = limits._CARD_CALLS.get(tool_call_id)
        if noted is None and card is not None:
            swept = limits._swept_chat(state, card)
            noted = None if swept is None else (swept, False)
        if noted is not None:
            chat, ended = noted
            return (ended or not limits._timed_for(chat)) and not limits._permanent_for(chat)
        since = limits._run_started(state, session_id)
        return (
            since is not None and limits._GRANT_ENDED_AT[0] > since and not limits._timed_for(own)
        )

    return stops


def install(state: Any) -> Callable[[], None]:
    """Answer ``bt.STORE.stops_at_once`` for *state*; the returned call ends that."""
    bt.STORE.stops_at_once = stops_at_once(state)

    def uninstall() -> None:
        bt.STORE.stops_at_once = bt.never_stops

    return uninstall
