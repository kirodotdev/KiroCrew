"""Which audit rows one deny judgement wrote, for a caller that keeps its verdict.

:func:`kiro_crew.security.is_denied` writes a security event log row for each denial
(``deny_event``), each granted exception (``deny_exception``) and each allowed
feature-branch push (``push_allowed``). A caller that keeps an allow to answer the
same question again without judging it must not keep one whose judgement wrote a
row: the kept answer would write none, and the trail would lose a grant.
:func:`noting_rows` opens a list for the length of a block, and each emitter in
``deny_gate`` notes its row there (:func:`note_row`) when it writes one. Outside a
block nothing is noted. A leaf, so the gate can import it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

#: The rows the open block's judgements wrote, by event type; unset outside a block.
_ROWS: "ContextVar[list[str] | None]" = ContextVar("deny_audit_rows", default=None)


def note_row(event_type: str) -> None:
    """Note that the judgement in progress writes an *event_type* row."""
    rows = _ROWS.get()
    if rows is not None:
        rows.append(event_type)


@contextmanager
def noting_rows() -> Iterator[list[str]]:
    """The event type of each row the judgements inside the block write, in order."""
    rows: list[str] = []
    token = _ROWS.set(rows)
    try:
        yield rows
    finally:
        _ROWS.reset(token)
