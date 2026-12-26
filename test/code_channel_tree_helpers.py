"""The worktree a code-channel test reads, writes or runs git in, checked first.

A bind that makes no worktree (a refused or failed ``git worktree add``) leaves
``record.worktree == ""``, and ``Path("") / "README.md"`` is ``README.md`` in the
process's working directory: the checkout the suite runs from. A test writing
through such a record overwrites that checkout's own files.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

#: The checkout this suite runs from. No test may use a worktree inside it.
CHECKOUT = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))


def channel_tree(record: Any) -> Path:
    """``record.worktree`` as a path, refused unless it is absolute and outside the checkout.

    It raises ``AssertionError`` itself rather than using ``assert``, which
    ``python -O`` strips: the test must fail at the bind, never write elsewhere.
    """
    tree = str(getattr(record, "worktree", "") or "")
    if not tree:
        skipped = getattr(record, "worktree_skipped", "")
        raise AssertionError(f"the bind made no worktree (worktree_skipped={skipped!r})")
    if not os.path.isabs(tree):
        raise AssertionError(f"the worktree {tree!r} is a relative path")
    if _inside_checkout(tree):
        raise AssertionError(f"the worktree {tree} is inside the checkout {CHECKOUT}")
    return Path(tree)


def _inside_checkout(tree: str) -> bool:
    real, root = os.path.normcase(os.path.realpath(tree)), os.path.normcase(CHECKOUT)
    try:
        return os.path.commonpath([real, root]) == root
    except ValueError:  # on another drive (Windows)
        return False
