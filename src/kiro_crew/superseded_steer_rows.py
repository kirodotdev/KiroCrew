"""Which superseded steer rows a reader of a chat's transcript leaves out.

A steer the running turn never confirmed is moved back to the queue when the turn
ends (``_requeue_unconsumed_steers``): its row is marked ``requeued``, the text runs
as a turn of its own, and that turn writes a fresh row with the same text. The drain
then marks the old row ``superseded`` and names the fresh row's ``mid`` in
``meta.supersededBy`` (``chat_turn.superseded_steer``). Both rows stay in the
transcript; a reader shows the text once.

This is the chat's own rule (``supersededSuccessorIdx`` in the website's
``groupDisplayItems.ts``). The session summary and the Crew API's chat items both
read it from here. It lives outside the dashboard package because the summary does
not import the dashboard; a test pins the state word to the dashboard's.
"""

from __future__ import annotations

from typing import Any

#: ``STEER_STATE_SUPERSEDED`` in ``dashboard.chat_delivery``.
STEER_STATE_SUPERSEDED = "superseded"


def hidden_superseded_steers(records: list[Any]) -> set[int]:
    """Indexes of the superseded ``user`` steer rows whose successor is in *records*.

    The successor is the row named by ``meta.supersededBy``, or a later row with no
    ``mid``, that has the same role and text and is not a steer. A view that cuts the
    successor off (a fork made above it, a running turn's rows left out) keeps the old
    row, the only copy of the text there.

    One backward pass: *later* holds ``(text, mid)`` of each non-steer ``user`` row
    below the current one, ``""`` standing for no ``mid``.
    """
    hidden: set[int] = set()
    later: set[tuple[str, str]] = set()
    for i in range(len(records) - 1, -1, -1):
        rec = records[i]
        if not isinstance(rec, dict) or rec.get("role") != "user":
            continue
        content = rec.get("content")
        if not isinstance(content, str):
            continue
        meta = rec.get("meta")
        meta = meta if isinstance(meta, dict) else {}
        steer, mid = meta.get("steer"), meta.get("mid")
        if not steer:
            if not mid or isinstance(mid, str):
                later.add((content, mid or ""))
            continue
        successor = meta.get("supersededBy")
        if (
            steer is True
            and meta.get("steerState") == STEER_STATE_SUPERSEDED
            and isinstance(successor, str)
            and successor
            and ((content, successor) in later or (content, "") in later)
        ):
            hidden.add(i)
    return hidden
