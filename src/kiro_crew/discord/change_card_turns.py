"""Which Discord turn may raise a change card: the one the owner's own typed message opened.

The Discord gateway has a real owner: ``discord.owner_id`` (else the one id in
``discord.allowed_user_ids``), always on the allow-list
(``DiscordDispatcher._is_owner``, ``transport.resolve_owner_id``). A turn the owner's
own typed message opened in a direct message or an allowed thread may use the
change-card operations (``dashboard.handlers.guide_channel_origin``), and the card it
raises is posted where that message was (``discord.change_card_actions``).

The record is positive and kept per session. :func:`note_turn` writes it from the
turn's own task when the owner's typed message opens the turn, and drops it for any
other turn on the session: another sender's, a monitor wake, an AutoNudge or other
generated text, an option press, a replay of queued messages, a resumed dashboard
session or a ``dm_scope = "unified"`` key another channel shares. :func:`owner_turn`
answers it only while that task still holds the session's turn lease, and never once
any text was steered into the turn (:func:`note_steered`, which the dispatcher's own
steer calls before the text goes in).

Such a turn writes its message to the transcript when it is admitted
(``discord.transport_dispatch_ledger.Question``) and notes that write here
(:func:`note_question`). A card the turn raises waits for it
(:func:`question_written`), so the card is drawn below the message that asked for it.

In memory on purpose: after a restart no turn is running.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The session namespace this record admits: a unified key is shared with other channels.
_NAMESPACE = "discord"

#: Longest a card waits for its turn's message to reach the transcript. The write is
#: one row and one tab refresh, done before the model has answered at all.
QUESTION_WAIT_SECS = 5.0


@dataclass
class OwnerTurn:
    """The owner's typed Discord message that opened a session's running turn."""

    task: "weakref.ref[asyncio.Task[Any]]"
    #: The dispatcher that runs the turn, for its client and its owner check.
    dispatcher: "weakref.ref[Any]"
    #: Where the message was: the DM channel, or the thread (a thread is a channel).
    channel_id: str
    thread_id: str
    user_id: str
    message_id: str
    #: Set before any text is steered into the turn; the turn then raises no card.
    steered: bool = False
    #: The write of the message to the transcript, from when the turn was admitted.
    question: "asyncio.Future[Any] | None" = None


#: ``session key -> the owner's message that opened its running turn``.
_turns: dict[str, OwnerTurn] = {}


def _admitted_key(session_key: str) -> bool:
    from kiro_crew.messaging.link import channel_namespace_of

    return isinstance(session_key, str) and channel_namespace_of(session_key) == _NAMESPACE


def note_turn(
    dispatcher: Any,
    session_key: str,
    msg: Any,
    channel_id: str,
    *,
    own_text: bool,
    own_session: bool,
    task: "asyncio.Task[Any] | None" = None,
) -> bool:
    """Inbound *msg* opens a turn on *session_key*: record it when it is the owner's own.

    Recorded only for a person's own message (``InboundMessage.person_origin``) from
    the owner, whose text is what the person typed (*own_text*: not an option press,
    a queue replay or generated text) and which runs as its conversation's own turn
    (*own_session*: not a monitor wake, not a resumed dashboard session). Anything
    else drops the session's record. Returns whether it was recorded.
    """
    for stale in [key for key, entry in _turns.items() if _finished(entry)]:
        _turns.pop(stale, None)
    if task is None:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
    user_id = str(getattr(msg, "user_id", "") or "")
    owner = False
    try:
        owner = bool(user_id) and dispatcher._is_owner(user_id) is True
    except Exception:
        logger.debug("could not read the Discord owner", exc_info=True)
    typed = getattr(msg, "person_origin", False) is True and own_text and own_session
    if not (typed and owner and task is not None and channel_id and _admitted_key(session_key)):
        _turns.pop(session_key, None)
        return False
    _turns[session_key] = OwnerTurn(
        weakref.ref(task),
        weakref.ref(dispatcher),
        str(channel_id),
        str(getattr(msg, "thread_id", "") or ""),
        user_id,
        str(getattr(msg, "message_id", "") or ""),
    )
    return True


def note_question(session_key: str, write: "asyncio.Future[Any]") -> None:
    """The owner turn on *session_key* began writing its message to the transcript."""
    entry = _turns.get(session_key)
    if entry is not None and entry.task() is asyncio.current_task():
        entry.question = write


async def question_written(session_key: str) -> None:
    """Return once the running owner turn's message is in the transcript, bounded.

    Returns at once when no such write is pending. Never raises but for a
    cancellation of the caller: a write that failed or ran long leaves the card to
    be drawn anyway.
    """
    entry = owner_turn(session_key)
    write = entry.question if entry is not None else None
    if write is None or write.done():
        return
    try:
        await asyncio.wait_for(asyncio.shield(write), QUESTION_WAIT_SECS)
    except asyncio.TimeoutError:
        logger.warning("the Discord message of %s was not written in time", session_key)
    except Exception:
        logger.debug("the Discord message write failed", exc_info=True)


def note_steered(session_key: str) -> None:
    """Text is about to be steered into *session_key*'s running turn: it raises no card."""
    entry = _turns.get(session_key)
    if entry is not None:
        entry.steered = True


def _finished(entry: OwnerTurn) -> bool:
    task = entry.task()
    return task is None or task.done()


def owner_turn(session_key: str) -> OwnerTurn | None:
    """The owner's message that opened *session_key*'s running turn, or ``None``.

    ``None`` unless that turn's task still holds the session's turn lease and nothing
    was steered into it.
    """
    entry = _turns.get(session_key) if isinstance(session_key, str) else None
    if entry is None:
        return None
    if _finished(entry):
        _turns.pop(session_key, None)
        return None
    if entry.steered:
        return None
    dispatcher = entry.dispatcher()
    try:
        holder = getattr(getattr(dispatcher, "sessions", None), "turn_holder", None)
        if not callable(holder) or holder(session_key) is not entry.task():
            return None
    except Exception:
        logger.debug("could not read who holds the Discord turn", exc_info=True)
        return None
    return entry


async def steer(session_key: str, steer_fn: Any, text: str) -> bool:
    """Steer *text* into *session_key*'s running turn, first ending its owner record."""
    note_steered(session_key)
    return bool(await steer_fn(text))


def reset() -> None:
    """Forget every record (tests)."""
    _turns.clear()
