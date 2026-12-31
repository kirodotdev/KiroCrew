"""A Slack line for a card a channel turn waits on.

A message from a Slack channel server starts a turn in a dashboard chat. When that
turn raises a card only the dashboard shows (a tool approval, an app's host-exec
grant card, a question, a tool's request for input), the people in the Slack thread
would see the Bot go quiet. So the host posts ONE line in the thread the turn came
from, per card: what waits, that it is answered in the dashboard, and a link to the
chat there.

The line is posted by the receiving bot's own tool call (``ChannelHost.bot_call``),
after the gates the bot's own messaging tools ask, so the server's own checks judge
it as they judge the bot's reply. It names the card's kind and, for a tool approval
or a grant card, a short redacted label (the tool's or the app's name): never a
question's text, the call's input or its arguments.

The thread is known only for the turn the Slack message started
(:func:`note_turn`): it is forgotten when that turn ends, so a card a later turn
raises (one typed in the dashboard, say) posts nothing. Everything here is
best-effort: no failure reaches the card or the turn.

Nothing here answers a card. The Slack thread gets no buttons: the channel server
takes no button presses, so every card is answered in the dashboard.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

#: The kinds of card a line names.
TOOL_APPROVAL = "tool approval"
APPROVAL = "approval"
QUESTION = "question"
INPUT_REQUEST = "input request"

#: Characters of a card's title the line keeps.
SUMMARY_MAX = 80
#: Lines one turn posts at most, however many cards it raises: a looping call must
#: not flood a shared thread.
LINES_PER_TURN = 5

Post = Callable[[str, dict[str, Any]], Awaitable[Any]]


@dataclass
class _Origin:
    """The Slack thread one running turn came from, and the cards it told."""

    turn: "asyncio.Future[Any]"
    session_key: str
    post: Post
    conversation: str
    thread_id: str
    told: set[str] = field(default_factory=set)


#: Per dashboard slot key (the chat ``deliver_to_session`` resolves), the Slack thread
#: its running turn came from.
_origins: dict[str, _Origin] = {}
#: Lines still being posted, held so none is collected mid-flight.
_posting: set["asyncio.Task[None]"] = set()


def note_turn(slot: Any, post: Post, *, conversation: str, thread_id: str) -> None:
    """Remember that the turn *slot* runs now came from a Slack thread.

    *slot* is the chat the message started its turn in (``slot.task`` is the turn);
    its key finds the turn and its effective session key is the turn's identity a
    card's asking session must match. *post* is the receiving bot's own tool call;
    *thread_id* is the thread, or the top-level message a reply opens one under.
    Never raises.
    """
    # shortcut: a queued message's later turn posts no line; carry the origin on the
    # queue entry if that case turns out to matter.
    turn = getattr(slot, "task", None)
    if turn is None or turn.done() or not conversation or not thread_id:
        return
    try:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        key = str(slot.key)
        session_key = effective_session_key(slot)
        origin = _origin_of(key)
        if origin is not None and origin.turn is turn:
            return  # Another message of the same turn: its first thread keeps the lines.
        _origins[key] = _Origin(turn, session_key, post, conversation, thread_id)
    except Exception:  # never fails the delivery, whose turn has started
        logger.debug("channel host: card line thread not remembered", exc_info=True)
        return

    def forget(done: "asyncio.Future[Any]") -> None:
        held = _origins.get(key)
        if held is not None and held.turn is done:
            del _origins[key]

    turn.add_done_callback(forget)


def _origin_of(slot_key: str) -> _Origin | None:
    origin = _origins.get(slot_key)
    if origin is not None and origin.turn.done():
        del _origins[slot_key]
        return None
    return origin


def started_turn(slot_key: str) -> bool:
    """Whether the turn running in *slot_key* is one a channel message started."""
    return _origin_of(slot_key) is not None


def _one_line(text: str) -> str:
    """*text* redacted, on one line, cut to :data:`SUMMARY_MAX`, without backticks."""
    from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials

    text = redact_exfiltration_urls_then_credentials(text)
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    # The title sits in an inline code span, which no mention or link inside it
    # escapes; a backtick in it would close the span.
    text = text.replace("`", "'")
    if len(text) > SUMMARY_MAX:
        text = text[: SUMMARY_MAX - 1].rstrip() + "…"
    return text


def line_text(kind: str, summary: str, link: str) -> str:
    """The Slack line for a card of *kind* titled *summary*, linking to *link*.

    It says where the card is answered and nothing about who may answer or what
    follows: a shared question takes a collaborator's answer, and a grant card can
    outlive the turn that raised it.
    """
    article = "an" if kind[:1] in ("a", "e", "i", "o", "u") else "a"
    what = f"{article} {kind} (`{summary}`)" if summary else f"{article} {kind}"
    where = f"[the dashboard]({link})" if link else "the Kiro Crew dashboard"
    return f"I'm waiting on {what}. It is answered in {where}, not here."


def note_card(
    slot_key: str, card_id: str, kind: str, summary: str = "", *, session_key: str = ""
) -> None:
    """A card *card_id* of *kind* opened in *slot_key*'s chat: tell its Slack thread.

    Only a card the running turn itself raised may be told: a caller that knows only
    the slot the card shows in calls from inside that turn's own stream, and one that
    knows the asking session passes *session_key*, which must be the session the
    Slack message went to. *summary* must be a label no argument or person writes
    (a tool's name, an app's name), or empty.

    Posts at most one line per card, and only while the turn a Slack message started
    runs there. Cheap for any other chat (one dict lookup); never raises. Must be
    called on the event loop.
    """
    try:
        origin = _origin_of(slot_key) if slot_key and card_id else None
        if origin is None or card_id in origin.told or len(origin.told) >= LINES_PER_TURN:
            return
        if session_key and session_key != origin.session_key:
            return
        task = asyncio.get_running_loop().create_task(
            _post_line(origin, slot_key, kind, _one_line(summary))
        )
        origin.told.add(card_id)
        _posting.add(task)
        task.add_done_callback(_posting.discard)
    except Exception:
        logger.debug("channel host: card line not started", exc_info=True)


async def _post_line(origin: _Origin, slot_key: str, kind: str, summary: str) -> None:
    link = ""
    try:
        link = await asyncio.to_thread(_chat_link, slot_key)
    except Exception:
        logger.debug("channel host: no dashboard link for the card line", exc_info=True)
    try:
        await origin.post(
            "reply_in_thread",
            {
                "conversation": origin.conversation,
                "thread_id": origin.thread_id,
                "text": line_text(kind, summary, link),
            },
        )
    except Exception as exc:  # noqa: BLE001 - best-effort: the card still waits
        logger.warning("channel host: card line not posted (%s)", exc)


def channel_refusal(session_key: str, member: str) -> str | None:
    """Why the Bot's own session may not post to *member* now, or None. Blocking.

    The two gates a Bot's own messaging tools ask on each call
    (``channel_host.connect``): its ``capabilities.messaging`` grant, then the
    ``channels`` member. The messaging decision is audited either way; a
    ``channels`` refusal is audited, an allowance is not.
    """
    from kiro_crew.mcp_core_parts.governance import (
        _vet_channel_governance,
        _vet_messaging_governance,
    )

    why = _vet_messaging_governance(session_key, "channel_server")
    return (
        why if why is not None else _vet_channel_governance(session_key, member, "channel_server")
    )


def _chat_link(slot_key: str) -> str:
    """The chat's dashboard link, or ``""``. Blocking: it reads the config.

    No click token: the line lands in a shared thread.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_backfill import session_deep_link
    from kiro_crew.dashboard.urls import tunnel_origin_if_opted_in

    cfg = KiroCrewConfig.load()
    tunnel_url = tunnel_origin_if_opted_in(cfg.slack.use_tunnel_url)
    return session_deep_link(cfg.dashboard.url, slot_key, tunnel_url=tunnel_url)
