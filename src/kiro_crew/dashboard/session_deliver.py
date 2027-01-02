"""One session-side entry point for text a non-human sender delivers to a slot.

The sender names WHO it is (:class:`Origin`); this module decides HOW the text
lands. An idle slot gets the origin's row and a turn; a running slot gets the
origin's running-path delivery (a steer for an automation wake or a resource
wake whose subscription asked for ``steer``, the queue for a cron notification,
an app message or any other resource wake). An automation sender that brings its own
turn starter has it run on an idle slot and declined on a running one. The row's
role and meta come from the origin alone (:func:`origin_row`), so the same
sender never draws as two different rows depending on whether the slot happened
to be busy. A peer
session's ``session_send`` is a ``user`` row on both paths: a steer when it asks
for one and the slot is running, else the queue-or-run path.

Callers keep their own authorization, redaction and audit: everything here runs
after the caller's gate has cleared the delivery. The person's own typing does
not come through here; it has its own composer path.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.dashboard.background_tasks import creator_vouches
from kiro_crew.dashboard.chat_delivery import SOUND_AUTOMATION_META_KEY
from kiro_crew.dashboard.slot_queue_repository import (
    stamp_channel_replies,
    stamp_live_sender,
    stamp_outside_sender,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Awaitable, Callable

    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: Who sent the text. ``automation`` is a monitor loop's wake, ``cron`` a cron
#: job's notification, ``app`` an embedded MCP App's message, ``resource`` a
#: wake for an MCP resource subscription (rfc-mcp-resource-subscriptions §4.9.2).
ORIGIN_AUTOMATION = "automation"
ORIGIN_CRON = "cron"
ORIGIN_APP = "app"
ORIGIN_RESOURCE = "resource"
#: A message on a webhook connection (``dashboard.webhook_delivery``).
ORIGIN_WEBHOOK = "webhook"
#: Another session's ``session_send``: its row is a ``user`` row, written by the
#: steer or the queue-or-run path like a typed message, and never the human stamp.
ORIGIN_PEER = "peer"

#: The row meta that names the delivery a turn was started for
#: (``channel_host.deliver.deliver_to_session``). Reserved: a client that could write
#: it would make a message that never ran read as taken.
DELIVERY_ID_META_KEY = "inboxDeliveryId"
#: The row meta of a wake-up: the row is not the person's words, and ``envelope`` says where
#: the gateway's own words sit in it (``channel_host.wake_receiver.row_meta``).
WAKE_META_KEY = "wake"

#: What :func:`deliver` did with the text.
DELIVERED_TURN = "turn"
DELIVERED_QUEUED = "queued"
DELIVERED_STEERED = "steered"
DELIVERED_REQUEUED = "requeued"
NOT_DELIVERED = "unavailable"
QUEUE_FULL = "queue_full"
#: A resource wake's steer a person discarded mid-RPC (a Force Stop, or a cancelled
#: requeued card): nothing holds it, and it is neither queued nor owed again.
DISCARDED = "discarded"
#: A cron steer the turn did not take, whose chat's audience changed while it was
#: being sent: delivered nowhere, so the caller does not fall back either.
DROPPED_AUDIENCE_CHANGED = "dropped_audience_changed"


@dataclass(frozen=True)
class Origin:
    """The sender of a delivery and what its row names.

    ``label`` is the cron job, app or MCP server label the row shows; ``nudge``
    is the ``meta.nudge`` (``{"cycle", "loop_id"}``) an automation wake's row
    carries, plus, for a steered wake, the loop's config generation under
    :data:`WAKE_GENERATION`, which no row carries; ``subscription`` is the
    resource subscription a ``resource`` wake is for, and ``steer`` on such a wake
    steers it into a running turn instead of queueing it. Build one with
    :func:`cron`, :func:`app`, :func:`resource` or :func:`automation`.
    """

    kind: str
    label: str = ""
    nudge: dict | None = None
    steer: bool = False
    #: A peer's own Crew session key, for the trace link its delivery carries.
    sender: str = ""
    subscription: str = ""
    #: The steer id of a peer steer held for a tool boundary
    #: (``dashboard.deferred_steer``); it becomes the steer's delivery id.
    held: str = ""
    #: That steer's id in the held list; the steer RPC marks it delivered by this key.
    mark: str = ""
    #: That steer's held entry itself: the RPC re-checks it by identity, so a later
    #: re-send of the same text (same id) is never mistaken for it.
    entry: object = field(default=None, compare=False, repr=False)
    #: A peer's queue-or-run delivery of a held steer its turn outlived: a queue
    #: entry goes to the HEAD, ahead of messages queued meanwhile.
    at_head: bool = False
    #: The text is not the owner's (a chat app's sender): its turn starts as a
    #: Dashboard card's does, taking no YOLO or Trust grant, and a queue entry
    #: carries the card mark so its drain does the same.
    untrusted: bool = False
    #: A peer's delivery that starts a turn now or is not delivered: it never joins
    #: the queue, ahead of or behind anything, so no later drain starts it.
    start_only: bool = False
    #: The caller slot key the gateway resolved for this live send
    #: (``refuse_caller_identity``). It reaches the turn the send starts, the steer it
    #: makes or, for the chat's verified creator (``background_tasks.creator_vouches``),
    #: the entry it queues (``slot_queue_repository.LIVE_SENDER_KEY``): in memory only.
    caller_key: str = ""
    #: The owner's crew did not write the text, so its turn, and the running turn it steers,
    #: takes no chat mode (``deny_override.opener_is_outside``): it came through a channel
    #: from someone the gateway did not prove to be the owner (``channel_host.deliver``: a
    #: listed sender, a crew teammate, the host's note of such a post), or a session whose
    #: own turn takes none sent it (``outside_text.sender_is_outside``).
    outside_text: bool = False
    #: With *outside_text*: a listed sender's proven live channel message, or a wake-up its
    #: turn set (``channel_host.deliver``). Its turn may give a wake-up it sets the grants it
    #: takes itself (``deny_override.turn_is_listed_senders``). Host-set only; a queue entry
    #: does not carry it, so a turn a later drain starts sets wake-ups that ask.
    listed: bool = False
    #: The id of the webhook connection the text came on, so what it queued ends with it
    #: (``dashboard.webhook_queue``).
    connection: str = ""
    #: That connection's ``webhooks.cut_mark``, read before the call's token was checked.
    cut_mark: str = ""
    #: The id the webhook inbox keeps a waiting message under (``webhook_inbox``): its
    #: queue entry and the row its turn writes carry it, so a restart can tell a message
    #: whose turn started from one still owed.
    delivery_id: str = ""
    #: Asked at the moment the webhook message would join the queue, with nothing
    #: between: False takes nothing (the webhook inbox's drop rule, ``webhook_inbox``).
    admit: "Callable[[], bool] | None" = field(default=None, compare=False, repr=False)
    #: An automation wake's steer asks it after the steer's own waits, right before it
    #: registers and sends: False sends nothing (a handed patrol wake's live check,
    #: ``channel_host.patrol_wake``). None asks nothing.
    still_may: "Callable[[], bool] | None" = field(default=None, compare=False, repr=False)
    #: The host owner's own words, verified by the gateway that posted them for the
    #: owner (a Bot's home channel post, ``channel_host.bot_messaging_boot``): the
    #: turn it starts now, or the running turn it steers, carries the owner's
    #: provenance, as text the owner types into the chat does, so it follows the
    #: chat's own approval mode. A queue entry carries no such mark, so its drain
    #: runs it as any peer's.
    owner: bool = False
    #: A resource wake's ``instruction_revision`` at render time, recorded on its
    #: queued entry for ``queued_wake``; None records nothing.
    instruction_rev: Optional[str] = None
    #: The ``(server, bot, conversation)`` a channel message came from: the turn it
    #: starts, or the turn a drain starts for it, may reply there in text without
    #: asking (``channel_host.reply_grant``). Host-set only; a queue entry carries it
    #: in memory only.
    replies_to: frozenset = frozenset()


def cron(label: str, *, steer: bool = False) -> Origin:
    """A cron job's notification.

    *steer* asks a running turn to take the text now (``ctx.notify(steer=True)``);
    a turn that cannot take it gets it queued as without it, and an idle slot is
    unaffected.
    """
    return Origin(ORIGIN_CRON, label=label, steer=steer)


def peer(
    *,
    steer: bool,
    sender: str = "",
    held: str = "",
    mark: str = "",
    entry: object = None,
    at_head: bool = False,
    untrusted: bool = False,
    start_only: bool = False,
    caller_key: str = "",
    outside_text: bool = False,
    listed: bool = False,
    owner: bool = False,
    replies_to: frozenset = frozenset(),
) -> Origin:
    """A peer session's text.

    ``steer=True`` is the steer arm only: it never queues or starts a turn, so a
    caller whose turn ended before the steer ran gets :data:`NOT_DELIVERED` and
    makes the one queue-or-run delivery itself (``steer=False``). *sender* is the
    peer's session key, read only to link the turn the text starts to the sender's.
    *at_head* (``steer=False`` only) queues the entry at the head of the queue.
    *untrusted* (``steer=False`` only) runs the text as an untrusted turn.
    *start_only* (``steer=False`` only) starts the turn on an idle slot or answers
    :data:`NOT_DELIVERED`; it never queues, so the caller's checks are the last.
    *caller_key* is the sender's gateway-resolved slot key (:attr:`Origin.caller_key`).
    *outside_text* marks text the owner's crew did not write (:attr:`Origin.outside_text`).
    *listed* says a listed channel sender's message is that text (:attr:`Origin.listed`).
    *owner* marks the host owner's own verified words (:attr:`Origin.owner`).
    *replies_to* is where a channel message came from (:attr:`Origin.replies_to`).
    """
    return Origin(
        ORIGIN_PEER,
        steer=steer,
        sender=sender,
        held=held,
        mark=mark,
        entry=entry,
        at_head=at_head,
        untrusted=untrusted,
        start_only=start_only,
        caller_key=caller_key,
        outside_text=outside_text,
        listed=listed,
        owner=owner,
        replies_to=replies_to,
    )


def app(label: str) -> Origin:
    return Origin(ORIGIN_APP, label=label)


#: Queue-entry meta of a resource wake made of a server's own text
#: (``resource_wakes.build_delta_text``).
RESOURCE_DELTA_META_KEY = "resourceDelta"


def resource(
    server: str,
    subscription_id: str,
    *,
    steer: bool = False,
    instruction_rev: Optional[str] = None,
    delta: bool = False,
) -> Origin:
    """A resource subscription's wake; *steer* steers it into a running turn.

    *instruction_rev* is the revision of the instruction it was rendered under.
    *delta* marks a server's own update text: its queue entry is outside text, so
    the turn it starts takes no chat mode (``deny_override.opener_is_outside``).
    """
    return Origin(
        ORIGIN_RESOURCE,
        label=server,
        subscription=subscription_id,
        steer=steer,
        instruction_rev=instruction_rev,
        outside_text=delta,
    )


def webhook(
    label: str,
    *,
    connection: str = "",
    cut_mark: str = "",
    untrusted: bool = False,
    delivery_id: str = "",
    admit: "Callable[[], bool] | None" = None,
) -> Origin:
    """A message a program sent on the webhook connection called *label*.

    *connection* is its id and *cut_mark* its cuts as the call came in. *untrusted*: an app
    made it, so its turn takes no Trust or YOLO, as the app's own wake takes none.
    *delivery_id*: the id the webhook inbox keeps it under, or ``""``; *admit*, when
    given, is asked right before the message joins the queue.
    """
    return Origin(
        ORIGIN_WEBHOOK,
        label=label,
        connection=connection,
        cut_mark=cut_mark,
        untrusted=untrusted,
        delivery_id=delivery_id,
        admit=admit,
    )


#: The key a steered wake's ``nudge`` holds its loop's config generation under. The
#: steer keeps it so the turn that carries the wake can charge that loop's cycle
#: (``steer_queue``); the steer's row and a requeued entry's meta drop it.
WAKE_GENERATION = "generation"

#: The nudge-meta key a steered resource wake holds its row identity under
#: (``resource_inject_row``'s meta), so a requeue of the unconsumed steer queues it
#: as the resource wake it is (``steer_queue``). No row carries it.
RESOURCE_STEER_IDENTITY = "resource"


def automation(
    cycle: int,
    loop_id: str,
    *,
    generation: int | None = None,
    still_may: "Callable[[], bool] | None" = None,
) -> Origin:
    nudge: dict[str, Any] = {"cycle": cycle, "loop_id": loop_id}
    if generation is not None:
        nudge[WAKE_GENERATION] = generation
    return Origin(ORIGIN_AUTOMATION, nudge=nudge, still_may=still_may)


def origin_row(origin: Origin) -> tuple[str, str, dict[str, Any]]:
    """The ``(role, cls, meta)`` of the row *origin*'s text is drawn as.

    The one place a sender maps to a row. A cron row's ``cls`` is the JSON the
    frontend reads its label from, and the label also rides in ``meta`` because
    ``cls`` is not persisted for an ``inject`` row. An app row comes from
    ``app_inject_row``, the builder its queued twin's drain uses too. An
    automation row is the nudge chip the idle autonudge fire writes.
    """
    if origin.kind == ORIGIN_CRON:
        return (
            "inject",
            json.dumps({"cronLabel": origin.label}),
            {"injectKind": "cron", "cronLabel": origin.label},
        )
    if origin.kind == ORIGIN_APP:
        from kiro_crew.dashboard.chat_utils import app_inject_row

        return app_inject_row(origin.label)
    if origin.kind == ORIGIN_AUTOMATION:
        return ("nudge", "msg msg-nudge", {"nudge": dict(origin.nudge or {})})
    raise ValueError(f"unknown delivery origin: {origin.kind!r}")


def write_origin_row(
    slot: "_ChatSlot", text: str, origin: Origin, *, extra_meta: dict | None = None
) -> dict[str, Any]:
    """Append *origin*'s row (:func:`origin_row`) with *text*; return the row.

    Its one caller is the autonudge fire's turn starter, which :func:`deliver`
    runs on an idle slot and which writes the nudge row when its turn is
    accepted.
    *extra_meta* adds sender facts the origin does not carry (a monitor
    wake's ``monitor`` record) and never replaces the origin's own keys.
    """
    role, cls, meta = origin_row(origin)
    return slot.append(role, text, cls, meta={**(extra_meta or {}), **meta})


async def deliver(
    state: "DashboardState",
    slot: "_ChatSlot",
    text: str,
    origin: Origin,
    *,
    admission: dict | None = None,
    queue_meta: dict | None = None,
    relay_meta: dict | None = None,
    author: dict | None = None,
    evict_oldest: bool = False,
    start_turn: "Callable[[], Awaitable[str]] | None" = None,
) -> str:
    """Deliver *text* from *origin* into *slot*; return a ``DELIVERED_*`` outcome.

    Idle slot: a cron, app or resource message is queued and the queue drain
    starts it (:func:`_deliver_idle`); a slot that is closing or the gateway is shutting
    down answers :data:`NOT_DELIVERED` and the caller falls back. Running slot: an
    automation wake is steered into the turn (its row is the same nudge row,
    written by ``steer_into_running_turn``), and a cron, app or resource message is queued
    behind it with a ``queued`` card, so an injection never starts a second
    turn. A resource wake whose origin carries ``steer`` is steered as an
    automation wake is; a steer that cannot land is queued while the turn runs,
    and answers :data:`NOT_DELIVERED` once it has ended. A cron message whose origin
    asks to steer is steered into the turn instead, and queued as above when the turn
    cannot take it.

    An automation wake that brings *start_turn* starts its own turn: an idle slot
    returns ``await start_turn()`` as is (the starter's own answer, not a
    ``DELIVERED_*`` value; *text* is unused), and a running slot returns
    :data:`NOT_DELIVERED` with nothing written, so the sender may steer it instead.
    On an idle slot whose queue already holds entries the queue drains first, so
    the wake never runs ahead of an older entry; when that drain starts a turn the
    wake is answered as on a running slot.
    An idle automation wake without one returns :data:`NOT_DELIVERED`.

    *admission* is the containment snapshot the caller's gate held: the steer
    records it for a requeue, and an app message's queue entry carries it so the
    drain re-checks it. :data:`QUEUE_FULL` means the live queue had no room and
    nothing was written. *evict_oldest* makes a cron notification on a full live
    queue drop the oldest queued cron notification no person edited, and its card,
    so the newest report waits; with none, nothing else gives way, nothing is
    written and the answer is :data:`QUEUE_FULL`, which each cron caller turns into
    its out-of-session fallback.
    """
    if origin.kind == ORIGIN_PEER:
        return await _deliver_peer(
            state, slot, text, origin, admission, queue_meta, relay_meta, author
        )
    if origin.kind == ORIGIN_AUTOMATION and start_turn is not None:
        if not slot.running and slot._queue:
            await _drain_idle_queue(state, slot)
        return NOT_DELIVERED if slot.running else await start_turn()
    if slot.running:
        return await _deliver_running(state, slot, text, origin, admission, evict_oldest)
    if origin.kind == ORIGIN_AUTOMATION:
        return NOT_DELIVERED
    return await _deliver_idle(state, slot, text, origin, admission, evict_oldest)


async def _deliver_idle(
    state: "DashboardState",
    slot: "_ChatSlot",
    text: str,
    origin: Origin,
    admission: dict | None,
    evict_oldest: bool,
) -> str:
    """The idle-slot half of :func:`deliver` for a cron, app or resource message.

    The message is queued as the running-slot half queues it, then the queue
    drain starts it, so it takes the checks every queued message takes before
    its turn: memory preparation still running, a Stop being resolved, a sign-in
    hold and an entry already waiting ahead of it. When one of them refuses, the
    card waits for the next drain. When another entry starts, the answer is
    :data:`DELIVERED_QUEUED`: this one still waits, or a sweep dropped it and the
    caller finds it gone from the queue, as when nothing started. A webhook message a
    sweep dropped answers :data:`NOT_DELIVERED`: its sender is told. A slot that is
    closing, was replaced while this waited for its lock, or receives the message
    during gateway shutdown takes nothing: its queued card would not survive this
    process, so the caller falls back as for a gone session.
    """
    from kiro_crew.dashboard.chat_runner import (
        _STARTED_QUEUE_IDS,
        _gateway_shutdown_requested,
        _start_next_queued_turn,
        idle_slot_admits_drain,
    )

    async with slot._lock:
        if (
            slot.is_closing
            or state.get_slot(slot.key) is not slot
            or _gateway_shutdown_requested(state)
        ):
            return NOT_DELIVERED
        ids_before = {item["id"] for item in slot._queue}
        outcome = _queue_entry(state, slot, text, origin, admission, evict_oldest)
        if outcome != DELIVERED_QUEUED or not idle_slot_admits_drain(state, slot):
            return outcome
        own_ids = {item["id"] for item in slot._queue} - ids_before
        started_ids: list[str] = []
        collecting = _STARTED_QUEUE_IDS.set(started_ids)
        slot._turn_admission_reserved = True
        try:
            started = await _start_next_queued_turn(state, slot)
        finally:
            slot._turn_admission_reserved = False
            _STARTED_QUEUE_IDS.reset(collecting)
            # The slot list read the reservation as running; a drain that
            # started nothing has no task to publish the idle slot.
            state.push_slots_update()
    if started and not own_ids.isdisjoint(started_ids):
        return DELIVERED_TURN
    if origin.kind == ORIGIN_WEBHOOK and own_ids.isdisjoint(item["id"] for item in slot._queue):
        return NOT_DELIVERED
    return DELIVERED_QUEUED


async def _deliver_running(
    state: "DashboardState",
    slot: "_ChatSlot",
    text: str,
    origin: Origin,
    admission: dict | None,
    evict_oldest: bool = False,
) -> str:
    """The running-slot half of :func:`deliver`."""
    if origin.kind == ORIGIN_RESOURCE and origin.steer:
        return await _steer_resource_wake(state, slot, text, origin, admission, evict_oldest)
    if origin.kind == ORIGIN_AUTOMATION:
        from kiro_crew.dashboard.chat_delivery import (
            STEER_REQUEUED,
            STEER_STEERED,
            steer_into_running_turn,
        )

        outcome = await steer_into_running_turn(
            state,
            slot,
            text,
            user_origin=False,
            admission=admission,
            nudge_meta=dict(origin.nudge or {}),
            still_may=origin.still_may,
        )
        if outcome == STEER_STEERED:
            return DELIVERED_STEERED
        if outcome == STEER_REQUEUED:
            return DELIVERED_REQUEUED
        return NOT_DELIVERED
    if origin.kind == ORIGIN_CRON and origin.steer:
        from kiro_crew.dashboard import session_control as _sc
        from kiro_crew.dashboard.chat_delivery import (
            STEER_REQUEUED,
            STEER_STEERED,
            steer_into_running_turn,
        )

        # Not the person's text: no human stamp, no person sound, and injected
        # text, so a turn it later runs as sends it as context. The containment
        # is taken here, before the steer can suspend, so a requeue compares the
        # audience at delivery with this one and not with none.
        sent_under = admission if admission is not None else _sc.containment_meta(state, slot)
        outcome = await steer_into_running_turn(
            state,
            slot,
            text,
            user_origin=False,
            automation_origin=True,
            admission=sent_under,
            text_injected=True,
            wire_automation=True,
        )
        if outcome == STEER_STEERED:
            return DELIVERED_STEERED
        if outcome == STEER_REQUEUED:
            return DELIVERED_REQUEUED
        # The steer's suspension may have outlived an audience change (a mirror
        # linked meanwhile, which also drops a requeued copy): the text is not
        # delivered anywhere, as the queue's admission sweep would decide.
        now = _sc.containment_snapshot(state, slot, on_probe_failure=True)
        changed = _sc.newly_held_constraints(now, sent_under)
        if changed:
            # Never silent, as the admission sweep's drop is not: a notice here, and
            # the route answers the cron with a refusal and audits it.
            from kiro_crew.dashboard import gateway_notice as gn

            _change = _sc.describe_containment_change(
                changed, mirror_unverified=bool(now.get("mirror_unverified"))
            )
            slot.append(
                "notice",
                # The admission sweep's own notice, so the transcript reads one way.
                f"⚠ Queued message dropped: {_change} after it was queued, so the "
                "authorization that admitted it no longer holds.",
                "msg msg-info",
                meta=gn.gateway_notice_meta(
                    gn.GATEWAY_NOTICE_QUEUED_MESSAGE_DROPPED, change=_change, from_session=1
                ),
            )
            logger.info("cron steer for slot %s dropped: newly held %s", slot.key, changed)
            return DROPPED_AUDIENCE_CHANGED
        # The turn could not take it, or ended meanwhile: deliver it as a plain
        # notification, which picks idle or running again.
        return await deliver(
            state, slot, text, cron(origin.label), admission=admission, evict_oldest=evict_oldest
        )
    return _queue_entry(state, slot, text, origin, admission, evict_oldest)


async def _steer_resource_wake(
    state: "DashboardState",
    slot: "_ChatSlot",
    text: str,
    origin: Origin,
    admission: dict | None,
    evict_oldest: bool,
) -> str:
    """Steer a resource wake into the running turn as an automation wake.

    Its nudge meta names no loop's config generation (:data:`WAKE_GENERATION`),
    so the turn that takes it charges no loop cycle, and its ``loop_id`` matches
    no loop, so its chip offers no loop controls. A steer that does not land on a
    slot still running is queued as a wake without ``steer`` is, so a client that
    refuses busy steers still gets the wake after the turn; on a slot whose turn
    ended meanwhile it answers :data:`NOT_DELIVERED`, and the sender keeps the wake
    owed for its next window. One the turn ends without taking is requeued as a
    resource wake (:data:`RESOURCE_STEER_IDENTITY`). One a person discarded during
    the RPC answers :data:`DISCARDED` and is not queued.
    """
    from kiro_crew.dashboard.chat_delivery import (
        STEER_DISCARDED,
        STEER_REQUEUED,
        STEER_STEERED,
        steer_into_running_turn,
    )
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        RESOURCE_INSTRUCTION_META_KEY,
        resource_inject_row,
    )

    identity = resource_inject_row(origin.label, origin.subscription)[2]
    identity.pop("injectKind")
    # The instruction revision rides the steer's identity so a requeue writes the
    # same record as a direct queue would (``_queue_entry``).
    if origin.instruction_rev is not None:
        identity[RESOURCE_INSTRUCTION_META_KEY] = origin.instruction_rev
    # The same marks as the queued wake, so a requeue keeps them.
    identity.update(_resource_marks(origin))
    outcome = await steer_into_running_turn(
        state,
        slot,
        text,
        user_origin=False,
        admission=admission,
        nudge_meta={
            "cycle": 0,
            "loop_id": f"resource:{origin.subscription}",
            RESOURCE_STEER_IDENTITY: identity,
        },
        # Every steered resource wake ends the turn's chat mode the way a foreign
        # steer does: its saved instruction lands inside a turn already running in
        # the chat's mode, and no grant shows who supplied that instruction (the
        # direct path holds none, and steer is refused on the Event-service path).
        loop_wake=False,
    )
    if outcome == STEER_STEERED:
        return DELIVERED_STEERED
    if outcome == STEER_REQUEUED:
        return DELIVERED_REQUEUED
    if outcome == STEER_DISCARDED:
        return DISCARDED
    if slot.running:
        return _queue_entry(state, slot, text, origin, admission, evict_oldest)
    return NOT_DELIVERED


def _resource_marks(origin: Origin) -> dict[str, Any]:
    """The containment marks of a resource wake's text, on its queue entry and steer identity."""
    from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY
    from kiro_crew.dashboard.chat_utils_injected_rows import TEXT_INJECTED_META_KEY
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY

    # Server-written text: its drained turn never runs it as a slash command,
    # and a server's own text takes no chat mode.
    marks: dict[str, Any] = {COMMANDS_OFF_META_KEY: True}
    if origin.outside_text:
        # ``$skill`` names and local image paths in server text stay literal:
        # expansions off, and the text is injected, not the person's.
        marks.update(
            {
                OUTSIDE_TEXT_META_KEY: True,
                RESOURCE_DELTA_META_KEY: True,
                EXPANSIONS_OFF_META_KEY: True,
                TEXT_INJECTED_META_KEY: True,
            }
        )
    return marks


def _queue_entry(
    state: "DashboardState",
    slot: "_ChatSlot",
    text: str,
    origin: Origin,
    admission: dict | None,
    evict_oldest: bool,
) -> str:
    """Queue a cron, app or resource message as a card and return the delivery outcome."""
    if origin.kind == ORIGIN_CRON:
        from kiro_crew.dashboard.cron_inject import queue_cron_notification

        if evict_oldest:
            from kiro_crew.dashboard.chat_utils import (
                CRON_NOTIFICATION_KIND,
                _remove_queued_by_id,
            )
            from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES

            if len(slot._queue) >= MAX_LIVE_QUEUE_ENTRIES:
                # Only another cron notification gives way: a person's prompt, an
                # app's message or a peer's send is never dropped by automation,
                # and neither is a cron card a person edited (its words are theirs
                # now, though it keeps the cron kind).
                index = next(
                    (
                        i
                        for i, entry in enumerate(slot._queue)
                        if entry.get("kind") == CRON_NOTIFICATION_KIND
                        and not entry.get("_directive_user_origin")
                        and not entry.get("_directive_channel_origin")
                    ),
                    None,
                )
                if index is None:
                    logger.warning(
                        "Queue full for slot %s with no cron notification to evict: "
                        "dropping this one",
                        slot.key,
                    )
                    return QUEUE_FULL
                evicted = slot.queue_pop(index)
                logger.warning(
                    "Queue full for slot %s: evicting the oldest cron notification", slot.key
                )
                _remove_queued_by_id(slot.messages, evicted["id"])
                # Open dashboards render queue cards from WebSocket frames, not
                # from this slot's message list.
                state.broadcast_ws("queue_cancel", {"slot": slot.key, "queue_id": evicted["id"]})
        _broadcast_queue_push(state, slot, queue_cron_notification(slot, text, origin.label))
        return DELIVERED_QUEUED
    if origin.kind == ORIGIN_APP:
        from kiro_crew.dashboard.chat_utils import MCP_APP_MESSAGE_KIND
        from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES

        if len(slot._queue) >= MAX_LIVE_QUEUE_ENTRIES:
            return QUEUE_FULL
        # The label rides the entry meta beside the containment stamp: the drain
        # builds the inject row from it. The card's cls is plain CSS, because a
        # JSON cls replaces the stored meta on an HTTP rebuild.
        qid = slot.queue_append(
            text,
            kind=MCP_APP_MESSAGE_KIND,
            meta={"appLabel": origin.label, **(admission or {})},
        )
        slot.append(
            "queued",
            text,
            "msg msg-queued",
            meta={"kind": MCP_APP_MESSAGE_KIND, "appLabel": origin.label, "queueId": qid},
        )
        _broadcast_queue_push(state, slot, qid)
        return DELIVERED_QUEUED
    if origin.kind == ORIGIN_WEBHOOK:
        from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
        from kiro_crew.dashboard.chat_delivery import EXPANSIONS_OFF_META_KEY
        from kiro_crew.dashboard.chat_utils_injected_rows import (
            TEXT_INJECTED_META_KEY,
            WEBHOOK_MESSAGE_KIND,
        )
        from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES
        from kiro_crew.dashboard.webhook_queue import CONNECTION_META_KEY, CUT_META_KEY
        from kiro_crew.external_message_contract import with_out_of_memory

        if len(slot._queue) >= MAX_LIVE_QUEUE_ENTRIES:
            return QUEUE_FULL
        if origin.admit is not None and not origin.admit():
            return NOT_DELIVERED
        # Both keys ride the entry onto the row the drain writes: the name the card
        # shows, and the mark that keeps the row and its whole turn out of memory.
        named = with_out_of_memory({"webhookLabel": origin.label})
        # A program's text is not the person's: a ``$skill`` name or a local picture path
        # in it stays text.
        literal = {EXPANSIONS_OFF_META_KEY: True, TEXT_INJECTED_META_KEY: True}
        entry_meta = {**named, **literal, **(admission or {})}
        if origin.connection:
            entry_meta[CONNECTION_META_KEY] = origin.connection
            entry_meta[CUT_META_KEY] = origin.cut_mark
        if origin.untrusted:
            entry_meta[CARD_ORIGIN_META_KEY] = True
        if origin.delivery_id:
            # Rides onto the row the drain writes, as every entry meta key does.
            entry_meta[DELIVERY_ID_META_KEY] = origin.delivery_id
        qid = slot.queue_append(text, kind=WEBHOOK_MESSAGE_KIND, meta=entry_meta)
        if origin.untrusted:
            stamp_outside_sender(slot, qid)
        slot.append(
            "queued",
            text,
            "msg msg-queued",
            meta={"kind": WEBHOOK_MESSAGE_KIND, **named, "queueId": qid},
        )
        _broadcast_queue_push(state, slot, qid)
        return DELIVERED_QUEUED
    if origin.kind == ORIGIN_RESOURCE:
        from kiro_crew.dashboard.chat_utils_injected_rows import (
            RESOURCE_INSTRUCTION_META_KEY,
            RESOURCE_WAKE_KIND,
            resource_inject_row,
        )
        from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES

        if len(slot._queue) >= MAX_LIVE_QUEUE_ENTRIES:
            return QUEUE_FULL
        # As an app message: the identity rides the entry meta beside the
        # containment stamp, so the drain can build the row and re-check the stamp.
        # The instruction revision is recorded so ``queued_wake`` can tell an
        # entry from before a same-id resubscribe with a new instruction.
        identity = resource_inject_row(origin.label, origin.subscription)[2]
        identity.pop("injectKind")
        if origin.instruction_rev is not None:
            identity[RESOURCE_INSTRUCTION_META_KEY] = origin.instruction_rev
        marks = _resource_marks(origin)
        qid = slot.queue_append(
            text,
            kind=RESOURCE_WAKE_KIND,
            meta={**identity, **marks, **(admission or {})},
        )
        slot.append(
            "queued",
            text,
            "msg msg-queued",
            meta={"kind": RESOURCE_WAKE_KIND, **identity, "queueId": qid},
        )
        _broadcast_queue_push(state, slot, qid)
        return DELIVERED_QUEUED
    raise ValueError(f"unknown delivery origin: {origin.kind!r}")


def _broadcast_queue_push(state: "DashboardState", slot: "_ChatSlot", queue_id: str) -> None:
    """Draw the new entry's card on open dashboards, which render from WS frames.

    The frame carries the entry's wire view (``queue_entry_view``), the same
    content and meta a slot-detail fetch would list for it.
    """
    from datetime import datetime, timezone

    from kiro_crew.dashboard.chat_delivery import queue_entry_view

    entry = next((e for e in slot._queue if e.get("id") == queue_id), None)
    if entry is None:
        return
    view = queue_entry_view(entry)
    push: dict[str, Any] = {
        "slot": slot.key,
        "content": view["content"],
        "ts": datetime.now(timezone.utc).isoformat(),
        "queue_id": queue_id,
    }
    if view.get("meta"):
        push["meta"] = view["meta"]
    from kiro_crew.dashboard import responsive_chat as _rc

    _rc.mark_written_on_push(slot, queue_id, push)
    state.broadcast_ws("queue_push", push)


async def _deliver_peer(
    state: "DashboardState",
    slot: "_ChatSlot",
    text: str,
    origin: Origin,
    admission: dict | None,
    queue_meta: dict | None,
    relay_meta: dict | None = None,
    author: dict | None = None,
) -> str:
    """A peer's text: the steer arm when asked, else queue or run it.

    On an idle slot whose queue already holds entries the text queues behind
    them and the queue drains, so it never runs ahead of an older entry.

    The steer writes the ``user`` steer row; the queue-or-run path writes the
    ``user`` row a queued or started send gets. ``user_origin=False`` on both, so
    a peer never inherits the person's exemption from the drain's linked drop.
    *queue_meta* rides the queue entry only (``enqueue_or_run_prompt``'s
    ``extra_meta``), and *admission* is the steer's requeue baseline. *author* is
    the server-derived request author shared by the direct, queued and steered rows.
    This server adds :data:`SOUND_AUTOMATION_META_KEY` after the caller's metadata,
    so request input cannot choose the sound verdict.
    """
    if origin.steer:
        if not slot.running:
            # The turn ended before this ran. Never fall through to queue-or-run
            # here: the caller's fallback delivers it, and two arms would run it twice.
            return NOT_DELIVERED
        from kiro_crew.dashboard.chat_delivery import (
            STEER_REQUEUED,
            STEER_STEERED,
            steer_into_running_turn,
        )

        if origin.outside_text:
            from kiro_crew.dashboard.deny_override import note_steer

            # Before the steer's own first wait, as it marks the other texts it takes.
            note_steer(slot, loop_wake=False, state=state, outside_text=True)
        outcome = await steer_into_running_turn(
            state,
            slot,
            text,
            # The owner's own words keep the owner's running turn as typed text does.
            user_origin=origin.owner,
            owner_origin=origin.owner,
            automation_origin=not origin.owner,
            admission=admission,
            relay_meta=relay_meta,
            author=author,
            held_peer=bool(origin.held),
            delivery_id=origin.held or None,
            held_key=origin.mark,
            held_entry=origin.entry,
            sender_key=origin.caller_key,
        )
        if outcome == STEER_STEERED:
            return DELIVERED_STEERED
        if outcome == STEER_REQUEUED:
            return DELIVERED_REQUEUED
        return NOT_DELIVERED
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.chat_runner import _run_chat
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY
    from kiro_crew.tracing import steps as trace_steps

    async def _run_peer_chat(run_state, run_slot, prompt: str) -> None:
        if origin.untrusted:
            await _run_chat(
                run_state,
                run_slot,
                prompt,
                _sound_automation=True,
                _card_origin=True,
                _outside_sender=True,
                _channel_replies=origin.replies_to,
            )
        elif origin.owner:
            # The owner's own words: a turn of the chat's mode, as a typed send's.
            await _run_chat(
                run_state,
                run_slot,
                prompt,
                _directive_user_origin=True,
                _directive_owner_origin=True,
                _channel_replies=origin.replies_to,
            )
        else:
            await _run_chat(
                run_state,
                run_slot,
                prompt,
                _sound_automation=True,
                _live_sender_key=origin.caller_key,
                _outside_text=origin.outside_text,
                _listed_sender=origin.listed,
                _channel_replies=origin.replies_to,
            )

    if origin.start_only:
        from kiro_crew import crew_pause

        # Checked with no await before the run arm below, which then cannot queue.
        if slot.running or crew_pause.holds_send(slot, person=origin.owner):
            return NOT_DELIVERED
    ids_before = {item["id"] for item in slot._queue}
    # The turn this starts, now or at its drain, links to the sender's (tracing/steps.py).
    with trace_steps.sending(origin.sender) as sender_meta:
        started = slot.enqueue_or_run_prompt(
            text,
            _run_peer_chat,
            state,
            extra_meta={
                **(queue_meta or {}),
                **sender_meta,
                SOUND_AUTOMATION_META_KEY: True,
                **({CARD_ORIGIN_META_KEY: True} if origin.untrusted else {}),
                **({OUTSIDE_TEXT_META_KEY: True} if origin.outside_text else {}),
            },
            relay_meta=relay_meta,
            author=author,
            at_head=origin.at_head,
            behind_waiting=not origin.start_only,
            person=origin.owner,
        )
    if not started and creator_vouches(state, slot, origin.caller_key):
        for queue_id in {item["id"] for item in slot._queue} - ids_before:
            stamp_live_sender(slot, queue_id, origin.caller_key)
    if not started and origin.replies_to:
        for queue_id in {item["id"] for item in slot._queue} - ids_before:
            stamp_channel_replies(slot, queue_id, origin.replies_to)
    if not started and origin.untrusted:
        for queue_id in {item["id"] for item in slot._queue} - ids_before:
            stamp_outside_sender(slot, queue_id)
    if not started and not slot.running:
        started = await drain_behind_waiting(state, slot, ids_before)
    return DELIVERED_TURN if started else DELIVERED_QUEUED


async def drain_behind_waiting(
    state: "DashboardState", slot: "_ChatSlot", ids_before: set[str]
) -> bool:
    """Drain an idle *slot* whose queue a text just joined; whether that text started.

    *ids_before* are the queue ids from before ``enqueue_or_run_prompt(...,
    behind_waiting=True)`` queued the text. The text joined entries already
    waiting on this idle slot, such as a held steer a failed turn handed on, and
    the drain starts the oldest of them first. The drain can pass every entry
    ahead (unsent restored cards, dropped admissions) and start this one, which
    then counts as started.
    """
    own_ids = {item["id"] for item in slot._queue} - ids_before
    if not own_ids:
        return False
    return not own_ids.isdisjoint(await _drain_idle_queue(state, slot))


async def _drain_idle_queue(state: "DashboardState", slot: "_ChatSlot") -> list[str]:
    """Start the queued head of an idle *slot*, under its lock, if a drain may run now.

    Returns the ids of the queue entries the started turn consumed (none when
    nothing started).
    """
    from kiro_crew.dashboard.chat_runner import (
        _STARTED_QUEUE_IDS,
        _start_next_queued_turn,
        idle_slot_admits_drain,
    )

    started_ids: list[str] = []
    async with slot._lock:
        if slot.executor == "remote" or not idle_slot_admits_drain(state, slot):
            return started_ids
        collecting = _STARTED_QUEUE_IDS.set(started_ids)
        slot._turn_admission_reserved = True
        try:
            await _start_next_queued_turn(state, slot)
        finally:
            slot._turn_admission_reserved = False
            _STARTED_QUEUE_IDS.reset(collecting)
            state.push_slots_update()
    return started_ids
