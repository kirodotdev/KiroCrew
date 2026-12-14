"""A creator unit that wrote more ``session/spawned`` than the per-unit cap.

A conductor that dispatches workers in batches writes one spawn per worker over its
whole life, so one unit can hold thousands. After a restart the reader keeps at most
``SPAWNED_PER_UNIT_CAP`` of them. The spawns that answer nothing (a child whose own log
names its parent) go first, so a few old children that never ran keep their creator.
When even the load-bearing spawns do not fit, only the slots the fold then holds no
node for are unknown: adopt and release keep working for every other slot, and a slot
whose lineage is truly unknown is still refused.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest
from chat_test_helpers import _make_state
from crew_log_drain import assert_drained

from kiro_crew.crew_log import emit
from kiro_crew.crew_log import session_tree as session_tree_mod
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log.session_tree import EdgeRecord, OpenedRecord
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.session_control_parts import session_create_fabric as fab
from kiro_crew.dashboard.session_control_parts import session_tree as sct

CREATOR, CREATOR_SID = "chat-c", "sid-c"
WORKER, WORKER_SID = "chat-w", "sid-w"
ADOPTER, ADOPTER_SID = "chat-x", "sid-x"
#: The per-unit spawn cap these cases run under. Every reader takes
#: ``session_tree.SPAWNED_PER_UNIT_CAP`` at call time, so a small one drives the same
#: windows as the real 1024 with a few dozen session logs instead of a thousand or two,
#: each of which costs a file create and an fsync (minutes on a Windows runner).
SPAWNED_PER_UNIT_CAP = 32


@pytest.fixture(autouse=True)
def _crew_log_on(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crewhome"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    _floor_monkeypatch.setattr(session_tree_mod, "SPAWNED_PER_UNIT_CAP", SPAWNED_PER_UNIT_CAP)
    _floor_monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_NoPool", (), {"submit": staticmethod(lambda *a, **k: None)}),
    )
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    stp.reset_for_tests()
    sc._tree_pending_slots.clear()
    sc._tree_pending_edges.clear()
    yield
    stp.reset_for_tests()
    emit.reset_caches()
    sc._tree_pending_slots.clear()
    sc._tree_pending_edges.clear()


def _open(sid: str, slot: str, parent: str | None = None) -> None:
    emit.on_session_opened(
        sid, agent="kirocrew", slot=slot, model="m", cwd="/w", owner="o", parent_slot=parent
    )


def _write(logless: int, ran: int = 0, *, old_logless: bool = False) -> list[str]:
    """The creator's unit: *logless* children that never ran a turn and *ran* children
    whose own log names the creator, plus the worker and the adopter. Returns the
    logless children, oldest first."""
    _open(CREATOR_SID, CREATOR)
    never = [f"chat-n{i}" for i in range(logless)]
    ran_slots = [f"chat-r{i}" for i in range(ran)]
    order = never + ran_slots if old_logless else ran_slots + never
    for child in [WORKER, *order]:
        emit.on_session_spawned(CREATOR_SID, creator_slot=CREATOR, child_slot=child)
    _open(WORKER_SID, WORKER, CREATOR)
    _open(ADOPTER_SID, ADOPTER)
    for i, child in enumerate(ran_slots):
        _open(f"sid-r{i}", child, CREATOR)
    assert_drained()
    return never


def _restart(checkpoint: bool) -> stp.SessionTreeProjection:
    """A gateway restart: the projection seeded again from disk, cold or from its
    checkpoint."""
    if checkpoint:
        stp.reset_for_tests()
        emit.reset_caches()
        stp.projection().ensure_seeded()
        assert stp.projection().flush_checkpoint() is True
    stp.reset_for_tests()
    emit.reset_caches()
    proj = stp.projection()
    proj.ensure_seeded()
    return proj


def _state(tmp_path, *slots: tuple[str, str]):
    """Live slots with mapped session ids, as the session map holds them after a boot."""
    state = _make_state(tmp_path)
    mapping: dict[str, str] = {}
    for slot, sid in slots:
        state.get_or_create_slot(slot)
        mapping[f"dashboard:{slot}"] = sid
    state.sessions._session_map.mapped_sid.side_effect = lambda key: mapping.get(key, "")
    state.sessions.provider_switch_replay_pending.side_effect = lambda key: False
    state.sessions.has_session.side_effect = lambda key: key in mapping
    return state


def _settled(monkeypatch) -> list[str]:
    """The adopt and release appends, settled as landed; returns the ops made."""
    ops: list[str] = []

    def _record(op, sid, kw):
        ops.append(op)
        kw.pop("on_settled")(True)

    monkeypatch.setattr(emit, "on_session_adopted", lambda sid, **kw: _record("adopt", sid, kw))
    monkeypatch.setattr(emit, "on_session_released", lambda sid, **kw: _record("release", sid, kw))
    return ops


def _key(state, slot: str) -> str:
    return slot_history_key(state.get_slot(slot))


def _cut_at_the_total_cap(monkeypatch) -> None:
    """The read keeps every spawn that is a child's only edge, so past the per-unit cap
    nothing load-bearing is cut there; the projection's total cap still evicts. These
    cases drive the cut through it, one past the per-unit cap's worth of spawns."""
    monkeypatch.setattr(stp, "TREE_UNIT_CAP", SPAWNED_PER_UNIT_CAP + 1)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("checkpoint", [False, True])
def test_adopt_and_release_work_after_a_restart_past_the_cap(tmp_path, monkeypatch, checkpoint):
    """Children that never ran a turn past the total cap, then a restart: adopt and
    release still work for the slots the tree holds, because only those are unknown."""
    _cut_at_the_total_cap(monkeypatch)
    never = _write(logless=SPAWNED_PER_UNIT_CAP + 6)
    reading = _restart(checkpoint).reading()
    assert reading.incomplete
    ops = _settled(monkeypatch)
    state = _state(tmp_path, (CREATOR, CREATOR_SID), (WORKER, WORKER_SID), (ADOPTER, ADOPTER_SID))
    released = asyncio.run(
        sc.release_target(state, caller_session_key=_key(state, CREATOR), target=WORKER)
    )
    assert released["previous_parent"] == CREATOR
    adopted = asyncio.run(
        sc.adopt_target(state, caller_session_key=_key(state, ADOPTER), target=WORKER)
    )
    assert adopted["parent"] == ADOPTER
    assert ops == ["release", "adopt"]
    assert reading.spawns_only
    # The newest children are still known; the oldest is the one the cap evicted.
    assert stp.creator_of(never[-1]) == CREATOR
    assert stp.creator_of(never[0]) == ""


@pytest.mark.parametrize("checkpoint", [False, True])
@pytest.mark.usefixtures("runtime_fabric_on")
def test_children_that_never_ran_keep_their_creator_past_the_per_unit_cap(
    tmp_path, monkeypatch, checkpoint
):
    """More workers than the cap dispatched in one batch, none of which has run a turn, then a
    restart: each child's spawn is the only record of its edge, so none is cut, and the
    creator still releases (and so closes, reads and stops) its oldest one."""
    never = _write(logless=SPAWNED_PER_UNIT_CAP + 76)
    reading = _restart(checkpoint).reading()
    assert not reading.incomplete
    assert [stp.creator_of(child) for child in never] == [CREATOR] * len(never)
    ops = _settled(monkeypatch)
    oldest = never[0]
    state = _state(tmp_path, (CREATOR, CREATOR_SID), (oldest, "sid-oldest"))
    released = asyncio.run(
        sc.release_target(state, caller_session_key=_key(state, CREATOR), target=oldest)
    )
    assert released["previous_parent"] == CREATOR
    assert ops == ["release"]


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("checkpoint", [False, True])
def test_a_restart_read_cut_at_the_total_cap_shows_the_over_cap_hint(monkeypatch, checkpoint):
    """One creator past the total cap, then a restart: the read is cut, and the page's
    ``lineage_over_cap`` hint shows, as it did when the projection itself evicted."""
    from kiro_crew.crew_log import session_tree as session_tree_mod

    for module in (stp, session_tree_mod):
        monkeypatch.setattr(module, "TREE_UNIT_CAP", 8)
    _write(logless=12)
    proj = _restart(checkpoint)
    assert proj.reading().spawns_only
    assert proj.over_cap is True


def test_a_slot_whose_lineage_the_cut_hides_is_still_refused(tmp_path, monkeypatch):
    _cut_at_the_total_cap(monkeypatch)
    never = _write(logless=SPAWNED_PER_UNIT_CAP + 6)
    _restart(False)
    _settled(monkeypatch)
    hidden = never[0]
    state = _state(tmp_path, (CREATOR, CREATOR_SID), (hidden, "sid-hidden"))
    with pytest.raises(sc.SessionControlError) as refused:
        asyncio.run(
            sc.release_target(state, caller_session_key=_key(state, CREATOR), target=hidden)
        )
    assert refused.value.code == "tree_not_ready"


def test_a_real_unknown_still_refuses_every_slot(tmp_path, monkeypatch):
    """A unit whose bytes faulted is not a spawn cut: nothing passes."""
    _write(logless=SPAWNED_PER_UNIT_CAP + 6)
    proj = _restart(False)
    with proj._lock:
        proj._fault_sids.add(("edge", WORKER_SID))
        proj._nodes = None
    assert not getattr(proj.reading(), "spawns_only", False)
    _settled(monkeypatch)
    state = _state(tmp_path, (CREATOR, CREATOR_SID), (WORKER, WORKER_SID))
    with pytest.raises(sc.SessionControlError) as refused:
        asyncio.run(
            sc.release_target(state, caller_session_key=_key(state, CREATOR), target=WORKER)
        )
    assert refused.value.code == "tree_not_ready"


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("checkpoint", [False, True])
def test_a_few_old_children_that_never_ran_keep_their_creator(tmp_path, checkpoint):
    """Twice the cap of children over the unit's life, the oldest five never ran: the cap drops
    spawns of children whose own log names their parent first, so nothing load-bearing
    is evicted and the reading is whole."""
    never = _write(logless=5, ran=2 * SPAWNED_PER_UNIT_CAP, old_logless=True)
    reading = _restart(checkpoint).reading()
    assert not reading.incomplete
    assert [stp.creator_of(child) for child in never] == [CREATOR] * 5
    assert stp.creator_of("chat-r0") == CREATOR


def test_a_small_unit_is_unchanged(tmp_path, monkeypatch):
    never = _write(logless=5)
    reading = _restart(False).reading()
    assert not reading.incomplete and not getattr(reading, "spawns_only", False)
    assert stp.creator_of(never[0]) == CREATOR
    ops = _settled(monkeypatch)
    state = _state(tmp_path, (CREATOR, CREATOR_SID), (WORKER, WORKER_SID))
    asyncio.run(sc.release_target(state, caller_session_key=_key(state, CREATOR), target=WORKER))
    assert ops == ["release"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_live_projection_cap_evicts_spawns_that_answer_nothing_first():
    """The projection's own total cap: children whose record names their parent lose
    their spawns before a logless child does, and only that would mark it cut."""
    from kiro_crew.crew_log.session_tree import TREE_UNIT_CAP

    proj = stp.projection()
    proj.ensure_seeded()
    creators = [(CREATOR, CREATOR_SID), ("chat-c2", "sid-c2")]
    for slot, sid in creators:
        proj.apply(OpenedRecord(sid=sid, slot=slot, created_at=1))
    proj.apply_spawned(EdgeRecord(slot="chat-n0", parent_slot=CREATOR, at=1, sid=CREATOR_SID))
    for i in range(TREE_UNIT_CAP // 2 + 1):
        child = f"chat-r{i}"
        proj.apply(OpenedRecord(sid=f"sid-r{i}", slot=child, created_at=2, parent_slot=CREATOR))
        for slot, sid in creators:
            proj.apply_spawned(EdgeRecord(slot=child, parent_slot=slot, at=2 + i, sid=sid))
    reading = proj.reading()
    assert not reading.incomplete
    assert stp.creator_of("chat-n0") == CREATOR


# ── a logless ancestor ───────────────────────────────────────────────────────

RECEIVER, TARGET, TARGET_SID = "chat-rcv", "chat-t", "sid-t"


def _whole_nodes(proj) -> dict:
    """A whole read: the projection's records and decisions, every spawn on disk."""
    from kiro_crew.crew_log.schema import KIND_SESSION
    from kiro_crew.crew_log.session_tree import fold_tree, spawned_record
    from kiro_crew.crew_log.store import _checked_crew_log_root, find_spawned_entries
    from kiro_crew.session_ledger import _store_name

    root = _checked_crew_log_root(KIND_SESSION)
    reading = proj.reading()
    spawns = []
    for rec in reading.records:
        directory = root / _store_name(rec.sid)
        if directory.is_dir():
            entries, _cut, _hit = find_spawned_entries(directory, 10**9)
            spawns += [s for e in entries if (s := spawned_record(rec.slot, rec.sid, e))]
    with proj._lock:
        edges = list(proj._edges.values())
    return fold_tree(reading.records, edges, spawns)


def _handed_to_a_child_that_never_ran(tmp_path, monkeypatch):
    """C creates a receiver that never runs, then a worker that runs, and hands the worker
    to the receiver through the real ``handoff_target``. Returns the state and result."""
    _open(CREATOR_SID, CREATOR)
    emit.on_session_spawned(CREATOR_SID, creator_slot=CREATOR, child_slot=RECEIVER)
    emit.on_session_spawned(CREATOR_SID, creator_slot=CREATOR, child_slot=TARGET)
    _open(TARGET_SID, TARGET, CREATOR)
    assert_drained()
    stp.projection().ensure_seeded()
    state = _state(tmp_path, (CREATOR, CREATOR_SID), (TARGET, TARGET_SID))
    state.get_or_create_slot(RECEIVER)
    for child in (RECEIVER, TARGET):
        state.get_slot(child)._created_by = CREATOR
    result = asyncio.run(
        sc.handoff_target(
            state, caller_session_key=_key(state, CREATOR), target=TARGET, to=RECEIVER
        )
    )
    assert_drained()
    return state, result


def test_a_worker_can_be_handed_to_a_child_that_never_ran(tmp_path, monkeypatch):
    """Settles the premise: a handoff's receiver needs no log, so a logless child can
    be a parent in the tree."""
    _state_, result = _handed_to_a_child_that_never_ran(tmp_path, monkeypatch)
    assert result["tree_moved"] is True
    assert stp.projection().nodes()[TARGET].parent_slot == RECEIVER


def test_a_chain_through_a_hidden_logless_parent_is_refused(tmp_path, monkeypatch):
    """The receiver's spawn is the one the cap cuts after a restart: the target's chain
    stops at a parent the fold holds no node for, so adopting the creator under the
    target, which the whole read refuses as a cycle, is refused."""
    state, _result = _handed_to_a_child_that_never_ran(tmp_path, monkeypatch)
    _cut_at_the_total_cap(monkeypatch)
    for i in range(SPAWNED_PER_UNIT_CAP + 6):
        emit.on_session_spawned(CREATOR_SID, creator_slot=CREATOR, child_slot=f"chat-n{i}")
    assert_drained()
    proj = _restart(False)
    from kiro_crew.crew_log.holders import is_ancestor

    assert is_ancestor(CREATOR, TARGET, _whole_nodes(proj))
    assert RECEIVER not in proj.reading().nodes
    # An unfenced caller, so only the tree decides (a fenced worker is refused
    # ``not_creator`` before the tree is read).
    state.get_slot(TARGET)._created_by = ""
    ops = _settled(monkeypatch)
    with pytest.raises(sc.SessionControlError) as refused:
        asyncio.run(sc.adopt_target(state, caller_session_key=_key(state, TARGET), target=CREATOR))
    assert refused.value.code in {"tree_not_ready", "would_cycle"}
    assert ops == []


def test_a_handoff_edge_onto_a_hidden_chain_is_not_moved(tmp_path, monkeypatch):
    """The handoff's own tree edge walks from the new parent too: handing the creator to
    the target, whose chain is hidden, moves no edge."""
    from kiro_crew.dashboard.session_control_parts.session_handoff import _move_tree_edge

    state, _result = _handed_to_a_child_that_never_ran(tmp_path, monkeypatch)
    _cut_at_the_total_cap(monkeypatch)
    for i in range(SPAWNED_PER_UNIT_CAP + 6):
        emit.on_session_spawned(CREATOR_SID, creator_slot=CREATOR, child_slot=f"chat-n{i}")
    assert_drained()
    _restart(False)
    ops = _settled(monkeypatch)
    assert asyncio.run(_move_tree_edge(state, state.get_slot(CREATOR), TARGET)) is False
    assert ops == []


# ── a spare spawn evicted, then its child's record forgotten ────────────────


def _over_the_total_cap(proj) -> None:
    """S (record names C) and X (created by S), then enough spawns of parented children
    from two creators that the projection's total cap evicts S's spawn as spare."""
    from kiro_crew.crew_log.session_tree import TREE_UNIT_CAP

    proj.apply(OpenedRecord(sid=CREATOR_SID, slot=CREATOR, created_at=1))
    proj.apply(OpenedRecord(sid="sid-s", slot="chat-s", created_at=2, parent_slot=CREATOR))
    proj.apply_spawned(EdgeRecord(slot="chat-s", parent_slot=CREATOR, at=2, sid=CREATOR_SID))
    proj.apply(OpenedRecord(sid="sid-x", slot="chat-x", created_at=3, parent_slot="chat-s"))
    proj.apply(OpenedRecord(sid="sid-c2", slot="chat-c2", created_at=1))
    for i in range(TREE_UNIT_CAP // 2 + 1):
        child = f"chat-p{i}"
        proj.apply(OpenedRecord(sid=f"sid-p{i}", slot=child, created_at=4, parent_slot=CREATOR))
        for slot, sid in ((CREATOR, CREATOR_SID), ("chat-c2", "sid-c2")):
            proj.apply_spawned(EdgeRecord(slot=child, parent_slot=slot, at=10 + i, sid=sid))


@pytest.mark.usefixtures("runtime_fabric_on")
def test_forgetting_a_child_whose_spare_spawn_was_evicted_refuses_its_chain():
    """The whole read would cite S under C from the spawn on C's log; this state dropped
    it as spare. Once S's record is forgotten, X's chain stops at S and is refused."""
    proj = stp.projection()
    proj.ensure_seeded()
    _over_the_total_cap(proj)
    assert "chat-s" not in {s.slot for s in proj._spawned.values()}
    assert not proj.reading().incomplete
    proj.forget("sid-s")
    reading = proj.reading()
    assert reading.spawns_hidden and not reading.incomplete
    assert fab.slot_tree_parent(CREATOR, "chat-x")[0] is False
    # A chain that never touches S still answers.
    assert fab.slot_tree_parent(CREATOR, "chat-p0")[0] is True


@pytest.mark.usefixtures("runtime_fabric_on")  # spare marks are the fabric's
@pytest.mark.parametrize("checkpoint", [False, True])
def test_a_spare_left_by_a_capped_seed_read_is_remembered(tmp_path, checkpoint):
    """The per-unit window at the seed drops spares too, cold or replayed from the
    checkpoint: forgetting such a child's record afterwards marks the spawns cut."""
    _write(logless=0, ran=SPAWNED_PER_UNIT_CAP + 6)
    proj = _restart(checkpoint)
    assert not proj.reading().incomplete
    proj.forget("sid-r0")
    assert proj.reading().spawns_hidden and not proj.reading().incomplete


@pytest.mark.usefixtures("runtime_fabric_on")  # spare marks are the fabric's
def test_a_capped_reconcile_marks_spares_and_cuts(tmp_path, monkeypatch):
    """A re-read of one creator unit (after a partial removal) past the total cap: a
    load-bearing eviction reads as spawns cut, and a spare one is remembered."""
    _cut_at_the_total_cap(monkeypatch)
    _write(logless=SPAWNED_PER_UNIT_CAP + 6)
    proj = stp.projection()
    proj.ensure_seeded()
    with proj._lock:
        proj._spawns_cut = False
        proj._spare_evicted = False
        proj._nodes = None
    proj._reconcile_spawned(CREATOR_SID, CREATOR, force=True)
    reading = proj.reading()
    assert reading.incomplete and reading.spawns_only
    assert getattr(proj, "_spare_evicted", False)


def test_the_total_cap_marks_the_evicted_creator_unit_suspect():
    proj = stp.projection()
    proj.ensure_seeded()
    _over_the_total_cap(proj)
    assert CREATOR_SID in proj._suspect_sids or "sid-c2" in proj._suspect_sids


# ── the per-unit window ──────────────────────────────────────────────────────


class _Spawn:
    """The two fields ``SpawnWindow`` reads off an entry."""

    def __init__(self, seq: int, child: str) -> None:
        self.seq, self.data = seq, {"child": {"slot": child}}


def _window(limit: int, parented: set, children: list[str]):
    from kiro_crew.crew_log.store_retention import SpawnWindow

    window = SpawnWindow(limit, parented)
    for seq, child in enumerate(children, start=1):
        window.add(_Spawn(seq, child))
    return window


def _held(window) -> list[str]:
    return [entry.data["child"]["slot"] for entry in window.entries()]


def test_spares_first_then_load_bearing_ones_past_the_cap_cut_nothing():
    """Spares fill the window first; load-bearing spawns that arrive later push spares
    out, never each other, while spares remain."""
    spares = [f"p{i}" for i in range(10)]
    window = _window(10, set(spares), [*spares, "b0", "b1", "b2"])
    assert not window.cut and window.hit_cap
    assert {"b0", "b1", "b2"} <= set(_held(window))


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_spare_arriving_at_a_window_of_load_bearing_spawns_is_refused():
    window = _window(3, {"p0"}, ["b0", "b1", "b2", "p0"])
    assert _held(window) == ["b0", "b1", "b2"]
    assert not window.cut and window.hit_cap


def test_a_window_that_only_drops_spares_still_reports_the_cap():
    """``hit_cap`` keeps the read from being cached, which a held set that depends on
    the parented children must never be."""
    window = _window(3, {"p0", "p1", "p2", "p3"}, ["p0", "p1", "p2", "p3"])
    assert window.hit_cap and not window.cut


def test_a_capped_unit_leaves_no_mark_after_the_seed(tmp_path):
    _write(logless=0, ran=SPAWNED_PER_UNIT_CAP + 6)
    proj = _restart(True)
    assert CREATOR_SID not in proj._marks


def test_the_held_spawns_come_back_oldest_first():
    """Pins the order: the fold sorts spawns itself, so the order is not load-bearing
    there, but every caller reads ``entries`` as oldest first."""
    window = _window(4, {"p0", "p1"}, ["p0", "b0", "p1", "b1", "b2"])
    assert [entry.seq for entry in window.entries()] == sorted(e.seq for e in window.entries())


@pytest.mark.usefixtures("runtime_fabric_on")  # spare marks are the fabric's
def test_a_record_forgotten_while_the_seed_scans_is_marked_like_a_forget(tmp_path, monkeypatch):
    """A retention removal during the cold scan drops the record at install, where
    ``forget`` had nothing to pop: the install marks it the way ``forget`` would."""
    from kiro_crew.crew_log import session_tree as tree_mod

    _write(logless=0, ran=SPAWNED_PER_UNIT_CAP + 6)
    stp.reset_for_tests()
    emit.reset_caches()
    real = tree_mod.SessionTree.reading

    def _reading(self, *args, **kwargs):
        out = real(self, *args, **kwargs)
        stp.projection().forget("sid-r0")
        return out

    monkeypatch.setattr(tree_mod.SessionTree, "reading", _reading)
    proj = stp.projection()
    proj.ensure_seeded()
    assert proj.reading().spawns_hidden and not proj.reading().incomplete


# ── one retention sweep past the cap ─────────────────────────────────────────


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("checkpoint", [False, True])
def test_one_sweep_past_the_cap_leaves_the_tree_whole_for_other_readers(checkpoint):
    """A conductor past the per-unit cap whose children all ran, a restart, then
    retention removes one old worker's unit. The tree stays whole for every reader
    but the chain check: depth, the roots gauge and the roster keep answering, and
    only the removed child's own chain is refused."""
    from kiro_crew.crew_log.otel_session_tree_roots import read_roots_with_children
    from kiro_crew.crew_log.schema import KIND_SESSION
    from kiro_crew.crew_log.store_removal import remove_unit
    from kiro_crew.dashboard.session_control_parts.session_status import _created_tree_roster

    _write(logless=0, ran=SPAWNED_PER_UNIT_CAP + 6)
    proj = _restart(checkpoint)
    assert proj._spare_evicted and not proj.reading().incomplete
    emit.reset_caches()
    remove_unit(KIND_SESSION, "sid-r0", guard=lambda path: True)
    reading = proj.reading()
    assert not reading.incomplete and reading.spawns_hidden
    assert stp.slot_depth("chat-r5") == 1
    assert read_roots_with_children() is not None
    # Another session's roster is whole.
    assert _created_tree_roster(WORKER)[1] == "readable"
    assert sc._slot_tree_parent("chat-r0")[0] is False
    assert sc._slot_tree_parent("chat-r5")[:2] == (True, CREATOR)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_capped_reconcile_that_drops_only_spares_is_remembered(tmp_path):
    """No load-bearing spawn is cut, so only the spare mark records the drop; a later
    forget of such a child then marks the spawns hidden."""
    _write(logless=0, ran=SPAWNED_PER_UNIT_CAP + 6)
    proj = stp.projection()
    proj.ensure_seeded()
    with proj._lock:
        proj._spawns_cut = proj._spare_evicted = proj._spawns_hidden = False
        proj._nodes = None
    proj._reconcile_spawned(CREATOR_SID, CREATOR, force=True)
    assert not proj.reading().incomplete
    proj.forget("sid-r0")
    reading = proj.reading()
    assert reading.spawns_hidden and not reading.incomplete
    assert sc._slot_tree_parent("chat-r0")[0] is False


# ── With the runtime fabric off: the inputs of the tests above that run with it on ──
# Each answer is a run of the merge base (7c8d101d998) on the same input: the reading's
# ``incomplete``, then ``_slot_tree_parent`` (known/parent) and ``creator_of`` per cell.
_MAIN_OFF_ANSWERS = {
    "adopt_release[False]": "incomplete=True release:chat-w=False/- adopt:chat-w=False/- creator:first=- creator:last=chat-c",
    "adopt_release[True]": "incomplete=True release:chat-w=False/- adopt:chat-w=False/- creator:first=- creator:last=chat-c",
    "capped_reconcile": "incomplete=False before=False tp:r0=True/- tp:r5=True/chat-c",
    "few_old[False]": "incomplete=True chat-n0=- chat-n1=- chat-n2=- chat-n3=- chat-n4=- tp:chat-n0=False/- tp:chat-n4=False/- tp:chat-w=False/-",
    "few_old[True]": "incomplete=True chat-n0=- chat-n1=- chat-n2=- chat-n3=- chat-n4=- tp:chat-n0=False/- tp:chat-n4=False/- tp:chat-w=False/-",
    "forgotten_child": "incomplete=True before=True tp:c+x=False/- tp:c+p0=False/- tp:x=False/- creator:s=-",
    "hidden": "incomplete=False before=False W1=rel=True/-,adopt=True/-,hand=True/- W2=rel=True/L,adopt=True/L,hand=True/L W3=rel=True/L,adopt=True/L,hand=True/L W4=rel=True/L,adopt=True/L,hand=True/L W5=rel=True/L,adopt=True/L,hand=True/L W6=rel=True/L,adopt=True/L,hand=True/L",
    "over_cap_hint[True]": "incomplete=True spawns_only=False over_cap=True w=chat-c chat-n3=- chat-n4=chat-c chat-n11=chat-c tp:chat-w=False/- tp:chat-n11=False/-",
    "one_sweep[False]": "incomplete=False before=False depth:r5=1 tp:r0=True/- tp:r5=True/chat-c tp:w=True/chat-c",
    "one_sweep[True]": "incomplete=False before=False depth:r5=1 tp:r0=True/- tp:r5=True/chat-c tp:w=True/chat-c",
}
C, CSID, W, WSID, X, XSID = CREATOR, CREATOR_SID, WORKER, WORKER_SID, ADOPTER, ADOPTER_SID
CAP = SPAWNED_PER_UNIT_CAP

WALK = len(inspect.signature(sct._slot_tree_parent).parameters) > 1


def _off_tp(slot, *walked):
    known, parent, _ = sct._slot_tree_parent(slot, *walked) if WALK else sct._slot_tree_parent(slot)
    return f"{known}/{parent or '-'}"


def _off_open(sid, slot, parent=None):
    emit.on_session_opened(
        sid, agent="kirocrew", slot=slot, model="m", cwd="/w", owner="o", parent_slot=parent
    )


def _off_write(logless, ran=0, old_logless=False):
    _off_open(CSID, C)
    never = [f"chat-n{i}" for i in range(logless)]
    ran_slots = [f"chat-r{i}" for i in range(ran)]
    for child in [W, *(never + ran_slots if old_logless else ran_slots + never)]:
        emit.on_session_spawned(CSID, creator_slot=C, child_slot=child)
    _off_open(WSID, W, C)
    _off_open(XSID, X)
    for i, child in enumerate(ran_slots):
        _off_open(f"sid-r{i}", child, C)
    assert_drained()
    return never


def _off_restart(checkpoint):
    if checkpoint:
        stp.reset_for_tests()
        emit.reset_caches()
        stp.projection().ensure_seeded()
        assert stp.projection().flush_checkpoint() is True
    stp.reset_for_tests()
    emit.reset_caches()
    proj = stp.projection()
    proj.ensure_seeded()
    return proj


def _off_out(name, proj, cells):
    got = f"incomplete={proj.reading().incomplete} " + " ".join(f"{k}={v}" for k, v in cells)
    assert got == _MAIN_OFF_ANSWERS[name], name


@pytest.mark.parametrize("checkpoint", [False, True])
def test_few_old_children_with_the_fabric_off(checkpoint, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    never = _off_write(logless=5, ran=2 * CAP, old_logless=True)
    proj = _off_restart(checkpoint)
    _off_out(
        f"few_old[{checkpoint}]",
        proj,
        [(n, stp.creator_of(n) or "-") for n in never]
        + [("tp:" + n, _off_tp(n)) for n in (never[0], never[-1], W)],
    )


@pytest.mark.parametrize("checkpoint", [False, True])
def test_adopt_release_after_restart_with_the_fabric_off(
    checkpoint, _floor_monkeypatch, monkeypatch
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _floor_monkeypatch.setattr(stp, "TREE_UNIT_CAP", CAP + 1)
    never = _off_write(logless=CAP + 6)
    proj = _off_restart(checkpoint)
    _off_out(
        f"adopt_release[{checkpoint}]",
        proj,
        [
            ("release:" + W, _off_tp(W)),
            ("adopt:" + W, _off_tp(W, X)),
            ("creator:first", stp.creator_of(never[0]) or "-"),
            ("creator:last", stp.creator_of(never[-1]) or "-"),
        ],
    )


def test_forgotten_child_with_the_fabric_off(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.crew_log.session_tree import TREE_UNIT_CAP

    proj = stp.projection()
    proj.ensure_seeded()
    proj.apply(OpenedRecord(sid=CSID, slot=C, created_at=1))
    proj.apply(OpenedRecord(sid="sid-s", slot="chat-s", created_at=2, parent_slot=C))
    proj.apply_spawned(EdgeRecord(slot="chat-s", parent_slot=C, at=2, sid=CSID))
    proj.apply(OpenedRecord(sid="sid-x", slot="chat-x", created_at=3, parent_slot="chat-s"))
    proj.apply(OpenedRecord(sid="sid-c2", slot="chat-c2", created_at=1))
    for i in range(TREE_UNIT_CAP // 2 + 1):
        child = f"chat-p{i}"
        proj.apply(OpenedRecord(sid=f"sid-p{i}", slot=child, created_at=4, parent_slot=C))
        for slot, sid in ((C, CSID), ("chat-c2", "sid-c2")):
            proj.apply_spawned(EdgeRecord(slot=child, parent_slot=slot, at=10 + i, sid=sid))
    before = proj.reading().incomplete
    proj.forget("sid-s")
    _off_out(
        "forgotten_child",
        proj,
        [
            ("before", before),
            ("tp:c+x", _off_tp(C, "chat-x")),
            ("tp:c+p0", _off_tp(C, "chat-p0")),
            ("tp:x", _off_tp("chat-x")),
            ("creator:s", stp.creator_of("chat-s") or "-"),
        ],
    )


def test_over_cap_hint_from_a_checkpoint_with_the_fabric_off(_floor_monkeypatch, monkeypatch):
    # The checkpoint restart only: its spawn totals vary from run to run on the base,
    # so the pin reads the cut and the hint, never a count. The base has no
    # ``spawns_only``; it reads as False there.
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    for module in (stp, session_tree_mod):
        _floor_monkeypatch.setattr(module, "TREE_UNIT_CAP", 8)
    never = _off_write(logless=12)
    proj = _off_restart(True)
    _off_out(
        "over_cap_hint[True]",
        proj,
        [("spawns_only", getattr(proj.reading(), "spawns_only", False))]
        + [("over_cap", proj.over_cap), ("w", stp.creator_of(W) or "-")]
        + [(n, stp.creator_of(n) or "-") for n in (never[3], never[4], never[-1])]
        + [("tp:" + n, _off_tp(n)) for n in (W, never[-1])],
    )


@pytest.mark.parametrize("checkpoint", [False, True])
def test_one_sweep_with_the_fabric_off(checkpoint, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.crew_log.schema import KIND_SESSION
    from kiro_crew.crew_log.store_removal import remove_unit

    _off_write(logless=0, ran=CAP + 6)
    proj = _off_restart(checkpoint)
    before = proj.reading().incomplete
    emit.reset_caches()
    remove_unit(KIND_SESSION, "sid-r0", guard=lambda path: True)
    _off_out(
        f"one_sweep[{checkpoint}]",
        proj,
        [
            ("before", before),
            ("depth:r5", stp.slot_depth("chat-r5")),
            ("tp:r0", _off_tp("chat-r0")),
            ("tp:r5", _off_tp("chat-r5")),
            ("tp:w", _off_tp(W)),
        ],
    )


def test_capped_reconcile_with_the_fabric_off(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _off_write(logless=0, ran=CAP + 6)
    proj = stp.projection()
    proj.ensure_seeded()
    proj._reconcile_spawned(CSID, C, force=True)
    before = proj.reading().incomplete
    proj.forget("sid-r0")
    _off_out(
        "capped_reconcile",
        proj,
        [("before", before), ("tp:r0", _off_tp("chat-r0")), ("tp:r5", _off_tp("chat-r5"))],
    )


def test_hidden_with_the_fabric_off(_floor_monkeypatch, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _floor_monkeypatch.setattr(session_tree_mod, "SPAWNED_PER_UNIT_CAP", 3)
    kids = ["W1", "W2", "W3", "W4", "W5", "W6"]
    _off_open("s-l", "L")
    _off_open("s-x", "X")
    for k in kids:
        emit.on_session_spawned("s-l", creator_slot="L", child_slot=k)
    for k in kids:
        _off_open("s-" + k.lower(), k, "L")
    assert_drained()
    proj = _off_restart(False)
    before = proj.reading().incomplete
    proj.forget("s-w1")
    _off_out(
        "hidden",
        proj,
        [("before", before)]
        + [
            (f"{k}", f"rel={_off_tp(k)},adopt={_off_tp(k, 'X')},hand={_off_tp(k, 'L')}")
            for k in kids
        ],
    )
