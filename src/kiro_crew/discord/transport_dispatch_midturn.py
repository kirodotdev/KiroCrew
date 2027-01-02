"""A message that lands while a turn is running: steer it into that turn, or queue it; one
into a busy RESUMED dashboard session goes to that slot's own machinery.

``_handle_busy`` steers a text message into the running turn when the provider takes a
steer, and queues it through ``DiscordDispatcher._enqueue_with_receipt`` otherwise. That
wrapper, the receipt flip and the drain that replays queued messages stay in
``transport_dispatch.py``, where the queue-drain and receipt guards read them. This owner
matches ``telegram/dispatch/midturn.py``, the same seam on the Telegram dispatcher.

Each function here whose first parameter is ``self`` is a ``DiscordDispatcher``
method: the class binds it by name, so it reads and writes the dispatcher's own
state on the instance, and a patch of the method on the class or on an instance
reaches every caller.

Instance fields read (a call on one included): ``_active_renderers``,
``_session_resume``, ``_turn_channels``, ``client``, ``sessions``.

Instance fields assigned, or whose mapping is changed: none.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kiro_crew.discord import change_card_turns
from kiro_crew.discord.transport_dispatch_origin import _CHANNEL, _inbound_origin
from kiro_crew.messaging.link import DM_SCOPE_UNIFIED, channel_namespace_of
from kiro_crew.messaging.queue_drain import drain_when_free
from kiro_crew.messaging.queue_receipt import STEER_ACK_EMOJI as _STEER_ACK_EMOJI
from kiro_crew.messaging.transport import InboundMessage

if TYPE_CHECKING:
    from kiro_crew.discord.transport_dispatch import DiscordDispatcher

#: The dispatcher's one logger, named for the facade module operators filter on.
logger = logging.getLogger("kiro_crew.discord.transport_dispatch")


#: The slot cannot take the message: no open tab, a closing or remote-bound
#: slot, or a lease held by something other than the dashboard turn loop
#: (Discord's own turn on the resumed key). An incognito or temporary session is
#: taken like any other: those modes keep their transcript and queue.
_RESUMED_BUSY_REFUSAL = (
    "⏳ That session is busy with a turn started elsewhere. "
    "Send it again once it finishes, or `!unlink` to go back to "
    "your own conversation."
)


async def _handle_resumed_busy(
    self: DiscordDispatcher,
    session_key: str,
    msg: InboundMessage,
    text: str,
    override_mode: str | None,
) -> None:
    """A message arrived while the RESUMED dashboard session is mid-turn.

    The same mode ladder as :meth:`_handle_busy` -- the per-message override,
    else ``messaging.queue_mode`` -- but the destination is the dashboard slot's
    own machinery (``dashboard.channel_handoff.hand_to_resumed_slot``), never this
    dispatcher's queue: that queue is drained at the tail of a DISCORD-driven
    turn and replayed with resume routing off, so an entry made while the
    dashboard drives would run later in the native session. The slot's queue is
    drained by the dashboard turn loop, so its ordering is the dashboard's.

    Every outcome is confirmed in the DM. A dashboard-driven turn's reply reaches
    this conversation, if at all, through the dashboard's own cross-surface leg
    and never through this dispatcher, so a silent hand-off would read as a drop
    and the user would resend into the same turn.
    """
    assert self.client is not None
    # Deferred, like every dashboard import in this module: the dispatcher is on
    # the gateway boot path and the dashboard package is not.
    from kiro_crew.dashboard.channel_handoff import hand_to_resumed_slot, resumed_busy_reply

    mode = override_mode or str(self._live_cfg().messaging.queue_mode)
    outcome = await hand_to_resumed_slot(
        getattr(self._session_resume, "dashboard_state", None),
        session_key,
        text,
        mode=mode,
        has_attachments=bool(msg.attachments),
        # Where a drop notice goes if the drain later refuses a queued entry,
        # and the principal the outbound recipient check needs. Only a DM route
        # supplies one: this user was authorized against ``allowed_user_ids``
        # on inbound, and a dashboard slot's session key names no Discord peer
        # of its own. A THREAD route supplies none -- the same convention the
        # mirror's recipient check follows -- because ``may_send_to`` answers a
        # thread from the thread roster and falls through to the DM arm only
        # when the thread is not on it: a principal there would let a thread the
        # operator has since removed from ``allowed_thread_ids`` receive the
        # notice, excerpt included, on the strength of a user roster it was
        # never checked against.
        channel_type=_CHANNEL,
        conversation_id=msg.conversation_id,
        principal=(msg.user_id if not msg.thread_id else ""),
    )
    if outcome.refused:
        logger.info(
            "discord: message into busy resumed session %s refused (%s)",
            session_key,
            outcome.reason,
        )
    await self.client.send_message(
        msg.conversation_id, resumed_busy_reply(outcome, busy_refusal=_RESUMED_BUSY_REFUSAL)
    )


async def _handle_busy(
    self: DiscordDispatcher,
    session_key: str,
    msg: InboundMessage,
    text: str,
    override_mode: str | None,
) -> None:
    """A message arrived mid-turn: steer the running turn or queue it."""
    assert self.client is not None
    channel_id = msg.conversation_id
    mode = override_mode or str(self._live_cfg().messaging.queue_mode)
    if not self._is_owner(msg.user_id):
        # The running turn may be the owner's, which carries the owner's
        # auto-approve grants: a shared thread's, or a DM session's driven from a
        # dashboard tab bound to it. Another sender's words, an explicit `!steer`
        # included, must not steer it. Queued, the message runs later as that
        # sender's own turn, without them (as on Telegram, Teams and Webex).
        mode = "queue"
    if mode != "queue" and not msg.attachments:
        provider = self.sessions.get_provider(session_key)
        steer = getattr(provider, "steer", None)
        # Only steer when a turn is GENUINELY in flight (see the Telegram
        # dispatcher for the post-turn-bookkeeping race rationale).
        has_active = getattr(provider, "has_active_turn", None)
        live = has_active is None or bool(has_active())
        # A steered message is answered in the running turn's channel. Under
        # ``dm_scope = "unified"`` that turn can be another person's, so a message
        # from a different channel takes the queue path and runs as its sender's own
        # turn (as ``telegram/dispatch/midturn.py``). A turn this dispatcher did not
        # start records no channel, and a record whose provider is not the key's
        # current one is left from a turn a reset replaced: on a unified key that
        # turn may be anyone's, on any other key it is this conversation's.
        turn_channel = self._turn_channels.get(session_key)
        if turn_channel is not None and turn_channel[1] is provider:
            own_turn = turn_channel[0] == channel_id
        else:
            own_turn = channel_namespace_of(session_key) != DM_SCOPE_UNIFIED
        # In a DM a message the person queued earlier (a file, which never steers, or
        # a `!queue`) runs first: steered past it, these words would be answered in the
        # running turn without it, and it later as a turn of its own. So they queue
        # behind it, as `slack/midturn.py`'s ``steer_if_busy`` keeps the order; an
        # explicit `!steer` still steers. A thread's or a unified key's queue can hold
        # other people's messages, so there the steer is decided as before.
        steered = bool(
            live
            and own_turn
            and getattr(provider, "supports_steer", False)
            and steer is not None
            and not (
                override_mode is None
                and not msg.thread_id
                and channel_namespace_of(session_key) != DM_SCOPE_UNIFIED
                and self.sessions.has_queued(session_key)
            )
            # Ends the owner record first: a steered turn raises no change card.
            and await change_card_turns.steer(session_key, steer, text)
        )
        if steered:
            r = self._active_renderers.get(session_key)
            if r is not None:
                r.note_steer(text)
            # Instant, no-extra-bubble ack: react to the user's steer
            # message. Best-effort.
            steer_mid = getattr(msg, "message_id", "")
            if steer_mid:
                try:
                    await self.client.add_reaction(channel_id, steer_mid, _STEER_ACK_EMOJI)
                except Exception:
                    logger.debug("discord: steer ack reaction failed", exc_info=True)
            return
    # queue mode (or !queue override, or steer unavailable). Atomic
    # enqueue + receipt under self._queue.lock — see the Telegram dispatcher.
    if not await self._enqueue_with_receipt(
        session_key,
        channel_id,
        text,
        attachments=msg.attachments,
        # The sender and their channel ride with the entry too, because the drain
        # replays it and the reply reaches whoever the replayed envelope names.
        # Under ``dm_scope = "unified"`` two allow-listed people share ONE
        # session key and therefore one queue, so without this a message queued
        # by one of them during the other's turn is answered into the other's
        # channel and attributed to them.
        origin=_inbound_origin(msg),
        person_origin=msg.person_origin,
    ):
        await self.handle_message(msg)
    else:
        # A turn Discord did not start (dashboard, cron, auto-nudge) ends without
        # draining this queue, so drain once the lease is free. Behind a Discord
        # turn, the later of this and that turn's own drain finds the queue empty
        # or is folded into the other by ``drain_until_quiet``.
        drain_when_free(channel=_CHANNEL, session_key=session_key, is_busy=self.sessions.is_busy)
