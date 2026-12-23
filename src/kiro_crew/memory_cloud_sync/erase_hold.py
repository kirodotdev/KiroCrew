"""Keep a namespace erase's bulk decision across steps and gateway restarts.

The selection is not proof of deletion. Only a pass observing a removal can
make its pairing eligible for the owner's explicit apply-held action.
"""

from __future__ import annotations

import json
from pathlib import Path

from kiro_crew.atomic_write import atomic_write
from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync.engine import _PENDING_REMOVAL, MASS_DELETE_MIN
from kiro_crew.memory_cloud_sync.local import LocalItem, LocalMemory
from kiro_crew.memory_cloud_sync.state import DEAD, LIVE, SyncState, load


def _selection(state: SyncState, *, selecting: bool) -> set[str]:
    path = state.path.with_suffix(".erase.json")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = []
    if not isinstance(raw, list) or not all(records.is_remote_id(rid) for rid in raw):
        raise ValueError("Unreadable erase selection")
    previous = set(raw)
    kept = {rid for rid in previous if (row := state.get(rid)) and row.status != DEAD}
    if selecting:
        # Remove targets the entire namespace, including pairings whose removal
        # is not published yet. The selected share is therefore 100 percent.
        paired = {
            row.record_id
            for row in state.rows.values()
            if row.local_id and (row.status == LIVE or row.reason == _PENDING_REMOVAL)
        }
        if len(paired) >= MASS_DELETE_MIN:
            kept.update(paired)
    if kept != previous:
        if kept:
            atomic_write(path, json.dumps(sorted(kept)), fsync=True, mode=0o600)
        else:
            path.unlink()
    return kept


def select(state_path: Path) -> None:
    _selection(load(state_path), selecting=True)


class GuardedLocal:
    """A normal pass may record a selected removal, but not apply it locally."""

    def __init__(self, local: LocalMemory, state: SyncState) -> None:
        self.items = local.items
        self.confirmed_deletions = local.confirmed_deletions
        self._local = local
        self._state = state
        self._protected = _selection(state, selecting=False)
        self.held = 0

    async def delete(self, entry: LocalItem) -> bool:
        row = self._state.for_local(entry.local_id)
        if row is not None and row.record_id in self._protected:
            self.held += 1
            return False
        return await self._local.delete(entry)
