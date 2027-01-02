"""What the hourly scratch sweep keeps from one wake to the next.

:func:`kiro_crew.agent_scratch.sweep_dead_scratch` judges a tree from a full walk of it
(``agent_scratch._tree_newest_mtime``). Two readings of earlier wakes are kept here, in
memory only, so that a wake does not repeat work whose answer can only be "keep":

* The newest write a walk found in a tree (:data:`_WALKED`). While that write is
  younger than the hold the tree's owner marker gives this wake (:meth:`Wake.hold`: the
  grace, or the week for a tree a chat binding names), not ahead of this wake's clock,
  and the tree's top folder is unchanged, the tree is kept with no walk. A clock set
  back behind that write walks the tree again. So is a tree an earlier wake kept for a
  process that could not be inspected, while that process still cannot be and the write
  is younger than ``agent_scratch._HIDDEN_USER_IDLE_SECONDS``
  (:meth:`Wake._kept_for_hidden`). A write only moves a tree's newest time
  forward, so a walk could find it only younger. A change that moves it back (a file
  overwritten with an old mtime by ``cp -p``, ``tar -x`` or ``rsync -t``, coarse mtimes)
  can delay a reclaim by at most one hold, never bring one forward.
* A delete the filesystem refused (:data:`_REFUSED`). While the tree's walk reads no
  write newer than the retry's key, the clock read after the refusal (in the root, after
  the owner marker goes back) plus :data:`_STAMP_SLACK_SECONDS`, the tree is not tried
  again until :data:`_REFUSED_RETRY_SECONDS` of sweep time have passed. Its hold still
  counts from its newest write (in the root, that marker), so a tree a binding names
  waits its week, as it does with no memo. A write in the tree ends the wait, and the
  tree is tried at the first wake past its hold. Recording the refusal needs no walk.
  A ``chmod``, a released file lock, a write that keeps an old mtime (``cp -p``,
  ``tar -x``, ``rsync -t``) and a write within that slack of the key move no time past
  the key, so a tree that could go now waits at most that day.
  The sweep's line about a refused delete is a WARNING at most once a day per tree,
  DEBUG between. In the root, ``rmtree_force``'s counted line comes only with that
  WARNING (:meth:`Wake.quiet`).

The invariant: no delete or quarantine without a full walk in the same wake. A memo hit
makes the tree read as written at the sweep's clock, so the caller keeps it; every path
that can delete or move a tree runs only after a walk of it in that wake. A one-tree
sweep (a Codex kill) reads and writes neither memo.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterable
from pathlib import Path

from kiro_crew import agent_scratch, agent_scratch_hidden, platform_compat
from kiro_crew.agent_scratch_errors import ScratchBoundaryError

logger = logging.getLogger(__name__)

#: How long after a refused delete the sweep leaves that tree alone while its walk reads
#: no write newer than the retry's key, and how long after a WARNING about a refused
#: delete of a tree the sweep logs the next ones at DEBUG: about once a day, not on
#: every hourly wake.
_REFUSED_RETRY_SECONDS = 24 * 3600.0
#: How far a filesystem may stamp a write past the clock read after it, added to the key
#: of a refused delete's retry and allowed by a one-tree sweep, which has no idle wait:
#: FAT rounds a write time up to 2 s, CPython 3.12 on Windows reads a 15.6 ms tick, and
#: ``st_mtime`` and ``time.time()`` build one instant into floats that differ in the last bit.
_STAMP_SLACK_SECONDS = 2.0
#: Each tree a full-sweep walk read, by path: its top folder's (device, inode, mtime_ns,
#: ctime_ns), read before the walk, and the newest write the walk found. Only trees the
#: last full sweep listed are kept.
_WALKED: dict[str, tuple[tuple[int, int, int, int], float]] = {}
#: Each tree whose delete was refused, by path: the retry's key (the clock read after the
#: refusal plus :data:`_STAMP_SLACK_SECONDS`), the sweep time of the refusal, and the
#: sweep time of its last WARNING.
_REFUSED: dict[str, tuple[float, float, float]] = {}


def _mark(path: Path) -> tuple[int, int, int, int] | None:
    """*path*'s (device, inode, mtime_ns, ctime_ns), or None when it cannot be read."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)


class Wake:
    """One sweep of the scratch root: its clock, its holds and the chat bindings it reads.

    *entries* are the root's entries the sweep judges. A full sweep (*only* None) drops
    the walk memo of every tree not among them, and the refusal of every tree now gone.
    """

    def __init__(
        self,
        root: Path,
        entries: Iterable[os.DirEntry[str]],
        reference: float,
        grace: float,
        only: str | None,
    ) -> None:
        self.reference = reference
        self.grace = grace
        self.only = only
        self._bound: frozenset[str] | None = frozenset()
        self._bound_read = False
        if only is None:
            for key in _WALKED.keys() - {str(root / entry.name) for entry in entries}:
                _WALKED.pop(key, None)
            for key in list(_REFUSED):
                if not os.path.lexists(key):
                    _REFUSED.pop(key, None)

    def hold(self, name: str, pids: tuple[int, ...]) -> float:
        """How long tree *name*, whose marker names *pids*, must go unwritten before this
        wake may reclaim it.

        The grace for an owned tree. :data:`agent_scratch._UNOWNED_IDLE_SECONDS` for a tree
        with no owner record, and for one a chat binding names
        (``agent_scratch_trees.bound_tree_names``, read once per wake), since a resume
        rejoins it. The bindings are read afresh each wake: deleting the chat retires its
        binding, and the grace applies again.
        """
        if not pids:
            return agent_scratch._UNOWNED_IDLE_SECONDS
        if self.only is None:  # a Codex kill's private state is no chat's tree
            if not self._bound_read:
                from kiro_crew import agent_scratch_trees  # imports agent_scratch

                self._bound, self._bound_read = agent_scratch_trees.bound_tree_names(), True
            if self._bound is None or name in self._bound:
                # An unreadable index may name any tree: each waits the longer time.
                return agent_scratch._UNOWNED_IDLE_SECONDS
        return self.grace

    def newest(self, child: Path) -> float:
        """The newest write in the tree *child*, as this wake reads it (the sweep's walk).

        The sweep's clock, so the caller keeps the tree, in two cases: with no walk, while
        the newest write an earlier walk found is not ahead of this wake's clock, is younger
        than the hold the tree's owner marker gives (:meth:`_hold_before_walk`) or the
        longer one of :meth:`_kept_for_hidden`, and the top folder is unchanged; and after a
        walk, while a refused delete of the tree waits for its retry. Otherwise what the walk
        found.
        """
        if self.only is not None:
            return agent_scratch._tree_newest_mtime(child, fallback=self.reference)
        key = str(child)
        mark = _mark(child)
        held = _WALKED.get(key)
        if (
            held is not None
            and mark == held[0]
            and (idle := self.reference - held[1]) >= 0
            and (idle < self._hold_before_walk(child) or self._kept_for_hidden(child, idle))
        ):
            return self.reference
        newest = agent_scratch._tree_newest_mtime(child, fallback=self.reference)
        if mark is not None and newest < self.reference:  # the fallback is no reading
            _WALKED[key] = (mark, newest)
        else:
            _WALKED.pop(key, None)
        return self.reference if _refusal_waits(key, newest, self.reference) else newest

    def _kept_for_hidden(self, child: Path, idle: float) -> bool:
        """Whether the process the last wake kept *child* for still cannot be inspected, with
        *child* unwritten for only *idle* seconds; it is logged as kept then.

        It asks about that one process and lists none, so the sweep's process-table read
        still comes after its first walk. Once that process ends, the tree is walked and
        judged afresh."""
        held = agent_scratch._KEPT_WARNED.get(child.name)
        if (
            held is None
            or held[3]  # kept for a use that was seen: the sweep looks again
            or idle >= agent_scratch._HIDDEN_USER_IDLE_SECONDS
            or not agent_scratch_hidden.still_hidden(held[0], held[1])
        ):
            return False
        agent_scratch._log_kept(child.name, held[0], True, self.reference, seen=False)
        return True

    def _hold_before_walk(self, child: Path) -> float:
        """:meth:`hold` for *child* from its owner marker; the grace when the marker names no
        owner (absent, a link, garbled), since the sweep judges such a tree after a walk."""
        marker = child / agent_scratch.OWNER_FILENAME
        try:
            if platform_compat.is_link_or_junction(marker):
                return self.grace
            return self.hold(child.name, agent_scratch._read_owner_pids(marker))
        except (OSError, ValueError, ScratchBoundaryError):
            return self.grace

    def quiet(self, child: Path) -> list[str] | None:
        """``rmtree_force``'s *failures* for this wake's delete of *child*.

        A list, so that a refused delete logs no line of its own, when a WARNING named a
        refused delete of the tree within the last :data:`_REFUSED_RETRY_SECONDS` of sweep
        time. None otherwise, so that ``rmtree_force`` logs its counted WARNING with the
        first refusal's reason, as it does in a one-tree sweep.
        """
        if self.only is None and _warned_recently(str(child), self.reference):
            return []
        return None

    def refused(self, child: Path, pids: tuple[int, ...]) -> None:
        """Put the owner marker back over *child*, whose delete stopped part way, and hold
        its retry.

        ``rmtree`` reaches the marker long before a file it cannot delete (a name that
        sorts first, beside a file still held open), so a partial delete leaves a tree with
        no marker, and an ownerless tree waits :data:`agent_scratch._UNOWNED_IDLE_SECONDS`
        for the quarantine. Writing back the same dead pids restores exactly the evidence
        the sweep already judged. The retry's key is read from the clock after that rewrite
        (:func:`_refused_at`), so recording the refusal needs no walk. A one-tree sweep
        holds no retry: the hourly sweep tries the tree once its hold has passed again.
        Best effort: a failure here is logged, never raised.
        """
        if not os.path.lexists(child):
            return
        try:
            agent_scratch._write_owner_marker(child, pids)
        except (OSError, ScratchBoundaryError):
            logger.warning("agent-scratch: could not restore the owner of %r", child.name)
        what = f"could not fully remove {child.name!r}"
        if self.only is not None:
            logger.warning("agent-scratch: %s; will retry", what)
            return
        _refused_at(child, self.reference, what)


def expired_newest(path: Path, now: float) -> float:
    """The newest write in the expired quarantined tree *path*, or *now* (so the caller
    keeps it) while a refused delete of it waits for its retry (``_expire_quarantine``)."""
    newest = agent_scratch._tree_newest_mtime(path, fallback=now)
    return now if _refusal_waits(str(path), newest, now) else newest


def refused_expired(path: Path, now: float, count: int) -> None:
    """Hold the retry of the expired quarantined tree *path*, whose delete left *count*
    entries."""
    _refused_at(path, now, f"could not remove {count} entries under {path}")


def _refusal_waits(key: str, newest: float, now: float) -> bool:
    """Whether the refused delete of the tree at *key* waits at sweep time *now*: while
    the walk's *newest* write is no newer than the retry's key (:func:`_refused_at`), and
    less than :data:`_REFUSED_RETRY_SECONDS` have passed. A clock set back past the
    refusal tries it at once."""
    held = _REFUSED.get(key)
    return held is not None and newest <= held[0] and 0 <= now - held[1] < _REFUSED_RETRY_SECONDS


def _warned_recently(key: str, now: float) -> bool:
    """Whether a WARNING named a refused delete of the tree at *key* less than
    :data:`_REFUSED_RETRY_SECONDS` of sweep time before *now*."""
    held = _REFUSED.get(key)
    return held is not None and 0 <= now - held[2] < _REFUSED_RETRY_SECONDS


def _refused_at(path: Path, now: float, what: str) -> None:
    """Record a refused delete of the tree *path*, and log *what* happened.

    The retry's key is the clock read here, after the delete and any owner restore, plus
    :data:`_STAMP_SLACK_SECONDS`, so no write the refusal made is newer than it. A
    WARNING, unless one named a refused delete of the tree within the last
    :data:`_REFUSED_RETRY_SECONDS` of sweep time (a retry that a write in the tree brought
    forward): DEBUG then. A clock set back past the last WARNING warns.
    """
    key = str(path)
    quiet = _warned_recently(key, now)
    _REFUSED[key] = (time.time() + _STAMP_SLACK_SECONDS, now, _REFUSED[key][2] if quiet else now)
    logger.log(logging.DEBUG if quiet else logging.WARNING, "agent-scratch: %s; will retry", what)
