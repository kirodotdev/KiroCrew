"""Kiro Crew's own job stop in a native Slack thread, which has no chat slot.

``slack.wake_turns.watch`` binds the thread's KAS session to its key in the job record.
From that key, ``dashboard.background_tasks.crew_stop`` gets here the provider to ask, and
``dashboard.background_stop_notices`` posts the thread's notices.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt

logger = logging.getLogger(__name__)


def bound_provider(state: Any, session_id: str) -> Any:
    """The provider of the session bound to *session_id*'s key, or None.

    None too when that key's session is another one by now: a replaced session's job is
    not asked of its successor.
    """
    try:
        provider = state.sessions.get_provider(bt.STORE.session_key_of(session_id))
        return provider if bt.provider_session(provider)[0] == session_id else None
    except Exception:  # noqa: BLE001 -- unreadable: nothing to ask
        return None


def thread_ready(state: Any, key: str) -> Callable[[str], Awaitable[bool]]:
    """The last check before a notice goes to the Slack thread of session *key*
    (``deliver_channel_text(ready=)``).

    A thread that gets no job-end turn gets nothing: one the dashboard disconnected, or
    one whose channel holds a wake reply (``wake_turns.hold_now``). Both are checked as
    the post goes out, after the Slack reconnect wait and the egress check.
    """
    from kiro_crew.slack.wake_turns import disconnected, hold_now

    async def ready(channel: str) -> bool:
        # The disconnect is read last and synchronously: no await sits between it and
        # the post.
        return not await hold_now(channel) and not disconnected(state.sessions, key)

    return ready


async def post_notice(state: Any, key: str, text: str) -> None:
    """Post *text* in the Slack thread of session *key*, if it is :func:`thread_ready`.
    Never raises."""
    from kiro_crew.dashboard.chat_compaction_notice import deliver_channel_text
    from kiro_crew.slack.format import escape_mrkdwn
    from kiro_crew.slack.thread_jobs import slack_display

    try:
        # The job's description is the agent's text: a credential its markup splits is
        # redacted as Slack shows it, and a mention in it notifies nobody.
        shown = escape_mrkdwn(slack_display(text))
        await deliver_channel_text(
            state,
            key,
            shown,
            tool_name="chat.background_job_notice",
            ready=thread_ready(state, key),
        )
    except Exception:  # noqa: BLE001 -- the job's record still says why it stopped
        logger.warning("background job notice not posted to %s", key, exc_info=True)
