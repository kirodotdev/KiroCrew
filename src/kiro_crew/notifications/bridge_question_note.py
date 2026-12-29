"""The pending-question note the notification bridge carries (RFC bridge actions, B4e).

When an agent's blocking ``ask_question`` card opens on a dashboard tab, this
publishes one ``system.approval`` note about it, behind the same default-off
``bridge_approvals`` preview as the pending-approval note, so a chat app learns a
decision is waiting. Like that note it is bridge-only: the dashboard bell never
sees it.

A card with ONE single-select question is bound to a single-use token, and the
Slack sink posts one button per option, and a reply transport (B4g) asks for the
option's number in reply; either answers the card exactly as the
dashboard would for that option (``DashboardState.resolve_question`` with
``{question: option label}``), so whichever surface answers first wins. Any other
card (several questions, multi-select, or a free-form answer the owner wants to
type) gets no buttons: the note links to the chat in the dashboard instead.

A question note is told apart from the approval note on the same channel by its
producer meta key (``bridge_approval_note.PRODUCER_KEY``), never by its channel.
"""

from __future__ import annotations

import asyncio
import html
import logging
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

logger = logging.getLogger(__name__)

#: The producer value that marks a pending agent question.
PRODUCER = "agent_question"

#: The meta key naming the ask the note is about.
ASK_KEY = "ask_id"

#: The meta key carrying the option labels the Slack buttons offer, in order.
OPTIONS_KEY = "question_options"


def is_pending_question_note(note: Mapping[str, Any]) -> bool:
    """Whether *note* is this producer's pending-question note."""
    from kiro_crew.notifications.bridge_approval_note import PRODUCER_KEY

    return note.get("channel") == "system.approval" and note.get(PRODUCER_KEY) == PRODUCER


def answerable_options(questions: Any) -> tuple[str, list[str]] | None:
    """``(question, option labels)`` when one press can answer the card, else None.

    Only a card with exactly one single-select question qualifies; its answer is
    then exactly one of its option labels, the value the dashboard submits.
    """
    if not isinstance(questions, list) or len(questions) != 1:
        return None
    question = questions[0]
    if not isinstance(question, Mapping) or question.get("multiSelect"):
        return None
    text = question.get("question")
    options = question.get("options")
    if not isinstance(text, str) or not text or not isinstance(options, list):
        return None
    labels: list[str] = [
        label
        for o in options
        # A blank label would draw an empty button, which Slack refuses whole.
        if isinstance(o, Mapping) and isinstance(label := o.get("label"), str) and label.strip()
    ]
    if not labels or len(labels) != len(options):
        return None
    return text, labels


#: The most characters a card's brief adds to a chat-app note (:func:`brief_room`).
BRIEF_MAX = 800
#: The fewest characters of the background worth showing.
_BRIEF_BACKGROUND_MIN = 40


#: What a reply note holds besides its title, link, question and options: the prompt, the
#: marks around the parts, the brief's own separators and room for the display pass.
_REPLY_NOTE_FRAME = 160


def _shown_len(text: str) -> int:
    """*text*'s length once shown: the chat-app display pass adds one character after
    each mention mark (``messaging.renderer.display_safe_for``)."""
    return len(text) + text.count("@") + text.count("<!")


def _cut_shown(text: str, room: int) -> str:
    """*text* cut to *room* (at least 0) characters once shown."""
    while (over := _shown_len(text) - room) > 0:
        # A character counts for two at most, so half the excess never cuts too much.
        text = text[: len(text) - (over + 1) // 2]
    return text


def brief_room(title: str, url: str, question: str, labels: list[str]) -> int:
    """How many characters of brief fit beside a card's question and whole numbered options
    in the smallest reply note (Discord's), at most :data:`BRIEF_MAX`: the brief never
    costs the person the reply prompt."""
    from kiro_crew.notifications.bridge_transport import _ONE_DISCORD_MESSAGE

    options = sum(_shown_len(label) + len("10.  · ") for label in labels)
    used = _shown_len(title) + len(url) + _shown_len(question) + options + _REPLY_NOTE_FRAME
    return max(0, min(BRIEF_MAX, _ONE_DISCORD_MESSAGE - used))


def _option_lines(question: Any, room: int) -> str:
    """``label: consequence`` for each option of *question* that states one, a line each,
    cut to equal shares of *room*; ``""`` when none does or a share says too little."""
    options = question.get("options") if isinstance(question, Mapping) else None
    stated = [
        (f"{o.get('label')}: ", str(o["consequence"]))
        for o in (options if isinstance(options, list) else [])
        if isinstance(o, Mapping) and o.get("consequence")
    ]
    if not stated:
        return ""
    share = room // len(stated) - max(_shown_len(label) for label, _ in stated) - 1
    if share < _BRIEF_BACKGROUND_MIN and any(_shown_len(text) > share for _, text in stated):
        return ""
    return "\n".join(
        label + (text if _shown_len(text) <= share else _cut_shown(text, share - 1) + "…")
        for label, text in stated
    )


def _fits_telegram(texts: list[str]) -> bool:
    """Whether a reply note of *texts* stays one Telegram message, whose limit counts
    the escaped text: a quote or an angle bracket is several characters there."""
    from kiro_crew.notifications.bridge_transport import _ONE_MESSAGE

    return sum(len(html.escape(text)) for text in texts) + _REPLY_NOTE_FRAME <= _ONE_MESSAGE


def brief_lines(brief: Mapping[str, Any] | None, question: Any, room: int = BRIEF_MAX) -> list[str]:
    """The lines a chat-app note adds for a card's brief: its background, why the person
    is needed, what each of *question*'s options leads to and its recommendation with the
    reason, at most *room* characters together. A line that does not fit is left out, the
    options' are cut to equal shares of at least half the room, so none is silently
    missing, and the background to what the others leave. ``[]`` for a card with none."""
    lines: list[str] = []
    why_you = str((brief or {}).get("why_you") or "")
    if why_you:
        lines.append(f"Why you: {why_you}")
    recommended = question.get("recommended") if isinstance(question, Mapping) else None
    if isinstance(recommended, str) and recommended:
        reason = question.get("recommended_reason")
        tail = f" ({reason})" if isinstance(reason, str) and reason else ""
        lines.append(f"Recommended: {recommended}{tail}")
    others = sum(map(_shown_len, lines))
    leads_to = _option_lines(question, max(room // 2, room - others))
    left = room - _shown_len(leads_to)
    kept: list[str] = []
    for line in lines:
        if _shown_len(line) <= left:
            kept.append(line)
            left -= _shown_len(line)
    if leads_to:
        # Before the recommendation, which picks one of them.
        kept.insert(len([line for line in kept if line.startswith("Why you: ")]), leads_to)
    background = str((brief or {}).get("background") or "")
    if background and _shown_len(background) > left:
        fits = left >= _BRIEF_BACKGROUND_MIN
        background = _cut_shown(background, left - 1) + "…" if fits else ""
    return [background, *kept] if background else kept


def bind_pending_question(
    state: Any, ask_id: str, session_key: str, questions: Any, ttl_s: float
) -> tuple[str, list[str]]:
    """Bind the open card *ask_id* so a Slack button or a reply can answer it.

    The bound owner is the one an approval binds for (``bridge_transport.bound_owner``:
    Slack's, else a reply transport's owner DM). Returns ``(token, option labels)``,
    or ``("", [])`` when the card is not answerable by one choice, there is no
    registry, no owner or no live card, or the bind is refused: then the note carries
    no affordance. Never raises.
    """
    try:
        from kiro_crew.notifications.bridge_transport import bound_owner

        shape = answerable_options(questions)
        registry = getattr(state, "bridge_actions", None)
        owner = bound_owner(state)
        future = getattr(state, "_question_futures", {}).get(ask_id)
        if shape is None or registry is None or future is None or future.done():
            return "", []
        if not owner:
            return "", []
        text, labels = shape

        def settle(answers: Any) -> bool:
            # The dashboard's own resolution: records the reason, retires the
            # card on every screen and settles the shared decision.
            try:
                return bool(state.resolve_question(ask_id, answers))
            except Exception:
                logger.warning("bridged question answer failed", exc_info=True)
                return False

        token = registry.bind(
            session_key,
            ask_id,
            future,
            choices={f"option_{i}": {text: label} for i, label in enumerate(labels)},
            ttl_s=ttl_s,
            owner=owner,
            kind="question",
            settle=settle,
        )
        return (token, labels) if isinstance(token, str) and token else ("", [])
    except Exception:
        logger.warning("pending-question bridge binding failed", exc_info=True)
        return "", []


def publish_pending_question(
    state: Any,
    cfg: Any,
    *,
    ask_id: str,
    slot_key: str,
    session_key: str,
    questions: Any,
    session_title: str = "",
    ttl_s: float = 0.0,
    brief: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Hand one pending-question note to the notification bridge. Never raises.

    *brief* is the card's redacted ``{background, why_you}``; with a single
    question's recommendation it is added to the note's body (:func:`brief_lines`).

    Returns the note handed over, or None when the preview is off, the gateway has
    no bridge, or the note could not be built.
    """
    try:
        from kiro_crew.notifications.bridge_approval_note import (
            ACTION_TOKEN_KEY,
            PRODUCER_KEY,
            enabled,
        )

        if not enabled(cfg) or getattr(state, "notification_bridge", None) is None:
            return None
        from kiro_crew.notifications.bus import NotificationBus, payload_from_legacy

        first = questions[0] if isinstance(questions, list) and questions else {}
        text = first.get("question") if isinstance(first, Mapping) else ""
        count = len(questions) if isinstance(questions, list) else 0
        where = f" in {session_title}" if session_title else ""
        body = text if isinstance(text, str) and count == 1 else f"{count} questions are waiting."
        meta: dict[str, Any] = {
            PRODUCER_KEY: PRODUCER,
            ASK_KEY: ask_id,
            "slot": slot_key,
            "session_key": session_key,
        }
        token, labels = bind_pending_question(state, ask_id, session_key, questions, ttl_s)
        if token:
            meta[ACTION_TOKEN_KEY] = token
            meta[OPTIONS_KEY] = labels
        title = f"Question waiting{where}"
        # Every card can be answered in full in the dashboard, free text included.
        # ``sid`` is the query the dashboard selects a session by; a bare
        # ``/chat/<slot>`` path would open whichever chat was active.
        url = f"/chat?sid={quote(slot_key, safe='')}"
        room = brief_room(title, url, body, labels)
        asked = first if count == 1 else None
        added = brief_lines(brief, asked, room)
        while added and not _fits_telegram([title, url, body, *labels, *added]):
            room //= 2
            added = brief_lines(brief, asked, room)
        body = "\n\n".join([body, *added])
        payload = payload_from_legacy("approval", title, body, meta, url=url)
        # The bridge is the only sink: the dashboard bell never sees this note.
        return NotificationBus(sink=state._bridge_note).push(payload)
    except Exception:
        logger.warning("pending-question bridge note failed", exc_info=True)
        return None


def schedule_pending_question(state: Any, **fields: Any) -> "asyncio.Task[None] | None":
    """Start the hand-off of one open card as its own task, and return it.

    The open route calls this after the card reached a client and never awaits
    it. The task reads the live config off the loop, sends nothing for a card
    answered in the meantime, and is held until done with any failure logged.
    *fields* are :func:`publish_pending_question`'s keywords.
    """
    # The approval note's own holding set and failure log, shared, not copied.
    from kiro_crew.notifications.bridge_approval_note import _HANDOFF_TASKS, _log_failure

    try:
        task = asyncio.get_running_loop().create_task(_hand_off(state, fields))
    except RuntimeError:
        return None  # No running loop: nothing can bridge.
    tasks = getattr(state, "_background_tasks", None)
    if not isinstance(tasks, set):
        tasks = _HANDOFF_TASKS
    # Held until done: the loop keeps only a weak reference to a task.
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    task.add_done_callback(_log_failure)
    return task


async def _hand_off(state: Any, fields: dict[str, Any]) -> None:
    from kiro_crew.config import KiroCrewConfig

    try:
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
    except Exception:
        return  # No config, no preview: nothing is bridged.
    future = getattr(state, "_question_futures", {}).get(fields.get("ask_id"))
    if future is None or future.done():
        return  # Answered or gone while the config was read: nothing is pending.
    publish_pending_question(state, cfg, **fields)
