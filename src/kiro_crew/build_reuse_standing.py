"""The answers a loop keeps from one of its passes to the next.

A loop that asks the same files the same questions on every pass, such as the app hook
reconciler's tick (``apps.hook_reconcile``), holds one :class:`Standing` for its life.
Each read of a pass runs inside :meth:`Standing.asking`, a :mod:`kiro_crew.build_reuse`
block that keeps only the questions the loop names. Only ``build_reuse.reuse_file``
answers are worth keeping there: each ask looks at the file again and gets a kept answer
only while the file keeps its identity, so a file changed between two passes, or during
one, is read again.

A kept answer can outlive many passes, so a file whose times are younger than
:data:`RACY_WINDOW_NS` is read again on every ask and never kept (git's racy-stat rule,
as ``agent_discovery_parts.dir_revision`` follows it): a rewrite of the same size within
one timestamp tick, up to 2 s on some filesystems, leaves the identity as it was. On
POSIX every ``write``, rename, chmod or utime moves the change time, which no process can
set back; a store through a shared writable mapping need not, so a read whose stale answer
would be unsafe stays out of a Standing, as the hook reconciler's admission check before a
load and its gate refresh do. On Windows the change time is the creation time, so a
Standing keeps nothing.

A module of its own, so the processes that never run such a loop, such as each chat's
helper servers, do not load it.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

from kiro_crew import build_reuse, platform_compat
from kiro_crew.build_reuse import _KEPT, MAX_KEPT, MAX_KEPT_WEIGHT, FileIdentity, _Kept

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: A file whose modification or change time is this recent is never kept.
RACY_WINDOW_NS = 2_000_000_000
#: Windows reports creation time as ``st_ctime_ns``, so a same-size rewrite that puts the
#: modification time back, or a change of who may read the file, keeps its identity.
#: There a Standing keeps nothing, as ``acp.kas_skill_scope`` keeps nothing there.
_CTIME_IS_CREATION = platform_compat.IS_WINDOWS


def _file_identity(key: Hashable) -> FileIdentity | None:
    """The file identity in a ``build_reuse.reuse_file`` key, if it has one."""
    identity = key[-1] if isinstance(key, tuple) and key else None
    return identity if isinstance(identity, FileIdentity) else None


def _file_path(key: Hashable) -> str | None:
    """The path in a ``build_reuse.reuse_file`` key, if it has one."""
    path = key[1] if isinstance(key, tuple) and len(key) > 1 else None
    return path if isinstance(path, str) else None


def _young(key: Hashable, now_ns: int) -> bool:
    """Whether *key* names a file (``build_reuse.reuse_file``) too young to keep."""
    identity = _file_identity(key)
    if identity is None:
        return False
    return max(identity.mtime_ns, identity.ctime_ns) > now_ns - RACY_WINDOW_NS


class Standing:
    """The answers a loop keeps from one of its passes to the next.

    Each read of a pass runs inside :meth:`asking`, on whichever thread it runs, and
    keeps only *questions*. :meth:`end_pass` then drops every answer the pass did not
    ask, so only what the last pass asked stays: the answer for a file that changed or
    went is dropped at the end of the first pass that did not ask it. The threads of one
    pass may ask at once.
    """

    def __init__(self, questions: frozenset[str]) -> None:
        self._questions = questions
        self._lock = threading.Lock()
        #: Each kept answer with its weight, by the key ``build_reuse.reuse`` was given.
        self._answers: dict[Hashable, tuple[Any, int]] = {}
        self._asked: set[Hashable] = set()
        self._weight = 0
        self._refused = 0
        self._last_refused = 0

    @contextmanager
    def asking(self) -> Iterator[None]:
        """Answer ``build_reuse.reuse`` from this loop's answers until the block ends.

        A block of its own even inside another one, as ``build_reuse.one_rebuild`` is.
        """
        token = _KEPT.set(_Kept(questions=self._questions, standing=self))
        try:
            yield
        finally:
            _KEPT.reset(token)

    def end_pass(self) -> None:
        """Forget every answer the pass that ends here did not ask, and log how many of
        its reads the bounds refused to keep when that count is non-zero and is not the
        last pass's."""
        with self._lock:
            for key in [key for key in self._answers if key not in self._asked]:
                self._weight -= self._answers.pop(key)[1]
            self._asked.clear()
            refused = self._refused
            self._refused = 0
            changed = refused != self._last_refused
            self._last_refused = refused
        if refused and changed:
            logger.info(
                "%d read(s) of a pass were not kept for the next one: keeping them "
                "would pass the bound of %d answers or a total size of %d",
                refused,
                MAX_KEPT,
                MAX_KEPT_WEIGHT,
            )

    def answer(self, key: Hashable, compute: Callable[[], _T], weight: Callable[[_T], int]) -> _T:
        """The kept answer of *key*, else *compute*'s, kept within the block's bounds
        (``build_reuse.MAX_KEPT`` answers, ``MAX_KEPT_WEIGHT`` of weight, each answer
        charged at least its file's size) unless its file is too young
        (:data:`RACY_WINDOW_NS`), its file changed while it was read, or this host is
        Windows (:data:`_CTIME_IS_CREATION`)."""
        if _CTIME_IS_CREATION:
            return compute()
        # Before the read, so a file written while it runs is young.
        now_ns = time.time_ns()
        with self._lock:
            hit = self._answers.get(key)
            if hit is not None:
                self._asked.add(key)
                return hit[0]  # type: ignore[no-any-return]
        # Outside the lock: one app's read never waits for another's.
        value = compute()
        if _young(key, now_ns):
            return value
        identity = _file_identity(key)
        if identity is not None:
            # A file replaced or rewritten during the read answered for another version
            # than the key names, and is charged at that version's size: keep neither.
            path = _file_path(key)
            if path is None or build_reuse.file_identity(path) != identity:
                return value
        cost = max(0, weight(value), identity.size if identity is not None else 0)
        with self._lock:
            if key in self._answers:
                self._asked.add(key)
            elif len(self._answers) < MAX_KEPT and self._weight + cost <= MAX_KEPT_WEIGHT:
                self._answers[key] = (value, cost)
                self._asked.add(key)
                self._weight += cost
            else:
                self._refused += 1
        return value
