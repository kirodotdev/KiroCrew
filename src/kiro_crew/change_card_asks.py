"""What the agent reads when automation asks for a change card.

A change card is raised from a turn a person sent, or from the turn that continues their
card (rfc-agent-self-change, "Who may ask, and who presses"). Every other caller is
refused at admission (``dashboard.handlers.guide._resolve_agent_caller``) with one of
:data:`NO_PERSON_ASKED_CODES`, and each card tool says the same sentence for all of
them, so the agent tells the person instead of retrying from another kind of turn.

A leaf module: the MCP shims and the gateway's routes both read it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

#: The admission codes that mean no person asked: a turn the person did not send (a
#: wake, a loop, a Bot's check-in, a card's reply, a conductor's worker), a scheduled
#: run or workflow step, a sub-agent, and an app.
NO_PERSON_ASKED_CODES: Final = frozenset(
    {"not_user_turn", "unattended_caller", "subagent_caller", "app_caller"}
)

NO_PERSON_ASKED: Final = (
    "Only a person can ask for a change to Kiro Crew. "
    "Tell the user what you found and let them ask in a chat."
)


def refusal_for(reply: Mapping[str, Any]) -> str | None:
    """The tool's answer when the gateway refused *reply*'s card because no person asked."""
    if not reply.get("error") or reply.get("code") not in NO_PERSON_ASKED_CODES:
        return None
    return f"Error: {NO_PERSON_ASKED} No card was shown."
