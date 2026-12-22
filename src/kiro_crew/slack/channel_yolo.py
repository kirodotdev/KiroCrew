"""Slack's ``/yolo`` and ``!yolo`` while YOLO is per chat (Settings > Security).

With YOLO per chat, ``on`` arms the grant for the channel the command ran in and
nothing else (``dashboard.chat_yolo``, keyed by ``slack_channel_key``); ``renew``
arms a live one again, from now, through the same path; ``off`` ends it and any
other word reports it. A background run in that channel (cron,
task runner, app, loop) never takes it (``gateway_runtime.turn_approvals``).
With YOLO on the whole gateway the commands keep their gateway-wide meaning.
With YOLO off in Settings, ``on`` is refused (``chat_yolo.pick_refused_off``): only Settings
turns YOLO on, after its typed confirm; ``off`` and the status keep their
gateway-wide meaning. A ``--slack-only`` gateway serves no Settings
(``chat_yolo.settings_served``), so there ``on`` still arms the gateway grant.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)


def applies() -> bool:
    """Whether ``/yolo`` means this channel only: YOLO is set per chat.

    Read from the per-chat selection, not the policy-masked scope, so an ``off``
    sent while a policy denies ``yolo`` still ends the channel's kept grant.
    """
    from kiro_crew.dashboard import chat_yolo

    return chat_yolo.per_chat_selected()


def live(channel: str) -> bool:
    """Whether *channel* holds its own live YOLO now. Read per permission request."""
    from kiro_crew.dashboard import chat_yolo

    return bool(channel) and chat_yolo.live(chat_yolo.slack_channel_key(channel))


async def run(arg: str, channel: str, caller: str, command: str) -> str:
    """Do ``/yolo <arg>`` for *channel*'s chat and return the reply text."""
    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.safety_override import yolo_policy_permits
    from kiro_crew.sel import sel

    key = chat_yolo.slack_channel_key(channel)
    if not key:
        return "❌ Run this in the channel whose chat you want in YOLO."
    if arg == "renew" and not chat_yolo.live(key):
        return f"YOLO mode is *OFF* for this channel; nothing to renew. Usage: `{command} on`"
    saved = chat_yolo.Saved()
    if arg in ("on", "renew"):
        # A renewal is a new arm from now: the same policy limit, audit and save.
        if not await asyncio.to_thread(chat_yolo.arm, key, f"slack:{channel}", saved=saved):
            if not yolo_policy_permits():
                return "🔒 YOLO mode is disabled by your organization's policy."
            # ``arm`` answers False for a refused audit, a record the disk did not
            # save, or a newer change, and cannot say which: name none of them. A
            # refused save of this arm may also have dropped a live grant's record,
            # so say so.
            reply = "❌ YOLO mode was not turned on for this channel. Try again."
            if not saved.ok:
                from kiro_crew import kept_grants

                reply = f"{reply}\n⚠ {kept_grants.NOT_SAVED}"
            return reply
        if arg == "renew":
            reply = "🟢 YOLO mode *renewed* for this channel only."
        else:
            reply = (
                "🟢 YOLO mode *ON* for this channel only. It approves the tool calls "
                "that would ask; deny rules you turned on still refuse here."
            )
    elif arg == "off":
        await asyncio.to_thread(chat_yolo.end, key, reason="slack", saved=saved)
        reply = "🔴 YOLO mode *OFF* for this channel. Tools require approval."
    else:
        state = "ON 🟢" if chat_yolo.live(key) else "OFF 🔴"
        reply = (
            f"YOLO mode is *{state}* for this channel (YOLO is set per chat).\n"
            f"Usage: `{command} on|off|renew`"
        )
    if not saved.ok:
        from kiro_crew import kept_grants

        # In force now; a restart may not keep it, as the dashboard's pick says.
        reply = f"{reply}\n⚠ {kept_grants.NOT_SAVED}"
    try:
        sel().log_api_access(
            caller=caller,
            operation="slack.yolo_mode",
            outcome="allowed",
            source="slack",
            resources=f"yolo_{arg or 'status'}, scope:chat, channel:{channel}",
        )
    except Exception:
        logger.warning("SEL audit failed for a channel YOLO command", exc_info=True)
    return reply
