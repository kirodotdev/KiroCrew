"""Run syscall-shaped work in a separate interpreter, behind an Executor face.

See :mod:`kiro_crew.subprocess_pool.executor` for why a thread pool cannot isolate
work that is syscall-shaped but Python-paced, and for the four steps to point a
second pool at this base.
"""

from __future__ import annotations

from kiro_crew.subprocess_pool.executor import (
    OP_LONG_NAME_SPELLINGS,
    OP_NON_FOLDERS,
    OP_REALPATH_FILE_IN_FOLDER,
    OP_REALPATH_MANY,
    OP_REALPATH_SPELLINGS,
    OP_SAME_FOLDER,
    SubprocessPoolExecutor,
    SubprocessPoolLastChildHeld,
    SubprocessPoolTimeout,
    SubprocessPoolUnavailable,
    pack_strings,
    unpack_strings,
)

__all__ = [
    "OP_LONG_NAME_SPELLINGS",
    "OP_NON_FOLDERS",
    "OP_REALPATH_FILE_IN_FOLDER",
    "OP_REALPATH_MANY",
    "OP_REALPATH_SPELLINGS",
    "OP_SAME_FOLDER",
    "SubprocessPoolLastChildHeld",
    "SubprocessPoolTimeout",
    "SubprocessPoolUnavailable",
    "SubprocessPoolExecutor",
    "pack_strings",
    "unpack_strings",
]
