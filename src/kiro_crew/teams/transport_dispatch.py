"""Full new-path dispatch: TeamsTransport -> TurnDriver -> TeamsRenderer.

``TeamsTransport.receive()`` scope-gates + authorizes + normalizes an inbound
activity and hands the ``TeamsInbound`` (carrying ``conversation_id`` +
``service_url``) to :meth:`TeamsDispatcher.handle_message`:

    command intercept (every COMMAND_SPEC row in ``teams/commands.py``,
                       plus the /queue and /steer per-message directives)
    -> mid-turn routing: steer the running turn, or queue it behind a single
       in-place receipt bubble and drain the burst as ONE combined turn
    -> construct TeamsRenderer + on_turn_start (typing indicator)
    -> session acquire -> context build
    -> drive_turn -> TurnDriver   # shared redaction + approval ladder + audit
    -> post-turn (record_success, persist, soft/hard threshold notice)  # guarded
    -> renderer.close() + session release   # in finally

Tool approval is an Adaptive Card. Its ``Action.Submit`` returns as an ordinary
message activity carrying ``value``, which :meth:`_handle_card_action` resolves
against the awaiting ``TeamsApprovalDecider`` -- so a click is never a turn.
``ChannelTurn.auto_approve_session`` additionally honours a "Trust session" grant
and the operator's process-wide grant, letting a user stop being asked per tool.

The security ``tool_gate`` and the ``spawn_run`` auto-approve are wired by the
shared pipeline off ``ctx_builder.hooks`` (channel-neutral), so this module never
imports ``kiro_crew.slack``.

Dependency direction is ``teams -> messaging`` (allowed).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from kiro_crew.agent_switch_command import (
    ChannelAgentPicks,
    LiveDefaultAgent,
    handle_channel_agent_command,
)
from kiro_crew.config import live
from kiro_crew.config.sections import _normalize_threshold_pair
from kiro_crew.history import _redact_at_write_boundary, mint_row_mid
from kiro_crew.messaging.attachments import IngestLimits
from kiro_crew.messaging.attachments import cleanup as cleanup_attachments
from kiro_crew.messaging.commands import (
    COMPACT_ACCOUNT_CHANGED_TEXT,
    YOLO_PHRASING_MARKDOWN,
    compact_unsupported_backend,
    compact_unsupported_reply,
    context_recycle_warning,
    format_ttl,
    is_channel_owner,
    parse_dashboard_ttl,
    recycle_backend,
    recycle_warning_should_send,
    run_yolo_command,
    start_compaction,
    stop_running_turn,
)
from kiro_crew.messaging.conversation import (
    ConversationState,
    reserve_new_generation,
)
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
    ChannelLink,
    bind_origin_mirror,
    build_dm_session_key,
    rebind_conversation_location,
    release_conversation_location,
    seed_generation,
    should_rotate_generation,
)
from kiro_crew.messaging.queue_drain import (
    drain_until_quiet,
    drain_when_free,
    entry_channel,
    entry_person_origin,
    owner_token,
    person_tag,
    register_drain,
    tag_entry,
)
from kiro_crew.messaging.queue_receipt import (
    ATTACHMENT_PLACEHOLDER,
    MAX_COLLAPSE,
    STEER_ACK_EMOJI,
    ReceiptQueue,
    ReceiptSurface,
    receipt_address_key,
)
from kiro_crew.messaging.session_resume import refused_resume_is_restricted
from kiro_crew.messaging.upload_gate import session_is_restricted
from kiro_crew.safety_override import safety_override
from kiro_crew.sel import sel
from kiro_crew.start_priority import person_priority
from kiro_crew.teams.approvals import TeamsApprovalDecider
from kiro_crew.teams.attachments import (
    append_attachment_context,
    file_attachments,
    process_teams_attachments,
)
from kiro_crew.teams.cards import (
    DECISION_APPROVE,
    DECISION_DENY,
    DECISION_TRUST,
    KIND_APPROVAL,
    KIND_SESSION,
    parse_submit,
)
from kiro_crew.teams.client import TeamsInbound, TeamsSendError
from kiro_crew.teams.commands import (
    DIRECTIVE_USAGE,
    HELP_TEXT,
    command_argument,
    parse_command,
    parse_directive,
)
from kiro_crew.teams.renderer import TeamsRenderer
from kiro_crew.teams.session_resume import (
    ResumeReleaseError,
    RoutingDecision,
    TeamsSessionResume,
)
from kiro_crew.teams.transport import TEAMS_CAPABILITIES, allowed_emails_from_config
from kiro_crew.teams.turn_conversations import TurnConversations

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.context import ContextBuilder
    from kiro_crew.history import ConversationLog
    from kiro_crew.session import SessionManager
    from kiro_crew.teams.client import TeamsClient
    from kiro_crew.teams.transport import TeamsTransport

logger = logging.getLogger(__name__)

# Keep a collapsed drain within the shared ingest layer's per-turn file cap, so a
# burst of uploads is answered across turns instead of having its surplus refused.
_MAX_COLLAPSED_ATTACHMENTS = IngestLimits().max_attachments

#: Commands that must stay reachable while resume routing would REFUSE the message.
#: Everything else targets a session or is a plain turn, so it must not run until the
#: user has been told the link is gone -- but a user whose link broke needs a way out,
#: and `/sessions` is the way back in.
_RESUME_EXEMPT_COMMANDS = frozenset({"new", "unlink", "sessions", "help"})

#: What a typed message into a BUSY resumed dashboard session is told when the
#: slot cannot take it; every other receipt is ``channel_handoff.resumed_busy_reply``'s.
#: Here that is a closing or remote-bound slot only: no open tab, or a lease held
#: by Teams's own turn on the resumed key, takes the channel's own busy path
#: instead (``_handle_resumed_busy``). An incognito or temporary session is taken
#: like any other: those modes keep their transcript and queue.
_RESUMED_BUSY_REFUSAL = (
    "⏳ That session is busy with a turn started elsewhere. Send your "
    "message again once it finishes, or /unlink to return to your "
    "Teams conversation."
)

#: Refusal for an option chip posted by a session other than the one this
#: conversation targets now: bound to another session by `/sessions`, released by `/unlink`, or
#: rotated to a new generation. Same invariant as Discord's and Telegram's tag
#: gate -- a chip runs only in the session that posted it -- with the posting
#: session read from the renderer that holds the label instead of from a wire tag.
_STALE_OPTIONS_REFUSAL = (
    "🔘 These choices belong to a conversation this chat has since moved away "
    "from, so your choice was NOT applied. Type it as a message instead, or "
    "run /sessions to reattach the session that asked."
)

#: Refusal for a valid chip whose session is mid-turn. A chip is never steered or
#: queued, for the reason given where this is used.
_BUSY_OPTIONS_REFUSAL = (
    "🔘 That conversation is busy with another turn, so your choice was NOT "
    "applied. Type it as a message once the turn finishes."
)

#: A release that could not be made durable changes nothing and says so.
_RELEASE_FAILURE = (
    "⚠️ Couldn't save the session release, so the command was NOT completed. Fix the "
    "gateway's storage problem, then retry."
)

#: Prefix the queued origin fields are stored under on a queue entry, so they can
#: never collide with the entry's other payload (``attachments``).
_ORIGIN_PREFIX = "teams_"

#: This channel's name in the shared queue-drain contract (``messaging/queue_drain.py``).
#: ONE constant both tags this dispatcher's entries and registers its drain: a tag that
#: does not match the registration is never woken for its own entries.
_CHANNEL = "teams"

#: Teams admits PERSONAL scope only (``TeamsTransport.receive`` drops every other
#: scope), so the conversation type is the same for every entry that can reach this
#: queue. That is what lets a drain woken by a peer channel replay an entry with no
#: opening envelope to copy: see :func:`_wake_template`.
_PERSONAL_SCOPE = "personal"

#: Origin fields that name WHICH MESSAGE rather than WHO sent it or WHERE its reply
#: goes, so they are excluded from ``_QueuedOrigin.sender_key``. Only ``activity_id``
#: qualifies: the Bot Framework mints a fresh one per activity (``client.py``'s
#: ``activity.get("id")``, which the replay guard also relies on being unique), so
#: comparing it would make two messages from ONE person compare unequal and stop the
#: collapse the drain exists for.
#:
#: The exclusion is a DENY list, so a field added to ``_QueuedOrigin`` later joins the
#: key by default. That direction is deliberate: a missing WHO field lets two people's
#: messages collapse into one turn under one identity, while a surplus WHICH-MESSAGE
#: field only costs a collapse, and answering the wrong person is the worse failure.
_NOT_A_SENDER = frozenset({"activity_id"})


class _QueuedOrigin(NamedTuple):
    """Who sent one queued message, where its reply goes, and which activity it was.

    Recorded per QUEUED MESSAGE when it arrives, and NOT inherited from the envelope
    that opened the finished turn: under ``messaging.dm_scope = "unified"`` every
    allow-listed person's direct chat collapses into one session key, so one queue
    holds messages from several people. A drained turn that ran under the opener's
    envelope would post one person's answer into another person's chat, and would
    name the opener as the author of text they did not write everywhere the turn is
    attributed -- its audit caller, its persisted transcript row, and its
    principal-scoped context all resolve from this envelope.

    Every field names WHO, WHERE or WHICH MESSAGE, and the two are used differently:
    the WHOLE origin addresses the replayed turn, while only the WHO-and-WHERE subset
    (``sender_key``) decides which entries may share one turn. ``conversation_type``
    is not here: Teams admits personal scope only, so it is the same for every entry
    on a queue.
    """

    conversation_id: str
    service_url: str
    resolved_identity: str
    user_email: str
    aad_object_id: str
    activity_id: str

    @property
    def sender_key(self) -> tuple[str, ...]:
        """Who sent this and where the reply goes, with the message's own id dropped.

        Two entries may be collapsed into one turn exactly when these match, because
        one turn gets one envelope. Derived from ``_fields`` minus ``_NOT_A_SENDER``
        rather than listed by hand, so a new field cannot be silently left out of the
        comparison that keeps two people's messages apart.
        """
        return tuple(getattr(self, name) for name in self._fields if name not in _NOT_A_SENDER)


def _inbound_origin(inbound: "TeamsInbound") -> _QueuedOrigin:
    """This message's own origin, for recording on its queue entry."""
    return _QueuedOrigin(
        conversation_id=inbound.conversation_id,
        service_url=inbound.service_url,
        resolved_identity=inbound.resolved_identity,
        user_email=inbound.user_email,
        aad_object_id=inbound.aad_object_id,
        activity_id=inbound.activity_id,
    )


def _entry_owner(inbound: "TeamsInbound") -> str:
    """The neutral token naming the principal *inbound* came from.

    Built from ``sender_key``, the same value that decides whether two queued messages
    may share one turn, so "whose entry is this" and "may these collapse together" can
    never answer differently. ``/stop`` compares it to drop one person's queued messages
    and leave everybody else's.
    """
    return owner_token(_CHANNEL, _inbound_origin(inbound).sender_key)


def _origin_kwargs(inbound: "TeamsInbound") -> dict[str, str]:
    """This message's origin as prefixed queue-entry keyword arguments.

    The neutral channel tag rides with them because a drain must be able to tell an
    entry it owns from one another transport recorded BEFORE it reads any
    channel-specific field, and because the value names which peer drain to wake for a
    foreign entry. The owner rides with them for the mirror reason on the clear side:
    ``/stop`` must tell one person's entries from another's across every transport on
    the queue, and the prefixed fields below are unreadable to it on a foreign entry.
    """
    origin = _inbound_origin(inbound)
    recorded = {f"{_ORIGIN_PREFIX}{name}": value for name, value in origin._asdict().items()}
    return tag_entry(recorded, _CHANNEL, owner_token(_CHANNEL, origin.sender_key))


def _wake_template(origin: _QueuedOrigin) -> "TeamsInbound":
    """A bare inbound to replay *origin*'s entries onto when no envelope opened them.

    A drain woken by a PEER channel has no inbound of its own: the turn that finished
    belonged to another transport. Everything that addresses or attributes the replay
    comes from the queued entry's own origin anyway, so the only field left to supply is
    the conversation type, which :data:`_PERSONAL_SCOPE` fixes for every entry that can
    reach this queue.

    Deliberately NOT a stashed "last seen" inbound: that would reintroduce exactly the
    defect this module fixes, replaying one person's message under an envelope somebody
    else's turn brought in, only now across channels as well as across senders.
    """
    return TeamsInbound(
        conversation_id=origin.conversation_id,
        conversation_type=_PERSONAL_SCOPE,
        service_url=origin.service_url,
        text="",
    )


def _queued_origin(kwargs: dict) -> _QueuedOrigin | None:
    """The origin recorded on a queue entry, or None if ANOTHER channel recorded it.

    One queue can hold entries from more than one transport. Every DM dispatcher is
    constructed with the orchestrator's single ``SessionManager``, and under
    ``messaging.dm_scope = "unified"`` ``build_dm_session_key`` reduces a direct chat's
    bucket to ``unified:{agent}`` -- dropping the CHANNEL as well as the user -- so a
    Teams chat and a Telegram DM to the same agent resolve to one session key, and
    therefore one queue.

    Such an entry is not this dispatcher's to replay: it carries no field this channel
    can address. So None means DEFER, never raise and never guess. Raising here would
    lose messages rather than guard loudly: the entry is already dequeued when this
    runs, so an exception discards every message dequeued in that iteration, and the
    remainder is re-enqueued only after the loop.

    Ownership is decided on the NEUTRAL channel field, not on the presence of a
    prefixed one, so an entry that names THIS channel but is missing a field still
    raises a ``KeyError`` naming it. That case is a producer bug in this module -- both
    producers are here, ``_enqueue_with_receipt`` and the drain's own re-enqueue -- and
    defaulting to empty strings would address the reply to an empty conversation id,
    which is a silent misdelivery.
    """
    if entry_channel(kwargs) != _CHANNEL:
        return None
    return _QueuedOrigin(
        *(str(kwargs[f"{_ORIGIN_PREFIX}{name}"] or "") for name in _QueuedOrigin._fields)
    )


# Re-exported so callers keep importing ConversationState from this module's
# command surface, matching the Telegram/WeCom/Webex packages.
__all__ = ["ConversationState", "TeamsDispatcher"]


class TeamsDispatcher:
    """Coordinates Teams turns onto the shared ``TurnDriver``.

    One instance per gateway lifetime. Holds the per-email conversation state
    (generation counter + soft-threshold flag). ``handle_message`` is wired as
    the transport's dispatch callback. ``client`` is set by the gateway after
    construction.
    """

    def __init__(
        self,
        *,
        sessions: "SessionManager",
        ctx_builder: "ContextBuilder",
        cfg: "KiroCrewConfig",
        agent: str | None = None,
        conv_log: "ConversationLog | None" = None,
        approval_mode: str = APPROVAL_INTERACTIVE,
        allowed_emails: "set[str] | None" = None,
    ) -> None:
        self.sessions = sessions
        self.ctx_builder = ctx_builder
        self.cfg = cfg
        self.agent = agent
        self.conv_log = conv_log
        self.approval_mode = approval_mode
        self.client: "TeamsClient | None" = None
        # Set by maybe_start_teams after construction (the client<->transport
        # construction cycle forbids doing it here); the config applier pushes
        # the reloaded allow-list at it.
        self.transport: "TeamsTransport | None" = None
        self._default_agent = LiveDefaultAgent()
        self._conv = ConversationState(seed_fn=self._seed_gen, bucket_fn=self._resolve_agent)
        # Per-person agent picked with /agent, keyed like _conv (the sender
        # identity), because the agent is part of the session key.
        self._agent_picks: ChannelAgentPicks[str] = ChannelAgentPicks()
        # Mid-turn queue receipts. Teams can edit a bot's own activity, so unlike
        # WeCom/Weixin (whose reply is bound to the inbound request) it can carry
        # the single collapsing receipt bubble the shared module implements.
        self._queue = ReceiptQueue()
        # Publish this drain so a peer transport that set aside one of THIS channel's
        # entries can wake it. Otherwise the drain runs only at the tail of a Teams turn,
        # and an entry put back by another channel waits until the user writes here again.
        register_drain(_CHANNEL, self._drain_queue)
        # Live renderer per session, so a card click can settle the prompt it
        # answered and resolve an option chip against the labels that turn
        # actually offered. Read by _handle_card_action.
        self._active_renderers: dict[str, TeamsRenderer] = {}
        self._turn_conversations = TurnConversations()  # the conversation a held turn answers in
        # Owner-only dashboard-session picker + the durable resume binding. Constructed
        # here (not in the gateway) so `handle_message` can route every message through
        # it; the gateway only attaches `dashboard_state` afterwards.
        self._session_resume = TeamsSessionResume(sessions, conv_log, set(allowed_emails or ()))
        # The dispatcher's own copy of the roster, kept so the applier can hand
        # the same normalized set to every holder from one place.
        self._allowed_emails: frozenset[str] = frozenset(allowed_emails or ())
        # Held on self: the watcher holds the owner WEAKLY, so a subscription
        # dropped here would be collected and the applier would silently stop
        # firing. No ``target``: this dispatcher owns the apply, because the
        # roster has three holders rather than one.
        self._config_sub = live.watch_section(self, "teams", "messaging", name="TeamsDispatcher")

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
        return live.current(self.cfg, log_prefix="teams")

    def _thresholds(self) -> tuple[int, int]:
        """``(soft, hard)`` context thresholds from the live config.

        Re-runs the loader's own pair normalization, because reading the two
        fields live without it can leave ``soft > hard`` and make the soft nudge
        unreachable -- ``_maybe_notice`` tests ``pct >= hard`` first.
        """
        section = self._live_cfg().teams
        return _normalize_threshold_pair(
            int(getattr(section, "soft_threshold_pct", 80)),
            int(getattr(section, "hard_threshold_pct", 95)),
        )

    def reconfigure(self, section: Any) -> None:
        """Push a reloaded ``teams.allowed_emails`` at all three holders.

        The transport's frozen roster, this dispatcher's copy and the session-
        resume owner all derive from one field, so one applier updates all three
        from one normalization -- two of them agreeing and the third stale is
        exactly the state that lets a removed identity keep listing sessions.
        Every other Teams field this dispatcher reads is read at point of use.
        A transport that is not up yet is skipped: it reads the section fresh
        when it connects.
        """
        emails = allowed_emails_from_config(getattr(section, "allowed_emails", None))
        if emails is not None:
            self._allowed_emails = frozenset(emails)
            self._session_resume.reconfigure(set(self._allowed_emails))
        if self.transport is not None:
            self.transport.reconfigure(section)

    # ── Turn dispatch (transport's dispatch callback) ──────────────────────

    async def handle_message(
        self,
        inbound: "TeamsInbound",
        *,
        interpret_commands: bool = True,
        drain: bool = True,
        option_session_key: str | None = None,
    ) -> None:
        """Drive one authorized inbound Teams message through TurnDriver.

        ``interpret_commands=False`` is used by the queue drain: a drained payload
        is turn content, so a queued ``/new`` must reach the model as literal text
        rather than executing on drain.

        ``drain=False`` is used by that same replay so the drained turn does not
        re-enter :meth:`_drain_queue` at its tail. The drain's own loop pumps
        whatever arrived during the combined turn; without this the replay would
        nest one drain inside another for every burst round.

        ``option_session_key`` is set only for an option-chip label: the session
        whose renderer posted the chip. The turn runs only if the session this
        message resolves to is that one -- checked before the busy path and again
        after idle/daily rotation in :meth:`_run_turn` -- so a chip cannot inject
        its model-written label into a session that never asked the question.
        """
        assert self.client is not None, "TeamsDispatcher.client must be set"
        # The ONE reader of the identity in this module. Re-deriving it with a fixed
        # preference order is what made a turn key on the UPN while a card click keyed on
        # the object id, for a user the allow-list authorized by object id: the approval
        # card then resolved against a different session and expired, and `/new` rotated a
        # generation the turn was not using.
        email = self._identity(inbound)
        text = inbound.text
        native_session_key = self._session_key(email)
        # The files this message carries, by the ingest's own classification. Every
        # "does it carry a file?" decision below reads this, never the raw list:
        # Teams attaches a ``text/html`` echo of the body to every rich-text
        # message, so the raw list is non-empty for an ordinary typed ``/help``.
        files = file_attachments(inbound.attachments)

        async def _refused_turn_restricted() -> bool:
            return await refused_resume_is_restricted(
                native_session_key,
                resolve=lambda: self._session_resume.route(inbound.conversation_id),
                is_restricted=self._session_restricted,
            )

        inbound_route = InboundRoute(
            conversation_id=inbound.conversation_id,
            text=inbound.text,
            user_id=email,
            message_id=inbound.activity_id,
            attachments_dropped=len(files),
            attachment_names=tuple(a.get("name") or "" for a in files),
        )
        if not await admit_inbound_callback(
            self.sessions,
            channel_type="teams",
            route=inbound_route,
            restricted=_refused_turn_restricted,
        ):
            return
        # A FILE-bearing message is never a command. Teams puts the caption in
        # ``text``, so "/stop here is the log" would otherwise cancel the turn AND
        # discard the file; and a caption is prose the user wrote about the upload,
        # not an instruction to this dispatcher. Discord and Telegram draw the line
        # in the same place. The body echo is not a file (see ``files`` above). A
        # card click is not a command either, whatever text rides along with it.
        cmd = (
            parse_command(text)
            if (interpret_commands and not files and not inbound.is_card_action)
            else None
        )
        # Inbound channels-governance gate (off-loop) — recheck per message so a
        # host-profile deny added after connect stops dispatch without a restart
        # (the startup gate only blocks CONNECTING). Silently drop on deny. Only
        # a message this dispatcher acts on as /stop claims the pure-cancel
        # exemption, so a halt stays reachable on a denied channel.
        if not await inbound_permitted("teams", text=text if cmd == "stop" else ""):
            return
        logger.info(
            "Teams inbound from %s: %d chars",
            email[:3] + "***" if email else "?",
            len(text or ""),
        )

        # An Adaptive Card click is not a turn: it answers a prompt this process
        # is already awaiting. Handled before command parsing because its payload
        # carries no text to parse.
        if inbound.is_card_action:
            await self._handle_card_action(inbound)
            return

        override_mode: str | None = None
        # Resume routing runs BEFORE the intercept, and its answer is used by the
        # commands below. `/compact` and `/stop` act on the RESOLVED session, so after a
        # binding was destroyed they would compact or cancel the native Teams session
        # while the user believes they drive the resumed one; deciding here makes that
        # structural rather than a thing each handler has to remember.
        route = RoutingDecision()
        if cmd not in _RESUME_EXEMPT_COMMANDS:
            route = await self._session_resume.route(inbound.conversation_id)
            if route.refusal is not None:
                # Settle only once the refusal actually LANDED: an unsettled record owes
                # the same refusal again, which is the safe direction -- settling a
                # refusal the user never saw would route their next message into a
                # transcript they never chose. Same gate Discord's copy applies.
                if await self._reply(inbound, route.refusal):
                    await self._session_resume.settle(inbound.conversation_id, route)
                return
        if interpret_commands and not files:
            # ── Command intercept (no LLM session needed) ──
            if cmd == "sessions":
                await self._session_resume.show_picker(
                    cast("TeamsClient", self.client),
                    self._identity(inbound),
                    inbound.conversation_id,
                    inbound.service_url,
                    command_argument(text),
                    native_key=self._session_key(email),
                )
                return
            if cmd == "new":
                await self._handle_new(inbound)
                return
            if cmd == "compact":
                self._conv.clear_awaiting(email)
                await self._handle_compact(inbound, route.resumed_key)
                return
            if cmd == "help":
                await self._reply(inbound, HELP_TEXT)
                return
            if cmd == "stop":
                await self._handle_stop(inbound, route.resumed_key)
                return
            if cmd == "yolo":
                await self._handle_yolo(inbound, command_argument(text))
                return
            if cmd == "agent":
                await self._handle_agent(inbound, email, text, route.resumed_key)
                return
            if cmd == "link":
                await self._handle_link(inbound)
                return
            if cmd == "unlink":
                await self._handle_unlink(inbound)
                return
            if cmd == "dashboard":
                await self._handle_dashboard(inbound, command_argument(text))
                return
            # A /queue or /steer prefix forces that path for THIS message only.
            override_mode, payload = parse_directive(text)
            if override_mode is not None:
                if not payload:
                    # A bare directive matches neither parser. Answering with
                    # usage beats handing the literal "/queue" to the model, which
                    # would reply to it as chat text -- indistinguishable, to the
                    # user, from the feature not existing.
                    await self._reply(inbound, DIRECTIVE_USAGE)
                    return
                text = payload

        # ── Mid-turn concurrency: check the CURRENT-generation key for an
        # in-flight turn BEFORE any idle/daily rotation, then steer or queue.
        # ``route.resumed_key`` is NOT re-resolved here: re-reading it would let the
        # binding change between the decision and its use, which is the silent mis-route
        # the single-decision shape exists to prevent.
        session_key = route.resumed_key or self._session_key(email)
        if option_session_key is not None and session_key != option_session_key:
            # Re-checked here, after the one routing decision, because the
            # binding can change between the card handler's check and route().
            await self._reply(inbound, _STALE_OPTIONS_REFUSAL)
            return
        if self.sessions.is_busy(session_key):
            if option_session_key is not None:
                # A chip never enters the busy path: the queue keeps bare text and
                # its replay re-resolves the binding, and a refused enqueue re-enters
                # handle_message with commands on. Either way the label would run
                # with no check of where it came from.
                await self._reply(inbound, _BUSY_OPTIONS_REFUSAL)
                return
            if route.resumed_key is not None:
                # NOT `_handle_busy` first: that queues into THIS dispatcher's queue,
                # drained only at the tail of a TEAMS-driven turn -- so while the
                # DASHBOARD drives, a message queued there waits for a Teams turn that
                # may never come. The dashboard slot has its own steer path and queue;
                # the channel's own path is taken only when no dashboard turn is in
                # progress (see `_handle_resumed_busy`).
                await self._handle_resumed_busy(
                    inbound,
                    session_key,
                    text,
                    override_mode,
                    principal=email,
                    inbound_route=inbound_route,
                    drain=drain,
                )
                return
            # A fallback re-entry keeps this call's flags, so a drained "/new"
            # that finds the lease free again still reaches the model as text.
            await self._handle_busy(
                inbound,
                session_key,
                text,
                override_mode,
                rerun=lambda: self.handle_message(
                    inbound, interpret_commands=interpret_commands, drain=drain
                ),
            )
            return

        await self._run_admitted(
            inbound,
            email,
            text,
            inbound_route=inbound_route,
            drain=drain,
            resumed_key=route.resumed_key,
            option_session_key=option_session_key,
        )

    async def _run_admitted(
        self,
        inbound: "TeamsInbound",
        email: str,
        text: str,
        *,
        inbound_route: InboundRoute,
        drain: bool,
        resumed_key: str | None,
        option_session_key: str | None = None,
    ) -> None:
        """Fetch the attachments and run one turn for a message already admitted.

        The tail of :meth:`handle_message` once governance, the command intercept
        and the busy check have passed, and the fresh-turn step of the resumed-busy
        fallback (:meth:`_handle_resumed_busy`), which must start the turn under the
        key resolved at admission rather than re-enter ``handle_message``.
        """
        assert self.client is not None, "TeamsDispatcher.client must be set"
        # Attachments are downloaded HERE, after the governance gate, command intercept
        # and busy check, so nothing is fetched for a message that ends up queued, and
        # the frame that awaits the turn reading the temp files is the one that unlinks
        # them.
        temp_paths: list[str] = []
        images: list[str] = []
        if inbound.attachments and TEAMS_CAPABILITIES.files_inbound:
            result = await process_teams_attachments(self.client, inbound.attachments)
            temp_paths = list(result.temp_paths)
            images = list(result.image_paths)
            text = append_attachment_context(text, result)
        try:
            await self._run_turn(
                inbound,
                email,
                text,
                inbound_route=inbound_route,
                drain=drain,
                resumed_key=resumed_key,
                option_session_key=option_session_key,
                images=images,
            )
        finally:
            if temp_paths:
                # In a worker: one syscall per file on a directory that is not
                # guaranteed to be local disk.
                await asyncio.to_thread(cleanup_attachments, temp_paths)

    async def _run_turn(
        self,
        inbound: "TeamsInbound",
        email: str,
        text: str,
        *,
        inbound_route: InboundRoute,
        drain: bool,
        resumed_key: str | None = None,
        option_session_key: str | None = None,
        images: Sequence[str] = (),
    ) -> None:
        """Rotate, build the renderer, drive one turn, then drain what arrived."""
        assert self.client is not None
        conversation_id = inbound.conversation_id
        service_url = inbound.service_url
        if not text:
            # Teams attaches a rich-text body as ``text/html``, which the ingest
            # skips as a duplicate of ``text``; an activity carrying only that has
            # no prompt behind it, and an empty turn would answer a message the
            # user never wrote.
            return
        if resumed_key is None:
            # A RESUMED turn must not rotate: rotation is a property of this
            # conversation's own generation, and applying it to a dashboard session
            # would move the user off the transcript they just attached to.
            self._conv.maybe_rotate(
                email,
                time.time(),
                idle_minutes=self._live_cfg().messaging.idle_reset_minutes,
                daily_reset_hour=self._live_cfg().messaging.daily_reset_hour,
            )
        # Decided ONCE, upstream, and not re-resolved: re-reading the binding here would
        # let it change between the decision and its use.
        session_key = resumed_key or self._session_key(email)
        if option_session_key is not None and session_key != option_session_key:
            # The rotation above moved this conversation to a new generation, which
            # never asked the question the chip answers.
            await self._reply(inbound, _STALE_OPTIONS_REFUSAL)
            return
        # A resumed session keeps the agent it ran before; a pick is this
        # conversation's own.
        agent = self._resolve_agent(None if resumed_key else email)
        session_restricted = await self._session_restricted(session_key)

        # Adaptive Card approvals: the decider awaits the click and denies by
        # default on timeout, and the renderer posts the card that resolves it.
        decider = TeamsApprovalDecider(session_key=session_key)
        renderer = TeamsRenderer(
            self.client,
            conversation_id,
            service_url,
            TEAMS_CAPABILITIES,
            session_key=session_key,
            decider=decider,
        )

        # Surface a new channel session in the dashboard now rather than at the ~30s
        # reconciler. Imported lazily: dashboard boot imports channel packages.
        async def _surface_new_session() -> None:
            from kiro_crew.dashboard.channel_slots import surface_dispatcher_session

            await surface_dispatcher_session(self)

        # Mirror this conversation's dashboard tab back to Teams, unasked, using
        # the shared rule/opt-out/re-assert helper. Bounded: one whole-map write
        # on a conversation's first turn.
        self._bind_origin_mirror(session_key, inbound)

        # Only an EMPTY slot here; the turn takes the slot once it holds its session
        # (``_bind_provider``), so a message admitted mid-turn cannot steal it.
        self._active_renderers.setdefault(session_key, renderer)
        bound = False

        def _bind_provider(provider: Any) -> None:
            nonlocal bound
            bound = True
            self._active_renderers[session_key] = renderer
            self._turn_conversations.hold(session_key, renderer, inbound, provider)
            renderer.authorize_scratch_root(str(getattr(provider, "work_scratch_dir", None) or ""))

        # The turn skeleton lives once in messaging.dispatch; only the Teams pieces
        # are injected.
        try:
            await drive_turn(
                ChannelTurn(
                    start_priority=person_priority(inbound.person_origin),
                    channel_type="teams",
                    # The token ``/stop`` and the queue name this sender by.
                    owner=_entry_owner(inbound),
                    session_key=session_key,
                    inbound_route=inbound_route,
                    inbound_restricted=session_restricted,
                    # Session-directive consumer: monitor_start / autonudge_stop /
                    # ... return a marker TurnDriver decodes; apply it against THIS
                    # turn's session key (dashboard-only directives stay refused
                    # for channel sessions).
                    directive_consumer=build_directive_consumer(
                        session_key=session_key, sessions=self.sessions, dispatcher=self
                    ),
                    # The SESSION-attribution id, not ``inbound.conversation_id``
                    # (the platform id the renderer replies into), which would
                    # repoint every existing Teams session.
                    conversation_id=f"teams:{email}",
                    agent=agent,
                    user_text=text,
                    # A chip's label goes as written: no quick prompt expands from it.
                    quick_prompts=option_session_key is None,
                    renderer=renderer,
                    approval_mode=self.approval_mode,
                    decider=decider,
                    # The ONE process-wide grant, re-read per permission request so
                    # arming or expiring it takes effect on the next tool rather
                    # than after a restart. Same predicate every other channel
                    # passes -- Teams keeps no grant of its own. It does not weaken
                    # the PreToolUse gate: the sensitive-path keystone, the
                    # governance ceiling and the deny-list all run ahead of this
                    # rung in TurnDriver, so a hard DENY still wins.
                    auto_approve_session=lambda: safety_override().is_active(),
                    persist=(
                        None
                        if session_restricted
                        else lambda user_text, reply, is_new: self._persist_turn(
                            session_key, user_text, reply, is_new, agent, images
                        )
                    ),
                    notice=lambda sk, provider: self._maybe_notice(inbound, sk, provider),
                    # The runtime's own `$KIROCREW_SCRATCH`, where the agent is
                    # told to stage screenshots, admitted beside the cwd root.
                    # Only the live provider knows it, so it is bound here.
                    bind_provider=_bind_provider,
                    audit_caller=f"teams:{email}",
                    after_persist=_surface_new_session,
                ),
                sessions=self.sessions,
                ctx_builder=self.ctx_builder,
            )
        finally:
            self._turn_conversations.release(session_key, renderer)
            # An approval window the driver never awaited -- the card went out and
            # the turn then ended before the decider -- has no wait of its own to
            # close it, so it would outlive this turn with its nonce still armed
            # and authorizing a click.
            decider.discard_reservations()
            # A Trust click is granted by the decider the moment it resolves, so
            # the rest of THIS turn stops prompting. Nothing to promote here.
            #
            # A renderer that posted [OPTIONS:] chips must OUTLIVE its turn: the chips
            # are tapped after on_done, and without the renderer every tap reads as
            # stale. Bounded: one renderer per session, replaced by the next turn.
            # (An approval card resolves while the turn still waits on the decider.)
            # Identity-checked: a second message admitted before this turn acquired
            # the session publishes its own renderer under the same key.
            if (
                not renderer.has_pending_choices
                and self._active_renderers.get(session_key) is renderer
            ):
                del self._active_renderers[session_key]
            elif (
                renderer.has_pending_choices
                and not bound
                and not self.sessions.is_busy(session_key)
            ):
                # A reply that never held the session (an on_message hook answered
                # it) still owns its chips; no running turn holds the slot.
                self._active_renderers[session_key] = renderer

        # Answer anything that arrived mid-turn. Runs after the semaphore is
        # released so the drained turn can acquire it.
        if drain:
            await self._drain_queue(session_key, inbound)

    async def _handle_resumed_busy(
        self,
        inbound: "TeamsInbound",
        session_key: str,
        text: str,
        override_mode: str | None,
        *,
        principal: str = "",
        inbound_route: InboundRoute,
        drain: bool,
    ) -> None:
        """A message arrived while the RESUMED dashboard session is mid-turn.

        Same mode ladder as :meth:`_handle_busy` (the per-message override, else
        ``messaging.queue_mode``), but the destination is the dashboard slot's own
        machinery (``dashboard.channel_handoff.hand_to_resumed_slot``), never this
        dispatcher's queue: that queue drains only at the tail of a TEAMS-driven
        turn (its replay re-resolves the binding, so it runs in the resumed key),
        so an entry made while the dashboard drives would wait for a Teams turn
        that may never come. When no dashboard turn is in progress the channel's
        own busy path takes the message instead, with any fresh turn it starts
        pinned to *session_key* -- the binding ``handle_message`` resolved once --
        rather than re-entering ``handle_message``, whose fresh resolution a
        concurrent ``/unlink`` could change. Every outcome is confirmed in the
        conversation; a silent hand-off reads as a drop.

        *principal* is the Teams user admitted on inbound (the identity the turn
        keys on); it rides the entry's recipient stamp so a drop notice can be
        authorized against the roster. *inbound_route* and *drain* are what that
        pinned turn needs from the admission.
        """
        # Deferred, like every dashboard import in this module: the dispatcher is on
        # the gateway boot path and the dashboard package is not.
        from kiro_crew.dashboard.channel_handoff import (
            REFUSED_IDLE,
            REFUSED_NO_SLOT,
            hand_to_resumed_slot,
            resumed_busy_reply,
        )

        link = self._session_resume.link_for(inbound.conversation_id)
        mode = override_mode or str(self._live_cfg().messaging.queue_mode)
        outcome = await hand_to_resumed_slot(
            getattr(self._session_resume, "dashboard_state", None),
            session_key,
            text,
            mode=mode,
            # Files only: the body echo must not refuse a plain message as one whose
            # attachments cannot wait in a dashboard queue.
            has_attachments=bool(file_attachments(inbound.attachments)),
            # Where a drop notice goes if the drain later refuses a queued entry,
            # and the principal the outbound recipient check needs: this user was
            # authorized against the allow-list on inbound, and a dashboard slot's
            # session key names no Teams peer of its own.
            channel_type=link.channel_type,
            conversation_id=link.channel_id or "",
            principal=principal,
        )
        if outcome.refused:
            logger.info(
                "teams: message into busy resumed session %s refused (%s)",
                session_key,
                outcome.reason,
            )
            if outcome.reason in (REFUSED_IDLE, REFUSED_NO_SLOT):
                # No dashboard turn to join: the slot is idle or has no open tab, so
                # either the turn just ended or Teams's own turn holds the lease. The
                # channel's busy path handles both (a free lease runs a fresh turn; a
                # held one steers or queues, and the drain replays into the resumed
                # key). The fresh turn is pinned to the key resolved at admission:
                # `/unlink` is resume-exempt and activities run concurrently, so a
                # re-entry through `handle_message` could land it in the native session.
                async def _pinned_turn() -> None:
                    await self._run_admitted(
                        inbound,
                        principal,
                        text,
                        inbound_route=inbound_route,
                        drain=drain,
                        resumed_key=session_key,
                    )

                await self._handle_busy(
                    inbound, session_key, text, override_mode, rerun=_pinned_turn
                )
                return
        await self._reply(inbound, resumed_busy_reply(outcome, busy_refusal=_RESUMED_BUSY_REFUSAL))

    async def _handle_busy(
        self,
        inbound: "TeamsInbound",
        session_key: str,
        text: str,
        override_mode: str | None = None,
        *,
        rerun: "Callable[[], Awaitable[None]] | None" = None,
    ) -> None:
        """A message arrived mid-turn: steer the running turn, or queue for after.

        A mid-turn message is never dropped and the user is never asked to resend
        it -- losing it is the one outcome a queue exists to prevent. Teams can
        edit its own activities, so the held message gets the shared collapsing
        receipt bubble rather than a fire-and-forget notice.

        *rerun* is how a message that turns out not to be mid-turn after all (the
        lease freed in the window, or the queue would not take it) is run as a
        fresh turn. The default re-enters :meth:`handle_message`; a caller that
        resolved a resumed binding once passes a turn pinned to that key instead,
        because a re-entry resolves the binding afresh and a concurrent ``/unlink``
        would land the message in another session.
        """
        assert self.client is not None
        if not self.sessions.is_busy(session_key):
            # The turn finished inside the window; run it as a fresh turn rather
            # than stranding it.
            await (rerun() if rerun is not None else self.handle_message(inbound))
            return
        mode = override_mode or self._live_cfg().messaging.queue_mode
        # A FILE-bearing message is never steered: a steer carries TEXT into the
        # running turn, so the files would be dropped on the floor while the user
        # is told their message was folded in. Queue it instead -- the drained turn
        # ingests the descriptors and the picture actually arrives. Same
        # classification as the command gate: the body echo is not a file.
        if mode != "queue" and not file_attachments(inbound.attachments):
            provider = self.sessions.get_provider(session_key)
            steer = getattr(provider, "steer", None)
            # Only steer a GENUINELY live turn. ``is_busy`` stays true through
            # post-turn bookkeeping (record_success, persist, notice, audit -- all
            # await points), so without this guard a steer could reach kiro-cli for
            # a prompt that already ended and be silently swallowed, leaving the
            # user an acknowledgement with no answer.
            has_active = getattr(provider, "has_active_turn", None)
            live = has_active is None or bool(has_active())
            steered = bool(
                (live and self._turn_conversations.steers(session_key, inbound, provider))
                and getattr(provider, "supports_steer", False)
                and steer is not None
                and await steer(text)
            )
            if steered:
                # Teams has no reaction API for a bot, so unlike Telegram/Discord
                # the acknowledgement has to be a message.
                await self._reply(inbound, f"{STEER_ACK_EMOJI} Folded into the reply in progress.")
                return
        # queue mode, a /queue override, or steer unavailable.
        if not await self._enqueue_with_receipt(session_key, inbound, text):
            await (rerun() if rerun is not None else self.handle_message(inbound))
        else:
            # A turn Teams did not start ends without draining this queue.
            drain_when_free(
                channel=_CHANNEL, session_key=session_key, is_busy=self.sessions.is_busy
            )

    # ── Adaptive Card clicks ───────────────────────────────────────────────

    def _click_session_keys(self, inbound: "TeamsInbound", identity: str) -> list[str]:
        """Session keys a card posted into this conversation may be registered under.

        A click has to reach the session the TURN ran under. In a resumed conversation
        that is the bound ``dashboard:`` key -- where ``_run_turn`` registered the decider
        and the renderer -- so keying only off the native ``teams:{email}`` session misses
        both, and every Approve/Deny and every option chip reports itself stale before the
        tool denies by default on the prompt timeout.

        Both keys, not just the resolved one, because a card click is a relief activity
        that bypasses the busy check: a ``/sessions`` pick can bind this conversation while
        an earlier turn is still in flight, and that turn's cards stay registered under the
        key it started with. Both keys belong to this conversation and this identity, so
        trying them widens nothing -- the per-prompt nonce still decides.

        An option chip uses only the first key, the conversation's current target: its
        label becomes a new turn there, so a label found under the other key would run
        in a session that never asked the question.
        """
        native = self._session_key(identity)
        resumed = self._session_resume.resumed_session(inbound.conversation_id) or ""
        return [resumed, native] if resumed and resumed != native else [native]

    async def _handle_card_action(self, inbound: "TeamsInbound") -> None:
        """Resolve an Adaptive Card submit: a tool decision or an option pick.

        Every field is validated by ``parse_submit`` and then used only as a
        LOOKUP into state this process holds -- the payload never carries the
        decision's authority. An unrecognised, stale or already-answered click
        tells the user rather than failing silently, because a button that
        appears to do nothing is indistinguishable from a broken bot.
        """
        payload = parse_submit(inbound.card_value)
        if payload is None:
            logger.debug("Teams: unrecognised card submit ignored")
            return
        identity = self._identity(inbound)
        candidates = self._click_session_keys(inbound, identity)
        if payload["kc"] == KIND_APPROVAL:
            decision = payload["decision"]
            if not self._is_owner(inbound):
                # Only the owner approves a tool; anyone else's press is a Deny.
                decision = DECISION_DENY
            approved = decision in (DECISION_APPROVE, DECISION_TRUST)
            # At most one candidate can hold this (rid, nonce) pair, so trying them in
            # order resolves exactly the prompt that is waiting and no other.
            session_key = next(
                (
                    key
                    for key in candidates
                    if TeamsApprovalDecider.resolve_global(
                        key,
                        payload["rid"],
                        payload["nonce"],
                        approved=approved,
                        trust=decision == DECISION_TRUST,
                    )
                ),
                "",
            )
            resolved = bool(session_key)
            if not resolved:
                audit_outcome = "denied_stale_card"
            elif approved:
                audit_outcome = "approved"
            else:
                audit_outcome = "denied"
            sel().log_api_access(
                caller=identity or "unknown",
                operation="teams.tool_decision",
                outcome=audit_outcome,
                source="teams",
                resources=f"session={session_key or candidates[0]}",
            )
            if not resolved:
                await self._reply(
                    inbound,
                    "⌛ That prompt is no longer waiting — it was already answered "
                    "or it timed out. Send the request again if you still want it.",
                )
                return
            outcome = {
                DECISION_APPROVE: "approved",
                DECISION_TRUST: "approved · auto-approve armed",
                DECISION_DENY: "denied",
            }[decision]
            if decision == DECISION_TRUST:
                # Arm the SAME process-wide grant `/yolo on` arms, through the same
                # shared helper -- so its duration, its expiry and its SEL row are
                # identical whichever way the user asked. This is why the button
                # needs no grant store of its own. Awaited BEFORE the card is
                # settled, so the label cannot claim a grant that failed to arm.
                grant = await run_yolo_command(
                    "on",
                    source="teams_card",
                    caller=identity or "unknown",
                    caller_is_owner=self._is_owner(inbound),
                    phrasing=YOLO_PHRASING_MARKDOWN,
                )
                await self._reply(inbound, grant)
            renderer = self._active_renderers.get(session_key)
            if renderer is not None:
                await renderer.settle_prompt(payload["rid"], outcome)
            return
        if payload["kc"] == KIND_SESSION:
            # A session pick. Resolved against the list THIS process offered, so the
            # payload's index can only ever miss -- it never names a session key.
            await self._session_resume.choose(
                cast("TeamsClient", self.client),
                identity,
                inbound.conversation_id,
                inbound.service_url,
                # The card's id, not the submit's: a submit activity has its own `id`,
                # and only `replyToId` points back at the picker. The submit's id would
                # make every real press answer "expired".
                inbound.reply_to_id or inbound.activity_id,
                payload["nonce"],
                int(payload["index"]),
                native_key=self._session_key(identity),
            )
            return
        # An option chip: resolve the label from what this turn actually offered,
        # then run it as a turn that sends the label to the agent as written. Only
        # the conversation's CURRENT target is looked up, because the label turn runs
        # there: a chip posted before a `/sessions` bind or an `/unlink` is found
        # under no live renderer and reads as stale, unsettled.
        session_key = candidates[0]
        renderer = self._active_renderers.get(session_key)
        label = renderer.option_label(payload["nonce"], payload["index"]) if renderer else ""
        if not label or renderer is None:
            await self._reply(
                inbound,
                "⌛ Those choices are from an earlier reply — type your answer instead.",
            )
            return
        messaging = self._live_cfg().messaging
        if session_key == self._session_key(identity) and should_rotate_generation(
            self._conv.last_active(identity),
            time.time(),
            idle_minutes=messaging.idle_reset_minutes,
            daily_reset_hour=messaging.daily_reset_hour,
        ):
            # The turn this press starts would rotate the native conversation to a new
            # generation before it runs, and that generation never asked. Refused here,
            # before settling, with the same predicate `_run_turn`'s rotation applies and
            # without recording activity; the turn's own post-rotation check stays the
            # backstop.
            await self._reply(inbound, _STALE_OPTIONS_REFUSAL)
            return
        if self.sessions.is_busy(session_key):
            # Refused here too, before settling, so the chips stay live for a retry
            # once the turn ends; handle_message keeps the same check as a backstop.
            await self._reply(inbound, _BUSY_OPTIONS_REFUSAL)
            return
        # Replace the chips with the pick BEFORE running the turn: every other chip
        # still looks live until this lands, and the transcript otherwise never
        # records which one was chosen. This also clears the nonce, so the renderer
        # below is free to retire.
        await renderer.settle_options(label)
        self._active_renderers.pop(session_key, None)
        # interpret_commands=False, and this is a SECURITY boundary rather than a
        # nicety: the label is a string the MODEL wrote into its ``[OPTIONS:]``
        # trailer, not something the user typed. Display redaction does not strip a
        # leading "/", so with interpretation on, a model that emitted
        # ``[OPTIONS: /dashboard | cancel]`` -- by prompt injection or by accident --
        # renders a chip whose single tap mints a presigned dashboard login token,
        # and ``/yolo on`` is one chip away from conversation-wide auto-approve. A
        # chip is turn content, exactly like a drained queue payload, so it reaches
        # the model as literal text.
        await self.handle_message(
            replace(inbound, text=label, card_value=None),
            interpret_commands=False,
            option_session_key=session_key,
        )

    # ── Mid-turn queue ─────────────────────────────────────────────────────

    def _receipt_surface(self, inbound: "TeamsInbound") -> ReceiptSurface:
        """A receipt surface with this conversation's address already bound.

        Binding the address here is what keeps Teams' ``service_url`` out of the
        shared queue module, which never sees an address at all.
        """
        # cast, not assert: mypy does not carry an assert-narrowed local into the
        # nested class body below. The caller path always has a live client.
        client = cast("TeamsClient", self.client)
        conversation_id = inbound.conversation_id
        service_url = inbound.service_url

        class _Surface:
            label = "teams"
            # Both parts ``update_message`` addresses with: an activity id is one
            # conversation's on one service endpoint, so the endpoint belongs in the key
            # as much as the conversation does.
            address_key = receipt_address_key("teams", service_url, conversation_id)

            async def send_receipt(self, body: str) -> Any | None:
                try:
                    return await client.send_message(conversation_id, body, service_url)
                except TeamsSendError:
                    # No receipt bubble is better than failing the enqueue: the
                    # message is still queued and will be answered.
                    logger.debug("Teams: queue receipt send failed", exc_info=True)
                    return None

            async def edit_receipt(self, msg_id: Any, body: str) -> bool:
                return await client.update_message(conversation_id, str(msg_id), body, service_url)

        return _Surface()

    async def _enqueue_with_receipt(
        self, session_key: str, inbound: "TeamsInbound", text: str
    ) -> bool:
        """Atomically enqueue a mid-turn message and create/grow its receipt.

        Holding ``self._queue.lock`` across BOTH the enqueue and the receipt
        bookkeeping is what makes this race-free against the end-of-turn drain
        (which takes the same lock to dequeue + flip): the drain either sees this
        message queued WITH its receipt or sees neither yet, never a half state
        that would orphan a bubble. Returns False when the turn finished in the
        window, so the caller runs the message as a fresh turn instead.
        """
        async with self._queue.lock:
            # The RAW attachment descriptors ride with the entry, not downloaded
            # bytes: the drained turn re-ingests them, so a queued picture is fetched
            # once, when there is finally a turn to read it. Files only: the body echo
            # is not re-ingested and does not count against the collapse cap.
            if not self.sessions.enqueue(
                session_key,
                str(time.time()),
                text,
                force=False,
                attachments=file_attachments(inbound.attachments),
                # The sender and their chat ride with the entry too, because the
                # drain replays it and the reply reaches whoever the replayed
                # envelope names. Under ``dm_scope = "unified"`` two allow-listed
                # people share ONE session key and therefore one queue, so without
                # this a message queued by one of them during the other's turn is
                # answered into the other's chat and attributed to them.
                **_origin_kwargs(inbound),
                # Whether a PERSON sent it: the drained replay's start priority.
                **person_tag(inbound.person_origin),
            ):
                return False
            # An upload with no caption has no text; a placeholder keeps it from
            # showing as a blank line in the receipt.
            await self._queue.create_or_grow_locked(
                session_key,
                self._receipt_surface(inbound),
                text or ATTACHMENT_PLACEHOLDER,
                _entry_owner(inbound),
            )
            return True

    async def _drain_queue(self, session_key: str, inbound: "TeamsInbound | None" = None) -> None:
        """Answer everything queued during the just-finished turn.

        *inbound* is the envelope whose turn just finished, and it is OPTIONAL because
        this drain is also registered as this channel's wake target
        (``messaging/queue_drain.py``): a peer transport sharing this queue calls it
        with the session key alone, and then no envelope opened anything here. Nothing
        that addresses or attributes a replay is taken from it either way -- see
        :func:`_wake_template`.

        An entry ANOTHER transport recorded shares this queue under a unified scope and
        cannot be answered here at all: it carries no field this channel can address. It
        is set aside, and because it has already been accepted and receipted, its
        owner's drain is woken once this pump is done -- outside ``self._queue.lock``,
        since that drain takes its own lock and runs a whole turn. See
        ``messaging/queue_drain.py`` for why the cascade terminates.
        """
        # Pump, wake peers outside the queue lock but INSIDE this channel's active
        # marker, then pump again: the sequence lives in the shared module because all
        # four drains need exactly it, and a wrong order has no local symptom.
        await drain_until_quiet(
            channel=_CHANNEL,
            session_key=session_key,
            pump=lambda foreign: self._pump_queue(session_key, inbound, foreign),
        )

    async def _pump_queue(
        self,
        session_key: str,
        inbound: "TeamsInbound | None",
        foreign_channels: set[str],
    ) -> None:
        """Collapse everything one sender queued during the finished turn into ONE turn.

        Order is preserved and the texts are blank-line joined, rather than
        replaying N separate turns. The dequeue and the receipt flip run together
        under ``self._queue.lock``; the combined turn itself runs OUTSIDE it, so
        messages arriving during it open a fresh receipt and drain after.

        One combined turn gets ONE envelope, so it may only combine messages that
        SHARE one -- same sender, same chat. That is ``_QueuedOrigin.sender_key`` and
        deliberately NOT the whole origin, which also names the individual message.
        Under ``dm_scope = "unified"`` one session key, and therefore one queue, is
        shared by every allow-listed person, so a queue holding two of them is
        reachable on the live path. Anything from a different sender or chat defers
        itself and everything behind it, so FIFO stays exact and the outer loop drains
        it next as its own turn under its own envelope.

        Split out from :meth:`_drain_queue` so the peer wake runs after ONE exit point,
        though this loop returns from several places.
        """
        while True:
            texts: list[str] = []
            attachments: list[Any] = []
            # The origin this iteration answers, taken from the FIRST entry it
            # collapses rather than from *inbound*, whose turn another person may
            # have opened.
            origin: _QueuedOrigin | None = None
            # Whether a person sent any entry this turn collapses.
            person = False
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
                        "teams: session %s is held by another turn; its queue drains "
                        "once the lease is free",
                        session_key,
                    )
                    return
                remainder: list[tuple[str, str, dict]] = []
                defer_rest = False
                while True:
                    item = self.sessions.dequeue(session_key)
                    if item is None:
                        break
                    queued_files = list(item[2].get("attachments") or [])
                    item_origin = _queued_origin(item[2])
                    if item_origin is None:
                        # ANOTHER transport recorded this entry, so it is not this
                        # dispatcher's to answer -- it holds no address this channel can
                        # reach. Set aside for its own channel's drain WITHOUT
                        # ``defer_rest``: order matters within one sender's messages,
                        # which ``sender_key`` already keeps exact, while blocking this
                        # channel's own queue behind a foreign entry would strand it
                        # whenever that transport sends nothing further. Remember WHOSE
                        # it is: the entry was already accepted and receipted, so its
                        # owner is woken once this pump is done.
                        remainder.append(item)
                        foreign_channels.add(entry_channel(item[2]))
                        continue
                    if origin is None:
                        origin = item_origin
                    # One collapsed turn must not exceed the neutral ingest's own
                    # per-turn attachment cap, or the surplus files would be
                    # silently refused by the ingest instead of answered next round.
                    over_files = bool(
                        texts
                        and queued_files
                        and len(attachments) + len(queued_files) > _MAX_COLLAPSED_ATTACHMENTS
                    )
                    fits = (
                        not defer_rest
                        and len(texts) < MAX_COLLAPSE
                        and not over_files
                        # sender_key, NOT the whole origin: the origin also carries
                        # this message's own activity id, which is unique per message,
                        # so comparing all of it would make one person's own burst
                        # compare unequal and drain as N turns.
                        and item_origin.sender_key == origin.sender_key
                    )
                    if fits:
                        texts.append(item[1])
                        attachments.extend(queued_files)
                        person = person or entry_person_origin(item[2])
                    else:
                        # Once one message does not fit, defer it AND everything
                        # behind it, so the queue keeps exact FIFO order.
                        defer_rest = True
                        remainder.append(item)
                # Re-enqueue the surplus IN ORIGINAL ORDER (the queue is empty
                # now, so re-adding preserves FIFO) to drain after the next turn.
                # ``own_deferred``, not ``len(remainder)``: the remainder also holds other
                # senders' and other transports' entries, which drain in their own chats.
                own_deferred = 0
                for msg_ts, queued_text, kwargs in remainder:
                    r_origin = _queued_origin(kwargs)
                    if (
                        origin is not None
                        and r_origin is not None
                        and r_origin.sender_key == origin.sender_key
                    ):
                        own_deferred += 1
                    self.sessions.enqueue(session_key, msg_ts, queued_text, force=True, **kwargs)
                if not texts or origin is None:
                    return
                combined = "\n\n".join(t for t in texts if t)
                replay = replace(
                    # The envelope this replay is built ON is either the finished turn's
                    # inbound or, when a peer channel woke this drain, a bare template:
                    # every field below overrides whatever it carried for addressing and
                    # attribution, so the two differ only in the fields a replay does
                    # not read.
                    inbound if inbound is not None else _wake_template(origin),
                    text=combined,
                    attachments=attachments,
                    conversation_id=origin.conversation_id,
                    service_url=origin.service_url,
                    resolved_identity=origin.resolved_identity,
                    user_email=origin.user_email,
                    aad_object_id=origin.aad_object_id,
                    activity_id=origin.activity_id,
                    # The queued entries' own flag, never the opener's: the finished
                    # turn can have been opened by a gateway-built wake, and a wake
                    # can itself have been queued (kiro_crew.start_priority).
                    person_origin=person,
                )
                # The receipt too: its bubble was posted into the chat of whoever
                # queued first, so editing it under the opener's address reaches a
                # different chat, where that activity id does not exist.
                await self._queue.flip_answering_locked(
                    session_key,
                    self._receipt_surface(replay),
                    [t or ATTACHMENT_PLACEHOLDER for t in texts],
                    own_deferred,
                    # WHOSE messages this turn answers, through the same helper the
                    # producer tagged them with: a group conversation shares one bubble
                    # between members, so a drain answering one of them must leave the
                    # other's lines -- and their entry -- alone.
                    owner=_entry_owner(replay),
                )
            # Drained payloads are turn content, so command interpretation is off:
            # a queued "/new" must reach the model as text, not execute on drain.
            # drain=False keeps the pump in THIS loop instead of nesting a drain
            # inside the replayed turn.
            await self.handle_message(replay, interpret_commands=False, drain=False)
            # Loop rather than return: messages that arrived DURING the combined turn,
            # and ones deferred as another sender's, join this FIFO pump. The only exit
            # is the empty-queue check above, and every iteration drains at least one.

    # ── /stop ──────────────────────────────────────────────────────────────

    async def _handle_stop(self, inbound: "TeamsInbound", resumed_key: str | None = None) -> None:
        """Hard cancel: abort the in-flight turn and clear THIS caller's queued messages.

        ``resumed_key`` is the session the ROUTING decision resolved, and it has to be
        threaded in rather than recomputed: a resumed conversation's turns run under the
        dashboard key, so recomputing the native key here cancels a session the user is
        not looking at and leaves the one they are watching running.

        The cooperative-cancel contract, the lock ordering across ``clear_queue``
        and the receipt finalize, and both replies live once in
        ``messaging.commands``; only the address-bound receipt surface is ours.

        The owner token comes from this inbound, recorded the same way their queued
        entries were, so the clear matches their entries and no one else's: under
        ``dm_scope = "unified"`` this queue also holds other people's messages, and on
        another transport too.
        """
        await stop_running_turn(
            self.sessions,
            resumed_key or self._session_key(self._identity(inbound)),
            queue=self._queue,
            surface=self._receipt_surface(inbound),
            owner=_entry_owner(inbound),
            deliver=lambda text: self._reply(inbound, text),
        )

    # ── /yolo (this conversation's auto-approve grant) ─────────────────────

    async def _handle_yolo(self, inbound: "TeamsInbound", arg: str) -> None:
        """Report or change the process-wide auto-approve grant.

        The SAME grant the dashboard toggle drives, through the shared
        ``run_yolo_command`` -- exactly like Telegram, Webex, WeCom, iLink and
        iMessage. Teams keeps NO grant of its own, deliberately: a channel-local
        trusted-session store would be a second grant with its own lifetime, its own
        audit trail and its own way to disagree with the dashboard about whether
        auto-approve is on, and "is YOLO on?" must have one answer.

        The card's "Trust session" button arms this same grant, so the button and the
        command cannot diverge either.

        It does not weaken the PreToolUse gate: the sensitive-path keystone, the
        governance ceiling and the deny-list all run ahead of the auto-approve ladder
        in ``TurnDriver``, so a hard DENY still wins. Expiry, renewal and the SEL row
        all belong to the shared helper.
        """
        identity = self._identity(inbound)
        reply = await run_yolo_command(
            arg,
            source="teams",
            caller=identity or "unknown",
            caller_is_owner=self._is_owner(inbound),
            phrasing=YOLO_PHRASING_MARKDOWN,
        )
        await self._reply(inbound, reply)

    # ── /dashboard (presigned login link) ──────────────────────────────────

    async def _handle_dashboard(self, inbound: "TeamsInbound", arg: str) -> None:
        """Mint and send a presigned dashboard login link.

        Teams is personal-scope only, so unlike Telegram there is no group case to
        refuse: every authorized conversation here is already a 1:1 with an
        allow-listed user. The link is still a CREDENTIAL, so issuance is audited
        either way.

        ``generate_token`` is called directly rather than through a shell, and the
        TTL parse comes from the shared helper so ``/dashboard 2h`` and Telegram's
        ``/kirocrew dashboard 2h`` cannot disagree about durations.
        """
        # Imported here, not at module scope: `messaging` must not import
        # `dashboard`, and this keeps the dashboard token module off the Teams
        # import path until a user actually asks for a link.
        from kiro_crew.dashboard.token_auth import (
            MAX_SESSION_TTL_SECS,
            generate_token,
            owner_mint_extra,
            parse_duration,
        )
        from kiro_crew.dashboard.urls import dashboard_origin, parse_dashboard_url

        identity = self._identity(inbound)
        ttl_secs = min(
            parse_dashboard_ttl(arg, parse_duration=parse_duration), MAX_SESSION_TTL_SECS
        )
        try:
            # The owner's own link carries the owner's dashboard session, as the
            # owner's Slack link does: the sender must be the identity the owner
            # named as theirs (``teams.owner_id``, the KIROCREW_OWNER_ID of this
            # channel), read live so a removed owner stops at once, and compared
            # case-insensitively as the allow-list is, against both forms the
            # activity attests (email and AAD object id): the allow-list may have
            # admitted the sender on the other one. Being the only allow-listed
            # identity is NOT that proof. The subject is the one the dashboard's
            # owner gate admits (its owner id, else ``local-app``), so the link
            # needs the dashboard attached. Every other link stays under the
            # sender's own identity, which the owner's chat refuses.
            owner_id = self._live_cfg().teams.owner_id
            owner = owner_id.strip().lower() if isinstance(owner_id, str) else ""
            attested = {f.lower() for f in (inbound.user_email, inbound.aad_object_id) if f}
            state = getattr(self, "dashboard_state", None)
            if state is not None and owner and owner in attested:
                from kiro_crew.shared_crew.owner import DEFAULT_OWNER_SUBJECT

                subject = str(getattr(state, "owner_id", "") or "") or DEFAULT_OWNER_SUBJECT
                token = generate_token(subject, ttl_seconds=ttl_secs, extra=owner_mint_extra())
            else:
                token = generate_token(identity or "teams", ttl_seconds=ttl_secs)
            origin = dashboard_origin(self.cfg.dashboard.url)
            if not origin:
                # No configured dashboard.url: fall back to the local port, which
                # parse_dashboard_url resolves with the KIROCREW_PORT override.
                _, port = parse_dashboard_url(self.cfg.dashboard.url)
                origin = f"http://localhost:{port}"
            sel().log_api_access(
                caller=identity or "unknown",
                operation="teams.dashboard_token",
                outcome="ok",
                source="teams",
                resources=f"ttl={ttl_secs}",
            )
            await self._reply(
                inbound,
                f"🔗 Dashboard link (valid {format_ttl(ttl_secs)}):\n{origin}/?token={token}",
            )
        except Exception as exc:
            logger.warning("Teams /dashboard: token generation failed", exc_info=True)
            try:
                sel().log_api_access(
                    caller=identity or "unknown",
                    operation="teams.dashboard_token",
                    outcome="error",
                    source="teams",
                    resources=f"ttl={ttl_secs}",
                )
            except Exception:
                # The audit trail must never turn a user-facing failure reply into
                # a crash; the warning above already captured the cause.
                pass
            await self._reply(inbound, f"⚠️ Could not generate a dashboard link: {exc}")

    # ── /link, /unlink (dashboard mirror) ──────────────────────────────────

    def _origin_mirror_link(self, inbound: "TeamsInbound") -> ChannelLink:
        """The mirror location for the conversation this session is read in.

        One definition shared by the automatic bind, ``/link`` and ``/unlink``: an
        unlink matches an occupied location by VALUE, so a second spelling of
        "this conversation" would let the release miss the binding the bind wrote.
        """
        return ChannelLink("teams", channel_id=inbound.conversation_id, thread_id=None)

    def _bind_origin_mirror(self, session_key: str, inbound: "TeamsInbound") -> None:
        """Mirror this conversation's dashboard tab back to Teams, unasked.

        The rule, the re-assert and the opt-out live in the shared
        :func:`~kiro_crew.messaging.link.bind_origin_mirror`; this only supplies
        Teams' spelling of "this conversation".
        """
        bind_origin_mirror(
            self.sessions, key=session_key, location=self._origin_mirror_link(inbound)
        )

    async def _handle_link(self, inbound: "TeamsInbound") -> None:
        """Re-enable mirroring of this conversation's dashboard tab back here.

        Mirroring is automatic, so this withdraws a previous ``/unlink`` rather
        than being the only way to turn it on. The rebind sequence, its
        single-write batching and the reply live once in
        :func:`~kiro_crew.messaging.link.rebind_conversation_location`, the
        counterpart of the ``release_conversation_location`` that ``/unlink``
        already used; only Teams' spelling of "this conversation" is ours.
        """
        reply = rebind_conversation_location(
            self.sessions,
            key=self._session_key(self._identity(inbound)),
            location=self._origin_mirror_link(inbound),
            unlink_command="`/unlink`",
        )
        await self._reply(inbound, reply)

    async def _handle_unlink(self, inbound: "TeamsInbound") -> None:
        """Stop mirroring dashboard replies into this conversation.

        The opt-out is persisted BEFORE the release: mirroring is re-asserted on
        every inbound turn, so a release alone would be undone by the user's next
        message.
        """
        # A RESUMED session is released first, and its failure stops the command: a
        # cleared owner whose flush then failed would run natively in silence until the
        # persisted binding revives on restart, splitting one conversation's history in
        # two. Reporting the failure and changing nothing is the only honest outcome.
        try:
            left_resumed = await self._session_resume.leave_resumed_session(inbound.conversation_id)
        except ResumeReleaseError:
            await self._reply(inbound, _RELEASE_FAILURE)
            return
        key = self._session_key(self._identity(inbound))
        with self.sessions.batched_save():
            self.sessions.set_mirror_opt_out(key, True)
            reply, _swept = release_conversation_location(
                self.sessions,
                key=key,
                location=self._origin_mirror_link(inbound),
                channel="teams",
            )
        if left_resumed is not None:
            reply = f"{reply}\nAlso left the resumed dashboard session."
        await self._reply(inbound, reply)

    # ── /new ───────────────────────────────────────────────────────────────

    async def _handle_new(self, inbound: "TeamsInbound") -> None:
        """Start a fresh conversation, dropping anything still queued.

        Clearing the queue is part of "fresh": a burst held against the previous
        generation would otherwise drain into the new session as if the user had
        just typed it.
        """
        identity = self._identity(inbound)
        # Same ordering and the same refusal as `/unlink`, for the same reason.
        try:
            left_resumed = await self._session_resume.leave_resumed_session(inbound.conversation_id)
        except ResumeReleaseError:
            await self._reply(inbound, _RELEASE_FAILURE)
            return
        session_key = self._session_key(identity)
        async with self._queue.lock:
            self.sessions.clear_queue(session_key)
            await self._queue.finish_cancelled_locked(session_key, self._receipt_surface(inbound))
        self._conv.bump_gen(identity)
        new_session_key = self._session_key(identity)
        saved = await reserve_new_generation(
            self.sessions,
            new_session_key,
            channel_type="Teams",
        )
        # Retire the OLD generation's renderer here: it is keyed by the pre-bump
        # session key, so nothing else pops it and it would hold its answer buffer for
        # the process lifetime. Its chips are unreachable once `/new` cleared the session.
        self._active_renderers.pop(session_key, None)
        message = "✅ Started a fresh conversation."
        if left_resumed is not None:
            message = "✅ Started a fresh conversation — left the resumed dashboard session."
        if not saved:
            message += "\n⚠️ The new conversation could not be saved for restart."
        await self._reply(inbound, message)

    # ── Helpers ────────────────────────────────────────────────────────────

    def _configured_agent(self, identity: str | None = None) -> str:
        """The agent *identity*'s current conversation runs with no ``/agent`` pick."""
        return self.agent or self._default_agent.for_route(
            self._conv, identity, self.cfg, self._live_cfg
        )

    def _resolve_agent(self, identity: str | None = None) -> str:
        """The agent *identity*'s conversation runs: its ``/agent`` pick, else the default."""
        configured = self._configured_agent(identity)
        return self._agent_picks.resolve(identity, configured)

    async def _handle_agent(
        self, inbound: "TeamsInbound", email: str, text: str, resumed_key: str | None
    ) -> None:
        """Show the agent, or switch it with ``/agent <name>``.

        Refused while this conversation continues a dashboard session: that
        session's agent is the dashboard's to change.
        """
        if resumed_key is not None:
            await self._reply(
                inbound,
                "ℹ️ This conversation continues a dashboard session, so its agent "
                "is changed from the dashboard. Send `/new` to start one here.",
            )
            return
        await self._reply(
            inbound,
            await handle_channel_agent_command(
                self._agent_picks,
                email,
                command_argument(text),
                conv=self._conv,
                configured=self._configured_agent(),
                running_default=self._configured_agent(email),
                sessions=self.sessions,
                session_key=lambda: self._session_key(email),
            ),
        )

    @staticmethod
    def _identity(inbound: "TeamsInbound") -> str:
        """The sender identity a session is keyed on.

        ``resolved_identity`` is which of the two forms the ALLOW-LIST authorized, decided
        once at the transport's gate. Re-deriving it here from a fixed preference order is
        what let the gate admit a user on their AAD object id and this key their session on
        their UPN -- a session nobody authorized, and one owner-only ``/sessions`` refused.
        The fallback covers an inbound built outside ``receive`` and is the same answer
        whenever only one form is present.
        """
        return inbound.resolved_identity or inbound.user_email or inbound.aad_object_id

    def _is_owner(self, inbound: "TeamsInbound") -> bool:
        """Whether the sender may change YOLO and answer approval prompts here.

        ``teams.owner_id`` when it is set, else the only allow-listed identity
        (:func:`is_channel_owner`), matched on either form Teams attests. Read live.
        """
        return is_channel_owner(
            (inbound.resolved_identity, inbound.user_email, inbound.aad_object_id),
            owner=getattr(self._live_cfg().teams, "owner_id", ""),
            allowed=self._allowed_emails,
        )

    async def _reply(self, inbound: "TeamsInbound", body: str) -> bool:
        """Send a command/notice reply into the inbound conversation; did it land?

        Command acknowledgements are cosmetic relative to the command's effect --
        a ``/stop`` that cancelled the turn but could not post "Stopped." still
        stopped it -- so a failed reply is logged rather than raised, and most
        callers ignore the result. It is returned rather than swallowed because a
        notice that GATES a durable state change is not cosmetic: settling a resume
        refusal the user never received routes their next message into a transcript
        they did not choose.
        """
        assert self.client is not None
        try:
            await self.client.send_message(inbound.conversation_id, body, inbound.service_url)
            return True
        except TeamsSendError:
            logger.warning("Teams: command reply delivery failed", exc_info=True)
            return False

    def _session_key(self, email: str) -> str:
        gen = self._conv.current_gen(email)
        return build_dm_session_key(
            "teams",
            self._resolve_agent(email),
            email,
            gen=gen,
            dm_scope=str(self.cfg.messaging.dm_scope),
        )

    def _seed_gen(self, email: str) -> int:
        return seed_generation(
            self.sessions,
            channel="teams",
            agent=self._resolve_agent(email),
            user_id=email,
            dm_scope=str(self.cfg.messaging.dm_scope),
        )

    async def _session_restricted(self, session_key: str) -> bool:
        """True when the resolved Teams session must leave no durable trace."""
        from kiro_crew.dashboard.handlers._shared import _probe_persisted_session

        return await session_is_restricted(
            getattr(self._session_resume, "dashboard_state", None),
            session_key,
            persisted_probe=_probe_persisted_session,
            unknown_denies=False,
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
            title = title or "Teams"
            self.conv_log.set_title(session_key, title)

    async def _maybe_notice(self, inbound: "TeamsInbound", session_key: str, provider: Any) -> None:
        """Context-length handling, surfaced as a separate message post-turn.

        Soft threshold nudges the user to /compact or /new; hard threshold
        forces a compaction so the window never overflows.
        """
        assert self.client is not None
        email = self._identity(inbound)
        pct = self.sessions.check_context_usage(session_key, provider)
        soft, hard = self._thresholds()
        if recycle_backend(provider):
            # Crew restarts this backend's session at the threshold; warn once
            # before it, offering a fresh start instead of a compaction.
            if recycle_warning_should_send(self.sessions, self._conv, email, session_key, pct):
                await self._reply(inbound, context_recycle_warning("`/new`"))
            return
        if pct >= soft:
            # Capability gate: this backend compacts on its own, so there is no forced
            # compaction to run and the /compact advice cannot work.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                logger.debug("Teams: context notice skipped — %s compacts itself", unsupported)
                return
        if pct >= hard:
            self._conv.clear_awaiting(email)
            try:
                await start_compaction(provider)
                # A failed or timed-out compaction is a RETURNED result, not an
                # exception, so the notice is posted only for a completed one.
                cr = await provider.wait_for_compaction(
                    timeout=self.sessions.compact_wait_budget_secs()
                )
                if cr["type"] == "completed":
                    await self._reply(
                        inbound,
                        "🗜️ Context was near its limit, so it was compacted automatically.",
                    )
                else:
                    logger.warning("Teams hard-threshold compaction reported %s", cr["type"])
            except Exception:
                logger.debug("Teams hard-threshold compaction failed", exc_info=True)
        elif pct >= soft and not self._conv.is_awaiting(email):
            self._conv.set_awaiting(email)
            await self._reply(
                inbound,
                "⚠️ This conversation's context is getting long — reply `/compact` "
                "to compress it, or `/new` to start fresh.",
            )

    async def _handle_compact(
        self, inbound: "TeamsInbound", resumed_key: str | None = None
    ) -> None:
        """In-place ACP ``/compact`` on the session this conversation is DRIVING.

        ``resumed_key`` for the same reason ``/stop`` takes it: compacting the native
        session while the user drives a resumed one compresses a context they are not
        using and leaves the one they are.
        """
        assert self.client is not None
        session_key = resumed_key or self._session_key(self._identity(inbound))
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
            # Capability gate, mirroring the dashboard's compact gate: a
            # backend that cannot serve a manual /compact treats the prompt as
            # ordinary text and never answers, so dispatching would strand the
            # unbounded wait below. Informational, never an error.
            unsupported = compact_unsupported_backend(provider)
            if unsupported:
                await self._reply(inbound, compact_unsupported_reply(unsupported))
                return
            await start_compaction(provider)
            # Failure and timeout come back as the result's ``type``, not as an
            # exception, so the receipt is read off it rather than assumed.
            cr = await provider.wait_for_compaction(
                timeout=self.sessions.compact_wait_budget_secs()
            )
            if cr["type"] == "completed":
                await self._reply(inbound, "🗜️ Context compacted.")
            elif cr["type"] == "failed":
                await self._reply(inbound, "⚠️ Compaction failed — please try again.")
            else:
                await self._reply(inbound, "⚠️ Compaction timed out.")
        except Exception:
            logger.exception("Teams /compact failed for %s", session_key)
            await self._reply(inbound, "⚠️ Compaction failed — please try again.")
        finally:
            self.sessions.release(session_key)
