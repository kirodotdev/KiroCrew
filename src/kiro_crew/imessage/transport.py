"""Layer 1 -- iMessage as a concrete ``MessagingTransport``.

Wraps :class:`IMessageClient` (the local ``imsg`` bridge) in the
channel-neutral transport contract, so the iMessage channel rides the shared
``TurnDriver`` (credential/exfil redaction + tool-approval ladder + SEL audit)
instead of a hand-rolled turn loop.

Dependency direction is ``imessage -> messaging`` (allowed); the neutral
``messaging`` package never imports ``imessage``.

Access control here is stricter than on the bot channels, because the identity
on the other end is a phone number rather than a workspace member:

* **Handle allowlist, deny-by-default.** An empty allowlist authorizes nobody.
  There is no org boundary to fall back on -- anyone who knows the user's
  number can send to it.
* **Own messages are ignored**, on two signals rather than one. The watch is an
  all-chat stream and sees the agent's own replies; without this the channel
  answers itself in a loop. The bridge's ``is_from_me`` covers the rows it has
  already attributed to us, and the client's ledger of what it sent covers the
  self-chat case, where the allow-listed handle is the identity the agent sends
  as and that flag is not dependable on its own.
* **DM only, fail closed.** A reply in a group chat would deliver tool output
  to members who are not on the allowlist, the same reasoning that makes every
  channel's non-DM path opt-in. Telegram and Webex can lift theirs because each
  pairs a per-room session with an explicit room allow-list; this bridge has
  neither, so DM-only is the whole gate rather than its default.
* **Unauthorized inbound is dropped with no reply**, so an unknown sender
  learns nothing about what they reached.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Iterable

from kiro_crew.imessage.client import (
    IMessageClient,
    IMessageInbound,
    normalize_handle,
    redact_handle,
)
from kiro_crew.messaging.transport import (
    ConfiguredChannelTarget,
    InboundMessage,
    MessagingTransport,
    TransportCapabilities,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

DispatchFn = Callable[[IMessageInbound], Awaitable[None]]

# iMessage publishes no maximum message length, and this field is a claim other
# code trusts (the dashboard mirror leg chunks against it), so it is declared
# conservatively rather than guessed high: under-declaring costs an extra
# message, over-declaring risks a send the platform silently refuses. It is a
# deliverability-safe chunk size, not a measured platform cap.
IMESSAGE_SAFE_MESSAGE_CHARS = 4000

# How many of the Mac's own addresses ``receive`` remembers. An account has a
# handful (a phone number, an iCloud email, maybe one more), and only rows the
# Mac received can add one, so the cap is memory hygiene, not a defence.
OWN_HANDLES_MAX = 16
# Longest address kept: an email address is at most 254 characters and a phone
# number far shorter, so anything longer is not an address and is not retained.
OWN_HANDLE_MAX_CHARS = 254

# Nothing about a sent iMessage can be changed after the fact -- no edit, no
# reactions, no tappable choices -- so the only progress affordance is the
# typing indicator, which the renderer drives directly rather than through a
# capability flag. Group chats and attachments are out of scope for v1, and
# session resume is not honoured because inbound routing keys off the handle
# rather than a mirrored session binding.
#
# ``returns_message_id=False``: the bridge reports a sent message's GUID only
# best-effort, so a delivered send can answer with an empty id. Every real
# failure raises out of ``IMessageClient.send`` instead, which makes "nothing
# raised" the delivery signal here, as on WeCom and Feishu.
IMESSAGE_CAPABILITIES = TransportCapabilities(
    streaming=False,
    edit=False,
    reactions=False,
    files_inbound=False,
    files_outbound=False,
    rich_blocks=False,
    threads=False,
    max_message_chars=IMESSAGE_SAFE_MESSAGE_CHARS,
    max_buttons=0,
    supports_proactive_send=True,
    supports_session_resume=False,
    returns_message_id=False,
)


def allowed_handles_from_config(entries: object) -> list[str] | None:
    """Normalize ``imessage.allowed_handles`` to the handles to admit.

    The live reload path's reading of that field's shape, used by
    ``IMessageTransport.reconfigure``. Every entry runs through
    :func:`normalize_handle` (the same normalization inbound handles get, so a
    differently-formatted phone number still matches) and anything that
    normalizes to nothing is dropped. Returns ``None`` when the whole value is
    not a list, and ``reconfigure`` then keeps the roster it already holds.

    Boot does not come through here: ``maybe_start_imessage`` in
    ``imessage/gateway.py`` passes the parsed config's list to the
    ``IMessageTransport`` constructor, which runs the same
    :func:`normalize_handle` pass itself. Config load already reads a non-list
    roster as empty, so at boot a malformed roster admits nobody.
    """
    if not isinstance(entries, list):
        return None
    return [n for h in entries if isinstance(h, str) and (n := normalize_handle(h))]


class IMessageTransport(MessagingTransport):
    """Concrete iMessage transport over the local ``imsg`` bridge."""

    channel_type = "imessage"

    def __init__(
        self,
        client: IMessageClient,
        *,
        allowed_handles: Iterable[str] = (),
        dispatch: DispatchFn | None = None,
        stored_handle: Callable[[str], str] | None = None,
    ) -> None:
        self._client = client
        # Deny-by-default: freeze the normalized allow-list so it cannot
        # mutate under an in-flight decision.
        self._allowed: frozenset[str] = frozenset(
            normalized for h in allowed_handles if (normalized := normalize_handle(h))
        )
        self._dispatch = dispatch
        #: The Mac's own addresses, oldest first: every destination of a row the
        #: Mac received. A sender cannot choose it, so only the account's own
        #: aliases land here. See ``_attribute_to_destination``.
        self._own_handles: dict[str, None] = {}
        #: How many addresses the ``OWN_HANDLES_MAX`` cap has dropped.
        self._own_handles_evicted = 0
        #: Handles a live reload took off the allow-list and none has put back:
        #: a removal revokes the address, so it is never rerouted to another one.
        self._revoked: frozenset[str] = frozenset()
        #: How each allowed sender's latest own row spelled its handle. The session
        #: key keeps the spelling, so ``_stored_handle`` is asked for this one first.
        self._spelling: dict[str, str] = {}
        self._stored_handle = stored_handle or (lambda handle: handle)
        self.capabilities = IMESSAGE_CAPABILITIES

    @property
    def client(self) -> IMessageClient:
        """The underlying bridge client (held + exposed, not hidden)."""
        return self._client

    # -- Live config ---------------------------------------------------------
    def reconfigure(self, section: Any) -> None:
        """Adopt a reloaded ``imessage`` config section's allow-list.

        Called by the dispatcher's config applier when ``config.json`` changes
        under ``imessage``, so an allow-list edit from the dashboard, the CLI or
        ``$EDITOR`` takes effect on the next message instead of the next
        restart. The roster is rebuilt with the same :func:`normalize_handle`
        pass the constructor applies at boot, and the frozenset is REPLACED
        wholesale (never mutated) so an in-flight ``authorize`` keeps reading
        one consistent set.

        An EMPTY list is adopted, because an empty roster denies everyone here
        and adopting it is the fail-closed direction -- it is how an operator
        shuts the channel's inbound off without stopping it. A roster that is
        not a list keeps the PREVIOUS value and logs at WARNING. Each roster
        change is SEL-audited by count, not by handle: a handle is a phone
        number.

        Only the allow-list is pushed. ``imessage.service`` and
        ``imessage.db_path`` are boot-only: the bridge client binds both at
        construction, so the channel registry restarts the channel in process
        for those instead.
        """
        handles = allowed_handles_from_config(getattr(section, "allowed_handles", None))
        if handles is None:
            logger.warning(
                "imessage: allowed_handles is not a list in the reloaded config; keeping the "
                "previous allow-list (%d handle(s))",
                len(self._allowed),
            )
            return
        new_allowed = frozenset(handles)
        if new_allowed == self._allowed:
            return
        added = len(new_allowed - self._allowed)
        removed = len(self._allowed - new_allowed)
        self._revoked = (self._revoked | (self._allowed - new_allowed)) - new_allowed
        self._allowed = new_allowed
        logger.info("imessage: allow-list reloaded (+%d/-%d handle(s))", added, removed)
        if not new_allowed:
            logger.warning(
                "imessage: allowed_handles is now empty — every inbound message is refused"
            )
        sel().log_api_access(
            caller="config",
            operation="imessage_transport.reconfigure",
            outcome="allow_list_changed",
            source="imessage",
            resources=f"added={added} removed={removed} size={len(new_allowed)}",
        )

    # -- Tier-1 core --------------------------------------------------------
    async def send_message(
        self, conversation_id: str, content: str, thread_id: str | None = None
    ) -> str:
        return await self._client.send(conversation_id, content)

    async def resolve_conversation(self, user_id: str) -> str:
        # The handle IS the conversation: the bridge's send path takes a
        # recipient handle and opens or reuses the 1:1 chat itself.
        return user_id

    async def fetch_history(
        self, conversation_id: str, thread_id: str | None = None
    ) -> list[InboundMessage]:
        # Sessions persist via conversation_log instead. Reading history back
        # out of the Messages database would also pull in messages the user
        # never addressed to the agent.
        return []

    def configured_targets(self) -> list[ConfiguredChannelTarget]:
        return [
            ConfiguredChannelTarget(f"user:{handle}", f"iMessage · {handle}")
            for handle in sorted(self._allowed)
        ]

    async def resolve_configured_target(self, target_id: str) -> tuple[str, str | None] | None:
        kind, separator, value = target_id.partition(":")
        if kind != "user" or not separator or normalize_handle(value) not in self._allowed:
            return None
        return await self.resolve_conversation(value), None

    # -- Outbound authorization --------------------------------------------
    def may_send_to(
        self, conversation_id: str, thread_id: str | None = None, *, principal: str = ""
    ) -> bool:
        """Re-check the handle roster before a proactive send. Fails closed.

        Answerable exactly because the handle IS the conversation here, so a
        persisted link carries the same principal ``authorize`` checks -- and it
        is normalized the same way, so a link stored in one spelling
        (``+1 555 0100``) still matches a roster entry in another.
        """
        handle = normalize_handle(conversation_id)
        return bool(handle) and handle in self._allowed

    # -- Lifecycle ----------------------------------------------------------
    async def connect(self) -> None:
        await self._client.start()

    async def disconnect(self) -> None:
        await self._client.close()

    # -- Inbound adapter ----------------------------------------------------
    def authorize(self, msg: InboundMessage) -> bool:
        """Handle allow-list, deny-by-default. Empty allow-list authorizes nobody."""
        handle = normalize_handle(msg.user_id)
        allowed = bool(handle) and handle in self._allowed
        if not allowed:
            # Audit ALL denials (including an empty handle) so deny-by-default
            # is observable, mirroring the other transports.
            sel().log_api_access(
                caller=redact_handle(msg.user_id),
                operation="imessage_transport.authorize",
                outcome="denied",
                source="imessage",
            )
        return allowed

    def _note_own_handle(self, inbound: IMessageInbound) -> None:
        """Remember the received row's destination as one of the Mac's addresses."""
        destination = normalize_handle(inbound.destination)
        if not destination:
            return
        if len(destination) > OWN_HANDLE_MAX_CHARS:
            logger.warning(
                "imessage: ignoring a %d-character destination; not kept as the Mac's address",
                len(destination),
            )
            return
        self._own_handles.pop(destination, None)
        self._own_handles[destination] = None
        while len(self._own_handles) > OWN_HANDLES_MAX:
            self._own_handles.pop(next(iter(self._own_handles)))
            self._own_handles_evicted += 1
            if self._own_handles_evicted == 1:
                # Once per transport: a dropped address can stop a misfiled
                # text being answered, so the operator gets told why.
                logger.warning(
                    "imessage: more than %d of the Mac's addresses seen; forgetting the oldest",
                    OWN_HANDLES_MAX,
                )

    def _attribute_to_destination(self, inbound: IMessageInbound) -> None:
        """File a text the owner sent to the Mac under the owner's handle.

        When the owner's iPhone and the Mac share one Apple Account, Messages
        sometimes writes the owner's text into the chat of the Mac's own address:
        the row's sender is that address and its destination is the owner's
        handle. Read as it stands, the allow-list drops it, and a reply to the
        sender would go back to the Mac. So when the sender is not allowed, is an
        address the Mac has received texts at, and the destination is allowed,
        the row is the destination's: same session, and the reply goes there.

        A stranger cannot reach this: their address is never the destination of
        a row the Mac received, so it is never in ``_own_handles``. Nor can a
        handle a live reload removed (``_revoked``): the removal revokes it.
        Each rewrite is audited with both addresses redacted, since
        ``authorize`` then sees only the destination.
        """
        sender = normalize_handle(inbound.handle)
        destination = normalize_handle(inbound.destination)
        if sender in self._allowed:
            self._spelling[sender] = inbound.handle
            return
        if (
            sender
            and destination
            and sender != destination
            and sender not in self._revoked
            and sender in self._own_handles
            and destination in self._allowed
        ):
            sel().log_api_access(
                caller=redact_handle(inbound.handle),
                operation="imessage_transport.receive",
                outcome="attributed_to_destination",
                source="imessage",
                resources=f"destination={redact_handle(inbound.destination)}",
            )
            inbound.handle = self._stored_handle(
                self._spelling.get(destination, inbound.destination)
            )
            # A direct chat's identifier is the other party's handle, so this
            # is the owner's chat, where the reply goes.
            inbound.typing_selector = {"chat_identifier": inbound.handle}

    async def receive(self, raw_envelope: Any) -> None:
        """Normalize -> authorize -> dispatch.

        The client parses a bridge watch notification into
        :class:`IMessageInbound`; this adapter maps that onto the neutral
        ``InboundMessage``, enforces own-message suppression,
        direct-chats-only and deny-by-default auth, then hands the richer
        ``IMessageInbound`` (carrying the chat selector) to the dispatcher.
        """
        if not isinstance(raw_envelope, IMessageInbound):
            return
        inbound = raw_envelope
        # The all-chat watch echoes the agent's own replies back. Not a
        # security denial -- just this channel's own traffic -- so it is
        # dropped without an audit event, which would otherwise log one entry
        # per outbound message.
        if inbound.is_from_me:
            return
        self._note_own_handle(inbound)
        if not inbound.text:
            return
        # DM only, fail closed: replying in a group chat would expose tool
        # output to members who are not on the allow-list.
        if inbound.is_group:
            sel().log_api_access(
                caller=redact_handle(inbound.handle),
                operation="imessage_transport.receive",
                outcome="denied_group_chat",
                source="imessage",
            )
            return
        self._attribute_to_destination(inbound)
        msg = InboundMessage(
            channel_type="imessage",
            user_id=inbound.handle,
            conversation_id=inbound.handle,
            text=inbound.text,
            thread_id=None,
        )
        if not self.authorize(msg):
            return
        # LAST gate, and its position is load-bearing in both directions.
        #
        # After `is_from_me`, because a copy the bridge already attributes to us
        # must not consume the ledger record that the UNattributed echo needs --
        # consuming it there would restore the loop while looking fixed.
        #
        # After the group and allow-list gates, because this one has a side
        # effect: it consumes the record. A row that is going to be dropped
        # anyway -- a group message, an unlisted sender -- must not be able to
        # spend the record on its way out, or the real echo that follows finds
        # nothing and is answered.
        #
        # `is_from_me` alone cannot carry this: in a self-chat the allow-listed
        # sender IS the identity the agent replies as, and the bridge writes that
        # flag asynchronously (its 500ms watch debounce exists so a correction
        # can land first). See `is_own_echo`.
        if self._client.is_own_echo(inbound):
            return
        if self._dispatch is not None:
            # Received from a person: its start is FOREGROUND (kiro_crew.start_priority).
            inbound.person_origin = True
            await self._dispatch(inbound)
