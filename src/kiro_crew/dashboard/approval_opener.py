"""Whose authority an approval card was asked with, kept until its late answer is used.

A card can outlive its turn's wait (``deferred_approvals``), so its yes can come when
another turn runs. A yes to one opener's call is never the answer to another's, so each
late answer is kept under the opener of the turn that asked (:func:`opener_of`):

* The chat's own turns share one opener, ``""``. With no teammate about, each of them has
  the same authority.
* Any other turn (a linked channel's, an app's, a Dashboard card's reply, another person's,
  every turn under the Shared Crew preview) is its own opener. Its late answer reaches that
  turn and the turn started to pass the answer on, and no other, not even the same sender's
  next message.

The turn that passes an answer on is a second turn of the same request, as a recovery is
(``chat_turn/turn_ledgers._queue_recovery``): it opens with the marks the asking turn had
(:class:`OpenerMarks`), so it takes no grant that turn did not take.
"""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.deny_override import (
    OUTSIDE_TEXT_META_KEY,
    _crew_is_owners_alone,
    opener_is_outside,
    others_may_steer,
)
from kiro_crew.dashboard.grant_answers import takes_answers
from kiro_crew.dashboard.slot_queue_repository import (
    APPROVAL_OPENER_KEY,
    LIVE_SENDER_KEY,
    OUTSIDE_SENDER_KEY,
    SOURCE_CHANNELS_KEY,
)

if TYPE_CHECKING:
    from kiro_crew.shared_crew.contracts import Principal

#: Between the opener and the call in a late answer's key. The deny rule follows the call
#: after a ``:``, and may hold any character, so a key is read from its start.
_SEPARATOR = "/"

#: The opener a retry carries when the turn it retries had none. No made id is spelled so.
NO_OPENER = "none"

#: Set on a slot when text of another authority reached its running turn, which is then
#: neither its opener's nor the sender's.
_MIXED_TURN_MARKS = (
    "_turn_channel_narrowed",
    "_turn_run_from_channel",
    "_turn_foreign_steered",
)


def is_chats_own(slot: Any, turn: Any) -> bool:
    """Whether *turn* is one of the chat's own, whose opener is ``""``."""
    return _crew_is_owners_alone() and takes_answers(slot, turn)


def opener_of(slot: Any, turn: Any) -> str | None:
    """The opener *turn*'s cards are asked for, or ``None`` when no late answer may be kept.

    ``None``, so the card keeps its window, for a turn whose authority has no one name:

    * any text was steered into it, whoever sent it: only the owner's own turn with nothing
      but the owner's text is still one person's (each other steer clears a live mark);
    * it runs several queued messages at once, unless all of them are the owner's;
    * it is a retry of a turn that had none (:func:`opener_of_retry`);
    * its queue entry was read back from disk, which says nothing sure about its author;
    * a background job's end started it, or it reads such a turn, where the chat takes no
      grant for it: whose work the job was is not known;
    * a Slack shared user is behind it. They answer their own turn's cards only while it
      runs, and the session's shared mark, which keeps the owner's data from it, can be
      cleared before a later turn (``slack.turn_requester``).
    """
    if is_chats_own(slot, turn):
        return ""
    if any(getattr(slot, mark, False) is True for mark in _MIXED_TURN_MARKS):
        return None
    if turn._approval_opener == NO_OPENER:
        return None
    if len(getattr(turn, "_queued_entries", ())) > 1 and turn._directive_owner_origin is not True:
        return None
    if any(
        getattr(turn, mark, False) is True
        for mark in ("_turn_provenance_restored", "_agent_started", "_kas_wake")
    ):
        return None
    if getattr(slot, "_turn_steered", False) is True and not (
        getattr(slot, "_turn_owner_sent", False) is True
        and getattr(slot, "_turn_user_sent", False) is True
    ):
        return None
    if getattr(turn, "_directive_channel_origin", False) is True:
        from kiro_crew.slack.turn_requester import shared_session_marked_in_memory

        if shared_session_marked_in_memory(turn.session_key):
            return None
    if not turn._approval_opener:
        turn._approval_opener = uuid.uuid4().hex
    return turn._approval_opener


def opener_of_retry(slot: Any, turn: Any) -> str:
    """The opener a retry of *turn* is queued with: a yes *turn* got is the retry's to use."""
    had = turn._approval_opener
    opener = opener_of(slot, turn)
    if opener is None:
        return NO_OPENER
    return opener if had else ""


async def ready_opener(turn: Any) -> None:
    """Read off the loop what :func:`opener_of` asks of a channel's *turn* from memory."""
    if getattr(turn, "_directive_channel_origin", False) is True:
        from kiro_crew.slack.turn_requester import (
            shared_session_marked,
            shared_session_marked_in_memory,
        )

        if shared_session_marked_in_memory(turn.session_key):
            await asyncio.to_thread(shared_session_marked, turn.session_key)


def opener_it_had(slot: Any, turn: Any) -> str | None:
    """The opener *turn*'s earlier cards were asked for, also once another's text joined it."""
    opener = opener_of(slot, turn)
    if opener is not None or turn._approval_opener:
        return opener or turn._approval_opener
    return "" if turn._approval_deferred else None


def opened_key(opener: str, key: str) -> str:
    """*key*, a call's name, for the turns of *opener* alone."""
    return f"{opener}{_SEPARATOR}{key}" if opener and key else key


def opener_in(key: str) -> str:
    """The opener *key* was made for. The deny rule a key can end with may hold any text."""
    return key.partition(":")[0].rpartition(_SEPARATOR)[0]


@dataclasses.dataclass(frozen=True)
class OpenerMarks:
    """What says whose turn it is, for the turn that passes a late answer on."""

    opener: str = ""
    user: bool = False
    owner: bool = False
    #: The Shared Crew teammates whose turn in a session it was: their turn rights go on,
    #: as the owner's do, while they are admitted (``turn_sender.still_admitted``).
    teammate: tuple[str, ...] = ()
    #: Every teammate whose words the asking turn ran (``turn_sender.of_turn``): the further
    #: turn rests on them too, so it follows the chat's mode only while they are admitted.
    #: Only ever withholds, so the crew's marks keep it.
    rests_on: tuple[str, ...] = ()
    channel: bool = False
    source_channels: tuple[str, ...] = ()
    sender: str = ""
    card: bool = False
    #: With *card*: an untrusted chat app sender's turn, no page's.
    outside_sender: bool = False
    outside: bool = False
    actor: str = ""
    #: Who started the asking turn, as a row's author stamp: the cards and questions the
    #: further turn raises are that person's (``shared_crew.decisions.running_turn_initiator``).
    author: dict[str, Any] | None = None
    #: A linked thread gets only its reply. Kept for the chat's own turns too.
    reply_only: bool = False

    def as_the_crews(self) -> OpenerMarks:
        """These marks less what only the machine's owner or the chat's creator has."""
        if not (self.owner or self.teammate or self.sender):
            return self
        return dataclasses.replace(self, user=False, owner=False, teammate=(), sender="")

    def run_kwargs(self) -> dict[str, Any]:
        """``_run_chat``'s arguments for a turn that starts now."""
        shown: dict[str, Any] = {"_mirror_reply_only": True} if self.reply_only else {}
        if not self.opener:
            return shown
        return {
            **shown,
            "_approval_opener": self.opener,
            "_directive_user_origin": self.user,
            "_directive_owner_origin": self.owner,
            "_directive_teammate_origin": self.teammate,
            "_directive_rests_on": self.rests_on,
            "_directive_channel_origin": self.channel,
            "_directive_source_channels": self.source_channels,
            "_live_sender_key": self.sender,
            "_card_origin": self.card,
            "_outside_sender": self.outside_sender,
            "_outside_text": self.outside,
            "_turn_actor": self.actor,
        }

    def entry_meta(self) -> dict[str, Any]:
        """The same marks, as a queue entry's meta says them (``_start_next_queued_turn``)."""
        # circular: both import through the dashboard state.
        from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
        from kiro_crew.dashboard.chat_delivery import (
            MIRROR_REPLY_ONLY_META_KEY,
            TURN_ACTOR_META_KEY,
        )

        shown: dict[str, Any] = {MIRROR_REPLY_ONLY_META_KEY: True} if self.reply_only else {}
        if not self.opener:
            return shown
        return {
            **shown,
            OUTSIDE_TEXT_META_KEY: self.outside,
            TURN_ACTOR_META_KEY: self.actor,
            **({CARD_ORIGIN_META_KEY: True} if self.card else {}),
        }

    def stamp(self, entry: dict[str, Any]) -> None:
        """And the ones the queue keeps beside the meta, in memory only."""
        if not self.opener:
            return
        entry[APPROVAL_OPENER_KEY] = self.opener
        entry["_directive_user_origin"] = self.user
        entry["_directive_owner_origin"] = self.owner
        entry["_directive_teammate_origin"] = self.teammate
        if self.rests_on:
            from kiro_crew.shared_crew.turn_sender import RESTS_ON_KEY

            entry[RESTS_ON_KEY] = self.rests_on
        entry["_directive_channel_origin"] = self.channel
        if self.source_channels:
            entry[SOURCE_CHANNELS_KEY] = self.source_channels
        if self.sender:
            entry[LIVE_SENDER_KEY] = self.sender
        if self.outside_sender:
            entry[OUTSIDE_SENDER_KEY] = True


def marks_of(turn: Any, key: str, *, asker: Principal, reply_only: bool) -> OpenerMarks:
    """The marks *turn*, which asked for the call *key* names, was opened with; *asker*
    started it.

    Read off the key: text of another authority can reach the turn while its card waits,
    and :func:`opener_of` then names it no more.
    """
    # circular: both import through the dashboard state.
    from kiro_crew.shared_crew.attribution import author_stamp
    from kiro_crew.shared_crew.turn_sender import of_turn

    opener = opener_in(key)
    if not opener:
        return OpenerMarks(reply_only=reply_only)
    return OpenerMarks(
        opener=opener,
        user=turn._directive_user_origin is True,
        owner=turn._directive_owner_origin is True,
        teammate=tuple(getattr(turn, "_directive_teammate_origin", ()) or ()),
        rests_on=of_turn(getattr(turn, "slot", None)),
        channel=turn._directive_channel_origin is True,
        source_channels=tuple(turn._directive_source_channels),
        sender=turn._vouched_sender,
        card=turn._card_origin is True,
        outside_sender=getattr(turn, "_outside_sender", False) is True,
        outside=opener_is_outside(turn),
        actor=turn._crew_log_actor,
        author=author_stamp(asker),
        reply_only=reply_only,
    )


def marks_to_reopen(slot: Any, marks: OpenerMarks) -> OpenerMarks:
    """The marks the turn that passes an answer on opens with.

    The asking turn's. Less than the owner's own when a teammate wrote in the chat under the
    Shared Crew preview: their words may be what the new turn reads.
    """
    return marks.as_the_crews() if others_may_steer(slot) else marks


def narrow_queued(slot: Any, entries: list[dict[str, Any]]) -> None:
    """Ask :func:`marks_to_reopen` again for a queued answer whose turn starts now: a
    teammate's turn can have run while it waited."""
    from kiro_crew.dashboard.chat_utils_injected_rows import APPROVAL_ANSWERED_PROMPT_KIND

    for entry in entries:
        if entry.get("kind") != APPROVAL_ANSWERED_PROMPT_KIND or not others_may_steer(slot):
            continue
        if (
            entry.get("_directive_owner_origin") is True
            or entry.get("_directive_teammate_origin")
            or entry.get(LIVE_SENDER_KEY)
        ):
            entry["_directive_user_origin"] = entry["_directive_owner_origin"] = False
            entry["_directive_teammate_origin"] = ()
            entry.pop(LIVE_SENDER_KEY, None)


__all__ = [
    "NO_OPENER",
    "OpenerMarks",
    "marks_of",
    "marks_to_reopen",
    "narrow_queued",
    "opened_key",
    "opener_in",
    "opener_it_had",
    "opener_of",
    "opener_of_retry",
    "ready_opener",
]
