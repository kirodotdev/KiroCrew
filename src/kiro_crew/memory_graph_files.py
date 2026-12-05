"""The memory graph's file names, statuses and limits, with no heavy imports.

The layout (:mod:`kiro_crew.memory_graph_layout`) is derived data: positions and
maps rebuilt from the store on the next graph read, never memory text. Backups
read these names to drop the file instead of carrying it, and the dashboard
registers its graph routes with these constants at boot, so they live here and
not beside the layout code, which imports numpy.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME

#: The layout file, beside the store's own ``memory.db``.
GRAPH_LAYOUT_FILE = "graph_layout.sqlite"
#: Suffix of the file a running build writes before it is adopted.
BUILDING_SUFFIX = ".building"
#: Suffix the build's status file adds to the build file's name.
PROGRESS_SUFFIX = "-progress"

#: What a graph route answers while the layout is current, before the first
#: build is in, and when there is no layout because the last build failed (until
#: the next try starts).
STATUS_READY = "ready"
STATUS_BUILDING = "building"
STATUS_FAILED = "failed"
#: Most nodes one box request returns.
PAGE_CAP = 2000
#: Characters of a node's label: enough to recognise it on hover.
LABEL_CHARS = 80


def child_tied_to_gateway() -> bool:
    """Whether this platform's layout build child is tied to the gateway that
    started it (:mod:`kiro_crew.memory_graph_build_child`), and the gateway
    builds layouts before their first open. False on Windows, which keeps the
    plain child: it is not tied to the gateway, and a layout is built at its
    first open. The one place that decides; the callers ask it."""
    return sys.platform != "win32"


def building_name(attempt: object) -> str:
    """The work file one build *attempt* writes before it is adopted. Where the
    child is tied to the gateway the service names each attempt by its pid and a
    random part, so no two attempts, even of one pid across an in-place restart,
    share a file; on Windows it names it by its pid alone."""
    return f".{GRAPH_LAYOUT_FILE}.{attempt}{BUILDING_SUFFIX}"


def is_graph_layout_file(rel_parts: Sequence[str]) -> bool:
    """Whether the data-home-relative path *rel_parts* is a store's layout file, or a
    build of one, its SQLite journal or its status file and that file's stage: beside the Global ``memory.db`` or in ``memory_stores/<name>/``.
    Lexical only, like the backup checks that ask it."""
    if len(rel_parts) == 1:
        name = rel_parts[0]
    elif len(rel_parts) == 3 and rel_parts[0] == MEMORY_STORES_DIR_NAME:
        name = rel_parts[2]
    else:
        return False
    # A build attempt keeps its status file and that file's stage beside its work
    # file (memory_graph_progress); only an attempt's name carries them.
    for side in (PROGRESS_SUFFIX + ".tmp", PROGRESS_SUFFIX):
        if name.endswith(side):
            return _is_tagged_attempt(name.removesuffix(side))
    # SQLite writes journals beside both adopted layouts and builds in progress.
    stem = name.removesuffix("-journal").removesuffix("-wal").removesuffix("-shm")
    return stem == GRAPH_LAYOUT_FILE or _is_attempt(stem)


def _is_attempt(name: str) -> bool:
    """Whether *name* is a build attempt's work file (:func:`building_name`)."""
    return name.startswith(f".{GRAPH_LAYOUT_FILE}.") and name.endswith(BUILDING_SUFFIX)


def _is_tagged_attempt(name: str) -> bool:
    """Whether *name* is the work file of an attempt tagged as the service tags
    one: ``<pid>.<16 lower-case hex>`` (:meth:`StoreGraph._start_build`)."""
    if not _is_attempt(name):
        return False
    tag = name[len(f".{GRAPH_LAYOUT_FILE}.") : -len(BUILDING_SUFFIX)]
    pid, _, rand = tag.partition(".")
    return (
        pid.isdigit()
        and pid.isascii()
        and len(rand) == 16
        and all(c in "0123456789abcdef" for c in rand)
    )
