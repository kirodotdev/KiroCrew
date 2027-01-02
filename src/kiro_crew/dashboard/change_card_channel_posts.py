"""The change cards a channel shows: which message shows each, its redraws and its press.

Slack (``slack.change_card_actions``) and Discord (``discord.change_card_actions``)
show a change card the owner's own message asked for, and only the owner presses it
there. What the two share lives here: the message that shows each card and the
revision it shows (:class:`Shown`), posting a card once (:func:`post`), redrawing it
after every change (:func:`card_changed`, one redraw at a time per card), and the
press on one of its buttons (:func:`handle_press`). A channel's own module draws the
card for its platform and makes the transport calls (:class:`Half`), nothing more.

A press applies the revision its own button names (``kc_card_<op>_r<revision>_<id>``),
never the store's current one, and only when the message shows that revision and has
a button for that op. Both are set only after a post or an edit reached the channel,
so a card revised in the dashboard whose redraw did not arrive is answered
``stale_revision``. A press of a button drawn before a redraw (a client that had not
drawn the edit yet: another revision, or an op the redraw took away) is answered as
stale before anything runs: the presser is told to read it again
(``change_card_channel_press.STALE_TEXT``) and the card is redrawn. A card that
changed while its first post was on its way is redrawn once the post is kept.

A second press while one runs is answered by the card store itself: a running card
is ``card_busy`` and a finished op a replay, from any surface.

The records are in memory on purpose, as the permission cards' are
(``slack.permission_cards``): after a restart a press finds nothing and the dashboard
still answers the card.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from kiro_crew.dashboard import change_card_channel
from kiro_crew.dashboard import change_card_channel_press as channel_press

logger = logging.getLogger(__name__)

POST_OPERATION = "change_card.channel_post"

#: How many shown cards are kept for a press; the oldest is forgotten first.
SHOWN_MAX = 64
#: How long a post or a redraw may take before it is given up.
TIMEOUT_SECS = 15.0

NOT_SHOWN_TEXT = "This card is not open here any more. Answer it in the dashboard."


class Half(Protocol):
    """One channel's drawing and transport for a card it shows."""

    @property
    def channel(self) -> str:
        """The channel's name in an SEL caller: ``slack`` or ``discord``."""

    async def outbound_permitted(self) -> bool:
        """Whether the card's conversation may be written now: the channel is up and
        the session has not disconnected it."""

    async def draw(self, card: dict[str, Any]) -> change_card_channel.Drawn | None:
        """*card* as the channel's payload, or ``None`` when it cannot be shown."""

    async def edit(self, where: str, message: str, drawn: change_card_channel.Drawn) -> bool:
        """Put *drawn* in the message; True only when the channel took the edit."""


@dataclass
class Shown:
    """The message that shows one card."""

    half: Half
    #: The conversation: a Slack channel id, a Discord channel id.
    where: str
    #: The message: a Slack ts, a Discord message id.
    message: str
    #: The revision the message shows, which a press applies. Set by a post or an
    #: edit the channel took, never by a change the channel has not drawn yet.
    revision: int
    #: The ops the message has a button for, set with *revision*: a press of any other
    #: op is of a button a redraw has taken off the message.
    ops: frozenset[str] = frozenset()
    #: The card as last heard, for a redraw after the store has dropped it.
    latest: dict[str, Any] = field(default_factory=dict)


#: ``card id -> the message that shows it``.
_shown: dict[str, Shown] = {}
#: The cards a redraw runs for, and those that changed again while it ran.
_redrawing: set[str] = set()
_dirty: set[str] = set()
_tasks: set["asyncio.Task[None]"] = set()


def shown(card_id: str) -> Shown | None:
    """The message that shows *card_id* in a channel, if one does."""
    return _shown.get(card_id)


def _drawn_as(card: dict[str, Any]) -> tuple[Any, ...]:
    """What a message draws from *card*: a card that differs here needs a redraw."""
    return (
        change_card_channel.revision_of(card),
        card.get("status"),
        bool(card.get("step_running")),
    )


def audit(channel: str, caller: str, outcome: str, resources: str, error: str = "") -> None:
    """One ``change_card.channel_post`` SEL row for a post in *channel*."""
    channel_press.audit(
        channel_press.ChannelPresser(channel, caller, True),
        outcome,
        resources,
        error,
        operation=POST_OPERATION,
    )


async def post(
    half: Half,
    state: Any,
    card: dict[str, Any],
    *,
    caller: str,
    where: str,
    still_asked: Callable[[], bool],
    send: Callable[[change_card_channel.Drawn], Awaitable[Any]],
) -> bool:
    """Post *card* through *send* once, and keep the message that shows it.

    *send* takes what :meth:`Half.draw` drew and answers the new message's id.
    *still_asked* is asked again after the awaits, right before the post: False when
    the turn that asked has ended. False, and nothing posted, when the card is shown
    already, the channel may not be written, or the card cannot be drawn. A card the
    store holds differently once the message is kept (it changed while the post was on
    its way, and no redraw could find the message yet) is redrawn.
    """
    card_id = str(card.get("id") or "")
    if not card_id or card_id in _shown:
        return False
    if not await half.outbound_permitted():
        return False
    drawn = await half.draw(card)
    if drawn is None or not still_asked():
        return False
    resources = f"card={card_id} kind={card.get('kind')} channel={where}"
    try:
        message = await asyncio.wait_for(send(drawn), TIMEOUT_SECS)
    except Exception:
        logger.warning("a change card could not be posted in %s", half.channel, exc_info=True)
        message = None
    if not message:
        audit(half.channel, caller, "error", resources, "post failed")
        return False
    while len(_shown) >= SHOWN_MAX:
        _shown.pop(next(iter(_shown)), None)
    _shown[card_id] = Shown(
        half, where, str(message), change_card_channel.revision_of(card), drawn.ops, dict(card)
    )
    audit(half.channel, caller, "allowed", resources)
    current = _current(state, card_id, card)
    if _drawn_as(current) != _drawn_as(card):
        card_changed(state, current)
    return True


def card_changed(state: Any, card: dict[str, Any]) -> None:
    """Redraw *card* if a channel shows it. Never waits: the redraw runs as a task.

    Redraws of one card run one at a time and each draws the card as the store holds
    it then, so the message ends on the card's last state whatever order they ran in.
    """
    card_id = str(card.get("id") or "")
    record = _shown.get(card_id)
    if record is None:
        return
    record.latest = dict(card)
    if card_id in _redrawing:
        _dirty.add(card_id)
        return
    _redrawing.add(card_id)
    task = asyncio.get_running_loop().create_task(_redraw_until_clean(state, card_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _redraw_until_clean(state: Any, card_id: str) -> None:
    try:
        while True:
            _dirty.discard(card_id)
            await _redraw(state, card_id)
            if card_id not in _dirty:
                return
    finally:
        _redrawing.discard(card_id)
        _dirty.discard(card_id)


def _current(state: Any, card_id: str, fallback: dict[str, Any]) -> dict[str, Any]:
    from kiro_crew.dashboard.change_cards import CardError, card_store_for

    try:
        store = card_store_for(state)
        current: dict[str, Any] = store.public(store.get(card_id))
        return current
    except CardError:
        return fallback


async def _redraw(state: Any, card_id: str) -> None:
    record = _shown.get(card_id)
    if record is None:
        return
    half = record.half
    try:
        if not await half.outbound_permitted():
            return
        card = _current(state, card_id, record.latest)
        drawn = await half.draw(card)
        if drawn is None:
            return
        if await asyncio.wait_for(half.edit(record.where, record.message, drawn), TIMEOUT_SECS):
            record.revision = change_card_channel.revision_of(card)
            record.ops = drawn.ops
            record.latest = card
    except Exception:
        logger.warning("a change card could not be redrawn in %s", half.channel, exc_info=True)


async def handle_press(
    state: Any,
    presser: channel_press.ChannelPresser,
    action_id: str,
    *,
    where: str,
    message: str,
    tell: Callable[[str], Awaitable[None]],
    value: str | None = None,
) -> None:
    """A press on a change card's button, answered privately through *tell*.

    Only the owner's press on the message this gateway drew for that card runs (in
    *where*, message *message*; *value*, when the channel sends one, must be the card
    id), of a button that message draws for the revision it shows, and it applies the
    revision the button names.
    """
    parsed = change_card_channel.parse_action_id(action_id)
    if parsed is None:
        channel_press.audit(presser, "denied", f"channel={where}", "not a card button")
        await tell(NOT_SHOWN_TEXT)
        return
    op, card_id, revision = parsed
    if not presser.is_owner:
        outcome = await channel_press.press(state, card_id, op, presser)
        await tell(outcome.message)
        return
    record = _shown.get(card_id)
    if (
        record is None
        or record.half.channel != presser.channel
        or record.where != where
        or not message
        or record.message != message
        or (value is not None and value != card_id)
    ):
        # Drawn before a restart, by another message, or not by this gateway.
        channel_press.audit(
            presser, "denied", f"card={card_id} op={op} channel={where}", "card not shown here"
        )
        await tell(NOT_SHOWN_TEXT)
        return
    if op not in record.ops:
        # A button the message drew before a redraw took it away (a client that had
        # not drawn the edit yet): what the message shows now is not that press.
        channel_press.audit(
            presser, "denied", f"card={card_id} op={op} channel={where}", "op not shown"
        )
        await tell(channel_press.STALE_TEXT)
        card_changed(state, record.latest)
        return
    if revision != record.revision:
        # A button drawn for a revision other than the one the message shows.
        channel_press.audit(
            presser, "denied", f"card={card_id} op={op} channel={where}", "revision not shown"
        )
        await tell(channel_press.STALE_TEXT)
        card_changed(state, record.latest)
        return
    outcome = await channel_press.press(state, card_id, op, presser, revision=revision)
    if not outcome.ok:
        await tell(outcome.message)
    # The card's own broadcast redraws it after a change; a refused press redraws it
    # too, so a card answered or revised elsewhere shows how it stands.
    card_changed(state, outcome.card or record.latest)


async def drain() -> None:
    """Wait for every running redraw (tests)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)
        # A finished task leaves _tasks through its done callback, which the
        # loop runs a pass later; gather of finished tasks never yields, so
        # without this the loop above spins and the callback never runs.
        await asyncio.sleep(0)


async def stop(_app: Any = None) -> None:
    """End every running redraw: the gateway's shutdown (``app.on_shutdown``)."""
    running = list(_tasks)
    for task in running:
        task.cancel()
    if running:
        await asyncio.gather(*running, return_exceptions=True)


def reset() -> None:
    """Forget every shown card (tests)."""
    _shown.clear()
    _redrawing.clear()
    _dirty.clear()
    _tasks.clear()
