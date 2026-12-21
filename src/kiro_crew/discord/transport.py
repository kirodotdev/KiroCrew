"""Layer 1 -- Discord as a concrete :class:`MessagingTransport`.

Wraps the low-level :class:`DiscordClient` (Gateway WebSocket + REST) in the
channel-neutral transport contract, so the Discord channel rides the shared
``TurnDriver`` (credential/exfil redaction + tool-approval ladder + SEL audit)
instead of a hand-rolled turn loop.

Dependency direction is ``discord -> messaging`` (allowed); the neutral
``messaging`` package never imports ``discord``.

Security: :meth:`authorize` is **deny-by-default**. A Discord bot can be DM'd
by anyone who shares a server with it, so an empty ``allowed_user_ids`` MUST
authorize nobody. Guild traffic additionally requires either an exact thread-ID
allow-list match or an approved channel whose message can be promoted into a
new thread; turns never run directly in a normal guild channel.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import dataclass
from typing import Any

from kiro_crew.discord.client import (
    DISCORD_CHUNK_LIMIT,
    DiscordClient,
    DiscordInbound,
    SendPermission,
)
from kiro_crew.messaging.identity import channel_inbound_permitted
from kiro_crew.messaging.outbound_files import ExtractLimits, OutboundFile
from kiro_crew.messaging.tables import TABLE_POLICY_AUTO
from kiro_crew.messaging.transport import (
    ConfiguredChannelTarget,
    InboundMessage,
    MessagingTransport,
    TransportCapabilities,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: The thread kinds ``create_thread_from_message`` produces: an announcement
#: thread (10) under an announcement channel, a public thread (11) otherwise.
#: A private thread (12) is never opened by ``auto_thread``, so it is never
#: re-admitted as one.
_AUTO_THREAD_TYPES = frozenset({10, 11})
#: A forum (or media) channel's post is a public thread (11).
_FORUM_POST_TYPE = 11


def _coerce_snowflakes(value: object) -> frozenset[str] | None:
    """Rebuild one Discord id allow-list from a reloaded config value.

    The ONE reading of these fields' shape for the live path, so a reload can
    never coerce differently from the constructor: every entry becomes a
    snowflake STRING (matching ``InboundMessage.user_id`` and the raw channel
    ids), blanks are dropped and duplicates collapse. Returns ``None`` when the
    value is not a list, so the caller keeps the previous set rather than
    silently changing who is authorized.
    """
    if not isinstance(value, list):
        return None
    return frozenset(str(v).strip() for v in value if v is not None and str(v).strip())


def resolve_owner_id(configured: str, allowed_user_ids: Collection[str]) -> str:
    """The Discord owner's user id, or ``""`` when nobody is the owner.

    ``discord.owner_id`` names the owner when it is set, and only while that id is
    also on ``allowed_user_ids``: the setting picks the owner among the admitted
    users and never admits anyone. Unset, the single-user rule holds: exactly one
    allowed user is the owner, and none or several leave nobody. The one reading
    of the owner for Discord: session resume, the owner-DM reopen and
    :meth:`DiscordTransport.explicit_owner_target` all call it.
    """
    # Imported here: ``messaging.commands`` reaches the cron and taskrunner stack.
    from kiro_crew.messaging.commands import channel_owner

    return channel_owner(allowed_user_ids, owner=configured) or ""


@dataclass
class DiscordInboundMessage(InboundMessage):
    """Inbound message enriched with the raw Discord message id so a mid-turn
    steer can ack via reaction on the user's message (mirrors Telegram).

    Discord-local: the neutral ``InboundMessage`` stays unchanged; consumers
    read the id via ``getattr(msg, "message_id", "")``.
    """

    message_id: str = ""
    # Id of the message this one replies to, or "". With the channel id it names a
    # bridged approval note a reply answers (notifications bridge, B4g).
    reply_to_message_id: str = ""


# A dispatch callback consumes a normalized, already-authorized message and
# drives a turn. The gateway supplies the real implementation; its result is
# ignored, so a dispatcher's own ``handle_message`` can be wired as it is.
DispatchFn = Callable[[InboundMessage], Awaitable[object]]

# Discord's capabilities: edit-based streaming, a 2000-char cap (we chunk at
# 1900 for headroom), up to 5 buttons per action row, emoji reactions (steer-ack
# receipts and the phase ladder), native markdown rendering, and allow-listed server
# threads (represented by Discord as channels). Single source of truth for the
# renderer's degradation decisions.
DISCORD_CAPABILITIES = TransportCapabilities(
    streaming=True,
    edit=True,
    # Two readers: the mid-turn steer-ack receipt (add_reaction on the user's own
    # message) and the renderer's phase ladder, which checks this flag before it
    # arms. A capability is a claim other code trusts, so both are named here.
    reactions=True,
    # Both directions are wired: attachments are ingested
    # (discord/attachments.py), and a sealed segment's local images are uploaded
    # as multipart attachments (renderer -> client.send_message_with_files). The
    # renderer READS files_outbound before extracting, so this flag is the switch
    # rather than a description of one.
    files_inbound=True,
    files_outbound=True,
    rich_blocks=False,
    threads=True,
    # Discord renders pipe tables literally. ``auto`` keeps grids only when
    # they fit a phone-sized monospace viewport and cards wider tables.
    table_mode=TABLE_POLICY_AUTO,
    max_message_chars=DISCORD_CHUNK_LIMIT,
    # 125 = TOTAL interactive choices: up to 20 show as buttons, and a longer
    # list as five string selects of 25 (renderer_components.MAX_OPTION_CHOICES,
    # the platform max the renderer ships). Enforced via apply_options_cap in
    # the renderer; overflow degrades to a numbered text list.
    max_buttons=125,
    supports_proactive_send=True,
    # The one transport whose inbound path resolves the mirror binding: a message
    # in a bound conversation routes to the owning session via
    # `DiscordSessionResume.resumed_session`, so a dashboard connect here can
    # honestly claim `accepts_inbound`.
    supports_session_resume=True,
)


class DiscordTransport(MessagingTransport):
    """Concrete Discord transport over the low-level ``DiscordClient``."""

    channel_type = "discord"

    def __init__(
        self,
        client: DiscordClient,
        *,
        allowed_user_ids: Iterable[str] = (),
        allowed_thread_ids: Iterable[str] = (),
        allowed_channel_ids: Iterable[str] = (),
        auto_thread: bool = True,
        on_thread_created: Callable[[str], None] | None = None,
        dispatch: DispatchFn | None = None,
        owner_id: str = "",
    ) -> None:
        self._client = client
        # Deny-by-default: freeze both allow-lists as snowflake strings so they
        # cannot mutate under an in-flight authorization decision.
        self._allowed: frozenset[str] = frozenset(str(u) for u in allowed_user_ids)
        # ``discord.owner_id`` as configured; it admits nobody (see
        # ``explicit_owner_target``).
        self._owner_id = owner_id if isinstance(owner_id, str) else ""
        # Mutable: an approved user's message in an allowed channel can promote
        # itself into a brand-new thread at runtime (see ``receive`` below), and
        # that thread must immediately become valid for the user's own follow-up
        # replies -- not just for button interactions (tracked separately on the
        # dispatcher's own allow-set). A frozenset here would silently strand
        # every reply the user sends into the thread the bot just created.
        self._allowed_threads: set[str] = {str(t) for t in allowed_thread_ids}
        # The subset of ``_allowed_threads`` that came from config.json, so a
        # reload can replace those without dropping the threads this process
        # promoted at runtime (see ``reconfigure``).
        self._configured_threads: frozenset[str] = frozenset(self._allowed_threads)
        # Thread ids an operator removed from ``allowed_thread_ids`` on a live
        # reload. ``readmit_own_thread`` refuses them, so a revoked bot-opened
        # thread does not come back on the next message. In memory only: a
        # restart forgets it, like every other runtime grant here.
        self._revoked_threads: set[str] = set()
        self._allowed_channels: frozenset[str] = frozenset(str(c) for c in allowed_channel_ids)
        self._auto_thread = auto_thread
        self._on_thread_created = on_thread_created
        self._dispatch = dispatch
        self.capabilities = DISCORD_CAPABILITIES
        # The rosters live here, and the REST ladder's waits live in the client, so
        # the client is handed the predicate rather than a copy of the rosters.
        # Installed here and not in the gateway so a transport built anywhere -- a
        # unit harness included -- carries the same mid-send contract.
        client.still_permitted = self._still_may_send_to

    @property
    def client(self) -> DiscordClient:
        """The underlying Gateway/REST client (held + exposed, not hidden)."""
        return self._client

    # -- Live config ---------------------------------------------------------
    def reconfigure(self, section: Any) -> None:
        """Adopt a reloaded ``discord`` section's authorization fields.

        Called by the dispatcher's config applier when ``config.json`` changes
        under ``discord``, so an allow-list edit from the dashboard, the CLI or
        ``$EDITOR`` takes effect on the next message instead of the next restart.
        Each id set is rebuilt with the SAME snowflake-string coercion the
        constructor applies and replaced wholesale so an in-flight ``authorize``
        keeps reading one consistent set.

        ``_allowed_threads`` is UNIONED with the configured list rather than
        replaced, because a thread the bot created at runtime is not in
        ``config.json`` and dropping it would strand every follow-up reply the
        user sends into it. A thread an operator REMOVES from the config is
        still dropped, so the reload narrows as intended; only ids this process
        promoted itself survive. A removed id is also remembered as revoked, so
        ``readmit_own_thread`` cannot add it back until this process restarts
        or the operator lists it again.

        Fails closed on shape: a field that is not a list keeps the PREVIOUS
        value and logs at WARNING (a malformed ``allowed_user_ids`` also keeps
        the previous ``owner_id``), and ``auto_thread`` must be a bool. Allow-list
        changes are SEL-audited by COUNT (the receive path audits its own
        outcomes on the same channel); ids are never logged.
        """
        users = _coerce_snowflakes(getattr(section, "allowed_user_ids", None))
        if users is None:
            # The owner moves only with a valid roster, as the dispatcher's
            # ``!sessions`` owner does, so both keep one previous answer.
            logger.warning(
                "discord: allowed_user_ids is not a list in the reloaded config; keeping the "
                "previous allow-list (%d id(s)) and owner",
                len(self._allowed),
            )
            users = self._allowed
        else:
            owner = getattr(section, "owner_id", "")
            self._owner_id = owner if isinstance(owner, str) else ""
        if users != self._allowed:
            added, removed = len(users - self._allowed), len(self._allowed - users)
            self._allowed = users
            logger.info("discord: allow-list reloaded (+%d/-%d id(s))", added, removed)
            sel().log_api_access(
                caller="config",
                operation="discord_transport.reconfigure",
                outcome="allow_list_changed",
                source="discord",
                resources=f"added={added} removed={removed} size={len(users)}",
            )
        channels = _coerce_snowflakes(getattr(section, "allowed_channel_ids", None))
        if channels is None:
            logger.warning(
                "discord: allowed_channel_ids is not a list in the reloaded config; keeping the "
                "previous %d entry(ies)",
                len(self._allowed_channels),
            )
        elif channels != self._allowed_channels:
            self._allowed_channels = channels
            logger.info("discord: channel allow-list reloaded (%d channel(s))", len(channels))
            sel().log_api_access(
                caller="config",
                operation="discord_transport.reconfigure",
                outcome="channel_allow_list_changed",
                source="discord",
                resources=f"size={len(channels)}",
            )
        threads = _coerce_snowflakes(getattr(section, "allowed_thread_ids", None))
        if threads is None:
            logger.warning(
                "discord: allowed_thread_ids is not a list in the reloaded config; keeping the "
                "previous %d entry(ies)",
                len(self._allowed_threads),
            )
        else:
            dropped = self._configured_threads - threads
            self._revoked_threads = (self._revoked_threads | dropped) - threads
            promoted = self._allowed_threads - self._configured_threads
            merged = set(threads) | promoted
            if merged != self._allowed_threads:
                self._allowed_threads = merged
                logger.info("discord: thread allow-list reloaded (%d thread(s))", len(merged))
                sel().log_api_access(
                    caller="config",
                    operation="discord_transport.reconfigure",
                    outcome="thread_allow_list_changed",
                    source="discord",
                    resources=f"size={len(merged)} runtime={len(promoted)}",
                )
            self._configured_threads = frozenset(threads)
        auto_thread = getattr(section, "auto_thread", None)
        if not isinstance(auto_thread, bool):
            logger.warning(
                "discord: auto_thread is not a bool in the reloaded config; keeping %r",
                self._auto_thread,
            )
        elif auto_thread != self._auto_thread:
            self._auto_thread = auto_thread
            logger.info("discord: auto_thread flipped to %r via config reload", auto_thread)

    @property
    def dispatcher(self) -> Any:
        """The ``DiscordDispatcher`` whose bound ``handle_message`` was wired
        as ``dispatch``, or ``None`` when unwired (tests) or wired to a plain
        function.

        Public surface for out-of-band injectors (AutoNudge fire path, the
        REST loop-create endpoint): they need the dispatcher's authorization
        and session-key contract (``is_authorized`` / ``current_session_key``
        / ``handle_message``), and this property is the one sanctioned way to
        reach it — reaching into ``_dispatch`` from outside this class is a
        rename-away from silently killing active loops.
        """
        return getattr(self._dispatch, "__self__", None)

    # -- Tier-1 core --------------------------------------------------------
    async def send_message(
        self, conversation_id: str, content: str, thread_id: str | None = None
    ) -> str:
        mid = await self._client.send_message(conversation_id, content)
        return str(mid or "")

    async def send_document(
        self,
        conversation_id: str,
        file: OutboundFile,
        *,
        caption: str = "",
        thread_id: str | None = None,
    ) -> str:
        """Send one validated file, keeping its admitted name. Returns the message id.

        The transport-level upload verb, and the name-preserving counterpart of the
        renderer's extraction upload (``DiscordClient.send_message_with_files``),
        whose sanitizer is aimed at LLM-authored reference paths and would deliver
        ``report.pdf`` as ``report.bin``. A caller here has already gated the name
        (``file_send``), so the real basename is pinned onto the multipart part.
        ``file`` carries validated bytes (the ``OutboundFile`` contract — the path
        is provenance, never re-opened).

        ``thread_id``, when present, IS the destination: a Discord thread's
        snowflake is its channel id, which is why the persisted link is built as
        ``ChannelLink("discord", channel_id=...)`` with no thread id at all (see
        :meth:`may_send_to`). The parameter exists for cross-transport parity, and
        honouring it costs nothing because the value it would carry is a channel.
        """
        mid = await self._client.send_document(
            thread_id or conversation_id,
            file,
            caption=caption or None,
        )
        return str(mid or "")

    async def outbound_image_limits(
        self, conversation_id: str, thread_id: str | None = None
    ) -> ExtractLimits | None:
        """The renderer's own budgets: it uploads into any conversation it answers."""
        from kiro_crew.discord.renderer import _UPLOAD_LIMITS

        return _UPLOAD_LIMITS

    async def send_outbound_image(
        self, conversation_id: str, file: OutboundFile, *, thread_id: str | None = None
    ) -> bool:
        """Send one extracted image through the renderer's own multipart call.

        Not :meth:`send_document`: that pins the real basename for a name
        ``file_send`` already gated, while this name comes from LLM-authored
        reply text and gets the sanitized one, as on the renderer path.
        """
        mid = await self._client.send_message_with_files(thread_id or conversation_id, "", [file])
        return bool(mid)

    async def resolve_conversation(self, user_id: str) -> str:
        # Proactive sends need a DM channel; the client's create_dm_channel
        # POSTs /users/@me/channels to create (or return) it for a user id.
        return await self._client.create_dm_channel(user_id)

    async def fetch_history(
        self, conversation_id: str, thread_id: str | None = None
    ) -> list[InboundMessage]:
        # Sessions persist via conversation_log instead (mirrors Telegram).
        return []

    def configured_targets(self) -> list[ConfiguredChannelTarget]:
        targets = [
            ConfiguredChannelTarget(f"user:{user_id}", f"Discord DM · {user_id}")
            for user_id in sorted(self._allowed)
        ]
        targets.extend(
            ConfiguredChannelTarget(f"thread:{thread_id}", f"Discord thread · {thread_id}")
            for thread_id in sorted(self._allowed_threads)
        )
        return targets

    def explicit_owner_target(self) -> str | None:
        """``discord.owner_id``'s DM target; ``None`` when unset, ``""`` when not allow-listed."""
        if not self._owner_id:
            return None
        owner = resolve_owner_id(self._owner_id, self._allowed)
        return f"user:{owner}" if owner else ""

    def may_resume_from(self, conversation_id: str, thread_id: str | None = None) -> bool:
        """Only the owner's own DM may drive a dashboard session inbound.

        A tie to an allowed thread or to another allow-listed user's DM stays
        outbound only: each is read by someone who is not the owner, and an
        inbound tie would let them run turns in the owner's chat and answer its
        approvals. The DM is placed by the client's own pairing
        (:meth:`direct_peer_of`), which ``resolve_conversation`` has just recorded
        for a ``user:`` target; a thread is never paired.
        """
        if thread_id is not None:
            return False
        owner = resolve_owner_id(self._owner_id, self._allowed)
        return bool(owner) and self.direct_peer_of(conversation_id) == owner

    async def resolve_configured_target(self, target_id: str) -> tuple[str, str | None] | None:
        kind, separator, value = target_id.partition(":")
        if not separator or not value:
            return None
        if kind == "user" and value in self._allowed:
            return await self.resolve_conversation(value), None
        if kind == "thread" and value in self._allowed_threads:
            # Keep outbound dashboard links on the same disclosure boundary as
            # inbound guild traffic: an allow-listed snowflake is not enough
            # if Discord reports that it is a normal shared channel.
            if await self._client.is_thread_channel(value):
                return value, None
        return None

    async def resolve_configured_target_without_side_effects(
        self, target_id: str
    ) -> tuple[str, str | None] | None:
        """Place a configured target from the client's records alone.

        ``resolve_configured_target`` POSTs ``/users/@me/channels`` for a
        ``user:`` target, which CREATES the DM. A caller deciding whether a
        Conductor may mirror there has to answer before that side effect: a
        refused link must not leave a new conversation behind. A user this
        process has not paired reads ``None``; the caller refuses rather than
        opening the DM to find out. The real resolution still runs after the
        audience check and still verifies a thread's channel type.
        """
        kind, separator, value = target_id.partition(":")
        if not separator or not value:
            return None
        if kind == "user" and value in self._allowed:
            channel_id = self._client.cached_dm_channel_for_user(value)
            return (channel_id, None) if channel_id else None
        if kind == "thread" and value in self._allowed_threads:
            return value, None
        return None

    # -- Outbound authorization --------------------------------------------
    def may_send_to(
        self, conversation_id: str, thread_id: str | None = None, *, principal: str = ""
    ) -> bool:
        """Re-check the roster the ROUTE belongs to. Fails closed on both.

        Discord keeps two rosters because it has two audiences, so this dispatches
        on the route rather than testing one id against the wrong set.

        A **thread** route is recognised by its conversation id being in
        ``_allowed_threads``, the same set ``receive`` gates inbound on. Matched on
        the conversation id and NOT on ``thread_id``: a Discord thread's snowflake IS
        its channel id, and the persisted link is built as
        ``ChannelLink("discord", channel_id=...)`` with no thread id at all, so a
        check keyed on ``thread_id`` never fires and every thread would fall to the
        DM arm and be refused for want of a principal. Snowflakes are unique, so a
        DM channel id cannot collide into this set.

        Consulting the thread set keeps outbound exactly as tight as inbound, which
        also settles the auto-created case: those ids are registered in memory only,
        so after a restart such a thread cannot drive a turn either, and
        continuing to post into it would make outbound the more permissive of the two.
        A thread REMOVED from the roster falls through to the DM arm, where a forum
        session key names no principal, so revocation still refuses it.

        A **DM** route is checked against ``_allowed`` via *principal*, and refuses
        when there is none. The conversation id cannot answer that one: a DM link
        persists the channel id returned by ``create_dm_channel``, which is
        unrelated to the user snowflake the roster holds, and re-deriving the
        pairing is a POST a synchronous per-send seam cannot make. So with no
        principal there is nothing left to consult, and an unidentifiable DM
        recipient is exactly the case that must not be waved through: this is a
        network egress boundary, and the caller audits the refusal.

        Two routes name no peer in their session KEY. A dashboard-born session
        mirrored into a DM is served anyway, from the record the GATEWAY wrote when
        it admitted the mirror: the link carries the peer (``ChannelLink.principal``)
        under a MAC the gateway alone can mint (``mirror_admission``, keyed from the
        sandbox-masked token signing key over the session key and the whole
        location), and the ladder hands that peer in here as *principal* only when
        the MAC verifies. The session map is writable by in-sandbox code, so an
        unsigned or rewritten row -- one pointed at another user's DM, or given
        another user's name -- fails verification and is refused, and a key rotation
        refuses every such mirror until it is re-linked. This transport's own pairing
        (:meth:`direct_peer_of`) is read as well, as defense in depth: when the client
        knows which user a channel belongs to and that disagrees with the record, the
        record loses; when it knows nothing (a DM this process has not opened or seen,
        the ordinary state right after a restart) the verified record stands, which is
        what keeps this check admitting the mirror across a restart with no inbound
        message. One residual is the REST ladder's own mid-send re-check
        (:meth:`_still_may_send_to`), which reads the pairing alone: a send that hits
        one of the ladder's waits before the pairing is re-learned is still refused
        there, while a send that never waits is delivered. The
        route that stays refused is a ``unified`` DM bucket bound from inside the
        channel, whose link records no peer. Refusing costs an unattended notice
        there and is the correct trade: that bucket deliberately collapses SEVERAL
        peers into one session, so nothing available to this seam establishes which
        of them the link currently points at. Sessions under the default
        ``per-channel-peer`` scope carry their peer in the key and are unaffected.
        """
        if not conversation_id:
            return False
        if conversation_id in self._allowed_threads:
            return True
        return bool(principal) and principal in self._allowed

    def _still_may_send_to(self, channel_id: str) -> SendPermission:
        """May a channel the REST ladder already started sending to still be
        written to? Fails closed. Installed on the client as
        ``still_permitted``.

        The ladder asks this after each of its own waits, holding a channel id and
        nothing else, so this answers strictly what a channel id can settle and
        refuses when even that much is missing. Three arms decide everything a
        channel id can decide:

        * an id on the thread roster, or on the shared-channel roster, passes --
          the same sets ``receive`` gates inbound on and :meth:`may_send_to`
          consults, so a destination an operator withdraws stops being written to
          mid-send. Both CURRENT rosters are read first, so moving an id between
          ``allowed_thread_ids`` and ``allowed_channel_ids`` reads as the
          reclassification it is rather than as a withdrawal;
        * an id paired with a DM peer is decided on THAT peer, so the roster is
          asked about the one user the message would actually reach. Every writer of
          that pairing is DM-gated, which is what makes the pairing's presence a
          reliable statement that the id is a DM channel and not a guild one;
        * anything left is REFUSED. An id on no roster is either withdrawn or never
          admitted, and a DM channel whose peer is not derivable here -- the DM
          roster is keyed by the peer's user id while a DM link persists the channel
          id ``create_dm_channel`` returned, and the pairing is not re-derivable
          synchronously -- cannot be told from a withdrawn one. At a network egress
          boundary "cannot tell" reads as no. Asking instead whether the roster
          admits ANYBODY would let one remaining peer authorize a different, revoked
          one.

        A refusing final arm is what keeps this short: an id no roster and no pairing
        can place is refused by it, so a separate record of what was once admitted
        would answer after the same refusal and change nothing.

        The cost of that last arm is an unattended proactive DM whose destination was
        read back from a link written before a restart, and which served one of the
        ladder's waits: it is refused rather than delivered. The alternative is
        delivering to a peer whose authorization may already be gone, which is the
        thing this exists to stop. A caller that needs the send to survive can re-open
        the DM through ``create_dm_channel``, which establishes the pairing.

        Each refusal names its OWN ground, because only here can the two be told
        apart: a peer the roster refuses is a withdrawal, while an id nothing
        can place is a destination this process cannot attribute. The caller reports
        whichever it is, so an operator reading a dropped notification is not told a
        policy changed when none did.
        """
        if not channel_id:
            return SendPermission.unattributable()
        if channel_id in self._allowed_threads:
            return SendPermission.allow()
        if channel_id in self._allowed_channels:
            return SendPermission.allow()
        peer = self._client.cached_dm_recipient(channel_id)
        if peer is not None:
            if peer in self._allowed:
                return SendPermission.allow()
            return SendPermission.revoked()
        return SendPermission.unattributable()

    def direct_peer_of(self, conversation_id: str) -> str:
        """The user this DM channel belongs to, from the client's own pairing alone.

        A Discord DM link persists the channel id ``create_dm_channel`` returned,
        which is unrelated to the user snowflake, so the peer has to come from the
        record that call (and an authorized inbound DM or button press) leaves --
        ``cached_dm_recipient``, the same pairing :meth:`_still_may_send_to`
        decides on. Every writer of that pairing is DM-gated, so an answer is also
        the statement that the id is a DM channel and not a guild one; a guild
        channel or thread id is never paired and reads ``""``.

        This is what the per-send recipient leg reads as defense in depth for a
        dashboard-born session's mirror: the gateway-signed record on the link names
        the peer, and when this pairing knows the channel too the two must agree --
        a disagreement refuses the send, whatever the record says.

        Session control's owner-DM predicate (``owner_dm_refusal``) reads the same
        answer to place a dashboard tab's mirror as the owner's own DM, and refuses
        on ``""``: a DM opened before a restart stays refused THERE until the
        pairing is learned again, while the recipient leg below admits it.

        In-process only, by the pairing's own contract: a DM opened before a
        restart names nobody until the bot re-opens it or the peer writes into it,
        and the reader treats ``""`` as "not on record" rather than as a
        contradiction -- the verified record stands at the recipient leg, so a
        restart costs no admission there (the mid-send re-check, which reads this
        pairing alone, can still refuse a send that waits before it is re-learned).
        """
        if not conversation_id:
            return ""
        return self._client.cached_dm_recipient(conversation_id) or ""

    # -- Lifecycle ----------------------------------------------------------
    async def connect(self) -> None:
        await self._client.start()

    async def disconnect(self) -> None:
        await self._client.close()

    # -- Restart recovery of auto-created threads ---------------------------
    async def readmit_own_thread(self, thread_id: str, caller: str) -> bool:
        """Re-admit a thread ``auto_thread`` opened outside this process's record.

        That is a thread opened before this process started, or the one a
        thread create whose response was lost left behind. An auto-created
        thread is admitted in memory only, so a restart forgets it. Rather than
        persist that grant in a file local code could write, the same decision
        is re-derived from Discord itself: the thread is admitted again only
        when Discord reports that THIS bot opened it, as a
        public or announcement thread (the only kinds
        ``create_thread_from_message`` makes), under a channel that is in
        ``allowed_channel_ids`` right now. That is exactly the set of threads
        the running process would already hold, minus any whose parent channel
        an operator has since removed, so nothing is admitted that the
        pre-restart process would have refused.

        ``caller`` must be on the user roster too, and both rosters are read
        AFTER the lookup, so a reload that removes the sender or the parent
        while the call is in flight refuses the grant. The grant is
        SEL-audited like the original (``thread_reauthorized``) and pushed to
        the dispatcher's copy through the same callback. Fails closed on an
        unknown bot identity, a failed lookup or any mismatch. A thread an
        operator removed from ``allowed_thread_ids`` on a live reload is
        refused too (checked before and after the lookup), so a revocation
        holds until the next restart.

        The same lookup admits a **forum post**, which no other path can: a
        post's messages carry the post's own thread id, never the forum's, and a
        person opens it, not this bot. It is admitted (``forum_post_authorized``)
        when it is a public thread, its parent is in ``allowed_channel_ids`` AND
        Discord reports that parent as a forum or media channel, the post's
        opener is on the user roster, and ``auto_thread`` is on (with it off an
        allowed channel gets no reply, and a forum is no exception) -- the
        opener and ``auto_thread`` re-read, with the others, after both
        lookups. Once admitted it is held like a thread this bot opened: a live
        reload keeps it, the next restart re-derives it, and removing its id
        from ``allowed_thread_ids`` revokes it.
        """
        if not thread_id or thread_id in self._allowed_threads:
            return bool(thread_id)
        if thread_id in self._revoked_threads:
            return False
        bot_user_id = getattr(self._client, "bot_user_id", "")
        if not bot_user_id or not self._allowed_channels:
            return False
        origin = await self._client.thread_origin(thread_id)
        if origin is None or origin.parent_id not in self._allowed_channels:
            return False
        if origin.owner_id == bot_user_id and origin.channel_type in _AUTO_THREAD_TYPES:
            operation, outcome = "discord_transport.auto_thread", "thread_reauthorized"
        elif (
            # A forum post: the post IS the thread, and a person opens it, so
            # the parent forum is the allowed channel and the opener must be
            # an allowed user. A post an outsider opened stays refused even
            # when an allowed user replies in it. The parent's TYPE is
            # confirmed through Discord, so a person's thread under an allowed
            # TEXT channel is refused as before. With ``auto_thread`` off an
            # allowed channel gets no reply, and a forum's posts are no exception.
            self._auto_thread
            and origin.channel_type == _FORUM_POST_TYPE
            and origin.owner_id in self._allowed
            and await self._client.is_forum_channel(origin.parent_id)
        ):
            operation, outcome = "discord_transport.forum_post", "forum_post_authorized"
        else:
            return False
        # Every roster is read again AFTER the last lookup, so a reload that
        # removes the sender, the post's opener, the parent or the thread, or
        # turns ``auto_thread`` off, while a call is in flight refuses the grant.
        if (
            thread_id in self._revoked_threads
            or caller not in self._allowed
            or origin.parent_id not in self._allowed_channels
            or (
                outcome == "forum_post_authorized"
                and (origin.owner_id not in self._allowed or not self._auto_thread)
            )
        ):
            return False
        self._allowed_threads.add(thread_id)
        sel().log_api_access(
            caller=caller or "unknown",
            operation=operation,
            outcome=outcome,
            source="discord",
            resources=f"channel={origin.parent_id},thread={thread_id}",
        )
        if self._on_thread_created is not None:
            self._on_thread_created(thread_id)
        return True

    # -- Inbound adapter ----------------------------------------------------
    def authorize(self, msg: InboundMessage) -> bool:
        """Owner-only, deny-by-default. Empty allow-list authorizes nobody."""
        allowed = bool(msg.user_id) and msg.user_id in self._allowed
        if not allowed:
            # Audit ALL denials (including empty/missing user_id) so
            # deny-by-default is observable, mirroring TelegramTransport.
            sel().log_api_access(
                caller=msg.user_id or "unknown",
                operation="discord_transport.authorize",
                outcome="denied",
                source="discord",
            )
        return allowed

    async def receive(self, raw_envelope: Any) -> None:
        """Normalize -> authorize -> dispatch.

        The low-level client's Gateway loop normalizes MESSAGE_CREATE into
        ``DiscordInbound``; this adapter maps that onto the neutral
        ``InboundMessage``, enforces deny-by-default auth, and hands an
        authorized message to the turn dispatcher. Attachment-only messages
        continue through the same authorized path; sticker-only messages do not.
        """
        if not isinstance(raw_envelope, DiscordInbound):
            return
        inbound = raw_envelope
        if not inbound.text and not inbound.attachments:
            return
        thread_id: str | None = None
        conversation_id = inbound.channel_id
        if inbound.guild_id:
            # Discord's guild intents deliver every visible channel message.
            # Unrelated chatter is expected background traffic, not a security
            # event: discard it silently unless an approved user tried to use
            # an unapproved thread. Messages in configured threads still pass
            # through the normal user authorization audit below.
            if inbound.channel_id in self._allowed_channels:
                if inbound.user_id not in self._allowed:
                    # Reuse the normal denial audit without creating a shared
                    # channel thread for an unauthorized sender.
                    self.authorize(
                        DiscordInboundMessage(
                            channel_type="discord",
                            user_id=inbound.user_id,
                            conversation_id=inbound.channel_id,
                            text=inbound.text,
                        )
                    )
                    return
                if not self._auto_thread or not inbound.message_id:
                    return
                # Re-check the same runtime channels-governance gate that
                # ``DiscordDispatcher.handle_message`` enforces, but *before* the
                # REST call below: creating the thread is itself a visible,
                # irreversible side effect (a real public thread appears in the
                # server), so a policy that denies Discord inbound after connect
                # must stop it from happening at all -- not just stop the turn
                # that would have followed it.
                if not await channel_inbound_permitted("discord"):
                    sel().log_api_access(
                        caller=inbound.user_id,
                        operation="discord_transport.receive",
                        outcome="denied_by_channels_governance",
                        source="discord",
                    )
                    return
                title = " ".join(inbound.text.split())[:90] or "Kiro Crew"
                created = await self._client.create_thread_from_message(
                    inbound.channel_id, inbound.message_id, title
                )
                # ``""``: Discord already holds a thread for this message, at the
                # message's id. It is adopted through the checks a restart uses,
                # but not once that id is admitted: then this message was already
                # dispatched, or a post in the new thread was admitted first.
                # Refusing both keeps one message from being answered twice.
                if (
                    created == ""
                    and inbound.message_id not in self._allowed_threads
                    and await self.readmit_own_thread(inbound.message_id, inbound.user_id)
                ):
                    created = inbound.message_id
                elif not created:
                    sel().log_api_access(
                        caller=inbound.user_id,
                        operation="discord_transport.receive",
                        outcome="thread_create_failed",
                        source="discord",
                    )
                    return
                else:
                    # Authorize the thread transport-side FIRST: this is the set
                    # ``receive`` itself checks for every subsequent message
                    # (`elif inbound.channel_id not in self._allowed_threads` below).
                    # The dispatcher's own copy (button interactions) is updated via
                    # the callback right after.
                    #
                    # Audited because this is a GRANT, not a denial: a new authorized
                    # disclosure boundary appears at runtime, readable by every member
                    # who can view the thread, and every refusal on this path already
                    # leaves a record. Without it the audit log shows the turns that
                    # ran in the thread but never the decision that admitted it, so
                    # reconstructing which surfaces the agent was reachable in means
                    # inferring it from traffic.
                    #
                    # The set is deliberately unbounded: each entry is a thread an
                    # ALREADY-approved user created, and evicting one would silently
                    # stop answering in a conversation they are still holding: worse
                    # than the memory, which is bounded in practice by that user's
                    # own thread count.
                    self._allowed_threads.add(created)
                    sel().log_api_access(
                        caller=inbound.user_id,
                        operation="discord_transport.auto_thread",
                        outcome="thread_authorized",
                        source="discord",
                        resources=f"channel={inbound.channel_id},thread={created}",
                    )
                    if self._on_thread_created is not None:
                        self._on_thread_created(created)
                thread_id = created
                conversation_id = created
            elif inbound.channel_id not in self._allowed_threads:
                # Only an approved sender can cost a REST lookup here, so
                # background chatter in unrelated threads stays network-free.
                # This is also where a post in an allowed forum is admitted.
                if inbound.user_id not in self._allowed:
                    return
                if not await self.readmit_own_thread(inbound.channel_id, inbound.user_id):
                    sel().log_api_access(
                        caller=inbound.user_id,
                        operation="discord_transport.receive",
                        outcome="denied_unapproved_thread",
                        source="discord",
                    )
                    return
                thread_id = inbound.channel_id
            else:
                thread_id = inbound.channel_id
        msg = DiscordInboundMessage(
            channel_type="discord",
            user_id=inbound.user_id,
            conversation_id=conversation_id,
            text=inbound.text,
            thread_id=thread_id,
            message_id=inbound.message_id,
            reply_to_message_id=inbound.reply_to_message_id,
            attachments=list(inbound.attachments),
        )
        if not self.authorize(msg):
            return
        if not inbound.guild_id:
            # An authorized DM names its peer, and the reply goes to this same
            # channel without ever opening it, so this is the one point the
            # pairing can be learned for the inbound direction. Guild channels
            # are excluded: their ids are decided by the channel rosters, not by
            # a peer.
            self._client.remember_dm_recipient(inbound.channel_id, inbound.user_id)
        if thread_id and not await self._client.is_thread_channel(thread_id):
            sel().log_api_access(
                caller=inbound.user_id,
                operation="discord_transport.receive",
                outcome="denied_non_thread_channel",
                source="discord",
            )
            return
        if self._dispatch is not None:
            # Received from a person: its start is FOREGROUND (kiro_crew.start_priority).
            msg.person_origin = True
            await self._dispatch(msg)
