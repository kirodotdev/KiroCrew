"""What one deny judgement did that a kept verdict would lose, for a caller that keeps it.

A caller that keeps an allow to answer the same question again without judging it must
not keep one in three cases, and each of them is noted while it happens:

* **It wrote an audit row.** :func:`kiro_crew.security.is_denied` writes a security event
  log row for each denial (``deny_event``), each granted exception (``deny_exception``)
  and each allowed feature-branch push (``push_allowed``). The kept answer would write
  none, and the trail would lose a grant. Each emitter in ``deny_gate`` notes its row when
  it writes one (:func:`note_row`), so a muted judgement (``would_deny``) notes none.
* **It asked something outside the command and the rules** that can change on its own: the
  host's own names and the hosts file, the session's scratch folder, another user's home,
  the pins in force for a doubtful ``#``, and the audit log, which an exception of a muted
  judgement needs too. The reader notes it (:func:`note_outside_read`).
* **A reader gave up for a reason other than the text.** The readers run inside the
  permission gate, where an exception is a crash and not a decision, so most of them
  answer with less instead of raising. A shell or Python text that does not parse fails
  the same way every time. A stack that is nearly full, memory that ran out or a module
  that could not be imported can pass next time, and the next judgement may then refuse.
  The handler notes it while it answers (:func:`unread`).

:func:`noting_rows` opens a list for the length of a block. Outside a block nothing is
noted. It imports the leaf ``call_views`` alone, so the gate and every reader can import it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TypeVar

from .call_views import read_cut_short

_T = TypeVar("_T")

#: What the open block's judgements noted, in order; unset outside a block.
_ROWS: "ContextVar[list[str] | None]" = ContextVar("deny_audit_rows", default=None)


def note_row(event_type: str) -> None:
    """Note that the judgement in progress writes an *event_type* row."""
    rows = _ROWS.get()
    if rows is not None:
        rows.append(event_type)


def note_outside_read(what: str) -> None:
    """Note that the judgement in progress asked *what*, which can change on its own."""
    note_row(f"read:{what}")


def unread(error: BaseException, answer: _T) -> _T:
    """*answer*, what a reader says when *error* stopped it, noted unless the text is why.

    A tokenizer or parser refuses a text with ``ValueError`` or ``SyntaxError``, and the
    same text fails again. A ``SyntaxError`` that names a file is a module that could not
    be imported, not the text. Any other answer is kept neither between calls nor for the
    rest of this one (:func:`.call_views.read_cut_short`).
    """
    if isinstance(error, SyntaxError):
        if str(error.filename or "<").startswith("<"):
            return answer
    elif isinstance(error, ValueError):
        return answer
    note_row(f"unread:{type(error).__name__}")
    read_cut_short()
    return answer


@contextmanager
def noting_rows() -> Iterator[list[str]]:
    """What the judgements inside the block note, in order.

    The event type of each audit row, ``read:<what>`` for each outside read and
    ``unread:<class>`` for each reader that gave up. A block inside another hands its
    notes to the outer one when it ends.
    """
    outer = _ROWS.get()
    rows: list[str] = []
    token = _ROWS.set(rows)
    try:
        yield rows
    finally:
        _ROWS.reset(token)
        if outer is not None:
            outer.extend(rows)
