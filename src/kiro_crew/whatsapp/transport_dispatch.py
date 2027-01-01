"""Dispatch glue: WhatsAppTransport -> shared drive_turn -> WhatsAppRenderer.

Mirrors the weixin dispatcher, plus the WhatsApp group flow: an unprompted
rules-mode turn injects the group's rules and the silence contract, delivers
nothing when the model answers the sentinel, and only starts the group
cooldown after an actually-delivered unprompted reply.

Dependency direction is ``whatsapp -> messaging`` (allowed).
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_switch_command import LiveDefaultAgent
from kiro_crew.approval_mode_live import ApprovalModeSource, LiveApprovalMode
from kiro_crew.config import live
from kiro_crew.config.loader import config_local_path, config_path, read_merged_config_files
from kiro_crew.config.sections import _normalize_threshold_pair
from kiro_crew.embeddings_shared import warm_embedder_for_person_soon
from kiro_crew.history import _redact_at_write_boundary, mint_row_mid
from kiro_crew.messaging.approval import (
    TextReplyApprovalDecider,
    answers_prompt,
    deliver_verdict,
    parse_approval_reply,
    pending_for,
)
from kiro_crew.messaging.commands import (
    compact_refusal_plain_text,
    compact_unsupported_backend,
    context_recycle_warning,
    recycle_backend,
    recycle_warning_should_send,
    start_compaction,
)
from kiro_crew.messaging.conversation import (
    ConversationState,
    reserve_new_generation,
)
from kiro_crew.messaging.dispatch import (
    TOOLLESS_TURN_AGENT,
    ChannelTurn,
    admit_inbound_callback,
    delivery_is_muted,
    drive_turn,
    inbound_permitted,
)
from kiro_crew.messaging.driver import APPROVAL_INTERACTIVE
from kiro_crew.messaging.inbound_spool import InboundRoute
from kiro_crew.messaging.link import build_dm_session_key, seed_generation
from kiro_crew.messaging.queue_drain import owner_token
from kiro_crew.messaging.renderer import display_safe
from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.session_lifecycle import (
    STOP_DECLINED_COMPACTING_TEXT,
    compaction_in_flight,
    consume_stop_declined,
    decline_stop,
)
from kiro_crew.start_priority import person_priority
from kiro_crew.voice_reply import PROVIDER_POLLY, synthesis_settings, synthesize_and_deliver
from kiro_crew.whatsapp.commands import (
    COMPACT_ACCOUNT_CHANGED_TEXT,
    COMPACT_AUTO_TEXT,
    COMPACT_BUSY_TEXT,
    COMPACT_FAILED_TEXT,
    COMPACT_NOTHING_TEXT,
    COMPACT_TIMED_OUT_TEXT,
    COMPACTED_TEXT,
    CONTEXT_LONG_TEXT,
    NEW_SESSION_TEXT,
    STATUS_UNAVAILABLE_TEXT,
    STOP_NOTHING_RUNNING_TEXT,
    STOPPED_TEXT,
    help_text,
    is_operator_only,
    parse_command,
)
from kiro_crew.whatsapp.group_gate import build_silence_contract
from kiro_crew.whatsapp.jids import is_group_jid, wa_id_to_user_jid
from kiro_crew.whatsapp.transport import WHATSAPP_CAPABILITIES, WhatsAppTransport
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.whatsapp.client import WhatsAppClient

logger = logging.getLogger(__name__)

#: Scope segment appended to a group JID for a non-operator's own session bucket
#: in that group. Colon-free by construction, so it is one more scope segment in
#: the ``{channel}:{agent}:{chat_type}:{scope}`` key shape.
GUEST_SCOPE_SEGMENT = "guest"

#: The receipt a sender gets while a reply is still streaming into their chat.
BUSY_NOTE = "Still working on the last message; please resend shortly."

#: The receipt for a follow-up folded into the running reply. It posts below the
#: bubble the fold sealed, and any answer opens below it. It promises no answer
#: below, because the running answer may already cover the follow-up.
FOLD_NOTE = "Got it, adding that to this reply."

#: Phase reactions placed on the OPERATOR'S OWN inbound message, like Slack's
#: status reactions. Not on ours: whether a linked device may react to a message
#: the account itself sent is unverified.
#:
#: Chat content, not dashboard UI, so the no-emoji-in-UI rule does not apply.
REACTION_WORKING = "\N{HOURGLASS WITH FLOWING SAND}"
REACTION_DONE = "\N{WHITE HEAVY CHECK MARK}"
REACTION_FAILED = "\N{WARNING SIGN}"
#: Clearing is a reaction with an empty body, per the WhatsApp convention.
REACTION_CLEAR = ""


class WhatsAppDispatcher:
    """Owns per-conversation state and drives turns for the WhatsApp channel."""

    approval_mode = LiveApprovalMode()

    def __init__(
        self,
        cfg: Any,
        sessions: Any,
        ctx_builder: Any,
        *,
        approval_mode: ApprovalModeSource,
        agent: str = "",
    ) -> None:
        self.cfg = cfg
        self.sessions = sessions
        self.ctx_builder = ctx_builder
        self.approval_mode = approval_mode
        self.agent = agent
        self.client: "WhatsAppClient | None" = None
        self.transport: WhatsAppTransport | None = None
        self.conv_log: Any = None
        self._default_agent = LiveDefaultAgent()
        # Seeded from the persisted session map, as every sibling channel is: the
        # counter is in-memory, so without a seed it restarts at 0 after a gateway
        # restart and the next ``/new`` advances 0 -> 1 straight back onto the
        # ``:gen1`` still on disk, resuming the conversation the operator
        # explicitly discarded.
        self._conv: ConversationState[str] = ConversationState(
            seed_fn=self._seed_gen, bucket_fn=self._resolve_agent
        )
        # Held on self: the watcher holds the owner WEAKLY, so a subscription
        # dropped here would be collected and the applier would silently stop
        # firing.
        self._config_sub = live.watch_section(
            self, "whatsapp", "messaging", target="transport", name="WhatsAppDispatcher"
        )
        # The renderer of the turn holding each session, so a follow-up folded into
        # it can tell it the answer must now go below. Bounded: one per session.
        self._running_renderers: dict[str, WhatsAppRenderer] = {}
        # Session keys whose compaction prompt this dispatcher is running; the
        # mid-turn steer reads it.
        self._compacting: set[str] = set()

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
        return live.current(self.cfg, log_prefix="whatsapp")

    def _thresholds(self) -> tuple[int, int]:
        """``(soft, hard)`` context thresholds from the live config.

        Re-runs the loader's own pair normalization, because reading the two
        fields live without it can leave ``soft > hard`` and make the soft nudge
        unreachable -- ``_maybe_notice`` tests ``pct >= hard`` first.
        """
        section = self._live_cfg().whatsapp
        return _normalize_threshold_pair(
            int(getattr(section, "soft_threshold_pct", 80)),
            int(getattr(section, "hard_threshold_pct", 95)),
        )

    async def handle_message(self, inbound: InboundMessage) -> None:
        """Transport dispatch callback: one normalized inbound message."""
        assert self.transport is not None
        verdict = self.transport.pending_verdicts.get(id(inbound))
        group = is_group_jid(inbound.conversation_id)
        inbound_route = None if group else self._inbound_route(inbound)
        if not await admit_inbound_callback(
            self.sessions,
            channel_type="whatsapp",
            route=inbound_route,
        ):
            return
        if group:  # a group message has no route, so admission did not start the model load
            warm_embedder_for_person_soon()

        # Recheck governance only after this accepted callback is census-visible;
        # otherwise the off-loop policy read opens an uncounted restart window.
        # The bare-cancel exemption remains unchanged.
        if not await inbound_permitted(
            "whatsapp",
            text=inbound.text,
            has_attachments=bool(inbound.attachments),
        ):
            return
        may_steer = verdict.may_steer if verdict is not None else not group

        # An approval answer is consumed BEFORE the command table and before the
        # model, because a bare "1" or "no" is meaningless as either. Gated on
        # is_operator, not may_steer: a group member typing "1" must never
        # resolve the operator's pending tool.
        if self.transport.is_operator(inbound):
            receipt = self._consume_approval_reply(inbound)
            if receipt:
                await self._say(inbound.conversation_id, receipt)
                return

        command = parse_command(inbound.text)
        if command is not None:
            # Operator-only, not merely steer-allowed, for anything that acts ON
            # the session: with messaging.dm_scope="unified" every direct DM
            # shares one bucket, so under dm_policy allowlist/open a peer's /new
            # would discard the conversation the operator is using. The table
            # decides per command, which is what lets /help stay answerable: it
            # discloses the command list and nothing about the operator or host.
            if not may_steer:
                return
            if is_operator_only(command) and not self.transport.is_operator(inbound):
                return
            await self._handle_command(inbound, command)
            return

        await self._drive(inbound, verdict, inbound_route=inbound_route)

    def _consume_approval_reply(self, inbound: InboundMessage) -> str:
        """The receipt for an approval answer, or ``""`` if this is not one.

        Nothing is consumed unless a request is actually open for this
        conversation's session, so ``no`` is an ordinary message at every other
        moment -- the alternative, treating it as a verdict whenever it parses,
        would silently swallow a real reply.
        """
        verdict = parse_approval_reply(inbound.text)
        if not verdict:
            return ""
        transport = self.transport
        if transport is None:
            return ""
        session_key = self._session_key(
            inbound.conversation_id, is_operator=transport.is_operator(inbound)
        )
        entry = pending_for(session_key, inbound.conversation_id)
        if entry is None or not answers_prompt(entry, inbound.text):
            return ""
        return deliver_verdict(
            session_key, verdict, inbound.conversation_id, sessions=self.sessions
        )

    async def _handle_command(self, inbound: InboundMessage, command: str) -> None:
        """Run one command. Reply strings come from the command table's module,
        which is also what ``/help`` is derived from, so a command cannot ship
        with prose that contradicts its own help line."""
        scope = inbound.conversation_id
        if command == "new":
            self._conv.bump_gen(scope)
            saved = await reserve_new_generation(
                self.sessions,
                self._session_key(scope),
                channel_type="WhatsApp",
            )
            message = NEW_SESSION_TEXT
            if not saved:
                message += "\n⚠️ The new conversation could not be saved for restart."
            await self._say(scope, message)
        elif command == "compact":
            # Clear the nudge flag first, so the soft-threshold nudge can fire
            # again once the context refills after this compaction.
            self._conv.clear_awaiting(scope)
            await self._handle_compact(scope)
        elif command == "help":
            await self._say(scope, help_text())
        elif command == "status":
            await self._say(scope, self._status_text())
        elif command == "stop":
            await self._handle_stop(scope)

    def _status_text(self) -> str:
        """The shared runtime summary Slack's own ``status`` keyword posts.

        Guarded because it is a convenience, not a capability: a summary that
        cannot be built must not turn a status request into a failed turn.
        """
        try:
            from kiro_crew.stats import Stats

            return Stats().summary()
        except Exception:  # noqa: BLE001: a status read must not fail the turn
            logger.warning("whatsapp: could not build the status summary", exc_info=True)
            return STATUS_UNAVAILABLE_TEXT

    def _live_session_key(self, scope: str) -> str:
        """The session key of *scope* a command should act on.

        A group has two buckets, the operator's and the members' (tool-less
        agent, ``guest`` segment). A command typed by the operator addresses the
        conversation, not a bucket, so it acts on whichever bucket is busy; the
        operator's own when neither is. Only the operator reaches this: a
        non-operator's commands are dropped by the transport.
        """
        own = self._session_key(scope, is_operator=True)
        if is_group_jid(scope) and not self.sessions.is_busy(own):
            other = self._session_key(scope, is_operator=False)
            if self.sessions.is_busy(other):
                return other
        return own

    async def _handle_stop(self, scope: str) -> None:
        """Cooperative cancel, then report which of the two things happened.

        This is the channel's ONLY cancel affordance, so it says whether a running
        turn was interrupted or nothing was running: "stopped" for both would leave
        the operator unsure whether the reply they wait on is still coming.
        """
        session_key = self._live_session_key(scope)
        # A repeat within the window after a declined stop is the second press
        # and forces; the first decline records the marker below. Only the
        # operator reaches a command, so the conversation names the presser.
        force = consume_stop_declined(session_key, scope) and compaction_in_flight(
            self.sessions, session_key
        )
        try:
            # ``preserve_queue`` on the force: the hard reset pops the session
            # and its queue, and under a unified ``dm_scope`` that queue holds
            # other channels' messages; ``stop_turn`` parks them for the
            # successor instead. This channel queues nothing of its own.
            outcome = await (
                self.sessions.stop_turn(session_key, force=True, preserve_queue=True)
                if force
                else self.sessions.stop_turn(session_key)
            )
        except Exception:  # noqa: BLE001: the queue clear below still applies
            logger.warning("whatsapp: stop_turn failed", exc_info=True)
            outcome = None
        kind = str(getattr(outcome, "kind", outcome) or "")
        # ``idle`` with the session still held is most often a turn still building
        # its prompt, which the Stop ``stop_turn`` recorded ends unprompted. Read
        # before the awaits below, which that turn's ending may outpace.
        stopped = kind in ("soft", "hard") or (
            kind == "idle" and self.sessions.is_busy(session_key)
        )
        if kind == "compacting":
            # Sent before the marker is armed: an undelivered warning plus an
            # armed escalation is a retry that hard-resets the session with the
            # operator never told that it would.
            await decline_stop(
                session_key, scope, lambda: self._say(scope, STOP_DECLINED_COMPACTING_TEXT)
            )
            return
        # A message still waiting for fair admission holds no session, so
        # ``stop_turn`` cannot reach it; it ends here, unstarted. The operator's
        # Stop addresses the conversation, so it reaches both of a group's
        # buckets, under the conversation's token every wait here carries.
        # Imported here: the gate module loads the admission service.
        from kiro_crew.shared_crew.turn_gate import cancel_waiting_channel_turns

        owner = owner_token("whatsapp", (scope,))
        await cancel_waiting_channel_turns(self._session_key(scope, is_operator=True), owner)
        if is_group_jid(scope):
            await cancel_waiting_channel_turns(self._session_key(scope, is_operator=False), owner)
        await self._say(scope, STOPPED_TEXT if stopped else STOP_NOTHING_RUNNING_TEXT)

    async def _handle_compact(self, scope: str) -> None:
        """In-place ACP ``/compact`` on this conversation's current session.

        Serialized against the turn semaphore with ``try_acquire``: compacting
        while a turn mutates the same session interleaves JSON-RPC on one provider
        and races the transcript. A refused acquire is answered as "busy, ask
        again", "the Kiro account changed, so the next message restarts the
        conversation" or "nothing to compact", whichever is true. Whatever is
        acquired is always released.
        """
        session_key = self._live_session_key(scope)
        if not await self.sessions.try_acquire(session_key):
            receipt = COMPACT_NOTHING_TEXT
            try:
                if self.sessions.is_retiring(session_key):
                    receipt = COMPACT_ACCOUNT_CHANGED_TEXT
                elif self.sessions.has_session(session_key):
                    receipt = COMPACT_BUSY_TEXT
            except Exception:  # noqa: BLE001: a lookup failure must not eat the receipt
                logger.warning("whatsapp: session lookup failed", exc_info=True)
            await self._say(scope, receipt)
            return
        self._compacting.add(session_key)
        try:
            provider = self.sessions.get_provider(session_key)
            if provider is None:
                await self._say(scope, COMPACT_NOTHING_TEXT)
                return
            # Capability gate (as on the dashboard): a backend that cannot serve
            # a manual /compact treats the prompt as text and never answers,
            # stranding the wait below. Informational, never an error.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                logger.debug("whatsapp: manual /compact declined — %s compacts itself", unsupported)
                await self._say(scope, compact_refusal_plain_text(unsupported))
                return
            await start_compaction(provider)
            # Failure and timeout come back as the result's ``type``, not as an
            # exception, so the receipt is read off it rather than assumed.
            cr = await provider.wait_for_compaction(
                timeout=self.sessions.compact_wait_budget_secs()
            )
            if cr["type"] == "completed":
                await self._say(scope, COMPACTED_TEXT)
            elif cr["type"] == "failed":
                await self._say(scope, COMPACT_FAILED_TEXT)
            else:
                await self._say(scope, COMPACT_TIMED_OUT_TEXT)
        except Exception:
            logger.exception("whatsapp: /compact failed for %s", session_key)
            await self._say(scope, COMPACT_FAILED_TEXT)
        finally:
            self._compacting.discard(session_key)
            self.sessions.release(session_key)

    def _inbound_route(self, inbound: InboundMessage) -> InboundRoute | None:
        """The spool route for a DM: the user's own text and media names, or ``None``.

        Read from the transport's ``pending_original`` side table, which
        ``receive`` fills BEFORE ingestion rewrites ``inbound.text``. Same lifetime
        as ``pending_verdicts``. Deliberately NO fallback to ``inbound.text`` when
        the entry is absent: a fallback to the ingested prompt is the disclosure
        this table exists to prevent, so an envelope that did not come through
        ``receive`` is simply not spooled.
        """
        assert self.transport is not None
        original = self.transport.pending_original.get(id(inbound))
        if original is None:
            return None
        text, media = original
        return InboundRoute(
            conversation_id=inbound.conversation_id,
            text=text,
            user_id=inbound.user_id,
            attachments_dropped=len(media),
            attachment_names=media,
        )

    async def _drive(
        self,
        inbound: InboundMessage,
        verdict: Any,
        *,
        inbound_route: InboundRoute | None,
    ) -> None:
        assert self.transport is not None and self.client is not None
        transport = self.transport
        client = self.client
        scope = inbound.conversation_id
        is_operator = transport.is_operator(inbound)
        # A group's session key IS the group, so one session serves every member.
        # That makes "shared" a property of the conversation rather than of the
        # sender, which is what the context decision below has to key on.
        group = is_group_jid(scope)
        session_key = self._session_key(scope, is_operator=is_operator)
        unprompted = bool(verdict is not None and verdict.unprompted)
        busy = self.sessions.is_busy(session_key) or (
            group and self.sessions.is_busy(self._session_key(scope, is_operator=not is_operator))
        )
        if busy and unprompted and not is_operator:
            # Nobody addressed the bot, so a busy receipt answers a question nobody
            # asked: an unprompted turn is invisible until it speaks. The operator
            # keeps the steer, which folds a follow-up into the running reply.
            return
        if self.sessions.is_busy(session_key):
            await self._handle_busy(inbound, session_key)
            return
        if group and self.sessions.is_busy(self._session_key(scope, is_operator=not is_operator)):
            # Back-pressure is a property of the CONVERSATION: a group has two
            # buckets (the operator's and the members'), and a reply streaming
            # from either is a reply in this chat. The other bucket is never this
            # sender's to steer, so only the receipt is sent.
            await self._say(scope, BUSY_NOTE)
            return
        m = self._live_cfg().messaging
        self._conv.maybe_rotate(
            scope,
            time.time(),
            idle_minutes=m.idle_reset_minutes,
            daily_reset_hour=m.daily_reset_hour,
        )
        session_key = self._session_key(scope, is_operator=is_operator)
        gen = self._conv.current_gen(scope)
        agent = self._resolve_agent(scope)
        # Interactive approval by typed reply, only for a sender allowed to
        # approve and only for a turn someone is actually watching. An
        # unprompted group turn nobody asked for must not stop to request
        # permission: there is no one waiting to answer, so it would sit until
        # the deny-on-timeout fires. Leaving the decider None keeps that turn at
        # the driver's deny-by-default, which is the honest outcome.
        # Two separate conditions, kept apart because they gate different things:
        # WHO sent it decides whether the approval ladder applies at all, and
        # whether anyone is WATCHING decides whether a prompt can be answered.
        may_approve = is_operator and not unprompted
        # A non-operator's turn runs at INTERACTIVE with no decider, which is the
        # driver's deny-by-default. Passing the configured mode through would let
        # `auto` or `trust` approve tool calls for a sender who is merely allowed
        # to CHAT: dm_policy="open" admits a stranger and a configured group
        # admits its members. The approval ladder is not theirs to inherit.
        approval_mode = self.approval_mode if is_operator else APPROVAL_INTERACTIVE
        # Setting the mode is not enough on its own: the PreToolUse hook can answer
        # `auto_approve` and a session carrying Trust short-circuits, both ahead of
        # the interactive ladder. So an untrusted sender's turn also carries the
        # explicit switch. They can talk to the agent; they cannot make it act.
        deny_all_tools = not is_operator
        # The agent the turn runs on, for the transcript: the dashboard starts the
        # chat's session on the agent its transcript names, and one started on
        # another agent refuses the sender's next turn.
        turn_agent = TOOLLESS_TURN_AGENT if deny_all_tools else agent
        decider = (
            TextReplyApprovalDecider(session_key, sessions=self.sessions)
            if approval_mode == APPROVAL_INTERACTIVE and may_approve
            else None
        )
        renderer = WhatsAppRenderer(
            transport,
            client,
            inbound.conversation_id,
            WHATSAPP_CAPABILITIES,
            unprompted=unprompted,
            session_key=session_key,
            approval_session_key=session_key if decider is not None else None,
            # Resolved at delivery time: the shared pipeline acquires the
            # provider inside the turn, so its cwd is not known here yet.
            upload_root=lambda: self._provider_cwd(session_key),
            scratch_root=lambda: self._provider_scratch_dir(session_key),
        )
        user_text = inbound.text
        if unprompted:
            user_text = build_silence_contract(verdict.rules) + "\n\n" + user_text
        images = transport.pending_images.get(id(inbound), ())

        def _bind_provider(_provider: Any) -> None:
            # Published once the turn HOLDS the session, so a message admitted
            # mid-turn cannot take the slot from the running one.
            self._running_renderers[session_key] = renderer

        turn = ChannelTurn(
            start_priority=person_priority(inbound.person_origin),
            channel_type="whatsapp",
            # The conversation's token, whoever sent it: only the operator
            # reaches ``/stop``, and their Stop addresses the conversation.
            owner=owner_token("whatsapp", (scope,)),
            session_key=session_key,
            conversation_id=f"whatsapp:{scope}",
            # Durable inbound spool: DMs ONLY. The replay is a
            # restart notice gated on ``may_send_to``, and this transport's
            # ``may_send_to`` answers from ``dm_policy`` alone -- it knows
            # nothing of the group roster, so a group removed or set to ``off``
            # while the gateway was down would still receive the notice.
            # Rather than teach the egress gate a roster it was never asked to
            # hold, group routes are not declared and a refused group message
            # degrades as any un-spooled refusal does: lost, with no restart notice.
            #
            # The text is the PRE-INGESTION original the transport captured,
            # not ``inbound.text`` (by now rewritten with attachment context
            # and temp paths that are dead after a restart) and not
            # ``user_text`` (which can carry ``build_silence_contract`` --
            # private operating rules -- prepended to the model prompt). The
            # notice quotes the spooled text back into the conversation, so
            # only what the user actually sent may be spooled.
            inbound_route=inbound_route,
            agent=agent,
            user_text=user_text,
            renderer=renderer,
            approval_mode=approval_mode,
            decider=decider,
            auto_approve_session=(decider.trusted if decider is not None else None),
            deny_all_tools=deny_all_tools,
            staged_paths=tuple(inbound.attachments),
            unprompted=unprompted,
            # Private context is withheld whenever the SESSION is shared, not
            # merely when the current sender is not the operator. Denying
            # their tools does not reach this: the disclosure is in the
            # assembled context, before any tool runs.
            #
            # A group's key is the group, so one session serves every member.
            # Keying this on the sender alone leaked anyway, one turn later:
            # the operator addressing the agent in a group injected their
            # memory, lessons and skills into that shared session, and ACP
            # replays native history, so a member's own minimal-context turn
            # could still be answered out of it. The property that matters
            # belongs to the conversation, so a group turn is minimal for
            # everyone, INCLUDING the operator. The self-chat and DMs are
            # where context-rich work belongs; anything the agent says in a
            # group is visible to the group anyway.
            minimal_context=group or not is_operator,
            persist=(
                None
                if unprompted
                else lambda u, r, n: self._persist_turn(session_key, u, r, n, turn_agent, images)
            ),
            # The channel's ONLY reach into context accounting: this is what
            # calls check_context_usage, which is in turn the sole trigger
            # for the backend autocompactor. Omitting it leaves a
            # shared-pipeline channel with no compaction of any kind.
            notice=lambda sk, provider: self._maybe_notice(
                scope, sk, provider, unprompted=unprompted, gen=gen
            ),
            audit_caller=f"whatsapp:{inbound.user_id}",
            bind_provider=_bind_provider,
        )
        try:
            await self._react(inbound, REACTION_WORKING, session_key=session_key)
            await drive_turn(turn, sessions=self.sessions, ctx_builder=self.ctx_builder)
        finally:
            self._conv.record_turn_end(scope, time.time())
            if self._running_renderers.get(session_key) is renderer:
                del self._running_renderers[session_key]
            # In a ``finally`` so a cancel (the client disconnecting on a stop or a
            # reload), even one landing while the hourglass is still being drawn,
            # cannot leave the hourglass on the message for good. The
            # OUTCOME, not "something reached the chat": a failed turn delivers
            # the apology notice, so ``delivered`` alone would mark it a success.
            succeeded = renderer.delivered and not renderer.failed
            await self._react(
                inbound,
                REACTION_DONE if succeeded else REACTION_FAILED,
                session_key=session_key,
            )
        if unprompted and renderer.delivered:
            transport.group_gate.record_unprompted_reply(scope)
        # A muted conversation never runs this renderer, so ``succeeded`` is False
        # there and nothing is spoken; an unprompted group turn was not asked.
        if (
            succeeded
            and not unprompted
            and id(inbound) in transport.pending_voice_note
            and self._live_cfg().whatsapp.auto_reply_to_voice
        ):
            await self._speak_reply(transport, scope, renderer.text())

    async def _speak_reply(self, transport: WhatsAppTransport, chat_jid: str, text: str) -> None:
        """Answer a voice note with a voice note too. Never raises.

        Runs AFTER the text answer landed, so a TTS failure costs the audio and
        nothing else. Polly only: a WhatsApp voice note plays Ogg/Opus, and the
        built-in engine writes WAV, which no encoder this repo ships turns into Opus.
        """

        async def _deliver(path: str) -> bool:
            data = await asyncio.to_thread(Path(path).read_bytes)
            return bool(await transport.send_voice(chat_jid, data, "audio/ogg; codecs=opus"))

        try:
            section = await asyncio.to_thread(
                lambda: read_merged_config_files(config_path(), config_local_path()).get(
                    "voice_reply"
                )
            )
            settings = synthesis_settings(section if isinstance(section, dict) else None)
            if settings["provider"] != PROVIDER_POLLY:
                logger.info("whatsapp: voice reply skipped: it needs voice_reply.provider 'polly'")
                return
            # Through the shared display floor, like Telegram's spoken leg: this text
            # bypasses the renderer's, and audio is an egress a reader cannot un-see.
            text = await asyncio.to_thread(display_safe, text)
            spoken = await synthesize_and_deliver(_deliver, text, ogg_opus=True, **settings)
        except Exception:
            logger.warning("whatsapp: voice reply failed", exc_info=True)
            return
        if not spoken:
            logger.info("whatsapp: voice reply produced no audio")

    async def _react(self, inbound: InboundMessage, emoji: str, *, session_key: str = "") -> None:
        """Draw a phase reaction on the operator's inbound message.

        The one chokepoint for every reaction, so the two cases that must stay
        unmarked are guarded here rather than at each call site:

        * an unprompted group turn -- the silence contract exists so the agent
          can stay out of a conversation it was not addressed in, and a reaction
          is still a visible mark in that group;
        * a muted conversation -- ``drive_turn`` swaps in ``SilentRenderer``, so
          this renderer's flags describe nothing that was sent, and a mute the
          operator asked for must not answer back with a warning sign.
        """
        transport = self.transport
        if self.client is None or transport is None:
            return
        message_id = transport.pending_message_id.get(id(inbound), "")
        if not message_id:
            return
        if is_group_jid(inbound.conversation_id) and not inbound.is_mention:
            return
        if session_key and delivery_is_muted(self.sessions, session_key, "whatsapp"):
            return
        # Through the TRANSPORT, which owns the echo tracker: a reaction is a
        # message and echoes back with from_me set.
        await transport.react(
            inbound.conversation_id,
            wa_id_to_user_jid(inbound.user_id),
            message_id,
            emoji,
        )

    def _provider_cwd(self, session_key: str) -> str:
        """The acquired provider's working directory, or "" when unknown.

        The one tree an outbound file reference may name. Empty disables uploads
        rather than falling back to anything wider.
        """
        try:
            provider = self.sessions.get_provider(session_key)
        except Exception:  # noqa: BLE001
            return ""
        return str(getattr(provider, "cwd", "") or "")

    def _provider_scratch_dir(self, session_key: str) -> str:
        """The acquired provider's runtime ``$KIROCREW_SCRATCH``, or "" when unknown.

        Where the agent is told to stage screenshots; admitted only beside the
        cwd root, so empty just leaves the cwd as the one tree.
        """
        try:
            provider = self.sessions.get_provider(session_key)
        except Exception:  # noqa: BLE001
            return ""
        return str(getattr(provider, "work_scratch_dir", None) or "")

    async def _handle_busy(self, inbound: InboundMessage, session_key: str) -> None:
        if not self.sessions.is_busy(session_key):
            await self.handle_message(inbound)
            return
        # Steering injects this text into a turn that is ALREADY RUNNING. With
        # messaging.dm_scope="unified" every direct DM shares one session, so an
        # admitted non-operator could otherwise redirect the turn the operator is
        # waiting on. They still get the busy receipt below; they just cannot
        # change what is running.
        may_steer_session = self.transport is not None and self.transport.is_operator(inbound)
        # A steer returns before the turn reads it, and the transport deletes this
        # message's media as soon as this call returns: text naming one of those
        # files gets the resend receipt instead. A voice transcript names none.
        names_media = any(path in inbound.text for path in inbound.attachments)
        provider = self.sessions.get_provider(session_key)
        steer = getattr(provider, "steer", None)
        has_active = getattr(provider, "has_active_turn", None)
        live = has_active is None or bool(has_active())
        # A compaction (this dispatcher's or Crew's automatic one) runs a prompt
        # that answers nothing, so a message steered into it is never answered.
        ok = bool(
            may_steer_session
            and not names_media
            and live
            and session_key not in self._compacting
            and not compaction_in_flight(self.sessions, session_key)
            and getattr(provider, "supports_steer", False)
            and steer is not None
            and await steer(inbound.text)
        )
        if ok and (running := self._running_renderers.get(session_key)) is not None:
            running.note_message_below()  # before the receipt, so no edit lands above it
        await self._say(inbound.conversation_id, FOLD_NOTE if ok else BUSY_NOTE)

    async def _maybe_notice(
        self, scope: str, session_key: str, provider: Any, *, unprompted: bool, gen: int
    ) -> None:
        """Context accounting for the turn that just ended.

        Three separate things happen here, and only the last is a message:

        * ``check_context_usage`` records the reading and is what arms the
          backend autocompactor -- it is the sole caller of the session
          manager's compaction trigger, and this callback is the only way a
          shared-pipeline channel reaches it;
        * past ``whatsapp.hard_threshold_pct`` the context is compacted in place
          now, rather than waiting for the backend threshold, which sits higher;
        * past ``whatsapp.soft_threshold_pct`` the operator is nudged once.

        The reading and the compaction always run, because an overflowing window
        costs the conversation. Only the TEXT follows ``_react``'s two rules: no
        message on an unprompted group turn or a muted conversation.

        *gen* is the chat's generation when the turn began. Once ``/new`` has moved
        the chat on, the notices and the chat's once-per-conversation flag belong
        to the fresh conversation, so the old turn neither speaks nor touches it.
        """
        current = self._conv.current_gen(scope) == gen
        pct = self.sessions.check_context_usage(session_key, provider)
        may_speak = (
            current
            and not unprompted
            and not delivery_is_muted(self.sessions, session_key, "whatsapp")
        )
        soft, hard = self._thresholds()
        if recycle_backend(provider):
            # Crew restarts this backend's session at the threshold; warn once
            # before it, offering a fresh start instead of a compaction.
            if current and recycle_warning_should_send(
                self.sessions, self._conv, scope, session_key, pct, may_speak=may_speak
            ):
                await self._say(scope, context_recycle_warning())
            return
        if pct >= soft:
            # Capability gate: no forced compaction to run and the
            # soft nudge's /compact advice cannot work — the backend compacts
            # on its own as context fills.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                logger.debug(
                    "whatsapp: context notice skipped — %s compacts itself",
                    unsupported,
                )
                return
        if pct >= hard:
            if current:
                self._conv.clear_awaiting(scope)
            try:
                self._compacting.add(session_key)
                await start_compaction(provider)
                result = await provider.wait_for_compaction(
                    timeout=self.sessions.compact_wait_budget_secs()
                )
                kind = result["type"]
            except Exception:  # noqa: BLE001: the reply already landed
                logger.debug("whatsapp: hard-threshold compaction failed", exc_info=True)
                return
            finally:
                self._compacting.discard(session_key)
            # A failed or timed-out compaction is a RETURNED result, not an
            # exception, so the notice is posted only for a completed one.
            if kind != "completed":
                logger.warning("whatsapp: hard-threshold compaction reported %s", kind)
                return
            # ``/new`` may have moved the chat on while the compaction ran.
            if may_speak and self._conv.current_gen(scope) == gen:
                await self._say(scope, COMPACT_AUTO_TEXT)
        elif pct >= soft and not self._conv.is_awaiting(scope):
            # The flag records that the nudge WAS SENT, so it is set only when
            # one goes out: setting it while suppressed would spend the single
            # nudge this conversation gets on a message nobody read.
            if may_speak:
                self._conv.set_awaiting(scope)
                await self._say(scope, CONTEXT_LONG_TEXT)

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

        *images* are the pictures the transport downloaded for the message: the log
        keeps a copy with the session, because ``receive`` deletes their temp files
        once the turn ends.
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
            title = title or "WhatsApp"
            self.conv_log.set_title(session_key, title)

    async def _say(self, chat_jid: str, text: str) -> bool:
        """Send one out-of-band message; did it land?

        The compaction decline reads the answer: it arms an escalation that
        resets the session on the next press, only once this warning arrived. A
        missing transport and a swallowed send error both return ``False``.
        """
        if self.transport is None:
            return False
        try:
            await self.transport.send_message(chat_jid, text)
        except Exception:
            logger.warning("whatsapp: out-of-band send failed", exc_info=True)
            return False
        return True

    def _session_key(self, scope: str, *, is_operator: bool = True) -> str:
        """The session address for *scope*.

        ``messaging.dm_scope="unified"`` collapses every direct DM into one
        ``unified:{agent}`` bucket for cross-surface continuity, which is the
        right behaviour for the OPERATOR: their WhatsApp and dashboard
        conversations are the same conversation. It is the wrong behaviour for
        anyone else, because the bucket carries the operator's history: an
        admitted peer could ask what was discussed earlier and be told. A
        non-operator therefore always gets their own per-peer bucket, whatever
        the global setting says.

        A non-operator's bucket is also built under the tool-less agent every
        ``deny_all_tools`` turn runs on (``dispatch.TOOLLESS_TURN_AGENT``), and in
        a GROUP it is a per-group bucket that is not the operator's: the shared
        pipeline drives such a turn on that agent, and ``get_or_create`` keeps an
        existing session's agent, so a key shared with the operator's tooled
        session would either hand the member the operator's tools or refuse the
        turn. The group's shared session belongs to the operator; admitted members
        get one of their own for the group, minimal-context like every group turn.
        """
        from kiro_crew.messaging.link import (
            CHAT_TYPE_DIRECT,
            CHAT_TYPE_FORUM,
            DM_SCOPE_PER_CHANNEL_PEER,
        )

        chat_type = CHAT_TYPE_FORUM if is_group_jid(scope) else CHAT_TYPE_DIRECT
        gen = self._conv.current_gen(scope)
        dm_scope = str(self.cfg.messaging.dm_scope) if is_operator else DM_SCOPE_PER_CHANNEL_PEER
        if is_operator:
            agent = self._resolve_agent(scope)
            user = scope
        else:
            agent = TOOLLESS_TURN_AGENT
            user = f"{scope}:{GUEST_SCOPE_SEGMENT}" if chat_type == CHAT_TYPE_FORUM else scope
        return build_dm_session_key(
            "whatsapp",
            agent,
            user,
            gen=gen,
            dm_scope=dm_scope,
            chat_type=chat_type,
        )

    def _resolve_agent(self, scope: str | None = None) -> str:
        """The agent every session key for this channel is built under."""
        return self.agent or self._default_agent.for_route(
            self._conv, scope, self.cfg, self._live_cfg
        )

    def _seed_gen(self, scope: str) -> int:
        """The highest generation already persisted for *scope*'s durable bucket.

        Must address the SAME bucket ``_session_key`` builds, so the chat type is
        re-derived from the JID here: a group scope always keeps its full forum
        bucket, and reading a direct-chat bucket for it would answer 0 for a
        conversation that has generations on disk.

        The operator's ``dm_scope`` is the one used, because ``seed_fn`` is handed
        a scope with no sender attached and the two possible readings fail in
        opposite directions. Reading the operator's bucket for what turns out to
        be a peer's scope over-seeds, which only skips generations and still
        yields a fresh session; reading a peer bucket for the OPERATOR under
        ``dm_scope="unified"`` would look at a bucket their conversation does not
        live in, answer 0, and reintroduce exactly the resurrection this seeding
        exists to prevent.
        """
        from kiro_crew.messaging.link import (
            CHAT_TYPE_DIRECT,
            CHAT_TYPE_FORUM,
            DM_SCOPE_PER_CHANNEL_PEER,
        )

        chat_type = CHAT_TYPE_FORUM if is_group_jid(scope) else CHAT_TYPE_DIRECT
        operator_gen = seed_generation(
            self.sessions,
            channel="whatsapp",
            agent=self._resolve_agent(scope),
            user_id=scope,
            dm_scope=str(self.cfg.messaging.dm_scope),
            chat_type=chat_type,
        )
        # The non-operator bucket for the same scope lives under the tool-less
        # agent (and a ``guest`` segment in a group) and shares this scope's
        # generation counter. Seeding from the operator's bucket alone under-seeds
        # when only members have talked since the last restart, handing a member
        # back a generation whose session is still on disk. One counter per
        # scope, so the seed is the max over both buckets.
        guest_gen = seed_generation(
            self.sessions,
            channel="whatsapp",
            agent=TOOLLESS_TURN_AGENT,
            user_id=f"{scope}:{GUEST_SCOPE_SEGMENT}" if chat_type == CHAT_TYPE_FORUM else scope,
            dm_scope=DM_SCOPE_PER_CHANNEL_PEER,
            chat_type=chat_type,
        )
        return max(operator_gen, guest_gen)
