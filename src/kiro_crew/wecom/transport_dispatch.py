"""Full new-path dispatch: WeComTransport -> TurnDriver -> WeComRenderer.

``WeComTransport.receive()`` authorizes + normalizes an inbound WS frame and
hands the ``WeComInbound`` (carrying the WS routing keys ``req_id`` /
``response_url``) to :meth:`WeComDispatcher.handle_message`, which mirrors the
Slack/Telegram transport dispatch:

    command intercept (/new, /compact)
    -> construct WeComRenderer + on_turn_start (immediate "🤔 …" placeholder)
    -> session acquire -> context build
    -> TurnDriver.run(provider, renderer)   # shared redaction + approval ladder
    -> post-turn (record_success, persist, soft/hard threshold notice)  # guarded
    -> renderer.close() + session release   # in finally

WeCom has no interactive buttons and no callback handler, so the dispatcher
runs the driver ``decider``-less. That alone would leave the INTERACTIVE ladder
denying every tool, so ``ChannelTurn.auto_approve_session`` carries the
process-global safety-override grant (``auto``/``trust`` modes still
auto-approve on their own). The security ``tool_gate`` and the ``spawn_run``
auto-approve are wired by the shared pipeline off ``ctx_builder.hooks``
(channel-neutral) so this module never imports ``kiro_crew.slack``.

Dependency direction is ``wecom -> messaging`` (allowed).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_switch_command import LiveDefaultAgent
from kiro_crew.approval_mode_live import ApprovalModeSource, LiveApprovalMode
from kiro_crew.config import live
from kiro_crew.config.sections import _normalize_threshold_pair
from kiro_crew.history import _redact_at_write_boundary, mint_row_mid
from kiro_crew.messaging.attachments import append_attachment_context
from kiro_crew.messaging.attachments import cleanup as cleanup_attachments
from kiro_crew.messaging.commands import (
    COMPACT_ACCOUNT_CHANGED_REPLY_ZH,
    COMPACT_TIMED_OUT_REPLY_ZH,
    arm_cancelled_turn,
    compact_unsupported_backend,
    compact_unsupported_reply_zh,
    context_recycle_warning_zh,
    note_user_stop,
    recycle_backend,
    recycle_warning_should_send,
    start_compaction,
)
from kiro_crew.messaging.conversation import reserve_new_generation
from kiro_crew.messaging.dispatch import (
    TOOLLESS_TURN_AGENT,
    ChannelTurn,
    admit_inbound_callback,
    build_directive_consumer,
    drive_turn,
    inbound_permitted,
)
from kiro_crew.messaging.driver import APPROVAL_INTERACTIVE
from kiro_crew.messaging.inbound_spool import InboundRoute
from kiro_crew.messaging.link import (
    DM_SCOPE_PER_CHANNEL_PEER,
    DM_SCOPE_UNIFIED,
    UNBIND_REASON_ORIGIN_REBIND,
    ChannelLink,
    bind_origin_mirror,
    build_dm_session_key,
    channel_namespace_of,
    legacy_dashboard_mirror_key,
    release_conversation_location,
    seed_generation,
)
from kiro_crew.messaging.queue_drain import entries_queued_by, owner_token
from kiro_crew.messaging.upload_gate import uploads_restricted
from kiro_crew.mirror_admission import sign_mirror_admission
from kiro_crew.safety_override import safety_override
from kiro_crew.session_lifecycle import (
    STOP_DECLINED_COMPACTING_TEXT,
    compaction_in_flight,
    consume_stop_declined,
    decline_stop,
    force_stop_keeping_others,
)
from kiro_crew.start_priority import person_priority
from kiro_crew.wecom.attachments import process_wecom_attachments
from kiro_crew.wecom.commands import (
    ConversationState,
    _after_leading_mention,
    build_help_text,
    build_override_usage,
    is_bare_mid_turn_override,
    parse_command,
    parse_mid_turn_override,
)
from kiro_crew.wecom.renderer import SendDocument, SendMessage, WeComRenderer
from kiro_crew.wecom.transport import WECOM_CAPABILITIES

#: The stop command's two replies (pre-existing wording, hoisted so both call
#: sites share one literal).
_STOPPED_TEXT = "\U0001f6d1 \u5df2\u505c\u6b62\u672c\u6b21\u56de\u590d\u3002"
_STOP_FAILED_TEXT = (
    "\u26a0\ufe0f \u505c\u6b62\u5931\u8d25\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002"
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.context import ContextBuilder
    from kiro_crew.history import ConversationLog
    from kiro_crew.session import SessionManager
    from kiro_crew.wecom.client import WeComClient, WeComInbound
    from kiro_crew.wecom.transport import WeComTransport

logger = logging.getLogger(__name__)


class WeComDispatcher:
    """Coordinates WeCom turns onto the shared ``TurnDriver``.

    One instance per gateway lifetime. Holds the per-userid conversation state
    (generation counter + soft-threshold flag). ``handle_message`` is wired as
    the transport's dispatch callback. ``client`` is set by the gateway after
    construction.
    """

    approval_mode = LiveApprovalMode()

    def __init__(
        self,
        *,
        sessions: "SessionManager",
        ctx_builder: "ContextBuilder",
        cfg: "KiroCrewConfig",
        owner_id: str = "",
        agent: str | None = None,
        conv_log: "ConversationLog | None" = None,
        approval_mode: ApprovalModeSource = APPROVAL_INTERACTIVE,
    ) -> None:
        self.sessions = sessions
        self.ctx_builder = ctx_builder
        self.cfg = cfg
        self.owner_id = owner_id
        self.agent = agent
        self.conv_log = conv_log
        self.approval_mode = approval_mode
        self.client: "WeComClient | None" = None
        # Set by maybe_start_wecom after construction (same construction-cycle
        # reason as ``client``); the config applier pushes reloaded
        # authorization fields at it.
        self.transport: "WeComTransport | None" = None
        self._default_agent = LiveDefaultAgent()
        self._conv = ConversationState(seed_fn=self._seed_gen, bucket_fn=self._resolve_agent)
        # Session keys whose /compact prompt this dispatcher is running; the
        # mid-turn steer reads it.
        self._compacting: set[str] = set()
        # Held on self: the watcher holds the owner WEAKLY, so a subscription
        # dropped here would be collected and the applier would silently stop
        # firing.
        self._config_sub = live.watch_section(
            self, "wecom", "messaging", target="transport", name="WeComDispatcher"
        )

    # ── Live config ────────────────────────────────────────────────────────

    def _live_cfg(self) -> "KiroCrewConfig":
        """The config in force NOW, for a per-turn read.

        The watcher's snapshot when it is armed, else a fingerprint-cached
        ``load()`` (two stats on a hit), else the boot copy. Falling back to
        ``self.cfg`` rather than raising keeps a turn running when the config
        file is momentarily unreadable -- a threshold or a rotation window is
        not an authorization decision, and the boot value is the one the
        operator last had in force.
        """
        return live.current(self.cfg, log_prefix="wecom")

    def _thresholds(self) -> tuple[int, int]:
        """``(soft, hard)`` context thresholds from the live config.

        Re-runs the loader's own pair normalization, because reading the two
        fields live without it can leave ``soft > hard`` and make the soft nudge
        unreachable -- ``_maybe_notice`` tests ``pct >= hard`` first.
        """
        section = self._live_cfg().wecom
        return _normalize_threshold_pair(
            int(getattr(section, "soft_threshold_pct", 80)),
            int(getattr(section, "hard_threshold_pct", 95)),
        )

    # ── Turn dispatch (transport's dispatch callback) ──────────────────────

    async def handle_message(self, inbound: "WeComInbound") -> None:
        """Drive one authorized inbound WeCom message through TurnDriver."""
        assert self.client is not None, "WeComDispatcher.client must be set"
        userid = inbound.userid
        text = inbound.text
        original_text = text
        original_attachments = len(inbound.attachments)
        inbound_route = InboundRoute(
            conversation_id=userid,
            text=original_text,
            user_id=userid,
            message_id=inbound.msgid or inbound.req_id,
            attachments_dropped=original_attachments,
            attachment_names=tuple(att.name for att, _aeskey in inbound.attachments),
        )
        if not await admit_inbound_callback(
            self.sessions,
            channel_type="wecom",
            route=inbound_route,
        ):
            return
        # An attachment makes this message CONTENT, never a command: every branch
        # below RETURNS without ingesting, and a WeCom media URL lives ~5 minutes, so
        # a photo captioned "/new" would silently lose the picture.
        # ``parse_mid_turn_override`` stays live because it only strips a prefix.
        has_media = bool(inbound.attachments)
        cmd = None if has_media else parse_command(text)
        # Inbound channels-governance gate (off-loop) — recheck per message so a
        # host-profile deny added after connect stops dispatch without a restart
        # (the startup gate only blocks CONNECTING). Silently drop on deny. Only a
        # message this dispatcher acts on as /stop claims the pure-cancel exemption,
        # judged past the group mention exactly as ``parse_command`` judged it.
        gate_text = (_after_leading_mention(text.strip()) or text) if cmd == "stop" else ""
        if not await inbound_permitted("wecom", text=gate_text):
            return
        logger.info("WeCom inbound from %s: %d chars", userid, len(text or ""))

        # ── Command intercept (no LLM session needed) ──
        if cmd == "new":
            self._conv.bump_gen(userid)
            saved = await reserve_new_generation(
                self.sessions,
                self._session_key(userid),
                channel_type="WeCom",
            )
            message = "✅ 已开始新对话"
            if not saved:
                message += "\n⚠️ 新对话无法保存，重启后可能恢复到上一段对话。"
            await self.client.say(inbound, message)
            return
        if cmd == "compact":
            self._conv.clear_awaiting(userid)
            await self._handle_compact(inbound)
            return
        if cmd == "help":
            await self.client.say(inbound, build_help_text())
            return
        if cmd == "stop":
            await self._handle_stop(inbound)
            return
        if cmd == "link":
            await self._handle_link(inbound)
            return
        if cmd == "unlink":
            await self._handle_unlink(inbound)
            return

        if not has_media and is_bare_mid_turn_override(text):
            # Neither a command nor a complete override. Handing the literal
            # "/queue" to the model gets it ANSWERED as chat text, which reads to
            # the user exactly like the feature not existing.
            await self.client.say(inbound, build_override_usage())
            return

        # ── Mid-turn concurrency: check the CURRENT-generation key for an
        # in-flight turn BEFORE any idle/daily rotation (rotating first could
        # mint a new key and miss the running turn). WeCom replies are bound to
        # the inbound request, so a queued-then-drained reply can't be delivered
        # reliably later -- fold it into the running turn via steer.
        override, payload = parse_mid_turn_override(text)
        session_key = self._session_key(userid)
        if self.sessions.is_busy(session_key):
            # An attachment cannot ride the busy path: ``_session/steer`` carries
            # TEXT ONLY, so folding this message into the running turn would send
            # the caption and drop the picture with no sign it was ever there.
            # Cleared and refused explicitly, so the user knows to resend it.
            if inbound.attachments:
                inbound.attachments = []
                await self.client.say(
                    inbound, "⏳ 正在处理上一条消息，附件无法并入，请稍后重新发送。"
                )
                if not (text or "").strip():
                    return
            await self._handle_busy(inbound, session_key, override=override, payload=payload)
            return
        if override is not None:
            # No turn is running, so there is nothing to steer into or queue
            # behind: run the payload as an ordinary turn rather than answering
            # the directive itself.
            text = payload
            inbound.text = payload

        prompt_text, media_temp_paths, images = await self._ingest_media(inbound, text, userid)
        if prompt_text is None:
            return
        text = prompt_text

        messaging = self._live_cfg().messaging
        self._conv.maybe_rotate(
            userid,
            time.time(),
            idle_minutes=messaging.idle_reset_minutes,
            daily_reset_hour=messaging.daily_reset_hour,
        )
        session_key = self._session_key(userid)
        conversation_id = f"wecom:{userid}"
        gen = self._conv.current_gen(userid)
        # Resolve the kiro-cli agent: an explicit override wins, else the
        # configured default, else the canonical "kirocrew" agent -- so the
        # session loads kirocrew-core (spawn_run) instead of kiro-cli's bare
        # built-in default. Mirrors slack/telegram transport_dispatch.
        agent = self._resolve_agent(userid)
        # A sender admitted only by allow_all_users may CHAT, not act: the guest
        # posture the shared dispatcher gives an untrusted sender (Audience.GUEST).
        # The configured mode would let `auto` approve their tool calls, YOLO would
        # too, and the owner's memory would reach their prompt.
        guest = self._is_guest(userid)
        # The guest's turn runs on the tool-less agent, so its transcript and the
        # slot surfaced from it must name that agent, not the operator's.
        if guest:
            agent = TOOLLESS_TURN_AGENT

        # The turn skeleton (acquire -> identity -> context -> TurnDriver ->
        # guarded post-turn -> finally close/release) lives once in
        # messaging.dispatch. Only the wecom-specific pieces are injected.
        # Immediately surface a newly-created channel session in the dashboard
        # (feature: don't wait for the ~30s reconciler). Circular import —
        # dashboard boot imports channel packages — so import lazily.
        async def _surface_new_session() -> None:
            from kiro_crew.dashboard.channel_slots import surface_dispatcher_session

            await surface_dispatcher_session(self)

        try:
            # INSIDE the cleanup-protected block because it AWAITS: a shutdown can
            # cancel here, and outside the `try` that skips the `finally` and leaves
            # the user's DECRYPTED attachments on disk. Before the turn, so a
            # mirrored reply has a binding.
            #
            # Mirroring back is the default, re-asserted every turn and withdrawn
            # only by /unlink; the long connection's aibot_send_msg delivers it.
            await self._bind_origin_mirror(session_key, inbound)
            # An inline picture goes out through the same send_document a file_send
            # uses, and only where file_send could ship it: an incognito or temporary
            # session keeps printing the path.
            # A picture that fails is reported through send_message, which rechecks
            # the allow-list like send_document does.
            send_document: SendDocument | None = None
            send_message: SendMessage | None = None
            if self.transport is not None and not await self._uploads_restricted(session_key):
                send_document = self.transport.send_document
                send_message = self.transport.send_message
            # WeCom has no interactive buttons -> no decider (deny-by-default for
            # INTERACTIVE; auto/trust still auto-approve via the driver ladder).
            renderer = WeComRenderer(
                self.client,
                inbound.req_id,
                inbound.response_url,
                WECOM_CAPABILITIES,
                session_key=session_key,
                chat_id=userid,
                send_document=send_document,
                send_message=send_message,
            )
            await drive_turn(
                ChannelTurn(
                    start_priority=person_priority(inbound.person_origin),
                    channel_type="wecom",
                    # The token ``/stop`` names this sender by.
                    owner=owner_token("wecom", (userid,)),
                    session_key=session_key,
                    inbound_route=inbound_route,
                    # Session-directive consumer: monitor_start / autonudge_stop /
                    # ... return a marker TurnDriver decodes; apply it against THIS
                    # turn's session key (dashboard-only directives stay refused
                    # for channel sessions).
                    directive_consumer=build_directive_consumer(
                        session_key=session_key, sessions=self.sessions, dispatcher=self
                    ),
                    conversation_id=conversation_id,
                    agent=agent,
                    user_text=text,
                    renderer=renderer,
                    approval_mode=APPROVAL_INTERACTIVE if guest else self.approval_mode,
                    decider=None,  # WeCom can't render approve/deny buttons
                    # With no widget, INTERACTIVE is deny-by-default here, so the
                    # global grant is the channel's only way to let a tool through.
                    # Passed as a predicate, not a bool: a grant that lapses
                    # mid-turn must stop auto-approving the rest of that turn.
                    auto_approve_session=None if guest else lambda: safety_override().is_active(),
                    minimal_context=guest,
                    deny_all_tools=guest,
                    staged_paths=tuple(media_temp_paths),
                    # Uploads are confined to the provider's OWN resolved cwd, read
                    # once the session exists (the first turn of a generation has
                    # none before this), plus its `$KIROCREW_SCRATCH`, where the
                    # agent stages screenshots. Without a root they stay off.
                    bind_provider=lambda p: renderer.authorize_upload_root(
                        getattr(p, "cwd", "") or "",
                        scratch_root=str(getattr(p, "work_scratch_dir", None) or ""),
                    ),
                    persist=lambda user_text, reply, is_new: self._persist_turn(
                        session_key, user_text, reply, is_new, agent, images
                    ),
                    notice=lambda sk, provider: self._maybe_notice(inbound, sk, provider, gen=gen),
                    audit_caller=f"wecom:{userid}",
                    after_persist=_surface_new_session,
                    user_display_name=self._display_name(userid),
                ),
                sessions=self.sessions,
                ctx_builder=self.ctx_builder,
            )
        finally:
            self._conv.record_turn_end(userid, time.time())
            if media_temp_paths:
                # The ingest pipeline hands ownership of the DECRYPTED temp
                # files to us. In a finally because a cancelled turn (gateway
                # shutdown) would otherwise leave the user's plaintext
                # attachment on disk. Off-loop: unlinking can block on a
                # network-backed TMPDIR.
                await asyncio.to_thread(cleanup_attachments, media_temp_paths)

    async def _handle_busy(
        self,
        inbound: Any,
        session_key: str,
        *,
        override: str | None = None,
        payload: str = "",
    ) -> None:
        """Mid-turn message: fold into the running turn via steer.

        WeCom replies are bound to the inbound request, so a queued-then-drained
        reply can't be delivered reliably later -- WeCom steers rather than
        queueing (capability-driven, like the no-proactive-send gate).

        ``steer()`` returning True only means the session exists, not that a turn
        is active, so it can't detect the is_busy->finished race. Re-check
        ``is_busy`` (the semaphore, which tracks turn-active) instead: if the
        turn already finished, run the message as a fresh turn (safe -- is_busy
        is now False, so no re-entry loop); if a turn is still in flight but
        steer isn't possible yet (cold start, no session id), ask the user to
        resend rather than silently dropping the message.
        """
        assert self.client is not None
        if not self.sessions.is_busy(session_key):
            await self.handle_message(inbound)
            return
        # A ``/queue`` directive asks for the message to be answered AFTER this
        # turn. WeCom cannot honour that: a reply is addressed by the inbound
        # req_id, and holding the message means answering it against a request
        # that has since been answered. Say so instead of silently steering it,
        # which would merge text the user explicitly asked to keep separate.
        if override == "queue":
            await self.client.say(inbound, "ℹ️ 本渠道暂不支持排队，回复结束后请重新发送这条消息。")
            return
        steer_text = payload if override == "steer" and payload else inbound.text
        provider = self.sessions.get_provider(session_key)
        steer = getattr(provider, "steer", None)
        # ``is_busy`` stays True through post-turn bookkeeping (all await
        # points), so it alone can't tell a live turn from one that just
        # finished. Gate steer on ``has_active_turn`` (parity with Telegram):
        # steering a prompt that already ended is silently swallowed and would
        # falsely acknowledge a merge. When no turn is live, fall through to the
        # resend prompt instead.
        has_active = getattr(provider, "has_active_turn", None)
        live = has_active is None or bool(has_active())
        # A compaction (this dispatcher's /compact or hard-threshold compaction, or
        # Crew's automatic one) runs a prompt that answers nothing, so a message
        # steered into it is never answered: it gets the resend prompt instead.
        steered = bool(
            live
            and session_key not in self._compacting
            and not compaction_in_flight(self.sessions, session_key)
            and getattr(provider, "supports_steer", False)
            and steer is not None
            and await steer(steer_text)
        )
        if steered:
            await self.client.say(inbound, "⏳ 已合并到当前回复")
        else:
            await self.client.say(inbound, "⏳ 正在处理上一条，请稍后重发")

    # ── Helpers ────────────────────────────────────────────────────────────

    def _resolve_agent(self, userid: str | None = None) -> str:
        return self.agent or self._default_agent.for_route(
            self._conv, userid, self.cfg, self._live_cfg
        )

    def _display_name(self, userid: str) -> str:
        """Sender's name from ``wecom.allowed_users``, else the raw userid.

        WeCom's inbound frame carries only an opaque userid, so resolve the
        operator-set name for ``[CURRENT USER]``, mirroring Slack's name fallback.
        """
        for u in getattr(self.cfg.wecom, "allowed_users", []):
            if u.get("userid") == userid:
                # Return the operator-set name ONLY when it is a non-empty
                # string. A truthy non-string (e.g. YAML ``name: 123`` coerced
                # to int) would otherwise flow into ``[CURRENT USER]`` marker
                # scrubbing, which assumes ``str`` and raises — crashing every
                # turn for that user. The loader type-checks ``userid`` but not
                # ``name``, so guard it here.
                name = u.get("name")
                if isinstance(name, str) and name:
                    return name
                return userid
        return userid

    async def _uploads_restricted(self, session_key: str) -> bool:
        """True when this session must not ship local file bytes to WeCom.

        The shared incognito/temporary predicate (``upload_gate.uploads_restricted``)
        that ``file_send`` applies on this channel too, so one session cannot refuse
        a file there and ship it inline. The persisted-transcript probe is passed in
        because ``messaging`` may not import ``dashboard``; imported here,
        function-local, because the dashboard imports the channel transports.
        """
        from kiro_crew.dashboard.handlers._shared import _probe_persisted_session

        return await uploads_restricted(
            getattr(self, "dashboard_state", None),
            session_key,
            channel_type="wecom",
            persisted_probe=_probe_persisted_session,
        )

    def _is_guest(self, userid: str) -> bool:
        return self.transport is not None and self.transport.is_guest(userid)

    def _session_key(self, userid: str) -> str:
        # A guest's bucket is per-peer and under the tool-less agent, as on
        # WhatsApp: never the operator's unified bucket (its history), and never a
        # key bound to a tooled session (`get_or_create` keeps a session's agent).
        gen = self._conv.current_gen(userid)
        guest = self._is_guest(userid)
        return build_dm_session_key(
            "wecom",
            TOOLLESS_TURN_AGENT if guest else self._resolve_agent(userid),
            userid,
            gen=gen,
            dm_scope=DM_SCOPE_PER_CHANNEL_PEER if guest else str(self.cfg.messaging.dm_scope),
        )

    def _seed_gen(self, userid: str) -> int:
        # Both buckets share this peer's generation counter, so seed from the max.
        operator_gen = seed_generation(
            self.sessions,
            channel="wecom",
            agent=self._resolve_agent(userid),
            user_id=userid,
            dm_scope=str(self.cfg.messaging.dm_scope),
        )
        guest_gen = seed_generation(
            self.sessions,
            channel="wecom",
            agent=TOOLLESS_TURN_AGENT,
            user_id=userid,
            dm_scope=DM_SCOPE_PER_CHANNEL_PEER,
        )
        return max(operator_gen, guest_gen)

    def _persist_turn(
        self,
        session_key: str,
        user_text: str,
        reply_text: str,
        is_new: bool,
        agent: str | None = None,
        images: Sequence[str] = (),
    ) -> None:
        """Record the turn to conversation_log (dashboard visibility + restart).

        *images* are the pictures downloaded for the message: the log keeps a copy
        with the session, because the turn deletes their temp files when it ends.
        """
        if self.conv_log is None:
            return
        self.conv_log.append(
            session_key, "user", user_text, agent=agent, mid=mint_row_mid(), ingested_images=images
        )
        if reply_text:
            self.conv_log.append(
                session_key, "assistant", reply_text, agent=agent, mid=mint_row_mid()
            )
        if is_new:
            title = (
                _redact_at_write_boundary("user", user_text or "").strip().replace("\n", " ")[:40]
            )
            title = title or "WeCom"
            self.conv_log.set_title(session_key, title)

    async def _notice_bubble(self, inbound: "WeComInbound", text: str) -> None:
        """Send a threshold notice as a SEPARATE bubble, on its OWN request id.

        Kept out of the answer buffer -- and thus out of the persisted turn -- so
        it is never replayed next turn as though the assistant said it.

        A PUSH, not ``client.say``: this runs between ``on_done`` and the renderer's
        ``close()``, and ``say`` would open a stream on the SAME inbound ``req_id``,
        so a refusal ACK for the answer's sealing frame would be attributed to the
        notice and defeat ``_recover_unconfirmed_seal``. A push has its own req_id
        and confirmed acceptance. The conversation is warm: the user just wrote.
        """
        assert self.client is not None
        try:
            if not await self.client.send_proactive(inbound.userid, text):
                logger.warning("WeCom: the threshold notice was refused by the platform")
        except Exception:
            logger.debug("WeCom: notice bubble send failed", exc_info=True)

    async def _maybe_notice(
        self, inbound: "WeComInbound", session_key: str, provider: Any, *, gen: int
    ) -> None:
        """Context-length handling, surfaced as a separate bubble post-turn.

        Soft threshold nudges the user to /compact or /new; hard threshold forces
        a compaction so the window never overflows. The backend autocompactor is
        an additional safety net.

        *gen* is the chat's generation when the turn began. Once ``/new`` has moved
        the chat on, the notices and the chat's once-per-conversation flag belong
        to the fresh conversation, so the old turn neither speaks nor touches it.
        """
        userid = inbound.userid
        current = self._conv.current_gen(userid) == gen
        pct = self.sessions.check_context_usage(session_key, provider)
        soft, hard = self._thresholds()
        if recycle_backend(provider):
            # Crew restarts this backend's session at the threshold; warn once
            # before it, offering a fresh start instead of a compaction.
            if current and recycle_warning_should_send(
                self.sessions, self._conv, userid, session_key, pct
            ):
                await self._notice_bubble(inbound, context_recycle_warning_zh())
            return
        if pct >= soft:
            # Capability gate: no forced compaction to run and the
            # soft nudge's /compact advice cannot work — the backend compacts
            # on its own as context fills.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                logger.debug("WeCom: context notice skipped — %s compacts itself", unsupported)
                return
        if pct >= hard:
            if current:
                self._conv.clear_awaiting(userid)
            self._compacting.add(session_key)
            try:
                await start_compaction(provider)
                # A failed or timed-out compaction is a RETURNED result, not an
                # exception, so the notice is posted only for a completed one.
                cr = await provider.wait_for_compaction(
                    timeout=self.sessions.compact_wait_budget_secs()
                )
                if cr["type"] == "completed":
                    # ``/new`` may have moved the chat on while the compaction ran.
                    if self._conv.current_gen(userid) == gen:
                        await self._notice_bubble(inbound, "🗜️ 上下文接近上限，已自动压缩。")
                else:
                    logger.warning("WeCom hard-threshold compaction reported %s", cr["type"])
            except Exception:
                logger.debug("WeCom hard-threshold compaction failed", exc_info=True)
            finally:
                self._compacting.discard(session_key)
        elif pct >= soft and current and not self._conv.is_awaiting(userid):
            self._conv.set_awaiting(userid)
            await self._notice_bubble(
                inbound,
                "⚠️ 对话上下文已较长，回复 /compact 压缩，或 /new 开始新对话。",
            )

    async def _ingest_media(
        self, inbound: "WeComInbound", text: str, userid: str
    ) -> tuple[str | None, list[str], list[str]]:
        """Download, decrypt and inline any inbound media.

        Returns ``(prompt_text, temp_paths, image_paths)``; ``None`` text means the
        message was handled without running a turn. ``inbound.attachments`` is
        cleared either way, so a refused item can never be ingested twice on
        re-entry. *image_paths* are the pictures among *temp_paths*.

        The busy check is made AFTER the download as well as before, because a
        decrypt+download takes real time and a turn can start while it is in
        flight. Without the second check the already-written temp files would be
        inlined into a steer whose files this frame then deletes.
        """
        pairs = list(inbound.attachments or [])
        if not pairs:
            return text, [], []
        assert self.client is not None
        if self.sessions.is_busy(self._session_key(userid)):
            inbound.attachments = []
            await self.client.say(inbound, "⏳ 正在处理上一条消息，请稍后重新发送附件。")
            return (text if (text or "").strip() else None), [], []
        try:
            result = await process_wecom_attachments(pairs, proxy=self.client.proxy)
        except Exception:
            # One unreadable attachment must not lose the message. The user is
            # TOLD, because silence here is indistinguishable from the bot
            # ignoring them.
            logger.exception("WeCom: attachment ingestion failed for %s", userid)
            inbound.attachments = []
            note = "[附件无法读取]"
            return (f"{text}\n\n{note}" if text else note), [], []
        inbound.attachments = []
        temp_paths = list(result.temp_paths)
        if self.sessions.is_busy(self._session_key(userid)):
            if temp_paths:
                await asyncio.to_thread(cleanup_attachments, temp_paths)
            await self.client.say(inbound, "⏳ 正在处理上一条消息，请稍后重新发送附件。")
            return (text if (text or "").strip() else None), [], []
        for rejection in result.rejections:
            logger.info("WeCom: attachment refused for %s: %s", userid, rejection)
        return append_attachment_context(text, result), temp_paths, list(result.image_paths)

    # ── Dashboard mirror ───────────────────────────────────────────────────

    def _origin_mirror_link(self, inbound: "WeComInbound") -> ChannelLink:
        """The mirror location for the conversation this turn was read in.

        One definition shared by the automatic bind, ``/link`` and ``/unlink``: an
        unlink matches an occupied location by VALUE, so a second spelling of
        "this chat" would let the release miss the binding the bind wrote.

        WeCom has no thread or topic concept — the conversation IS the session —
        so ``thread_id`` is always None.
        """
        return ChannelLink("wecom", channel_id=inbound.userid, thread_id=None)

    async def _bind_origin_mirror(self, session_key: str, inbound: "WeComInbound") -> None:
        """Mirror this conversation's dashboard tab back to WeCom, unasked.

        The rule, the re-assert and the opt-out all live in the shared
        ``bind_origin_mirror``; this only supplies WeCom's spelling of "this
        conversation". Reachable at all only because ``aibot_send_msg`` exists —
        before it there was nothing to deliver a mirrored reply with.

        The shared bind is OFFLOADED because it consults
        ``SessionManager.mirror_opt_out``, and that read WRITES: a refusal stored
        under an older generation key is promoted to the bucket inside
        ``batched_save``, whose block exit rewrites the whole session map inline on
        the calling thread. On the loop that is a disk write on the turn path — this
        runs on EVERY inbound message — so a one-time migration would stall every
        other conversation and the WS heartbeat behind it.
        """
        location = self._origin_mirror_link(inbound)
        await asyncio.to_thread(
            bind_origin_mirror, self.sessions, key=session_key, location=location
        )
        # ALSO record it as the session's ORIGIN: the auto-compaction notice is
        # delivered only via ``get_origin_link``. Origin and mirror are the same
        # place for WeCom, and set_origin_link is in-memory and bounded.
        # Guarded by the SAME key-based test ``bind_origin_mirror`` applies, and for
        # the same reason: under ``dm_scope="unified"`` every allowed user's DMs
        # collapse into one ``unified:{agent}`` bucket, so "the origin conversation"
        # has no single answer. Recording one user as the shared session's origin
        # would send unattended output — a subagent completion, a cron result — into
        # whichever user happened to write last. The test reads the KEY rather than
        # this channel's config, because the key is what the binding hangs off.
        setter = getattr(self.sessions, "set_origin_link", None)
        if setter is not None and channel_namespace_of(session_key) != DM_SCOPE_UNIFIED:
            setter(session_key, location)

    async def _handle_link(self, inbound: "WeComInbound") -> None:
        """Re-enable mirroring of this conversation's dashboard tab back here.

        Mirroring is automatic, so this is the withdrawal of a previous
        ``/unlink`` rather than the only way to turn it on. Clearing the opt-out is
        the load-bearing half: rebinding without it would be undone by the next
        automatic bind.
        """
        assert self.client is not None
        key = self._session_key(inbound.userid)
        # ``set_mirror_opt_out`` opens ``batched_save`` INTERNALLY, whose exit
        # writes the whole map inline, so it is offloaded to keep the disk write off
        # the loop. The other calls reach ``_save`` directly, which schedules one
        # debounced flush in a worker thread; do not wrap them in a batch.
        # The conversation's own authorized peer is binding the chat it writes
        # from, so this link MINTS the row's admission (``kiro_crew.mirror_admission``).
        location = self._origin_mirror_link(inbound)
        location = replace(location, admission=sign_mirror_admission(key, location) or None)
        await asyncio.to_thread(self.sessions.set_mirror_opt_out, key, False)
        self.sessions.set_mirror_link(
            key,
            location,
            reason=UNBIND_REASON_ORIGIN_REBIND,
        )
        # Drop any pre-unification row so a stale binding cannot outlive the rebind.
        self.sessions.clear_mirror_link(
            legacy_dashboard_mirror_key(key), reason=UNBIND_REASON_ORIGIN_REBIND
        )
        await self.client.say(
            inbound, "✅ 已连接。dashboard 上这个会话的回复也会同步到这里。发送 /unlink 可停止。"
        )

    async def _handle_unlink(self, inbound: "WeComInbound") -> None:
        assert self.client is not None
        key = self._session_key(inbound.userid)
        # Persist the refusal BEFORE releasing: mirroring is re-asserted on every
        # inbound turn, so a release alone would be undone by the next message.
        # Both offloaded, for the reason spelled out in _handle_link: this one
        # batches internally, and ``release_conversation_location`` opens a batch of
        # its own to free the location atomically. Ordering survives the offload
        # because each ``to_thread`` is awaited before the next begins.
        await asyncio.to_thread(self.sessions.set_mirror_opt_out, key, True)
        reply, _swept = await asyncio.to_thread(
            release_conversation_location,
            self.sessions,
            key=key,
            location=self._origin_mirror_link(inbound),
            channel="wecom",
        )
        await self.client.say(inbound, reply)

    async def _handle_stop(self, inbound: "WeComInbound") -> None:
        """Hard cancel: abort the reply that is running.

        The cancel is COOPERATIVE — an ACP ``session/cancel`` notification with no
        ack wait, so the acknowledgement to the user is immediate and the turn
        stops at its next safe point. It is fire-and-forget for the same reason the
        shared contract gives: on a shared runtime this cannot force-kill a
        co-tenant process, and waiting would make ``/stop`` feel broken.

        WeCom holds no queue (see ``_handle_busy``), so there is nothing else to
        clear — the running turn is the whole of what ``/stop`` owns here.
        """
        assert self.client is not None
        session_key = self._session_key(inbound.userid)
        owner = owner_token("wecom", (inbound.userid,))
        # Before the Stop record: a Stop the session's own automatic compaction
        # declines ends nothing and must record nothing.
        if compaction_in_flight(self.sessions, session_key):
            # A repeat within the window is the second press and forces. Keyed
            # by the presser too: under a unified ``dm_scope`` one session key
            # is every user's, and another user's declined Stop must not arm
            # this user's first press.
            if not consume_stop_declined(session_key, inbound.userid):
                # Sent before the marker is armed: an undelivered warning plus an
                # armed escalation is a retry that hard-resets the session with
                # this user never told that it would.
                client = self.client
                await decline_stop(
                    session_key,
                    inbound.userid,
                    lambda: client.say(inbound, STOP_DECLINED_COMPACTING_TEXT),
                )
                return
            await note_user_stop(self.sessions, session_key, owner)
            try:
                # Through the queue-keeping helper: this channel queues nothing
                # itself, but under a unified ``dm_scope`` the key is shared
                # with channels that do, and the hard reset would pop their
                # queued messages and unlink their attachments. The presser's
                # own token matches none of those entries, so all are carried.
                forced = await force_stop_keeping_others(
                    self.sessions,
                    session_key,
                    entries_queued_by(owner),
                )
            except Exception:
                logger.warning("wecom /stop: force stop failed for %s", session_key, exc_info=True)
                forced = False
            await self.client.say(inbound, _STOPPED_TEXT if forced else _STOP_FAILED_TEXT)
            return
        # Recorded before the busy check, so a Stop landing while the session is
        # between an abandoned attempt and its replay still counts (see
        # ``note_user_stop``).
        await note_user_stop(self.sessions, session_key, owner)
        if not self.sessions.is_busy(session_key):
            await self.client.say(inbound, "ℹ️ 当前没有正在生成的回复。")
            return
        provider = self.sessions.get_provider(session_key)
        cancel = getattr(provider, "cancel", None)
        if cancel is None:
            await self.client.say(inbound, "⚠️ 当前会话不支持停止，请稍后重试。")
            return
        try:
            outcome = await cancel(wait_ack_timeout=0)
        except Exception:
            logger.warning("WeCom /stop: cancel failed for %s", session_key, exc_info=True)
            await self.client.say(inbound, _STOP_FAILED_TEXT)
            return
        arm_cancelled_turn(self.sessions, session_key, outcome)
        await self.client.say(inbound, _STOPPED_TEXT)

    async def _handle_compact(self, inbound: "WeComInbound") -> None:
        """In-place ACP ``/compact`` on the user's current session."""
        assert self.client is not None
        session_key = self._session_key(inbound.userid)
        # Serialize compaction against the turn semaphore: compacting while a
        # turn is mutating the same session races the transcript. Distinguish a
        # busy session (ask the user to retry) from an absent one (nothing to
        # compact), and always release what we acquired.
        if not await self.sessions.try_acquire(session_key):
            if self.sessions.is_retiring(session_key):
                await self.client.say(inbound, COMPACT_ACCOUNT_CHANGED_REPLY_ZH)
            elif self.sessions.has_session(session_key):
                await self.client.say(inbound, "⏳ 正在处理上一条消息，请稍后再试 /compact。")
            else:
                await self.client.say(inbound, "ℹ️ 当前没有可压缩的对话。")
            return
        self._compacting.add(session_key)
        try:
            provider = self.sessions.get_provider(session_key)
            if provider is None:
                await self.client.say(inbound, "ℹ️ 当前没有可压缩的对话。")
                return
            # Capability gate, mirroring the dashboard's compact gate: a
            # backend that cannot serve a manual /compact treats the prompt as
            # ordinary text and never answers, so dispatching would strand the
            # unbounded wait below. Informational (this surface speaks Chinese;
            # the wording translates ``compact_unsupported_reply``), never an
            # error.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                logger.debug("WeCom: manual /compact declined — %s compacts itself", unsupported)
                await self.client.say(
                    inbound,
                    compact_unsupported_reply_zh(unsupported),
                )
                return
            await start_compaction(provider)
            # Failure and timeout come back as the result's ``type``, not as an
            # exception, so the receipt is read off it rather than assumed.
            cr = await provider.wait_for_compaction(
                timeout=self.sessions.compact_wait_budget_secs()
            )
            if cr["type"] == "completed":
                await self.client.say(inbound, "🗜️ 已压缩上下文。")
            elif cr["type"] == "failed":
                await self.client.say(inbound, "⚠️ 压缩失败，请重试。")
            else:
                await self.client.say(inbound, COMPACT_TIMED_OUT_REPLY_ZH)
        except Exception:
            logger.exception("WeCom /compact failed for %s", session_key)
            await self.client.say(inbound, "⚠️ 压缩失败，请重试。")
        finally:
            self._compacting.discard(session_key)
            self.sessions.release(session_key)
