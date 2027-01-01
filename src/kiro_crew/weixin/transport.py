"""Layer 1 -- Weixin (iLink) as a concrete :class:`MessagingTransport`.

Wraps the low-level :class:`WeixinClient` (iLink long-poll + send) in the
channel-neutral transport contract so the Weixin channel rides the shared
``TurnDriver`` instead of a hand-rolled loop. Dependency direction is
``weixin -> messaging`` (allowed); ``messaging`` never imports ``weixin``.

Security: :meth:`authorize` is **deny-by-default**. ``dm_policy=open`` serves
any DM; ``allowlist`` restricts to configured user ids; ``disabled`` serves
nobody. An unconfigured transport (empty allow-list under ``allowlist``)
authorizes nobody.

SCAFFOLD NOTES / TODO:
  * Inbound media (image/voice/file) IS decrypted and ingested -- see
    ``weixin/media.py`` (CDN + AES-128-ECB) and ``weixin/attachments.py``
    (shared ingest adapter). Inbound VIDEO is rejected with a visible note
    BEFORE any download (``messaging/attachments.py`` classifies and refuses it
    ahead of the fetch), so it costs no CDN round trip. Outbound, an inline image
    reference in a reply is sent as a picture, and a ``file_send`` file through
    :meth:`WeixinTransport.send_document` (both upload in ``weixin/media_upload.py``).
  * Outbound chunking goes through ``renderer.render_chunks``, the Markdown-
    and fence-aware splitter.
  * Group delivery is intentionally unsupported for now (iLink bot identities
    rarely receive group events); DM-only, matching Hermes' practical default.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
import mimetypes
import os
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.config.sections import _coerce_opaque_str_ids
from kiro_crew.messaging.outbound_files import OutboundFile
from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime
from kiro_crew.messaging.tables import TABLE_POLICY_NATIVE
from kiro_crew.messaging.transport import (
    ConfiguredChannelTarget,
    InboundMessage,
    MessagingTransport,
    TransportCapabilities,
)
from kiro_crew.platform import redact_via_context
from kiro_crew.security import refuses
from kiro_crew.sel import sel
from kiro_crew.weixin.client import (
    BACKOFF_DELAY_SECONDS,
    INBOUND_MEDIA_ITEM_TYPES,
    ITEM_TEXT,
    MAX_CONSECUTIVE_FAILURES,
    MESSAGE_DEDUP_TTL_SECONDS,
    RATE_LIMIT_ERRCODE,
    RETRY_DELAY_SECONDS,
    SESSION_EXPIRED_ERRCODE,
    SYNC_ANSWERED_IDS_CAP,
    ContextTokenStore,
    SyncCursorStore,
    WeixinClient,
    protocol_error_code,
)
from kiro_crew.weixin.commands import parse_command
from kiro_crew.weixin.media_upload import MAX_IMAGE_BYTES, upload_file, upload_image
from kiro_crew.weixin.renderer import WEIXIN_CHUNK_LIMIT, render_chunks

logger = logging.getLogger(__name__)

#: The dispatch callback. It may return the session key a message was steered
#: into (folded into a running turn), which the checkpoint then waits on.
DispatchFn = Callable[[InboundMessage], Awaitable["str | bool | None"]]

#: How often a steered message checks whether the turn it was folded into is
#: over. It waits with no timeout: that turn is really in flight, and the wait
#: ends with the task on shutdown.
STEER_WAIT_POLL_SECS = 0.25

#: Backoff for re-dispatching a message the shutdown gate refused unspooled:
#: first delay, and the ceiling it doubles up to.
REFUSED_RETRY_FIRST_SECS = 2.0
REFUSED_RETRY_MAX_SECS = 60.0

#: The DM policies :meth:`WeixinTransport.authorize` implements. A reloaded value
#: outside this set is REFUSED rather than adopted, so a typo in ``config.json``
#: cannot land a policy the authorize ladder would fall through on.
WEIXIN_DM_POLICIES = frozenset(("open", "allowlist", "disabled"))

#: Cap on :attr:`WeixinTransport._known_users`, the LRU of recently-seen DM peers
#: learned from inbound traffic. Under ``dm_policy="open"`` the key space is every
#: user who ever messaged the bot, so the map is bounded to the most recent peers
#: to stop it growing for the life of the gateway process. A named constant so the
#: value is explicit; the sibling ``wecom/transport.py`` peer set (``_warm_chats``)
#: is bounded the same way by ``WECOM_WARM_CHATS_MAX``.
KNOWN_USERS_CAP = 512

#: Longest ``from_user_id`` kept in :attr:`WeixinTransport._known_users`. A longer
#: id is still served, just not remembered as a recent peer -- the point is only
#: to keep the per-entry key size bounded so the 512-entry cap is a bound on bytes
#: retained, not merely on entry count. It is a retention ceiling, NOT a claim
#: about the real iLink id length, so it never drops or truncates a message.
MAX_RETAINED_USER_ID_LEN = 256

#: Wait after iLink answers with its frequency limit (``RATE_LIMIT_ERRCODE``).
_RATE_LIMIT_BACKOFF_SECS = 30

# iLink renders Markdown natively; DM-only; no threads. ``files_inbound=True``
# because inbound image/voice/file items are downloaded from the WeChat CDN and
# AES-128-ECB decrypted (weixin/media.py) then handed to the shared attachment
# pipeline (weixin/attachments.py). ``files_outbound=True`` because the renderer
# uploads a local image reference in a reply as a picture (getuploadurl +
# encrypted CDN upload, weixin/media_upload.py); ``send_document`` uploads a
# ``file_send`` file the same way. send_message stays text only.
WEIXIN_CAPABILITIES = TransportCapabilities(
    streaming=False,
    edit=False,
    reactions=False,
    files_inbound=True,
    files_outbound=True,
    rich_blocks=False,
    threads=False,
    # iLink clients render Markdown natively, tables included -- which is why
    # weixin/renderer.py preserves them instead of flattening.
    table_mode=TABLE_POLICY_NATIVE,
    native_tables=True,
    max_message_chars=WEIXIN_CHUNK_LIMIT,
    max_buttons=0,
    supports_proactive_send=True,
)


def _chunk(text: str, limit: int = WEIXIN_CHUNK_LIMIT) -> list[str]:
    """Deprecated shim -> the Markdown-aware ``renderer.render_chunks``."""
    return render_chunks(text, limit)


def _message_id(raw_envelope: dict[str, Any]) -> str:
    """The envelope's message id, the dedupe key; ``""`` when it carries none."""
    return str(
        raw_envelope.get("message_id")
        or raw_envelope.get("msg_id")
        or raw_envelope.get("client_id")
        or ""
    )


def _answered_key(msg_id: str) -> str:
    """The fixed-length form an answered id is kept and saved in: 16 hex characters.

    The envelope's id has no length limit, so the checkpoint keeps a short hash
    of it instead; redelivered messages are matched on the same hash.
    """
    return hashlib.sha256(msg_id.encode("utf-8")).hexdigest()[:16]


@dataclass
class _Batch:
    """One getupdates reply: its cursor, its turns still running, and the ids they answered.

    ``senders`` holds, per sender, the arrival numbers of this batch's messages
    not yet finished.
    """

    cursor: str
    pending: set["asyncio.Task[None]"] = field(default_factory=set)
    answered: list[str] = field(default_factory=list)
    senders: dict[str, set[int]] = field(default_factory=dict)


class WeixinTransport(MessagingTransport):
    """Concrete Weixin transport over the low-level ``WeixinClient``."""

    channel_type = "weixin"

    def __init__(
        self,
        client: WeixinClient,
        *,
        account_id: str,
        ctx_store: ContextTokenStore,
        allowed_user_ids: Iterable[str] = (),
        dm_policy: str = "allowlist",
        dispatch: DispatchFn | None = None,
        cursor_store: SyncCursorStore | None = None,
        session_busy: Callable[[str], bool] | None = None,
    ) -> None:
        self._client = client
        self._account_id = account_id
        self._ctx = ctx_store
        self._allowed: frozenset[str] = frozenset(str(u) for u in allowed_user_ids)
        # LRU of recently-seen DM peers, learned from inbound traffic and bounded
        # to KNOWN_USERS_CAP so it cannot grow for the gateway's life under
        # dm_policy="open". It only advertises recent peers as proactive-send
        # targets (configured_targets / resolve_configured_target): an evicted peer
        # drops out of those until it writes again, so a proactive send addressed
        # to it is unavailable in that window. It never affects authorization --
        # may_send_to consults _allowed ALONE -- and the peer returns to the set
        # the moment it writes again.
        self._known_users: OrderedDict[str, None] = OrderedDict()
        # Count of peers the cap has evicted from _known_users. Consumed by
        # configured_targets() (which discloses the overflow once per snapshot)
        # and by resolve_configured_target() (whose refusal names the truncation
        # instead of reusing the "never configured" reason), so a truncated tail
        # does not read as a population that never named those peers. Required by
        # the a-bound-bounds-every-field-it-retains review rule.
        self._known_users_evicted = 0
        self._dm_policy = dm_policy
        self._dispatch = dispatch
        self.capabilities = WEIXIN_CAPABILITIES
        self._poll_task: asyncio.Task[None] | None = None
        # The turns the poll started: each runs on its own task so the next
        # getupdates (a /stop, another sender) goes out while a turn is live.
        self._dispatch_tasks: set[asyncio.Task[None]] = set()
        # One idle waiter per session a message was steered into, shared by every
        # follow-up steered there, and what it settles once the session is idle:
        # (batch, sender, answered key) per follow-up (see _settle_when_idle).
        self._idle_waiters: dict[str, asyncio.Task[None]] = {}
        self._idle_entries: dict[str, list[tuple[_Batch, str, int, str]]] = {}
        # Arrival number of the next dispatched message, across batches.
        self._arrivals = 0
        # The getupdates cursor resumes from the last run's checkpoint (loaded in
        # connect()), so a restart does not poll with an empty cursor and replay
        # answered messages. ``_sync_buf`` is the live cursor; the checkpoint is
        # the cursor of the newest batch whose messages, and every earlier
        # batch's, have all finished. ``_batches`` holds the batches not yet
        # covered, oldest first; ``_saved`` is what is on disk.
        self._cursor_store = cursor_store
        self._sync_buf = ""
        self._checkpoint = ""
        self._batches: list[_Batch] = []
        self._saved: tuple[str, tuple[str, ...]] = ("", ())
        self._checkpoint_lock = asyncio.Lock()
        self._answered_before: frozenset[str] = frozenset()
        self._carry_answered: list[str] = []
        # Whether a session still runs a turn (the shared session manager's
        # ``is_busy``, which every channel's turns count toward); a steered
        # message is answered only once its session is idle (see _run_dispatch).
        self._session_busy = session_busy
        self._seen: dict[str, float] = {}
        self._running = False
        # Optional observer called with (connected, error) when the poll loop
        # dies without a shutdown — lets the gateway keep the dashboard badge
        # truthful after boot (mirrors DiscordClient.on_state_change).
        self.on_state_change: Callable[[bool, str], None] | None = None

    @property
    def client(self) -> WeixinClient:
        return self._client

    # -- Live config -----------------------------------------------------------
    def reconfigure(self, section: Any) -> None:
        """Adopt a reloaded ``weixin`` config section's authorization fields.

        Called by the dispatcher's config applier so a roster or policy edit from
        the dashboard, the CLI or ``$EDITOR`` takes effect on the next inbound
        message instead of the next restart. The allow-list is rebuilt through
        :func:`_coerce_opaque_str_ids` -- iLink ids are opaque (``wxid_…``,
        ``<hex>@im.bot``), so the digit-only coercion would silently empty the
        list and, under the deny-by-default policy, lock every sender out.

        Fails closed on shape: a policy outside the three known values, or a
        roster that is not a list, keeps the PREVIOUS value and logs at WARNING.
        Both fields are authorization boundaries, so each change is SEL-audited
        by count and by policy NAME -- never by id.
        """
        raw_ids = getattr(section, "allowed_user_ids", None)
        if not isinstance(raw_ids, (list, tuple)):
            logger.warning(
                "weixin: allowed_user_ids is not a list in the reloaded config; keeping the "
                "previous allow-list (%d id(s))",
                len(self._allowed),
            )
        else:
            new_allowed = frozenset(_coerce_opaque_str_ids(list(raw_ids)))
            if new_allowed != self._allowed:
                added = len(new_allowed - self._allowed)
                removed = len(self._allowed - new_allowed)
                self._allowed = new_allowed
                logger.info("weixin: allow-list reloaded (+%d/-%d id(s))", added, removed)
                sel().log_api_access(
                    caller="config",
                    operation="weixin_transport.reconfigure",
                    outcome="allow_list_changed",
                    source="weixin",
                    resources=f"added={added} removed={removed} size={len(new_allowed)}",
                )
        policy = getattr(section, "dm_policy", None)
        if policy not in WEIXIN_DM_POLICIES:
            logger.warning(
                "weixin: dm_policy %r in the reloaded config is not one of %s; keeping %r",
                policy,
                "/".join(sorted(WEIXIN_DM_POLICIES)),
                self._dm_policy,
            )
        elif policy != self._dm_policy:
            previous, self._dm_policy = self._dm_policy, policy
            logger.warning("weixin: dm_policy reloaded: %s -> %s", previous, policy)
            sel().log_api_access(
                caller="config",
                operation="weixin_transport.reconfigure",
                outcome="dm_policy_changed",
                source="weixin",
                resources=f"from={previous} to={policy}",
            )

    # -- Tier-1 core -----------------------------------------------------------
    async def send_message(
        self, conversation_id: str, content: str, thread_id: str | None = None
    ) -> str:
        ctx_token = self._ctx.get(self._account_id, conversation_id)
        last = ""
        # OFF the loop, like the renderer's own send: the split grades credential seams.
        parts = await asyncio.to_thread(_chunk, content, WEIXIN_CAPABILITIES.max_message_chars)
        for i, part in enumerate(parts):
            if i:
                await asyncio.sleep(0.3)  # avoid iLink rate-limit drops
            client_id = uuid.uuid4().hex
            await self._client.send_message(
                to=conversation_id, text=part, context_token=ctx_token, client_id=client_id
            )
            last = client_id
        return last

    async def send_document(
        self,
        conversation_id: str,
        document: OutboundFile,
        *,
        caption: str = "",
        thread_id: str | None = None,
    ) -> str:
        """Deliver ONE ``file_send`` file into a Weixin DM; return the message's client id.

        Resolved by ``upload_destination.resolve_channel`` and called by
        ``api_channel_upload_file``; iLink has no threads, so *thread_id* is unused.
        *document* carries the bytes the file_send gates validated; its path
        supplies only the file name, screened as ``file_send`` screens a name before
        anything is uploaded, and is never re-opened. A file named as an
        image whose bytes are a raster image within :data:`MAX_IMAGE_BYTES` goes
        as a picture, as an inline image in a reply does; anything else as a file
        message under its name.

        Re-decided against the live ``dm_policy`` at the send (:meth:`may_send_to`):
        a peer off the roster raises before anything is uploaded, and again after
        the upload, since a reload can revoke it during that await. Every failed
        step raises. A non-empty *caption* follows as a text message once the file
        landed; it is best-effort, so a failed caption is logged and the file still
        counts as delivered.
        """
        if not self.may_send_to(conversation_id):
            raise RuntimeError("Weixin delivers files only to a peer the DM policy allows")
        data = document.data
        if not data:
            raise RuntimeError("Weixin does not send an empty file")
        file_name = os.path.basename(document.path) or "file"
        if await asyncio.to_thread(refuses, file_name, redact_via_context):
            raise RuntimeError("Weixin does not send a file whose name contains sensitive content")
        as_picture = (
            (mimetypes.guess_type(file_name)[0] or "").startswith("image/")
            and sniff_raster_mime(data[:SNIFF_BYTES]) is not None
            and len(data) <= MAX_IMAGE_BYTES
        )
        if as_picture:
            item = await upload_image(self._client, to_user_id=conversation_id, data=data)
        else:
            item = await upload_file(
                self._client, to_user_id=conversation_id, data=data, file_name=file_name
            )
        if not self.may_send_to(conversation_id):
            raise RuntimeError("the Weixin peer left the DM policy during the upload")
        ctx_token = self._ctx.get(self._account_id, conversation_id)
        client_id = uuid.uuid4().hex
        if as_picture:
            await self._client.send_image(
                to=conversation_id, image_item=item, context_token=ctx_token, client_id=client_id
            )
        else:
            await self._client.send_file(
                to=conversation_id, file_item=item, context_token=ctx_token, client_id=client_id
            )
        if caption:
            await asyncio.sleep(0.3)  # avoid iLink rate-limit drops
            try:
                if self.may_send_to(conversation_id):
                    await self.send_message(conversation_id, caption)
                else:
                    logger.warning("weixin send_document: peer left the DM policy before caption")
            except Exception:
                logger.warning("weixin send_document: caption was not delivered", exc_info=True)
        return client_id

    async def resolve_conversation(self, user_id: str) -> str:
        # iLink DM: the conversation id IS the peer's user id.
        return user_id

    async def fetch_history(
        self, conversation_id: str, thread_id: str | None = None
    ) -> list[InboundMessage]:
        # iLink getupdates has no history paging; sessions persist elsewhere.
        return []

    def configured_targets(self) -> list[ConfiguredChannelTarget]:
        identities = self._allowed | set(self._known_users)
        targets = [
            ConfiguredChannelTarget(f"user:{user_id}", f"Weixin DM · {user_id}")
            for user_id in sorted(identities)
        ]
        if self._known_users_evicted:
            # Say the overflow out loud ONCE per snapshot: past KNOWN_USERS_CAP the
            # least-recent learned peers have been evicted, so this list is a
            # truncated tail, not the full set of peers ever seen. Without this a
            # reader cannot tell a capped roster from one that simply never named
            # those peers. The sentinel is unavailable, so it is never a send
            # target. The label states the roster is truncated, not a distinct-peer
            # count -- peers rotating past the cap raise the eviction tally without
            # the live set changing size.
            targets.append(
                ConfiguredChannelTarget(
                    "weixin:known-users-overflow",
                    f"Weixin · recent-peer list truncated at the {KNOWN_USERS_CAP}-peer cap",
                    available=False,
                    unavailable_reason="known_users_truncated",
                )
            )
        return targets

    async def resolve_configured_target(self, target_id: str) -> tuple[str, str | None] | None:
        kind, separator, value = target_id.partition(":")
        identities = self._allowed | set(self._known_users)
        if kind != "user" or not separator or value not in identities:
            if self._known_users_evicted and kind == "user" and separator and value:
                # The roster is a truncated tail, so a refusal here may be an
                # evicted recent peer rather than one never configured. Name THAT
                # (a property of the set), without claiming this specific id was
                # evicted -- an unknown id and an evicted one are indistinguishable
                # once the id is gone, and remembering evicted ids to tell them
                # apart would reintroduce the unbounded growth the cap removes.
                # caller is a FIXED transport identity, never the target id: SEL
                # redacts resources/operation/error but NOT caller_identity, so a
                # credential-shaped id in caller would persist verbatim.
                sel().log_api_access(
                    caller="weixin",
                    operation="weixin_transport.resolve_configured_target",
                    outcome="unresolved_target_roster_truncated",
                    source="weixin",
                    resources=f"known_users_truncated=true cap={KNOWN_USERS_CAP}",
                )
            return None
        return await self.resolve_conversation(value), None

    # -- Outbound authorization --------------------------------------------
    def may_send_to(
        self, conversation_id: str, thread_id: str | None = None, *, principal: str = ""
    ) -> bool:
        """Re-decide a proactive send under the live ``dm_policy``. Fails closed.

        The iLink conversation id IS the peer's user id, so this asks the same
        question :meth:`authorize` asks and answers it the same way -- including
        denying an unrecognized policy rather than falling through to ``open``.

        Deliberately consults ``_allowed`` ALONE, unlike
        ``resolve_configured_target``, which also accepts ``_known_users``. That
        set is learned from inbound traffic, so honouring it here would let a peer
        who spoke once keep receiving proactive messages after being taken off the
        roster -- which is the exact revocation this check exists to enforce.
        """
        if not conversation_id:
            return False
        if self._dm_policy == "open":
            return True
        if self._dm_policy == "allowlist":
            return conversation_id in self._allowed
        return False

    # -- Lifecycle -------------------------------------------------------------
    async def connect(self) -> None:
        await self._client.connect()
        # Off-loop: reads and JSON-parses the persisted peer-token file, which
        # grows with the number of DM peers. Doing it inline would stall gateway
        # startup (and the heartbeat) behind unbounded disk I/O.
        await asyncio.to_thread(self._ctx.restore, self._account_id)
        if self._cursor_store is not None:
            cursor, answered = await asyncio.to_thread(self._cursor_store.load, self._account_id)
            self._sync_buf = self._checkpoint = cursor
            self._saved = (cursor, tuple(answered))
            # Messages past the checkpoint that the last run already answered:
            # iLink redelivers them from the checkpoint, and they must not run
            # again. Checked for this process's life (at most
            # SYNC_ANSWERED_IDS_CAP ids), not the 300 s window, because the first
            # poll can come late; and kept, and saved, until the whole replay has
            # drained (see _commit_checkpoint), so neither a timed-out poll nor an
            # earlier batch finishing can drop the id of a later redelivered message.
            self._answered_before = frozenset(answered)
            self._carry_answered = list(answered)
        self._running = True
        self._poll_task = asyncio.create_task(self._poll_loop())
        self._client._poll_task = self._poll_task

    async def disconnect(self) -> None:
        self._running = False
        if self._poll_task is not None:
            self._poll_task.cancel()
        await self._client.close()

    async def _poll_loop(self) -> None:
        """Long-poll ``getupdates`` and dispatch each inbound message."""
        cancelled = False
        try:
            await self._poll_forever()
        except asyncio.CancelledError:
            # Task cancellation IS the production shutdown path: gateway
            # teardown cancels the poll task without calling ``disconnect()``,
            # so ``_running`` alone cannot distinguish teardown from death.
            cancelled = True
            raise
        finally:
            # Reached on a normal return and on a non-cancel escape alike: a
            # loop that ended any way other than cancellation/shutdown means
            # inbound is dead. Make that loud (default log level is WARNING)
            # and flip the dashboard badge, which otherwise reports the
            # startup outcome forever.
            if not cancelled and self._running:
                logger.warning("weixin: inbound poll loop ended unexpectedly — inbound is dead")
                self._report_state(False, "poll loop ended unexpectedly")
            # Cancelling the poll (close(), a channel restart, gateway teardown)
            # cancels the turns it started and waits for their cleanup, which is
            # what hands each session back; a loop that just stops lets them finish.
            await self._stop_dispatches(cancel=cancelled)

    async def _commit_checkpoint(self, *, caught_up: bool = False) -> None:
        """Advance the checkpoint past every leading batch whose messages all finished, and save it.

        A message counts as finished once its dispatch returned: answered, or
        refused and spooled (``messaging.inbound_spool``), or dropped on an error.
        A crash before that leaves the checkpoint at or before its batch, so the
        next start gets it again from iLink. The ids of messages answered past the
        checkpoint are saved with it, so the redelivered ones are not run twice.
        A failed write is retried at the next commit, even with nothing new.
        Serialized, and off the loop like the reply-context write in ``_admit``.
        """
        if self._cursor_store is None:
            return
        async with self._checkpoint_lock:
            # Never past a batch with a turn still running: that message must come
            # back from iLink after a crash.
            while self._batches and not self._batches[0].pending:
                batch = self._batches.pop(0)
                if batch.cursor:
                    self._checkpoint = batch.cursor
            # Two adjacent finished batches behind a running turn fold into one,
            # so a long turn holds one entry per running turn, not one per poll.
            kept: list[_Batch] = []
            for batch in self._batches:
                if kept and not kept[-1].pending and not batch.pending:
                    kept[-1].answered.extend(batch.answered)
                    kept[-1].cursor = batch.cursor or kept[-1].cursor
                else:
                    kept.append(batch)
            self._batches = kept
            if caught_up and not self._batches:
                # The replay has drained: iLink answered with nothing new and every
                # batch since the restart is checkpointed, so a restored id that was
                # never redelivered is not needed any more.
                self._carry_answered = []
            live = [i for b in self._batches for i in b.answered]
            # Past the cap, only restored ids (the last run's, whose turns are long
            # settled) are evicted, oldest first: they never push a live id out.
            # Evicting one can only cost a duplicate reply if iLink resends it.
            excess = len(self._carry_answered) + len(live) - SYNC_ANSWERED_IDS_CAP
            if excess > 0 and self._carry_answered:
                evicted = min(excess, len(self._carry_answered))
                del self._carry_answered[:evicted]
                logger.warning(
                    "weixin: answered ids exceed the %d cap; forgetting the oldest %d "
                    "restored ids, which a restart may answer again",
                    SYNC_ANSWERED_IDS_CAP,
                    evicted,
                )
            if len(live) > SYNC_ANSWERED_IDS_CAP:
                # Polling never stops (a /stop must still reach a long turn), so
                # past the cap the oldest of this run's ids are forgotten. The
                # checkpoint still stops before the running turn, so that costs
                # at most a repeated reply after a restart, never a lost message.
                drop = len(live) - SYNC_ANSWERED_IDS_CAP
                logger.warning(
                    "weixin: %d answered ids behind a running turn exceed the %d cap; "
                    "forgetting the oldest %d, which a restart may answer again",
                    len(live),
                    SYNC_ANSWERED_IDS_CAP,
                    drop,
                )
                for batch in self._batches:
                    cut = min(drop, len(batch.answered))
                    del batch.answered[:cut]
                    drop -= cut
                    if not drop:
                        break
                live = [i for b in self._batches for i in b.answered]
            answered = tuple(self._carry_answered) + tuple(live)
            state = (self._checkpoint, answered)
            if state == self._saved:
                return
            if await asyncio.to_thread(
                self._cursor_store.save, self._account_id, self._checkpoint, answered
            ):
                self._saved = state

    def _report_state(self, connected: bool, error: str) -> None:
        """Tell the dashboard badge observer, if any; an observer error never escapes."""
        if self.on_state_change is not None:
            try:
                self.on_state_change(connected, error)
            except Exception:
                logger.debug("weixin on_state_change observer raised", exc_info=True)

    def _spawn_dispatch(
        self, msg: InboundMessage, msg_id: str = "", batch: "_Batch | None" = None
    ) -> None:
        self._arrivals += 1
        arrival = self._arrivals
        task = asyncio.create_task(self._run_dispatch(msg, msg_id, batch, arrival))
        if batch is not None:
            batch.pending.add(task)
            batch.senders.setdefault(msg.user_id, set()).add(arrival)
        self._track(task)

    def _track(self, task: "asyncio.Task[None]") -> None:
        """Count *task* among the dispatches shutdown cancels and the gateway drains."""
        self._dispatch_tasks.add(task)
        task.add_done_callback(self._dispatch_tasks.discard)
        self._client._handler_tasks.add(task)
        task.add_done_callback(self._client._handler_tasks.discard)

    async def _poll_forever(self) -> None:
        failures = 0
        timeouts = 0
        # Whether the badge was flipped off for an expired session, so it is
        # flipped back once, on the first poll that answers without an error.
        expired = False
        while self._running:
            try:
                resp = await self._client.get_updates(self._sync_buf)
                timed_out = bool(resp.pop("_timed_out", False))
                if timed_out:
                    # Zero server contact for a full client-deadline window.
                    # Warn ONCE per streak, at a threshold well past normal
                    # long-poll behavior, so this stays quiet whether the
                    # server answers early when idle or holds requests to the
                    # deadline — only a sustained black-hole crosses it.
                    timeouts += 1
                    if timeouts == 20:
                        logger.warning(
                            "weixin: %d consecutive long-poll timeouts (~%d min without "
                            "a single server response) — either the network path is dead "
                            "or the server is holding polls past the client deadline",
                            timeouts,
                            timeouts * 35 // 60,
                        )
                else:
                    timeouts = 0
                # iLink reports failure as `errcode` on some endpoints and `ret`
                # on others (getupdates uses `ret`), both HTTP 200. Read BOTH via
                # the shared helper: inspecting only `errcode` let a `ret`-keyed
                # error skip every backoff branch and fall through to an
                # immediate re-poll — an unbounded hot loop that fires exactly
                # when the session expires or iLink is already rate-limiting us,
                # which risks getting the user's personal account limited.
                errcode = protocol_error_code(resp)
                if errcode == SESSION_EXPIRED_ERRCODE:
                    logger.warning(
                        "weixin: session expired (-14); pausing — re-login via Settings QR."
                    )
                    if not expired:
                        # Inbound is dead until the owner logs in again, so the
                        # badge must stop saying connected.
                        expired = True
                        self._report_state(False, "session expired; log in again with the QR code")
                    await asyncio.sleep(600)
                    continue
                if errcode == RATE_LIMIT_ERRCODE:
                    await asyncio.sleep(_RATE_LIMIT_BACKOFF_SECS)
                    continue
                if errcode is not None:
                    # Unknown protocol error: still back off. Without this an
                    # unrecognized code would spin instead of backing off the way
                    # the two known codes do.
                    failures += 1
                    delay = (
                        RETRY_DELAY_SECONDS
                        if failures < MAX_CONSECUTIVE_FAILURES
                        else BACKOFF_DELAY_SECONDS
                    )
                    logger.warning(
                        "weixin: poll returned error code %r (%d) — retrying in %ds",
                        errcode,
                        failures,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                if expired and not timed_out:
                    # A client-side timeout is no server answer, so it says
                    # nothing about whether the session is still expired.
                    expired = False
                    self._report_state(True, "")
                # Only a non-empty cursor replaces the saved one: an empty or
                # null one would restart the sync and redeliver recent messages.
                cursor = resp.get("get_updates_buf")
                if isinstance(cursor, str) and cursor:
                    self._sync_buf = cursor
                # No store, no checkpoint: nothing is kept per poll.
                batch = _Batch(self._sync_buf) if self._cursor_store is not None else None
                for msg in resp.get("msgs") or []:
                    task = asyncio.current_task()
                    if task is not None:
                        self._client._handler_tasks.add(task)
                    try:
                        # The turn gets a task of its own, registered before the
                        # poll task leaves the set, so the census sees no gap.
                        await self.receive(msg, background=True, batch=batch)
                    except asyncio.CancelledError:
                        # Shutdown: let it propagate so teardown is not mistaken
                        # for loop death (see the outer handler).
                        raise
                    except Exception:
                        # Guard EACH message on its own. ``_sync_buf`` already
                        # advanced to this batch's cursor ABOVE, and the next
                        # poll confirms it to the server -- so a raising
                        # message that escaped to the outer ``except`` would
                        # drop every LATER message in this batch with no
                        # redelivery. One bad message must cost only itself.
                        logger.warning(
                            "weixin: dropping one message that failed to process", exc_info=True
                        )
                    finally:
                        if task is not None:
                            self._client._handler_tasks.discard(task)
                # Listed only once every message is spawned: a turn finishing
                # earlier must not let a commit pass a half-filled batch.
                if batch is not None:
                    self._batches.append(batch)
                    await self._commit_checkpoint(caught_up=not timed_out and not resp.get("msgs"))
                failures = 0
            except asyncio.CancelledError:
                # Propagate: cancellation is shutdown, and swallowing it here
                # would make teardown indistinguishable from loop death in
                # ``_poll_loop``'s unexpected-end detection.
                raise
            except Exception as exc:
                failures += 1
                delay = (
                    RETRY_DELAY_SECONDS
                    if failures < MAX_CONSECUTIVE_FAILURES
                    else BACKOFF_DELAY_SECONDS
                )
                logger.warning(
                    "weixin: poll error (%d): %s — retrying in %ds", failures, exc, delay
                )
                await asyncio.sleep(delay)

    # -- Inbound adapter -------------------------------------------------------
    def authorize(self, msg: InboundMessage) -> bool:
        """Deny-by-default DM authorization.

        Only the three known policies are honored, and each branch is explicit:
        an unrecognized ``dm_policy`` (a typo in config.json) DENIES rather than
        falling through to ``open``, so a malformed value can never authorize
        arbitrary senders.
        """
        if self._dm_policy == "open":
            allowed = bool(msg.user_id)
        elif self._dm_policy == "allowlist":
            allowed = bool(msg.user_id) and msg.user_id in self._allowed
        elif self._dm_policy == "disabled":
            allowed = False
        else:
            logger.warning(
                "weixin: unknown dm_policy %r — denying (expected open/allowlist/disabled)",
                self._dm_policy,
            )
            allowed = False
        if not allowed:
            sel().log_api_access(
                caller=msg.user_id or "unknown",
                operation="weixin_transport.authorize",
                outcome="denied",
                source="weixin",
            )
        return allowed

    def is_guest(self, user_id: str) -> bool:
        """Whether *user_id* lacks the operator posture: not on ``allowed_user_ids``.

        ``open`` lets a stranger CHAT; it does not make them the operator. Read
        from list membership alone, never from ``dm_policy``: a policy reload
        that lands while an admitted stranger's message is still being ingested
        must not hand that message the operator posture. Under ``allowlist``
        every admitted sender is listed, so nothing changes there.
        """
        return user_id not in self._allowed

    def _prune_expired_seen(self, now: float) -> None:
        for k, ts in list(self._seen.items()):
            if now - ts >= MESSAGE_DEDUP_TTL_SECONDS:
                self._seen.pop(k, None)

    def _dedup(self, msg_id: str) -> bool:
        """True if already seen within the TTL window (drop duplicates)."""
        now = time.time()
        self._prune_expired_seen(now)
        if msg_id in self._seen or _answered_key(msg_id) in self._answered_before:
            return True
        self._seen[msg_id] = now
        return False

    async def receive(
        self, raw_envelope: Any, *, background: bool = False, batch: "_Batch | None" = None
    ) -> None:
        """Normalize one iLink message dict -> authorize -> dispatch.

        ``background`` (the poll loop) runs the dispatch on a task of its own
        and returns once the message is admitted; a direct caller awaits it.
        ``batch`` is the poll's batch the dispatch counts toward.
        """
        msg = await self._admit(raw_envelope)
        if msg is None or self._dispatch is None:
            return
        # Received from a person: its start is FOREGROUND (kiro_crew.start_priority).
        msg.person_origin = True
        if background:
            self._spawn_dispatch(msg, _message_id(raw_envelope), batch)
        else:
            await self._dispatch(msg)

    async def _run_dispatch(
        self,
        msg: InboundMessage,
        msg_id: str = "",
        batch: "_Batch | None" = None,
        arrival: int = 0,
    ) -> None:
        """One message's turn, on its own task so the poll keeps fetching.

        A cancelled turn (shutdown) does not finish its batch, so the message
        comes back from iLink on the next start. A message the dispatcher
        steered into a running turn (on any channel: the session is shared)
        finishes only once that session is idle. A message the shutdown gate
        refused without a spool entry (dispatch returns False) is dispatched
        again with backoff until it is handled. Both waits end with the task:
        shutdown cancels it, and the message is then fetched again from iLink.
        """
        # Ingestion rewrites the message (temp paths in the text, attachments
        # cleared), so a retry starts again from the original.
        original = dataclasses.replace(msg, attachments=list(msg.attachments or []))
        command = parse_command(msg.text or "") in ("stop", "new")
        steered: str | bool | None = None
        delay = REFUSED_RETRY_FIRST_SECS
        attempt = 0
        while True:
            try:
                if self._dispatch is not None:
                    steered = await self._dispatch(msg)
            except Exception:
                logger.warning("weixin: dropping one message that failed to process", exc_info=True)
                steered = None
            if steered is not False or batch is None:
                break
            attempt += 1
            if attempt == 2:
                logger.warning(
                    "weixin: a message refused at shutdown with no spool entry is still "
                    "refused; retrying it every %ds at most",
                    int(REFUSED_RETRY_MAX_SECS),
                )
            await asyncio.sleep(delay)
            delay = min(delay * 2, REFUSED_RETRY_MAX_SECS)
            msg = dataclasses.replace(original, attachments=list(original.attachments))
            if not self.authorize(msg):
                # Access was revoked while it waited: settled as a denied message
                # is at intake, never dispatched.
                steered = None
                msg_id = ""
                break
        user_id = msg.user_id
        # The bodies are not needed past the dispatch; a follow-up waiting on its
        # turn keeps only its id.
        del msg, original
        if batch is None:
            return
        me = asyncio.current_task()
        if isinstance(steered, str) and steered and self._session_busy is not None and me:
            # Folded into a running turn: the session's shared waiter finishes it
            # once that turn ends, and this task ends now.
            self._settle_when_idle(steered, batch, me, user_id, arrival, msg_id)
            return
        if me is not None:
            batch.pending.discard(me)
        self._sender_done(batch, user_id, arrival)
        # A /stop or /new acts on its sender's earlier prompt. While one is still
        # unfinished its id is not saved as answered: if that prompt comes back
        # after a crash, the command comes back after it. Later messages do not
        # hold it back.
        if msg_id and not (command and self._sender_pending_before(batch, user_id, arrival)):
            batch.answered.append(_answered_key(msg_id))
        await self._commit_checkpoint()

    @staticmethod
    def _sender_done(batch: _Batch, user_id: str, arrival: int) -> None:
        left = batch.senders.get(user_id)
        if left is not None:
            left.discard(arrival)
            if not left:
                del batch.senders[user_id]

    def _sender_pending_before(self, batch: _Batch, user_id: str, arrival: int) -> bool:
        """Whether *user_id* has an unfinished message that arrived before *arrival*.

        *batch* is checked itself too: it joins ``_batches`` only once every
        message of its poll was admitted, and a command can finish before that.
        """
        for b in (*self._batches, batch):
            if any(n < arrival for n in b.senders.get(user_id, ())):
                return True
        return False

    def _settle_when_idle(
        self,
        session_key: str,
        batch: _Batch,
        task: "asyncio.Task[None]",
        user_id: str,
        arrival: int,
        msg_id: str,
    ) -> None:
        """Hand a steered message to *session_key*'s one idle waiter, with no timeout.

        The turn the message was folded into is really in flight, so the message
        is not answered until it ends. Every follow-up steered into one session
        shares the waiter, so timer work and tasks grow with running sessions,
        not with follow-ups, and each follow-up keeps only its id hash. Shutdown
        cancels the waiter; its messages are then fetched again from iLink.
        """
        waiter = self._idle_waiters.get(session_key)
        if waiter is None:
            waiter = asyncio.create_task(self._idle_then_settle(session_key))
            self._idle_waiters[session_key] = waiter
            self._track(waiter)
        batch.pending.add(waiter)
        batch.pending.discard(task)
        entries = self._idle_entries.setdefault(session_key, [])
        entries.append((batch, user_id, arrival, _answered_key(msg_id) if msg_id else ""))
        keyed = [n for n, e in enumerate(entries) if e[3]]
        if len(keyed) > SYNC_ANSWERED_IDS_CAP:
            # The same bound as the saved ids: the oldest is forgotten, which a
            # restart may answer again; its turn still holds the checkpoint back.
            oldest = keyed[0]
            b, u, a, _ = entries[oldest]
            entries[oldest] = (b, u, a, "")
            logger.warning(
                "weixin: %d answered ids wait on one running turn, over the %d cap; "
                "forgetting the oldest, which a restart may answer again",
                len(keyed),
                SYNC_ANSWERED_IDS_CAP,
            )

    async def _idle_then_settle(self, session_key: str) -> None:
        assert self._session_busy is not None
        me = asyncio.current_task()
        try:
            while self._session_busy(session_key):
                await asyncio.sleep(STEER_WAIT_POLL_SECS)
        finally:
            # A follow-up steered after this point gets a waiter of its own.
            if self._idle_waiters.get(session_key) is me:
                del self._idle_waiters[session_key]
            entries = self._idle_entries.pop(session_key, [])
        for batch, user_id, arrival, key in entries:
            if me is not None:
                batch.pending.discard(me)
            self._sender_done(batch, user_id, arrival)
            if key:
                batch.answered.append(key)
        await self._commit_checkpoint()

    async def _stop_dispatches(self, *, cancel: bool) -> None:
        """Wait out the poll's dispatch tasks, cancelling them first on shutdown."""
        tasks = list(self._dispatch_tasks)
        if cancel:
            for task in tasks:
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _admit(self, raw_envelope: Any) -> InboundMessage | None:
        """Normalize, dedup and authorize one envelope, and store its context.

        These steps stay on the poll task, in arrival order; only the dispatch
        that follows may run beside the next poll.
        """
        if not isinstance(raw_envelope, dict):
            return None
        from_user = str(raw_envelope.get("from_user_id") or "").strip()
        if not from_user:
            return None
        # iLink names the server's id ``message_id`` (a number); ``msg_id`` and
        # ``client_id`` are kept for envelopes that carry those instead.
        msg_id = _message_id(raw_envelope)
        if msg_id and self._dedup(msg_id):
            return None

        # Text rides in an ITEM_TEXT item; every other item type is a CDN media
        # reference handed to the attachment pipeline. A media-only message has
        # no text, so emptiness alone must NOT drop it — that was the bug where a
        # screenshot vanished with no reply and no log line.
        text = ""
        media_items: list[Any] = []
        for item in raw_envelope.get("item_list") or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == ITEM_TEXT:
                if not text:
                    text = (item.get("text_item") or {}).get("text", "")
                continue
            if item.get("type") in INBOUND_MEDIA_ITEM_TYPES:
                media_items.append(item)
        if not text and not media_items:
            return None

        msg = InboundMessage(
            channel_type="weixin",
            user_id=from_user,
            conversation_id=from_user,  # DM: peer id is the conversation
            text=text,
            attachments=media_items,
        )
        # Authorize FIRST: an unallowlisted stranger must not be able to mutate
        # any server-side state, so the reply-context write happens only after
        # the sender is accepted. Otherwise anyone who can message the bot could
        # grow that file at will.
        if not self.authorize(msg):
            return None
        # Remember the peer as recently-seen, newest-last, and evict the oldest
        # over the cap -- bounded so an open-policy transport cannot accumulate
        # one entry per distinct sender for the gateway's life. A pathologically
        # long id is NOT retained (it would make the per-entry byte size
        # unbounded), but the message is still served: retention is only the
        # recent-peer hint for proactive sends, so skipping it costs this peer
        # nothing beyond being re-learned when it writes a normal-length id.
        if len(from_user) <= MAX_RETAINED_USER_ID_LEN:
            self._known_users[from_user] = None
            self._known_users.move_to_end(from_user)
            while len(self._known_users) > KNOWN_USERS_CAP:
                self._known_users.popitem(last=False)
                self._known_users_evicted += 1

        # Persist the peer's latest context_token for reply continuity. The store
        # rewrites + atomically replaces a JSON file, so it runs OFF the loop —
        # this executes inside the long-poll loop and a slow (or grown) store
        # would otherwise stall every other gateway task.
        ctx_token = raw_envelope.get("context_token")
        if isinstance(ctx_token, str) and ctx_token:
            await asyncio.to_thread(self._ctx.set, self._account_id, from_user, ctx_token)
        return msg
