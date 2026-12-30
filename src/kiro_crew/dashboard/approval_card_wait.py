"""What a dashboard turn's approval card is owed while its Slack copy waits to be posted.

Slack can refuse the copy with a 429 for up to a minute (``slack.retry.post_card``). The
card in the dashboard is answerable all that time, so the prompt
(``chat_turn/permission_prompt.py``) fires its hook event before the post, and asks here,
during the wait, whether the copy may still go up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any


def schedule_requested(
    state: Any, turn: Any, event: Any, *, slot_key: str, session_key: str
) -> asyncio.Task | None:
    """Fire the notify-only ``ApprovalRequested`` for a card that is now answerable.

    Its own task, never awaited here, so a hook cannot hold up or answer the card. The
    card's close fires ``ApprovalDecided`` after it, on whichever path decides the card.
    A turn a messaging channel started fires neither.
    """
    from kiro_crew.channel_host import card_notice
    from kiro_crew.hook_approval_events import schedule_approval_requested

    if turn._directive_channel_origin or card_notice.started_turn(slot_key):
        return None
    return schedule_approval_requested(state, event, session_key=session_key)


def mirror_left(state: Any, slot: Any, session_key: str) -> Callable[[], bool]:
    """A check that the Slack copy may not go where it was to go when this was called.

    True once the thread is disconnected or paused, or the Slack client that posts there
    was taken down or replaced: with its socket closed, a click on the copy reaches nobody.
    """
    from kiro_crew.dashboard.chat_utils import slack_mirror_is_paused

    def _place() -> tuple[Any, ...]:
        return (bool(slot._slack_linked), slot._slack_channel, slot._slack_thread_ts)

    client, place = state.slack_client, _place()

    def _left() -> bool:
        if state.slack_client is not client or _place() != place:
            return True
        return slack_mirror_is_paused(state, session_key)

    return _left
