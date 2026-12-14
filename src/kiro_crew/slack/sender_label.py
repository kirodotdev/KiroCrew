"""Who sent a Slack message that a linked dashboard session runs, as one line for the agent.

The linked-thread route (``handler.route_linked_thread``: a code channel, a Conductor
thread, a thread linked to a dashboard chat) hands a Slack message to a dashboard
session. It stamps the message's row, and its queue entry when the session is busy,
with one line naming the sender (:func:`sender_label`). The turn that runs the text puts
that line in its prompt as the ``[CURRENT USER]`` line the Slack path's own turns carry
(:func:`label_of`), so each message reaches the agent with its own sender. A thread reply
that may be people talking to each other also carries :data:`JUDGE_NOTE`.

The line is data for the agent to read. No gate reads it: every permission decision
stays on the sender id, checked in the code that makes it. The display name is text its
holder can change in Slack, so it is kept to one short line without a bracket of any
script, and dropped when it reads as an instruction or spells ``Slack id``. The id and
the role come after it in the line's one pair of parentheses, behind the line's one
``Slack id``, so a name cannot put another person's id or role in the line.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping

from kiro_crew.security.helpers import contains_injection

#: Row and queue-entry meta key holding the line. Only the Slack route writes it.
SENDER_META_KEY = "slack_user"

#: Said before the request on the turn of a thread reply that names the bot nowhere and
#: may go unanswered (``route_linked_thread``). That turn mirrors only a reply, so its
#: quiet end leaves nothing in the thread. The note grants nothing: the quiet end's own
#: gate decides (``session_directive_apply_slot._nothing_to_do``). Each new turn retires
#: the thread's earlier buttons, which is why an open ask is still answered.
JUDGE_NOTE = (
    "This Slack message does not @-mention you, and other people write in this thread. "
    "Judge first who it is for. It is for you when it asks you something, gives you a "
    "task, or follows up on your own last answer: then answer as usual. When people are "
    "talking to each other, stay out of it: write no text and end the turn with "
    "`nothing_to_do`. Nothing is posted in the thread for this turn, not even the note. "
    "While an ask of yours is open, its rule comes first: one short waiting line and "
    "its same `[OPTIONS:]` row.\n"
)

_NAME_MAX = 64
#: Longer than any line :func:`sender_label` builds.
_LABEL_MAX = 128


def _one_line(text: object, limit: int) -> str:
    """*text* as one plain line of at most *limit* characters, without brackets.

    Compatibility forms are folded first, so a full-width bracket is dropped as the
    plain one it stands for.
    """
    if not isinstance(text, str):
        return ""
    kept = "".join(
        c if c.isprintable() else " "
        for c in unicodedata.normalize("NFKC", text)
        if unicodedata.category(c) not in ("Ps", "Pe")
    )
    return " ".join(kept.split())[:limit].strip()


def sender_label(user_id: str, name: str | None, *, owner: bool) -> str:
    """The line for the sender *user_id*: ``<name> (Slack id <id>, <role>)``.

    *owner* is the route's own check of the id; everyone else the route admits is a
    shared user (``slack.shared_access``). The name is left out when it is missing, is
    only the id (a failed lookup), reads as an instruction, or spells the line's own
    ``Slack id`` words, which then stand once in every line, before the real id.
    """
    sender = _one_line(user_id, 32)
    role = "owner" if owner else "shared user"
    shown = _one_line(name, _NAME_MAX)
    if not shown or shown == sender or "slack id" in shown.casefold() or contains_injection(shown):
        return f"Slack id {sender} ({role})"
    return f"{shown} (Slack id {sender}, {role})"


def label_of(row: object) -> str:
    """The line stamped on *row* (a user row or a queue entry), or ``""``.

    A stored value is data: one that is not a short printable line is dropped whole.
    """
    meta = row.get("meta") if isinstance(row, Mapping) else None
    value = meta.get(SENDER_META_KEY) if isinstance(meta, Mapping) else None
    if isinstance(value, str) and len(value) <= _LABEL_MAX and value.isprintable():
        return value
    return ""
