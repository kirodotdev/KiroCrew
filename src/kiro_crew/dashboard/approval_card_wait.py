"""What a dashboard turn's approval card is owed while its Slack copy waits to be posted.

Slack can refuse the copy with a 429 for up to a minute (``slack.retry.post_card``). The
card in the dashboard is answerable all that time, so the prompt
(``chat_turn/permission_prompt.py``) asks here, during the wait, whether the copy may still
go up.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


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
