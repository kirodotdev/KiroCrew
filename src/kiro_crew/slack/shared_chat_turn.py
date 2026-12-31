"""A shared Slack user's ``chat`` turn: no tools, a session of their own.

``slack.shared_access.trust`` (or the user's ``trust_by_user`` entry) set to ``chat``
makes a listed person a plain conversation partner. The turn goes through the shared
channel pipeline (:func:`kiro_crew.messaging.dispatch.drive_turn`) with
``deny_all_tools`` and ``minimal_context``: the tool-less guest agent in an isolated
work directory, at INTERACTIVE with no decider and no grant, the posture the WeChat
and WeCom guest has. The pipeline carries the turn ceiling, the shutdown gate and the
refusal note for a backend that cannot run a tool-less turn. The session key belongs
to that person in that thread alone, so the owner's tooled session and other people
never share it.

shortcut: the turn is not written to the conversation log, so it is not in the
dashboard's chat history; add a ``persist`` adapter if shared ``chat`` users need a
record.
"""

from __future__ import annotations

import functools
from datetime import datetime, timezone
from typing import Any

from kiro_crew.messaging.dispatch import TOOLLESS_TURN_AGENT, ChannelTurn, drive_turn
from kiro_crew.messaging.driver import APPROVAL_INTERACTIVE
from kiro_crew.messaging.inbound_spool import InboundRoute
from kiro_crew.messaging.queue_drain import owner_token
from kiro_crew.slack.renderer import SlackRenderer
from kiro_crew.start_priority import StartPriority

#: Session keys of ``chat`` turns start with this, so no code that keys on the
#: ``slack:`` namespace (thread links, the dashboard mirror) ever picks one up.
CHAT_SESSION_PREFIX = "slack-chat"


def chat_session_key(user_id: str, channel: str, reply_ts: str) -> str:
    """The session a ``chat`` user's thread runs in: theirs, in that thread, nobody else's."""
    return f"{CHAT_SESSION_PREFIX}:{user_id}:{channel}:{reply_ts}"


async def _stamp_options(session_key: str, _raw: str) -> str | None:
    """The token a guest turn's OPTIONS control carries: its own session as the asker, so
    a click on it reaches this session and a click from anyone else's card does not.
    No transcript holds a guest turn, so the staleness check abstains on it."""
    from kiro_crew.slack.outbound import encode_options_token

    return encode_options_token(session_key, datetime.now(timezone.utc).isoformat())


def is_chat_session(session_key: str | None) -> bool:
    """Whether *session_key* is some ``chat`` user's guest session."""
    return bool(session_key) and str(session_key).startswith(f"{CHAT_SESSION_PREFIX}:")


def owns_chat_session(user_id: str, session_key: str | None) -> bool:
    """Whether *session_key* is one of *user_id*'s own ``chat`` sessions."""
    return bool(session_key) and str(session_key).startswith(f"{CHAT_SESSION_PREFIX}:{user_id}:")


#: The thread part of a flat DM's key (``slack.dm_single_session``): one session per
#: person in their 1:1 DM, whatever message started a thread.
FLAT_DM_THREAD = "dm"


async def run_shared_chat_turn(
    slack: Any,
    sessions: Any,
    channel: str,
    text: str,
    thread_ts: str | None,
    msg_ts: str,
    user_id: str,
    *,
    context_builder: Any = None,
    reactions_enabled: bool | None = None,
    show_thinking: bool | None = None,
    user_display_name: str | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    inbound_route: InboundRoute | None = None,
    flat_dm: bool = False,
    inbound_restricted: bool = False,
) -> None:
    """Run one tool-less turn for *user_id* and post the answer in the thread.

    *flat_dm* (``slack.dm_single_session`` in a 1:1 DM) keeps one session for the
    person and answers a top-level message at the channel root, as the owner's DM does.
    *reactions_enabled* and *show_thinking* unset read the live Slack settings.
    *inbound_route* is what a shutdown refusal spools, so a message refused while
    the gateway restarts is replayed rather than lost. *inbound_restricted* is the
    originating thread's no-persistence setting (incognito or temporary): then the
    message text is never spooled.
    """
    if reactions_enabled is None or show_thinking is None:
        # The gateway's live config, held in memory: no file read on the event loop.
        from kiro_crew.slack.handler import slack_cfg

        cfg = slack_cfg()
        if reactions_enabled is None:
            reactions_enabled = cfg.slack.reactions_enabled
        if show_thinking is None:
            show_thinking = cfg.slack_show_thinking(channel)
    reply_ts = thread_ts or msg_ts
    session_key = chat_session_key(user_id, channel, FLAT_DM_THREAD if flat_dm else reply_ts)
    renderer = SlackRenderer(
        slack,
        channel,
        thread_ts if flat_dm else reply_ts,
        react_ts=msg_ts,
        reactions_enabled=reactions_enabled,
        show_thinking=show_thinking,
        decider=None,
        user_id=user_id,
        uploads_allowed=False,
    )
    renderer.stamp_options = functools.partial(_stamp_options, session_key)
    await drive_turn(
        ChannelTurn(
            channel_type="slack",
            session_key=session_key,
            conversation_id=channel,
            agent=TOOLLESS_TURN_AGENT,
            user_text=text,
            renderer=renderer,
            approval_mode=APPROVAL_INTERACTIVE,
            owner=owner_token("slack", (user_id, channel, reply_ts)),
            decider=None,
            auto_approve_session=None,
            honor_auto_approve=False,
            minimal_context=True,
            deny_all_tools=True,
            audit_caller=f"slack:{user_id}",
            user_display_name=user_display_name,
            start_priority=start_priority,
            inbound_route=inbound_route,
            inbound_restricted=inbound_restricted,
        ),
        sessions=sessions,
        ctx_builder=context_builder,
    )


async def served_as_chat_user(
    slack: Any,
    sessions: Any,
    channel: str,
    text: str,
    thread_ts: str | None,
    msg_ts: str,
    user_id: str,
    *,
    review: bool,
    context_builder: Any = None,
    user_display_name: str | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    inbound_route: InboundRoute | None = None,
    inbound_restricted: bool = False,
    asker_key: str | None = None,
) -> bool:
    """Whether *user_id* is a ``chat`` user, whose message the native path handed off.

    The native path (``handle_message``: a queued message, an OPTIONS or modal
    answer, a review-mode channel, ``messaging.use_transport`` off) runs the owner's
    tooled agent, so a ``chat`` user's message goes to :func:`run_shared_chat_turn`
    instead. A review-mode channel holds every reply for the owner's sign-off, which
    the tool-less turn does not do, so there they get
    :data:`SHARED_CHAT_UNSERVED_TEXT` and nothing runs.
    """
    from kiro_crew.config.sections_slack import SHARED_TRUST_CHAT
    from kiro_crew.slack.handler import shared_trust_of
    from kiro_crew.slack.shared_access import SHARED_CHAT_UNSERVED_TEXT

    if shared_trust_of(user_id) != SHARED_TRUST_CHAT:
        return False
    if review:
        if slack is not None:
            await slack.post_message(channel, SHARED_CHAT_UNSERVED_TEXT, thread_ts or msg_ts)
        return True
    await run_shared_chat_turn(
        slack,
        sessions,
        channel,
        text,
        thread_ts,
        msg_ts,
        user_id,
        context_builder=context_builder,
        user_display_name=user_display_name,
        start_priority=start_priority,
        inbound_route=inbound_route,
        inbound_restricted=inbound_restricted,
        # An answer to a card from their flat DM's session goes back to that session.
        flat_dm=asker_key == chat_session_key(user_id, channel, FLAT_DM_THREAD),
    )
    return True
