"""The slot index's proved header rows, kept on disk across gateway restarts.

``store_units._scan`` reads the header of every session unit it has not proved in
this process. On a 20,000-session home the first scan after a restart read them all
on a pool thread, holding the GIL long enough to stall the event loop 8.1 s
(a 2000-session ramp). A unit's header is written once and never rewritten, and its
directory name folds from its id, so a row proved by an earlier process stays true
for as long as the same name is in the same root. This file keeps those rows; the
next process reads it once and proves only the names it does not hold.

The file sits beside the unit root, not in it, so it is never listed as a unit. It
is trusted no further than the headers themselves: it lives in the same tree, with
the same owner, and anything that could write it could rewrite the headers too.
Each row is still checked to fold back to its own name.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Rows the file lacks, counted across scans, before a scan rewrites it. Bounds both
#: the rewrite rate during a burst of new units and the headers a restart re-reads.
WRITE_AFTER_READS = 256
_VERSION = 1


def path_for(root: Path) -> Path:
    """Where *root*'s rows are kept: a dotfile in its parent."""
    return root.parent / f".{root.name}.slot-index.json"


def load(root: Path, root_id: "tuple[Any, ...]") -> "dict[str, tuple[str, str, int] | None]":
    """The rows kept for *root* under identity *root_id*; ``{}`` when none can be used."""
    try:
        data = json.loads(path_for(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if (
        not isinstance(data, dict)
        or data.get("v") != _VERSION
        or data.get("root") != [*root_id]
        or not isinstance(data.get("rows"), dict)
    ):
        return {}
    from kiro_crew.session_ledger import _store_name

    rows: "dict[str, tuple[str, str, int] | None]" = {}
    for name, row in data["rows"].items():
        if row is None:
            rows[name] = None
            continue
        if (
            isinstance(row, list)
            and len(row) == 3
            and all(isinstance(v, str) and v for v in row[:2])
            and isinstance(row[2], int)
            and _store_name(row[1]) == name
        ):
            rows[name] = (row[0], row[1], row[2])
    return rows


def save(
    root: Path, root_id: "tuple[Any, ...]", rows: "dict[str, tuple[str, str, int] | None]"
) -> bool:
    """Keep *rows* for *root*, owner-only and atomic; whether they were kept. Never raises."""
    from kiro_crew.atomic_write import atomic_write

    body = {
        "v": _VERSION,
        "root": [*root_id],
        "rows": {name: (list(row) if row is not None else None) for name, row in rows.items()},
    }
    try:
        atomic_write(path_for(root), json.dumps(body, separators=(",", ":")), mode=0o600)
    except Exception as exc:  # noqa: BLE001 - a cache not kept is read again next time
        logger.debug("crew log: slot index rows not kept (%s)", type(exc).__name__)
        return False
    return True
