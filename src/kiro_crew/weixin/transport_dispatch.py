"""Full new-path dispatch: WeixinTransport -> TurnDriver -> WeixinRenderer.

``WeixinTransport.receive()`` authorizes + normalizes an inbound iLink message
and hands the neutral ``InboundMessage`` to :meth:`WeixinDispatcher.handle_message`,
which mirrors the WeCom/Telegram transport dispatch:

    command intercept (/new, /compact)
    -> construct WeixinRenderer + on_turn_start (typing indicator on)
    -> session acquire -> context build
    -> TurnDriver.run(provider, renderer)   # shared redaction + approval ladder
    -> post-turn (record_success, persist, soft/hard threshold notice)  # guarded
    -> renderer.close() + session release   # in finally

iLink has no interactive buttons and no callback handler, so the driver runs
``decider``-less. That alone would leave the INTERACTIVE ladder denying every
tool, so ``ChannelTurn.auto_approve_session`` carries the process-global
safety-override grant (``auto``/``trust`` modes still auto-approve on their
own). The security ``tool_gate`` and the ``spawn_run`` auto-approve are wired by
the shared pipeline off ``ctx_builder.hooks`` (channel-neutral) so this module
never imports ``kiro_crew.slack``.

Unlike WeCom, iLink CAN send proactively (a reply is not bound to the inbound
request), so a mid-turn message is queued via steer and, when no turn is live,
simply run as a fresh turn.

Dependency direction is ``weixin -> messaging`` (allowed).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_switch_command import LiveDefaultAgent
from kiro_crew.approval_mode_live import ApprovalModeSource, LiveApprovalMode
from kiro_crew.config import live
from kiro_crew.config.sections import _normalize_threshold_pair
from kiro_crew.history import _redact_at_write_boundary, mint_row_mid
from kiro_crew.messaging import privacy_mode
from kiro_crew.messaging.attachments import append_attachment_context
from kiro_crew.messaging.attachments import cleanup as cleanup_attachments
from kiro_crew.messaging.commands import (
    COMPACT_ACCOUNT_CHANGED_REPLY_ZH,
    COMPACT_TIMED_OUT_REPLY_ZH,
    DEFAULT_DASHBOARD_TTL_SECS,
    arm_cancelled_turn,
    compact_unsupported_backend,
    compact_unsupported_reply_zh,
    context_recycle_warning_zh,
    format_ttl,
    note_user_stop,
    recycle_backend,
    recycle_warning_should_send,
    start_compaction,
)
from kiro_crew.messaging.conversation import reserve_new_generation
from kiro_crew.messaging.dispatch import (
    TOOLLESS_TURN_AGENT,
    ChannelTurn,
    build_directive_consumer,
    drive_turn,
    hold_inbound_callback,
    inbound_permitted,
)
from kiro_crew.messaging.driver import APPROVAL_INTERACTIVE
from kiro_crew.messaging.inbound_spool import InboundRoute
from kiro_crew.messaging.link import (
    DM_SCOPE_PER_CHANNEL_PEER,
    ChannelLink,
    build_dm_session_key,
    seed_generation,
)
from kiro_crew.messaging.queue_drain import entries_queued_by, owner_token
from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.messaging.upload_gate import uploads_restricted
from kiro_crew.safety_override import safety_override
from kiro_crew.sel import sel
from kiro_crew.session_lifecycle import (
    STOP_DECLINED_COMPACTING_TEXT,
    compaction_in_flight,
    consume_stop_declined,
    decline_stop,
    force_stop_keeping_others,
)
from kiro_crew.start_priority import person_priority
from kiro_crew.weixin.attachments import attachment_names, process_weixin_attachments
from kiro_crew.weixin.commands import ConversationState, build_help, parse_command
from kiro_crew.weixin.transport import WEIXIN_CAPABILITIES
from kiro_crew.weixin.turn_renderer import WeixinRenderer

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.context import ContextBuilder
    from kiro_crew.history import ConversationLog
    from kiro_crew.session import SessionManager
    from kiro_crew.weixin.client import ContextTokenStore, TypingTicketCache, WeixinClient
    from kiro_crew.weixin.transport import WeixinTransport

logger = logging.getLogger(__name__)

# ── Bot-facing strings, owned here rather than inline at each send ──
# One block so the channel's whole voice is visible at once and a wording change
# is one edit. These are CHINESE because iLink addresses WeChat users in it;
# backend-owned strings have no catalog path yet
# (docs/system-specs/common/code-style.md), so the owning module
# is the unit of ownership.
_ATTACHMENT_WITH_COMMAND = "📎 附件未读取：这条是命令消息，请把附件单独发送。"
_NEW_SESSION = "✅ 已开始新对话"
# Three states, not two. The cancel is COOPERATIVE: the ack goes out after only
# writing session/cancel, so the turn stops at its next safe point and the bubble
# may still move for a moment -- "正在停止" is what the user will actually observe.
# And a busy session whose cancel FAILED must not be told nothing was running: that
# is the case /stop exists for, and cancel failures cluster on exactly those turns.
_STOPPING = "⏹ 正在停止当前回复…"
_STOP_FAILED = "⚠️ 停止失败，请重试。"
_NOTHING_RUNNING = "ℹ️ 当前没有正在生成的回复。"
_RESEND_AFTER_TURN = "⏳ 上一条消息还在处理中，附件无法在这轮读取，请等回复结束后重新发送。"
_STEER_MERGED = "⏳ 已合并到当前回复"
_STEER_UNAVAILABLE = "⏳ 正在处理上一条，请稍后重发"
_AUTO_COMPACTED = "🗜️ 上下文接近上限，已自动压缩。"
_SOFT_THRESHOLD = "⚠️ 对话上下文已较长，回复 /compact 压缩，或 /new 开始新对话。"
_COMPACT_BUSY = "⏳ 正在处理上一条消息，请稍后再试 /compact。"
_COMPACT_NOTHING = "ℹ️ 当前没有可压缩的对话。"
_COMPACT_ACCOUNT_CHANGED = COMPACT_ACCOUNT_CHANGED_REPLY_ZH
_COMPACT_DONE = "🗜️ 已压缩上下文。"
_COMPACT_FAILED = "⚠️ 压缩失败，请重试。"
_DASHBOARD_LINK = "🔗 仪表板登录链接（请在 {link} 内打开，登录后保持 {session}）：\n{url}"
# A listed sender who is not ``weixin.owner_user_id`` gets a session under their
# own id, which the owner's pages refuse; say so instead of letting it look broken.
_DASHBOARD_NOT_OWNER = "ℹ️ 此链接以你自己的身份登录，打不开主人的会话和设置（主人的 ID 由 weixin.owner_user_id 指定）。"
_DASHBOARD_GUEST = "🔒 只有允许列表中的用户可以获取仪表板链接。"
_DASHBOARD_FAILED = "⚠️ 无法生成仪表板链接，请重试。"


class WeixinDispatcher:
    """Coordinates Weixin turns onto the shared ``TurnDriver``.

    One instance per gateway lifetime. Holds the per-user conversation state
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
        account_id: str,
        ctx_store: "ContextTokenStore",
        typing_cache: "TypingTicketCache | None" = None,
        agent: str | None = None,
        conv_log: "ConversationLog | None" = None,
        approval_mode: ApprovalModeSource = APPROVAL_INTERACTIVE,
    ) -> None:
        self.sessions = sessions
        self.ctx_builder = ctx_builder
        self.cfg = cfg
        self.account_id = account_id
        self.ctx_store = ctx_store
        self.typing_cache = typing_cache
        self.agent = agent
        self.conv_log = conv_log
        self.approval_mode = approval_mode
        self.client: "WeixinClient | None" = None
        # Set by maybe_start_weixin after construction; the config applier pushes
        # reloaded authorization fields at it.
        self.transport: "WeixinTransport | None" = None
        self._default_agent = LiveDefaultAgent()
        self._conv = ConversationState(seed_fn=self._seed_gen, bucket_fn=self._resolve_agent)
        # Held on self: the watcher holds the owner WEAKLY.
        self._config_sub = live.watch_section(
            self, "weixin", "messaging", target="transport", name="WeixinDispatcher"
        )

    # ── Live config ────────────────────────────────────────────────────────

    def _live_cfg(self) -> "KiroCrewConfig":
        """The config in force NOW, for a per-turn read.

        The watcher's snapshot when armed, else a fingerprint-cached ``load()``,
        else the boot copy -- a rotation window or a threshold is not an
        authorization decision, so a momentarily unreadable file keeps the turn
        running on the value the operator last had in force.
        """
        return live.current(self.cfg, log_prefix="weixin")

    def _thresholds(self) -> tuple[int, int]:
        """``(soft, hard)`` context thresholds from the live config.

        Re-runs the loader's pair normalization: read live without it, an
        inverted pair makes the soft nudge unreachable because ``_maybe_notice``
        tests ``pct >= hard`` first.
        """
        section = self._live_cfg().weixin
        return _normalize_threshold_pair(
            int(getattr(section, "soft_threshold_pct", 80)),
            int(getattr(section, "hard_threshold_pct", 95)),
        )

    # ── Turn dispatch (transport's dispatch callback) ──────────────────────

    async def handle_message(self, inbound: InboundMessage) -> str | bool | None:
        """Reserve and drive one authorized inbound Weixin callback.

        Returns the session key the message was steered into when it was folded
        into a running turn: the transport waits for that session's turn before
        it counts the message as answered. Returns False when the message was
        neither run nor spooled (the shutdown gate refused it and the spool write
        failed), so the transport never counts it as handled. Else None.
        """
        assert self.client is not None, "WeixinDispatcher.client must be set"
        inbound_route = InboundRoute(
            conversation_id=inbound.conversation_id,
            text=inbound.text,
            user_id=inbound.user_id,
            attachments_dropped=len(inbound.attachments or ()),
            attachment_names=attachment_names(inbound.attachments or []),
        )
        # The transport's receive() awaits this inline on its caller's task, which
        # may be long-lived. A task-done lease could therefore stay held until
        # disconnect and defer every later update; this scope releases exactly
        # when this one callback returns.
        admission = hold_inbound_callback(
            self.sessions,
            channel_type="weixin",
            route=inbound_route,
        )
        async with admission as admitted:
            if not admitted:
                return False if admission.spooled is False else None
            # Recheck governance only after this accepted callback is visible;
            # the off-loop policy read must not precede reservation. Only a
            # message this dispatcher acts on as /stop claims the pure-cancel
            # exemption: Weixin has no buttons, so it is the one off-switch.
            stop_text = inbound.text if parse_command(inbound.text) == "stop" else ""
            if not await inbound_permitted(
                "weixin", text=stop_text, has_attachments=bool(inbound.attachments)
            ):
                return None
            return await self._handle_admitted(inbound)

    async def _handle_admitted(self, inbound: InboundMessage) -> str | bool | None:
        """Drive one callback after update admission has been reserved."""
        user_id = inbound.user_id
        text = inbound.text
        logger.info("weixin inbound from %s: %d chars", user_id, len(text or ""))

        # ── Command intercept (no LLM session needed) ──
        # A command is the WHOLE message (``parse_command`` matches only an exact
        # alias), so media riding along with one is not something the agent could
        # act on: the command path runs no turn, and downloading the object just
        # to discard it would spend a CDN round trip for nothing. It is still
        # said out loud rather than dropped in silence, which is the failure mode
        # this channel's media support exists to remove.
        cmd = parse_command(text)
        if cmd is not None:
            if inbound.attachments:
                await self._say(user_id, _ATTACHMENT_WITH_COMMAND)
            if cmd == "new":
                self._conv.bump_gen(user_id)
                saved = await reserve_new_generation(
                    self.sessions,
                    self._session_key(user_id),
                    channel_type="Weixin",
                )
                message = _NEW_SESSION
                if not saved:
                    message += "\n⚠️ 新对话无法保存，重启后可能恢复到上一段对话。"
                await self._say(user_id, message)
                return None
            if cmd == "help":
                await self._say(user_id, build_help())
                return None
            if cmd == "stop":
                # Before any turn dispatch: /stop is the one message that must not
                # be folded into the running turn it exists to abort.
                await self._handle_stop(user_id)
                return None
            if cmd == "dashboard":
                await self._handle_dashboard(user_id)
                return None
            self._conv.clear_awaiting(user_id)
            await self._handle_compact(user_id)
            return None

        # ── Attachment ingestion (mirrors Telegram/Discord) ──
        # Ingestion produces temp files whose paths are inlined into the text,
        # and only the fresh-turn path (``session/prompt``) turns those paths
        # into image blocks. ``steer()`` sends raw text and is fire-and-forget,
        # so a mid-turn attachment would be cleaned up in this frame's
        # ``finally`` before the running turn ever read the steer -- handing the
        # model a path to a deleted file. So a live turn means no ingestion: the
        # sender is told to resend once the turn ends, and any accompanying text
        # still reaches the turn via steer.
        attachment_temp_paths: list[str] = []
        images: list[str] = []
        # Captured BEFORE ingestion, which clears ``inbound.attachments`` and
        # inlines the temp paths into the text. The durable inbound spool needs
        # both originals: the attachment names tell the restart notice which
        # media was not carried over, and the pre-ingestion text is what the
        # notice quotes -- the ingested form holds paths to temp files that are
        # gone after a restart.
        original_text = text
        original_attachments = attachment_names(inbound.attachments or [])
        if inbound.attachments:
            ingested, attachment_temp_paths, images = await self._ingest_or_refuse(
                inbound, user_id, text
            )
            if ingested is None:
                return None
            text = ingested
            inbound.text = text

        try:
            return await self._drive(
                inbound,
                user_id,
                text,
                original_text=original_text,
                original_attachments=original_attachments,
                images=images,
                staged_paths=attachment_temp_paths,
            )
        finally:
            if attachment_temp_paths:
                await asyncio.to_thread(cleanup_attachments, attachment_temp_paths)

    async def _ingest_or_refuse(
        self, inbound: InboundMessage, user_id: str, text: str
    ) -> tuple[str | None, list[str], list[str]]:
        """Ingest the message's attachments, or refuse them for a live turn.

        Returns ``(text, temp_paths, image_paths)``, where ``text`` is ``None`` when
        there is nothing left to run -- a refused media-only message -- and
        ``image_paths`` are the pictures among ``temp_paths``. ``inbound`` is
        mutated so a refused attachment cannot be ingested again on re-entry.

        The busy check is made twice on purpose. A CDN download takes real time,
        so a turn can start *while* it is in flight; without the second check the
        already-downloaded paths would be inlined into a steer whose files this
        frame then deletes -- the exact failure the first check exists to
        prevent. On the second check the downloads are discarded immediately
        rather than at the end of the frame, and only the original caption goes
        on. There is no suspension point between that check and ``_drive``'s own
        one, so the two cannot disagree.
        """
        if self.sessions.is_busy(self._session_key(user_id)):
            inbound.attachments = []
            await self._say_resend_after_turn(user_id)
            return (text if (text or "").strip() else None), [], []

        try:
            result = await process_weixin_attachments(inbound.attachments)
        except Exception:
            # One unreadable attachment must not lose the message. The user is
            # told, because silence here is the exact bug this replaced.
            logger.exception("weixin: attachment ingestion failed for %s", user_id)
            inbound.attachments = []
            note = "[Attachment could not be read]"
            return (f"{text}\n\n{note}" if text else note), [], []

        inbound.attachments = []
        temp_paths = list(result.temp_paths)
        if self.sessions.is_busy(self._session_key(user_id)):
            if temp_paths:
                await asyncio.to_thread(cleanup_attachments, temp_paths)
            await self._say_resend_after_turn(user_id)
            return (text if (text or "").strip() else None), [], []

        return append_attachment_context(text, result), temp_paths, list(result.image_paths)

    async def _say_resend_after_turn(self, user_id: str) -> None:
        """Tell a mid-turn sender their attachment needs resending."""
        await self._say(user_id, _RESEND_AFTER_TURN)

    async def _drive(
        self,
        inbound: InboundMessage,
        user_id: str,
        text: str,
        *,
        original_text: str = "",
        original_attachments: tuple[str, ...] = (),
        images: Sequence[str] = (),
        staged_paths: Sequence[str] = (),
    ) -> str | bool | None:
        """Session acquisition + turn dispatch for one already-ingested message.

        ``original_text`` / ``original_attachments`` (one name per attachment) are
        the pre-ingestion values, which this frame cannot recover: ingestion clears
        ``inbound.attachments`` and rewrites the text with temp paths that are gone
        after a restart. They exist for the durable inbound spool. ``images`` are
        the pictures ingestion downloaded, which the persisted row keeps a copy of.
        ``staged_paths`` is every path ingestion saved (``ChannelTurn.staged_paths``).
        """
        assert self.client is not None
        # ── Mid-turn concurrency: check the CURRENT-generation key for an
        # in-flight turn BEFORE any idle/daily rotation (rotating first could
        # mint a new key and miss the running turn).
        session_key = self._session_key(user_id)
        if self.sessions.is_busy(session_key):
            return await self._handle_busy(inbound, session_key)

        messaging = self._live_cfg().messaging
        self._conv.maybe_rotate(
            user_id,
            time.time(),
            idle_minutes=messaging.idle_reset_minutes,
            daily_reset_hour=messaging.daily_reset_hour,
        )
        session_key = self._session_key(user_id)
        conversation_id = f"weixin:{user_id}"
        gen = self._conv.current_gen(user_id)
        agent = self._resolve_agent(user_id)
        # A sender admitted only by dm_policy="open" may CHAT, not act: the guest
        # posture the shared dispatcher gives an untrusted sender (Audience.GUEST).
        # The configured mode would let `auto` approve their tool calls, YOLO would
        # too, and the owner's memory would reach their prompt.
        guest = self._is_guest(user_id)
        # The guest's turn runs on the tool-less agent, so its transcript and the
        # slot surfaced from it must name that agent, not the operator's.
        if guest:
            agent = TOOLLESS_TURN_AGENT

        renderer = WeixinRenderer(
            self.client,
            user_id,
            WEIXIN_CAPABILITIES,
            ctx_store=self.ctx_store,
            account_id=self.account_id,
            typing_cache=self.typing_cache,
            session_key=session_key,
            # An incognito or temporary session keeps printing a picture's path,
            # the same ceiling every other channel's inline upload applies.
            uploads_allowed=not await self._uploads_restricted(session_key),
        )

        # The turn skeleton (acquire -> identity -> context -> TurnDriver ->
        # guarded post-turn -> finally close/release) lives once in
        # messaging.dispatch. Only the weixin-specific pieces are injected.
        outcome = await drive_turn(
            ChannelTurn(
                start_priority=person_priority(inbound.person_origin),
                channel_type="weixin",
                # The token ``/stop`` names this sender by.
                owner=owner_token("weixin", (user_id,)),
                session_key=session_key,
                # Durable inbound spool: the peer id IS the reply
                # target on this DM-only channel, and the reply's context_token
                # is already persisted off-loop, so the restart notice can land.
                # ``original_text`` with NO fallback to the ingested ``text``: the
                # ingested form inlines temp paths, and quoting those in the
                # notice would disclose the crew's on-disk layout for nothing.
                inbound_route=InboundRoute(
                    conversation_id=inbound.conversation_id,
                    text=original_text,
                    user_id=user_id,
                    attachments_dropped=len(original_attachments),
                    attachment_names=original_attachments,
                ),
                # Session-directive consumer: monitor_start / autonudge_stop /
                # ... return a marker TurnDriver decodes; apply it against THIS
                # turn's session key (dashboard-only directives stay refused
                # for channel sessions).
                directive_consumer=build_directive_consumer(
                    session_key=session_key, sessions=self.sessions, dispatcher=self
                ),
                conversation_id=conversation_id,
                # The peer's DM, spelled as the dashboard's ``user:<id>`` target
                # resolves: this chat becomes its session's origin and mirror, so a
                # file_send or a dashboard-side turn on the session comes back here.
                origin_conversation=ChannelLink("weixin", channel_id=user_id),
                agent=agent,
                user_text=text,
                renderer=renderer,
                approval_mode=APPROVAL_INTERACTIVE if guest else self.approval_mode,
                decider=None,  # iLink can't render approve/deny buttons
                # No buttons means no way to approve a tool in band, so without
                # an out-of-band grant the INTERACTIVE ladder denies every tool
                # and the agent can only talk. This is the SAME process-global
                # grant the dashboard toggle and Slack's `/kirocrew yolo` drive,
                # so it needs no iLink command of its own and it still expires.
                # Read per request, not captured at boot, so arming it (or
                # letting it lapse) takes effect on the next tool rather than
                # after a gateway restart. It does NOT weaken the PreToolUse
                # gate: TurnDriver runs the sensitive-path keystone, the
                # governance ceiling and the deny-list ahead of this rung, so a
                # hard deny still wins. With no grant the predicate is False and
                # every tool still needs an approval this channel cannot give.
                auto_approve_session=None if guest else lambda: safety_override().is_active(),
                minimal_context=guest,
                deny_all_tools=guest,
                staged_paths=tuple(staged_paths),
                # Pictures upload only from the provider's OWN resolved cwd and its
                # `$KIROCREW_SCRATCH`, read when the provider binds: on a session's
                # first turn there is no provider before this point.
                bind_provider=lambda p: renderer.authorize_upload_root(
                    getattr(p, "cwd", "") or "",
                    scratch_root=str(getattr(p, "work_scratch_dir", None) or ""),
                ),
                persist=lambda user_text, reply, is_new: self._persist_turn(
                    session_key, user_text, reply, is_new, agent, images
                ),
                after_persist=self._surface_own_session,
                notice=lambda sk, provider: self._maybe_notice(user_id, sk, provider, gen=gen),
                audit_caller=f"weixin:{user_id}",
            ),
            sessions=self.sessions,
            ctx_builder=self.ctx_builder,
        )
        self._conv.record_turn_end(user_id, time.time())
        # Refused by shutdown between admission and the prompt, with no spool
        # entry (``spooled`` is set only on that refusal): never run and never
        # recorded, so it is not handled.
        if getattr(outcome, "spooled", None) is False:
            return False
        return None

    async def _uploads_restricted(self, session_key: str) -> bool:
        """True when this session must not ship local file bytes to Weixin.

        The shared ceiling (:func:`kiro_crew.messaging.upload_gate.uploads_restricted`):
        an incognito or temporary conversation never uploads. The ceiling is handed no
        dashboard state here, so the durable privacy flags are restored first. The
        persisted-transcript probe is passed in because ``messaging`` may not import
        ``dashboard``.
        """
        # circular import: the dashboard gateway imports the channel transports.
        from kiro_crew.dashboard.handlers._shared import _probe_persisted_session

        # The ceiling reads no dashboard state here, so restore the durable flags (a
        # mode saved before a restart, e.g. under a unified dm_scope) from this
        # dispatcher's own session manager before the ceiling reads them.
        await privacy_mode.hydrate_inbound(self.sessions, session_key)
        return await uploads_restricted(
            None,
            session_key,
            channel_type="weixin",
            persisted_probe=_probe_persisted_session,
        )

    async def _handle_busy(self, inbound: InboundMessage, session_key: str) -> str | bool | None:
        """Mid-turn message: fold into the running turn via steer.

        ``steer()`` returning True only means the session exists, not that a turn
        is active, so it can't detect the is_busy->finished race. Gate on
        ``has_active_turn`` (parity with Telegram/WeCom): if the turn already
        finished, run the message as a fresh turn (safe — is_busy is now False,
        so no re-entry loop). Returns *session_key* when the message was steered.
        """
        assert self.client is not None
        if not self.sessions.is_busy(session_key):
            return await self.handle_message(inbound)
        provider = self.sessions.get_provider(session_key)
        steer = getattr(provider, "steer", None)
        has_active = getattr(provider, "has_active_turn", None)
        live = has_active is None or bool(has_active())
        steered = bool(
            live
            and getattr(provider, "supports_steer", False)
            and steer is not None
            and await steer(inbound.text)
        )
        if steered:
            await self._say(inbound.user_id, _STEER_MERGED)
            return session_key
        await self._say(inbound.user_id, _STEER_UNAVAILABLE)
        return None

    # ── Helpers ────────────────────────────────────────────────────────────

    async def _handle_stop(self, user_id: str) -> None:
        """Hard cancel: abort the in-flight turn for this conversation.

        Cooperative before it is fatal -- ``cancel(wait_ack_timeout=0)`` writes
        the ACP ``session/cancel`` notification and returns, so the ack to the
        user is immediate and the turn stops at its next safe point. Waiting here
        would hold the reply behind the very turn being stopped.

        The semaphore is deliberately NOT touched: ``drive_turn``'s ``finally``
        owns the release, and releasing one this method never acquired would free
        the session while its turn is still unwinding.
        """
        session_key = self._session_key(user_id)
        owner = owner_token("weixin", (user_id,))
        # Before the Stop record and the queue clear: a Stop the session's own
        # automatic compaction declines ends nothing and must destroy nothing.
        if compaction_in_flight(self.sessions, session_key):
            # A repeat within the window is the second press and forces. Keyed
            # by the presser too: under a unified ``dm_scope`` one session key
            # is every user's, and another user's declined Stop must not arm
            # this user's first press.
            if not consume_stop_declined(session_key, user_id):
                # Sent before the marker is armed: an undelivered warning plus an
                # armed escalation is a retry that hard-resets the session with
                # this user never told that it would.
                await decline_stop(
                    session_key,
                    user_id,
                    lambda: self._say(user_id, STOP_DECLINED_COMPACTING_TEXT),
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
                logger.warning("weixin /stop: force stop failed for %s", session_key, exc_info=True)
                forced = False
            await self._say(user_id, _STOPPING if forced else _STOP_FAILED)
            return
        # Recorded before the busy check, so a Stop landing while the session is
        # between an abandoned attempt and its replay still counts (see
        # ``note_user_stop``).
        await note_user_stop(self.sessions, session_key, owner)
        # Three states. A busy session whose cancel could not run must NOT be told
        # nothing was running -- that is the wedged turn /stop exists for, and the
        # is_busy check one line up already proved otherwise.
        ack = _NOTHING_RUNNING
        if self.sessions.is_busy(session_key):
            # Branch on the RETURNED outcome, not on whether the call raised.
            # ``cancel`` is typed ``CancelOutcome`` and swallows its own failures --
            # ``AcpRuntimeDead`` and any other exception come back as ``"error"``
            # rather than propagating -- so a try/except alone reports "stopping"
            # for a cancel that never happened, which is the same lie as telling
            # someone watching a live reply that nothing is running.
            ack = _STOP_FAILED
            provider = self.sessions.get_provider(session_key)
            cancel = getattr(provider, "cancel", None)
            if cancel is not None:
                try:
                    outcome = await cancel(wait_ack_timeout=0)
                except Exception:
                    # A provider that raises instead of returning an outcome (the
                    # contract allows either shape to reach here) stays a failure.
                    logger.warning("weixin /stop: cancel failed for %s", session_key, exc_info=True)
                else:
                    if outcome in ("acked", "timeout"):
                        # timeout means the cancel WAS written and the ack has not
                        # landed yet, which is what "正在停止" already describes.
                        ack = _STOPPING
                        arm_cancelled_turn(self.sessions, session_key, outcome)
                    elif outcome == "no_turn":
                        # No provider turn. A session still held is most often a turn
                        # still building its prompt, which the Stop recorded above
                        # ends unprompted; a released one finished in between.
                        ack = _STOPPING if self.sessions.is_busy(session_key) else _NOTHING_RUNNING
                    else:
                        logger.warning(
                            "weixin /stop: cancel returned %r for %s", outcome, session_key
                        )
        await self._say(user_id, ack)

    async def _handle_dashboard(self, user_id: str) -> None:
        """Send a presigned login link, opened within the link window, for a one-hour session.

        Only a sender on ``weixin.allowed_user_ids`` gets one; a guest admitted by
        ``dm_policy="open"`` is refused before any token exists. The owner's own
        link carries the owner's dashboard session, as on Telegram: the sender must
        be the id the owner named as theirs (``weixin.owner_user_id``), read live
        so a removed owner stops at once. Being the only allow-listed id is NOT
        that proof: an operator may allow-list one other person. The subject is the
        one the dashboard's owner gate admits (its owner id, else ``local-app``), so
        that link needs the dashboard attached. Every other link stays under the
        sender's own id, which the owner's chat refuses. iLink is DM-only, so there
        is no group to refuse.
        """
        caller = f"weixin:{user_id}"
        # No transport means no roster to check the sender against: no link.
        if self.transport is None or self.transport.is_guest(user_id):
            # A refused credential request is a permission decision, audited
            # (backend-security-controls); no token exists on this path.
            sel().log_api_access(
                caller=caller,
                operation="weixin.dashboard_token",
                outcome="denied",
                source="weixin",
                error="no_transport" if self.transport is None else "not_allow_listed",
            )
            await self._say(user_id, _DASHBOARD_GUEST)
            return
        # Imported here, not at module scope: `messaging` must not import
        # `dashboard`, and this keeps the token module off the channel's import
        # path until someone asks for a link.
        from kiro_crew.dashboard.token_auth import (
            LINK_WINDOW_SECS,
            generate_token,
            owner_mint_extra,
        )
        from kiro_crew.dashboard.urls import (
            dashboard_origin,
            login_link_host,
            parse_dashboard_url,
        )

        ttl_secs = DEFAULT_DASHBOARD_TTL_SECS
        try:
            owner_id = self._live_cfg().weixin.owner_user_id
            state = getattr(self, "dashboard_state", None)
            is_owner = state is not None and bool(owner_id) and user_id == owner_id
            if is_owner:
                from kiro_crew.shared_crew.owner import DEFAULT_OWNER_SUBJECT

                subject = str(getattr(state, "owner_id", "") or "") or DEFAULT_OWNER_SUBJECT
                token = generate_token(subject, ttl_seconds=ttl_secs, extra=owner_mint_extra())
            else:
                token = generate_token(user_id, ttl_seconds=ttl_secs)
            origin = dashboard_origin(self.cfg.dashboard.url)
            if not origin:
                # No configured dashboard.url: fall back to the local port
                # (parse_dashboard_url applies the KIROCREW_PORT override).
                _, port = parse_dashboard_url(self.cfg.dashboard.url)
                origin = f"http://{login_link_host('localhost', port)}:{port}"
            # Credential issuance MUST be audited (backend-security-controls),
            # like every other channel's dashboard_token row.
            sel().log_api_access(
                caller=caller,
                operation="weixin.dashboard_token",
                outcome="ok",
                source="weixin",
                resources=f"ttl={ttl_secs}",
            )
        except Exception:
            logger.warning("weixin /dashboard: token generation failed", exc_info=True)
            try:
                sel().log_api_access(
                    caller=caller,
                    operation="weixin.dashboard_token",
                    outcome="error",
                    source="weixin",
                    resources=f"ttl={ttl_secs}",
                )
            except Exception:
                # The audit trail must never turn a user-facing failure reply
                # into a crash; the warning above already captured the error.
                pass
            await self._say(user_id, _DASHBOARD_FAILED)
            return
        reply = _DASHBOARD_LINK.format(
            # The mint's own clamp: the link must be opened within this window.
            link=format_ttl(min(LINK_WINDOW_SECS, ttl_secs)),
            session=format_ttl(ttl_secs),
            url=f"{origin}/?token={token}",
        )
        if not is_owner:
            reply += "\n" + _DASHBOARD_NOT_OWNER
        await self._say(user_id, reply)

    async def _say(self, user_id: str, text: str) -> bool:
        """One-shot out-of-band message (command ack / notice); did it land?

        Most callers ignore the answer -- an ack is cosmetic beside the command's
        effect. One does not: the compaction decline arms an escalation that
        resets the session on the next press, and this text is the only thing
        that makes that press informed, so a send whose error is logged here
        returns ``False`` and arms nothing.
        """
        assert self.client is not None
        try:
            await self.client.send_message(
                to=user_id,
                text=text,
                context_token=self.ctx_store.get(self.account_id, user_id),
                client_id=uuid.uuid4().hex,
            )
        except Exception:
            logger.warning("weixin: out-of-band send failed", exc_info=True)
            return False
        return True

    def _resolve_agent(self, user_id: str | None = None) -> str:
        return self.agent or self._default_agent.for_route(
            self._conv, user_id, self.cfg, self._live_cfg
        )

    def _is_guest(self, user_id: str) -> bool:
        return self.transport is not None and self.transport.is_guest(user_id)

    def _session_key(self, user_id: str) -> str:
        # A guest's bucket is per-peer and under the tool-less agent, as on
        # WhatsApp: never the operator's unified bucket (its history), and never a
        # key bound to a tooled session (`get_or_create` keeps a session's agent).
        gen = self._conv.current_gen(user_id)
        guest = self._is_guest(user_id)
        return build_dm_session_key(
            "weixin",
            TOOLLESS_TURN_AGENT if guest else self._resolve_agent(user_id),
            user_id,
            gen=gen,
            dm_scope=DM_SCOPE_PER_CHANNEL_PEER if guest else str(self.cfg.messaging.dm_scope),
        )

    def _seed_gen(self, user_id: str) -> int:
        # Both buckets share this peer's generation counter, so seed from the max.
        operator_gen = seed_generation(
            self.sessions,
            channel="weixin",
            agent=self._resolve_agent(user_id),
            user_id=user_id,
            dm_scope=str(self.cfg.messaging.dm_scope),
        )
        guest_gen = seed_generation(
            self.sessions,
            channel="weixin",
            agent=TOOLLESS_TURN_AGENT,
            user_id=user_id,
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

        Each row is stamped with a durable ``mid``. A channel turn runs on the
        dispatcher's own session, so unlike the dashboard dual-writers there is no
        ``_ChatSlot.append`` to mint the id and hand it back -- this writer is the
        first and only place the row exists, so it mints its own. See
        :func:`kiro_crew.history.mint_row_mid` for why the identity has to be
        durable rather than re-derived per materialization.

        An incognito or temporary session writes no row and no title: the mode
        ``_uploads_restricted`` restored before the turn holds here too.
        """
        if self.conv_log is None or privacy_mode.is_restricted(session_key):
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
            title = title or "WeChat"
            self.conv_log.set_title(session_key, title)

    async def _surface_own_session(self) -> None:
        # Circular import: dashboard boot imports channel packages.
        from kiro_crew.dashboard.channel_slots import surface_dispatcher_session

        await surface_dispatcher_session(self)

    async def _maybe_notice(
        self, user_id: str, session_key: str, provider: Any, *, gen: int
    ) -> None:
        """Context-length handling, surfaced as a separate message post-turn.

        Soft threshold nudges the user to /compact or /new; hard threshold forces
        a compaction so the window never overflows. The backend autocompactor is
        an additional safety net.

        *gen* is the chat's generation when the turn began. Once ``/new`` has moved
        the chat on, the notices and the chat's once-per-conversation flag belong
        to the fresh conversation, so the old turn neither speaks nor touches it.
        """
        current = self._conv.current_gen(user_id) == gen
        pct = self.sessions.check_context_usage(session_key, provider)
        soft, hard = self._thresholds()
        if recycle_backend(provider):
            # Crew restarts this backend's session at the threshold; warn once
            # before it, offering a fresh start instead of a compaction.
            if current and recycle_warning_should_send(
                self.sessions, self._conv, user_id, session_key, pct
            ):
                await self._say(user_id, context_recycle_warning_zh())
            return
        if pct >= soft:
            # Capability gate: no forced compaction to run and the
            # soft nudge's /compact advice cannot work — the backend compacts
            # on its own as context fills.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                logger.debug("weixin: context notice skipped — %s compacts itself", unsupported)
                return
        if pct >= hard:
            if current:
                self._conv.clear_awaiting(user_id)
            try:
                await start_compaction(provider)
                # A failed or timed-out compaction is a RETURNED result, not an
                # exception, so the notice is posted only for a completed one.
                cr = await provider.wait_for_compaction(
                    timeout=self.sessions.compact_wait_budget_secs()
                )
                if cr["type"] == "completed":
                    # ``/new`` may have moved the chat on while the compaction ran.
                    if self._conv.current_gen(user_id) == gen:
                        await self._say(user_id, _AUTO_COMPACTED)
                else:
                    logger.warning("weixin hard-threshold compaction reported %s", cr["type"])
            except Exception:
                logger.debug("weixin hard-threshold compaction failed", exc_info=True)
        elif pct >= soft and current and not self._conv.is_awaiting(user_id):
            self._conv.set_awaiting(user_id)
            await self._say(user_id, _SOFT_THRESHOLD)

    async def _handle_compact(self, user_id: str) -> None:
        """In-place ACP ``/compact`` on the user's current session."""
        session_key = self._session_key(user_id)
        # Serialize compaction against the turn semaphore: compacting while a
        # turn is mutating the same session races the transcript.
        if not await self.sessions.try_acquire(session_key):
            if self.sessions.is_retiring(session_key):
                await self._say(user_id, _COMPACT_ACCOUNT_CHANGED)
            elif self.sessions.has_session(session_key):
                await self._say(user_id, _COMPACT_BUSY)
            else:
                await self._say(user_id, _COMPACT_NOTHING)
            return
        try:
            provider = self.sessions.get_provider(session_key)
            if provider is None:
                await self._say(user_id, _COMPACT_NOTHING)
                return
            # Capability gate (mirroring the dashboard's gate): a
            # backend that cannot serve a manual /compact treats the prompt as
            # ordinary text and never answers, so dispatching would strand the
            # unbounded wait below. Informational, never an error.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                logger.debug("weixin: manual /compact declined — %s compacts itself", unsupported)
                await self._say(user_id, compact_unsupported_reply_zh(unsupported))
                return
            await start_compaction(provider)
            # Failure and timeout come back as the result's ``type``, not as an
            # exception, so the receipt is read off it rather than assumed.
            cr = await provider.wait_for_compaction(
                timeout=self.sessions.compact_wait_budget_secs()
            )
            if cr["type"] == "completed":
                await self._say(user_id, _COMPACT_DONE)
            elif cr["type"] == "failed":
                await self._say(user_id, _COMPACT_FAILED)
            else:
                await self._say(user_id, COMPACT_TIMED_OUT_REPLY_ZH)
        except Exception:
            logger.exception("weixin /compact failed for %s", session_key)
            await self._say(user_id, _COMPACT_FAILED)
        finally:
            self.sessions.release(session_key)
