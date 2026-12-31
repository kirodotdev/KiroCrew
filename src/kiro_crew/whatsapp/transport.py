"""Layer 1 — WhatsApp (QR-linked personal account) as a ``MessagingTransport``.

Wraps :class:`kiro_crew.whatsapp.client.WhatsAppClient` in the channel-neutral
transport contract. Dependency direction is ``whatsapp -> messaging``
(allowed); ``messaging`` never imports ``whatsapp``.

The inbound pipeline in :meth:`WhatsAppTransport.receive` is a gauntlet every
event must survive, in order:

1. **shape**: the message is unwrapped (ephemeral, view-once and edited
   messages carry the real one inside) and classified by
   :mod:`kiro_crew.whatsapp.media`. Anything that yields neither text, nor
   ingestible media, nor a note worth showing is dropped;
2. **flood gate**: messages older than the connection moment are history
   replay after a reconnect. Never answer a backlog (marks nothing read);
3. **echo gate**: a ``from_me`` message whose ID we sent is our own echo;
   a ``from_me`` message we did NOT send is the operator typing (self-chat
   command surface);
4. **group gate**: group chats are dropped unless configured, then gated by
   mode/mention/cooldown (:mod:`kiro_crew.whatsapp.group_gate`);
5. **authorize**: deny-by-default, with SEL audit on every denial. A DM is
   judged by ``dm_policy`` (``self`` default). A GROUP message is judged by the
   per-sender allowlist, exactly as every other channel judges group traffic:
   the linked account always passes, any other member must be listed on the
   group's allowlist (the group entry's own ``allowed_wa_ids`` when it has one,
   else the global ``allowed_wa_ids``), and an empty list admits nobody but the
   operator. The
   group gate above decides whether the agent may SPEAK in the group; this step
   decides whether the PERSON may make it speak, and it runs for mention,
   reply and rules-mode unprompted turns alike, so an unlisted member cannot
   trigger a reply of any kind. ``dm_policy`` is deliberately not consulted for
   a group: ``open`` would re-admit every member of a configured group;
6. **media fetch**, and only here, and only for an INDIVIDUALLY admitted sender.
   Downloading before this point would let anyone who can message the number
   trigger an authenticated fetch on the operator's host with no authorization
   behind it. Step 5 answers that for a DM through ``dm_policy``; a group sender
   takes the same individual test again at the fetch
   (:meth:`WhatsAppTransport._may_fetch_media`), so the download stays gated on
   the linked account or an explicitly allowed number even if a future caller
   reaches the fetch by another path.

Capabilities (personal account over the Web protocol): the reply streams by
editing one bubble, because this protocol exposes an edit where the Business
Cloud API does not; media rides the shared ingest and upload paths; reactions
carry phase receipts. ``max_buttons=0``, and unlike the other zero-widget channels
this renderer does not fall back to a numbered list: ``turn_renderer._strip_options``
removes a COMPLETE ``[OPTIONS:]`` trailer from the reply, so a question whose
choices live only there reaches the user without them (``docs/channel-capabilities.md``
records the gap). A tool approval is unaffected -- ``on_prompt_choice`` builds its
own numbered prompt. No widget is declared because support is unverified, not
impossible: the pinned wheel ships interactive-message and poll builders, but
whether a recipient renders a native-flow message from a PERSONAL linked device is
unknown. There is no 24-hour window as on the Business Cloud API, so
``supports_proactive_send=True`` and reminders work.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from typing import Any, Awaitable, Callable

from kiro_crew.config.sections import _coerce_whatsapp_groups
from kiro_crew.messaging.attachments import append_attachment_context, cleanup
from kiro_crew.messaging.dispatch import inbound_permitted
from kiro_crew.messaging.outbound_files import ExtractLimits, OutboundFile
from kiro_crew.messaging.transport import (
    ConfiguredChannelTarget,
    InboundMessage,
    MessagingTransport,
    TransportCapabilities,
)
from kiro_crew.sel import sel
from kiro_crew.whatsapp.attachments import attachment_for, ingest_media
from kiro_crew.whatsapp.client import WhatsAppClient
from kiro_crew.whatsapp.commands import parse_command
from kiro_crew.whatsapp.echo import EchoTracker
from kiro_crew.whatsapp.group_gate import GroupGate, GroupVerdict
from kiro_crew.whatsapp.jids import (
    LID_SERVER,
    is_group_jid,
    jid_to_str,
    jid_user,
    normalize_jid,
    wa_id_to_user_jid,
)
from kiro_crew.whatsapp.media import (
    _MEDIA_FIELDS,
    KIND_VOICE,
    describe,
    unsupported_note,
    unwrap_message,
)
from kiro_crew.whatsapp.renderer import WHATSAPP_CHUNK_LIMIT

logger = logging.getLogger(__name__)

#: seconds of pre-connection history still answered after (re)connect. Events
#: older than ``connected_at - GRACE`` are reconnect replay, not live traffic.
_REPLAY_GRACE_S = 60.0

#: neonize encodes ``MessageInfo.Timestamp`` with Go's ``UnixMilli``
#: (goneonize/utils/encoder.go), while ``connected_at`` is ``time.time()``
#: seconds. A stamp at or past this is milliseconds: as seconds it would be
#: the year 5138, and as milliseconds anything since early 1973.
_MS_TIMESTAMP_FLOOR = 1e11


def _event_seconds(raw: Any) -> float:
    """An event ``Timestamp`` in seconds, whichever unit neonize sent it in."""
    stamp = float(raw or 0)
    return stamp / 1000.0 if stamp >= _MS_TIMESTAMP_FLOOR else stamp


#: Distinct ``@lid`` senders whose phone JID is remembered. An alias is stable
#: for the life of an account, so this only bounds memory against a group with
#: churning membership; a miss costs one resolver round-trip, never a denial.
_ALIAS_CACHE_MAX = 512

#: Said in the group when a member's attachment is not fetched. Chat content, so
#: no catalog path applies; it lives here as the owning module's constant.
NOTE_MEDIA_NOT_ADMITTED = (
    "(Attachment not opened: files are only downloaded for the account owner "
    "and explicitly allowed numbers.)"
)

WHATSAPP_CAPABILITIES = TransportCapabilities(
    # The Web protocol exposes an edit (the Business Cloud API does not), so the
    # renderer streams by editing one bubble and sealing it when the text
    # outgrows a message or the 20-minute edit window closes. Declared True only
    # because the behaviour exists: these flags are a claim other code trusts.
    streaming=True,
    edit=True,
    reactions=True,
    # Images, stickers, voice notes, audio and documents ride the shared ingest
    # path; the fetch happens only after the authorization gauntlet.
    files_inbound=True,
    # The renderer runs the shared outbound extractor at the seal and uploads
    # each raster through client.send_image_bytes; a refusal is reported rather
    # than dropped.
    files_outbound=True,
    rich_blocks=False,
    threads=False,
    max_message_chars=WHATSAPP_CHUNK_LIMIT,
    max_buttons=0,
    supports_proactive_send=True,
    # Inbound builds a session key from the chat JID and never resolves a
    # dashboard mirror binding, so a connect from the dashboard is outbound-only.
    # Declared explicitly so test_capability_ledger's roster covers this channel.
    supports_session_resume=False,
)

DM_POLICY_SELF = "self"
DM_POLICY_ALLOWLIST = "allowlist"
DM_POLICY_OPEN = "open"
DM_POLICY_DISABLED = "disabled"


def _group_allowlists(groups: list[dict]) -> dict[str, frozenset[str]]:
    """Each configured group's OWN allowlist, keyed by normalized group JID.

    Only a group whose coerced entry carries ``allowed_wa_ids`` appears here; a
    group without one is absent, which is what sends its senders to the global
    list. Keyed exactly as :class:`GroupGate` keys its entries (``normalize_jid``,
    the later entry winning on a collision), so the entry that decides whether
    the agent may speak in a group is the same entry that decides who may make
    it speak there. Frozen and rebuilt wholesale, like the global allowlist, so
    an in-flight decision never sees a mutation.
    """
    per_group: dict[str, frozenset[str] | None] = {}
    for entry in groups:
        jid = normalize_jid(str(entry.get("jid", "")))
        if not jid:
            continue
        if "allowed_wa_ids" not in entry:
            per_group[jid] = None
        else:
            # A present value that is not a list admits nobody (fail closed),
            # never the wider global list.
            wa_ids = entry["allowed_wa_ids"]
            per_group[jid] = frozenset(
                normalize_jid(wa_id_to_user_jid(w))
                for w in (wa_ids if isinstance(wa_ids, list) else [])
                if str(w).strip()
            )
    return {jid: allowed for jid, allowed in per_group.items() if allowed is not None}


#: Submessages whose ``contextInfo`` can carry an @-mention or a quote: typed
#: text and every media kind, since a quote-reply can be a voice note or sticker.
_CONTEXT_FIELDS = ("extendedTextMessage", *(name for name, _kind in _MEDIA_FIELDS))


def _context_infos(message: Any) -> list[Any]:
    """Every ``contextInfo`` on *message*'s text or media submessage.

    All are returned rather than the first found: on a real protobuf an absent
    submessage still reads as a default instance with an empty ``contextInfo``,
    so stopping at the first would let an empty text context hide a caption's
    mention.
    """
    if not message:
        return []
    out = []
    for name in _CONTEXT_FIELDS:
        sub = getattr(message, name, None)
        ctx = getattr(sub, "contextInfo", None) if sub is not None else None
        if ctx is not None:
            out.append(ctx)
    return out


class WhatsAppTransport(MessagingTransport):
    """WhatsApp personal-account transport (see module docstring)."""

    channel_type = "whatsapp"

    @property
    def client(self) -> WhatsAppClient:
        """The low-level client (dashboard pairing handlers read state/QR)."""
        return self._client

    def __init__(
        self,
        client: WhatsAppClient,
        dispatch: Callable[[InboundMessage], Awaitable[None]],
        *,
        dm_policy: str = DM_POLICY_SELF,
        allowed_wa_ids: list[str] | None = None,
        groups: list[dict] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.capabilities = WHATSAPP_CAPABILITIES
        self._client = client
        self._dispatch = dispatch
        self._dm_policy = (dm_policy or "").strip().lower()
        # Frozen at construction so an in-flight decision can't see a mutation.
        self._allowed = frozenset(
            normalize_jid(wa_id_to_user_jid(w)) for w in (allowed_wa_ids or []) if str(w).strip()
        )
        self.echo = EchoTracker()
        # Coerced, so a live reload can compare like with like: the loader's
        # coercion is what decides an entry's effective mode and cooldown, and
        # comparing raw config against it would rebuild the gate (resetting its
        # cooldown clock) on every unrelated whatsapp write.
        self._group_rules: list[dict] = _coerce_whatsapp_groups(groups)
        self.group_gate = GroupGate(self._group_rules)
        self._group_allowed = _group_allowlists(self._group_rules)
        self._clock = clock or time.time
        #: ``@lid`` alias -> phone JID, resolved once per sender (see
        #: ``_canonical_sender``). Confined to the gateway event loop like the
        #: echo tracker, so no lock is taken.
        self._alias: OrderedDict[str, str] = OrderedDict()
        #: verdict metadata for the dispatcher, keyed by id(InboundMessage) —
        #: set in receive() immediately before the dispatch await.
        self.pending_verdicts: dict[int, GroupVerdict] = {}
        #: "this message came from the linked account", decided in receive()
        #: from the full multi-device identity and read back by is_operator().
        #: Same keying and same lifetime as pending_verdicts.
        self.pending_operator: dict[int, bool] = {}
        #: The platform message id of the inbound message, so the dispatcher can
        #: draw a phase reaction on it. InboundMessage carries no id field: it is
        #: a channel-neutral shape and a WhatsApp stanza id means nothing to the
        #: others, so it rides here rather than widening the shared contract.
        self.pending_message_id: dict[int, str] = {}
        #: ``(text as the user sent it, its media's names)`` captured BEFORE ingestion
        #: rewrites ``msg.text`` with attachment context and temp paths: the
        #: inbound spool quotes it back in a restart notice, and the ingested form
        #: would name temp files that do not survive the restart. Same keying and
        #: lifetime as the three tables above.
        self.pending_original: dict[int, tuple[str, tuple[str, ...]]] = {}
        #: The inbound messages that were voice notes, so the dispatcher can answer
        #: one in kind. Same keying and lifetime as the tables above.
        self.pending_voice_note: set[int] = set()
        #: The pictures ingestion downloaded for the message (``IngestResult.image_paths``),
        #: so the dispatcher's persist step keeps a copy with the session before the
        #: cleanup in ``receive`` deletes them. Same keying and lifetime as the tables above.
        self.pending_images: dict[int, tuple[str, ...]] = {}
        client.on_message = self.receive

    # -- Tier-1 core ---------------------------------------------------

    def reconfigure(self, section: Any) -> None:
        """Adopt a reloaded ``whatsapp`` section's authorization fields.

        Called by the dispatcher's config applier when ``config.json`` changes
        under ``whatsapp``, so a policy, allow-list or group-rule edit from the
        dashboard, the CLI or ``$EDITOR`` takes effect on the next stanza instead
        of the next restart. Each holder is REPLACED wholesale (never mutated) so
        an in-flight decision keeps reading one consistent value: the frozen DM
        allow-list, and the ``GroupGate`` -- rebuilt from the same
        ``_coerce_whatsapp_groups`` pass the loader applies, which is what makes
        an unknown ``mode`` fall back to ``mention`` rather than to a mode that
        speaks unprompted.

        Fails closed on shape: a ``dm_policy`` that is not a string, or an
        allow-list that is not a list, keeps the PREVIOUS value and logs at
        WARNING. An unknown policy STRING is adopted, because ``_dm_policy``
        denies everyone it does not recognize -- refusing to adopt it would leave
        the wider previous policy in force. Policy flips and roster changes are
        SEL-audited; a wa_id is a phone number, so the audit counts, never lists.

        Rebuilding the gate resets its unprompted-reply cooldown clock, which is
        the conservative direction only for the cooldown's purpose (rate limiting
        the agent's own speech), so the gate is rebuilt only when the coerced
        rules actually differ.

        ``whatsapp.db_path`` is not reloadable at all: the device store is opened
        once at connect and holds the account's credential.
        """
        policy = getattr(section, "dm_policy", None)
        if not isinstance(policy, str):
            logger.warning(
                "whatsapp: dm_policy is not a string in the reloaded config; keeping %r",
                self._dm_policy,
            )
        else:
            new_policy = policy.strip().lower()
            if new_policy != self._dm_policy:
                logger.warning("whatsapp: dm_policy reloaded %r -> %r", self._dm_policy, new_policy)
                self._dm_policy = new_policy
                sel().log_api_access(
                    caller="config",
                    operation="whatsapp_transport.reconfigure",
                    outcome="dm_policy_changed",
                    source="whatsapp",
                    resources=f"policy={new_policy}",
                )

        wa_ids = getattr(section, "allowed_wa_ids", None)
        if not isinstance(wa_ids, list):
            logger.warning(
                "whatsapp: allowed_wa_ids is not a list in the reloaded config; keeping the "
                "previous allow-list (%d entry/entries)",
                len(self._allowed),
            )
        else:
            new_allowed = frozenset(
                normalize_jid(wa_id_to_user_jid(w)) for w in wa_ids if str(w).strip()
            )
            if new_allowed != self._allowed:
                added = len(new_allowed - self._allowed)
                removed = len(self._allowed - new_allowed)
                self._allowed = new_allowed
                logger.info("whatsapp: allow-list reloaded (+%d/-%d entry/entries)", added, removed)
                sel().log_api_access(
                    caller="config",
                    operation="whatsapp_transport.reconfigure",
                    outcome="allow_list_changed",
                    source="whatsapp",
                    resources=f"added={added} removed={removed} size={len(new_allowed)}",
                )

        groups = _coerce_whatsapp_groups(getattr(section, "groups", None))
        if groups != self._group_rules:
            self._group_rules = groups
            self.group_gate = GroupGate(groups)
            self._group_allowed = _group_allowlists(groups)
            logger.info("whatsapp: group rules reloaded (%d configured group(s))", len(groups))
            sel().log_api_access(
                caller="config",
                operation="whatsapp_transport.reconfigure",
                outcome="group_rules_changed",
                source="whatsapp",
                resources=f"groups={len(groups)}",
            )

    async def send_message(
        self, conversation_id: str, content: str, thread_id: str | None = None
    ) -> str:
        """Chunked send. Every id is remembered for echo discipline the moment
        its chunk lands, via the ``on_sent`` callback, so an echo arriving during
        the inter-chunk delay cannot race the tracker."""
        jid = normalize_jid(conversation_id)
        last_id = ""
        for message_id in await self._send_tracked(jid, content):
            last_id = message_id
        return last_id

    async def _send_tracked(self, jid: str, content: str) -> list[str]:
        return await self._client.send_text(
            jid, content, on_sent=lambda message_id: self.echo.remember(jid, message_id)
        )

    async def send_rendered(self, conversation_id: str, chunk: str) -> str:
        """Send ONE chunk the renderer already converted, as it is, echo-tracked.

        :meth:`edit_text`'s counterpart for a new bubble. ``send_message`` converts
        Markdown, and converting a converted chunk turns its bold into italic.
        """
        jid = normalize_jid(conversation_id)
        ids = await self._client.send_text(
            jid,
            chunk,
            on_sent=lambda message_id: self.echo.remember(jid, message_id),
            rendered=True,
        )
        return ids[-1] if ids else ""

    async def send_image(self, conversation_id: str, data: bytes, caption: str = "") -> str:
        """Upload one image, echo-tracked like every other send this makes."""
        jid = normalize_jid(conversation_id)
        return await self._client.send_image_bytes(
            jid, data, caption, on_sent=lambda message_id: self.echo.remember(jid, message_id)
        )

    async def send_voice(self, conversation_id: str, data: bytes, mimetype: str) -> str:
        """Send one voice note, echo-tracked: in the self-chat its echo would
        otherwise come back as the operator speaking, and be answered."""
        jid = normalize_jid(conversation_id)
        return await self._client.send_voice_bytes(
            jid,
            data,
            mimetype=mimetype,
            on_sent=lambda message_id: self.echo.remember(jid, message_id),
        )

    async def edit_text(self, conversation_id: str, message_id: str, text: str) -> bool:
        """Edit a message this channel sent, echo-tracking the edit's own id."""
        jid = normalize_jid(conversation_id)
        return await self._client.edit_text(
            jid, message_id, text, on_sent=lambda edit_id: self.echo.remember(jid, edit_id)
        )

    async def react(
        self, conversation_id: str, sender_id: str, message_id: str, emoji: str
    ) -> None:
        """React to a message, echo-tracked.

        A reaction is a MESSAGE on this protocol, so it comes back on the event
        stream with ``from_me`` set like anything else the account sends. Tracking
        its id is what stops the channel answering its own receipt.
        """
        jid = normalize_jid(conversation_id)
        sent_id = await self._client.react(jid, sender_id, message_id, emoji)
        if sent_id:
            self.echo.remember(jid, sent_id)

    async def outbound_image_limits(
        self, conversation_id: str, thread_id: str | None = None
    ) -> ExtractLimits | None:
        """The renderer's own budgets (``files.whatsapp_limits``)."""
        from kiro_crew.whatsapp.files import whatsapp_limits

        return whatsapp_limits()

    async def send_outbound_image(
        self, conversation_id: str, file: OutboundFile, *, thread_id: str | None = None
    ) -> bool:
        """Send one extracted image after the renderer's own decode screen.

        A picture the screen refuses (undecodable, past the pixel budget) answers
        False, so the caller names it as not sent. :meth:`send_image` screens
        nothing: it would upload an undecodable picture broken, with no preview,
        and decode an oversized one to build its preview.
        """
        from kiro_crew.whatsapp.files import _decode_refusal

        if await asyncio.to_thread(_decode_refusal, file) is not None:
            return False
        return bool(await self.send_image(conversation_id, file.data))

    async def resolve_conversation(self, user_id: str) -> str:
        return normalize_jid(wa_id_to_user_jid(user_id))

    async def fetch_history(
        self, conversation_id: str, thread_id: str | None = None
    ) -> list[InboundMessage]:
        return []  # sessions persist channel-side; no history replay

    # -- Lifecycle -------------------------------------------------------

    async def connect(self) -> None:
        await self._client.connect()

    async def disconnect(self) -> None:
        await self._client.disconnect()

    # -- Authorization ---------------------------------------------------

    def _may_fetch_media(self, msg: InboundMessage, *, is_group: bool) -> bool:
        """Whether this sender may cause bytes to be downloaded onto the host.

        A DM sender has already passed :meth:`authorize`, so the DM policy is the
        operator's own answer there and this adds nothing. A GROUP member is
        judged by :meth:`_group_sender_admitted` in step 5, and this asks the same
        question again at the one point where bytes land on the host: the group
        gate alone would let anyone in a configured group trigger an authenticated
        whole-blob fetch into the gateway's heap at will, and in ``rules`` mode an
        unaddressed message already returns ``respond=True`` with no cooldown
        bounding it (the cooldown starts once a reply actually delivered, which a
        sentinel-silenced turn never does). Re-asking here keeps the fetch closed
        even if a future caller reaches it without passing step 5.

        Group media therefore requires INDIVIDUAL admission: the linked account,
        or a number the operator listed for THIS group (its own allowlist, else
        the global one, exactly as step 5 reads it). It deliberately does NOT consult
        ``dm_policy``, because ``open`` resolves to "anyone with a user id" and
        would hand the capability straight back. Being admitted to the
        conversation is not being admitted to the machine.
        """
        if not is_group:
            return True
        return self._group_sender_admitted(msg)

    def _group_sender_admitted(self, msg: InboundMessage) -> bool:
        """Per-sender admission for GROUP traffic: the linked account, or a
        number on the group's allowlist. Deny by default.

        The group's allowlist is its own ``groups[].allowed_wa_ids`` when the
        entry has one, and the global ``allowed_wa_ids`` otherwise, so a number
        can be admitted to one group without being admitted to every group. A
        group's own list REPLACES the global one rather than adding to it, which
        is what lets an operator keep a globally listed number out of a group.

        The group gate decides whether the agent may speak in the group; this
        decides whether the sender may make it speak. It is the same allowlist
        every other channel applies to group traffic, and it is independent of
        ``dm_policy`` on purpose: ``open`` means "anyone may DM", not "anyone in
        a group I configured may drive my agent". An empty allowlist therefore
        admits nobody but the operator, whatever the DM policy says.
        """
        sender_jid = wa_id_to_user_jid(msg.user_id)
        if self._client.me.matches(sender_jid):
            return True
        own = self._group_allowed.get(normalize_jid(msg.conversation_id))
        allowed = self._allowed if own is None else own
        return normalize_jid(sender_jid) in allowed

    def may_send_to(
        self, conversation_id: str, thread_id: str | None = None, *, principal: str = ""
    ) -> bool:
        """Re-decide a PROACTIVE send under the live ``dm_policy``. Fails closed.

        Answerable because the conversation id IS the peer's normalized JID (see
        :meth:`resolve_conversation`), so a persisted link carries the same principal
        :meth:`authorize` checks. Asks the same question that method asks and answers
        it the same way, including denying an unrecognized policy rather than falling
        through to ``open``.

        ``self`` is the default policy and admits only the linked account, so a
        proactive send under it is authorized exactly when the conversation is that
        account's own thread.
        """
        if not conversation_id:
            return False
        jid = normalize_jid(conversation_id)
        if self._client.me.matches(jid):
            return True
        if self._dm_policy == DM_POLICY_OPEN:
            return True
        if self._dm_policy == DM_POLICY_ALLOWLIST:
            return jid in self._allowed
        # DM_POLICY_SELF reached here means a non-self conversation; DISABLED and any
        # unrecognized value deny outright.
        return False

    def authorize(self, msg: InboundMessage) -> bool:
        """Deny-by-default DM policy. ``self`` (default) admits only the
        linked account's own messages; unknown policy values deny everyone."""
        sender_jid = wa_id_to_user_jid(msg.user_id)
        is_self = self._client.me.matches(sender_jid)

        if self._dm_policy == DM_POLICY_SELF:
            allowed = is_self
        elif self._dm_policy == DM_POLICY_ALLOWLIST:
            allowed = is_self or normalize_jid(sender_jid) in self._allowed
        elif self._dm_policy == DM_POLICY_OPEN:
            allowed = bool(msg.user_id)
        elif self._dm_policy == DM_POLICY_DISABLED:
            allowed = False
        else:
            logger.warning(
                "whatsapp: unknown dm_policy %r denies everyone (fail closed)",
                self._dm_policy,
            )
            allowed = False

        if not allowed:
            sel().log_api_access(
                caller=msg.user_id or "unknown",
                operation="whatsapp_transport.authorize",
                outcome="denied",
                source="whatsapp",
            )
        return allowed

    def is_operator(self, msg: InboundMessage) -> bool:
        """Whether *msg* came from the linked account itself.

        The gate for everything that ACTS AS the agent rather than merely talks
        to it: resolving a tool approval, and steering the session with a
        command. Deliberately NARROWER than :meth:`authorize`, and not derived
        from ``dm_policy``: ``open`` admits a stranger to CHAT, and a configured
        group admits its members, but neither should reset the operator's
        session or authorize a command on their machine. "Who may talk to the
        agent" and "who may act as the agent" must not be the same set.

        The command case is reachable on shipped config, not hypothetical: with
        ``messaging.dm_scope = "unified"`` every direct DM collapses into one
        ``unified:{agent}`` bucket, so under ``allowlist`` or ``open`` a peer's
        ``/new`` would bump the generation on the conversation the OPERATOR is
        using.

        Reads the verdict :meth:`receive` already reached rather than re-deriving
        it. ``receive`` decides operator identity from the full multi-device
        picture -- ``IsFromMe`` plus both ``Sender`` and ``SenderAlt`` against
        the account's phone JID *and* its ``@lid`` alias -- while all that
        survives onto ``InboundMessage`` is a bare user part with its server
        dropped. Re-deriving from that string would answer a narrower question
        than the one already answered, and would answer it wrong for an operator
        addressed by an alias.

        Fails closed on an unknown message: an entry is recorded for the exact
        object ``receive`` dispatched, so anything else -- a replay, a synthetic
        message, a caller reaching past the gauntlet -- is not the operator.
        """
        return self.pending_operator.get(id(msg), False)

    LID_SUFFIX = f"@{LID_SERVER}"

    async def _canonical_sender(self, sender: str) -> str:
        """*sender* as a phone JID, resolving an ``@lid`` alias once per sender.

        WhatsApp multi-device addresses a sender either by their phone number
        or by their Linked Identity, and the two user parts are UNRELATED
        strings. Everything downstream that compares a sender against operator
        CONFIG -- the DM allowlist, and the audit trail that has to name the
        same human twice -- is written in phone numbers, so the alias is folded
        here, at the edge, rather than at each comparison. Doing it per
        comparison is how one call site gets the resolution and the next does
        not.

        A failed lookup returns *sender* unchanged, so the allowlist still
        fails CLOSED on an unresolvable alias. It is not remembered: the client
        answers ``""`` both for "no such mapping" and for a lookup that raised,
        and a mapping the store did not hold for one message can be there for
        the next. Remembering the miss would keep refusing an allow-listed
        person until the gateway restarted.
        """
        if not sender.endswith(self.LID_SUFFIX):
            return sender
        cached = self._alias.get(sender)
        if cached:
            self._alias.move_to_end(sender)
            return cached
        phone = normalize_jid(await self._client.phone_for_lid(sender))
        if not phone:
            return sender
        self._alias[sender] = phone
        while len(self._alias) > _ALIAS_CACHE_MAX:
            self._alias.popitem(last=False)
        return phone

    # -- Inbound adapter ---------------------------------------------------

    async def receive(self, raw_envelope: Any) -> None:
        """Normalize one neonize MessageEv through the gauntlet (module doc)."""
        info = getattr(raw_envelope, "Info", None)
        source = getattr(info, "MessageSource", None) if info is not None else None
        if info is None or source is None:
            return

        # Unwrap first: an ephemeral, view-once or edited message carries the
        # real one inside, and every read below (text, media, and the mention
        # context) is blind to it otherwise.
        inner = unwrap_message(getattr(raw_envelope, "Message", None))
        desc = describe(inner)
        text = desc.caption
        skipped_note = unsupported_note(desc)
        if not text.strip() and not desc.has_media and not skipped_note:
            return  # a system event with nothing a turn could act on

        chat = normalize_jid(jid_to_str(getattr(source, "Chat", None)))
        sender = normalize_jid(jid_to_str(getattr(source, "Sender", None)))
        sender_alt = normalize_jid(jid_to_str(getattr(source, "SenderAlt", None)))
        message_id = str(getattr(info, "ID", "") or "")
        from_me = bool(getattr(source, "IsFromMe", False))
        is_group = bool(getattr(source, "IsGroup", False)) or is_group_jid(chat)
        if not chat or not message_id:
            return

        # 2. Reconnect-replay flood gate.
        stamp = _event_seconds(getattr(info, "Timestamp", 0))
        connected_at = self._client.connected_at
        if connected_at is not None and stamp and stamp < connected_at - _REPLAY_GRACE_S:
            logger.debug("whatsapp: dropping replayed history message %s", message_id)
            return

        # 3. Echo gate.
        if from_me and self.echo.is_own_echo(chat, message_id):
            return

        # 3b. The operator talking to somebody else. A ``from_me`` message in a
        #     direct chat that is not the self-chat is the operator texting a
        #     contact, not addressing the agent: answering it would put the agent
        #     into their private conversation and reply in that contact's chat.
        #     Groups are exempt: a configured group is where the operator does
        #     address the agent, gated by mention or rules.
        is_group_early = bool(getattr(source, "IsGroup", False)) or is_group_jid(chat)
        if from_me and not is_group_early and not self._client.me.matches(chat):
            logger.debug("whatsapp: own outgoing message to %s is not a command", chat)
            return

        # 4. Group gate (before authorize: an unconfigured group must not
        #    even produce an audit row per message).
        verdict: GroupVerdict | None = None
        # Operator authority: in a DIRECT chat only the self-chat counts (see
        # 3b); in a configured group the operator addresses the agent normally,
        # gated by mention or rules.
        self_chat = self._client.me.matches(chat)
        sender_is_operator = (from_me or self._client.me.matches(sender, sender_alt)) and (
            is_group or self_chat
        )
        if is_group:
            verdict = self.group_gate.evaluate(
                chat,
                sender_is_operator=sender_is_operator,
                addressed=self._is_addressed(inner, chat, sender_is_operator),
            )
            if not verdict.respond:
                logger.debug("whatsapp: group %s drop (%s)", chat, verdict.reason)
                return

        # user_id: the operator's own commands attribute to the operator
        # (self-chat + fromMe in any chat); group members keep their number.
        # A peer addressed by their ``@lid`` alias is folded to the phone JID
        # first, because the DM allowlist is written in phone numbers and an
        # unresolved alias reads as "this person is not allowed".
        if from_me:
            attributed = self._client.me.jid
        else:
            attributed = await self._canonical_sender(sender)
        user_id = jid_user(attributed)
        msg = InboundMessage(
            channel_type="whatsapp",
            user_id=user_id,
            conversation_id=chat,
            text=text,
            is_mention=bool(verdict and not verdict.unprompted),
        )

        # 5. Authorize. A DM is judged by dm_policy. A group message is judged
        #    by the per-sender allowlist (operator, or a listed number): the
        #    group gate above only says the agent MAY speak here, it does not say
        #    this PERSON may make it speak. Without this step every member of a
        #    configured group who @-mentions, quotes or (in rules mode) merely
        #    posts would drive a turn on the operator's host. Denied senders are
        #    dropped silently with a SEL row, like every other channel.
        if is_group:
            if not self._group_sender_admitted(msg):
                sel().log_api_access(
                    caller=msg.user_id or "unknown",
                    operation="whatsapp_transport.authorize_group",
                    outcome="denied",
                    source="whatsapp",
                )
                logger.debug("whatsapp: group %s drop (sender not allowlisted)", chat)
                return
            if verdict is not None and not verdict.may_steer:
                if parse_command(text):
                    return  # commands from non-operators die silently
        elif not self.authorize(msg):
            return

        # The GOVERNANCE gate, and it has to be here rather than only in the
        # dispatcher: the fetch below is an authenticated download onto the
        # operator's host, and the dispatcher's own check runs after this method
        # has already performed it. A `channels` deny added while the transport is
        # live must stop the download, not merely the reply.
        #
        # `has_media` comes from the ENVELOPE, which is why the cancellation
        # exemption cannot be fooled by a caption: a policy-denied media message
        # captioned `/stop` is still media, so it stays gated and nothing is
        # fetched. Reading `msg.attachments` here instead would exempt it, because
        # nothing has been ingested yet at this point in the method.
        if not await inbound_permitted("whatsapp", text=text, has_attachments=desc.has_media):
            return

        # Media is fetched only now, AFTER the group gate, authorize and the
        # governance gate. Doing it earlier would let any stranger who can message
        # the number trigger an authenticated download on the operator's host,
        # which is a remote-triggered fetch with no authorization behind it.
        temp_paths: list[str] = []
        # The user's own text and media name, before either is rewritten below.
        media_names = (attachment_for(desc, message_id).name,) if desc.has_media else ()
        self.pending_original[id(msg)] = (msg.text, media_names)
        if desc.has_media and not self._may_fetch_media(msg, is_group=is_group):
            # Refusing is said out loud: silence reads as the agent ignoring a
            # photo the sender believes it received.
            skipped_note = NOTE_MEDIA_NOT_ADMITTED
        elif desc.has_media:
            result = await ingest_media(self._client, inner, desc, message_id)
            temp_paths = list(result.temp_paths)
            self.pending_images[id(msg)] = tuple(result.image_paths)
            msg.text = append_attachment_context(msg.text, result)
            # Populated because downstream readers gate on it (the shared
            # cancellation exemption among them), and a field that is always empty
            # is a guarantee that silently does not hold.
            msg.attachments = list(temp_paths)
        elif skipped_note:
            # Seen and skipped, said out loud for the same reason.
            msg.text = f"{msg.text}\n\n{skipped_note}".strip() if msg.text else skipped_note

        if verdict is not None:
            self.pending_verdicts[id(msg)] = verdict
        self.pending_operator[id(msg)] = sender_is_operator
        self.pending_message_id[id(msg)] = message_id
        if desc.kind == KIND_VOICE:
            self.pending_voice_note.add(id(msg))
        try:
            # Received from a person: its start is FOREGROUND (kiro_crew.start_priority).
            msg.person_origin = True
            await self._dispatch(msg)
        finally:
            self.pending_verdicts.pop(id(msg), None)
            self.pending_operator.pop(id(msg), None)
            self.pending_message_id.pop(id(msg), None)
            self.pending_original.pop(id(msg), None)
            self.pending_voice_note.discard(id(msg))
            self.pending_images.pop(id(msg), None)
            # The shared ingest hands path ownership to the caller. Unlinked in a
            # worker, last, so a cancel arriving during the await cannot skip the
            # side-table pops above: TMPDIR is not guaranteed to be local disk.
            if temp_paths:
                try:
                    await asyncio.to_thread(cleanup, temp_paths)
                except RuntimeError:
                    # The loop refused the work (executor already shut down), so no
                    # worker owns it; deleting inline beats leaving decrypted media.
                    cleanup(temp_paths)

    def _is_addressed(self, message: Any, chat: str, sender_is_operator: bool) -> bool:
        """Mentioned (@-tag of the linked account) or replying to the agent's
        own message. The operator addressing their own agent in a group is
        always 'addressed'.

        Takes the UNWRAPPED message, not the envelope: ``contextInfo`` carries the
        mention list, and it is invisible inside an ephemeral or view-once
        carrier, so an @-mention in a disappearing group message would read as
        "not addressed".
        """
        if sender_is_operator:
            return True
        me = self._client.me
        for ctx in _context_infos(message):
            for mentioned in getattr(ctx, "mentionedJID", []) or []:
                if me.matches(str(mentioned)):
                    return True
            participant = str(getattr(ctx, "participant", "") or "")
            stanza_id = str(getattr(ctx, "stanzaID", "") or "")
            if participant and me.matches(participant):
                return True  # replying to one of the agent's/operator's messages
            if stanza_id and chat and self.echo.is_own_echo(chat, stanza_id):
                return True  # quoted message ID is one we sent
        return False

    # -- Configured outbound targets ----------------------------------------

    def configured_targets(self) -> list[ConfiguredChannelTarget]:
        targets: list[ConfiguredChannelTarget] = []
        available = self._client.is_connected
        reason = "" if available else "WhatsApp is not connected (pair from Settings)"
        me = self._client.me.wa_id
        if me:
            targets.append(
                ConfiguredChannelTarget(f"user:{me}", "WhatsApp · yourself", available, reason)
            )
        seen = {me} if me else set()
        for jid in sorted(self._allowed):
            wa_id = jid_user(jid)
            # One person, one target: the operator may list their own number, and
            # a phone JID and its alias share a user part. A repeated id would read
            # as a second recipient to sole_direct_target and be refused as ambiguous.
            if wa_id in seen:
                continue
            seen.add(wa_id)
            targets.append(
                ConfiguredChannelTarget(
                    f"user:{wa_id}", f"WhatsApp DM · {wa_id}", available, reason
                )
            )
        return targets

    def _proactive_targets(self) -> frozenset[str]:
        """Conversation JIDs a CONFIGURED proactive send may address: the linked
        account plus the DM allowlist, and nothing else.

        Deliberately the same two sources :meth:`configured_targets` lists from, so
        what the dashboard OFFERS and what it will ACCEPT cannot drift apart.
        """
        jids = set(self._allowed)
        me = self._client.me.wa_id
        if me:
            jids.add(normalize_jid(wa_id_to_user_jid(me)))
        return frozenset(jids)

    async def resolve_configured_target(self, target_id: str) -> tuple[str, str | None] | None:
        kind, sep, value = (target_id or "").partition(":")
        if kind != "user" or not sep or not value.strip():
            return None
        conversation = await self.resolve_conversation(value.strip())
        # Deny-by-default on membership, as every sibling transport does. This
        # resolver is the ONLY allowlist check on the dashboard mirror-link path,
        # which round-trips a chosen id back through it: resolving an id the list
        # never offered would let a proactive send open a conversation with an
        # arbitrary phone number, and `dm_policy` never sees that path.
        if conversation not in self._proactive_targets():
            return None
        return conversation, None
