"""Shapes the person placed lately, which a diagram board's automatic passes leave be.

When the person saves a canvas, every shape whose position or size the save changed
is noted with the time (:func:`note_person_edit`). For :data:`PIN_FOR` after that, the
passes that move shapes by themselves (a diagram board's tidying after each write, and
the fixes the open page reports) hold those shapes still (:func:`pinned`). The agent's
own steps may still move them: what is held is the board's automatic work, never a
change the agent was asked for.

Kept in the gateway's memory: a restart forgets it, and the board is then tidied as
before.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

#: How long a shape the person placed is held still, in seconds.
PIN_FOR = 30 * 60
#: How many boards, and shapes per board, are remembered at once.
MAX_BOARDS = 200
MAX_SHAPES = 1000

_lock = threading.Lock()
_placed: dict[str, dict[str, float]] = {}


def _boxes(content: Any) -> dict[str, tuple[Any, Any, Any, Any]]:
    try:
        doc = json.loads(content) if isinstance(content, str) else None
    except ValueError:
        return {}
    nodes = doc.get("nodes") if isinstance(doc, dict) else None
    if not isinstance(nodes, list):
        return {}
    return {
        n["id"]: (n.get("x"), n.get("y"), n.get("width"), n.get("height"))
        for n in nodes
        if isinstance(n, dict) and isinstance(n.get("id"), str)
    }


def note_person_edit(slug: str, before: Any, after: Any, now: float | None = None) -> None:
    """Note the shapes the person's save of *slug* placed: added, moved or resized."""
    old, new = _boxes(before), _boxes(after)
    changed = [i for i, b in new.items() if old.get(i) != b]
    if not changed:
        return
    at = time.monotonic() if now is None else now
    with _lock:
        board = _placed.pop(slug, {})
        for i in changed:
            board.pop(i, None)
            board[i] = at
        while len(board) > MAX_SHAPES:
            board.pop(next(iter(board)))
        _placed[slug] = board
        while len(_placed) > MAX_BOARDS:
            _placed.pop(next(iter(_placed)))


def pinned(slug: str, now: float | None = None) -> frozenset[str]:
    """The shapes of *slug* the person placed in the last :data:`PIN_FOR` seconds."""
    at = time.monotonic() if now is None else now
    with _lock:
        board = _placed.get(slug, {})
        return frozenset(i for i, t in board.items() if at - t < PIN_FOR)


def reset_for_tests() -> None:
    with _lock:
        _placed.clear()
