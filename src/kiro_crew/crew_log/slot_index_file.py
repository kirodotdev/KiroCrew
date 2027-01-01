"""The slot index's proved header rows, kept on disk across gateway restarts.

``store_units._scan`` reads the header of every session unit it has not proved in
this process. On a 20,000-session home the first scan after a restart read them all
on a pool thread, holding the GIL long enough to stall the event loop 8.1 s
(a 2000-session ramp). A unit's header is written once and never rewritten, and its
directory name folds from its id, so a row proved by an earlier process stays true
for as long as the same name is in the same root. This file keeps those rows; the
next process reads it once and proves only the names it does not hold.

The file is one JSON value a line: a first line that names the version and the root,
then one line per unit. Rows proved later are appended, so keeping them costs what they
weigh and not what the file already holds. A torn or damaged line is skipped, and its
unit's header is read again.

The file sits beside the unit root, not in it, so it is never listed as a unit. It
is trusted no further than the headers themselves: it lives in the same tree, with
the same owner, and anything that could write it could rewrite the headers too.
Each row is still checked to fold back to its own name.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Rows the file lacks, counted across scans, before a scan writes them. Bounds both
#: the write rate during a burst of new units and the headers a restart re-reads.
WRITE_AFTER_READS = 256
_VERSION = 2


def path_for(root: Path) -> Path:
    """Where *root*'s rows are kept: a dotfile in its parent."""
    return root.parent / f".{root.name}.slot-index.json"


def load(root: Path, root_id: "tuple[Any, ...]") -> "dict[str, tuple[str, str, int] | None]":
    """The rows kept for *root* under identity *root_id*; ``{}`` when none can be used."""
    try:
        head, *lines = path_for(root).read_text(encoding="utf-8").split("\n")
        data = json.loads(head)
    except (OSError, ValueError):
        return {}
    if data != {"v": _VERSION, "root": [*root_id]}:
        return {}
    from kiro_crew.session_ledger import _store_name

    rows: "dict[str, tuple[str, str, int] | None]" = {}
    for line in lines:
        try:
            row = json.loads(line) if line else None
        except ValueError:
            continue
        if not isinstance(row, list) or not all(isinstance(v, str) and v for v in row[:3]):
            continue
        if len(row) == 1:
            rows[row[0]] = None
        elif len(row) == 4 and isinstance(row[3], int) and _store_name(row[2]) == row[0]:
            rows[row[0]] = (row[1], row[2], row[3])
    return rows


def _lines(rows: "dict[str, tuple[str, str, int] | None]") -> str:
    """*rows* as the file holds them, each line ended."""
    return "".join(
        json.dumps([name, *(row or ())], separators=(",", ":")) + "\n" for name, row in rows.items()
    )


def save(
    root: Path, root_id: "tuple[Any, ...]", rows: "dict[str, tuple[str, str, int] | None]"
) -> bool:
    """Keep exactly *rows* for *root*, owner-only and atomic; whether they were kept.
    Never raises."""
    from kiro_crew.atomic_write import atomic_write

    head = json.dumps({"v": _VERSION, "root": [*root_id]}, separators=(",", ":"))
    try:
        atomic_write(path_for(root), f"{head}\n{_lines(rows)}", mode=0o600)
    except Exception as exc:  # noqa: BLE001 - a cache not kept is read again next time
        logger.debug("crew log: slot index rows not kept (%s)", type(exc).__name__)
        return False
    return True


def append(root: Path, rows: "dict[str, tuple[str, str, int] | None]") -> bool:
    """Add *rows* to the file :func:`save` left for *root*; whether they were kept.

    Never raises, and never makes the file: one that is gone has no first line to be
    read by. The leading newline ends a line an earlier append left torn.
    """
    flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0)
    try:
        with open(os.open(path_for(root), flags), "ab") as kept:
            kept.write(f"\n{_lines(rows)}".encode("utf-8"))
    except OSError as exc:
        logger.debug("crew log: slot index rows not added (%s)", type(exc).__name__)
        return False
    return True
