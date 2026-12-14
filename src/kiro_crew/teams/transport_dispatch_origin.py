"""Who sent one queued Teams message, where its reply goes, and its queue-entry spelling.

``_CHANNEL`` names Teams in the shared queue-drain contract. ``_QueuedOrigin`` is the
conversation, service URL, sender and activity one queued message records, so the drain
replays it under its own envelope: ``_origin_kwargs`` and ``_queued_origin`` are its
queue-entry spelling, ``_entry_owner`` is the owner token ``/stop`` matches, and
``_wake_template`` is the bare inbound a drain woken by a peer channel replays onto.

``kiro_crew.teams.transport_dispatch`` imports back every name here except
``_ORIGIN_PREFIX``, ``_PERSONAL_SCOPE`` and ``_inbound_origin``, which only this module
reads; this module holds no ``TeamsDispatcher`` method and no state.
"""

from __future__ import annotations

from typing import NamedTuple

from kiro_crew.messaging.queue_drain import entry_channel, owner_token, tag_entry
from kiro_crew.teams.client import TeamsInbound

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
    raises a ``KeyError`` naming it. That case is a producer bug in ``transport_dispatch.py``
    -- both producers are there, ``_enqueue_with_receipt`` and the drain's own re-enqueue -- and
    defaulting to empty strings would address the reply to an empty conversation id,
    which is a silent misdelivery.
    """
    if entry_channel(kwargs) != _CHANNEL:
        return None
    return _QueuedOrigin(
        *(str(kwargs[f"{_ORIGIN_PREFIX}{name}"] or "") for name in _QueuedOrigin._fields)
    )
