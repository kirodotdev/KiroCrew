"""A seeded model of the session tree under a small spawn cap.

Random sequences of spawn, open, handoff, adopt, close, forget and the evictions a
small cap makes, applied to the live projection. After every step, wherever
``_slot_tree_parent`` answers known, the parent chain the fold gives equals the one a
whole read gives (every record, decision and spawn the sequence wrote), and an edge it
admits never closes a cycle the whole read would refuse. Fixed seeds, bounded steps.
"""

from __future__ import annotations

import random

import pytest

from kiro_crew.crew_log import emit
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log.holders import is_ancestor
from kiro_crew.crew_log.session_tree import EdgeRecord, OpenedRecord, fold_tree
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.session_control_parts import session_create_fabric as fab

#: The projection's total cap, patched small at its own binding, so evictions happen in
#: a few dozen steps while records stay under it (a record eviction is a real unknown).
SMALL_CAP = 24
STEPS = 80
SEEDS = range(24)


@pytest.fixture(autouse=True)
def _small_tree(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crewhome"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    _floor_monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_NoPool", (), {"submit": staticmethod(lambda *a, **k: None)}),
    )
    _floor_monkeypatch.setattr(stp, "TREE_UNIT_CAP", SMALL_CAP)
    stp.reset_for_tests()
    yield
    stp.reset_for_tests()
    emit.reset_caches()


class _Disk:
    """What a whole read sees: every record, decision and spawn still on disk."""

    def __init__(self) -> None:
        self.records: dict[str, OpenedRecord] = {}
        self.edges: dict[tuple[str, str], EdgeRecord] = {}
        self.spawns: dict[tuple[str, str], EdgeRecord] = {}

    def nodes(self) -> dict:
        spawns = [s for s in self.spawns.values() if s.sid in self.records]
        return fold_tree(list(self.records.values()), list(self.edges.values()), spawns)

    def sid_of(self, slot: str) -> str:
        return next((r.sid for r in self.records.values() if r.slot == slot), "")


def _chain(slot: str, nodes: dict) -> list[str]:
    out, key = [slot], slot
    for _ in range(len(nodes) + 1):
        node = nodes.get(key)
        if node is None or node.cycle or not node.parent_slot:
            break
        key = node.parent_slot
        out.append(key)
    return out


def _check(proj, disk: _Disk, slots: list[str]) -> None:
    fold, whole = proj.reading().nodes, disk.nodes()
    for slot in slots:
        if sc._slot_tree_parent(slot)[0]:
            assert _chain(slot, fold) == _chain(slot, whole), slot


def _run(seed: int) -> int:
    rng = random.Random(seed)
    proj = stp.projection()
    proj.ensure_seeded()
    disk = _Disk()
    clock = iter(range(1, 10**6))
    slots: list[str] = []
    creators: list[str] = []
    admitted = 0

    def _open(slot: str, parent: str | None) -> None:
        record = OpenedRecord(
            sid=f"sid-{slot}-{next(clock)}", slot=slot, created_at=next(clock), parent_slot=parent
        )
        disk.records[record.sid] = record
        proj.apply(record)

    for root in ("root-a", "root-b"):
        _open(root, None)
        slots.append(root)
        creators.append(root)
    for _ in range(STEPS):
        op = rng.choice(["spawn", "spawn", "spawn", "open", "move", "move", "close", "forget"])
        logged = sorted({r.slot for r in disk.records.values()})
        if op == "spawn" and len(disk.records) < SMALL_CAP - 4:
            creator = rng.choice([c for c in creators if c in logged] or ["root-a"])
            child = f"w{len(slots)}"
            spawn = EdgeRecord(
                slot=child, parent_slot=creator, at=next(clock), sid=disk.sid_of(creator)
            )
            disk.spawns[(child, spawn.sid)] = spawn
            proj.apply_spawned(spawn)
            slots.append(child)
        elif op == "open" and len(disk.records) < SMALL_CAP - 4:
            logless = [s for s in slots if s not in logged]
            if logless:
                child = rng.choice(logless)
                creator = next(
                    (s.parent_slot for s in disk.spawns.values() if s.slot == child), None
                )
                _open(child, creator if rng.random() < 0.8 else None)
                if rng.random() < 0.5:
                    creators.append(child)
        elif op == "move" and logged:
            # A handoff or an adopt: the target's log records the new parent, which may
            # be a slot that never ran (a handoff's receiver).
            target, parent = rng.choice(logged), rng.choice(slots)
            if target == parent:
                continue
            known, _prev, nodes = fab.slot_tree_parent(target, parent)
            if known and not is_ancestor(target, parent, nodes):
                assert not is_ancestor(target, parent, disk.nodes()), (seed, target, parent)
                tick = next(clock)
                edge = EdgeRecord(
                    slot=target, parent_slot=parent, at=tick, sid=disk.sid_of(target), seq=tick
                )
                disk.edges[(target, edge.sid)] = edge
                proj.apply_edge(edge)
                admitted += 1
        elif op == "forget":
            gone = [r for r in disk.records.values() if r.slot not in ("root-a", "root-b")]
            if gone:
                record = rng.choice(gone)
                del disk.records[record.sid]
                for key in [k for k, e in disk.edges.items() if e.sid == record.sid]:
                    del disk.edges[key]
                proj.forget(record.sid)
        # "close" writes nothing the tree reads.
        _check(proj, disk, slots)
    return admitted


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("seed", SEEDS)
def test_a_known_answer_is_always_the_whole_reads(seed):
    _run(seed)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_model_reaches_the_states_it_is_about():
    """The sequences do evict past the cap and do admit moves, or the check above
    would be vacuous."""
    evicted = admitted = 0
    for seed in SEEDS:
        stp.reset_for_tests()
        admitted += _run(seed)
        proj = stp.projection()
        evicted += bool(proj._spawns_cut or proj._spare_evicted)
    assert evicted and admitted
