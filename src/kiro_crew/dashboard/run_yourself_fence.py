"""The commands a reply hands to the owner: its closed ```` ```run-yourself ```` fences.

The dashboard's ``RunYourselfCard`` draws the same fences in the chat. This reads them on the
gateway, so the owner's view of the session's row can say that a command waits (the
decision tray's command card) without a page that holds the chat. A command is the
reply's own text: it grants nothing, and nothing here runs it.

What is read here is only a candidate. The reply goes to the page too, redacted, and the page
reads it with the chat's own parsers (``handedCommand.ts``): a card shows only for a command
that both gave, character for character. A reply written in a way the two read differently (an
indented or nested fence) gives no card and shows its command in the chat alone. So no rule for
reading a reply is added here.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

RUN_YOURSELF_LANG = "run-yourself"
#: A longer command stays in the chat alone: the row goes to every open page.
MAX_COMMAND_CHARS = 4000
#: The row's field, in the owner's views of the slot list alone.
FIELD = "run_yourself"

#: How a frame with whole rows of the list starts: the list itself, or its changed rows.
_LIST_FRAMES = ('{"type": "slots", ', '{"type": "slots_diff", ')

_OPEN = re.compile(r"(`{3,})\s*([^`\s]*)[^`]*")
_CLOSE = re.compile(r"(`{3,})[ \t]*")
_LINE_END = re.compile(r"\r\n|\r|\n")


class HandedReply(NamedTuple):
    #: In the order of the reply.
    codes: tuple[str, ...]
    #: The whole reply, redacted and with plain line ends, which the page reads again.
    reply: str


def handed_commands(text: str, redact: Callable[[str], str]) -> HandedReply | None:
    """The commands *text* hands over, or ``None`` when there is none.

    Each one is judged alone. One that redaction changes, in the whole reply or on its own,
    is left to the chat: the owner must never run a text other than the one that was
    written. The reply that goes to the page has such a command redacted too. That holds with
    the owner's redaction switch off, so the answer is the same for every pass that asks.
    """
    if RUN_YOURSELF_LANG not in text:
        return None
    from kiro_crew.security.redaction_switch import always_scan

    written = set(_fences(text))
    if not written:
        return None
    with always_scan():
        reply = "\n".join(_LINE_END.split(redact(text)))
        # The longest first: a shorter command can stand inside a longer one.
        for code in sorted(_fences(reply), key=len, reverse=True):
            if (shown := redact(code)) != code:
                reply = reply.replace(code, shown)
    codes = tuple(
        code
        for code in _fences(reply)
        if code in written and len(code) <= MAX_COMMAND_CHARS and "[REDACTED" not in code
    )
    return HandedReply(codes, reply) if codes else None


def _fences(text: str) -> list[str]:
    found: list[str] = []
    fence = lang = ""
    body: list[str] = []
    for line in _LINE_END.split(text):
        if not fence:
            if opened := _OPEN.fullmatch(line):
                fence, lang = opened.groups()
                body = []
            continue
        closing = _CLOSE.fullmatch(line)
        if not closing or len(closing.group(1)) < len(fence):
            body.append(line)
            continue
        code = "\n".join(body)
        if lang == RUN_YOURSELF_LANG and code.strip():
            found.append(code)
        fence = ""
    return found


def gives_the_card(row: Mapping[str, Any], slot: Any) -> bool:
    """Whether the tray shows a command the chat of *row* (its live *slot*) hands over.

    Two kinds of chat do: the owner's main chat with a Bot, and an ordinary chat the owner
    opened in the dashboard. A channel's, an app's, a worker's and a sub-agent's chat do
    not, nor one a teammate, a job or another session opened. *row* is stamped by
    ``crew_mode.stamp_rows`` before this is asked. What is not known gives no card: the
    reply still shows its command in the chat.
    """
    from kiro_crew.crew_mode import MATE_ROOT_FIELD, WORKER_FIELD
    from kiro_crew.dashboard.nest_parent import creator_edge
    from kiro_crew.dashboard.state import SlotOrigin  # circular
    from kiro_crew.members import is_member_session_key
    from kiro_crew.shared_crew.attribution import slot_attribution
    from kiro_crew.shared_crew.owner import is_owner_principal

    key = str(row.get("key") or "")
    linked = getattr(slot, "linked_session_key", "") or getattr(slot, "channel_origin", False)
    if row.get("app") or row.get(WORKER_FIELD) or row.get(MATE_ROOT_FIELD) or linked:
        return False
    if is_member_session_key(key):
        return True
    if row.get("origin") != SlotOrigin.USER:
        return False
    # A chat reopened from History has no ``created_by``: the session that made it stands
    # in its saved line or in the crew log's edge.
    if row.get("created_by") or getattr(slot, "_saved_created_by", ""):
        return False
    if creator_edge(row.get("parent")) is not None:
        return False
    creator = getattr(slot_attribution(slot), "creator", None)
    return creator is not None and is_owner_principal(creator)


def with_handed_commands(rows: list[dict[str, Any]], slots: Mapping[str, Any]) -> list[dict]:
    """*rows* with :data:`FIELD` on each chat that rests on a handed command and may give
    the card (:func:`gives_the_card`).

    For the owner's views of the list only: a caller that may list the chats and not read
    them (an app, the Crew API) must not learn the command from its row. *rows* is
    returned as it is while the decision cards preview is off, and a row is never edited,
    since the views share them. The reply is read again each time and never kept: the
    display redaction's own bounded cache answers for a text it has seen.
    """
    from kiro_crew.dashboard.chat_utils_display import _redact_for_display  # circular
    from kiro_crew.dashboard.decision_cards_gate import enabled  # circular
    from kiro_crew.dashboard.slot_projection import options_ending_is_stale  # circular

    if not enabled():
        return rows
    now = time.time()
    out: list[dict[str, Any]] = []
    for row in rows:
        slot = slots.get(str(row.get("key") or ""))
        ts = getattr(slot, "_run_yourself_ts", None)
        handed = None
        if ts is not None and not options_ending_is_stale(ts, now) and gives_the_card(row, slot):
            handed = handed_commands(_reply_at(slot, ts), _redact_for_display)
        if handed is None:
            out.append(row)
            continue
        commands = [{"code": code} for code in handed.codes]
        if getattr(slot, "_command_pictures", None):
            from kiro_crew.dashboard.command_pictures import match

            for command in commands:
                if ref := match(slot, command["code"]):
                    command["picture"] = ref
        out.append({**row, FIELD: {"commands": commands, "reply": handed.reply, "ts": ts}})
    return out


def _reply_at(slot: Any, ts: str) -> str:
    """The text of *slot*'s newest reply of *ts* that may hand a command over."""
    from kiro_crew.dashboard.slot_projection import summary_rows  # circular

    for message in reversed(summary_rows(slot)):
        if message.get("role") == "assistant" and str(message.get("ts") or "") == ts:
            text = message.get("content")
            if isinstance(text, str) and RUN_YOURSELF_LANG in text:
                return text
    return ""


def without_field(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The list *rows* for a reader who is not the owner alone: a Shared Crew teammate's
    page reads the owner's view of the list."""
    return [{k: v for k, v in row.items() if k != FIELD} if FIELD in row else row for row in rows]


def text_for_non_owner(text: str) -> str:
    """One websocket frame for such a reader: a frame of the list without :data:`FIELD` on
    its rows, and any other frame as it is."""
    if not text.startswith(_LIST_FRAMES) or f'"{FIELD}"' not in text:
        return text
    frame = json.loads(text)
    data = frame["data"]
    if isinstance(data, list):
        frame["data"] = without_field(data)
    else:
        for part in ("rows", "added"):
            for entry in data.get(part, ()):
                entry["row"].pop(FIELD, None)
    return json.dumps(frame)
