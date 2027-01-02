"""Whether a channel's words may run on a session: the Slack channels whose agent a
turn must run on, the agent one of them requires that the session does not run, and the
refusal a session shows when they may not."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.dashboard.slot_queue_repository import UNREADABLE_SOURCE_CHANNEL
from kiro_crew.platform import redact_log_via_context

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger, sel


def _channels_judging_turn(turn, slot) -> tuple[str, ...]:
    """The Slack channels whose configured agent a turn must run on.

    The channels a producer stamped win, whatever the slot is linked to now.
    A stamp is a restriction, so it is judged even on a turn that lost its
    channel-origin flag (a queued reply restored after a restart). A
    channel-origin turn nobody stamped falls back to the slot's linked channel.
    """
    stamped = getattr(turn, "_directive_source_channels", ()) or ()
    if isinstance(stamped, tuple):
        channels = tuple(ch for ch in stamped if isinstance(ch, str) and ch)
        if channels:
            return channels
    if not getattr(turn, "_directive_channel_origin", False):
        return ()
    if getattr(slot, "_slack_linked", False):
        linked = getattr(slot, "_slack_channel", "")
        if isinstance(linked, str) and linked:
            return (linked,)
    return ()


async def _source_channel_mismatch(channels: tuple[str, ...], slot, session_key: str) -> str | None:
    """The agent one of *channels* requires that *slot* does not run, or None.

    ``"<unknown>"`` when it cannot be named, including a restored source channel
    that could not be read. Judged against the execution record the turn will
    run on, read off the loop.
    """
    from kiro_crew.slack.handler import linked_slot_channel_mismatch

    for channel in channels:
        if channel == UNREADABLE_SOURCE_CHANNEL:
            return "<unknown>"
        required = await linked_slot_channel_mismatch(channel, slot, session_key)
        if required is not None:
            return required
    return None


def _refuse_channel_turn(slot, operation: str) -> None:
    """Log, audit and tell the session that a channel's words were not run."""
    from kiro_crew.dashboard import gateway_notice as gn

    logger.warning(
        "refusing a channel message on slot %s: its agent is not the channel's",
        redact_log_via_context(slot.key),
    )
    sel().log_api_access(
        caller=f"slot={slot.key}",
        operation=operation,
        outcome="denied",
        source="channel_agent_pinned",
        resources=f"slot={slot.key}",
        error="channel message on a session off its Slack channel's agent",
    )
    slot.append(
        "notice",
        "⚠ A message from a Slack channel was not run: this session's agent is"
        " not the agent that channel uses.",
        "msg msg-info",
        meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_CHANNEL_MESSAGE_NOT_RUN),
    )
