"""Layer 1 -- the ``MessagingTransport`` contract and value objects.

Depends only on the standard library (and ``redaction_seams``, a stdlib-only leaf)
so the package stays channel-neutral and cycle-free.
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew import redaction_seams

if TYPE_CHECKING:
    from kiro_crew.messaging.outbound_files import ExtractLimits, OutboundFile

#: The ``configured_targets()`` prefix every transport gives a DIRECT (1:1)
#: conversation: ``user:<identity>``. A ``thread:`` or room target is a different
#: audience and is never the owner's DM. Spelled once, here, because two readers
#: infer "the owner" from it (:func:`sole_direct_target`'s callers) and a second
#: spelling would let them disagree about which targets are direct at all.
DM_TARGET_PREFIX = "user:"


@dataclass(frozen=True)
class ConfiguredChannelTarget:
    """A user-configured destination exposed to the dashboard.

    ``learned`` marks a destination the transport added from inbound traffic rather
    than from anything the user configured (a WeCom peer who messaged the bot under
    ``wecom.allow_all_users``). It may still be offered and sent to, but it never
    names the channel's owner: :func:`sole_direct_target` skips it.
    """

    target_id: str
    label: str
    available: bool = True
    unavailable_reason: str = ""
    learned: bool = False

    def to_dict(self, channel_type: str) -> dict[str, Any]:
        return {
            "channel_type": channel_type,
            "target_id": self.target_id,
            "label": self.label,
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
        }


def sole_direct_target(targets: Iterable[Any]) -> str:
    """The ONE configured direct target id among *targets*, if available, or ``""``.

    The single rule by which a channel INFERS its owner, for a channel with no
    owner field the way Slack's ``owner_id`` is one (a channel that has one names
    its owner through :func:`owner_direct_target`). An allow-list is a list of
    people permitted to talk to the agent rather than a claim that any of them is
    the operator — so an owner can only be inferred, and this refuses to infer one
    from an ambiguous list: a target is returned only when the channel advertises
    exactly one ``user:`` target and that target is available. An unavailable
    target still counts: WeCom and Teams reach only someone who has written to
    the bot, so skipping a configured person who has not would name the other
    one the owner. Thread or room targets (a wider audience than a DM) and
    ``learned`` targets (someone who merely messaged the bot) are not counted.

    Shared by the proactive owner DM (``send_message``'s channel ``session``) and
    by session control's owner-DM audience predicate, so the two cannot disagree
    about who the owner of a channel is. Reads only the neutral target shape, so a
    caller may hand it a transport's live ``configured_targets()`` list or any
    duck-typed equivalent.
    """
    direct = [
        target
        for target in targets
        if str(getattr(target, "target_id", "") or "").startswith(DM_TARGET_PREFIX)
        and not getattr(target, "learned", False)
    ]
    if len(direct) != 1 or not getattr(direct[0], "available", False):
        return ""
    return str(getattr(direct[0], "target_id", "") or "")


def explicit_owner(transport: Any) -> str | None:
    """*transport*'s ``explicit_owner_target()``, or ``None`` when it has no owner setting.

    ``None`` for a transport without the hook or one answering anything but a
    string, so a reader treats it as a channel with no owner setting.
    """
    hook = getattr(transport, "explicit_owner_target", None)
    named = hook() if callable(hook) else None
    return named if isinstance(named, str) else None


def owner_direct_target(transport: Any, targets: Iterable[Any]) -> str:
    """The direct target *transport* names as its owner among *targets*, or ``""``.

    The owner rule every reader applies to a channel: an explicit owner setting
    (``transport.explicit_owner_target()``) wins when the channel has one, and
    only as one of *targets*' configured, available direct targets. With no
    setting the owner is inferred by :func:`sole_direct_target`, unchanged. A
    transport without the hook, or one answering anything but a string, has no
    setting.
    """
    targets = list(targets)
    named = explicit_owner(transport)
    if named is None:
        return sole_direct_target(targets)
    for target in targets:
        if (
            named
            and str(getattr(target, "target_id", "") or "") == named
            and named.startswith(DM_TARGET_PREFIX)
            and not getattr(target, "learned", False)
            and getattr(target, "available", False)
        ):
            return named
    return ""


@dataclass
class TransportCapabilities:
    """What a messaging channel can do.

    HONESTY CONTRACT. A declaration here is a claim other code is entitled to
    trust, so every field carries its real enforcement status below and
    ``test/test_capability_ledger.py`` forces any new field to be classified.
    History: several flags drifted into being false (a channel declaring
    ``threads=False`` while threading end to end; a ``max_buttons`` cap no
    renderer applied; docstrings describing gates that did not exist). Declare
    what the CODE does today — not the platform ceiling, and not intent.

    ENFORCED (something behaves differently when the value changes):

    * ``max_message_chars`` — the cross-surface mirror leg chunks on it
      (``dashboard/chat_runner.py``) and five renderers size their own chunks
      from it. This is a CHARACTER count.
    * ``max_message_bytes`` — the same limit measured in UTF-8 BYTES, for a
      platform whose cap is bytes (Webex: 7439). ``0`` means "not byte-capped".
      A char count cannot express a byte cap safely: the only sound char value is
      the byte budget divided by four (the worst case), which fragments every
      ASCII reply into quarters. So a byte-capped transport declares BOTH — the
      char value stays as the safe floor for a caller that can only count chars,
      and this is what a caller that can measure bytes uses instead.
    * ``supports_proactive_send`` — gates mirror-link creation (HTTP 400) and
      the outbound mirror leg (skipped).
    * ``supports_session_resume`` — gates whether connecting a channel from the
      dashboard marks the binding as an INBOUND resume target
      (``accepts_inbound``), and therefore whether the slot row reports
      ``direction: both``. Only a transport whose inbound path actually resolves
      the mirror binding may declare it: Discord and Telegram both resolve the
      conversation through their channel-specific session-resume adapters. The
      remaining transports derive a session key from the route alone and never
      consult the binding. Declaring it where it is not honoured makes the
      dashboard promise a two-way link whose replies silently start a separate
      session — which is exactly what this flag exists to prevent. The dashboard
      then calls ``may_resume_from`` on the resolved target, so a capable transport
      may still narrow inbound ownership per conversation. Slack is out of scope
      here: it routes inbound through its own ``_thread_to_session`` index and
      never sets the marker.

    * ``max_buttons`` — TOTAL interactive choices a renderer may present for
      one ``[OPTIONS:]`` trailer (not a per-row layout number — row packing
      stays channel-internal). Widget-capable renderers route the parsed
      list through ``messaging.renderer.apply_options_cap``, which keeps the
      first N for the widget and degrades the remainder to a numbered text
      list in the body. Channels declaring 0 render no widget and route the
      WHOLE list through ``messaging.renderer.render_options_as_text``, which is
      the same helper with zero widget slots, so every choice arrives as a
      numbered line rather than being deleted with the trailer. WhatsApp is the
      one zero-widget channel that does NOT do this: its renderer strips a
      complete trailer (``whatsapp/turn_renderer.py::_strip_options``) and the
      choices are lost. Do not read a 0 here as a promise that the list survives
      -- ``test_options_cap_contract.py`` drives the four channels that honour it,
      and WhatsApp is deliberately absent from that set.

    * ``rich_blocks`` — gates whether a renderer attaches a native widget at
      all. Webex reads it before building an Adaptive Card, for both the
      tool-approval prompt (``on_prompt_choice``) and an ``[OPTIONS:]`` trailer
      (``_options_card``). A channel declaring ``False`` keeps the numbered-text
      and typed-reply forms, which work everywhere — so the flag decides whether
      a widget APPEARS, never whether the user can answer.

    * ``mention_grammars`` — whether the platform parses a broadcast-mention
      grammar (``@everyone``, Slack's ``<!channel>``) in a message body.
      ``messaging.renderer.display_safe_for`` reads it at the channel-NEUTRAL
      proactive sinks and applies the zero-width-space defang only where one
      exists. Default True, because the failure directions are asymmetric: a
      needless defang mangles text cosmetically, a missing one lets a
      prompt-injected ``@everyone`` mass-notify. Webex declares False — it has no
      broadcast grammar and its allow-list IS email addresses, so the defang makes
      every address the agent prints uncopyable.

    * ``files_outbound`` — gates whether a renderer pulls local image
      references out of a sealed segment and uploads them. Discord's renderer
      reads it before running ``messaging.outbound_files`` extraction, so a
      channel declaring ``False`` keeps printing the markdown path (the honest
      degradation) instead of silently dropping the picture. Split from
      ``files_inbound`` because one boolean was undecidable: the two directions
      land per channel and in different changes.

    * ``table_mode`` — the per-target table presentation policy: ``off`` /
      ``cards`` / ``grid`` / ``native`` / ``auto``. Renderers read this field
      at the outbound boundary, so the same canonical turn may stay native on
      one target and become cards on another. ``off`` is the conservative
      default: a transport opts in only when its renderer applies the shared
      table transform or already owns an equivalent conversion.

    * ``native_tables`` — whether the target renders a GFM pipe table AS a
      table. ``messaging.tables.resolve_table_policy`` checks it, so
      ``table_mode=native`` passes through only where the capability is true
      and safely becomes cards otherwise. Claiming native support wrongly ships
      literal pipes, which is the output the conversion exists to prevent.
      Slack is deliberately false — it renders no table, and its own flattening
      in ``slack/format.py`` predates this.

    ASPIRATIONAL (declared, honest, but nothing reads them yet — the
    capability-gated interface work will consume them; do NOT write code that
    assumes they are enforced):

    * ``streaming``, ``edit``, ``reactions``, ``threads``
    * ``files_inbound`` — the transport ingests user attachments into the turn.

    Defaults are deliberately conservative (the WhatsApp-like floor) so a
    transport that forgets to declare a capability degrades safely rather
    than over-promising.
    """

    # feature flags
    streaming: bool = False
    edit: bool = False
    reactions: bool = False
    files_inbound: bool = False
    files_outbound: bool = False
    rich_blocks: bool = False
    threads: bool = False
    # Per-target table presentation. Renderers that opt into the shared table
    # transform read this value; ``off`` keeps every pre-existing channel byte
    # unchanged until its transport declares an intentional mode.
    table_mode: str = "off"
    # Native rich-table support. Default False because over-claiming it leaks
    # literal pipes on platforms that cannot render a GFM table.
    native_tables: bool = False
    # parameters (channels differ widely -- NOT booleans)
    max_message_chars: int = 4096  # CHARS. Slack path caps 3900, Telegram 4000, Discord 1900
    max_message_bytes: int = 0  # UTF-8 BYTES; 0 = the platform is not byte-capped
    max_buttons: int = 3  # TOTAL interactive choices per prompt (WhatsApp reply buttons = 3)
    # send-policy
    supports_proactive_send: bool = True  # WhatsApp: False outside the 24h window
    # inbound-routing policy. Default False: a transport that forgets to declare
    # it gets an outbound-only binding, which is merely less capable — declaring
    # it wrongly would promise a two-way link that silently drops replies.
    supports_session_resume: bool = False
    # Whether ``send_message`` returns a real message id. Most platforms answer a
    # send with one, so a caller can read an EMPTY id as "refused or exhausted" and
    # not mistake a dropped message for a delivered one. WeCom's proactive command
    # and Feishu's reply return no id at all, and iMessage's bridge reports one only
    # best-effort, so for them an empty string is the SUCCESS value and failure
    # raises — and a caller applying the empty-id test there reports a delivered
    # message as lost, which for a cron result means the dedup hash never advances
    # and the same result repeats.
    # Default True because that is the majority contract and the conservative
    # direction: a transport that forgets to declare it is read strictly, which
    # over-reports failure rather than inventing success.
    returns_message_id: bool = True
    # Whether the platform parses a BROADCAST-MENTION grammar in a message body
    # (``@everyone``, Slack's ``<!channel>``). Read by
    # ``messaging.renderer.display_safe_for`` to decide whether untrusted text
    # needs the zero-width-space defang.
    #
    # Default True because the two failure directions are not symmetric:
    # defanging a platform that needs none inserts a ZWSP that cosmetically
    # mangles text, while NOT defanging one that does lets a prompt-injected
    # ``@everyone`` mass-notify. So a transport that forgets to declare it is
    # over-defanged, never under-defanged. Declare False only with the reason,
    # because the cost is real: Webex has no broadcast grammar AND its allow-list
    # IS email addresses, so the defang corrupts every address the agent prints.
    mention_grammars: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "streaming": self.streaming,
            "edit": self.edit,
            "reactions": self.reactions,
            "files_inbound": self.files_inbound,
            "files_outbound": self.files_outbound,
            "rich_blocks": self.rich_blocks,
            "threads": self.threads,
            "table_mode": self.table_mode,
            "native_tables": self.native_tables,
            "max_message_chars": self.max_message_chars,
            "max_message_bytes": self.max_message_bytes,
            "max_buttons": self.max_buttons,
            "supports_proactive_send": self.supports_proactive_send,
            "supports_session_resume": self.supports_session_resume,
            "returns_message_id": self.returns_message_id,
            "mention_grammars": self.mention_grammars,
        }


def delivery_confirmed(capabilities: TransportCapabilities, message_id: str) -> bool:
    """Whether a ``send_message`` that did not raise actually delivered.

    Two conventions exist and a caller cannot assume either. Most transports report
    a refused or exhausted send by returning an EMPTY message id rather than raising
    (``send_message`` ends in ``str(mid or "")``), so there "no exception" is not
    delivery, and treating it as delivery is a silent loss with consequences
    downstream: cron stands its Slack fallback down and advances its dedup hash on a
    confirmed delivery, so one false success loses the result on every surface at
    once. WeCom's proactive command and Feishu's reply carry no id at all, and
    iMessage's bridge reports one only best-effort, so for them the empty string is
    the SUCCESS value and failure raises -- and applying the empty-id test there
    turns every delivered cron result into a reported loss whose dedup hash never
    advances, repeating the same result on every tick.

    ``returns_message_id`` is each transport's own answer about which one it follows.
    This function exists so the three proactive-send call sites ask it the same way:
    the rationale above was written out at each of them, and the version that
    forgot the second convention was the version that shipped.
    """
    return bool(message_id) or not capabilities.returns_message_id


@dataclass
class InboundMessage:
    """A normalized inbound message, channel-agnostic."""

    channel_type: str  # "slack" | "telegram" | "discord" | "whatsapp" | ...
    user_id: str
    conversation_id: str
    text: str
    thread_id: str | None = None
    attachments: list[Any] = field(default_factory=list)
    is_mention: bool = False
    # Set by a transport's ``receive`` on a message a person sent; a message the
    # gateway built itself (a nudge or monitor wake) leaves it False. The channel
    # dispatchers start a person's turn FOREGROUND from it (kiro_crew.start_priority).
    person_origin: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel_type": self.channel_type,
            "user_id": self.user_id,
            "conversation_id": self.conversation_id,
            "text": self.text,
            "thread_id": self.thread_id,
            "attachments": list(self.attachments),
            "is_mention": self.is_mention,
        }


#: The outbound methods of :class:`MessagingTransport` a subclass's posts go through.
_CHANNEL_SENDS = ("send_message", "send_markdown", "send_outbound_image")
_CHANNEL_SEND_MARK = "_kirocrew_channel_send"


class MessagingTransport(ABC):
    """Channel-neutral inbound/outbound contract for a messaging channel.

    A new channel = implement this interface + an inbound adapter, with
    *zero* change to the shared turn-handling core.
    """

    channel_type: str = ""
    capabilities: TransportCapabilities

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Run each send a transport defines inside ``output_seam(CHANNELS)``.

        A post reaches channel members, so it never stands down whatever seam its
        caller is in: the dashboard's chat turn mirrors its reply and its prompt
        from inside the CHAT seam, and a transport's own rendering and redaction
        run in that call. A sender that named the owner's DM keeps it.
        """
        super().__init_subclass__(**kwargs)
        for name in _CHANNEL_SENDS:
            send = cls.__dict__.get(name)
            if inspect.isfunction(send) and not getattr(send, _CHANNEL_SEND_MARK, False):
                wrapped = redaction_seams.in_seam(redaction_seams.CHANNELS)(send)
                setattr(wrapped, _CHANNEL_SEND_MARK, True)
                setattr(cls, name, wrapped)

    @property
    def dispatcher(self) -> Any:
        """Return the object owning the bound inbound dispatch callback."""
        return getattr(getattr(self, "_dispatch", None), "__self__", None)

    # -- Tier-1 core (every transport) --------------------------------------
    @abstractmethod
    async def send_message(
        self, conversation_id: str, content: str, thread_id: str | None = None
    ) -> str:
        """Send ``content`` to a conversation; return a platform message id."""

    async def send_markdown(
        self, conversation_id: str, content: str, thread_id: str | None = None
    ) -> str:
        """Send markdown ``content`` rendered; the default sends it as written.

        A channel whose plain send shows markdown literally overrides this.
        """
        return await self.send_message(conversation_id, content, thread_id=thread_id)

    # -- Optional: a picture the dashboard mirror sends -----------------------
    async def outbound_image_limits(
        self, conversation_id: str, thread_id: str | None = None
    ) -> ExtractLimits | None:
        """The budgets a local image bound for this conversation is extracted under.

        Asked by the dashboard -> channel reply mirror BEFORE it extracts. A
        channel answers its own renderer's budgets where its renderer would upload
        a picture to this conversation, and ``None`` where it would not (a room
        its renderer keeps DM-only, or no picture-send path at all). The default
        is ``None``: the mirror then names the picture instead of printing a path.
        """
        return None

    async def send_outbound_image(
        self, conversation_id: str, file: OutboundFile, *, thread_id: str | None = None
    ) -> bool:
        """Send one extracted image as its own message. True only when it landed.

        *file* carries the bytes extraction validated; the path is provenance and
        is never re-opened. The default sends nothing.
        """
        return False

    @abstractmethod
    async def resolve_conversation(self, user_id: str) -> str:
        """Resolve a direct-conversation id for ``user_id`` (``open_dm`` equiv)."""

    @abstractmethod
    async def fetch_history(
        self, conversation_id: str, thread_id: str | None = None
    ) -> list[InboundMessage]:
        """Return prior messages for a conversation/thread."""

    # -- Lifecycle (default no-ops; override as needed) ---------------------
    async def connect(self) -> None:
        """Establish the channel connection. Lazy-import client libs HERE."""
        return None

    async def maintain(self) -> None:
        """Keep the connection alive (poll / heartbeat). Optional."""
        return None

    async def disconnect(self) -> None:
        """Tear down the channel connection. Optional."""
        return None

    # -- Dashboard-configured outbound targets -----------------------------
    def configured_targets(self) -> list[ConfiguredChannelTarget]:
        """Return configured destinations suitable for dashboard linking."""
        return []

    async def resolve_configured_target(self, target_id: str) -> tuple[str, str | None] | None:
        """Resolve a target id to ``(conversation_id, thread_id)``: one
        :meth:`configured_targets` advertises, or a spelling the transport documents."""
        return None

    async def resolve_configured_target_without_side_effects(
        self, target_id: str
    ) -> tuple[str, str | None] | None:
        """Resolve a configured target without creating remote state.

        The default is right for the transports whose resolver only reads
        (Telegram's ``chat_id`` is the user id, for example). A transport whose
        resolver OPENS a conversation -- Discord's ``create_dm_channel`` -- must
        override this and answer from its own records alone, so a caller can
        decide whether the target is admissible before the real resolution
        happens. ``None`` means "cannot place it without the side effect", which
        callers read as a refusal, not as permission.
        """
        return await self.resolve_configured_target(target_id)

    # -- Outbound authorization --------------------------------------------
    def may_send_to(
        self, conversation_id: str, thread_id: str | None = None, *, principal: str = ""
    ) -> bool:
        """Whether a PROACTIVE send to this conversation is still authorized.

        :meth:`authorize` gates a turn the user drove; this gates a message
        nobody asked for -- a cron result, a compaction notice, a subagent
        completion. Those resolve their destination from a **persisted**
        ``ChannelLink``, and a persisted record cannot re-check the roster that
        admitted it, so removing a recipient from the roster and restarting
        leaves the link intact and the sends still flowing. Revocation has to be
        re-decided at egress, and only the transport can decide it: the roster
        holds principals while the link holds a conversation id, and whether
        those are the same string is a per-platform fact (a Telegram private
        ``chat_id`` IS the ``user_id``; a Discord DM channel id is not).

        *principal* is the peer's platform id when the session key positively
        names one (a 1:1 DM under the default scope); else, when the key names
        nobody, the peer the gateway admitted on the link
        (``ChannelLink.principal``) -- handed in only when the row's gateway-minted
        admission verifies (``ChannelLink.admission``) and this transport's own
        record of the conversation (:meth:`direct_peer_of`), if it has one, agrees;
        else ``""``. It is what makes the answer reachable for a transport whose
        conversation id is opaque: check it against the same roster
        :meth:`authorize` uses. Empty means "nothing names one principal the
        gateway or the transport can vouch for" -- a room-audience route, a unified
        bucket bound in-channel, an unsigned or rewritten row -- NOT that nobody is
        authorized, so a transport that can only answer via the principal should
        permit rather than deny when it is absent, or it would refuse every group
        and unified-scope send.

        A transport whose conversation id already IS the roster identity (Telegram,
        iMessage, WeCom, Weixin) can ignore *principal* and answer from
        *conversation_id* alone, which also covers its room-audience routes.

        Called on the shared send ladder (``chat_runner._resolve_channel_target``),
        so it MUST stay synchronous and in-memory -- no network, no awaits. A
        revocation check that needs a round trip would put an unbounded call on
        every proactive send, and a check that can time out is a check that
        fails open under load.

        Defaults to True: a transport with no roster to consult would otherwise
        have no way to deliver. That default is deliberately NOT relied on for
        the shipped channels -- ``test_channel_transport_outbound_authz.py``
        requires every transport under ``src/kiro_crew/<channel>/`` to override
        this and make its own decision explicit, so a channel cannot inherit
        permission silently. Override it and return False for a conversation
        whose principal is not on the roster.
        """
        return True

    def may_resume_from(self, conversation_id: str, thread_id: str | None = None) -> bool:
        """Whether this exact target may drive a dashboard session inbound.

        The capability says the transport has a correct resolver; this hook applies
        target- and roster-specific ownership policy after target resolution. The
        default follows the capability. A transport with a stricter owner model
        overrides synchronously and in memory, matching :meth:`may_send_to`.
        """
        return bool(self.capabilities.supports_session_resume)

    def direct_peer_of(self, conversation_id: str) -> str:
        """The platform identity of the ONE human in *conversation_id*, or ``""``.

        Answers only when this transport can attest FROM ITS OWN STATE that
        *conversation_id* is a 1:1 direct conversation and which person it is
        with: the DM it opened for that person (:meth:`resolve_conversation`), or
        one an authorized message arrived from. ``""`` means "cannot attest" and
        covers a room, a thread, a group, an id this process never placed, and a
        transport that keeps no such record -- never "nobody is authorized".

        The reader is the cross-surface send ladder's per-send recipient leg
        (``dashboard.chat_runner._recipient_principal``), as defense in depth. A
        persisted mirror ``ChannelLink`` records a conversation id and, when its
        writer could name one, the peer it was admitted for
        (``ChannelLink.principal``) under a MAC only the gateway can mint
        (``ChannelLink.admission``, :mod:`kiro_crew.mirror_admission`); the ladder
        hands :meth:`may_send_to` that peer only when the MAC verifies AND this hook,
        if it names anyone for the conversation, names the same person. Whether a
        conversation id and a user id are the same string is a per-platform fact (a
        Telegram private ``chat_id`` IS the ``user_id``; a Discord DM channel id is
        not). This hook names the peer and decides nothing about authorization
        itself; the roster does.

        A second reader is session control's owner-DM audience predicate
        (``dashboard.session_control.owner_dm_refusal``), which places a dashboard
        tab's persisted mirror ``ChannelLink`` as the owner's own DM by comparing
        this answer against the roster's sole ``user:`` target. Same contract --
        the hook names the peer, the predicate decides -- but that reader REFUSES
        on ``""`` (``MIRROR_PEER_NOT_ON_RECORD``) where the recipient leg lets the
        verified record stand: an admission to drive a session is not a delivery.

        Synchronous and in-memory like :meth:`may_send_to`: it runs inside gates
        that must not suspend, so a transport that would need a round trip to
        answer returns ``""`` instead. Default ``""`` is the fail-closed answer, so
        a transport that does not override it confirms nothing.
        """
        return ""

    def explicit_owner_target(self) -> str | None:
        """The ``user:`` target an explicit owner setting names, or ``None`` for no setting.

        For a channel that carries an owner field the way Slack's ``owner_id`` does
        (Discord's ``discord.owner_id``). ``None`` means the channel has no such
        setting, or it is empty, and :func:`owner_direct_target` infers the owner
        with :func:`sole_direct_target`. A string is the configured owner's
        target; ``""`` means an owner is configured but this transport cannot name
        it (not on its roster), and nobody is the owner. Synchronous and in memory,
        like :meth:`direct_peer_of`. Default ``None``.
        """
        return None

    # -- Inbound adapter ----------------------------------------------------
    @abstractmethod
    async def receive(self, raw_envelope: Any) -> None:
        """Handle a raw platform event: ack -> filter -> authorize ->
        normalize -> dispatch to the turn handler."""

    @abstractmethod
    def authorize(self, msg: InboundMessage) -> bool:
        """Return True iff ``msg`` is allowed to drive a turn.

        Implementations MUST be deny-by-default: an unconfigured transport
        authorizes nobody.
        """
