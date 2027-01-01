"""How a spawn leaves the session tree with the Runtime Fabric on
(``session_tree_projection``): by eviction, and by withdrawal. Loads only on.

Main evicts the oldest spawns past ``TREE_UNIT_CAP`` whoever the child is, and marks the
reading incomplete. With the fabric on, a spawn whose child has a record of its own
naming a parent goes first: the fold and ``created()`` answer for that child without
it (``store_retention.SpawnWindow``).
"""

from __future__ import annotations

from typing import Any


def evict_spawned(proj: Any, surplus: int) -> None:
    """Drop *surplus* spawns from *proj*, the spare ones first, oldest first by
    ``(at, slot, sid)``. Caller holds the lock. An evicted load-bearing spawn sets
    ``_spawns_cut`` and ``_over_cap``; a spare one sets ``_spare_evicted``. Either way
    the creator's unit is marked suspect and its mark dropped, so the next boot reads
    it in full."""
    parented = {rec.slot for rec in proj._records.values() if rec.slot and rec.parent_slot}
    doomed = sorted(
        proj._spawned.values(), key=lambda e: (e.slot not in parented, e.at, e.slot, e.sid)
    )
    for spawn in doomed[:surplus]:
        proj._spawned.pop((spawn.slot, spawn.sid), None)
        proj._marks.pop(spawn.sid, None)
        if spawn.sid in proj._records:
            proj._suspect_sids.add(spawn.sid)
        if spawn.slot not in parented:
            proj._spawns_cut = True
            proj._over_cap = True
        else:
            proj._spare_evicted = True
    proj._prune_faults_locked()


def withdraw_spawned(creator_sid: str, child_slot: str) -> None:
    """Drop the spawn of *child_slot* from the tree: its create failed.

    Called once the withdrawal is on *creator_sid*'s log, on the terms ``record_spawned``
    keeps: the memory never runs ahead of the disk, whose next read drops it too
    (``store_retention.SpawnWindow``). A read already running may have passed the spawn
    and not the withdrawal, so it is noted for both reads that install what they found:
    the seed, and a re-read of one unit's spawns (``_reconcile_spawned``).
    """
    from kiro_crew.crew_log.session_tree_projection import projection

    proj = projection()
    with proj._lock:
        proj._withdrawals += 1
        if proj._seeding:
            proj._withdrawn_while_seeding.add((child_slot, creator_sid))
        if proj._spawned.pop((child_slot, creator_sid), None) is None:
            return
        proj._nodes = None
        proj._dirty = True
    proj._changed()
