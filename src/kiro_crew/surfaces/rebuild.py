"""The one read of a surface unit from its first entry.

Every other read of a surface resumes from the savepoint the gateway writes on each
append (:mod:`kiro_crew.surfaces.store`), so it decodes only what was appended since.
This runs only when that savepoint is missing or does not describe the unit as it is
now: a unit written before savepoints existed, a savepoint file lost or damaged, or a
unit removed and created again under the same id. A surface unit holds a few small
entries per person or agent action, so this read stays short, and it writes a fresh
savepoint so the next read resumes again.
"""

from __future__ import annotations

from kiro_crew.crew_log.entry_types import SURFACE_ENTRY_TYPES
from kiro_crew.crew_log.store import CrewLog, ReadCursor, ResumePoint
from kiro_crew.surfaces.record import SurfaceRecord, fold_surface


def rebuild(surface_id: str, log: CrewLog) -> "tuple[SurfaceRecord, ResumePoint | None]":
    """Fold *log* from its first entry; the record and where the walk stopped."""
    cursor = ReadCursor()
    record = fold_surface(
        surface_id, log.iter_from(1, known=SURFACE_ENTRY_TYPES.keys(), cursor=cursor)
    )
    return record, cursor.at
