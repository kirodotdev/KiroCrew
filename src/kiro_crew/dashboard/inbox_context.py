"""What the server can read from a chat about an item that waits on the person.

``GET /api/notifications/inbox`` gives an item that names a chat ``context: {request,
last_reply, intent?}``, read from what the gateway already holds and never from a model:

- ``request``: the person's newest message in the turn that waits, none when they wrote
  none in it (a loop's wake, a scheduled run, another session's or an app's message
  began it);
- ``last_reply``: the agent's newest text before it stopped or asked, without its
  ``[OPTIONS: ...]`` line, its inline thinking and its ``[STEERING ...]`` acks, as the
  chat draws it;
- ``intent``: the newest live intent of the chat's session summary (``{title,
  initial_intent, progress}``), only while ``session_summary.enabled`` is on and the
  stored summary is current. A summary is never generated for this.

An item can outlive the turn it came from: a note stays until it is read, and a chat
goes on meanwhile. An item with a time of its own is given the chat as it was then
(:func:`rows_when_asked`), and no ``intent`` once a later turn began, since the summary
describes the chat now.

The rows are the slot's in-memory window, the rows the sidebar row reads
(``slot_projection.summary_rows``): no transcript file is opened on the event loop.
Each text is redacted with the chat display battery (``_redact_for_display``, the
seam the transcript read renders through), after its markers are stripped, then cut
to its cap; ``truncated`` says when a cut was made.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from typing import Any

#: Caps, in characters, of each text the context carries.
REQUEST_MAX = 1000
REPLY_MAX = 1500
#: A reply that ends in ``[OPTIONS: ...]`` is itself the item's brief, so more of it is kept.
CHOICE_REPLY_MAX = 6000
INTENT_FIELD_MAX = 500


def _capped(text: str, cap: int, *, cut: bool = False) -> dict[str, Any]:
    if len(text) <= cap:
        return {"text": text, "truncated": cut}
    return {"text": text[: cap - 1] + "…", "truncated": True}


def offering_text(row: Mapping[str, Any], cap: int) -> str:
    """The text of the reply a choice on slot list *row* comes from: the row's last
    message, or, once something was written after that reply (a posted note), the row's
    own preview of it, in plain text as the last message is; empty when the reply is only
    its options line. The dashboard's ``offeringText`` is the same rule."""
    from kiro_crew.dashboard.chat_utils_display import _redacted_preview

    if row.get("prompt_preview") == "":
        # The last message skips a reply that is only its options line for an older one.
        return ""
    if row.get("last_activity_ts") in (None, "", row.get("options_ts")):
        return str(row.get("last_message") or "")
    return _redacted_preview(str(row.get("prompt_preview") or ""), cap)


def _meta(row: Mapping[str, Any]) -> dict[str, Any]:
    meta = row.get("meta")
    return meta if isinstance(meta, dict) else {}


def _began(row: Mapping[str, Any]) -> tuple[int, float]:
    """When the turn *row*'s message led to began, for a message that waited in a Bot
    chat's queue, else when *row* was written (``transcript_sort_key``)."""
    from kiro_crew.dashboard.responsive_chat import QUEUED_TURN_BEGAN_META_KEY
    from kiro_crew.history_schema import transcript_sort_key

    return transcript_sort_key(
        str(_meta(row).get(QUEUED_TURN_BEGAN_META_KEY) or row.get("ts") or "")
    )


def in_turn_order(
    rows: Sequence[Mapping[str, Any]], waiting: Collection[Any] = ()
) -> list[Mapping[str, Any]]:
    """*rows*, oldest first, with each message that waited in the queue where its turn
    began, and without the ones still there (*waiting* has their ids).

    A Bot chat writes such a message at once, inside the running turn, and the turn it
    begins reuses that row, which then carries the time it began
    (``responsive_chat.QUEUED_TURN_BEGAN_META_KEY``).
    """
    from kiro_crew.dashboard.responsive_chat import (
        QUEUED_ROW_META_KEY,
        QUEUED_TURN_BEGAN_META_KEY,
    )

    sent = [row for row in rows if _meta(row).get(QUEUED_ROW_META_KEY) not in waiting]
    moved = sorted((r for r in sent if _meta(r).get(QUEUED_TURN_BEGAN_META_KEY)), key=_began)
    out: list[Mapping[str, Any]] = []
    for row in sent:
        if _meta(row).get(QUEUED_TURN_BEGAN_META_KEY):
            continue
        written = _began(row) if moved else (1, 0.0)
        while moved and written[0] == 0 and _began(moved[0]) <= written:
            out.append(moved.pop(0))
        out.append(row)
    return out + moved


def _opens(row: Mapping[str, Any]) -> bool | None:
    """Whether *row* of :func:`in_turn_order` opens a turn (``crew_timeline._opens_turn``);
    ``None`` for a message an earlier version took off the queue, whose turn began at a
    time no row gives."""
    from kiro_crew.crew_timeline import _opens_turn
    from kiro_crew.dashboard.responsive_chat import (
        QUEUED_ROW_META_KEY,
        QUEUED_TURN_BEGAN_META_KEY,
    )

    meta = _meta(row)
    if meta.get(QUEUED_TURN_BEGAN_META_KEY):
        return True
    return None if meta.get(QUEUED_ROW_META_KEY) else _opens_turn(row.get("role"), meta)


def rows_when_asked(
    rows: Sequence[Mapping[str, Any]], asked_at: float
) -> tuple[list[Mapping[str, Any]], bool]:
    """*rows* (:func:`in_turn_order`) without the turns that began after *asked_at* (epoch
    seconds), and whether one did.

    Cut at the first later row that opens a turn, not at the first later row: the text of
    the turn that asked can be stored just after the item it raised, and a note, a refusal
    notice or a Resume begins no turn. What the person wrote later inside the same turn (a
    steer) is left out alone. An opening row whose stamp cannot be read cannot be placed,
    so it counts as later: no background rather than another turn's. So do *rows* that all
    begin after *asked_at*: a restored chat gives only its newest rows, which can start
    inside a later turn, past the row that opened it. An item raised after a message whose
    turn began at no known time could be either turn's, so it has no background either.
    """
    asked = (0, asked_at)
    if rows and all(_began(row) > asked for row in rows):
        return [], True
    end = len(rows)
    for index in range(len(rows) - 1, -1, -1):
        opens = _opens(rows[index])
        if opens is False:
            continue
        if _began(rows[index]) > asked:
            end = index
        elif opens is None:
            return [], True
        else:
            break
    kept = [row for row in rows[:end] if row.get("role") != "user" or _began(row) <= asked]
    return kept, end < len(rows)


def _newest_turn(rows: Sequence[Mapping[str, Any]]) -> int:
    """The index in *rows* (:func:`in_turn_order`) of the row that opened the newest turn;
    their count when no row says where it began."""
    for index in range(len(rows) - 1, -1, -1):
        opens = _opens(rows[index])
        if opens is not False:
            return index if opens else len(rows)
    return 0


def context_from_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    reply_max: int = REPLY_MAX,
    reply_ts: str | None = None,
    whole_max: int | None = None,
) -> dict:
    """``{request?, last_reply?}`` from *rows* (:func:`in_turn_order`); ``{}`` when neither
    is there.

    Pure: reads only *rows*. A system notice, a sub-agent or workflow envelope and an
    echoed say-nothing reply are not speech and are passed over. Both are the newest
    turn's own: one that has said nothing yet has no reply, and one the person wrote
    nothing in (``history.HUMAN_TURN_META_KEY``) has no request. With *reply_ts* (a
    choice's ``options_ts``) the reply is the newest one only when it is that row: a
    reply that landed after the slot list read gives no brief rather than another
    reply's text beside this choice. *whole_max* is the longest text *rows* hold whole: a
    longer one had its middle left out, so it says it was cut.
    """
    from kiro_crew.dashboard.chat_utils_display import _redact_for_display
    from kiro_crew.dashboard.slot_row_memo import _strip_inline_thinking
    from kiro_crew.dashboard.state import _OPTIONS_RE
    from kiro_crew.dashboard.system_notices import is_speech_row
    from kiro_crew.history_schema import HUMAN_TURN_META_KEY
    from kiro_crew.messaging.alternation_echo import is_stored_echo_row
    from kiro_crew.messaging.steer_ack import strip_steering_acks

    request = reply = ""
    replied = request_cut = reply_cut = False
    turn = _newest_turn(rows)
    for index in range(len(rows) - 1, -1, -1):
        row = rows[index]
        # Before the newest turn, every message is an earlier turn's; a reply that is named
        # is known by its name, also when nothing says where its turn began.
        if index < turn and (replied or reply_ts is None):
            break
        role = row.get("role")
        content = row.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        if is_stored_echo_row(dict(row)) or not is_speech_row(
            role, content, row.get("meta"), variants=row.get("variants")
        ):
            continue
        if role == "user":
            if request or index < turn or _meta(row).get(HUMAN_TURN_META_KEY) is not True:
                continue
            request = content.strip()
            request_cut = whole_max is not None and len(content) > whole_max
        elif not replied:
            # The newest reply only, the one a live choice offers: when it is no more
            # than its [OPTIONS:] line, no older reply stands in for it.
            replied = True
            if reply_ts is not None and str(row.get("ts") or "") != reply_ts:
                continue
            spoken = strip_steering_acks(_strip_inline_thinking(content))
            reply = _OPTIONS_RE.sub("", spoken).strip()
            reply_cut = whole_max is not None and len(content) > whole_max
    out: dict[str, Any] = {}
    if request:
        out["request"] = _capped(_redact_for_display(request), REQUEST_MAX, cut=request_cut)
    if reply:
        out["last_reply"] = _capped(_redact_for_display(reply), reply_max, cut=reply_cut)
    return out


def newest_live_intent(payload: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The summary's newest live intent, as the "Where you left off" row picks it.

    The intent that is not abandoned with the highest ``last_touched_turn``
    (``pickRecap`` in ``website/src/types/sessionSummary.ts``), as ``{title,
    initial_intent, progress}``, each redacted, capped and with ``truncated``.
    """
    from kiro_crew.dashboard.chat_utils_display import _redact_for_display

    intents = (payload or {}).get("intents")
    if not isinstance(intents, list):
        return None
    live = [
        intent
        for intent in intents
        if isinstance(intent, Mapping) and intent.get("status") != "abandoned"
    ]
    if not live:
        return None

    def turn(intent: Mapping[str, Any]) -> int:
        value = intent.get("last_touched_turn")
        return value if isinstance(value, int) and not isinstance(value, bool) else -1

    newest = max(live, key=turn)
    out: dict[str, Any] = {}
    for field in ("title", "initial_intent", "progress"):
        value = newest.get(field)
        if isinstance(value, list):
            value = "\n".join(str(line) for line in value if line)
        if isinstance(value, str) and value.strip():
            # Model-written, so redacted with the same display battery as the chat
            # texts above before it is cut.
            out[field] = _capped(_redact_for_display(value.strip()), INTENT_FIELD_MAX)
    return out or None


def _summary_on() -> bool:
    """``session_summary.enabled`` in the live snapshot; off when there is none."""
    from kiro_crew.config import live

    cfg = live.snapshot()
    try:
        return bool(cfg is not None and cfg.session_summary.enabled)
    except AttributeError:
        return False


async def slot_context(
    state: Any,
    slot: Any,
    *,
    choice: bool = False,
    reply_ts: str | None = None,
    asked_at: float | None = None,
) -> dict[str, Any] | None:
    """The context of *slot* for an inbox item, or ``None`` when it has none.

    *choice* keeps more of the reply (:data:`CHOICE_REPLY_MAX`), and *reply_ts* names
    the reply it offers (:func:`context_from_rows`). *asked_at* is the item's own time:
    a turn that began later is not its background (:func:`rows_when_asked`), and neither
    is a summary that covers one. An item that names its reply is given the chat as it was
    at that reply: a note can be stamped after the next turn began, and what was sent
    while the list is built is not what led to a choice. The summary is read
    through ``chat_summary.read_cached_intent_summary``, the one read every summary
    reader uses, which runs off the loop; it is served only when not ``stale``.
    """
    from kiro_crew.dashboard.chat_persistence import TAIL_TEXT_BOUND
    from kiro_crew.dashboard.chat_utils import blocked_links_for_workspace
    from kiro_crew.dashboard.slot_projection import summary_rows
    from kiro_crew.history_schema import transcript_sort_key

    try:
        rows = list(summary_rows(slot) or [])
    except Exception:  # noqa: BLE001 -- a context that cannot be read is left out
        rows = []
    named = None
    if reply_ts:
        named = next((row for row in rows if str(row.get("ts") or "") == reply_ts), None)
        if named is None and asked_at is None:
            # The choice's reply left the chat while the list was built (an edit of what
            # it answered): the newest message is another turn's.
            return None
        placed, replied_at = transcript_sort_key(reply_ts)
        if placed == 0:
            asked_at = replied_at if asked_at is None else min(asked_at, replied_at)
    queue = getattr(slot, "_queue", None) or []
    waiting = [entry["id"] for entry in queue if entry.get("id")]
    rows = in_turn_order(rows, waiting)
    moved_on = False
    if asked_at is not None:
        rows, moved_on = rows_when_asked(rows, asked_at)
    if named is not None:
        # Its reply ends it, and is its own even when nothing says which request it answers.
        at = next((index for index, row in enumerate(rows) if row is named), None)
        rows = [named] if at is None else rows[: at + 1]
    out = context_from_rows(
        rows,
        reply_max=CHOICE_REPLY_MAX if choice else REPLY_MAX,
        reply_ts=reply_ts if named is not None else None,
        # A restored chat not opened since holds a long text without its middle.
        whole_max=TAIL_TEXT_BOUND if getattr(slot, "window_pending", False) is True else None,
    )
    if reply := out.get("last_reply"):
        # The bell draws it as markdown, so a link the chat blocks is blocked here too.
        # Off the loop: the first read of the allowed hosts waits on a file.
        links = await asyncio.to_thread(
            blocked_links_for_workspace, reply["text"], getattr(slot, "workspace", None)
        )
        if links:
            reply["link_blocks"] = links
    log = getattr(state, "conversation_log", None)
    if log is not None and not moved_on and _summary_on():
        from kiro_crew.dashboard.chat_summary import read_cached_intent_summary

        try:
            payload, stale = await read_cached_intent_summary(log, slot)
        except Exception:  # noqa: BLE001 -- an unreadable summary adds nothing
            payload, stale = None, True
        intent = None if stale else newest_live_intent(payload)
        if intent:
            out["intent"] = intent
    return out or None
