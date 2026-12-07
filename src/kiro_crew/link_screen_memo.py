"""One pass's memo of which ancestors are links, for ``first_linked_ancestor``.

A caller that screens many paths under shared folders in one synchronous pass (the
skills listing's agent annotation runs the Windows link screen once per glob) opens
:func:`ancestor_link_memo`; inside it ``platform_compat.first_linked_ancestor`` tests
each distinct ancestor once instead of once per path. The walk stays root-first and
stops at the first link, so a link at a shared ancestor is still reported for every
path beneath it. Nothing outlives the block: an ancestor that becomes a link while the
block is open is caught by the next one.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
from typing import Iterator

#: ``{ancestor: is_link}`` for the open block, None outside one. A context variable, so
#: a thread that does not run in the block's context never sees it and tests every
#: ancestor as before.
_MEMO: ContextVar[dict[str, bool] | None] = ContextVar("ancestor_link_memo", default=None)


def active_memo() -> dict[str, bool] | None:
    """The open block's ancestor answers, or None outside one."""
    return _MEMO.get()


@contextlib.contextmanager
def ancestor_link_memo() -> Iterator[None]:
    """Keep ``first_linked_ancestor``'s per-ancestor answers until the block ends."""
    token = _MEMO.set({})
    try:
        yield
    finally:
        _MEMO.reset(token)
