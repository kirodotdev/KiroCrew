"""The native Slack path's ``!yolo`` command: on, off, renew and status.

While YOLO is per chat (Settings > Security) it reads and arms only the channel's own
YOLO (``slack.channel_yolo``); otherwise it is the gateway-wide grant, as ``/yolo`` is.

Composed onto :mod:`kiro_crew.slack.handler`; see
:mod:`kiro_crew.slack.handler_runtime`.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.slack.handler import (
        ConversationLog,
        SessionManager,
        SlackClientOps,
        describe_grant_lifetime,
        describe_new_grant,
        disable_yolo,
        is_yolo_mode,
        safety_override,
        sel,
        yolo_policy_permits,
    )


# ── !yolo on / !yolo off / !yolo renew ──
async def _bang_yolo(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
    off_fence: int | None = None,
) -> str:
    parts = cmd_text.split()
    from kiro_crew.slack import channel_yolo

    if channel_yolo.applies():
        # YOLO is per chat (Settings > Security): this channel's chat only.
        reply = await channel_yolo.run(
            parts[1].lower() if len(parts) >= 2 else "", channel, user_id, "!yolo"
        )
        await slack.post_message(channel, reply, reply_ts)
        return ""
    # Before any wait: an ``on`` sent before an off-switch never outlives it.
    if off_fence is None:
        off_fence = safety_override().off_epoch
    yolo_active = is_yolo_mode()
    if len(parts) >= 2 and parts[1].lower() == "off":
        # ``has_grant()``, NOT ``yolo_active``. The two ask different questions
        # and only one of them belongs here: ``is_yolo_mode`` is policy-filtered
        # ("may a tool be auto-approved"), while an explicit off asks "is there
        # something to tear down". While the governance verdict is momentarily
        # unknown the filtered answer is False, so this branch reported "already
        # off" and never called ``disable_yolo()`` -- and the retained grant then
        # resumed once the refresh settled, silently undoing the operator's
        # revocation. ``disable_yolo`` was already corrected to read
        # ``has_grant``; this is its CALLER, which was still gating it out.
        if safety_override().has_grant():
            from kiro_crew import kept_grants

            disable_yolo()
            sel().log_api_access(
                caller=user_id,
                operation="slack.yolo_mode",
                outcome="allowed",
                source="slack",
                resources="yolo_off",
            )
            reply = "🔒 YOLO mode disabled."
            if not await kept_grants.settle():  # the answer waits for the disk
                reply = f"{reply}\n⚠️ {kept_grants.NOT_SAVED}"
            await slack.post_message(channel, reply, reply_ts)
        else:
            # Nothing to tear down, but the off still fences a kept grant's restore
            # and an old YOLO's pending move to Trust (``disable_yolo``).
            await asyncio.to_thread(disable_yolo)
            await slack.post_message(channel, "YOLO mode is already off.", reply_ts)
    elif len(parts) >= 2 and parts[1].lower() == "on":
        from kiro_crew.dashboard import chat_yolo

        # On the loop, as every scope read is: a lapsed timed grant's expiry
        # callback stops background jobs through this loop.
        yolo_scope = chat_yolo.scope()
        # A ``--slack-only`` gateway has no Settings: there ``on`` arms the gateway grant.
        settings = chat_yolo.settings_served()
        if not yolo_active and yolo_scope == chat_yolo.SCOPE_CHAT:
            # Per chat since ``applies`` was read: this channel's own YOLO only.
            reply = await channel_yolo.run("on", channel, user_id, "!yolo")
            await slack.post_message(channel, reply, reply_ts)
        elif not yolo_active and settings and chat_yolo.pick_refused_off(yolo_scope):
            # Off in Settings: only Settings turns YOLO on, after its typed confirm.
            await asyncio.to_thread(
                chat_yolo.audit_off_refusal, user_id, "slack.yolo_mode", "yolo_on", source="slack"
            )
            await slack.post_message(channel, chat_yolo.YOLO_OFF_REPLY, reply_ts)
        elif not yolo_active and settings and yolo_scope == chat_yolo.SCOPE_OFF:
            # A policy deny, or a verdict still resolving, also reads as Off: never armed.
            await asyncio.to_thread(
                chat_yolo.audit_policy_refusal,
                user_id,
                "slack.yolo_mode",
                "yolo_on",
                source="slack",
            )
            await slack.post_message(
                channel, "🔒 YOLO mode is disabled by your organization's policy.", reply_ts
            )
        elif not yolo_active:
            # Off-loop like the sibling renew() below: activate() writes a
            # SEL event, and that filesystem I/O must not run on the loop.
            _result = await asyncio.to_thread(
                safety_override().activate, "slack", off_fence=off_fence
            )
            if not _result.active:
                # Arming can now be REFUSED -- an ``approval_modes`` deny of
                # ``yolo`` turns the mode off entirely. Reporting "enabled" over
                # a refused arm would tell the operator auto-approve is on while
                # every tool still stops to ask, and would audit it as allowed.
                #
                # NAME THE ACTUAL CAUSE. ``activate`` refuses for two different
                # reasons and they send the operator to two different places, so a
                # single message is wrong for one of them:
                #
                # | verdict   | why the arm failed                  | the reply          |
                # |-----------|-------------------------------------|--------------------|
                # | denied    | an admin's policy forbids           | the org's policy   |
                # | permitted | the audit, the kept record's save,  | no cause: it       |
                # |           | or a newer change while it saved    | cannot tell which  |
                #
                # Posting the policy line unconditionally would tell a solo
                # operator with no policy at all that a phantom organization had
                # blocked them, sending them hunting a file that does not exist
                # while the real fault went unnamed. The verdict is a memory read
                # (pushed when the ceiling was installed), so no thread.
                if not yolo_policy_permits():
                    _outcome, _error = "approval_mode_denied_by_policy", ("mode_disabled_by_policy")
                    _msg = "🔒 YOLO mode is disabled by your organization's policy."
                else:
                    from kiro_crew.safety_override import ARM_REFUSED_TEXT

                    _outcome, _error = "activation_failed", "activation_refused"
                    _msg = ARM_REFUSED_TEXT
                sel().log_api_access(
                    caller=user_id,
                    operation="slack.yolo_mode",
                    outcome=_outcome,
                    source="slack",
                    resources="yolo_on",
                    error=_error,
                )
                await slack.post_message(channel, _msg, reply_ts)
            else:
                sel().log_api_access(
                    caller=user_id,
                    operation="slack.yolo_mode",
                    outcome="allowed",
                    source="slack",
                    resources="yolo_on",
                )
                await slack.post_message(
                    channel,
                    f"🔓 YOLO mode enabled ({describe_new_grant(_result.ttl)}).",
                    reply_ts,
                )
        else:
            await slack.post_message(
                channel, f"YOLO mode is already on ({describe_grant_lifetime()}).", reply_ts
            )
    elif len(parts) >= 2 and parts[1].lower() == "renew":
        # renew() audits fail-closed with a synchronous SEL write; keep
        # that filesystem I/O off the event loop.
        # ``gateway --approval yolo``'s grant is the dashboard's only: not Slack's to renew.
        so = safety_override()
        result = None if so.is_cli_launch is True else await asyncio.to_thread(so.renew, "slack")
        if result is not None and result.renewed:
            sel().log_api_access(
                caller=user_id,
                operation="slack.yolo_mode",
                outcome="renewed",
                source="slack",
                resources="yolo_renew",
            )
            await slack.post_message(
                channel,
                f"🔓 YOLO mode renewed (auto-expires in {result.ttl // 60}min).",
                reply_ts,
            )
        else:
            if (
                result is not None
                and so.is_active() is True
                and (lifetime := describe_grant_lifetime()) != "off"
            ):
                reply = f"⚠ YOLO mode was not renewed. It is still on ({lifetime})."
            else:
                from kiro_crew.dashboard import chat_yolo

                reply = (
                    chat_yolo.off_reply() or "YOLO mode is not active. Use `!yolo on` to activate."
                )
            await slack.post_message(channel, reply, reply_ts)
    else:
        if yolo_active:
            status = f"ON 🔓 ({describe_grant_lifetime()})"
        else:
            status = "OFF 🔒"
        await slack.post_message(
            channel,
            f"YOLO mode: *{status}*. Use `!yolo on` / `!yolo off` / `!yolo renew`.",
            reply_ts,
        )
    return ""
