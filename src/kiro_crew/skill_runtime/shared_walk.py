"""One revalidation walk per root set, shared by every loader of that set in this process.

Each ``SkillsLoader`` keeps its own list of skill files, so without sharing every
loader in a process (the context builder, the metrics inventory, the Slack Home tab,
the dashboard) walked the same tree each time its own TTL ran out. A catalog build
claims a walk here (:func:`claim`) before it walks: a revalidation may reuse the
newest walk of its root set, any other build registers a new one.

Two fences decide whether a walk may be reused, both recorded when it started: the
process-wide invalidation count (:func:`move_generation`, moved by every loader's
invalidation), which must not have moved since, and the index epoch, which another
process's drop moves and which must equal the one the claiming build read. A walk is
shared only once its own loader has published it.
"""

from __future__ import annotations

import threading
from pathlib import Path

#: A walk's rows, the stat fingerprints taken of them, and the shipped files among them
#: (``walked_origins.shipped_files``).
WalkResult = tuple[list[tuple[str, Path, str | None]], dict[str, str], frozenset[str]]


class SharedWalk:
    """One walk of a root set; ``result`` stays ``None`` until its loader publishes it."""

    def __init__(self, generation: int, epoch: int | None, started: float) -> None:
        self.generation = generation
        self.epoch = epoch
        self.started = started
        self.done = threading.Event()
        self.result: WalkResult | None = None


_LOCK = threading.Lock()
#: Scope id (``catalog._catalog_scope_id``) -> the newest walk of that root set.
_SHARED_WALKS: dict[str, SharedWalk] = {}
_generation = 0


def move_generation() -> None:
    """Record an invalidation: no later claim reuses a walk that began before it, and such a
    walk's own loader does not share it at its publish."""
    global _generation
    with _LOCK:
        _generation += 1


def is_current(walk: SharedWalk) -> bool:
    """Whether no invalidation has landed since *walk* started."""
    with _LOCK:
        return walk.generation == _generation


def claim(
    scope_id: str, epoch: int | None, now: float, ttl: float, *, may_join: bool
) -> tuple[SharedWalk | None, WalkResult | None]:
    """The walk a build takes part in, and its result when the build reuses it.

    *now* is the caller's monotonic reading. A build that *may_join* reuses the
    newest walk of *scope_id* when no invalidation came after that walk started,
    the walk started under the same index *epoch* the caller read, and it is still
    running, or it published its rows and started less than *ttl* before *now*; it
    waits for a running one.
    ``(None, None)`` means the walk it waited for published nothing, so the caller
    may claim again. Any other build registers a new walk, ``(walk, None)``, and
    must run it and set ``done``. A build that registers a walk also forgets every
    finished walk that started *ttl* or more before *now*.
    """
    with _LOCK:
        walk = _SHARED_WALKS.get(scope_id)
        if (
            not may_join
            or walk is None
            or walk.generation != _generation
            or walk.epoch != epoch
            or (walk.done.is_set() and (walk.result is None or now >= walk.started + ttl))
        ):
            for key, old in list(_SHARED_WALKS.items()):
                if old.done.is_set() and now >= old.started + ttl:
                    del _SHARED_WALKS[key]
            walk = SharedWalk(_generation, epoch, now)
            _SHARED_WALKS[scope_id] = walk
            return walk, None
    walk.done.wait()
    if walk.result is None:
        return None, None
    return walk, walk.result
