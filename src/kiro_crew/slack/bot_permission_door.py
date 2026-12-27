"""The ``permissions`` flow on a Bot's own Slack app: the opener and the press.

The owner grants a listed person a role or permission lines in plain words; the
agent calls the ``permissions`` tool, and ``slack.permission_cards`` posts a card
with Save and Cancel. On the built-in Slack its doors record the owner's message
(``note_slack_opener``) and its interaction handler takes the press. On a Bot that
has its own Slack app (a channel server) the channel host is that door:

* :func:`note_owner_turn` records the opener once the owner's own typed message,
  named by the host's owner check, started a turn of the Bot's chat;
* :func:`take_press` hands a press on a card to ``handle_bot_press``, for a press
  the server took off the app itself, live.

The card is posted, and its press answered, through that same app
(:class:`~kiro_crew.slack.bot_card_poster.BotCardPoster`). Every guard of the card
code holds: the lapse, the stale check, the card naming the person, nothing stored
before Save, and a press counting only from the owner, on that card's message, in
that conversation, through that app.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


def is_card_press(event: dict[str, Any]) -> bool:
    """Whether *event* is a press on a permissions card's button."""
    from kiro_crew.slack.permission_cards import ACTION_IDS

    d = event.get("data") or {}
    return d.get("kind") == "interactive" and d.get("action_id") in ACTION_IDS


def live_press(event: dict[str, Any]) -> bool:
    """Whether the server took *event* off the app itself now, from a person.

    The same proof a listed message needs (``deliver.listed_message``), for a press:
    the shim's ``live`` mark and the server start that vouched for it.
    """
    d = event.get("data") or {}
    vouched = event.get("vouched")
    return (
        d.get("live") == "true"
        and d.get("sender_is_bot") == "false"
        and bool(d.get("workspace"))
        and callable(vouched)
        and vouched() is True
    )


def _poster(host: Any, server: str, bot: str) -> Any:
    from kiro_crew.slack.bot_card_poster import BotCardPoster

    async def call(tool: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        return await host.call_as_harness(server, bot, tool, arguments)  # type: ignore[no-any-return]

    return BotCardPoster(call)


async def take_press(
    host: Any,
    server: str,
    bot: str,
    event: dict[str, Any],
    is_owner: Callable[[str], bool],
    entry_owner: str,
) -> None:
    """Answer a live press on a card, through the app it came from.

    Two Bots of one server both see the press; only the one whose door the card
    was posted on answers it. A card no door is waiting on (lapsed, pressed before,
    made before a restart) is answered by nobody here.
    """
    from kiro_crew.slack import permission_cards
    from kiro_crew.slack.sender_label import records_hold

    d = event["data"]
    if permission_cards.card_door(str(d.get("value") or "")) != (server, bot):
        return
    workspace = str(d.get("workspace") or "")
    try:
        await permission_cards.handle_bot_press(
            (server, bot),
            _poster(host, server, bot),
            is_owner,
            workspace=workspace,
            records_hold=lambda: records_hold(workspace),
            channel=str(d.get("conversation_id") or ""),
            user=str(d.get("user_id") or ""),
            msg_ts=str(d.get("message_id") or ""),
            thread_ts=str(d.get("thread_id") or "") or None,
            action_id=str(d.get("action_id") or ""),
            card_id=str(d.get("value") or ""),
        )
    except Exception:
        logger.warning("channel host: a permissions card press failed", exc_info=True)


def _owner_label(entry_owner: str) -> str:
    from kiro_crew.config.sections_slack import is_slack_user_id

    return f"the Kiro Crew owner (<@{entry_owner}>)" if is_slack_user_id(entry_owner) else ""


def note_owner_turn(
    slot: Any,
    host: Any,
    server: str,
    bot: str,
    event: dict[str, Any],
    is_owner: Callable[[str], bool],
    entry_owner: str,
) -> None:
    """Record that the owner's message opened the turn now running in *slot*.

    Called the moment that message started the turn (``deliver_to_session``'s
    ``on_owner_turn``), so the slot's running task is that turn. Every answer and card of
    it goes in the message's thread.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.slack import permission_cards
    from kiro_crew.slack.sender_label import records_hold

    task = getattr(slot, "task", None)
    if task is None or task.done():
        return
    d = event["data"]
    workspace = str(d.get("workspace") or "")
    permission_cards.note_bot_opener(
        effective_session_key(slot),
        task=task,
        channel=str(d.get("conversation_id") or ""),
        thread_ts=str(d.get("thread_id") or d.get("message_id") or ""),
        door=(server, bot),
        poster=_poster(host, server, bot),
        is_owner=is_owner,
        owner_label=_owner_label(entry_owner),
        slot=slot,
        workspace=workspace,
        records_hold=lambda: records_hold(workspace),
    )
