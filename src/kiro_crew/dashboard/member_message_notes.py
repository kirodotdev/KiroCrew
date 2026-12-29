"""A crewmate's message in its DM thread, posted as a notification.

A crewmate that writes to the user in its DM thread otherwise reaches them only
through the Crewmates rail dot and the member row's unread marker, which a user
on another page or in another window does not see. So every turn that lands in a
member DM slot publishes one note on the bus, for the turn's last reply row:

- channel ``system.member``, which the user can mute on its own in Settings ->
  Notifications; the note keeps the legacy ``kind`` ``agent``, like
  ``system.monitor``, so the feed badge, stat cards and per-kind sound are
  unchanged;
- ``member`` is the crewmate the slot's live DM binding names
  (:func:`kiro_crew.members.member_identity_for_session`), never anything the
  model wrote; a slot whose binding is gone publishes nothing, because a
  crewmate's message nobody can attribute is not a crewmate's message;
- title is the name the crewmate is shown by everywhere else
  (:func:`kiro_crew.agent_files.member_label`: its display name, else its
  default), read from the crew config when the note is published; body is the
  message text without its ``[OPTIONS: ...]`` line and ``[STEERING ...]`` acks (the
  delivery path redacts it, and the legacy adapter caps it);
- ``url`` opens that crewmate's thread on the Members page, ``slot`` names the
  thread so the banner can tell it is already on screen, and ``group_key`` is the
  slot key so a run of messages from one crewmate stacks;
- ``publisher_session`` is the slot, so a muted thread's note is delivered
  silenced, as every other note that session publishes is;
- ``dnd_exempt`` is set for a reply whose last ``[OPTIONS: ...]`` marker offers
  choices, so Do Not Disturb does not hold a crewmate asking the user to choose.

The note is published at turn end (:func:`post_turn_reply`, called by the chat
runner once the turn has landed), not per appended row, for two reasons:

- a DM slot also holds ``assistant`` rows the gateway wrote (a compaction
  notice, a cleared-conversation line, a slash command's reply, a workflow or
  cron result injected into the thread). Only a row the turn runner recorded as
  its own reply (``_note_reply_row``) is the crewmate speaking;
- one turn appends one reply row per model call (the text before each tool
  call is its own segment), so a per-row note would ping several times for one
  answer. The last reply row with text is the answer the user is waiting for.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Iterable
from urllib.parse import quote, urlencode

from kiro_crew.agent_files import member_label
from kiro_crew.config import KiroCrewConfig
from kiro_crew.constants import strip_control_comments
from kiro_crew.dashboard.slot_row_memo import is_option_note_row
from kiro_crew.dashboard.system_notices import is_speech_row
from kiro_crew.members import member_identity_for_session
from kiro_crew.notifications.bus import NotificationValidationError, payload_from_legacy

logger = logging.getLogger(__name__)

MEMBER_CHANNEL = "system.member"

_ANY_OPTIONS_HEAD_RE = re.compile(r"\[OPTIONS?:", re.IGNORECASE)

# Strong references to in-flight publishes: the event loop keeps only weak ones,
# so an unreferenced task can be collected before it runs.
_pending: set[asyncio.Task[Any]] = set()


def is_member_message(msg: dict[str, Any]) -> bool:
    """Whether *msg* is a row a crewmate wrote to the user: ``assistant`` speech.

    Speech is what the crewmate's thread draws (``is_speech_row``), so a reply
    the thread hides never becomes a note: the bare U+200B a quiet check-in turn
    ends on, a system notice, or a completion envelope.
    """
    role = msg.get("role")
    return role == "assistant" and is_speech_row(
        role, msg.get("content"), msg.get("meta"), variants=msg.get("variants")
    )


def thread_url(name: str, session: str = "") -> str:
    """The Members page deep link to *name*'s thread (the page reads the exact name).

    With *session*, the link also opens that session of the Bot's in its side panel.
    """
    query = {"member": name, **({"session": session} if session else {})}
    return "/members?" + urlencode(query, quote_via=quote)


def _resolve(slot_key: str) -> tuple[dict[str, str], str] | None:
    """The slot's crewmate and the name it is shown by, else ``None``. Blocking IO.

    ``member`` keeps the binding's exact name: the bell matches the roster row,
    and the deep link opens the thread, by that name, never by the label.
    """
    member = member_identity_for_session(slot_key)
    if member is None:
        return None
    name = member["name"]
    return member, member_label(name, KiroCrewConfig.load().agents.get(name))


def _publish(
    state: Any,
    slot_key: str,
    text: str,
    member: dict[str, str],
    title: str,
    reply_ts: str = "",
) -> None:
    from kiro_crew.dashboard.member_waiting import chip_bar_options
    from kiro_crew.dashboard.slot_row_memo import _strip_inline_thinking
    from kiro_crew.dashboard.state_parts.slot_transcript import _strip_options
    from kiro_crew.messaging.steer_ack import strip_steering_acks
    from kiro_crew.notifications import inbox

    smart = inbox.enabled()
    # A reply the thread already moved past (the person answered it, or a newer reply
    # landed while this note's lookups ran) waits on no one: with Smart notification
    # on it is published held. Off, delivery is as it always was.
    # The choices the thread offers: a marker inside hidden thinking offers none.
    shown = _strip_inline_thinking(text) if smart else text
    offers = bool(chip_bar_options(shown)) and not (
        smart and _thread_moved_past(state, slot_key, reply_ts)
    )
    # Whatever the setting is now: a wait stamped while it was on is still over.
    try:
        _settle_earlier_replies(state, slot_key, reply_ts)
    except Exception:  # noqa: BLE001 -- settling must never cost the new note
        logger.debug("could not settle earlier Bot reply notes", exc_info=True)
    # What the thread shows as text: it draws the choices as buttons, and hides thinking and
    # steering acks. A reply that is only its choices keeps them, so the note says something.
    spoken = strip_steering_acks(_strip_inline_thinking(strip_control_comments(text))).strip()
    if not spoken:
        return
    # The thread draws a last line ``[Option: ...]`` as buttons too; the parser reads one spelling.
    before, newline, last = spoken.rpartition("\n")
    marked = _ANY_OPTIONS_HEAD_RE.sub("[OPTIONS:", last)
    if _strip_options(marked) != marked.strip():
        last = marked
    body = _strip_options(before + newline + last) or spoken
    try:
        payload = payload_from_legacy(
            "agent",
            title,
            body,
            {"slot": slot_key},
            url=thread_url(member["name"]),
            channel=MEMBER_CHANNEL,
            member=member,
            publisher_session=slot_key,
            # A reply ending in [OPTIONS:] waits on the user to choose (the same
            # reading "Waiting on you" makes), so Do Not Disturb does not hold it.
            dnd_exempt=offers,
            # The reply this note mirrors, so the inbox lists its wait once
            # (``inbox.same_wait``), and whether it offers choices, read from the
            # whole reply now (the stored body may be cut or redacted). The reply is
            # named only while Smart notification is on: off, nothing reads this note
            # when the reply is answered, as it always was.
            **inbox.wait_fields(reply_ts=reply_ts[:64] if smart else "", offers_choices=offers),
        )
        payload.group_key = slot_key
        state.notification_bus.push(payload)
    except NotificationValidationError:
        logger.warning("could not publish a Bot message note for slug=%r", member.get("slug"))


def _thread_moved_past(state: Any, slot_key: str, reply_ts: str) -> bool:
    """Whether *slot_key* holds a person's row or a newer reply after the reply *reply_ts*.

    Stamps of one slot come from one writer in one format and only move forward
    (``history_schema.monotonic_transcript_ts``), so they compare as strings.
    """
    if not reply_ts:
        return False
    slot = getattr(state, "_slots", {}).get(slot_key)
    # The rows already in memory: a window not loaded yet is never read here, on the
    # event loop, and a thread whose rows are not loaded has not moved on in them.
    loaded = getattr(slot, "loaded_messages", None)
    for row in reversed(loaded() if callable(loaded) else []):
        ts = str(row.get("ts") or "")
        if ts <= reply_ts:
            return False
        # A follow-up note chip's row is the person's pick, as ``settle_answered`` reads it.
        if row.get("role") == "user" or is_option_note_row(row) or is_member_message(row):
            return True
    return False


def _settle_earlier_replies(state: Any, slot_key: str, reply_ts: str = "") -> None:
    """Read every unread note an earlier reply of *slot_key* left waiting.

    A newer reply in the thread means the earlier one's wait is over: the person
    answered it, in the inbox or in the chat, or the Bot moved on. Only notes that
    name their reply (``reply_ts``) are read, so a note this thread got any other
    way is left alone, and only a reply older than *reply_ts*, so a note published
    late never reads the note of a reply newer than its own. One the person marked
    unread is theirs to keep (``inbox_settle.asks``).
    """
    from kiro_crew.dashboard.inbox_settle import asks

    def _earlier(note: dict[str, Any]) -> bool:
        # Only a reply that offered choices, as its publisher recorded from the whole
        # reply (``offers_choices``; the stored body may be cut): a newer reply ends
        # that wait. Any other waiting reply (a channel raised to critical) stays unread.
        return (
            note.get("channel") == MEMBER_CHANNEL
            and note.get("slot") == slot_key
            and bool(note.get("reply_ts"))
            and (not reply_ts or str(note.get("reply_ts")) < reply_ts)
            and note.get("offers_choices") is True
            and asks(state, note)
        )

    # Named by stamp now, before the new note lands, so the read never takes it.
    earlier = {n.get("ts") for n in state._notification_log if _earlier(n)}
    if not earlier:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    # Saved first, then read in memory and announced; a Mark unread that arrives meanwhile wins.
    task = loop.create_task(
        state.acknowledge_visible_notifications(lambda note: note.get("ts") not in earlier)
    )
    _pending.add(task)
    task.add_done_callback(_pending.discard)


async def _resolve_and_publish(state: Any, slot_key: str, text: str, reply_ts: str = "") -> None:
    try:
        # Blocking file IO (the slot's dm.json binding, the crew config): off the event loop.
        resolved = await asyncio.to_thread(_resolve, slot_key)
        if resolved is not None:
            _publish(state, slot_key, text, *resolved, reply_ts=reply_ts)
    except Exception:  # noqa: BLE001 -- a note must never surface into the turn
        logger.debug("Bot message note failed", exc_info=True)


def post_turn_reply(state: Any, slot: Any, reply_mids: Iterable[str]) -> None:
    """Publish the one note for a turn that landed in *slot*, if it is a member DM slot.

    *reply_mids* are the row ids the runner recorded as this turn's own replies
    (``slot._turn_reply_mids``); the newest of those rows that has text is the
    note's body. A turn with no such row (a command answered without a model
    call, a turn whose reply was empty) publishes nothing. Never raises: a note
    must not surface into the turn.
    """
    try:
        mids = set(reply_mids)
        if not mids:
            return
        from kiro_crew import eventlog_hooks
        from kiro_crew.dashboard.state import row_mid

        if eventlog_hooks.member_slug_for_slot(slot.key) is None:
            return
        for row in reversed(slot.messages):
            if row_mid(row) in mids and is_member_message(row):
                post_member_message(state, slot.key, row)
                return
    except Exception:  # noqa: BLE001 -- a note must never surface into the turn
        logger.debug("Bot turn note failed", exc_info=True)


def post_member_message(state: Any, slot_key: str, msg: dict[str, Any]) -> None:
    """Publish the note for *msg*, a reply row in member DM slot *slot_key*.

    Called from :func:`post_turn_reply`, on the event loop: the binding and
    crew config reads are handed to a worker thread and the note is pushed
    back on the loop, where delivery fans out to the SSE queues. A caller with
    no running loop resolves and publishes inline.
    """
    if not is_member_message(msg):
        return
    text = msg["content"]
    reply_ts = str(msg.get("ts") or "")
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        resolved = _resolve(slot_key)
        if resolved is not None:
            _publish(state, slot_key, text, *resolved, reply_ts=reply_ts)
        return
    task = loop.create_task(_resolve_and_publish(state, slot_key, text, reply_ts))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
