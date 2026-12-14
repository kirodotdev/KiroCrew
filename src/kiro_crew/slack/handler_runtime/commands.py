"""The native Slack path's command surface: ``_handle_slash_command``'s dispatch over one
``_bang_<name>`` coroutine per owner and allowed-user ``!`` command, the sender gate and
``!compact`` routing ``_dispatch_before_turn`` calls, ``!compact`` itself, the ``sessions``
keyword predicate, and the ``spawn`` / ``run`` / ``cron`` keyword replies (whose text
lives in ``messaging.commands``).

Composed onto :mod:`kiro_crew.slack.handler`; see
:mod:`kiro_crew.slack.handler_runtime`.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.slack.handler import (
        _BANG_TO_SLASH,
        COMPACT_ACCOUNT_CHANGED_TEXT,
        SESSIONS_INCLUDE_ENDED_ARGS,
        STOP_DECLINED_COMPACTING_TEXT,
        ConfigReadError,
        ConfigWriteRefused,
        ConversationLog,
        CronService,
        KiroCrewConfig,
        SessionManager,
        SlackClientOps,
        SubagentManager,
        TaskRunner,
        UnknownMemoryStore,
        _dashboard_state,
        _discover_project_agents,
        _get_default_agent,
        _hydrate_thread_overrides,
        _hydrated_sessions,
        _is_bang_command,
        _is_slack_restricted,
        _list_all_agent_names,
        _mark_titled,
        _persist_channel_config,
        _read_thread_overrides,
        _reload_orch_cfg,
        _resolve_agent_name,
        _set_default_agent,
        _thread_agents,
        _thread_projects,
        _vc,
        agent_switch_target,
        bind_bot_memory,
        bot_label,
        bots_text,
        build_timing_footer,
        canonical_key,
        channel_handler,
        compact_unsupported_backend,
        compact_unsupported_reply,
        compaction_in_flight,
        config_local_path,
        config_path,
        consume_stop_declined,
        crew_bots,
        cron_command_reply,
        decline_stop,
        deprecation_warning_block,
        describe_grant_lifetime,
        describe_new_grant,
        disable_yolo,
        is_allowed_user,
        is_owner,
        is_sensitive_path,
        is_shared_listed,
        is_shared_user,
        is_slack_born,
        is_yolo_mode,
        logger,
        memory_binding_refusal,
        note_user_stop,
        overlay_pins,
        read_merged_config_files,
        redact_credentials,
        redact_exfiltration_urls,
        resolve_bot_name,
        run_config_write,
        safety_override,
        sel,
        shared_user_refused_for_session,
        slack_title_text,
        spawn_command_reply,
        task_command_reply,
        update_config_locked,
        yolo_policy_permits,
    )


async def _handle_slash_command(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None = None,
) -> str | None:
    """Dispatch owner-only ``!commands``.  Returns a string (even empty) if handled, None if not."""

    cmd = cmd_text.split()[0].lower()

    # ── Deprecation warning for all bang commands ──
    slash_equiv = _BANG_TO_SLASH.get(cmd)
    if slash_equiv:
        logger.warning("Deprecated bang command %s used — suggest %s", cmd, slash_equiv)
        warn_block = deprecation_warning_block(cmd, slash_equiv)
        await slack.post_blocks(channel, [warn_block], f"{cmd} is deprecated", reply_ts)

    handler = {
        "!yolo": _bang_yolo,
        "!stop": _bang_stop,
        "!voice": _bang_voice,
        "!agent": _bang_agent,
        "!dashboard": _bang_dashboard,
        "!link-to-dashboard": _bang_link_to_dashboard,
        "!ta": _bang_thread_agent,
        "!bot": _bang_bot,
        "!conductor": _bang_conductor,
        "!project": _bang_project,
        "!channel": _bang_channel,
        "!title": _bang_title,
        "!trust": _bang_trust,
    }.get(cmd)
    if handler is not None:
        return await handler(
            cmd_text,
            slack,
            sessions,
            channel,
            reply_ts,
            msg_ts,
            session_key,
            user_id,
            conversation_log,
        )

    # Catch-all: unrecognized ! command — post error instead of falling through to LLM
    await slack.post_message(
        channel,
        f"❌ Unknown command `{cmd}`. In a thread: `!stop`, `!bot`, `!trust`, `!title`, "
        "`!queue`, `!steer`, `!compact`.",
        reply_ts,
    )
    return ""


# ── !trust / !trust off / !trust status ──
async def _bang_trust(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    """Put this thread's session on Trust, or take it off (a shared user: own turns)."""
    from kiro_crew.slack import thread_trust

    # The session the thread's turns run on: a thread a dashboard chat was sent
    # to belongs to that chat's session, which the native path's key does not
    # name (the transport path has already resolved it to the same owner).
    owner = sessions.get_session_for_thread(reply_ts)
    if isinstance(owner, str) and owner and owner != canonical_key(reply_ts):
        session_key = owner
    parts = cmd_text.split(maxsplit=1)
    reply = await thread_trust.handle(
        parts[1] if len(parts) > 1 else "",
        state=_dashboard_state,
        session_key=session_key,
        channel=channel,
        reply_ts=reply_ts,
        user=user_id,
        shared=not is_owner(user_id),
        sessions=sessions,
    )
    await slack.post_message(channel, reply, reply_ts)
    return ""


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
) -> str:
    parts = cmd_text.split()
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
            await slack.post_message(channel, "YOLO mode is already off.", reply_ts)
    elif len(parts) >= 2 and parts[1].lower() == "on":
        if not yolo_active:
            # Off-loop like the sibling renew() below: activate() writes a
            # SEL event, and that filesystem I/O must not run on the loop.
            _result = await asyncio.to_thread(safety_override().activate, "slack")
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
                # | verdict   | why the arm failed          | where to look     |
                # |-----------|-----------------------------|-------------------|
                # | denied    | an admin's policy forbids   | the org's policy  |
                # | permitted | the fail-closed SEL audit   | the audit system  |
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
                    _outcome, _error = "activation_failed", "audit_unavailable"
                    _msg = "❌ Failed to activate YOLO mode (audit system unavailable)."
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
            await slack.post_message(
                channel, "YOLO mode is not active. Use `!yolo on` to activate.", reply_ts
            )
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


# ── !stop — defensive fallback (normally intercepted in events.py
#    _route_message before handle_message is called) ──
async def _bang_stop(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    force_stop = False
    if compaction_in_flight(sessions, session_key):
        force_stop = consume_stop_declined(session_key, user_id)
    if compaction_in_flight(sessions, session_key) and not force_stop:
        # Declined before the Stop is recorded: see slack/events.py. A repeat
        # within the window by the SAME presser is the second press and forces.
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!stop",
            tool_kind="command",
            outcome="compacting",
            metadata={"user": user_id, "channel": channel},
        )
        # Posted before the marker is armed: an undelivered warning plus an
        # armed escalation is a retry that hard-resets the session with this
        # user never told that it would. The post hands back the ts of what
        # landed, so a falsy one is a reply the user never saw.

        async def _say_declined() -> bool:
            return bool(await slack.post_message(channel, STOP_DECLINED_COMPACTING_TEXT, reply_ts))

        await decline_stop(session_key, user_id, _say_declined)
        return ""
    _stop_target = sessions.get_session_for_thread(reply_ts) or session_key
    if is_shared_listed(user_id):
        # Rechecked here: an await since the router's check may have relinked the
        # thread (slack.shared_access); a code channel's session is never stopped.
        if await shared_user_refused_for_session(user_id, _stop_target, reply_ts, channel):
            return ""
        if (sessions.get_session_for_thread(reply_ts) or session_key) != _stop_target:
            return ""
    from kiro_crew.messaging.queue_drain import entries_queued_by
    from kiro_crew.slack.events import _entry_owner

    # The caller's, not the thread's: every member of a thread queues and waits
    # under its one session key, the way events.py's ``!stop`` scopes it.
    _owner = _entry_owner(user_id, channel)
    await note_user_stop(sessions, _stop_target, _owner)
    has_session = sessions.has_session(session_key)
    if not has_session:
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!stop",
            tool_kind="command",
            outcome="no_session",
            metadata={"user": user_id, "channel": channel},
        )
        await slack.post_message(channel, "Nothing running.", reply_ts)
        return ""

    # Post ephemeral "Stopping…" block with Kill Now button
    from kiro_crew.slack.blocks import build_stopping_blocks

    await slack.post_ephemeral(
        channel,
        user_id,
        "Stopping…",
        blocks=build_stopping_blocks(session_key),
        thread_ts=reply_ts,
    )

    async def _on_soft() -> None:
        await slack.post_message(channel, "⏹ Execution stopped.", reply_ts)

    async def _on_hard() -> None:
        await slack.post_message(channel, "⛔ Execution stopped — session reset.", reply_ts)

    # ``preserve_queue`` with the force: the hard reset pops the session and
    # its queue, which in a shared thread holds co-tenants' messages;
    # ``stop_turn`` parks them for the successor instead.
    _kw = {"force": True, "preserve_queue": True} if force_stop else {}
    # Imported here: ``slack.events`` and ``slack.interactions`` import this module.
    from kiro_crew.slack import interactions
    from kiro_crew.slack.events import _queued_by, _unmark_dropped

    _orch = interactions._orch
    owned_by = entries_queued_by(_owner)
    # What the stop's own clear drops, read just before it, as the Stop buttons
    # do: a dropped message never reaches _dispatch_queued, so its ⏳ comes off
    # below. A forced stop drops nothing.
    dropping = [] if force_stop or _orch is None else _queued_by(_orch, session_key, owned_by)
    # No stop hold here, unlike the buttons: this ``!stop`` itself runs as the
    # turn ``_route_message`` registered on the thread's bare key, and every
    # Slack drain reads that key as busy until this turn ends.
    outcome = await sessions.stop_turn(
        session_key,
        owned_by=owned_by,
        on_soft=_on_soft,
        on_hard=_on_hard,
        **_kw,
    )
    if outcome != "compacting" and _orch is not None:
        _unmark_dropped(_orch, dropping)
    # "idle": no callback fired; a session still held is most often a prompt being built.
    if outcome == "idle":
        notice = "⏹ Execution stopped." if sessions.is_busy(session_key) else "Nothing running."
        await slack.post_message(channel, notice, reply_ts)
    elif outcome == "compacting":
        # The race decline arms the marker too: the reply promises that a
        # repeat forces, so the repeat must find one -- after the reply
        # landed, never before it, and only when the post returns the ts of
        # a message that really landed.

        async def _say_declined_race() -> bool:
            return bool(await slack.post_message(channel, STOP_DECLINED_COMPACTING_TEXT, reply_ts))

        await decline_stop(session_key, user_id, _say_declined_race)
    sel().log_tool_invocation(
        session_key=session_key,
        source="slack",
        tool_name="!stop",
        tool_kind="command",
        outcome=outcome,
        metadata={"user": user_id, "channel": channel},
    )
    return ""


# ── !voice on/off/global/<name> | engine/speed/pitch controls ──
async def _bang_voice(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    from kiro_crew.voice_reply import VALID_ENGINES, _validate_pitch, _validate_rate

    parts = cmd_text.split()
    arg = parts[1].lower() if len(parts) >= 2 else ""
    val = parts[2] if len(parts) >= 3 else ""
    if arg == "on":
        _vc.sessions.add(session_key)
        v = _vc.voices.get(session_key, _vc.default_voice)
        e = _vc.engines.get(session_key, _vc.default_engine)
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!voice",
            tool_kind="command",
            outcome="voice_on",
            metadata={"user": user_id, "channel": channel},
        )
        await slack.post_message(channel, f"\U0001f50a Voice ON — *{v}* ({e})", reply_ts)
    elif arg == "off":
        _vc.sessions.discard(session_key)
        for d in (_vc.voices, _vc.engines, _vc.rates, _vc.pitches):
            d.pop(session_key, None)
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!voice",
            tool_kind="command",
            outcome="voice_off",
            metadata={"user": user_id, "channel": channel},
        )
        await slack.post_message(channel, "\U0001f507 Voice OFF.", reply_ts)
    elif arg == "global" and val.lower() not in ("", "on", "off"):
        await slack.post_message(
            channel, "Use `!voice global on`, `!voice global off` or `!voice global`.", reply_ts
        )
    elif arg == "global":
        written: list[bool] = []

        def _apply(data: dict) -> dict:
            # `on`/`off` set the value; a bare `global` flips the file's value
            # under the write lock, so two overlapping toggles flip twice.
            vr = data.get("voice_reply")
            if not isinstance(vr, dict):
                vr = data["voice_reply"] = {}
            if val:
                vr["enabled"] = val.lower() == "on"
            else:
                vr["enabled"] = not bool(vr.get("enabled", False))
            written.append(vr["enabled"])
            return data

        # Persist FIRST, as the Voice modal and the dashboard's settings PUT do, so
        # the file stays the one source the live watcher re-reads and a restart
        # keeps. A failed write leaves the live flag as it was.
        try:
            await run_config_write(update_config_locked, config_path(), mutate=_apply)
        except (ConfigReadError, ConfigWriteRefused, OSError) as exc:
            logger.warning("Refusing to change global voice: %s", exc)
            # A refusal tells the owner what to fix; a read or write error can name a host path.
            why = str(exc) if isinstance(exc, ConfigWriteRefused) else "see the gateway log"
            await slack.post_message(
                channel,
                f"\u274c Voice global unchanged: the config was not saved ({why}).",
                reply_ts,
            )
            return ""
        _vc.global_enabled = written[-1]
        note = ""
        if overlay_pins("voice_reply", "enabled"):
            # Saved to config.json, but config.local.json's value is what applies.
            _vc.global_enabled = bool(
                read_merged_config_files(config_path(), config_local_path())
                .get("voice_reply", {})
                .get("enabled", False)
            )
            note = f" (saved {'on' if written[-1] else 'off'} to config.json; config.local.json sets voice_reply.enabled and takes precedence)"
        state = "ON \U0001f50a" if _vc.global_enabled else "OFF \U0001f507"
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!voice",
            tool_kind="command",
            outcome="voice_global_" + ("on" if _vc.global_enabled else "off"),
            metadata={"user": user_id, "channel": channel},
        )
        await slack.post_message(channel, f"Voice global: *{state}*{note}", reply_ts)
    elif arg == "engine" and val:
        eng = val.lower()
        if eng not in VALID_ENGINES:
            await slack.post_message(
                channel,
                f"\u274c Invalid engine. Use: {', '.join(sorted(VALID_ENGINES))}",
                reply_ts,
            )
        else:
            _vc.engines[session_key] = eng
            _vc.sessions.add(session_key)
            await slack.post_message(channel, f"\U0001f50a Engine set to *{eng}*.", reply_ts)
    elif arg == "speed" and val:
        validated = _validate_rate(val)
        _vc.rates[session_key] = validated
        _vc.sessions.add(session_key)
        await slack.post_message(channel, f"\U0001f50a Speed set to *{validated}*.", reply_ts)
    elif arg == "pitch" and val:
        validated = _validate_pitch(val)
        _vc.pitches[session_key] = validated
        _vc.sessions.add(session_key)
        await slack.post_message(channel, f"\U0001f50a Pitch set to *{validated}*.", reply_ts)
    elif arg and arg not in ("engine", "speed", "pitch"):
        voice_name = parts[1]  # preserve original case
        _vc.sessions.add(session_key)
        _vc.voices[session_key] = voice_name
        await slack.post_message(channel, f"\U0001f50a Voice set to *{voice_name}*.", reply_ts)
    else:
        on = session_key in _vc.sessions or _vc.global_enabled
        v = _vc.voices.get(session_key, _vc.default_voice)
        e = _vc.engines.get(session_key, _vc.default_engine)
        r = _vc.rates.get(session_key, _vc.default_rate)
        p = _vc.pitches.get(session_key, _vc.default_pitch)
        await slack.post_message(
            channel,
            f"\U0001f50a Voice: *{'ON' if on else 'OFF'}*\n"
            f"\u2022 Voice: *{v}* | Engine: *{e}*\n"
            f"\u2022 Speed: *{r}* | Pitch: *{p}*\n"
            "`!voice global on|off` voice in every thread (saved); "
            "while it is off, `!voice on|off` this thread\n"
            "`!voice <name>` `!voice engine <neural|generative|long-form>` "
            "`!voice speed <80%>` `!voice pitch <+10%>`",
            reply_ts,
        )
    return ""


# ── !agent <name> / !agent off — always global ──
async def _bang_agent(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    parts = cmd_text.split()
    if len(parts) == 1:
        name = _get_default_agent() or "kirocrew"
        await slack.post_message(
            channel,
            f"Current agent: *{name}*. Usage: `!agent <name>` or `!agent off`",
            reply_ts,
        )
        return ""
    if len(parts) != 2:
        await slack.post_message(channel, "Usage: `!agent <name>` or `!agent off`", reply_ts)
        return ""
    agent_name = parts[1]
    if agent_name.lower() in ("default", "off"):
        try:
            await run_config_write(_set_default_agent, "")
        except ValueError as e:
            await slack.post_message(channel, f"❌ {e}", reply_ts)
            return ""
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!agent",
            tool_kind="command",
            outcome="agent_reset",
            metadata={"user": user_id, "channel": channel},
        )
        await sessions.remove(session_key, forget_unused_start=True)
        await slack.post_message(channel, "🔄 Reset to default agent.", reply_ts)
        return ""
    resolved = await asyncio.to_thread(
        _resolve_agent_name, agent_name, _thread_projects.get(session_key)
    )
    if not resolved:
        names = await asyncio.to_thread(_list_all_agent_names)
        await slack.post_message(
            channel, f"❌ Unknown agent `{agent_name}`. Available: {names}", reply_ts
        )
        return ""
    try:
        await run_config_write(_set_default_agent, resolved)
    except ValueError as e:
        await slack.post_message(channel, f"❌ {e}", reply_ts)
        return ""
    sel().log_tool_invocation(
        session_key=session_key,
        source="slack",
        tool_name="!agent",
        tool_kind="command",
        outcome="agent_switch",
        metadata={"agent": resolved, "user": user_id, "channel": channel},
    )
    await sessions.remove(session_key, forget_unused_start=True)
    await slack.post_message(channel, f"🔄 Switched to agent: *{resolved}*", reply_ts)
    return ""


# ── !dashboard [duration] ──
async def _bang_dashboard(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    from kiro_crew.dashboard.token_auth import parse_duration
    from kiro_crew.slack.allowlist import send_dashboard_link

    parts = cmd_text.split()
    ttl = 3600
    if len(parts) >= 2:
        parsed = parse_duration(parts[1])
        if parsed is None:
            await slack.post_message(
                channel,
                "Usage: `!dashboard [<N>h|<N>m]` — e.g. `!dashboard 2h`, `!dashboard 30m`",
                reply_ts,
            )
            return ""
        ttl = parsed

    url = await send_dashboard_link(slack, user_id, ttl)
    if url:
        await slack.post_message(channel, "🔗 Dashboard link sent via DM.", reply_ts)
    else:
        await slack.post_message(channel, "❌ Failed to send dashboard link.", reply_ts)
    return ""


# ── !link-to-dashboard -- import Slack thread into dashboard ──
async def _bang_link_to_dashboard(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    if not is_allowed_user(user_id):
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="slack",
            tool_name="link_to_dashboard",
            tool_kind="command",
            outcome="denied",
            metadata={"user_id": user_id, "channel": channel, "reason": "not_allowed_user"},
        )
        await slack.post_message(channel, "Not authorized.", reply_ts)
        return ""
    if not _dashboard_state or not hasattr(_dashboard_state, "get_or_create_slot"):
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="slack",
            tool_name="link_to_dashboard",
            tool_kind="command",
            outcome="failure",
            metadata={"user_id": user_id, "channel": channel, "reason": "no_dashboard"},
        )
        await slack.post_message(channel, "Dashboard not available.", reply_ts)
        return ""
    if reply_ts == msg_ts:
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="slack",
            tool_name="link_to_dashboard",
            tool_kind="command",
            outcome="failure",
            metadata={"user_id": user_id, "channel": channel, "reason": "not_in_thread"},
        )
        await slack.post_message(
            channel, "Use this command inside a thread to import it.", reply_ts
        )
        return ""
    from kiro_crew.slack.code_channels.binding import AnchorHandoffRefused
    from kiro_crew.slack.interactions import (
        ChannelAgentMismatchError,
        _import_thread_to_slot,
        import_refusal,
    )

    try:
        slot = await _import_thread_to_slot(slack, _dashboard_state, channel, reply_ts)
    except (ChannelAgentMismatchError, AnchorHandoffRefused) as exc:
        notice, reason = import_refusal(exc)
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="slack",
            tool_name="link_to_dashboard",
            tool_kind="command",
            outcome="denied",
            metadata={"user_id": user_id, "channel": channel, "reason": reason},
        )
        await slack.post_message(channel, notice, reply_ts)
        return ""
    if not slot:
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="slack",
            tool_name="link_to_dashboard",
            tool_kind="command",
            outcome="failure",
            metadata={"channel": channel, "thread_ts": reply_ts, "reason": "empty_thread"},
        )
        await slack.post_message(channel, "Could not fetch thread history.", reply_ts)
        return ""
    sel().log_tool_invocation(
        session_key=slot.key,
        agent="kirocrew",
        source="slack",
        tool_name="link_to_dashboard",
        tool_kind="command",
        outcome="success",
        metadata={
            "slot": slot.key,
            "channel": channel,
            "thread_ts": reply_ts,
            "msg_count": len(slot.messages),
        },
    )
    await slack.post_message(
        channel,
        f"Imported {len(slot.messages)} messages to dashboard session *{slot.key}*. Thread is now linked.",
        reply_ts,
    )
    return ""


# ── !ta <name> / !ta off — thread-scoped agent ──
async def _bang_thread_agent(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    from kiro_crew.slack import thread_override_slots

    parts = cmd_text.split()
    # ``!bot <key>`` arrives here (from ``_bang_bot``) with a Crew Bot key it already
    # resolved: the key is kept as the thread's agent without the kiro agent lookup,
    # and the logs and the reply name ``!bot``.
    bot = bool(parts) and parts[0] == "!bot"
    _cmd = "!bot" if bot else "!ta"
    if len(parts) < 2:
        current = _thread_agents.get(session_key, "")
        if current:
            await slack.post_message(
                channel,
                f"Thread agent: *{current}*. `!ta off` to reset.",
                reply_ts,
            )
        else:
            await slack.post_message(
                channel,
                "No thread agent set. Usage: `!ta <name>` or `!ta off`",
                reply_ts,
            )
        return ""
    # A Bot key may hold spaces (a legacy key); ``!ta`` names are one word.
    agent_name = cmd_text.split(maxsplit=1)[1].strip() if bot else parts[1]
    # A Bot's key may be "default" (a stock Crew record): only ``!ta`` reads it as a reset.
    if not bot and agent_name.lower() in ("default", "off"):
        # A thread bound to a Bot's own memory keeps it: no reset (channel_crew).
        refusal = await memory_binding_refusal(session_key, None)
        if refusal:
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name=_cmd,
                tool_kind="command",
                outcome="agent_denied_memory_binding",
                metadata={"agent": "", "user": user_id, "channel": channel, "reason": refusal},
            )
            await slack.post_message(channel, f"❌ {refusal}", reply_ts)
            return ""
        _thread_agents.pop(session_key, None)
        if conversation_log:
            try:
                await asyncio.to_thread(
                    conversation_log.update_metadata, session_key, {"agent": ""}
                )
            except Exception:
                logger.debug("Failed to clear agent in conversation log", exc_info=True)
            # Before any further await: a hydration whose read began before this write
            # landed finds the count moved and reads again (handler_runtime/inbound.py).
            thread_override_slots.note_command_write()
        # Hydration prefers a recorded execution template over the cleared field, and reads
        # the old agent back if the write failed. Such a thread keeps a pin with no agent
        # set, so eviction cannot undo the reset, and so does one whose metadata cannot be
        # read back (None); only a read that shows nothing to restore releases the pin.
        read_back = await asyncio.to_thread(
            thread_override_slots.read_back, session_key, conversation_log, _read_thread_overrides
        )
        # Before the pin or the release, the thread is hydrated again and its agent cleared
        # again, with no await after the hydration: an evicted thread reads its project back,
        # and an agent that a hydration published from a read made before the write landed
        # is cleared.
        await _hydrate_thread_overrides(session_key, conversation_log)
        _thread_agents.pop(session_key, None)
        held = True
        if read_back is None or read_back[0]:
            held = thread_override_slots.pin(
                session_key, "agent", _hydrated_sessions, _thread_agents, _thread_projects
            )
        else:
            thread_override_slots.unpin(session_key, "agent")
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!ta",
            tool_kind="command",
            outcome="agent_reset",
            metadata={"user": user_id, "channel": channel, "scope": "thread"},
        )
        await sessions.remove(session_key, forget_unused_start=True)
        await slack.post_message(
            channel,
            "🔄 Thread agent reset." if held else thread_override_slots.unheld_reset_text("agent"),
            reply_ts,
        )
        return ""
    resolved: str | None = agent_name
    if not bot:
        resolved = await asyncio.to_thread(
            _resolve_agent_name, agent_name, _thread_projects.get(session_key)
        )
    if not resolved:
        names = await asyncio.to_thread(_list_all_agent_names)
        await slack.post_message(
            channel, f"❌ Unknown agent `{agent_name}`. Available: {names}", reply_ts
        )
        return ""
    # ``!bot`` asks this in ``bind_bot_memory``, after the slot pin below.
    refusal = None if bot else await memory_binding_refusal(session_key, resolved)
    if refusal:
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name=_cmd,
            tool_kind="command",
            outcome="agent_denied_memory_binding",
            metadata={"agent": resolved, "user": user_id, "channel": channel, "reason": refusal},
        )
        await slack.post_message(channel, f"❌ {refusal}", reply_ts)
        return ""
    # A project agent's name is whatever its spec declares; keep it only within the
    # maps' per-value limit, checked before anything is pinned or written.
    too_long = thread_override_slots.setter_refusal("agent", resolved)
    if too_long:
        logger.warning(
            "%s refused for %s: agent name of %d characters", _cmd, session_key, len(resolved)
        )
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name=_cmd,
            tool_kind="command",
            outcome="agent_denied_too_long",
            metadata={"user": user_id, "channel": channel, "length": len(resolved)},
        )
        await slack.post_message(channel, too_long, reply_ts)
        return ""
    # Hydrated again, with no await before the pin: a thread evicted while this command
    # awaited reads both overrides back; if that hydration gives up, the pin leaves the
    # thread unhydrated, and its next message reads them.
    await _hydrate_thread_overrides(session_key, conversation_log)
    # Pinned: hydration might not read this choice back (see thread_override_slots).
    # Pinned before the write: a refused thread gets no row from this command.
    was_pinned = thread_override_slots.kind_is_pinned(session_key, "agent")
    if not thread_override_slots.pin(
        session_key, "agent", _hydrated_sessions, _thread_agents, _thread_projects
    ):
        logger.warning("%s refused for %s: every thread slot is pinned", _cmd, session_key)
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name=_cmd,
            tool_kind="command",
            outcome="agent_denied_capacity",
            metadata={"agent": resolved, "user": user_id, "channel": channel, "scope": "thread"},
        )
        await slack.post_message(channel, thread_override_slots.refusal_text(), reply_ts)
        return ""
    if bot:
        # After the override slot is held, so a refused slot publishes no memory binding;
        # a refused binding gives the slot back.
        try:
            await bind_bot_memory(session_key, resolved, sessions, conversation_log)
        except UnknownMemoryStore as exc:
            if not was_pinned:
                thread_override_slots.unpin(session_key, "agent")
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name=_cmd,
                tool_kind="command",
                outcome="agent_denied_memory_binding",
                metadata={
                    "agent": resolved,
                    "user": user_id,
                    "channel": channel,
                    "reason": str(exc),
                },
            )
            await slack.post_message(
                channel,
                f"❌ {exc}\nIf this thread already has answers, send `!bot {resolved}` "
                "as the first message of a new thread (in a channel, if this DM runs as "
                "one conversation).",
                reply_ts,
            )
            return ""
    _thread_agents[session_key] = resolved
    if conversation_log:
        try:
            await asyncio.to_thread(
                conversation_log.update_metadata, session_key, {"agent": resolved}
            )
        except Exception:
            logger.debug("Failed to persist agent to conversation log", exc_info=True)
        # The pin above already keeps a stale read off this thread; counting the write
        # keeps the hydration rule independent of the pin.
        thread_override_slots.note_command_write()
    sel().log_tool_invocation(
        session_key=session_key,
        source="slack",
        tool_name=_cmd,
        tool_kind="command",
        outcome="agent_switch",
        metadata={"agent": resolved, "user": user_id, "channel": channel, "scope": "thread"},
    )
    await sessions.remove(session_key, forget_unused_start=True)
    if bot:
        shown = await asyncio.to_thread(bot_label, resolved)
        await slack.post_message(
            channel,
            f"🤖 This thread now runs as Bot *{shown}*.",
            reply_ts,
        )
    else:
        await slack.post_message(channel, f"🔄 Thread agent: *{resolved}*", reply_ts)
    return ""


# ── !conductor [goal] — make this thread a Conductor thread, for good ──
async def _bang_conductor(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    """Turn this thread into a Conductor thread (``kiro_crew.slack.conductor_thread``).

    Open to any allowed user (the sender gate's allowed-user list); the start asks
    again, and a shared user who starts one is recorded as its opener. The rest of
    the message is the goal, the conductor's first turn.
    """
    from kiro_crew.slack import conductor_thread

    parts = cmd_text.split(maxsplit=1)
    goal = parts[1].strip() if len(parts) > 1 else ""
    started, text = await conductor_thread.start(
        slack,
        channel,
        reply_ts,
        user_id,
        goal,
        session_key=session_key,
        msg_ts=msg_ts,
        in_thread=reply_ts != msg_ts,
    )
    if not started:
        await slack.post_message(channel, f"❌ {text}", reply_ts)
    return ""


# ── !bot [name|off] — run this thread as a Crew Bot ──
async def _bang_bot(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    """Put this thread on a Crew Bot (a ``config.agents`` record), or list them.

    The thread then runs as the Bot the way a channel pinned with
    ``slack.channels.<id>.agent`` does (``slack/channel_crew.py``): its mode, its
    identity, its workspace. It is stored as the thread's agent, as ``!ta`` does, so it
    outlives a restart and beats the channel's pin. Open to any allowed user
    (the sender gate's allowed-user list).
    """
    from kiro_crew.slack import bot_chat, conductor_thread

    parts = cmd_text.split(maxsplit=1)
    typed = parts[1].strip() if len(parts) > 1 else ""
    # A thread joined to a Bot's own dashboard chat (``slack/bot_chat.py``) leaves it only
    # on ``off``, and that command ends at the leave: nothing that can refuse runs after
    # the unlink. Another Bot is refused until then, so the thread stays where it was.
    joined = bot_chat.joined_bot_chat(_dashboard_state, reply_ts)
    # A thread that joined a Bot's chat before its channel got a Channel Bot or Channel
    # Conductor keeps that chat (``channel_handler.claim``), so its ``off`` still leaves.
    leaves = (
        joined is not None
        and typed.lower() == "off"
        and joined is not channel_handler.handler_slot(_dashboard_state, channel)
    )
    # A Conductor thread keeps its conductor for good (the one Bot-versus-Conductor rule).
    locked = (
        "" if leaves else conductor_thread.switch_refusal("!bot", channel, reply_ts, session_key)
    )
    if locked:
        await slack.post_message(channel, locked, reply_ts)
        return ""
    incoming_keys = bot_chat.privacy_sources(_dashboard_state, joined, session_key)
    if joined is not None:
        # The transport routes a joined thread under the Bot chat's dashboard key; the
        # thread's own memory record, reset and per-thread session live on its Slack key.
        session_key = canonical_key(reply_ts)
    # A flat DM (``slack.dm_single_session``) is one conversation keyed by the channel, and
    # a join links one message's ts: there the per-thread path runs the whole DM as the Bot.
    # A ``!temporary`` or ``!incognito`` thread stays off the Bot's saved chat the same way.
    restricted = any(_is_slack_restricted(key) for key in (*incoming_keys, session_key))
    plain = session_key == canonical_key(reply_ts) and not restricted
    # The Bot's chat is the owner's dashboard session, with its own approval mode: only
    # the owner links a thread to it or takes one out. Anyone else keeps the thread path.
    chat_state = _dashboard_state if plain and is_owner(user_id) else None
    if joined is not None and typed and not is_owner(user_id):
        sel().log_api_access(
            caller=user_id,
            operation="slack.owner_command",
            outcome="denied",
            source="slack",
            resources="!bot",
            error="unauthorized sender",
        )
        await slack.post_message(channel, "⛔ Owner-only command.", reply_ts)
        return ""
    if joined is not None and typed:
        # Named as the Bots page names it (``bot_label``), not by its config key.
        shown = await asyncio.to_thread(bot_label, joined.agent)
        if typed.lower() != "off":
            target = await asyncio.to_thread(resolve_bot_name, typed)
            notice = (
                f"🤖 This thread already talks to Bot *{shown}*."
                if target == joined.agent
                else f"❌ This thread talks to Bot *{shown}* in its own chat."
                " Send `!bot off` first, then `!bot <name>`."
            )
            await slack.post_message(channel, notice, reply_ts)
            return ""
        if not await bot_chat.preserve_privacy(
            incoming_keys, session_key, user_id, channel, slack, sessions, reply_ts
        ):
            return ""
        try:
            await bot_chat.leave_bot_chat(_dashboard_state, reply_ts)
        except Exception:
            logger.warning(
                "slack !bot: leaving %s's chat was not saved", joined.agent, exc_info=True
            )
            await slack.post_message(
                channel,
                f"❌ Could not save leaving Bot *{shown}*'s chat. Try `!bot off` again.",
                reply_ts,
            )
            return ""
        bot_chat.audit("bot_chat_leave", session_key, user_id, channel, agent=joined.agent)
        own = _thread_agents.get(session_key, "")
        still = (
            f" It still runs as *{own}* on its own session; `!bot off` again stops that."
            if own
            else ""
        )
        await slack.post_message(
            channel, f"👋 This thread left Bot *{shown}*'s chat.{still}", reply_ts
        )
        return ""
    if not typed:
        current = _thread_agents.get(session_key, "")
        if joined is not None:
            current = joined.agent
        on_bot = bool(current) and current in await asyncio.to_thread(crew_bots)
        head = (
            f"This thread runs as Bot *{await asyncio.to_thread(bot_label, current)}*.\n"
            if on_bot
            else ""
        )
        await slack.post_message(
            channel,
            f"{head}Crew Bots: {await asyncio.to_thread(bots_text)}\n"
            "`!bot <name>` runs this thread as a Bot; if the thread already has answers, "
            "send it as the first message of a new thread (in a channel, if this DM "
            "runs as one conversation).\n"
            "`!bot off` goes back, unless the Bot keeps its own memory.",
            reply_ts,
        )
        return ""
    # The thread's owner, not the incoming key: the native path always builds a Slack key,
    # and a linked thread's turns run under the dashboard session the index names.
    owner = sessions.get_session_for_thread(reply_ts)
    if not is_slack_born(session_key) or (isinstance(owner, str) and not is_slack_born(owner)):
        # A thread linked to a dashboard chat runs in that chat's project, not Slack's.
        await slack.post_message(
            channel,
            "❌ This thread is linked to a dashboard chat, so it cannot switch Bots.",
            reply_ts,
        )
        return ""
    # Only "off": ``default`` is a Crew record's key in a stock config, so it names a Bot.
    if typed.lower() == "off":
        try:
            await bind_bot_memory(session_key, None, sessions, conversation_log)
        except UnknownMemoryStore as exc:
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name="!bot",
                tool_kind="command",
                outcome="agent_denied_memory_binding",
                metadata={"agent": "", "user": user_id, "channel": channel, "reason": str(exc)},
            )
            await slack.post_message(channel, f"❌ {exc}", reply_ts)
            return ""
        return await _bang_thread_agent(
            "!ta off",
            slack,
            sessions,
            channel,
            reply_ts,
            msg_ts,
            session_key,
            user_id,
            conversation_log,
        )
    key = await asyncio.to_thread(resolve_bot_name, typed)
    refused = await bot_chat.switch_refusal(
        chat_state, key, typed, session_key, channel, reply_ts, user_id
    )
    if refused or key is None:
        await slack.post_message(channel, refused, reply_ts)
        return ""
    # The Bot's own chat open on the dashboard takes the thread, as Discord's ``!bot``
    # does: its turns and the workers they start show in that chat, and its replies
    # come back here. With none open the thread runs as the Bot on its own session.
    slot, refusal = await bot_chat.join_bot_chat(chat_state, key, channel, reply_ts)
    if refusal:
        await slack.post_message(channel, f"❌ {refusal}", reply_ts)
        return ""
    if slot is not None:
        bot_chat.audit("bot_chat_join", session_key, user_id, channel, agent=key, slot=slot.key)
        shown = await asyncio.to_thread(bot_label, key)
        await slack.post_message(
            channel,
            f"🤖 This thread now talks to Bot *{shown}* in its own chat, so it shows on the"
            " dashboard's Bots page too. `!bot off` to leave.",
            reply_ts,
        )
        return ""
    return await _bang_thread_agent(
        f"!bot {key}",
        slack,
        sessions,
        channel,
        reply_ts,
        msg_ts,
        session_key,
        user_id,
        conversation_log,
    )


# ── !project <path> / !project off — thread-scoped agent-discovery dir ──
# NOTE: this only scopes which project-local .kiro agents are discoverable
# for !ta in this thread; it does NOT change the agent's working directory
# (cwd).
async def _bang_project(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    from kiro_crew.slack import thread_override_slots

    parts = cmd_text.split(maxsplit=1)
    if len(parts) < 2:
        current = _thread_projects.get(session_key, "")
        msg = (
            f"Thread agent-discovery project: `{current}`"
            if current
            else "No project set. Usage: `!project <path>` or `!project off`\n"
            "Scopes which project-local `.kiro` agents `!ta` can find — "
            "does not change the working directory."
        )
        await slack.post_message(channel, msg, reply_ts)
        return ""
    raw_path = parts[1].strip()
    if raw_path.lower() in ("off", "clear", "reset"):
        _thread_projects.pop(session_key, None)
        if conversation_log:
            try:
                await asyncio.to_thread(
                    conversation_log.update_metadata, session_key, {"project": ""}
                )
            except Exception:
                logger.debug("Failed to clear project in conversation log", exc_info=True)
            # Before any further await, as for `!ta off`.
            thread_override_slots.note_command_write()
        # As for `!ta off`: a thread hydration would read a project back for (the write
        # failed), or whose metadata cannot be read back, keeps a pin with no project set;
        # any other releases its pin.
        read_back = await asyncio.to_thread(
            thread_override_slots.read_back, session_key, conversation_log, _read_thread_overrides
        )
        # As for `!ta off`, before the pin or the release the thread is hydrated again and
        # its project cleared again, with no await after the hydration.
        await _hydrate_thread_overrides(session_key, conversation_log)
        _thread_projects.pop(session_key, None)
        held = True
        if read_back is None or read_back[1]:
            held = thread_override_slots.pin(
                session_key, "project", _hydrated_sessions, _thread_agents, _thread_projects
            )
        else:
            thread_override_slots.unpin(session_key, "project")
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!project",
            tool_kind="command",
            outcome="project_cleared",
            metadata={"user": user_id, "channel": channel},
        )
        await sessions.remove(session_key, forget_unused_start=True)
        await slack.post_message(
            channel,
            (
                "Thread project cleared."
                if held
                else thread_override_slots.unheld_reset_text("project")
            ),
            reply_ts,
        )
        return ""
    resolved = await asyncio.to_thread(os.path.realpath, os.path.expanduser(raw_path))
    # Checked first, so no record below ever carries an over-limit path: the maps keep
    # a value only within their per-value limit (a Windows long path can pass it).
    too_long = thread_override_slots.setter_refusal("project", resolved)
    if too_long:
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!project",
            tool_kind="command",
            outcome="project_denied_too_long",
            metadata={"user": user_id, "channel": channel, "length": len(resolved)},
        )
        await slack.post_message(channel, too_long, reply_ts)
        return ""
    if is_sensitive_path(resolved):
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!project",
            tool_kind="command",
            outcome="project_denied_sensitive",
            metadata={"user": user_id, "channel": channel, "project": resolved},
        )
        await slack.post_message(
            channel, "Cannot use sensitive path as project directory.", reply_ts
        )
        return ""
    if not await asyncio.to_thread(os.path.isdir, resolved):
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!project",
            tool_kind="command",
            outcome="project_denied_invalid",
            metadata={"user": user_id, "channel": channel, "project": resolved},
        )
        await slack.post_message(channel, f"Not a directory: `{resolved}`", reply_ts)
        return ""
    # Hydrated again, with no await before the pin: a thread evicted since its message
    # hydrated reads both overrides back; if that hydration gives up, the pin leaves the
    # thread unhydrated, and its next message reads them.
    await _hydrate_thread_overrides(session_key, conversation_log)
    # Pinned: hydration might not read this choice back (see thread_override_slots).
    # Pinned before the write: a refused thread gets no row from this command.
    if not thread_override_slots.pin(
        session_key, "project", _hydrated_sessions, _thread_agents, _thread_projects
    ):
        logger.warning("!project refused for %s: every thread slot is pinned", session_key)
        sel().log_tool_invocation(
            session_key=session_key,
            source="slack",
            tool_name="!project",
            tool_kind="command",
            outcome="project_denied_capacity",
            metadata={"user": user_id, "channel": channel, "project": resolved},
        )
        await slack.post_message(channel, thread_override_slots.refusal_text(), reply_ts)
        return ""
    _thread_projects[session_key] = resolved
    if conversation_log:
        try:
            await asyncio.to_thread(
                conversation_log.update_metadata, session_key, {"project": resolved}
            )
        except Exception:
            logger.debug("Failed to persist project to conversation log", exc_info=True)
        # As for `!ta <name>`.
        thread_override_slots.note_command_write()
    sel().log_tool_invocation(
        session_key=session_key,
        source="slack",
        tool_name="!project",
        tool_kind="command",
        outcome="project_set",
        metadata={"user": user_id, "channel": channel, "project": resolved},
    )
    await sessions.remove(session_key, forget_unused_start=True)
    # Discover project-local agents: a directory listing of the checkout,
    # so off the loop like the metadata write above.
    project_agents = await asyncio.to_thread(
        _discover_project_agents, resolved, operation="slack_list_agents"
    )
    agent_info = ""
    if project_agents:
        names = ", ".join(
            f"`{s.stem.replace('.agent-spec', '') if '.agent-spec' in s.name else s.stem}`"
            for s in project_agents
        )
        agent_info = f"\nAgents found: {names} — use `!ta <name>` to switch"
    await slack.post_message(
        channel,
        f"Thread agent-discovery project: `{resolved}` "
        f"(scopes `!ta` agent lookup, not the working directory){agent_info}",
        reply_ts,
    )
    return ""


# ── !channel always|mention|observe|off / agent / bot / conductor (owner-only) ──
async def _bang_channel(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    if not is_owner(user_id):
        sel().log_api_access(
            caller=user_id,
            operation="slack.channel_config",
            outcome="denied",
            source="slack",
            resources=channel,
            error="not owner",
        )
        await slack.post_message(channel, "⛔ Only the bot owner can use `!channel`.", reply_ts)
        return ""
    from kiro_crew.config.loader import _VALID_ACTIVATIONS

    parts = cmd_text.split()
    if len(parts) == 1:
        cfg = KiroCrewConfig.load()
        ch_cfg = cfg.channel_config(channel)
        line = f"{channel_handler.status_line(channel)} Channel activation: *{ch_cfg.activation}*."
        await slack.post_message(channel, f"{line}\n{channel_handler.CHANNEL_USAGE}", reply_ts)
        return ""

    subcmd = parts[1].lower()

    if subcmd == "bot":
        return await channel_handler.set_bot(cmd_text, slack, channel, reply_ts, user_id, sessions)
    if subcmd == "conductor":
        return await channel_handler.set_conductor(
            parts, slack, channel, reply_ts, msg_ts, session_key, user_id, sessions
        )

    if subcmd == "agent":
        return await channel_handler.set_agent(
            cmd_text, slack, channel, reply_ts, session_key, user_id
        )

    # !channel always|mention|observe|off
    if subcmd not in _VALID_ACTIVATIONS:
        await slack.post_message(
            channel,
            f"Invalid mode `{subcmd}`. Use: `always`, `mention`, `observe`, or `off`.\n"
            f"{channel_handler.CHANNEL_USAGE}",
            reply_ts,
        )
        return ""

    try:
        await run_config_write(_persist_channel_config, channel, activation=subcmd)
    except ValueError as e:
        await slack.post_message(channel, f"❌ {e}", reply_ts)
        return ""
    _reload_orch_cfg()
    sel().log_api_access(
        caller=user_id,
        operation="slack.channel_activation",
        outcome="allowed",
        source="slack",
        resources=f"{channel}:{subcmd}",
    )
    await slack.post_message(channel, f"Channel activation set to *{subcmd}*.", reply_ts)
    return ""


# ── !title — set/generate Slack thread title ──
async def _bang_title(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> str:
    parts = cmd_text.split()
    title_text = " ".join(parts[1:]).strip() if len(parts) > 1 else ""
    if title_text:
        # Typed in Slack, so mrkdwn: read as plain text first, then cut.
        title_text = slack_title_text(title_text)
        title_text, _ = redact_exfiltration_urls(title_text)
        title_text, _ = redact_credentials(title_text)
        await slack.set_thread_title(channel, session_key, title_text[:80])
        _mark_titled(session_key, "manual")
        renamed_live, restricted = False, _is_slack_restricted(session_key)
        if not restricted:
            # A live tab outranks the transcript (``handle_title_changed``). A thread a
            # dashboard chat was sent to runs on that chat (``_bang_trust``), whose mode rules.
            try:
                from kiro_crew.dashboard.channel_slots import rename_channel_title_live
                from kiro_crew.dashboard.handlers._shared import _probe_persisted_session
                from kiro_crew.messaging.upload_gate import session_is_restricted

                live_key = canonical_key(session_key)
                owner = sessions.get_session_for_thread(reply_ts)
                if isinstance(owner, str) and owner and owner != canonical_key(reply_ts):
                    live_key = owner
                restricted = await session_is_restricted(
                    _dashboard_state, live_key, persisted_probe=_probe_persisted_session
                )
                if not restricted:
                    renamed_live = await rename_channel_title_live(
                        _dashboard_state, live_key, title_text[:80]
                    )
            except Exception:
                logger.warning("could not rename the live slot for %s", session_key, exc_info=True)
        if conversation_log and not renamed_live and not restricted:
            try:
                await asyncio.to_thread(conversation_log.set_title, session_key, title_text[:80])
            except Exception:
                logger.debug(
                    "Failed to set conversation log title for %s", session_key, exc_info=True
                )
        sel().log_api_access(
            caller=user_id,
            operation="slack.thread_title",
            outcome="allowed",
            source="slack",
            resources=f"{channel}:{session_key}",
        )
        await slack.post_message(channel, f"🏷️ Thread title set: *{title_text[:80]}*", reply_ts)
    else:
        await slack.post_message(
            channel, "Usage: `!title <text>` — set a title for this thread.", reply_ts
        )
    return ""


async def _handle_compact_command(
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
) -> None:
    """Trigger in-place ACP ``/compact`` on the current thread's session."""
    # Atomically take the turn semaphore for the WHOLE compaction, or refuse.
    # Slack dispatches each message as its own task (asyncio.create_task), so a
    # bare get_provider() + compact() would race a normal turn that holds the
    # session and interleave two prompts on one stdio channel — corrupting
    # session state (the reason Discord/Telegram guard the same way). Because
    # /compact routes through session/prompt, that collision surfaces
    # as "turn already active" and the except path would destroy a healthy
    # session; try_acquire() serializes against the in-flight turn and the
    # finally always releases.
    if not await sessions.try_acquire(session_key):
        if sessions.is_retiring(session_key):
            await slack.post_message(channel, COMPACT_ACCOUNT_CHANGED_TEXT, reply_ts)
        elif sessions.has_session(session_key):
            await slack.post_message(
                channel,
                "⏳ Still working on your last message — try `!compact` once it finishes.",
                reply_ts,
            )
        else:
            await slack.post_message(channel, "No active session to compact.", reply_ts)
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name="compact",
                tool_kind="command",
                outcome="no_session",
            )
        return
    try:
        provider = sessions.get_provider(session_key)
        if not provider:
            await slack.post_message(channel, "No active session to compact.", reply_ts)
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name="compact",
                tool_kind="command",
                outcome="no_session",
            )
            return

        # Capability gate, mirroring the dashboard's own gate: a
        # backend that cannot serve a manual /compact treats the prompt as
        # ordinary text and never answers, so dispatching would strand the
        # 120s wait below. Informational, never an error.
        unsupported = compact_unsupported_backend(provider)
        if unsupported:
            await slack.post_message(channel, compact_unsupported_reply(unsupported), reply_ts)
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name="compact",
                tool_kind="command",
                outcome="auto_managed_backend",
                metadata={"backend": unsupported},
            )
            return

        _t0 = time.monotonic()

        # --- Phase 1: Pre-compaction UI (cosmetic — log failures, don't abort) ---
        try:
            await slack.add_reaction(channel, msg_ts, "recycle")
            await slack.post_message(channel, "🔄 Compacting context…", reply_ts)
        except Exception:
            logger.debug("Pre-compact UI failed for %s", session_key, exc_info=True)

        # --- Phase 2: Actual compaction (failures warrant error + session teardown) ---
        result_text: str | None = None
        outcome = "unknown"
        try:
            # Compaction runs over the prompt transport:
            # provider.compact() drives /compact via session/prompt (the
            # commands/execute path does NOT run compaction — it returns with
            # no status). Bound compact()'s prompt turn here,
            # then let wait_for_compaction() own its OWN deadline for a status
            # emitted async after end_turn — it must NOT be nested inside
            # another timeout, or the graceful "timed out" branch is
            # unreachable and a slow-but-healthy session gets destroyed.
            await asyncio.wait_for(provider.compact(), timeout=120)
            cr = await provider.wait_for_compaction(timeout=sessions.compact_wait_budget_secs())
            if cr["type"] == "completed":
                # ``summary`` is model-facing compacted context, not a
                # user-facing receipt. Never publish its orchestration text.
                result_text = "✅ Context compacted."
                outcome = "completed"
            elif cr["type"] == "failed":
                error = cr.get("summary", "")
                result_text = f"❌ Compaction failed: {error}" if error else "❌ Compaction failed."
                outcome = "failed"
            else:
                result_text = "⚠️ Compaction timed out."
                outcome = "timeout"
        except Exception:
            logger.warning("Compact command failed for %s", session_key, exc_info=True)
            try:
                await slack.post_message(channel, "❌ Compaction failed unexpectedly.", reply_ts)
            except Exception:
                logger.debug("Failed to post compact error for %s", session_key, exc_info=True)
            # Drop the wedged native conversation, NOT the session's channel
            # identity: the map entry carries the thread linkage that
            # ``get_session_for_thread`` routes every later reply through, so a
            # full ``destroy`` would fork this thread into a fresh session with
            # none of its context. Housekeeping never unlinks (see
            # ``SessionMap.prune`` and ``SessionManager._recycle_held``).
            try:
                await sessions.discard_conversation(session_key)
            except Exception:
                logger.warning(
                    "Failed to discard conversation %s after compact failure",
                    session_key,
                    exc_info=True,
                )
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name="compact",
                tool_kind="command",
                outcome="failed",
                error="exception",
            )
            try:
                await slack.remove_reaction(channel, msg_ts, "recycle")
            except Exception:
                # The 🔄 reaction is cosmetic; a failed removal changes nothing else.
                pass
            return

        # --- Phase 3: Post-compaction reporting (log failures, don't mislead) ---
        try:
            result_text, _ = redact_exfiltration_urls(result_text)
            result_text, _ = redact_credentials(result_text)
            await slack.post_message(channel, result_text, reply_ts)

            elapsed = time.monotonic() - _t0
            footer_blocks, footer_text = build_timing_footer(elapsed)
            if footer_blocks:  # none when slack.show_timing_footer is off
                await slack.post_blocks(channel, footer_blocks, footer_text, reply_ts)
        except Exception:
            logger.debug("Post-compact reporting failed for %s", session_key, exc_info=True)

        try:
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name="compact",
                tool_kind="command",
                outcome=outcome,
            )
        except Exception:
            logger.debug("Failed to log compact outcome for %s", session_key, exc_info=True)
        try:
            await slack.remove_reaction(channel, msg_ts, "recycle")
        except Exception:
            # The 🔄 reaction is cosmetic; a failed removal changes nothing else.
            pass
    finally:
        sessions.release(session_key)


def _is_sessions_keyword(text: str) -> bool:
    """True when the whole stripped, lower-cased message is the ``sessions``
    keyword, on its own or with its one argument.

    The ONE predicate shared by the native ``_dispatch_before_turn`` branch, the
    transport ``maybe_handle_keyword_command`` branch, and the linked-thread
    fall-through in ``maybe_route_linked_thread`` — keeping all three sites on
    one helper guarantees the intercept matches exactly what the keyword
    branches match, so the keyword cannot be swallowed by a linked thread.

    The argument is matched here as well as in
    :func:`kiro_crew.slack.sessions_view.sessions_include_ended`, and it has to
    be: a message this predicate rejects is never routed to the sessions
    handler at all, so ``sessions all`` would reach the agent as ordinary chat
    and the opt-in would have no way to be typed.
    """
    words = text.strip().lower().split()
    if not words or words[0] != "sessions":
        return False
    if len(words) == 1:
        return True
    return len(words) == 2 and words[1] in SESSIONS_INCLUDE_ENDED_ARGS


async def _handle_spawn_command(
    text: str, manager: SubagentManager, session_key: str = ""
) -> str | None:
    """Intercept spawn/bg keyword commands. Returns reply or None.

    Async so the accept runs through ``spawn_async`` on the task store's writer
    thread instead of taking ``BEGIN IMMEDIATE`` on the Slack gateway's loop.
    """
    return await spawn_command_reply(text, manager, session_key)


async def _handle_cron_command(
    text: str, cron_service: CronService, channel: str, thread_ts: str, user_id: str = ""
) -> str | None:
    """Handle cron keyword commands. Returns reply or None.

    Async so the store mutators (remove/pause/resume) run through the
    event-loop-safe ``*_async`` variants instead of parking the Slack gateway
    loop on the store lock; a contended store yields a "busy, retry" reply
    rather than a stall.

    ``user_id`` is the Slack caller, threaded through so the destructive
    branches can attribute their SEL audit events to the human who issued
    the command (per-caller identity, matching the dashboard/MCP/CLI paths).
    """
    # ``source``/``caller`` carry that attribution into the shared remove-all
    # audit, which is where the event is emitted.
    return await cron_command_reply(text, cron_service, source="slack", caller=user_id)


async def _handle_run_command(
    text: str,
    runner: TaskRunner,
    slack: SlackClientOps,
    channel: str,
    thread_ts: str,
    *,
    session_key: str = "",
) -> str | None:
    """Intercept 'run <path>' keyword commands. Returns reply or None.

    ``slack`` / ``channel`` / ``thread_ts`` are unused and were already unused
    before the reply text was hoisted; they stay because this is the positional
    shape ``maybe_handle_keyword_command`` and several suites call.

    ``session_key`` is what lets a task that later blocks on an approval report back
    to the conversation the operator is watching, instead of only to the owner DM.
    Keyword-only with a default so the ~25 existing positional call sites are
    unchanged; omitting it reproduces the old owner-DM-only behaviour exactly.
    """
    return await task_command_reply(text, runner, session_key=session_key)


async def _route_bang_command(
    cmd_text: str,
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    reply_ts: str,
    msg_ts: str,
    session_key: str,
    user_id: str,
    conversation_log: ConversationLog | None,
) -> bool:
    """Run ``!compact`` or a ``!`` command, with the sender gate each one carries.

    *cmd_text* is the message with any leading bot mention and privacy modifier
    already stripped. Returns ``True`` when the message was a command the caller must
    not hand to the model -- run, denied, or answered -- and ``False`` when it falls
    through to the rest of the caller's pre-turn steps, ``_dispatch_before_turn`` on the
    native path or ``handle_message_transport`` on the transport path (no ``!`` prefix,
    or a command the dispatcher did not claim).
    """
    # A shared user's !compact / !stop / !title acts on this thread's session: never
    # a code channel's (slack.shared_access). Judged on the key the command acts on
    # and the thread's owner, and dropped if the owner changes while judging.
    _word = cmd_text.split()[:1]
    if is_shared_listed(user_id) and [w.lower() for w in _word] in (
        ["!compact"],
        ["!stop"],
        ["!title"],
    ):
        _owner = sessions.get_session_for_thread(reply_ts) if sessions is not None else None
        for _key in {session_key, str(_owner or "")}:
            if await shared_user_refused_for_session(user_id, _key, reply_ts, channel):
                return True
        if sessions is not None and sessions.get_session_for_thread(reply_ts) != _owner:
            return True
    if cmd_text.strip().lower() == "!compact":
        if is_owner(user_id) or is_allowed_user(user_id) or is_shared_user(user_id):
            sel().log_api_access(
                caller=user_id,
                operation="slack.compact_command",
                outcome="allowed",
                source="slack",
                resources=channel,
            )
            await _handle_compact_command(slack, sessions, channel, reply_ts, msg_ts, session_key)
            return True
        else:
            sel().log_tool_invocation(
                session_key=session_key,
                source="slack",
                tool_name="compact",
                tool_kind="command",
                outcome="denied",
                error=f"unauthorized user {user_id}",
            )
            await slack.post_message(channel, "⛔ Not authorized to compact.", reply_ts)
            return True  # deny-by-default: do not fall through

    # ── /agent <name>: the thread's agent, switched by Crew ──
    # The same switch as ``!ta <name>`` and the same owner-only gate as every
    # other agent command. Without this the words reach the model as a prompt
    # (or, forwarded to kiro-cli, are refused by the native skill projection).
    # A thread linked to a dashboard chat never gets here: its message goes to
    # that chat, whose runner switches the chat's own agent.
    _agent_target = agent_switch_target(cmd_text)
    if _agent_target is not None:
        if not is_owner(user_id):
            sel().log_api_access(
                caller=user_id,
                operation="slack.owner_command",
                outcome="denied",
                source="slack",
                resources="/agent",
                error="unauthorized sender",
            )
            await slack.post_message(channel, "⛔ Owner-only command.", reply_ts)
            return True
        await _bang_thread_agent(
            f"!ta {_agent_target}",
            slack,
            sessions,
            channel,
            reply_ts,
            msg_ts,
            session_key,
            user_id,
            conversation_log,
        )
        return True

    # ── Owner commands: all "!" prefixed messages are reserved for owner ──
    if _is_bang_command(cmd_text):
        # !stop, !title, !bot and !conductor are available to any allowed user; a
        # shared user who starts a Conductor thread is its opener, the one person
        # besides the owner it admits. !dashboard mints a full-dashboard link, so it
        # stays the owner's. !trust's handler gives a shared user their own turns only.
        from kiro_crew.slack import shared_channel_agent

        _cmd_word = cmd_text.split()[0].lower()
        if _cmd_word in ("!dashboard", "!stop", "!title", "!bot", "!conductor", "!trust"):
            if (is_owner(user_id) or is_allowed_user(user_id) or is_shared_user(user_id)) and not (
                _cmd_word == "!dashboard" and is_shared_listed(user_id)
            ):
                reply = await _handle_slash_command(
                    cmd_text,
                    slack,
                    sessions,
                    channel,
                    reply_ts,
                    msg_ts,
                    session_key,
                    user_id,
                    conversation_log=conversation_log,
                )
                if reply is not None:
                    return True
            else:
                sel().log_api_access(
                    caller=user_id,
                    operation="slack.allowed_command",
                    outcome="denied",
                    source="slack",
                    resources=_cmd_word,
                    error="unauthorized sender",
                )
                await slack.post_message(channel, "⛔ Not authorized.", reply_ts)
                return True
        # A confirmed shared user's `!channel agent <Bot>|off` has its own handler.
        # Every other !channel word stays the owner's and is refused below. No
        # deprecation notice: the slash command that names is the owner's.
        elif (
            _cmd_word == "!channel"
            and [word.lower() for word in cmd_text.split()[1:2]] == ["agent"]
            and is_shared_user(user_id)
        ):
            reply = await shared_channel_agent.handle(cmd_text, channel, user_id)
            await slack.post_message(channel, reply, reply_ts)
            return True
        # All other ! commands are owner-only
        elif not is_owner(user_id):
            sel().log_api_access(
                caller=user_id,
                operation="slack.owner_command",
                outcome="denied",
                source="slack",
                resources=_cmd_word,
                error="unauthorized sender",
            )
            await slack.post_message(channel, shared_channel_agent.OTHER_WORD_TEXT, reply_ts)
            return True
        else:
            reply = await _handle_slash_command(
                cmd_text,
                slack,
                sessions,
                channel,
                reply_ts,
                msg_ts,
                session_key,
                user_id,
                conversation_log=conversation_log,
            )
            if reply is not None:
                return True
    return False
