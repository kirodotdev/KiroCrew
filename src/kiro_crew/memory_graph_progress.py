"""How far a running memory graph layout build is, in a small status file.

The build child (:func:`kiro_crew.memory_graph_layout.build_sidecar`) writes
the file next to the file it is building, at each phase change and at most
every :data:`WRITE_EVERY_SECS` inside the phases whose share done it knows (:data:`COUNTED`).
The gateway reads it on each ``building`` answer of the graph overview and
turns it into one share of the build done (:func:`share`), which fills the
Graph tab's loading bar.

The file holds the phase id, the store's row count and, in a counted phase,
``done`` and ``total``: numbers and one id from :data:`PHASES`, never memory
text, a key or a path. Each write replaces the whole file (a temp file the
build owns, :func:`staging_path`, then a rename), so a reader never sees half of
one; a missing, unreadable or malformed file reads as no progress. The child
removes both when its build returns or raises (a watcher's exit skips that), and
the gateway removes them with the work file and in its sweep of old attempts.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from kiro_crew.memory_graph_files import PROGRESS_SUFFIX

logger = logging.getLogger(__name__)

#: The build child's start (:mod:`kiro_crew.memory_graph_build_child`): the
#: redaction chain loaded (:func:`kiro_crew.memory_graph_redact.warm`), counted
#: in the files its identity reads, then its modules and numpy imported in one
#: step at the end. Written before any of it, so a build has a share at once.
PHASE_LOAD = "load"
#: ``read_store``: the store's rows, read three times (two vector passes, then
#: each text, redacted), or once when the store has no vectors; ``done`` and
#: ``total`` count row reads across those passes, so only their share means anything.
PHASE_READ = "read"
#: ``compute_layout`` up to the names: k-means, the discs, the rows placed by
#: tokens and the no-topic disc.
PHASE_GROUP = "group"
#: ``_label_clusters``: each topic's name, counted over two passes as long as
#: the nodes: the rows' terms (``cluster_terms``), then the topics, each topic
#: its share of the nodes.
PHASE_NAME = "name"
#: ``memory_links``: each memory's nearest neighbours, counted in vector rows
#: after each cluster.
PHASE_LINK = "link"
#: ``write_layout``: the new file, counted in nodes written.
PHASE_SAVE = "save"
#: ``prefill_redactions``: each memory's id and label, redacted into the file.
PHASE_TITLES = "titles"
#: Every phase, in the order a build runs them.
PHASES = (
    PHASE_LOAD,
    PHASE_READ,
    PHASE_GROUP,
    PHASE_NAME,
    PHASE_LINK,
    PHASE_SAVE,
    PHASE_TITLES,
)
#: The phases that know their share done. Grouping has no count: it is several
#: steps of unlike cost, so no one count would move evenly.
COUNTED = frozenset({PHASE_LOAD, PHASE_READ, PHASE_NAME, PHASE_LINK, PHASE_SAVE, PHASE_TITLES})
#: Shortest gap between two writes inside a phase.
WRITE_EVERY_SECS = 0.25
#: Largest status file a reader accepts; a real one is under 100 bytes.
_READ_CAP = 1024
#: How a stage is created: new only, never through a link (``O_NOFOLLOW`` is 0
#: on Windows, where ``O_EXCL`` alone refuses an existing name), binary.
_STAGE_FLAGS = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
)


def progress_path(build_path: Path) -> Path:
    """The status file of the build that writes *build_path*."""
    build_path = Path(build_path)
    return build_path.with_name(build_path.name + PROGRESS_SUFFIX)


def staging_path(status: Path) -> Path:
    """Where a write of the status file *status* is staged before its rename:
    named after the attempt, so the sweep and the backup filter of build files
    cover a stage a killed child left."""
    return status.with_name(status.name + ".tmp")


class BuildProgress:
    """Writes one build's status file; with no path it writes nothing.

    A counted phase reaches its whole only through :meth:`end`, which each
    phase calls after its last piece of work: :meth:`advance` stops one short,
    so no count or chunk boundary can show a phase done while it still runs.
    A failed write is skipped and the next phase change or due update tries
    again: progress is a courtesy and never fails a build.
    """

    def __init__(self, path: Path | None, clock: Callable[[], float] = time.monotonic) -> None:
        self.path = None if path is None else Path(path)
        self._clock = clock
        self._state: dict[str, object] = {}
        self._written_at: float | None = None

    def phase(self, name: str, total: int | None = None, rows: int | None = None) -> None:
        """Enter phase *name*; *total* when it is counted, *rows* once known."""
        if self.path is None:
            return
        assert name in PHASES, name
        state: dict[str, object] = {"phase": name, "rows": self._state.get("rows", 0)}
        if rows is not None:
            state["rows"] = int(rows)
        if name in COUNTED and total is not None:
            state.update(done=0, total=int(total))
        self._state = state
        self._write()

    def advance(self, done: int) -> None:
        """*done* of the counted phase's total, kept below the total; written when due."""
        if self.path is None or "total" not in self._state:
            return
        total = int(self._state["total"])  # type: ignore[call-overload]
        done = max(0, min(int(done), total - 1))
        if done == self._state["done"]:
            return
        self._state["done"] = done
        if self._written_at is None or self._clock() - self._written_at >= WRITE_EVERY_SECS:
            self._write()

    def end(self) -> None:
        """The counted phase's work is all done: publish its whole, at once."""
        if self.path is None or "total" not in self._state:
            return
        if self._state["done"] == self._state["total"]:
            return
        self._state["done"] = self._state["total"]
        self._write()

    def _write(self) -> None:
        from kiro_crew.atomic_write import replace_with_retry

        assert self.path is not None
        stage = staging_path(self.path)
        try:
            # A stage this child left (a write cut short) goes first: unlinking a
            # name never follows it. Then a new file, owner-only like the store
            # beside it, created only if nothing sits at the name and never
            # through a link, so no other file is truncated or written.
            stage.unlink(missing_ok=True)
            fd = os.open(stage, _STAGE_FLAGS, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(json.dumps(self._state).encode())
            replace_with_retry(stage, self.path)
        except OSError:
            logger.debug("memory graph: could not write the build status %s", self.path.name)
            # The status left from the last good write is now out of date: it
            # goes too, so no reader shows a phase or count that is over.
            for p in (stage, self.path):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            self._written_at = None
            return
        self._written_at = self._clock()

    def remove(self) -> None:
        """Remove the status file and its stage, once the build is over."""
        if self.path is None:
            return
        for p in (self.path, staging_path(self.path)):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                logger.debug("memory graph: could not remove the build status %s", p.name)


#: The default for a build nobody watches (tests, direct calls).
NO_PROGRESS = BuildProgress(None)


def _count(value: object) -> int | None:
    # bool is an int in Python; a status file never carries one.
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def read_progress(path: Path) -> dict:
    """What the status file at *path* says, checked; empty when it says nothing
    usable (missing, unreadable, cut off, or not this module's shape)."""
    from kiro_crew.atomic_write import read_bytes_with_retry

    try:
        # Retries the Windows window in which the child's rename holds the file.
        raw = read_bytes_with_retry(path, max_bytes=_READ_CAP + 1)
    except OSError:
        return {}
    if len(raw) > _READ_CAP:
        return {}
    try:
        state = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(state, dict):
        return {}
    phase = state.get("phase")
    rows = _count(state.get("rows"))
    if phase not in PHASES or rows is None:
        return {}
    out: dict[str, object] = {"phase": phase, "rows": rows}
    if phase in COUNTED:
        # Every counted phase is written with its counts: one whose counts do not
        # check says nothing, rather than being read as the phase's start.
        done, total = _count(state.get("done")), _count(state.get("total"))
        if done is None or total is None or done > total:
            return {}
        out.update(done=done, total=total)
    return out


#: Each phase's share of a build's time from the child's first status write to
#: the titles' commit, in :data:`PHASES` order. Measured by timing each phase of
#: ``build_sidecar`` on a copy of a real 22,244-memory store (one
#: thread, warm disk), with the redaction chain loaded before the first write
#: (:func:`kiro_crew.memory_graph_redact.warm`). Stores of long texts spend more
#: of the build naming topics, where the share holds still.
SPANS = {
    # About 1.2 s of the real store's 15 s build: the chain's first load.
    PHASE_LOAD: 0.08,
    PHASE_READ: 0.331,
    PHASE_GROUP: 0.101,
    PHASE_NAME: 0.092,
    PHASE_LINK: 0.028,
    PHASE_SAVE: 0.028,
    PHASE_TITLES: 0.34,
}
#: The load's files' share of its span: reading the chain's 88 files took 8 ms
#: of the load's 1.6 s on this box with a warm disk; the import is the rest.
LOAD_FILES_SHARE = 0.01
#: How a counted phase that reads its rows in passes of one size splits its
#: span: ``read`` is two vector passes and the text pass (the middle one is
#: quick), ``name`` the rows' terms and then the topics, ``titles`` the texts
#: read and then redacted. Measured with the same trace; the name split lies
#: between the real store's (.86 / .14) and a store of 2,500-character texts'
#: (.63 / .37). A ``read`` of a store with no vectors is one pass.
PASS_SHARES = {
    PHASE_READ: (0.45, 0.10, 0.45),
    PHASE_NAME: (0.75, 0.25),
    PHASE_TITLES: (0.25, 0.75),
}
#: The share at the titles' commit: what is left covers the gateway adopting
#: the file and the next poll answering ``ready``, so a ``building`` answer
#: never says the build is done.
TOP = 0.97


def _passed(frac: float, shares: Sequence[float]) -> float:
    """*frac* of equal passes done, as the share of time those passes take."""
    n = len(shares)
    i = min(int(frac * n), n - 1)
    return sum(shares[:i]) + shares[i] * (frac * n - i)


def share(state: dict) -> float | None:
    """How far the build that wrote *state* (:func:`read_progress`) is, from 0 to
    :data:`TOP`; None when *state* says nothing.

    Each phase owns its span of :data:`SPANS`. A counted phase moves through its
    span with ``done``/``total``; a phase with no count stays at its span's start
    until the next phase begins. So the share only grows within one build. It is
    cut down to 4 places, and only the last phase's whole (written by its
    :meth:`BuildProgress.end`, once the titles are committed) gives :data:`TOP`.
    """
    phase = state.get("phase")
    if phase not in SPANS:
        return None
    start = sum(SPANS[p] for p in PHASES[: PHASES.index(phase)])
    done, total = state.get("done"), state.get("total")
    frac = 0.0
    if phase in COUNTED:
        if not (isinstance(done, int) and isinstance(total, int) and 0 <= done <= total):
            return None
        if done == total and phase == PHASES[-1]:
            return TOP
        if phase == PHASE_LOAD and done < total:
            # The files read; the import that follows is the span's last step.
            frac = LOAD_FILES_SHARE * done / total
        elif total:
            frac = done / total
            shares = PASS_SHARES.get(phase)
            rows = state.get("rows")
            if shares and isinstance(rows, int) and rows > 0 and total == rows * len(shares):
                frac = _passed(frac, shares)
    # Down, and one step short of the top: a rounding up must not say "committed".
    return min(math.floor(TOP * (start + SPANS[phase] * frac) * 10_000) / 10_000, TOP - 0.0001)


__all__ = [
    "COUNTED",
    "NO_PROGRESS",
    "PASS_SHARES",
    "PHASES",
    "SPANS",
    "TOP",
    "BuildProgress",
    "progress_path",
    "staging_path",
    "read_progress",
    "share",
]
