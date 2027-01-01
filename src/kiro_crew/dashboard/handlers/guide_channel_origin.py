"""Which channel turn in a dashboard slot may raise and read change cards.

A message from a messaging channel can run its turn in a dashboard slot (a Slack
thread linked to a chat, a code channel). Such a turn is refused every guide and
card operation with ``channel_caller`` (``guide._resolve_agent_caller``), except
one: the turn the owner's own typed message opened may use the change-card
operations (:data:`CHANNEL_CARD_OPERATIONS`), and the card it raises is shown in
that channel (``change_card_channel``), where only the owner presses it.

The owner is read from the channel's own positive record of who opened the running
turn, never from text the turn carries. For Slack that is
``slack.permission_cards.card_turn``: the owner's own typed message opened the
running turn, the same task still runs it, no listed person's text entered the
session since and no text was steered into the turn. No other channel keeps such a
record for a turn in a dashboard slot, so their turns keep the refusal.

A turn on a channel's own session, not in the dashboard slot that mirrors it (a
plain Slack DM or a thread no chat is linked to, a Discord direct message or allowed
thread), is refused with ``no_dashboard_turn``. The exception is
:func:`channel_lease_turn_admitted`: the turn the owner's own typed Slack message
opened on Slack's own session (``card_turn``), or the Discord owner's
(``discord.change_card_turns.owner_turn``), may use the change-card operations too.
Every other turn on a channel's own session keeps the refusal (:func:`lease_refusal`).
When that conversation has no slot yet (a Discord conversation's first message, a
closed tab), :func:`surface_for_lease_turn` surfaces it first (``channel_slot_live``).
A Discord owner turn's card first waits for the turn's message to reach the transcript
(``discord.change_card_turns.question_written``), so the card is drawn below it.

A turn any text was steered into (a channel's, another person's, the owner's own, an
app's or a scheduled run's) stays refused. A turn a Slack ``member`` opened is
refused with :data:`CODE_TEAMMATE`: a teammate asks for a change from the dashboard.

The checks run on the gateway's event loop, so they read only memory there: the
shared-session record is read in a worker thread first (``shared_session_marked``),
after which ``card_turn`` answers from memory, and the people record that names a
``member`` is read in a worker thread (``running_turn_member_off_loop``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The guide operations an owner's channel turn may use: the change-card agent half,
#: every route that raises a card through ``change_cards.propose_for_caller`` among
#: them (``test_every_route_that_raises_a_card_is_a_channel_card_operation``).
CHANNEL_CARD_OPERATIONS = frozenset(
    {
        "cards.kinds",
        "cards.find_setting",
        "cards.member_capabilities",
        "cards.diagnose",
        "cards.propose",
        "cards.status",
        # ``request_server`` and ``propose_hook``: an MCP server card and a hook card.
        "cards.request_server",
        "cards.request_hook",
        # A Bot's request for a card on itself (``kirocrew-mate``), in its own chat.
        "member.propose_self",
    }
)

#: The refusal code for a teammate's channel turn.
CODE_TEAMMATE = "channel_teammate_use_dashboard"
_TEAMMATE = (
    CODE_TEAMMATE,
    "channel turn of a teammate",
    "a teammate asks for this change from the dashboard, not a messaging channel",
)

#: The slot's marks that text was steered into its running turn, from anyone.
_STEER_FLAGS = ("_turn_channel_narrowed", "_turn_foreign_steered", "_turn_steered")


def _session_key(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return str(effective_session_key(slot) or "")


def _steered(slot: Any) -> bool:
    """Whether any text was steered into the turn *slot* runs or mirrors."""
    return any(getattr(slot, flag, False) is True for flag in _STEER_FLAGS)


def channel_turn_sender_is_owner(slot: Any) -> bool:
    """Whether the owner's own typed channel message opened *slot*'s running turn."""
    try:
        from kiro_crew.slack.permission_cards import card_turn

        return card_turn(_session_key(slot)) is not None
    except Exception:
        logger.debug("could not read who opened the channel turn", exc_info=True)
        return False


def _owner_lease_turn(slot: Any) -> bool:
    """Whether the owner's own typed message opened the channel turn on *slot*'s session."""
    try:
        key = _session_key(slot)
    except Exception:
        logger.debug("could not read the slot's session key", exc_info=True)
        return False
    return _owner_lease_turn_on(key)


def _owner_lease_turn_on(key: str) -> bool:
    """Whether the owner's own typed message opened the channel turn on session *key*."""
    try:
        from kiro_crew.slack.permission_cards import card_turn

        opener = card_turn(key)
        # A plain Slack door's turn holds Slack's own session (it noted its manager);
        # a linked thread's runs in the slot and is :func:`refusal`'s.
        if opener is not None and opener.sessions is not None:
            return True
    except Exception:
        logger.debug("could not read who opened the Slack turn", exc_info=True)
    try:
        from kiro_crew.discord.change_card_turns import owner_turn

        return owner_turn(key) is not None
    except Exception:
        logger.debug("could not read who opened the Discord turn", exc_info=True)
        return False


def channel_lease_turn_admitted(slot: Any, operation: str) -> bool:
    """Whether the owner's own typed channel message opened the turn running *slot*'s session.

    For a slot whose session runs a channel's own turn, not a dashboard one: only the
    change-card operations, only while that turn has the record, and never once any
    text was steered into it.
    """
    if operation not in CHANNEL_CARD_OPERATIONS or _steered(slot):
        return False
    return _owner_lease_turn(slot)


async def _teammate_opened(slot: Any) -> bool:
    try:
        from kiro_crew.slack.turn_requester import running_turn_member_off_loop

        return await running_turn_member_off_loop(_session_key(slot)) is not None
    except Exception:
        logger.debug("could not read the channel turn's member", exc_info=True)
        return False


async def _read_marks(slot: Any) -> None:
    """Read the shared-session record in a worker thread, so ``card_turn`` answers
    from memory on the loop. A failed read leaves every session marked."""
    try:
        await _read_marks_on(_session_key(slot))
    except Exception:
        logger.debug("could not read the slot's session key", exc_info=True)


async def _read_marks_on(key: str) -> None:
    try:
        from kiro_crew.slack.turn_requester import shared_session_marked

        await asyncio.to_thread(shared_session_marked, key)
    except Exception:
        logger.debug("could not read the shared-session record", exc_info=True)


async def surface_for_lease_turn(state: Any, session_key: str, operation: str) -> bool:
    """Surface the slot of the conversation *session_key* when its owner's turn asks.

    For a caller no live slot answers: the change-card operations of a turn the owner's
    own typed channel message opened on that conversation's own session, which has no
    dashboard slot yet (a Discord conversation's first message, a closed tab). Returns
    whether the slot was surfaced; :func:`lease_refusal` then decides on it as usual.
    """
    from kiro_crew.messaging.link import is_channel_session_key

    if operation not in CHANNEL_CARD_OPERATIONS or not is_channel_session_key(session_key):
        return False
    await _read_marks_on(session_key)
    if not _owner_lease_turn_on(session_key):
        return False
    await _question_written(key=session_key)
    from kiro_crew.dashboard import channel_slot_live

    return await channel_slot_live.surface_running(state, session_key)


async def _question_written(slot: Any = None, *, key: str = "") -> None:
    """Wait (bounded) for a Discord owner turn's message to reach the transcript."""
    try:
        from kiro_crew.discord.change_card_turns import question_written

        await question_written(key or _session_key(slot))
    except Exception:
        logger.debug("could not wait for the Discord message to be written", exc_info=True)


async def lease_refusal(slot: Any, operation: str) -> tuple[int, str, str, str] | None:
    """``None`` to admit the channel turn on *slot*'s session to *operation*, else why not.

    The refusal is ``(status, code, audit detail, message)``. Called for a slot that
    runs no turn of its own.
    """
    card_operation = operation in CHANNEL_CARD_OPERATIONS and not _steered(slot)
    if card_operation:
        await _read_marks(slot)
    if channel_lease_turn_admitted(slot, operation):
        if card_operation:
            await _question_written(slot)
        return None
    if card_operation and await _teammate_opened(slot):
        return (403, *_TEAMMATE)
    return (
        409,
        "no_dashboard_turn",
        "no dashboard turn",
        "this request did not come from a message sent in the dashboard",
    )


async def refusal(slot: Any, operation: str) -> tuple[str, str, str] | None:
    """``None`` to admit *slot*'s channel turn to *operation*, else why not.

    The refusal is ``(code, audit detail, message)``. Called for a slot whose
    running turn a channel opened or narrowed.
    """
    opened_here = getattr(slot, "_turn_channel_origin", False) is True
    # Any text steered into the turn, from anyone, ends "the owner asked for this".
    if operation in CHANNEL_CARD_OPERATIONS and opened_here and not _steered(slot):
        await _read_marks(slot)
        if channel_turn_sender_is_owner(slot):
            return None
        if await _teammate_opened(slot):
            return _TEAMMATE
    return (
        "channel_caller",
        "channel turn",
        "this message came from a messaging channel, not the dashboard",
    )
