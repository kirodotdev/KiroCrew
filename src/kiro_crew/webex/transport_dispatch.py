"""Full new-path dispatch: WebexTransport -> TurnDriver -> WebexRenderer.

``WebexTransport.receive()`` authorizes + normalizes an inbound message and
hands the ``WebexInbound`` (carrying ``room_id``) to
:meth:`WebexDispatcher.handle_message`, which mirrors the Telegram/WeCom
transport dispatch:

    card-press intercept (an Adaptive Card submit carries no text)
    -> @mention strip (a space delivers the bot's own name in the text)
    -> approval-reply intercept (while a turn holds the session)
    -> command intercept (/new, /compact, /help, /stop, /link, …)
    -> mid-turn queue or steer
    -> construct WebexRenderer + on_turn_start (immediate placeholder)
    -> drive_turn: session acquire -> origin/mirror bind -> context build
                   -> TurnDriver.run   # shared redaction + approval ladder
                   -> guarded post-turn -> renderer.close() + release
    -> drain whatever queued during the turn

Webex stays ON the shared ``drive_turn`` rather than forking the pipeline the
way Telegram and Discord did. ``drive_turn`` is awaited and releases the session
semaphore in its ``finally``, so by the time the call returns the session is
free and the drain can simply re-enter ``handle_message``. Leaving the shared
pipeline would mean re-deriving mute substitution, identity publication, the
PreToolUse gate, the auto-approve hook and four independently guarded post-turn
steps — five chances to get a security-relevant step subtly wrong, for one
feature.

An approval's PRIMARY affordance is a typed ``1``/``2`` reply, with an Adaptive
Card riding alongside it. That order is deliberate and it is not a shortfall:
Webex refuses to edit a message once it carries an attachment, so a resolved
card's buttons stay clickable forever, and the inbound half of a press travels
over the undocumented device websocket. A typed reply is an ordinary inbound
message, needs nothing from the platform, and arrives on the path this dispatcher
already owns — so it is what the prompt asks for and what always works. The card
is guarded by a nonce minted against the pending decision, which is why a press
on a retired card is inert instead of answering whatever prompt is open now.
Either affordance answers only under INTERACTIVE: ``ChannelTurn.auto_approve_session``
still carries the process-global safety-override grant, so an operator's YOLO — and
``auto``/``trust`` — approves without ever posting a prompt.

The security ``tool_gate`` and the ``spawn_run`` auto-approve are wired
by the shared pipeline off ``ctx_builder.hooks`` (channel-neutral) so this
module never imports ``kiro_crew.slack``.

Dependency direction is ``webex -> messaging`` (allowed).

``WebexDispatcher`` is composed from the owners beside this module: where a message
belongs and where its reply goes (``transport_dispatch_origin``), the answers to what a
turn posted -- a typed approval reply and an Adaptive Card press
(``transport_dispatch_interactions``) -- and the ``/model``, ``/sessions``, ``/yolo``
and ``/kirocrew dashboard`` handlers (``transport_dispatch_commands``). Each owner's
methods are bound below as class attributes of the same name. This module keeps the
dispatcher's state and its own send path (``_reply``), the inbound front door
(``handle_message``), the mid-turn steer-or-queue arm, the queue receipt and drain,
``/stop``, ``/link``, ``/unlink``, ``/compact``, the context-length notice and the
conversation-identity helpers; repository guards read the front door, the drain, the
receipt, ``/stop``, ``/link``'s mirror admission and the notice's context-usage read in
this file. It stays the only import path and patch surface, and
:mod:`kiro_crew._facade_mirror` sends a patch of any name it binds to every owner
holding the same object. Which owner takes new work is recorded in
``docs/system-specs/modules/messaging.md`` (Webex's dispatcher composition).
"""

from __future__ import annotations

import asyncio
import importlib as _importlib
import logging
import sys as _sys
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from kiro_crew import _facade_mirror
from kiro_crew.agent_switch_command import (
    ChannelAgentPicks,
    LiveDefaultAgent,
    handle_channel_agent_command,
)
from kiro_crew.approval_mode_live import ApprovalModeSource, LiveApprovalMode
from kiro_crew.config import live
from kiro_crew.config.sections import _normalize_threshold_pair
from kiro_crew.history import _redact_at_write_boundary, mint_row_mid, transcript_stem
from kiro_crew.messaging.approval import PendingApprovals, SessionApprovalDecider
from kiro_crew.messaging.attachments import append_attachment_context
from kiro_crew.messaging.attachments import cleanup as cleanup_attachments
from kiro_crew.messaging.commands import (
    COMPACT_ACCOUNT_CHANGED_TEXT,
    arm_cancelled_turn,
    clean_compact_focus,
    compact_unsupported_backend,
    compact_unsupported_reply,
    context_recycle_warning,
    note_user_stop,
    recycle_backend,
    recycle_warning_should_send,
    start_compaction,
)
from kiro_crew.messaging.conversation import reserve_new_generation
from kiro_crew.messaging.dispatch import (
    ChannelTurn,
    admit_inbound_callback,
    build_directive_consumer,
    drive_turn,
    inbound_permitted,
)
from kiro_crew.messaging.driver import APPROVAL_INTERACTIVE
from kiro_crew.messaging.inbound_spool import InboundRoute
from kiro_crew.messaging.link import (
    CHAT_TYPE_DIRECT,
    CHAT_TYPE_FORUM,
    DM_SCOPE_PER_CHANNEL_PEER,
    UNBIND_REASON_ORIGIN_REBIND,
    ChannelLink,
    build_dm_session_key,
    legacy_dashboard_mirror_key,
    release_conversation_location,
    seed_generation,
)
from kiro_crew.messaging.pre_turn import resolve_pre_turn
from kiro_crew.messaging.queue_drain import (
    drain_until_quiet,
    drain_when_free,
    entries_queued_by,
    entry_channel,
    entry_person_origin,
    owner_token,
    person_tag,
    register_drain,
    tag_entry,
)
from kiro_crew.messaging.queue_receipt import MAX_COLLAPSE as _MAX_COLLAPSE
from kiro_crew.messaging.queue_receipt import ReceiptQueue, ReceiptSurface, receipt_address_key
from kiro_crew.messaging.turn_places import TurnPlaces
from kiro_crew.mirror_admission import sign_mirror_admission
from kiro_crew.safety_override import describe_grant_lifetime, safety_override
from kiro_crew.sel import sel
from kiro_crew.session_lifecycle import (
    STOP_DECLINED_COMPACTING_TEXT,
    compaction_in_flight,
    consume_stop_declined,
    decline_stop,
    force_stop_keeping_others,
)
from kiro_crew.start_priority import person_priority
from kiro_crew.webex import cards
from kiro_crew.webex import transport_dispatch_commands as _commands
from kiro_crew.webex import transport_dispatch_interactions as _interactions
from kiro_crew.webex.attachments import process_webex_attachments
from kiro_crew.webex.cards import LiveChoices, read_press
from kiro_crew.webex.client import WebexInbound
from kiro_crew.webex.commands import (
    ConversationState,
    build_help_text,
    is_bare_mid_turn_override,
    is_unknown_command,
    parse_command,
    parse_command_argument,
    parse_mid_turn_override,
    strip_bot_mention,
)
from kiro_crew.webex.renderer import WebexRenderer, webex_display_safe
from kiro_crew.webex.transport import ROOM_DIRECT, WEBEX_CAPABILITIES
from kiro_crew.webex.transport_dispatch_interactions import _APPROVALS
from kiro_crew.webex.transport_dispatch_origin import (
    _CHANNEL,
    _ROOT_THREAD,
    _chat_type_of,
    _entry_owner,
    _queued_place,
    _QueuedPlace,
    _reply_envelope,
    _route_of,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.context import ContextBuilder
    from kiro_crew.history import ConversationLog
    from kiro_crew.session import SessionManager
    from kiro_crew.webex.client import WebexClient
    from kiro_crew.webex.transport import WebexTransport

logger = logging.getLogger(__name__)

# Bound on an in-place compaction so a backend that streams text without ever
# reporting a compaction result cannot hold the session semaphore for the
# provider's own multi-hour prompt deadline.
_COMPACT_TIMEOUT_S = 120.0

# Compaction result types that mean nothing was compacted. Enumerated as
# FAILURES rather than allow-listing success: an unrecognised type is far more
# likely a renamed or added success spelling than a new failure, and reporting
# failure there would tell a user whose context did shrink to start over.
_COMPACT_FAILURE_TYPES = frozenset(("failed", "timeout"))

# What a queue receipt shows for a message whose only content is an attachment.
# An uncaptioned screenshot has no text, and a blank receipt line would read as a
# bug rather than as "your file is waiting".
_QUEUED_ATTACHMENT_LABEL = "(attachment)"


class WebexDispatcher:
    """Coordinates Webex turns onto the shared ``TurnDriver``.

    One instance per gateway lifetime. Holds the per-route conversation state
    (generation counter + soft-threshold flag) and the mid-turn queue receipts.
    ``handle_message`` is wired as the transport's dispatch callback. ``client``
    is set by the gateway after construction.
    """

    # ── Owner bindings ─────────────────────────────────────────────────────
    # Each name below is the owner module's own function, bound as the member it
    # is: the state stays on the instance, and a class or instance patch of a
    # member reaches every caller.
    # transport_dispatch_interactions.py
    _maybe_answer_approval = _interactions._maybe_answer_approval
    _handle_card_press = _interactions._handle_card_press
    _resolve_card_approval = _interactions._resolve_card_approval
    # transport_dispatch_commands.py
    _model_choices = _commands._model_choices
    _handle_model = _commands._handle_model
    _apply_model = _commands._apply_model
    _model_label = staticmethod(_commands._model_label)
    _bucket_stem = _commands._bucket_stem
    _handle_sessions = _commands._handle_sessions
    _handle_yolo = _commands._handle_yolo
    _handle_dashboard = _commands._handle_dashboard

    approval_mode = LiveApprovalMode()

    def __init__(
        self,
        *,
        sessions: "SessionManager",
        ctx_builder: "ContextBuilder",
        cfg: "KiroCrewConfig",
        agent: str | None = None,
        conv_log: "ConversationLog | None" = None,
        approval_mode: ApprovalModeSource = APPROVAL_INTERACTIVE,
    ) -> None:
        self.sessions = sessions
        self.ctx_builder = ctx_builder
        self.cfg = cfg
        self.agent = agent
        self.conv_log = conv_log
        self.approval_mode = approval_mode
        self.client: "WebexClient | None" = None
        # Set by maybe_start_webex after construction (same construction-cycle
        # reason as ``client``); the config applier pushes reloaded authorization
        # fields at it.
        self.transport: "WebexTransport | None" = None
        self._default_agent = LiveDefaultAgent()
        self._conv = ConversationState(seed_fn=self._seed_gen, bucket_fn=self._resolve_agent)
        # Held on self: the watcher holds the owner WEAKLY, so a subscription
        # dropped here would be collected and the applier would silently stop
        # firing.
        self._config_sub = live.watch_section(
            self, "webex", "messaging", target="transport", name="WebexDispatcher"
        )
        self._queue = ReceiptQueue()
        # Publish this drain so a peer transport that set aside one of THIS channel's
        # entries can wake it. Required for the set-aside to be a deferral rather than an
        # indefinite wait: a drain otherwise runs only from the tail of its own channel's
        # turn, so an entry another channel put back waited for this one to finish some
        # unrelated turn, and waited forever if the user went quiet here.
        register_drain(_CHANNEL, self._drain_queue)
        # What the newest options card offered, per conversation. Owned HERE and
        # not by the renderer: that card is the last thing a turn sends, so every
        # press arrives after the turn — and the renderer — is gone.
        self._choices = LiveChoices()
        # Per-user model preference, applied when the NEXT session is created.
        self._model_pref: dict[str, str] = {}
        # Per-conversation agent picked with /agent. Keyed by ROUTE (a DM or a
        # space), because the agent is part of the session key.
        self._agent_picks: ChannelAgentPicks[str] = ChannelAgentPicks()
        self._turn_rooms = TurnPlaces()  # the room a held turn answers in
        # Session keys whose compaction prompt `_compact_provider` is running.
        self._compacting: set[str] = set()

    # ── Turn dispatch (transport's dispatch callback) ──────────────────────

    def _reply_parent(self, inbound: "WebexInbound") -> str:
        """The thread root a reply to *inbound* belongs under, or ``""``.

        ONE derivation, shared by the dispatcher's own sends and by the renderer's
        answer, because they land in the same conversation: if they disagree, the
        answer sits in a thread while every ack, receipt and notice about it lands
        in the room root. Webex threads are FLAT, so the inbound's ``parentId`` is
        already the root and there is no nesting to resolve.
        """
        return inbound.parent_id if self._live_cfg().webex.reply_in_thread else ""

    async def _reply(
        self, inbound: "WebexInbound", text: str, *, self_minted: bool = False
    ) -> str | None:
        """Post a dispatcher-originated message; return its id.

        The single choke point for every send this dispatcher makes on its own
        behalf (acks, notices, prompts, command output) — as opposed to the
        renderer's, which owns the answer. Holding the client-liveness assert
        here is why the handlers below do not each repeat it.

        Takes the ENVELOPE rather than a room id: the room and the thread are both
        properties of the message being answered, and a signature that asks only
        for the room makes losing the thread the default at 30-odd call sites.

        Redacted HERE, at the choke point, for the same reason. Most of what this
        sends is our own copy, but not all of it: an options-card press echoes a
        MODEL-authored label, ``/sessions`` prints conversation titles that are the
        opening words of user messages, and a queue receipt quotes the message it
        queued. The display scan is a no-op on text with nothing to find — it only
        downgrades markup when the canonical form actually reveals a credential —
        so applying it to everything costs the intended formatting nothing and
        removes the question of which call site remembered.

        ``self_minted`` is the one exemption, and it exists because the scan is
        right about the text: a presigned dashboard URL looks exactly like the
        credential-bearing link the exfiltration redactor is built to catch, so
        redacting it delivers a login link that cannot log in. The exemption is
        legitimate only for a value THIS PROCESS minted — never for anything that
        passed through the model — and there is exactly one such caller. Named on
        the call rather than inferred, so an exempt send is visible in review.
        """
        assert self.client is not None, "WebexDispatcher.client must be set"
        return await self.client.send_message(
            inbound.room_id,
            text if self_minted else webex_display_safe(text),
            parent_id=self._reply_parent(inbound) or None,
        )

    async def handle_message(
        self,
        inbound: "WebexInbound",
        *,
        interpret_commands: bool = True,
        drain: bool = True,
        skill_trigger_text: str | None = None,
        option_press: bool = False,
    ) -> None:
        """Drive one authorized inbound Webex message through TurnDriver.

        ``skill_trigger_text`` is what skill triggers match when the text was
        generated rather than typed (an AutoNudge cycle); ``None`` matches the text.

        ``interpret_commands=False`` is used by the drain: a queued ``/new`` is
        turn content the user typed mid-turn, so it must reach the model as
        literal text rather than executing a command on replay.

        ``drain=False`` is also the drain's, and it is what keeps the pump FLAT.
        The drain already loops, so letting the replayed turn start a drain of its
        own would nest one Python frame per burst — a sustained burst would grow
        the stack without bound. The outer loop owns the pumping.

        ``option_press=True`` marks a card choice a person tapped, or a drained
        turn whose first text is one: the label was model-authored, so a leading
        quick-prompt token reaches the agent as written.
        """
        assert self.client is not None, "WebexDispatcher.client must be set"
        email = inbound.person_email
        room_id = inbound.room_id
        text = inbound.text
        reply_parent = self._reply_parent(inbound)
        inbound_route = InboundRoute(
            conversation_id=room_id,
            text=inbound.text,
            user_id=email,
            thread_id=(reply_parent if inbound.room_type != ROOM_DIRECT else ""),
            message_id=inbound.message_id,
            attachments_dropped=len(inbound.file_urls),
        )
        if not await admit_inbound_callback(
            self.sessions,
            channel_type="webex",
            route=inbound_route,
        ):
            return

        # ── @mention strip ──
        # In a group space Webex delivers only messages that @mention the bot and
        # leaves the mention in the text. Stripped ahead of the governance gate,
        # the approval intercept and the command parse, so "@Kiro /stop",
        # "@Kiro 1" and "@Kiro /new" still match.
        if inbound.room_type != ROOM_DIRECT:
            text = strip_bot_mention(text, self._bot_name())
            inbound = replace(inbound, text=text)

        # Inbound channels-governance gate (off-loop) — recheck per message so a
        # host-profile deny added after connect stops dispatch without a restart
        # (the startup gate only blocks CONNECTING). Silently drop on deny. Only a
        # typed message this dispatcher acts on as /stop claims the pure-cancel
        # exemption; a card press is never one.
        cmd = parse_command(text) if interpret_commands and inbound.card_inputs is None else None
        permitted = await inbound_permitted(
            "webex",
            text=text if cmd == "stop" else "",
            has_attachments=bool(inbound.file_urls),
        )

        # ── Card press intercept ──
        # A press is not a message: it carries no text, so every path below would
        # read it as empty. Routed first, and by INDEX/nonce rather than by any
        # text it carries, so a crafted press cannot become an instruction.
        if inbound.card_inputs is not None:
            await self._handle_card_press(inbound, permitted=permitted)
            return

        # ── Approval reply intercept ──
        # Ahead of everything else, because the session semaphore is held for the
        # whole turn: an approval answer necessarily arrives while the session is
        # busy, and the steer path below would otherwise fold "1" into the prompt
        # as if it were a mid-turn instruction.
        route = _route_of(inbound)
        session_key = self._session_key(route)
        # A reply answering a bridged approval note is decided here and starts no
        # turn; a re-entered drain was checked already, a stop is never an answer,
        # and a message carrying a file is content for a turn, not an answer. It
        # runs before the native intercept, which matches by sender and text
        # alone: an "approve" in the bridged note's thread answers that note, never
        # a native prompt open in the same DM.
        from kiro_crew.webex.bridge_reply import consume_bridged_reply

        if (
            permitted
            and interpret_commands
            and cmd != "stop"
            and not inbound.file_urls
            and await consume_bridged_reply(
                getattr(self, "dashboard_state", None),
                inbound,
                lambda note: self._reply(inbound, note),
            )
        ):
            return
        if _APPROVALS.has_pending(self._approval_key(route)):
            answered = await self._maybe_answer_approval(inbound, session_key, permitted=permitted)
            if answered:
                return
        if not permitted:
            return
        logger.info(
            "Webex inbound from %s: %d chars",
            email[:3] + "***" if email else "?",
            len(text or ""),
        )

        # ── Command intercept (no LLM session needed) ──
        if interpret_commands:
            if is_bare_mid_turn_override(text):
                await self._reply(
                    inbound,
                    "ℹ️ `/queue` and `/steer` need a message after them — "
                    "e.g. `/queue also check the logs`.",
                )
                return
            if cmd == "new":
                # Clearing the queue is part of "fresh", as on Teams: otherwise the
                # old turn's drain replays it into the new generation. Only the
                # sender's own entries on this route go, from any thread: a unified
                # DM key also holds other people's DMs and other channels' entries,
                # and in a space the other members' lines stay, as on main.
                cleared_owners: dict[str, _QueuedPlace] = {}

                def _on_this_route(kwargs: dict) -> bool:
                    place = _queued_place(kwargs)
                    # _route_of reads only room_type, person_email and room_id,
                    # which a queued place carries under the same names.
                    if (
                        place is None
                        or _route_of(cast("WebexInbound", place)) != route
                        or place.person_email != inbound.person_email
                    ):
                        return False
                    owner = owner_token(
                        _CHANNEL, (place.person_email, place.room_id, place.parent_id)
                    )
                    cleared_owners.setdefault(owner, place)
                    return True

                async with self._queue.lock:
                    self.sessions.clear_queue(session_key, _on_this_route)
                    for owner, place in cleared_owners.items():
                        # Each owner's lines arrived at its own place, so its finish
                        # writes through that place: a bubble opened in another
                        # thread than /new's is still finished, not left "Queued".
                        envelope = _reply_envelope(inbound, place, person_origin=False)
                        await self._queue.finish_cancelled_locked(
                            session_key, self._receipt_surface(envelope), owner
                        )
                self._conv.bump_gen(route)
                saved = await reserve_new_generation(
                    self.sessions,
                    self._session_key(route),
                    channel_type="Webex",
                )
                message = "✅ Started a fresh conversation."
                if not saved:
                    message += "\n⚠️ The new conversation could not be saved for restart."
                await self._reply(inbound, message)
                return
            if cmd == "compact":
                self._conv.clear_awaiting(route)
                await self._handle_compact(
                    inbound, clean_compact_focus(parse_command_argument(text))
                )
                return
            if cmd == "help":
                await self._reply(inbound, build_help_text())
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
            if cmd == "yolo":
                await self._handle_yolo(inbound)
                return
            if cmd == "dashboard":
                await self._handle_dashboard(inbound)
                return
            if cmd == "model":
                await self._handle_model(inbound)
                return
            if cmd == "agent":
                await self._reply(
                    inbound,
                    await handle_channel_agent_command(
                        self._agent_picks,
                        route,
                        parse_command_argument(text),
                        conv=self._conv,
                        configured=self._configured_agent(),
                        running_default=self._configured_agent(route),
                        sessions=self.sessions,
                        session_key=lambda: self._session_key(route),
                    ),
                )
                return
            if cmd == "sessions":
                await self._handle_sessions(inbound)
                return
            if is_unknown_command(text):
                # Answer with the card rather than spending a whole turn having
                # the model explain that it does not know what "/nwe" means.
                await self._reply(inbound, f"❓ Unknown command.\n\n{build_help_text()}")
                return

        # ``resolve_pre_turn`` owns busy check, rotation and key re-derivation. The
        # override is parsed first so a ``/queue``/``/steer`` prefix forces the busy
        # path; ``on_busy`` captures what the shared owner cannot see. Keyed on the
        # ROUTE (``_route_of``), so a group space never lands in a private session.
        override_mode, body = parse_mid_turn_override(text) if interpret_commands else (None, text)
        from kiro_crew.messaging.turn_ceiling import refuse_generated_turn

        async def _on_busy(sk: str) -> None:
            if refuse_generated_turn():
                # A plain nudge that finds the session held skips its cycle, as on
                # Discord: it never steers or queues itself into that turn.
                return
            await self._handle_busy(
                inbound,
                sk,
                body,
                override_mode,
                option_press=option_press,
                # A fallback re-entry keeps this call's flags, so a press or a
                # drained "/new" that finds the lease free again stays turn content.
                rerun=lambda: self.handle_message(
                    inbound,
                    interpret_commands=interpret_commands,
                    drain=drain,
                    skill_trigger_text=skill_trigger_text,
                    option_press=option_press,
                ),
            )

        # ``resolve_pre_turn`` returns ``str | None`` (None = folded into a running
        # turn), so narrow before reusing ``session_key``.
        resolved_key = await resolve_pre_turn(
            conv=self._conv,
            sessions=self.sessions,
            key=route,
            session_key_for=self._session_key,
            idle_minutes=int(self._live_cfg().messaging.idle_reset_minutes),
            daily_reset_hour=int(self._live_cfg().messaging.daily_reset_hour),
            on_busy=_on_busy,
        )
        if resolved_key is None:
            return  # folded into the running turn
        session_key = resolved_key
        gen = self._conv.current_gen(route)
        conversation_id = f"webex:{route}"
        # Per-conversation key for the approval + choice registries, so a
        # collapsed unified session key cannot let one user answer another's
        # prompt. Room id is stable across rotation, and the session key is this
        # turn's, so reserve here and resolve (decider or busy-path intercept)
        # address the same entry within the turn.
        approval_scope = self._approval_key(route)
        agent = self._resolve_agent(route)
        # The SAME derivation the dispatcher's own sends use, so the answer and
        # every ack about it cannot end up in different places.

        # A decider only exists under INTERACTIVE: in auto/trust the driver's own
        # ladder approves without ever asking, and posting a prompt nobody needs
        # to answer would be noise. Without one the driver denies by default,
        # which is what made this channel effectively read-only.
        decider = (
            SessionApprovalDecider(_APPROVALS, session_key=approval_scope)
            if self.approval_mode == APPROVAL_INTERACTIVE
            else None
        )
        # Files become prompt material before the turn is sent, so the agent sees
        # them as context rather than as a separate event. A message carrying
        # files is never steered (steer forwards TEXT ONLY and would drop every
        # file), which the busy path above already guarantees by queueing it.
        # The fetch runs once the turn holds the session (``prepare``): Webex
        # scans a file before serving it, and a message sent while it downloads
        # must find the session busy and queue behind it, not run ahead of it.
        temp_paths: list[str] = []
        images: list[str] = []
        fetched: list[Any] = []
        client = self.client

        async def _prepare(_provider: Any, prompt: str) -> str:
            # Fetched once per message, so a second attempt reuses the files.
            if not fetched:
                ingested = await process_webex_attachments(client, inbound)
                temp_paths.extend(ingested.temp_paths)
                images.extend(ingested.image_paths)
                fetched.append(ingested)
            return append_attachment_context(prompt, fetched[0])

        renderer = WebexRenderer(
            self.client,
            room_id,
            WEBEX_CAPABILITIES,
            thread_id=reply_parent,
            # A file posted into a space is readable by every member of it,
            # including people the email allow-list excludes, so a group turn keeps
            # printing the markdown path (the honest degradation) instead of
            # shipping bytes. Positive membership: a room type this code does not
            # know about does not inherit what a direct room gets.
            uploads_allowed=inbound.room_type == ROOM_DIRECT,
            # The registry both OPENS the decision window and mints its nonce, at
            # prompt-render time. Opening it here rather than in ``decide`` is what
            # makes an answer that arrives while the prompt is still being sent
            # resolvable — the driver dispatches the prompt and only then awaits
            # the decider. The nonce lives and dies with that window, so the guard
            # runs as a precondition of resolving rather than a check afterwards.
            mint_approval_nonce=lambda rid: _APPROVALS.reserve(approval_scope, rid),
            publish_choices=lambda nonce, choices: self._choices.publish(
                approval_scope, nonce, choices
            ),
        )

        # The turn skeleton lives in messaging.dispatch; only webex pieces are
        # injected. A new session is surfaced in the dashboard at once rather than
        # by the ~30s reconciler; imported lazily because dashboard boot imports
        # channel packages.
        async def _surface_new_session() -> None:
            from kiro_crew.dashboard.channel_slots import surface_dispatcher_session

            await surface_dispatcher_session(self)

        def _answering() -> bool:  # this turn's token for the room record
            return renderer._started and not renderer._finalized

        def _bind_provider(provider: Any) -> None:
            self._turn_rooms.hold(session_key, _answering, room_id, provider)
            # The upload root has to be the provider's OWN resolved cwd, so extraction is
            # confined to the directory this session actually works in. Read through the
            # pipeline's hook rather than from the session map up here: on the FIRST turn of
            # a generation no session exists yet, so reading it early leaves uploads off for
            # exactly that turn. Without a root they stay off. The runtime's own
            # `$KIROCREW_SCRATCH` goes beside it: that is where the agent is told to stage
            # screenshots.
            renderer.authorize_upload_root(
                getattr(provider, "cwd", "") or "",
                scratch_root=str(getattr(provider, "work_scratch_dir", None) or ""),
            )

        _pick_before = self._model_pref.get(email)
        try:
            await drive_turn(
                ChannelTurn(
                    start_priority=person_priority(inbound.person_origin),
                    channel_type="webex",
                    # The token ``/stop`` and the queue name this sender by.
                    owner=_entry_owner(inbound),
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
                    user_text=body,
                    prepare=_prepare if inbound.file_urls else None,
                    skill_trigger_text=skill_trigger_text,
                    quick_prompts=not option_press,
                    renderer=renderer,
                    # A GROUP space is a shared audience: the sender is allow-listed
                    # but the other members are not, and the operator's memory,
                    # lessons, skills and prior history are injected into the PROMPT
                    # before any tool runs -- so a full-context turn could quote
                    # the operator's private notes into a room they do not control.
                    # Build a space turn WITHOUT that context (parity with the
                    # WhatsApp/Feishu group path); a direct DM keeps it.
                    minimal_context=inbound.room_type != ROOM_DIRECT,
                    approval_mode=self.approval_mode,
                    decider=decider,
                    # Read per request, not captured here, so a grant taken or
                    # revoked mid-turn takes effect on the next tool.
                    auto_approve_session=lambda: safety_override().is_active(),
                    # The grant is the owner's: another allow-listed sender is denied.
                    honor_auto_approve=self._is_owner(inbound.person_email),
                    origin_conversation=self._origin_mirror_link(room_id),
                    bind_provider=_bind_provider,
                    persist=lambda user_text, reply, is_new: self._persist_turn(
                        session_key, user_text, reply, is_new, agent, images
                    ),
                    notice=lambda sk, provider: self._maybe_notice(inbound, sk, provider, gen=gen),
                    model=_pick_before or None,
                    audit_caller=f"webex:{email}",
                    after_persist=_surface_new_session,
                ),
                sessions=self.sessions,
                ctx_builder=self.ctx_builder,
            )
            # The person's pick is what `/model` shows and a cold start re-applies,
            # so it follows a promotion, before any await lets the next prompt
            # reset the walk. Imported here because this facade's bound names are
            # pinned (composition test).
            from kiro_crew.agent_sdk.drivers.acp_vocab import follow_engine_promotion

            follow_engine_promotion(
                self._model_pref,
                email,
                self.sessions.get_provider(session_key),
                before=_pick_before,
            )
        finally:
            self._conv.record_turn_end(route, time.time())
            self._turn_rooms.release(session_key, _answering)
            # A reservation the driver never awaited (the prompt rendered, then the
            # turn failed before the decider) would otherwise outlive this turn and
            # be resolved by a stray answer to a later prompt.
            _APPROVALS.discard_reservations(approval_scope)
            if temp_paths:
                # Off-loop: unlinking a run of files is blocking filesystem work,
                # and this runs on the shared gateway loop.
                await asyncio.to_thread(cleanup_attachments, temp_paths)
        # drive_turn released the semaphore in its finally, so the session is free
        # and anything queued during the turn can run now.
        if drain:
            await self._drain_queue(session_key, inbound)

    async def _handle_busy(
        self,
        inbound: "WebexInbound",
        session_key: str,
        text: str,
        override_mode: str | None = None,
        *,
        option_press: bool = False,
        rerun: "Callable[[], Awaitable[None]] | None" = None,
    ) -> None:
        """A message arrived mid-turn: queue it for after, or steer the turn.

        ``override_mode`` (``"queue"`` / ``"steer"`` / ``None``) forces the path
        for THIS message, overriding ``messaging.queue_mode``.

        ``option_press`` rides a queued entry, so its replay knows the text was
        tapped. *rerun* is how a message that turns out not to be mid-turn after
        all runs as a fresh turn; ``None`` re-enters :meth:`handle_message` with
        its defaults.

        ``is_busy`` stays True through post-turn bookkeeping, so it alone cannot
        tell a live turn from one that just finished. Gate steer on
        ``has_active_turn`` (parity with Telegram/WeCom): steering a prompt that
        already ended would falsely acknowledge a merge.
        """
        if not self.sessions.is_busy(session_key):
            await (rerun() if rerun is not None else self.handle_message(inbound))
            return
        mode = override_mode or str(self._live_cfg().messaging.queue_mode)
        # Steer forwards TEXT ONLY, so steering a message that carries files would
        # acknowledge a fold while silently dropping every attachment. Queue it
        # instead — even under an explicit ``/steer`` — so the files reach the
        # agent one turn later rather than never.
        if inbound.file_urls:
            mode = "queue"
        # Only the owner's message steers: the running turn may hold the owner's
        # auto-approve grants. Anyone else's message queues and runs as its own turn.
        if not self._is_owner(inbound.person_email):
            mode = "queue"
        # A compaction (this dispatcher's or Crew's automatic one) runs a prompt that
        # answers nothing, so a message steered into it is never answered.
        if session_key in self._compacting or compaction_in_flight(self.sessions, session_key):
            mode = "queue"
        if mode != "queue":
            provider = self.sessions.get_provider(session_key)
            steer = getattr(provider, "steer", None)
            has_active = getattr(provider, "has_active_turn", None)
            live = has_active is None or bool(has_active())
            steered = bool(
                (live and self._turn_rooms.steers(session_key, inbound.room_id, provider))
                and getattr(provider, "supports_steer", False)
                and steer is not None
                and await steer(text)
            )
            if steered:
                await self._reply(inbound, "⏳ Folded into the reply in progress.")
                return
        # Queue mode, a /queue override, or steer was unavailable. The enqueue and
        # its receipt happen atomically under the queue lock so the end-of-turn
        # drain — which takes the same lock to dequeue and flip — cannot
        # interleave and orphan a receipt bubble.
        if not await self._enqueue_with_receipt(
            session_key, text, inbound, option_press=option_press
        ):
            # The turn finished inside the window, so ``enqueue`` was a no-op.
            # Running it now is safe: is_busy is False, so there is no re-entry
            # loop, and stranding the message would lose it silently.
            await (rerun() if rerun is not None else self.handle_message(inbound))
        else:
            # A turn Webex did not start ends without draining this queue.
            drain_when_free(
                channel=_CHANNEL, session_key=session_key, is_busy=self.sessions.is_busy
            )

    # ── Live config ────────────────────────────────────────────────────────

    def _live_cfg(self) -> "KiroCrewConfig":
        """The config in force NOW, for a per-turn read.

        The watcher's snapshot when it is armed, else a fingerprint-cached
        ``load()`` (two stats on a hit), else the boot copy. Falling back to
        ``self.cfg`` rather than raising keeps a turn running when the config
        file is momentarily unreadable: a threshold or a thread toggle is not an
        authorization decision, and the boot value is the one the operator last
        had in force.

        ``_sender_allowed`` is the ONE authorization caller of this, and it is
        deny-by-default against whichever roster it reads, so the boot fallback
        can only ever be the roster the operator last had in force -- never an
        empty one and never a wider one.
        """
        return live.current(self.cfg, log_prefix="webex")

    def _thresholds(self) -> tuple[int, int]:
        """``(soft, hard)`` context thresholds from the live config.

        Re-runs the loader's own pair normalization, because reading the two
        fields live without it can leave ``soft > hard`` and make the soft nudge
        unreachable -- ``_maybe_notice`` tests ``pct >= hard`` first.
        """
        section = self._live_cfg().webex
        return _normalize_threshold_pair(
            int(getattr(section, "soft_threshold_pct", 80)),
            int(getattr(section, "hard_threshold_pct", 95)),
        )

    def _sender_allowed(self, email: str) -> bool:
        """Whether *email* is on the channel's allow-list. Deny-by-default.

        Re-derived here rather than read off the transport because a press does
        not flow through ``receive``; an empty allow-list authorizes nobody. Read
        LIVE so a roster edit reaches a card press on the same reload that
        reaches the inbound path, instead of leaving the two copies disagreeing
        until a restart. A degraded read falls back to the boot roster, which is
        the last one the operator had in force -- never a wider one.
        """
        section = self._live_cfg().webex
        allowed = {e.lower() for e in (getattr(section, "allowed_emails", None) or []) if e}
        return bool(email) and email.lower() in allowed

    def _is_owner(self, email: str) -> bool:
        """Whether *email* may change YOLO and answer approval prompts here.

        ``webex.owner_email`` when it is set, else the only allow-listed email
        (:func:`~kiro_crew.messaging.commands.is_channel_owner`). Read live.
        """
        from kiro_crew.messaging.commands import is_channel_owner

        section = self._live_cfg().webex
        return self._sender_allowed(email) and is_channel_owner(
            (email,),
            owner=getattr(section, "owner_email", ""),
            allowed=getattr(section, "allowed_emails", None) or (),
        )

    def _bot_name(self) -> str:
        """The bot's display name, for stripping its own @mention in a space."""
        client = self.client
        return getattr(client, "bot_name", "") if client is not None else ""

    # ── Mid-turn queue receipt (single, in-place, persistent record) ────────

    def _receipt_surface(self, inbound: "WebexInbound") -> ReceiptSurface:
        """A receipt surface with this conversation's address already bound.

        The receipt lives on its OWN message, so its edits draw from that
        message's own 10-edit allowance and never compete with the answer
        placeholder's reserved final edit. It threads with the turn it is a
        receipt FOR: an edit needs no parent, but the first send does, or the
        bubble tracking a threaded turn appears in the room root.
        """
        # cast, not assert: mypy does not carry an assert-narrowed local into the
        # nested class body below, so the closure would still see
        # ``WebexClient | None``. The caller path always has a live client.
        client = cast("WebexClient", self.client)
        room_id = inbound.room_id
        parent_id = self._reply_parent(inbound) or None

        class _Surface:
            label = "webex"
            # The room AND the thread this receipt's own send threads under. A group
            # space routes as ``space:{room_id}``, so two threads in one room share one
            # session key and therefore one queue entry -- and an entry's bubble may
            # only show what arrived where the bubble lives. A room-only key would
            # answer "same conversation" for a message in a sibling thread and render
            # its text into the bubble sitting in this one.
            #
            # Every member of one thread still produces the SAME key, which is what
            # lets a second member's mid-turn message update the one shared bubble.
            address_key = receipt_address_key("webex", room_id, parent_id or _ROOT_THREAD)

            async def send_receipt(self, body: str) -> Any | None:
                # A receipt quotes the message it queued, so it carries user text
                # and needs the same display scan the answer gets.
                return await client.send_message(
                    room_id, webex_display_safe(body), parent_id=parent_id
                )

            async def edit_receipt(self, msg_id: Any, body: str) -> bool:
                return await client.edit_message(str(msg_id), room_id, webex_display_safe(body))

        return _Surface()

    async def _enqueue_with_receipt(
        self, session_key: str, text: str, inbound: "WebexInbound", *, option_press: bool = False
    ) -> bool:
        """Atomically enqueue a mid-turn message and create/grow its receipt.

        Holding the lock across BOTH the enqueue and the receipt bookkeeping is
        what makes this race-free against the end-of-turn drain (which takes the
        same lock to dequeue + flip). Returns True if queued; False if the turn
        finished in the window, so the caller runs the message as a fresh turn.

        The attachment URLS ride the entry, not the downloaded bytes: a Webex file
        lives as long as the message that carries it, so the drained turn can fetch
        it then. Ingesting here would hold temp files for the whole of the running
        turn and put their cleanup on every discard path (cancel, ``/stop``, the
        cancelled-skip inside ``dequeue``).

        *option_press* rides the entry too: a tapped choice that becomes the first
        text of a collapsed replay keeps its label from expanding there.
        """
        async with self._queue.lock:
            if not self.sessions.enqueue(
                session_key,
                str(time.time()),
                text,
                force=False,
                webex_file_urls=list(inbound.file_urls),
                webex_option_press=option_press,
                # The room this message arrived in rides the entry, because the
                # drain replays it and the reply goes wherever the replayed
                # envelope points. Under ``dm_scope="unified"`` two allowed people
                # share ONE session key (and therefore one queue), so without this
                # a message queued by B during A's turn would be answered into A's
                # room -- B's text disclosed to A, and B's answer never delivered.
                webex_room_id=inbound.room_id,
                webex_person_email=inbound.person_email,
                # The THREAD too, not just the room: with
                # ``webex.reply_in_thread`` the reply parent is the inbound's own
                # ``parent_id``, and two threads share one room id — so a room-only
                # envelope would answer thread B inside thread A.
                webex_parent_id=inbound.parent_id,
                # The ROOM TYPE too: ``_route_of`` reads it to decide whether the
                # replay routes to a person or to a space, so an entry that did not
                # carry it could only be replayed onto the opener's routing, which is
                # a different session key whenever the two differ.
                webex_room_type=inbound.room_type,
                # Whether a PERSON sent it: the drained replay's start priority.
                **person_tag(inbound.person_origin),
                # Which CHANNEL recorded this entry, and WHOSE it is. Both neutral, and
                # splatted from the shared helper rather than written as literal
                # keywords, because the fields above cannot be read until ownership is
                # known: one session key is shared by every dispatcher on the host, so
                # this queue also holds entries no ``webex_`` field describes. The owner
                # is what lets one member's ``/stop`` drop their own queued messages
                # without discarding the rest of the space's.
                **tag_entry({}, _CHANNEL, _entry_owner(inbound)),
            ):
                return False
            await self._queue.create_or_grow_locked(
                session_key,
                self._receipt_surface(inbound),
                # An uncaptioned attachment has no text at all; the receipt still
                # has to show the user that SOMETHING was received.
                text or _QUEUED_ATTACHMENT_LABEL,
                _entry_owner(inbound),
            )
            return True

    async def _drain_queue(self, session_key: str, inbound: "WebexInbound | None" = None) -> None:
        """Answer everything queued during the just-finished turn.

        *inbound* is the envelope whose turn just finished, and it is OPTIONAL because
        this drain is also registered as this channel's wake target
        (``messaging/queue_drain.py``): a peer transport sharing this queue calls it with
        the session key alone, and then no envelope opened anything here. Nothing that
        addresses or attributes a replay is taken from it either way -- see
        :func:`_reply_envelope`.

        An entry ANOTHER transport recorded shares this queue under a unified scope and
        cannot be answered here at all: it carries no field this channel can address. It
        is set aside, and because it has already been accepted and receipted, its owner's
        drain is woken once this pump is done -- outside ``self._queue.lock``, since that
        drain takes its own lock and runs a whole turn. See ``messaging/queue_drain.py``
        for why the cascade terminates.
        """
        # The sequence -- pump, then wake outside the queue lock but INSIDE this
        # channel's active marker, then pump again for any wake a peer could not deliver
        # back here -- lives in the shared module, because all four drains need exactly
        # it and getting the order wrong has no local symptom.
        await drain_until_quiet(
            channel=_CHANNEL,
            session_key=session_key,
            pump=lambda foreign: self._pump_queue(session_key, inbound, foreign),
        )

    async def _pump_queue(
        self,
        session_key: str,
        inbound: "WebexInbound | None",
        foreign_channels: set[str],
    ) -> None:
        """The collapse-and-answer loop itself. See :meth:`_drain_queue`.

        Collapses up to ``_MAX_COLLAPSE`` messages into ONE combined turn (order
        preserved, blank-line joined) rather than replaying each separately, and
        re-enqueues the surplus IN ORDER so FIFO stays exact.

        Iterates rather than recurses: one burst can span several capped turns,
        and a deferred message must drain in THIS pump rather than waiting for
        unrelated future input.

        Split out so the peer wake has ONE exit point to run after: this loop returns
        from several places, and a wake that some of them skipped is the defect it exists
        to close.
        """
        while True:
            texts: list[str] = []
            files: list[str] = []
            remainder: list[tuple[str, str, dict]] = []
            # The PLACE this drained turn answers into, taken from the first entry it
            # collapses rather than from *inbound*, whose turn may have been opened by
            # another person (a shared unified key puts two humans on one queue), in
            # another thread, or on another transport entirely.
            place: _QueuedPlace | None = None
            # Whether a person sent any entry this turn collapses.
            person = False
            # Whether the FIRST collapsed text was a tapped choice. Only the start of
            # the joined text can expand as a quick prompt, so only its first entry
            # decides; a foreign entry set aside first never becomes that text.
            first_pressed = False
            # Latched the moment one owned entry does not fit, so everything behind it
            # defers too and the queue keeps exact arrival order. Mirrors the other three
            # drains; see the collapse test below for what its absence costs.
            defer_rest = False
            async with self._queue.lock:
                # Another turn holds this session's lease (a dashboard, cron or
                # auto-nudge turn, or another channel's under a unified scope).
                # Replaying now only reaches the busy path, which queues the text
                # again for this loop to dequeue straight back, flipping the receipt
                # to "Now answering" each lap with no turn started. Leave the queue
                # in order and drain once the lease is free.
                if self.sessions.is_busy(session_key):
                    drain_when_free(
                        channel=_CHANNEL,
                        session_key=session_key,
                        is_busy=self.sessions.is_busy,
                    )
                    logger.debug(
                        "webex: session %s is held by another turn; its queue drains "
                        "once the lease is free",
                        session_key,
                    )
                    return
                while True:
                    item = self.sessions.dequeue(session_key)
                    if item is None:
                        break
                    item_place = _queued_place(item[2])
                    if item_place is None:
                        # ANOTHER transport recorded this entry; it holds no address
                        # this channel can reach. Set aside for its own channel's drain
                        # without blocking ours, and remember whose it is: it was
                        # already receipted, so its owner is woken after this pump.
                        # Read as ours, its empty room would become the turn's room.
                        remainder.append(item)
                        foreign_channels.add(entry_channel(item[2]))
                        continue
                    item_sender = item_place.sender_key
                    if place is None:
                        place = item_place
                    # Collapse only messages from the SAME room AND thread root: one
                    # combined turn gets one envelope (a unified key can put two
                    # people on one queue). Anything else defers itself and, via
                    # ``defer_rest``, everything behind it, so FIFO stays exact:
                    # in A/B/A the later A must not jump ahead of B.
                    if (
                        not defer_rest
                        and len(texts) < _MAX_COLLAPSE
                        and item_sender == place.sender_key
                    ):
                        if not texts:
                            first_pressed = bool(item[2].get("webex_option_press"))
                        texts.append(item[1])
                        person = person or entry_person_origin(item[2])
                        # Collapsed messages contribute their attachments too, in
                        # order, so a burst of "here, and here" screenshots all
                        # reach the one turn that answers them.
                        files.extend(str(u) for u in (item[2].get("webex_file_urls") or []))
                    else:
                        # Once one message does not fit, defer it AND
                        # everything behind it, so queue order stays exact.
                        defer_rest = True
                        remainder.append(item)
                # ``own_deferred``, not ``len(remainder)``: the remainder also holds
                # other conversations' and other transports' entries, and counting
                # them would promise this sender a follow-up they never asked for.
                own_deferred = 0
                for _ts, rtext, rkw in remainder:
                    r_place = _queued_place(rkw)
                    if (
                        r_place is not None
                        and place is not None
                        and r_place.sender_key == place.sender_key
                    ):
                        own_deferred += 1
                    # ``**rkw`` and not a bare re-enqueue: a deferred entry must
                    # keep its attachments, or a burst past the collapse cap
                    # silently loses the files of everything after the cap.
                    self.sessions.enqueue(session_key, str(time.time()), rtext, force=True, **rkw)
                if texts and place is not None:
                    # Addressed to the DRAINED entry's room, not the opener's: the
                    # receipt bubble lives in the room of whoever queued first.
                    envelope = _reply_envelope(inbound, place, person_origin=person)
                    await self._queue.flip_answering_locked(
                        session_key,
                        self._receipt_surface(envelope),
                        texts,
                        own_deferred,
                        # WHOSE messages this turn answers, via the producer's own
                        # helper: a space shares one bubble between members, so the
                        # flip must not retire lines another member still has queued.
                        owner=_entry_owner(envelope),
                    )
            if not texts or place is None:
                return
            if remainder:
                logger.debug(
                    "Webex: drain deferred %d message(s) for %s to respect the "
                    "collapse cap (%d); they drain in the next iteration of this pump",
                    len(remainder),
                    session_key,
                    _MAX_COLLAPSE,
                )
            # ``replace`` copies every field, so a new WebexInbound field is never
            # dropped here. ``file_urls`` is always replaced, even with ``()``, so the
            # opener's files are not re-ingested per drain. The envelope comes from
            # the QUEUED messages, since on a unified key the opener can be someone
            # else in another room; *inbound* is the fallback for an entry without it.
            drained = replace(
                _reply_envelope(inbound, place, person_origin=person),
                text="\n\n".join(texts),
                file_urls=tuple(files),
            )
            # interpret_commands=False: a queued "/new" reaches the model as text.
            # drain=False: this loop is the pump; a nested drain would re-read a
            # queue this iteration has already read.
            await self.handle_message(
                drained, interpret_commands=False, drain=False, option_press=first_pressed
            )

    # ── Commands ───────────────────────────────────────────────────────────

    async def _handle_stop(self, inbound: "WebexInbound") -> None:
        """Hard cancel: abort the in-flight turn and clear THIS caller's queued messages.

        The cancel is cooperative (ACP cannot force-kill a co-tenant), so the
        turn stops at the next safe point; the ack is sent without waiting for it
        so it stays snappy.

        The clear is scoped to the caller's own entries. One session key here is shared
        under a unified ``dm_scope`` AND by every member of a group space, so a
        whole-queue clear discards messages other people sent and are still owed an
        answer to, and flips their receipt to a cancellation they never asked for.
        """
        session_key = self._session_key(_route_of(inbound))
        owner = _entry_owner(inbound)
        # Before the Stop record and the queue clear: a Stop the session's own
        # automatic compaction declines ends nothing and must destroy nothing.
        force = False
        if compaction_in_flight(self.sessions, session_key):
            # A repeat within the window is the second press and forces. Keyed
            # by the presser too: a group space shares one session key, and
            # another member's declined Stop must not arm this member's first.
            if not consume_stop_declined(session_key, owner):
                # Sent before the marker is armed: an undelivered warning plus an
                # armed escalation is a retry that hard-resets the session with
                # this member never told that it would.
                async def _say_declined() -> bool:
                    # ``_reply`` returns the id of the message it posted, so a
                    # ``None`` is a warning this member never saw.
                    return await self._reply(inbound, STOP_DECLINED_COMPACTING_TEXT) is not None

                await decline_stop(session_key, owner, _say_declined)
                return
            force = True
        # Recorded before the busy check, so a Stop landing while the session is
        # between an abandoned attempt and its replay still counts (see
        # ``note_user_stop``).
        await note_user_stop(self.sessions, session_key, owner)
        cancelled_turn = False
        if force:
            try:
                # The reset is this member's, the queue is the whole space's: the
                # hard stop pops the session and its queue, so the other members'
                # entries are carried to the successor and only this member's are
                # dropped (``force_stop_keeping_others``).
                cancelled_turn = await force_stop_keeping_others(
                    self.sessions, session_key, entries_queued_by(owner)
                )
            except Exception:
                logger.warning("Webex /stop: force stop failed for %s", session_key, exc_info=True)
        elif self.sessions.is_busy(session_key):
            provider = self.sessions.get_provider(session_key)
            # ``cancel`` is declared on the LLMProvider ABC, so the guard is for
            # a session with no live provider, not for a provider missing it.
            if provider is not None:
                try:
                    outcome = await provider.cancel(wait_ack_timeout=0)
                    cancelled_turn = True
                    arm_cancelled_turn(self.sessions, session_key, outcome)
                except Exception:
                    logger.warning("Webex /stop: cancel failed for %s", session_key, exc_info=True)
        async with self._queue.lock:
            # On the forced repeat the helper already dropped this member's
            # press-time entries and carried the rest; a second clear here would
            # take a message the same member sent during the stop's awaits.
            if not force:
                self.sessions.clear_queue(session_key, entries_queued_by(owner))
            await self._queue.finish_cancelled_locked(
                session_key, self._receipt_surface(inbound), owner
            )
        await self._reply(
            inbound,
            "🛑 Stopped." if cancelled_turn else "🛑 Nothing was running — queue cleared.",
        )

    def _origin_mirror_link(self, room_id: str) -> ChannelLink:
        """The mirror location for the room a conversation is being read in.

        ONE definition shared by the automatic bind (through
        ``ChannelTurn.origin_conversation``), ``/link`` and ``/unlink``: a
        release matches an occupied location by VALUE, so a second spelling of
        "this room" would let the unlink miss the binding the bind wrote.

        The ROOM id, not the ``webex:{email}`` attribution bucket — the room is
        what a send actually addresses.
        """
        return ChannelLink("webex", channel_id=room_id, thread_id=None)

    async def _handle_link(self, inbound: "WebexInbound") -> None:
        """Re-enable mirroring of this conversation's dashboard tab back here.

        Mirroring is automatic, so this is the withdrawal of a previous
        ``/unlink`` rather than the only way to turn it on. Clearing the opt-out
        is the load-bearing half: rebinding without it would be undone by the
        next automatic bind check.
        """
        key = self._session_key(_route_of(inbound))
        link = self._origin_mirror_link(inbound.room_id)
        # The room's own peer binds the room it writes from: this MINTS the admission.
        link = replace(link, admission=sign_mirror_admission(key, link) or None)

        # One write for the whole sequence (``batched_save`` rewrites the session
        # map once on the way out), and off-loop because that rewrite is blocking
        # I/O -- same posture as ``_handle_yolo``'s mutators and the turn-path
        # bind. Each mutation would otherwise rewrite the entire map, stalling the
        # loop three times for one user-visible action.
        def _rebind() -> None:
            with self.sessions.batched_save():
                self.sessions.set_mirror_opt_out(key, False)
                self.sessions.set_mirror_link(key, link, reason=UNBIND_REASON_ORIGIN_REBIND)
                # Drop any pre-unification row so a stale binding cannot outlive
                # the rebind (reads prefer the channel key, but a leftover row
                # would still answer a clear).
                self.sessions.clear_mirror_link(
                    legacy_dashboard_mirror_key(key), reason=UNBIND_REASON_ORIGIN_REBIND
                )

        await asyncio.to_thread(_rebind)
        await self._reply(
            inbound,
            "✅ Linked. Replies from the dashboard for this conversation will "
            "also show up here. Send `/unlink` to stop.",
        )

    async def _handle_unlink(self, inbound: "WebexInbound") -> None:
        key = self._session_key(_route_of(inbound))

        # Persist the refusal BEFORE releasing: mirroring is re-asserted on every
        # inbound turn, so a release alone would be undone by the user's next
        # message. One batched write, off-loop because it rewrites the session map
        # (blocking I/O) -- same posture as /link and the turn-path bind.
        def _unbind() -> str:
            with self.sessions.batched_save():
                self.sessions.set_mirror_opt_out(key, True)
                reply, _swept = release_conversation_location(
                    self.sessions,
                    key=key,
                    location=self._origin_mirror_link(inbound.room_id),
                    channel="webex",
                )
            return reply

        reply = await asyncio.to_thread(_unbind)
        await self._reply(inbound, reply)

    # ── Helpers ────────────────────────────────────────────────────────────

    def _configured_agent(self, route: str | None = None) -> str:
        """The agent *route*'s current conversation runs with no ``/agent`` pick."""
        return self.agent or self._default_agent.for_route(
            self._conv, route, self.cfg, self._live_cfg
        )

    def _resolve_agent(self, route: str | None = None) -> str:
        """The agent *route* runs: its ``/agent`` pick, else the configured one."""
        configured = self._configured_agent(route)
        return self._agent_picks.resolve(route, configured)

    def current_session_key(self, email: str) -> str:
        """This user's CURRENT DM session key, as the turn path derives it.

        Public because an out-of-band injector (the AutoNudge fire path) must be
        able to tell whether the conversation it is bound to still exists: a
        ``/new`` bumps the generation, and firing into the rotated key would run a
        synthetic turn in a fresh session with none of the loop's context.

        A GROUP SPACE is not addressable here, by design: its conversation belongs
        to the space, so it is keyed by room id and an email cannot name it.
        """
        return self._session_key(email)

    def _approval_key(self, route: str) -> str:
        """Registry key for approvals and live choices, isolated per CONVERSATION.

        Route-inclusive regardless of ``dm_scope``: under ``unified`` the session
        key collapses every allowed user's DIRECT DM into one ``unified:{agent}``
        bucket (the channel and user drop out), so keying the approval/choice
        registries on the session key would let user B's ``1`` resolve user A's
        pending tool approval and B's card press take A's option. Forcing
        per-channel-peer keeps the route (email for a DM, ``space:{id}`` for a
        space) in the key. Under the default scope — and for a forum route under
        ANY scope — this is byte-identical to :meth:`_session_key`, so it changes
        nothing there and diverges only where the session key would otherwise
        collapse a distinct conversation onto a shared one.
        """
        gen = self._conv.current_gen(route)
        return build_dm_session_key(
            "webex",
            self._resolve_agent(route),
            route,
            gen=gen,
            dm_scope=DM_SCOPE_PER_CHANNEL_PEER,
            chat_type=_chat_type_of(route),
        )

    def _session_key(self, route: str) -> str:
        """The session key for *route* at its current generation.

        Takes a ROUTE (see :func:`_route_of`), not an email, so a group space
        cannot land in the sender's private conversation.
        """
        gen = self._conv.current_gen(route)
        return build_dm_session_key(
            "webex",
            self._resolve_agent(route),
            route,
            gen=gen,
            dm_scope=str(self.cfg.messaging.dm_scope),
            chat_type=_chat_type_of(route),
        )

    def _seed_gen(self, route: str) -> int:
        return seed_generation(
            self.sessions,
            channel="webex",
            agent=self._resolve_agent(route),
            user_id=route,
            dm_scope=str(self.cfg.messaging.dm_scope),
            chat_type=_chat_type_of(route),
        )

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
            title = title or "Webex"
            self.conv_log.set_title(session_key, title)

    async def _maybe_notice(
        self, inbound: "WebexInbound", session_key: str, provider: Any, *, gen: int
    ) -> None:
        """Context-length handling, surfaced as a separate message post-turn.

        Soft threshold nudges the user to /compact or /new; hard threshold
        forces a compaction so the window never overflows. Notices go out as
        their own messages (Webex supports proactive send) and are kept out of
        the persisted turn so they're never replayed as assistant speech.

        *gen* is the chat's generation when the turn began. Once ``/new`` has moved
        the chat on, the notices and the chat's once-per-conversation flag belong
        to the fresh conversation, so the old turn neither speaks nor touches it.
        """
        route = _route_of(inbound)
        current = self._conv.current_gen(route) == gen
        pct = self.sessions.check_context_usage(session_key, provider)
        soft_pct, hard_pct = self._thresholds()
        if recycle_backend(provider):
            # Crew restarts this backend's session at the threshold; warn once
            # before it, offering a fresh start instead of a compaction.
            if current and recycle_warning_should_send(
                self.sessions, self._conv, route, session_key, pct
            ):
                await self._reply(inbound, context_recycle_warning("`/new`"))
            return
        if pct >= soft_pct:
            # Capability gate: no forced compaction to run and the
            # soft nudge's /compact advice cannot work — the backend compacts
            # on its own as context fills.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                logger.debug("Webex: context notice skipped — %s compacts itself", unsupported)
                return
        if pct >= hard_pct:
            if current:
                self._conv.clear_awaiting(route)
            ok, detail = await self._compact_provider(session_key, provider)
            # ``/new`` may have moved the chat on while the compaction ran.
            if self._conv.current_gen(route) == gen:
                await self._reply(
                    inbound,
                    (
                        "🗜️ Context was near its limit, so it was compacted automatically."
                        if ok
                        else f"⚠️ Context is near its limit and automatic compaction {detail}. "
                        "Reply `/new` to start fresh."
                    ),
                )
        elif pct >= soft_pct and current and not self._conv.is_awaiting(route):
            self._conv.set_awaiting(route)
            await self._reply(
                inbound,
                "⚠️ This conversation's context is getting long — reply `/compact` "
                "to compress it, or `/new` to start fresh.",
            )

    async def _compact_provider(
        self, session_key: str, provider: Any, focus: str = ""
    ) -> tuple[bool, str]:
        """Compact in place and report what actually happened.

        *focus* is the cleaned text after a typed ``/compact``; empty calls
        ``provider.compact()`` with no argument, as the automatic path does.
        *session_key* stays in ``_compacting`` until the compaction ends, so a
        message sent meanwhile queues instead of steering into it.

        Returns ``(ok, detail)`` where *detail* explains a failure. The result is
        READ rather than assumed: the ACP client synthesizes a completion event
        whenever text streamed, so ``compact()`` can return normally having
        compacted nothing, and ``wait_for_compaction()`` then reports a timeout
        or a failure. Announcing success off the back of "no exception" tells the
        user their context shrank when it did not, and they stop taking the one
        action that would have helped.

        Bounded because the provider's own prompt deadline is measured in hours,
        and the caller holds the session semaphore for the whole wait.
        """
        self._compacting.add(session_key)
        try:
            await start_compaction(provider, focus, timeout=_COMPACT_TIMEOUT_S)
            result = await provider.wait_for_compaction(
                timeout=self.sessions.compact_wait_budget_secs()
            )
        except asyncio.TimeoutError:
            logger.warning("Webex: compaction timed out after %.0fs", _COMPACT_TIMEOUT_S)
            return False, "timed out"
        except Exception:
            logger.warning("Webex: compaction failed", exc_info=True)
            return False, "failed"
        finally:
            self._compacting.discard(session_key)
        kind = str(result.get("type") or "") if isinstance(result, dict) else ""
        if kind in _COMPACT_FAILURE_TYPES:
            logger.warning("Webex: compaction reported %s", kind)
            return False, "timed out" if kind == "timeout" else "failed"
        return True, ""

    async def _handle_compact(self, inbound: "WebexInbound", focus: str = "") -> None:
        """In-place ACP ``/compact`` on the user's current session."""
        session_key = self._session_key(_route_of(inbound))
        # Serialize compaction against the turn semaphore: compacting while a
        # turn is mutating the same session races the transcript. Distinguish
        # a busy session (ask the user to retry) from an absent one (nothing
        # to compact), and always release what we acquired.
        if not await self.sessions.try_acquire(session_key):
            if self.sessions.is_retiring(session_key):
                await self._reply(inbound, f"ℹ️ {COMPACT_ACCOUNT_CHANGED_TEXT}")
            elif self.sessions.has_session(session_key):
                await self._reply(
                    inbound,
                    "⏳ Still working on the previous message — try `/compact` again shortly.",
                )
            else:
                await self._reply(inbound, "ℹ️ There's no conversation to compact yet.")
            return
        try:
            provider = self.sessions.get_provider(session_key)
            if provider is None:
                await self._reply(inbound, "ℹ️ There's no conversation to compact yet.")
                return
            # Capability gate (mirroring the dashboard's gate): a
            # backend that cannot serve a manual /compact treats the prompt as
            # ordinary text and never answers, so dispatching would strand the
            # bounded wait. Informational, never an error.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                await self._reply(inbound, compact_unsupported_reply(unsupported))
                return
            ok, detail = await self._compact_provider(session_key, provider, focus)
            await self._reply(
                inbound,
                (
                    "🗜️ Context compacted."
                    if ok
                    else f"⚠️ Compaction {detail} — reply `/new` to start fresh instead."
                ),
            )
        finally:
            self.sessions.release(session_key)


# The transport_dispatch_* owner modules hold the WebexDispatcher members the class
# binds and the module-level names imported back above. ``_facade_mirror`` keeps the
# patch surface whole: a write of a name this module binds reaches every owner binding
# the same object, and a read of an owner name this module does not bind is answered by
# that owner. ``test/test_transport_dispatch_webex_composition.py`` pins the reach.
#: BASE imports this module binds for its importers and for the patches the mirror
#: routes through it, though its own code does not read them.
_BOUND_FOR_IMPORTERS = (
    cards,
    CHAT_TYPE_DIRECT,
    CHAT_TYPE_FORUM,
    describe_grant_lifetime,
    NamedTuple,
    owner_token,
    PendingApprovals,
    read_press,
    sel,
    transcript_stem,
)
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.webex.transport_dispatch_origin",
    "kiro_crew.webex.transport_dispatch_interactions",
    "kiro_crew.webex.transport_dispatch_commands",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
del _owner
#: The module-level names an owner defines that this module serves without binding them;
#: the ``TYPE_CHECKING`` manifest below imports the same names for type checkers. The
#: owners' other bindings stay out of this module's surface: the members the class binds
#: are reached on the class.
_SERVED = (
    "_APPROVAL_NOT_PENDING",
    "_APPROVE_REPLIES",
    "_DEFAULT_TTL_SECS",
    "_DENY_REPLIES",
    "_format_ttl",
    "_ORIGIN_PREFIX",
    "_SESSIONS_LIST_MAX",
    "_SPACE_ROUTE_PREFIX",
    "_ttl_spec",
)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(
    _facade_mirror.install(
        _sys.modules[__name__],
        _OWNERS,
        excluded=(),
        surface=frozenset(globals()) | frozenset(_SERVED),
    ).served
)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.webex.transport_dispatch_commands import (  # noqa: F401
        _DEFAULT_TTL_SECS,
        _SESSIONS_LIST_MAX,
        _format_ttl,
        _ttl_spec,
    )
    from kiro_crew.webex.transport_dispatch_interactions import (  # noqa: F401
        _APPROVAL_NOT_PENDING,
        _APPROVE_REPLIES,
        _DENY_REPLIES,
    )
    from kiro_crew.webex.transport_dispatch_origin import (  # noqa: F401
        _ORIGIN_PREFIX,
        _SPACE_ROUTE_PREFIX,
    )
