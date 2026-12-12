"""A shared Slack user's ``chat`` turn: no tools, a session of their own.

``slack.shared_access.trust`` (or the user's ``trust_by_user`` entry) set to ``chat``
makes a listed person a plain conversation partner: the turn runs the tool-less
guest agent (:data:`TOOLLESS_TURN_AGENT`, ``deny_all_tools``) with ``minimal_context``
in an isolated work directory, the posture the WeChat and WeCom guest has. The
session key belongs to that person in that thread alone, so the owner's tooled
session and other people never share it.

This is the small, linear counterpart of ``handle_message_transport``: none of the
owner's machinery runs (script hooks, thread links, dashboard mirror, steering,
approval prompts, session Trust), because a tool-less turn has no use for it.
shortcut: the turn is not written to the conversation log, so it is not in the
dashboard's chat history or the context of a later turn beyond the session's own
memory; add that if shared ``chat`` users need a record.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.context import session_store_for_turn
from kiro_crew.executors import run_in_embed_pool
from kiro_crew.messaging.dispatch import charge_turn_failure
from kiro_crew.messaging.dispatch_tools import (
    TOOLLESS_TURN_AGENT,
    TOOLLESS_TURN_REFUSAL_NOTE,
    ToollessTurnUnavailable,
    _guest_spec_repair_count,
    _refuse_before_spawn_unless_toolless,
    _refuse_unless_toolless,
    _repair_toolless_spec,
    _toolless_spec_before_spawn,
    _toolless_turn_work_dir,
)
from kiro_crew.messaging.driver import APPROVAL_INTERACTIVE, TurnDriver
from kiro_crew.slack.renderer import SlackRenderer

logger = logging.getLogger(__name__)

#: Session keys of ``chat`` turns start with this, so no code that keys on the
#: ``slack:`` namespace (thread links, the dashboard mirror) ever picks one up.
CHAT_SESSION_PREFIX = "slack-chat"


def chat_session_key(user_id: str, channel: str, reply_ts: str) -> str:
    """The session a ``chat`` user's thread runs in: theirs, in that thread, nobody else's."""
    return f"{CHAT_SESSION_PREFIX}:{user_id}:{channel}:{reply_ts}"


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
    reactions_enabled: bool = True,
    show_thinking: bool = True,
    user_display_name: str | None = None,
    start_priority: Any = None,
) -> None:
    """Run one tool-less turn for *user_id* and post the answer in the thread.

    A backend or spec that cannot make the turn tool-less answers with the refusal
    note and starts nothing: refusing costs the person one reply, running it would
    cost the owner their machine.
    """
    from kiro_crew.agent_sdk.spec_hooks import acquire_with_token

    reply_ts = thread_ts or msg_ts
    session_key = chat_session_key(user_id, channel, reply_ts)
    renderer = SlackRenderer(
        slack,
        channel,
        reply_ts,
        react_ts=msg_ts,
        reactions_enabled=reactions_enabled,
        show_thinking=show_thinking,
        decider=None,
        user_id=user_id,
        uploads_allowed=False,
    )
    acquired = False
    client: Any = None
    try:
        await renderer.on_turn_start()
        authored = await _read_spec(session_key)
        repairs = _guest_spec_repair_count()
        if not authored:
            authored, repairs = await _repair_toolless_spec(sessions, session_key)
        _refuse_before_spawn_unless_toolless(session_key, authored)
        extra: dict[str, Any] = {} if start_priority is None else {"start_priority": start_priority}
        work_dir = await _work_dir(session_key)
        (client, is_new, resumed), _token = await acquire_with_token(
            sessions,
            session_key,
            agent=TOOLLESS_TURN_AGENT,
            channel_id=channel,
            crew_agent="",
            cwd=str(work_dir),
            **extra,
        )
        acquired = True
        await _refuse_unless_toolless(
            sessions,
            session_key,
            client,
            authored_before_spawn=authored,
            repairs_before_spawn=repairs,
        )
        memory_store = await session_store_for_turn(context_builder, session_key)
        full_message, _ = await run_in_embed_pool(
            context_builder.build_message,
            text,
            is_new,
            session_key,
            channel_id=channel,
            thread_ts=reply_ts,
            agent=TOOLLESS_TURN_AGENT,
            memory_store=memory_store,
            resumed=resumed,
            minimal_context=True,
            blocks_reads=True,
            runtime_source="slack",
            context_provider=client,
            user_display_name=user_display_name,
        )
        driver = TurnDriver(
            client,
            renderer,
            approval_mode=APPROVAL_INTERACTIVE,
            decider=None,
            deny_all_tools=True,
            audit_session_key=session_key,
            audit_agent=TOOLLESS_TURN_AGENT,
            undelivered_watch_key=session_key,
        )
        await driver.run(full_message)
        if not driver.completion_observed:
            await renderer.release_held_text()
        sessions.record_success(session_key)
    except ToollessTurnUnavailable as exc:
        logger.warning("slack chat turn refused for %s: %s", user_id, exc)
        await slack.post_message(channel, TOOLLESS_TURN_REFUSAL_NOTE, reply_ts)
    except Exception as exc:
        logger.exception("slack chat turn failed for %s", user_id)
        if acquired:
            await charge_turn_failure(
                sessions, session_key, exc=exc, provider=client, channel_type="slack"
            )
        await renderer.release_held_text()
        if not renderer.turn_finalized:
            await slack.post_message(
                channel, "That did not go through. Please try again.", reply_ts
            )
    finally:
        try:
            await renderer.close()
        finally:
            if acquired:
                sessions.release(session_key)


async def refused_on_native_path(slack: Any, channel: str, reply_ts: str, user_id: str) -> bool:
    """Whether *user_id* is a ``chat`` user, told so, on the native path.

    The native path (a review-mode channel, or ``messaging.use_transport`` off) runs
    tools through the owner's agent and has no tool-less turn, so a ``chat`` user is
    answered with :data:`SHARED_CHAT_UNSERVED_TEXT` and nothing runs.
    """
    from kiro_crew.config.sections_slack import SHARED_TRUST_CHAT
    from kiro_crew.slack.handler_runtime.access import shared_trust_of
    from kiro_crew.slack.shared_access import SHARED_CHAT_UNSERVED_TEXT

    if shared_trust_of(user_id) != SHARED_TRUST_CHAT:
        return False
    if slack is not None:
        await slack.post_message(channel, SHARED_CHAT_UNSERVED_TEXT, reply_ts)
    return True


async def _read_spec(session_key: str) -> bool:
    import asyncio

    return await asyncio.to_thread(_toolless_spec_before_spawn, session_key)


async def _work_dir(session_key: str) -> Any:
    import asyncio

    return await asyncio.to_thread(_toolless_turn_work_dir, session_key)
