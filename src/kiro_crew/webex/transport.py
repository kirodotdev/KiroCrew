"""Layer 1 -- Webex Messaging as a concrete ``MessagingTransport``.

Wraps the low-level :class:`WebexClient` (device-WebSocket inbound + REST
outbound) in the channel-neutral transport contract, so the Webex channel
rides the shared ``TurnDriver`` (credential/exfil redaction + tool-approval
ladder + SEL audit) instead of a hand-rolled turn loop.

Dependency direction is ``webex -> messaging`` (allowed); the neutral
``messaging`` package never imports ``webex``.

Webex differs from Slack/Telegram in two ways, both absorbed INSIDE this
transport / its renderer (the neutral layers are untouched):

* No streaming: Webex caps a message at 10 edits, so a typewriter
  edit-stream is infeasible. The renderer posts a placeholder, spends a
  small edit budget on tool-progress status, and delivers the final answer
  in one shot (``streaming=False``, ``edit=True``).
* Group spaces are opt-in and named, fail closed: in a space the bot only sees
  @mentions, but a reply lands in the space -- exposing tool output to every
  member, including people the email allow-list excludes. So a space is answered
  only when the operator enabled group rooms AND named that room; every other
  room type is denied and audited. A direct room needs neither.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Iterable

from kiro_crew.messaging.outbound_files import ExtractLimits, OutboundFile, upload_filename
from kiro_crew.messaging.tables import TABLE_POLICY_AUTO
from kiro_crew.messaging.transport import (
    ConfiguredChannelTarget,
    InboundMessage,
    MessagingTransport,
    TransportCapabilities,
)
from kiro_crew.sel import sel, sel_is_warm
from kiro_crew.webex.cards import MAX_CARD_ACTIONS
from kiro_crew.webex.client import WEBEX_MAX_TEXT, WebexClient, WebexInbound

logger = logging.getLogger(__name__)


def _coerce_lowered(value: object) -> frozenset[str] | None:
    """Read the email allow-list from a config value.

    The ONE reading of that field's shape, shared by the constructor, the
    gateway boot roster, the card-press check and the live reload, so no two
    paths can coerce differently: addresses are stripped and LOWERCASED
    (Webex compares them case-insensitively) and blanks dropped. Returns
    ``None`` when the value is not a list, so a reload caller keeps the
    previous set rather than silently changing who is authorized.
    """
    if not isinstance(value, list):
        return None
    return frozenset(str(e).strip().lower() for e in value if e and str(e).strip())


def _coerce_room_ids(value: object) -> frozenset[str] | None:
    """Rebuild the space allow-list from a reloaded config value.

    Room ids are opaque and matched CASE-SENSITIVELY, so they are kept verbatim
    (only blanks are dropped) -- lowercasing one would silently deny the space.
    Returns ``None`` for a non-list, keeping the previous set.
    """
    if not isinstance(value, list):
        return None
    return frozenset(str(r).strip() for r in value if r and str(r).strip())


DispatchFn = Callable[[WebexInbound], Awaitable[None]]

# Webex room types, named rather than inlined so the gate reads as membership.
ROOM_DIRECT = "direct"
ROOM_GROUP = "group"

# How many messages ``fetch_history`` reads. Webex itself caps ``max`` at 100
# when a bot filters a group room by mention, so this stays under that.
_HISTORY_MAX = 50

# Webex caps messages in UTF-8 BYTES while ``max_message_chars`` counts
# characters, so the only safe char value is the byte budget over four (a 4-byte
# code point). A caller that can measure bytes uses ``max_message_bytes`` instead.
WEBEX_SAFE_MESSAGE_CHARS = WEBEX_MAX_TEXT // 4

WEBEX_CAPABILITIES = TransportCapabilities(
    # Webex caps a message at 10 edits, so a typewriter edit-stream is impossible;
    # edits go to a budgeted status placeholder.
    streaming=False,
    edit=True,
    # The Webex Messaging API has no reactions.
    reactions=False,
    files_inbound=True,
    files_outbound=True,
    # Adaptive Cards are Webex's Block Kit analogue and the renderer sends them.
    rich_blocks=True,
    threads=True,
    # Webex renders pipe tables literally.
    table_mode=TABLE_POLICY_AUTO,
    max_message_chars=WEBEX_SAFE_MESSAGE_CHARS,
    max_message_bytes=WEBEX_MAX_TEXT,
    # No broadcast-mention grammar, and the allow-list IS email addresses: the
    # shared defang would insert a ZWSP after every ``@`` and make every address
    # the agent prints uncopyable. ``webex_display_safe`` already omits it on the
    # renderer path; this is the same fact for the channel-neutral sinks.
    mention_grammars=False,
    # One Action.Submit per choice on an Adaptive Card; past the cap,
    # apply_options_cap degrades the rest to numbered text. The numbered text
    # always ships beside a card, because a press arrives over the undocumented
    # device websocket.
    max_buttons=MAX_CARD_ACTIONS,
    supports_proactive_send=True,
)


class WebexTransport(MessagingTransport):
    """Concrete Webex transport over the low-level ``WebexClient``."""

    channel_type = "webex"

    def __init__(
        self,
        client: WebexClient,
        *,
        allowed_emails: Iterable[str] = (),
        dispatch: DispatchFn | None = None,
        allow_group_rooms: bool = False,
        allowed_room_ids: Iterable[str] = (),
    ) -> None:
        self._client = client
        # Deny-by-default: freeze the allow-list so it can't mutate under an
        # in-flight decision. Read it through the same coercion the live
        # reload uses, so an entry with surrounding whitespace is admitted
        # from boot exactly as it is after a reload.
        self._allowed: frozenset[str] = _coerce_lowered(list(allowed_emails)) or frozenset()
        self._allow_group_rooms = allow_group_rooms
        self._allowed_rooms: frozenset[str] = frozenset(r for r in allowed_room_ids if r)
        self._dispatch = dispatch
        self.capabilities = WEBEX_CAPABILITIES

    @property
    def client(self) -> WebexClient:
        """The underlying Webex client (held + exposed, not hidden)."""
        return self._client

    # -- Live config ---------------------------------------------------------
    def reconfigure(self, section: Any) -> None:
        """Adopt a reloaded ``webex`` section's authorization fields.

        Called by the dispatcher's config applier when ``config.json`` changes
        under ``webex``, so an allow-list edit from the dashboard, the CLI or
        ``$EDITOR`` takes effect on the next message instead of the next restart.
        Emails are lowercased and room ids kept case-sensitive -- the SAME
        coercion the constructor applies -- and each frozenset is replaced
        wholesale so an in-flight ``authorize`` or ``room_permitted`` keeps
        reading one consistent set.

        Fail-closed on both axes. A field that is not a list keeps the PREVIOUS
        value and logs at WARNING, ``allow_group_rooms`` must be a bool, and an
        EMPTY set is adopted as-is: an empty email roster authorizes nobody and
        an empty room list rejects every space, which is this channel's existing
        deny-all-on-empty contract (:meth:`room_permitted`) rather than a
        malformed read. Changes are SEL-audited by COUNT; addresses and room ids
        are never logged.

        Webex keeps TWO copies of the email roster: this frozen set and the
        dispatcher's own re-derivation for card presses, which do not flow
        through ``receive``. That copy is read at point of use, so pushing this
        one is the whole apply and both follow the same reload.
        """
        emails = _coerce_lowered(getattr(section, "allowed_emails", None))
        if emails is None:
            logger.warning(
                "webex: allowed_emails is not a list in the reloaded config; keeping the "
                "previous allow-list (%d address(es))",
                len(self._allowed),
            )
        elif emails != self._allowed:
            added, removed = len(emails - self._allowed), len(self._allowed - emails)
            self._allowed = emails
            logger.info("webex: allow-list reloaded (+%d/-%d address(es))", added, removed)
            sel().log_api_access(
                caller="config",
                operation="webex_transport.reconfigure",
                outcome="allow_list_changed",
                source="webex",
                resources=f"added={added} removed={removed} size={len(emails)}",
            )
        rooms = _coerce_room_ids(getattr(section, "allowed_room_ids", None))
        if rooms is None:
            logger.warning(
                "webex: allowed_room_ids is not a list in the reloaded config; keeping the "
                "previous %d entry(ies)",
                len(self._allowed_rooms),
            )
        elif rooms != self._allowed_rooms:
            self._allowed_rooms = rooms
            logger.info("webex: room allow-list reloaded (%d room(s))", len(rooms))
            sel().log_api_access(
                caller="config",
                operation="webex_transport.reconfigure",
                outcome="room_allow_list_changed",
                source="webex",
                resources=f"size={len(rooms)}",
            )
        allow_group = getattr(section, "allow_group_rooms", None)
        if not isinstance(allow_group, bool):
            logger.warning(
                "webex: allow_group_rooms is not a bool in the reloaded config; keeping %r",
                self._allow_group_rooms,
            )
        elif allow_group != self._allow_group_rooms:
            self._allow_group_rooms = allow_group
            logger.warning("webex: allow_group_rooms flipped to %r via config reload", allow_group)
            sel().log_api_access(
                caller="config",
                operation="webex_transport.reconfigure",
                outcome="allow_group_enabled" if allow_group else "allow_group_disabled",
                source="webex",
            )
        if self._allow_group_rooms and not self._allowed_rooms:
            logger.warning(
                "webex: group spaces are enabled but allowed_room_ids is empty after the "
                "reload — every space message is REJECTED (fail closed)."
            )

    @property
    def dispatcher(self) -> Any:
        """The ``WebexDispatcher`` whose bound ``handle_message`` was wired as
        ``dispatch``, or ``None`` when unwired (tests) or wired to a plain
        function.

        The one sanctioned way for an out-of-band injector (the AutoNudge fire
        path) to reach the dispatcher's authorization and session-key contract.
        Reaching into ``_dispatch`` from outside this class is a rename away from
        silently killing active loops.
        """
        return getattr(self._dispatch, "__self__", None)

    def is_authorized(self, email: str) -> bool:
        """Whether *email* may drive a turn on this channel. Deny-by-default.

        Exposed for the same reason as :attr:`dispatcher`: a synthetic injection
        bypasses ``receive``, so the injector has to re-run the check itself, and
        the allow-list can shrink after a loop was created.
        """
        return bool(email) and email.lower() in self._allowed

    # -- Tier-1 core --------------------------------------------------------
    async def send_message(
        self, conversation_id: str, content: str, thread_id: str | None = None
    ) -> str:
        # Honoured because ``threads=True`` is declared. Webex threads are flat,
        # so the id is the root.
        mid = await self._client.send_message(conversation_id, content, parent_id=thread_id)
        return mid or ""

    async def outbound_image_limits(
        self, conversation_id: str, thread_id: str | None = None
    ) -> ExtractLimits | None:
        """The renderer's own budgets, for a 1:1 room only, as the renderer does.

        Positive membership, like the dispatcher's ``room_type == ROOM_DIRECT``: an
        email-shaped id is sent with ``toPersonEmail``, which is always the 1:1
        room, and any other id must be a room Webex itself reports as direct. A
        space is readable by members the allow-list excludes, so it gets None.
        """
        direct = "@" in conversation_id or (
            await self._client._room_type_of(conversation_id) == ROOM_DIRECT
        )
        if not direct:
            return None
        from kiro_crew.webex.renderer import _UPLOAD_LIMITS

        return _UPLOAD_LIMITS

    async def send_outbound_image(
        self, conversation_id: str, file: OutboundFile, *, thread_id: str | None = None
    ) -> bool:
        """Send one extracted image through the renderer's own one-file message."""
        from kiro_crew.webex.renderer import webex_display_safe

        name = upload_filename(file, 0)
        sent = await self._client.send_file(
            conversation_id,
            webex_display_safe(name),
            data=file.data,
            filename=name,
            mimetype=file.mime or "application/octet-stream",
            parent_id=thread_id,
        )
        return sent is not None

    async def resolve_conversation(self, user_id: str) -> str:
        # The user id IS the email; the client's send path maps an
        # email-shaped conversation id onto toPersonEmail, which opens or
        # reuses the 1:1 space server-side.
        return user_id

    async def fetch_history(
        self, conversation_id: str, thread_id: str | None = None
    ) -> list[InboundMessage]:
        """Recent messages in a room, oldest first.

        For a caller that wants the room's own recent context; conversation
        continuity comes from ``conversation_log``. Bounded by ``_HISTORY_MAX``.
        A failure yields ``[]``: history is supplementary and must not fail a turn.
        """
        params = f"?roomId={conversation_id}&max={_HISTORY_MAX}"
        if thread_id:
            params += f"&parentId={thread_id}"
        result = await self._client.list_messages(params)
        out: list[InboundMessage] = []
        # Webex returns newest-first; every caller reads a transcript forwards.
        for item in reversed(result):
            out.append(
                InboundMessage(
                    channel_type="webex",
                    user_id=str(item.get("personEmail") or "").lower(),
                    conversation_id=str(item.get("roomId") or conversation_id),
                    text=str(item.get("text") or ""),
                    thread_id=str(item.get("parentId") or "") or None,
                    attachments=list(item.get("files") or []),
                )
            )
        return out

    def configured_targets(self) -> list[ConfiguredChannelTarget]:
        targets = [
            ConfiguredChannelTarget(f"user:{email}", f"Webex DM · {email}")
            for email in sorted(self._allowed)
        ]
        if self._allow_group_rooms:
            targets += [
                ConfiguredChannelTarget(f"room:{room}", f"Webex space · {room[-12:]}")
                for room in sorted(self._allowed_rooms)
            ]
        return targets

    async def resolve_configured_target(self, target_id: str) -> tuple[str, str | None] | None:
        """Re-validate an opaque target id at the side-effect boundary.

        The allow-lists are checked HERE, not only where the id was minted: the id
        travels through the browser and the LLM, and the config may have narrowed
        since it was issued.
        """
        kind, separator, value = target_id.partition(":")
        if not separator:
            return None
        if kind == "user" and value.lower() in self._allowed:
            return await self.resolve_conversation(value), None
        if kind == "room" and self._allow_group_rooms and value in self._allowed_rooms:
            return value, None
        return None

    # -- Outbound authorization --------------------------------------------
    def may_send_to(
        self, conversation_id: str, thread_id: str | None = None, *, principal: str = ""
    ) -> bool:
        """Re-check the roster the ROUTE belongs to. Fails closed on both.

        Webex has two audiences, so this dispatches on the route rather than
        testing one id against the wrong set -- the same shape Discord's two
        rosters take.

        A **space** route is recognised by its conversation id being in
        ``_allowed_rooms`` with ``_allow_group_rooms`` still on, which is exactly
        the pair :meth:`room_permitted` gates inbound on, so outbound stays as
        tight as inbound and no tighter. It has to be checked here because a space
        has no principal to check: its route is keyed ``(chat_id, thread_id)``
        under the ``forum`` namespace, and ``chat_runner._session_principal`` names
        a peer only for a 1:1 ``direct`` key. Refusing for want of a principal
        would therefore drop EVERY proactive send into an allow-listed space --
        the dashboard mirror, cron results, subagent completions, compaction
        notices -- while the in-channel turn path kept answering, so the space
        would look half-alive rather than misconfigured. That is the failure the
        base contract calls out: an empty principal means "the key names no one
        person", not "no one is authorized". Matched case-sensitively, because a
        Webex room id is an opaque blob and :meth:`room_permitted` compares it
        exactly. Turning the group switch off, or dropping a room from the list,
        revokes that space's proactive traffic as soon as the reloaded config is
        applied: a persisted link outlives the config that authorized it, and
        this re-decides against the CURRENT settings rather than trusting the
        link. :meth:`reconfigure` replaces both wholesale on a reload (the config
        PATCH reports no ``restart_required`` for them), and
        :meth:`room_permitted` reads the very same attributes, which is why this
        can never be looser than inbound.

        A **direct** route has no such roster: the session binds
        ``inbound.room_id`` (see :meth:`receive`) while the email allow-list holds
        **emails**, and a room id is opaque -- nothing in this process maps one
        back to the person in it. *principal* is that person, so the check reaches
        the same allow-list :meth:`authorize` uses, lowercased the same way, and
        with no principal there is nothing left to consult, so it refuses: an
        unidentifiable recipient must not be posted to from a network egress
        boundary.

        That refusal still catches a ``unified`` DM bucket, which collapses several
        peers into one session on purpose, so nothing available here establishes
        which of them the room currently belongs to -- its conversation is a 1:1 DM
        room, which no operator puts in the SPACE allow-list, so it cannot reach
        the arm above. Sessions under the default ``per-channel-peer`` scope carry
        their peer in the key and are unaffected.
        """
        if not conversation_id:
            return False
        if self._allow_group_rooms and conversation_id in self._allowed_rooms:
            return True
        return bool(principal) and principal.lower() in self._allowed

    # -- Lifecycle ----------------------------------------------------------
    async def connect(self) -> None:
        await self._client.start()

    async def disconnect(self) -> None:
        await self._client.close()

    # -- Inbound adapter ----------------------------------------------------
    def authorize(self, msg: InboundMessage) -> bool:
        """Email allow-list, deny-by-default. Empty allow-list authorizes nobody."""
        allowed = bool(msg.user_id) and msg.user_id.lower() in self._allowed
        if not allowed:
            # Audit ALL denials (including empty/missing user_id) so
            # deny-by-default is observable, mirroring the other transports.
            sel().log_api_access(
                caller=msg.user_id or "unknown",
                operation="webex_transport.authorize",
                outcome="denied",
                source="webex",
            )
        return allowed

    async def receive(self, raw_envelope: Any) -> None:
        """Normalize -> authorize -> dispatch.

        The low-level client hydrates activity events into ``WebexInbound``;
        this adapter maps that onto the neutral ``InboundMessage``, enforces
        deny-by-default auth + the room gate (``room_permitted``), and hands the
        richer ``WebexInbound`` (carrying ``room_id``) to the turn dispatcher.
        """
        if not isinstance(raw_envelope, WebexInbound):
            return
        inbound = raw_envelope
        # A file-only message is still a message: an uncaptioned screenshot has
        # no text, and dropping it would leave the sender watching a successful
        # send that the agent was never told about. A card press likewise carries
        # no text — its content is the press.
        if not inbound.text and not inbound.file_urls and inbound.card_inputs is None:
            return
        if not self.room_permitted(inbound):
            return
        msg = InboundMessage(
            channel_type="webex",
            user_id=inbound.person_email,
            conversation_id=inbound.room_id,
            text=inbound.text,
            thread_id=inbound.parent_id or None,
            attachments=list(inbound.file_urls),
            is_mention=bool(inbound.mentioned_people),
        )
        if not self.authorize(msg):
            return
        if inbound.room_type == ROOM_GROUP:
            self._audit_unmentioned_group(inbound)
        if self._dispatch is not None:
            # Received from a person: its start is FOREGROUND (kiro_crew.start_priority).
            inbound.person_origin = True
            await self._dispatch(inbound)

    def _audit_unmentioned_group(self, inbound: WebexInbound) -> None:
        """Record a space message Webex delivered without the bot's @mention.

        Records only, enforces nothing: the caller dispatches the message either
        way. Not recorded: a card press (it carries no mentions), an unknown bot
        id (it proves nothing), and anything while the audit log is not warm
        (building it here would read files on the event loop).
        """
        try:
            bot_id = getattr(self._client, "bot_person_id", None)
            if inbound.card_inputs is not None or not bot_id or bot_id in inbound.mentioned_people:
                return
            if not sel_is_warm():
                logger.debug("webex: unmentioned-group audit not written: SEL not warm")
                return
            sel().log_api_access(
                caller="webex",
                operation="webex_transport.receive",
                outcome="delivered_without_bot_mention",
                source="webex",
                resources=f"room_type={inbound.room_type} room={inbound.room_id}",
            )
        except Exception as exc:
            # A failed record must never stop the message it describes. Only the
            # error's type is logged: its text could quote the room id.
            logger.debug("webex: the unmentioned-group audit failed (%s)", type(exc).__name__)

    def room_permitted(self, inbound: WebexInbound) -> bool:
        """Whether this ROOM may be answered in. Fail-closed, and audited.

        Two independent gates, and a group message must clear BOTH this and the
        sender's email allow-list. A direct room is always permitted (it is the
        1:1 space with an allow-listed person). A group space is permitted only
        when the operator opted in AND named that space, because a reply there is
        visible to every member — including people the email allow-list excludes.
        Turning the switch on alone therefore grants nothing.

        Expressed as positive membership rather than ``room_type != "direct"``:
        a Webex room type this code does not know about must not inherit whatever
        a direct room gets.

        ONE rule for every envelope, including an Adaptive Card press. A press
        reports no ``roomType`` on the wire, so the client resolves it before
        dispatch (``_room_type_of``) rather than letting this gate special-case
        it: a second branch here would have to guess, and a guess that admits a
        press by room id alone drops every DM press the moment a space is named
        while admitting a space press the group switch never enabled.
        """
        if inbound.room_type == ROOM_DIRECT:
            return True
        permitted = (
            inbound.room_type == ROOM_GROUP
            and self._allow_group_rooms
            and inbound.room_id in self._allowed_rooms
        )
        if not permitted:
            sel().log_api_access(
                caller=inbound.person_email or "unknown",
                operation="webex_transport.receive",
                outcome="denied_room_not_permitted",
                source="webex",
                # The room id is the one thing an operator needs from this record:
                # a Webex room id is an opaque blob with no UI that shows it, so
                # adding the bot and being denied once is how they learn the id to
                # paste into the allow-list.
                resources=f"room_type={inbound.room_type or 'unknown'} room={inbound.room_id}",
            )
        return permitted
