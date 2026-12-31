"""Where a change card was shown, in the words a card tool's next text uses.

A card that the owner's own Slack or Discord message asked for is posted in that
conversation as well as in the dashboard chat. The gateway's answer names the
channel in ``shown_in_channel`` (``dashboard.change_card_channel.card_raised``).
Every card tool's next text (``propose_change``, ``propose_hook`` and the Bot's
own proposals) names the place through this module. Then no tool tells the agent
that the card is in the dashboard chat when the user reads it in a channel.
The callers import it inside the function that words the answer, so a chat's
helper server loads it only once it shows a card
(``test/test_mcp_helper_after_first_calls_budget.py``).
"""

from __future__ import annotations

from typing import Any


def channel_name(answer: dict[str, Any]) -> str:
    """The channel that *answer*'s card was posted in, as a person names it; "" for none."""
    shown = answer.get("shown_in_channel")
    if shown == "slack":
        return "Slack"
    if shown == "discord":
        return "Discord"
    return ""


def card_place(answer: dict[str, Any]) -> str:
    """Where *answer*'s card is: ``in this Slack conversation``, or ``in this chat``."""
    channel = channel_name(answer)
    return f"in this {channel} conversation" if channel else "in this chat"
