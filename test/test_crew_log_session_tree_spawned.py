"""``session/spawned``: the creating edge recorded on the CREATOR's log at mint.

A ``session_create`` child writes its own ``session/opened.parent`` only at its first
turn, because its log is keyed by an ACP session id that does not exist at mint. The
creator's log does exist at mint, so the edge is written there, and the tree folds it
when the child's own records name no parent. A restart between mint and the child's
first turn therefore keeps the child under its creator.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import shutil
from types import SimpleNamespace

import pytest
from crew_log_drain import assert_drained

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog, emit
from kiro_crew.crew_log import session_tree as stp_session_tree
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store as crew_store
from kiro_crew.crew_log.session_tree import (
    EdgeRecord,
    OpenedRecord,
    SessionTree,
    fold_tree,
    spawned_record,
)
from kiro_crew.crew_log.session_tree_projection import CHECKPOINT_NAME, SessionTreeProjection
from kiro_crew.dashboard.session_memory import lineage_parents
from kiro_crew.testing.wait import wait_until

GATEWAY = "gateway"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Own data home per test, and no checkpoint write armed on the real pool. Patched
    through ``_floor_monkeypatch`` so a test's own ``monkeypatch.undo()`` cannot lift it."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    _floor_monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_NoPool", (), {"submit": staticmethod(lambda *a, **k: None)}),
    )
    stp.reset_for_tests()
    yield
    stp.reset_for_tests()
    emit.reset_caches()


def _rec(sid: str, slot: str, created: int = 1, parent: str | None = None) -> OpenedRecord:
    return OpenedRecord(sid=sid, slot=slot, created_at=created, parent_slot=parent)


def _spawn(child: str, creator: str, sid: str, at: int = 10, seq: int = 2) -> EdgeRecord:
    return EdgeRecord(slot=child, parent_slot=creator, at=at, sid=sid, seq=seq)


def _open_creator(sid: str, slot: str) -> None:
    emit.on_session_opened(sid, agent="kirocrew", slot=slot, model="opus", cwd="/w", owner="o")


def _restart() -> SessionTreeProjection:
    """What a gateway restart leaves: no in-memory state, only the disk."""
    stp.reset_for_tests()
    emit.reset_caches()
    revived = SessionTreeProjection()
    revived.ensure_seeded()
    return revived


def _checkpoint_path():
    return crew_store.crew_log_root(lg.KIND_SESSION) / "projections" / CHECKPOINT_NAME


# ── the fold ───────────────────────────────────────────────────────────────


def test_a_spawn_gives_a_child_with_no_log_a_node_under_its_creator():
    nodes = fold_tree([_rec("s-l", "L")], spawned=[_spawn("W", "L", "s-l")])
    assert nodes["W"].parent_slot == "L"
    assert nodes["W"].cycle is False


def test_the_childs_own_opened_parent_wins_over_a_spawn():
    records = [_rec("s-l", "L"), _rec("s-m", "M"), _rec("s-w", "W", created=2, parent="M")]
    nodes = fold_tree(records, spawned=[_spawn("W", "L", "s-l")])
    assert nodes["W"].parent_slot == "M"


def test_a_childs_own_log_speaks_for_itself_over_a_spawn():
    """Once the child has a log of its own, the spawn is not consulted for it: its own
    records and any later edge decide where it hangs. A child whose log names no parent
    is a root, not refilled from the creator's long-lived spawn -- that refill is what
    would resurrect a creator edge after a move's unit is evicted."""
    records = [_rec("s-l", "L"), _rec("s-w", "W", created=2)]
    nodes = fold_tree(records, spawned=[_spawn("W", "L", "s-l")])
    assert nodes["W"].parent_slot is None


def test_a_released_child_does_not_snap_back_under_its_creator_after_eviction():
    """The regression trusted_creator refuses: a long-lived spawn in the creator's log
    outlives the unit that recorded the move. The child's own records and its release
    edge decide where it hangs; the spawn is not consulted for a child that has a log,
    so retention removing an EARLIER unit does not let the creator's spawn re-establish
    the old edge over the surviving release."""
    spawned = [_spawn("W", "L", "s-l")]
    # L created W (spawn on L's log). W ran (first unit s-w0, parent L), then was
    # released -- the release rides on a later unit s-w1.
    records_before = [
        _rec("s-l", "L"),
        _rec("s-w0", "W", created=2, parent="L"),
        _rec("s-w1", "W", created=3),
    ]
    edges = [EdgeRecord("W", None, at=50, sid="s-w1", seq=3)]
    released = fold_tree(records_before, edges, spawned)
    assert released["W"].parent_slot is None
    # Retention removes W's first unit s-w0; the release-bearing unit s-w1 survives, so W
    # still has a log and the release still stands. W must NOT snap back under L.
    records_after = [_rec("s-l", "L"), _rec("s-w1", "W", created=3)]
    after = fold_tree(records_after, edges, spawned)
    assert after["W"].parent_slot is None


def test_an_adopted_child_does_not_snap_back_under_its_creator_after_eviction():
    """Same shape for a takeover: once W's first unit is evicted, L's spawn must not
    re-establish L as W's parent over the surviving adopt edge to B."""
    spawned = [_spawn("W", "L", "s-l")]
    records_before = [
        _rec("s-l", "L"),
        _rec("s-b", "B"),
        _rec("s-w0", "W", created=2, parent="L"),
        _rec("s-w1", "W", created=3),
    ]
    edges = [EdgeRecord("W", "B", at=50, sid="s-w1", seq=3)]
    adopted = fold_tree(records_before, edges, spawned)
    assert adopted["W"].parent_slot == "B"
    # W's first unit is evicted; the adopt-bearing unit s-w1 and B's unit remain. W must
    # hang under B, never back under L.
    records_after = [_rec("s-l", "L"), _rec("s-b", "B"), _rec("s-w1", "W", created=3)]
    after = fold_tree(records_after, edges, spawned)
    assert after["W"].parent_slot == "B"


def test_adoption_and_release_still_win_over_a_spawn():
    records = [_rec("s-l", "L"), _rec("s-d", "D"), _rec("s-w", "W", created=2)]
    spawned = [_spawn("W", "L", "s-l")]
    adopted = fold_tree(records, [EdgeRecord("W", "D", at=50, sid="s-w", seq=3)], spawned)
    assert adopted["W"].parent_slot == "D"
    released = fold_tree(records, [EdgeRecord("W", None, at=50, sid="s-w", seq=3)], spawned)
    assert released["W"].parent_slot is None


def test_a_spawn_whose_creator_has_no_log_is_not_folded():
    nodes = fold_tree([_rec("s-x", "X")], spawned=[_spawn("W", "L", "s-l")])
    assert "W" not in nodes


def test_the_creator_comes_from_the_unit_never_from_the_entry():
    entry = lg.Entry.from_dict(
        {
            "seq": 4,
            "time": 9,
            "type": "session/spawned",
            "src": GATEWAY,
            "data": {"child": {"slot": "W"}, "parent": {"slot": "FORGED"}},
        }
    )
    spawn = spawned_record("L", "s-l", entry)
    assert spawn == EdgeRecord(slot="W", parent_slot="L", at=9, sid="s-l", seq=4)
    assert spawned_record("W", "s-w", entry) is None  # a child naming itself


# ── the emitter and the restart ────────────────────────────────────────────


def test_mint_then_restart_with_no_child_first_turn_still_nests_the_child():
    """Mint, restart before the child's first turn, cold seed: the child still nests."""
    _open_creator("s-l", "L")
    emit.on_session_spawned("s-l", creator_slot="L", child_slot="W")
    assert_drained()
    # In process the fold already has it, from the emitter's own apply.
    assert stp.projection().nodes()["W"].parent_slot == "L"

    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    entries, cut, hit_cap = crew_store.find_spawned_entries(directory, 10)
    assert entries[0].data == {"child": {"slot": "W"}} and cut is False and hit_cap is False
    # No unit was ever written for the child.
    assert crew_store.unit_dir_for(lg.KIND_SESSION, "s-w") is None or not (
        crew_store.unit_dir_for(lg.KIND_SESSION, "s-w").exists()
    )

    revived = _restart()
    assert revived.nodes()["W"].parent_slot == "L"

    # The join the sidebar reads: the restored child row has NO mint witness, yet it
    # still nests under the live creator row, from the folded node.
    rows = [
        {"key": "L"},
        {"key": "W", "lineage_minted": False, "created_by": "L"},
    ]
    parents = lineage_parents(rows, revived.nodes())
    assert parents["W"] == {"slot": "L", "key": "L"}


def test_spawned_creator_resolves_a_logless_child_but_not_once_it_has_a_log():
    """The open-time fallback: spawned_creator names the creator for a child with no log
    of its own, and declines once the child opens one (its own records then decide)."""
    _open_creator("s-l", "L")
    emit.on_session_spawned("s-l", creator_slot="L", child_slot="W")
    assert_drained()
    proj = stp.projection()
    # Child W has no log yet -> the trusted spawn names its creator.
    assert proj.spawned_creator("W") == "L"
    # A creator with no log of its own cannot be cited this way.
    assert proj.spawned_creator("unknown-child") == ""
    # Once the child opens its own log, its own records decide and the spawn is skipped.
    _open_creator("s-w", "W")
    assert_drained()
    assert stp.projection().spawned_creator("W") == ""


def test_a_childs_first_turn_after_a_restart_cites_the_creator_from_the_spawn():
    """The scenario this PR exists for, end to end: mint, restart before the child's
    first turn, then that first turn runs. It has no predecessor log, so the parent is
    resolved from the trusted session/spawned record and written on the child's OWN
    session/opened -- so the edge now lives in the child's log and outlives the
    creator's spawn being dropped."""
    _open_creator("s-l", "L")
    emit.on_session_spawned("s-l", creator_slot="L", child_slot="W")
    assert_drained()

    revived = _restart()
    # The child's first turn runs post-restart: no predecessor log (head_sid == "").
    # The open path resolves the parent from the spawn and writes it on the child.
    resolved = revived.spawned_creator("W")
    assert resolved == "L"
    emit.on_session_opened(
        "s-w", agent="kirocrew", slot="W", model="opus", cwd="/w", owner="o", parent_slot=resolved
    )
    assert_drained()
    assert stp.projection().nodes()["W"].parent_slot == "L"

    # The edge now lives in the child's own log: dropping the creator's spawn leaves it.
    stp.projection().forget("s-l")
    assert stp.projection().nodes()["W"].parent_slot == "L"


@pytest.mark.parametrize("driver", ["recent", "open"])
def test_a_boot_restore_keeps_only_the_creator_the_spawn_records(tmp_path, monkeypatch, driver):
    """A restarted gateway restores tabs before anything else has folded the crew
    log; the restore folds it first, so the creator a line names is kept when the
    spawn records it and refused when nothing does."""
    from chat_test_helpers import _make_state

    from kiro_crew.config.paths import config_dir
    from kiro_crew.dashboard.chat import restore_open_slots, restore_recent_sessions
    from kiro_crew.dashboard.session_control import UNVERIFIED_CREATOR

    _open_creator("s-l", "chat-l")
    emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot="chat-w")
    assert_drained()
    stp.reset_for_tests()
    emit.reset_caches()
    assert stp.projection().seeded is False

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    history = tmp_path / "history"
    history.mkdir()
    for slot in ("chat-w", "chat-x"):
        (history / f"dashboard_{slot}.jsonl").write_text(
            json.dumps({"_type": "metadata", "title": slot, "created_by": "chat-l"})
            + "\n"
            + json.dumps({"role": "user", "content": "task"})
            + "\n",
            encoding="utf-8",
        )
    (config_dir() / "open_slots.json").write_text(
        json.dumps({"keys": ["chat-w", "chat-x"], "ts": 0.0}), encoding="utf-8"
    )
    state = _make_state(history)

    restore = restore_recent_sessions if driver == "recent" else restore_open_slots
    kwargs = {"window_minutes": 60} if driver == "recent" else {}
    assert restore(state, **kwargs) == 2
    assert state._slots["chat-w"]._created_by == "chat-l"
    assert state._slots["chat-x"]._created_by == UNVERIFIED_CREATOR


def test_a_restore_fence_lifts_when_the_tree_learns_the_creator_later(tmp_path, monkeypatch):
    """A restore that runs before the tree holds the creation record fences the worker.
    When the record arrives later in the same process, the next tree push lifts the
    fence for the creator the record names, and only for that one."""
    from chat_test_helpers import _make_state

    from kiro_crew.config.paths import config_dir
    from kiro_crew.dashboard.chat import restore_open_slots
    from kiro_crew.dashboard.handlers.crew_log import CrewLogPublisher
    from kiro_crew.dashboard.session_control import UNVERIFIED_CREATOR

    _open_creator("s-l", "chat-l")
    _open_creator("s-z", "chat-z")
    assert_drained()
    stp.reset_for_tests()
    emit.reset_caches()

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    history = tmp_path / "history"
    history.mkdir()
    for slot in ("chat-w", "chat-x", "chat-y"):
        (history / f"dashboard_{slot}.jsonl").write_text(
            json.dumps({"_type": "metadata", "title": slot, "created_by": "chat-l"})
            + "\n"
            + json.dumps({"role": "user", "content": "task"})
            + "\n",
            encoding="utf-8",
        )
    (config_dir() / "open_slots.json").write_text(
        json.dumps({"keys": ["chat-w", "chat-x", "chat-y"], "ts": 0.0}), encoding="utf-8"
    )
    state = _make_state(history)
    assert restore_open_slots(state) == 3
    for slot in ("chat-w", "chat-x", "chat-y"):
        assert state._slots[slot]._created_by == UNVERIFIED_CREATOR

    # The tree learns two creation records after the restore: one confirms the claim,
    # one names another creator. chat-y gets none.
    emit.on_session_spawned("s-l", creator_slot="chat-l", child_slot="chat-w")
    emit.on_session_spawned("s-z", creator_slot="chat-z", child_slot="chat-x")
    assert_drained()
    CrewLogPublisher(state)._push_tree()

    assert state._slots["chat-w"]._created_by == "chat-l"
    assert state._slots["chat-x"]._created_by == UNVERIFIED_CREATOR
    assert state._slots["chat-y"]._created_by == UNVERIFIED_CREATOR
    assert state._slots["chat-x"]._unconfirmed_creator == "chat-l"


def test_the_spawn_survives_a_restart_through_the_checkpoint_too():
    _open_creator("s-l", "L")
    emit.on_session_spawned("s-l", creator_slot="L", child_slot="W")
    assert_drained()
    first = _restart()
    assert first.flush_checkpoint() is True
    payload = json.loads(_checkpoint_path().read_text(encoding="utf-8"))
    assert payload["spawned"] and payload["spawned"][0]["slot"] == "W"

    revived = _restart()
    assert revived.nodes()["W"].parent_slot == "L"


def test_a_cold_scan_reads_the_spawn_like_the_projection():
    _open_creator("s-l", "L")
    emit.on_session_spawned("s-l", creator_slot="L", child_slot="W")
    assert_drained()
    reading = SessionTree().reading(with_edges=True)
    assert reading.nodes["W"].parent_slot == "L"
    assert not reading.incomplete


def test_removing_the_creator_unit_drops_its_spawns():
    _open_creator("s-l", "L")
    emit.on_session_spawned("s-l", creator_slot="L", child_slot="W")
    assert_drained()
    proj = stp.projection()
    assert "W" in proj.nodes()
    proj.forget("s-l")
    assert "W" not in proj.nodes()


def test_a_creator_with_no_log_writes_nothing():
    """No ACP session for the creator: today's in-memory behavior, nothing on disk."""
    emit.on_session_spawned("s-none", creator_slot="L", child_slot="W")
    assert_drained()
    assert "W" not in stp.projection().nodes()


# ── the bound ──────────────────────────────────────────────────────────────


def _spawn_many(creator_sid: str, creator: str, children: list[str]) -> None:
    _open_creator(creator_sid, creator)
    for child in children:
        emit.on_session_spawned(creator_sid, creator_slot=creator, child_slot=child)
    assert_drained()


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_read_past_the_cap_keeps_every_spawn_that_is_a_childs_only_edge(_floor_monkeypatch):
    """Past the per-unit bound a child with no record of its own still nests, oldest
    included: its spawn is the only source of its edge, so the read keeps it, says it
    hit the cap (never cached) and is not cut."""
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 3)
    _spawn_many("s-l", "L", ["W1", "W2", "W3", "W4", "W5"])

    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    entries, cut, hit_cap = crew_store.find_spawned_entries(directory, 3)
    assert [e.data["child"]["slot"] for e in entries] == ["W1", "W2", "W3", "W4", "W5"]
    assert cut is False and hit_cap is True

    reading = SessionTree().reading(with_edges=True)
    assert reading.nodes["W1"].parent_slot == "L"
    assert reading.incomplete is False

    revived = _restart()
    assert revived.nodes()["W1"].parent_slot == "L"
    assert revived.reading().incomplete is False


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_load_bearing_spawns_a_read_holds_stop_at_the_total_cap(_floor_monkeypatch):
    """The projection keeps at most ``TREE_UNIT_CAP`` spawns, so a read holds no more
    load-bearing ones than that: past it the oldest goes and the read says it was cut."""
    _floor_monkeypatch.setattr(stp_session_tree, "TREE_UNIT_CAP", 4)
    _spawn_many("s-l", "L", ["W1", "W2", "W3", "W4", "W5", "W6"])

    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    entries, cut, hit_cap = crew_store.find_spawned_entries(directory, 3)
    assert [e.data["child"]["slot"] for e in entries] == ["W3", "W4", "W5", "W6"]
    assert cut is True and hit_cap is True


@pytest.mark.usefixtures("runtime_fabric_on")
def test_spare_spawns_stay_within_the_limit_after_many_load_bearing_ones(_floor_monkeypatch):
    """Load-bearing spawns past the limit first, then spare ones: the spare ones are still
    held to the per-unit limit, whatever the load-bearing count."""
    bearing = ["W1", "W2", "W3", "W4", "W5"]
    spare = ["P1", "P2", "P3", "P4", "P5"]
    _spawn_many("s-l", "L", bearing + spare)

    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    entries, cut, hit_cap = crew_store.find_spawned_entries(directory, 3, set(spare))
    held = [e.data["child"]["slot"] for e in entries]
    assert [slot for slot in held if slot in bearing] == bearing
    assert len([slot for slot in held if slot in spare]) <= 3
    assert cut is False and hit_cap is True


def test_a_cut_read_of_spawns_whose_children_self_record_stays_complete(
    fabric_off_and_on, _floor_monkeypatch
):
    """A creator past the per-unit bound whose children have ALL opened their own log
    naming a parent is not a cut answer the fold needs: those spawns are dead weight the
    child's own ``session/opened.parent`` wins over, so dropping them past the cap must
    leave the reading complete and keep adopt/release lineage working."""
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 3)
    children = ["W1", "W2", "W3", "W4", "W5"]
    _spawn_many("s-l", "L", children)
    # Every child then took its first turn and opened its own log, naming L as parent --
    # the ordinary life of a child once it starts, which makes its spawn redundant.
    for i, child in enumerate(children):
        emit.on_session_opened(
            f"s-{child.lower()}",
            agent="kirocrew",
            slot=child,
            model="opus",
            cwd="/w",
            owner="o",
            parent_slot="L",
            parent_sid="s-l",
        )
    assert_drained()

    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    # The held set is ALWAYS the newest ``limit`` spawns -- a pure function of the
    # creator's own log, so it caches soundly by that log's identity. ``self_parented``
    # relaxes only the cut flag: every dropped spawn here is a self-parented child, so
    # the scan is NOT cut even though it dropped two -- but hit_cap stays True, so a
    # caller still refuses to cache the scan (a child's own log can later vanish).
    kept_known, cut_when_known, hit_cap_known = crew_store.find_spawned_entries(
        directory, 3, set(children)
    )
    assert [e.data["child"]["slot"] for e in kept_known] == ["W3", "W4", "W5"]
    assert cut_when_known is False and hit_cap_known is True
    # Without that knowledge every spawn may be a child's only edge: on, the read keeps
    # them all rather than cutting one; off, as on main, it cuts and says so.
    kept_blind, cut_when_blind, hit_cap_blind = crew_store.find_spawned_entries(directory, 3)
    assert [e.data["child"]["slot"] for e in kept_blind] == (
        children if fabric_off_and_on else ["W3", "W4", "W5"]
    )
    assert cut_when_blind is not fabric_off_and_on and hit_cap_blind is True

    reading = SessionTree().reading(with_edges=True)
    assert all(reading.nodes[c].parent_slot == "L" for c in children)
    assert reading.incomplete is False
    assert "s-l" not in reading.suspect_sids

    revived = _restart()
    assert all(revived.nodes()[c].parent_slot == "L" for c in children)
    assert revived.reading().incomplete is False


def test_the_self_parented_filter_never_drops_a_spawn_from_the_held_set(_floor_monkeypatch):
    """The held set stays the newest ``limit`` spawns whatever ``self_parented`` says, so
    it is a pure function of the creator's log. If it filtered the held set by the
    children's logs instead, forgetting a child's own log would leave a scan that no
    longer carries the creator's spawn and strand the child at the top level across a
    restart. Deleting a child's log must leave the creator's spawn to re-root it."""
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 5)
    children = ["W1", "W2", "W3"]
    _spawn_many("s-l", "L", children)
    for child in children:
        emit.on_session_opened(
            f"s-{child.lower()}",
            agent="kirocrew",
            slot=child,
            model="opus",
            cwd="/w",
            owner="o",
            parent_slot="L",
            parent_sid="s-l",
        )
    assert_drained()

    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    kept_all = [e.data["child"]["slot"] for e in crew_store.find_spawned_entries(directory, 5)[0]]
    kept_filtered = [
        e.data["child"]["slot"]
        for e in crew_store.find_spawned_entries(directory, 5, set(children))[0]
    ]
    # Under cap, nothing is dropped and the held set is the same whether or not the
    # caller names the children self-parented -- the filter touches only the cut flag.
    assert kept_all == kept_filtered == children

    # While its own log stands, W2 nests from that log (its own parent edge wins).
    assert SessionTree().reading(with_edges=True).nodes["W2"].parent_slot == "L"

    # W2's own log is then removed (retention / delete). The creator's spawn for W2 must
    # survive in the held set so a fresh disk scan still roots W2 under L.
    w2_dir = crew_store.unit_dir_for(lg.KIND_SESSION, "s-w2")
    assert w2_dir is not None and w2_dir.exists()
    # Drop the live writer's cached handles first: Windows refuses to unlink a file a
    # handle still holds open, which is exactly the lease a live log handle keeps.
    emit.reset_caches()
    # Windows refuses the unlink while ANY process has the file open, and a scanner on
    # the runner can hold a freshly written log for a moment: wait for the removal.
    wait_until(
        lambda: shutil.rmtree(w2_dir) is None,
        ignoring=(PermissionError,),
        describe=lambda: sorted(p.name for p in w2_dir.iterdir()) if w2_dir.exists() else [],
    )
    rooted = SessionTree().reading(with_edges=True)
    assert rooted.nodes["W2"].parent_slot == "L"


def test_a_capped_scan_is_never_cached_even_when_self_parented_suppresses_the_cut(
    _floor_monkeypatch,
):
    """The replay must not cache a scan that hit the per-unit cap, even when every
    evicted child is self-parented and the cut flag is suppressed. If it did, removing
    one of those children's own logs later -- which leaves the creator's identity
    unchanged -- would re-serve the cached scan with that now-load-bearing spawn still
    omitted, and report the reading complete. So a capped scan leaves the unit uncached
    and the next boot re-reads it."""
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 2)
    children = ["W1", "W2", "W3"]
    _spawn_many("s-l", "L", children)
    for child in children:
        emit.on_session_opened(
            f"s-{child.lower()}",
            agent="kirocrew",
            slot=child,
            model="opus",
            cwd="/w",
            owner="o",
            parent_slot="L",
            parent_sid="s-l",
        )
    assert_drained()

    first = _restart()
    assert first.flush_checkpoint() is True
    # Every evicted spawn is self-parented, so the reading is complete (not cut) ...
    assert first.reading().incomplete is False
    # ... but the capped unit must NOT be cached: the next boot has to re-read it.
    assert "s-l" not in first._marks


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_capped_replay_is_not_cached_as_the_units_whole_answer(_floor_monkeypatch):
    """A checkpoint replay that hit the bound must read the unit again next boot."""
    _spawn_many("s-l", "L", ["W1"])
    first = _restart()
    assert first.flush_checkpoint() is True
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 1)
    for child in ["W2", "W3"]:
        emit.on_session_spawned("s-l", creator_slot="L", child_slot=child)
    assert_drained()

    stp.reset_for_tests()
    emit.reset_caches()
    revived = SessionTreeProjection()
    revived.ensure_seeded()
    assert revived.nodes()["W3"].parent_slot == "L"
    assert revived.nodes()["W2"].parent_slot == "L"
    assert revived.reading().incomplete is False
    assert "s-l" not in revived._marks


def test_eviction_past_the_cap_is_not_undone_by_the_replay_scan_cache(_floor_monkeypatch):
    """Spawns evicted while a replay installs them leave their unit uncached, so the
    next boot re-reads it rather than trusting a cache entry for a set it does not hold."""
    _spawn_many("s-a", "A", ["A1", "A2"])
    _spawn_many("s-b", "B", ["B1", "B2"])
    first = _restart()
    assert first.flush_checkpoint() is True
    # Drop the checkpoint's spawns so the replay must read them, then cap the store.
    path = _checkpoint_path()
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["spawned"] = []
    payload["marks"] = {}
    path.write_text(json.dumps(payload), encoding="utf-8")
    _floor_monkeypatch.setattr(stp, "TREE_UNIT_CAP", 3)

    stp.reset_for_tests()
    emit.reset_caches()
    revived = SessionTreeProjection()
    revived.ensure_seeded()
    assert len(revived._spawned) == 3
    held = [spawn.sid for spawn in revived._spawned.values()]
    evicted_units = {sid for sid in ("s-a", "s-b") if held.count(sid) < 2}
    assert evicted_units
    assert revived.reading().incomplete is True
    for sid in evicted_units:
        assert sid not in revived._marks


# ── session_control's call ─────────────────────────────────────────────────


def test_session_control_records_only_a_witnessed_mint(fabric_off_and_on, _floor_monkeypatch):
    from kiro_crew import fabric_session_create as fab
    from kiro_crew.dashboard import session_control as sc

    record_spawn = fab.record_spawn if fabric_off_and_on else sc._record_spawn
    calls: list[tuple] = []

    def _fake(sid, **kw):
        settled = kw.pop("on_settled")
        calls.append((sid, kw))
        settled(True)

    _floor_monkeypatch.setattr(sc.crew_log_emit, "on_session_spawned", _fake)
    minted = SimpleNamespace(key="W", _lineage_minted=True, _created_by="L", _created_by_sid="s-l")
    assert asyncio.run(record_spawn("L", minted)) is True
    assert calls == [("s-l", {"creator_slot": "L", "child_slot": "W"})]

    calls.clear()
    # Restored (no witness), or a caller that is not the minter: nothing to record.
    for caller, child in [
        ("L", SimpleNamespace(**{**vars(minted), "_lineage_minted": False})),
        ("OTHER", minted),
    ]:
        assert asyncio.run(record_spawn(caller, child)) is True
    # A minted child whose creator has no session id: nothing recorded, and on it says so.
    no_sid = SimpleNamespace(**{**vars(minted), "_created_by_sid": ""})
    assert asyncio.run(record_spawn("L", no_sid)) is not fabric_off_and_on
    assert calls == []


def test_the_create_is_answered_only_after_the_spawn_is_on_disk():
    """``_record_spawn`` returns True only once the entry is durable, so the create's
    success reply cannot outrun the edge it depends on."""
    from kiro_crew.dashboard import session_control as sc

    _open_creator("s-l", "L")
    assert_drained()
    minted = SimpleNamespace(key="W", _lineage_minted=True, _created_by="L", _created_by_sid="s-l")
    assert asyncio.run(sc._record_spawn("L", minted)) is True
    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    entries, _, _ = crew_store.find_spawned_entries(directory, 10)
    assert [e.data["child"]["slot"] for e in entries] == ["W"]

    # A creator sid with no log: nothing lands, and the reply says so.
    orphan = SimpleNamespace(
        key="X", _lineage_minted=True, _created_by="L", _created_by_sid="s-none"
    )
    assert asyncio.run(sc._record_spawn("L", orphan)) is False


def test_the_creator_log_is_a_real_unit_with_the_entry_type_registered():
    handle = CrewLog.create(lg.KIND_SESSION, "s-l", owner="o", agent="kirocrew", slot="L")
    handle.append(
        "session/opened",
        {
            "agent": "kirocrew",
            "slot": "L",
            "model": "opus",
            "cwd": "/w",
            "owner": "o",
            "resumed": False,
        },
        src=GATEWAY,
    )
    written = handle.append("session/spawned", {"child": {"slot": "W"}}, src=GATEWAY)
    assert written is not None and written.type == "session/spawned"


# ── With the runtime fabric off: main's cut read, cache rule and witnessed-mint answer ──


def test_a_cut_read_keeps_the_newest_spawns_and_says_it_was_cut_with_the_fabric_off(
    _floor_monkeypatch,
    monkeypatch,
):
    """Past the per-unit bound the NEWEST child still nests, and a seed built from the
    cut read reports itself incomplete instead of complete."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 3)
    _spawn_many("s-l", "L", ["W1", "W2", "W3", "W4", "W5"])

    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    entries, cut, hit_cap = crew_store.find_spawned_entries(directory, 3)
    assert [e.data["child"]["slot"] for e in entries] == ["W3", "W4", "W5"]
    assert cut is True and hit_cap is True

    reading = SessionTree().reading(with_edges=True)
    assert reading.nodes["W5"].parent_slot == "L"
    assert reading.incomplete is True
    assert "s-l" in reading.suspect_sids

    revived = _restart()
    assert revived.nodes()["W5"].parent_slot == "L"
    assert revived.reading().incomplete is True


def test_a_cut_read_of_spawns_whose_children_self_record_stays_complete_with_the_fabric_off(
    _floor_monkeypatch,
    monkeypatch,
):
    """A creator past the per-unit bound whose children have ALL opened their own log
    naming a parent is not a cut answer the fold needs: those spawns are dead weight the
    child's own ``session/opened.parent`` wins over, so dropping them past the cap must
    leave the reading complete and keep adopt/release lineage working."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 3)
    children = ["W1", "W2", "W3", "W4", "W5"]
    _spawn_many("s-l", "L", children)
    # Every child then took its first turn and opened its own log, naming L as parent --
    # the ordinary life of a child once it starts, which makes its spawn redundant.
    for i, child in enumerate(children):
        emit.on_session_opened(
            f"s-{child.lower()}",
            agent="kirocrew",
            slot=child,
            model="opus",
            cwd="/w",
            owner="o",
            parent_slot="L",
            parent_sid="s-l",
        )
    assert_drained()

    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    # The held set is ALWAYS the newest ``limit`` spawns -- a pure function of the
    # creator's own log, so it caches soundly by that log's identity. ``self_parented``
    # relaxes only the cut flag: every dropped spawn here is a self-parented child, so
    # the scan is NOT cut even though it dropped two -- but hit_cap stays True, so a
    # caller still refuses to cache the scan (a child's own log can later vanish).
    kept_known, cut_when_known, hit_cap_known = crew_store.find_spawned_entries(
        directory, 3, set(children)
    )
    assert [e.data["child"]["slot"] for e in kept_known] == ["W3", "W4", "W5"]
    assert cut_when_known is False and hit_cap_known is True
    # Without that knowledge the same held set reports cut -- the signal is intact for a
    # caller that cannot name self-parented children.
    kept_blind, cut_when_blind, hit_cap_blind = crew_store.find_spawned_entries(directory, 3)
    assert [e.data["child"]["slot"] for e in kept_blind] == ["W3", "W4", "W5"]
    assert cut_when_blind is True and hit_cap_blind is True

    reading = SessionTree().reading(with_edges=True)
    assert all(reading.nodes[c].parent_slot == "L" for c in children)
    assert reading.incomplete is False
    assert "s-l" not in reading.suspect_sids

    revived = _restart()
    assert all(revived.nodes()[c].parent_slot == "L" for c in children)
    assert revived.reading().incomplete is False


def test_a_cut_replay_is_not_cached_as_the_units_whole_answer_with_the_fabric_off(
    _floor_monkeypatch,
    monkeypatch,
):
    """A checkpoint replay that hit the bound must read the unit again next boot."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _spawn_many("s-l", "L", ["W1"])
    first = _restart()
    assert first.flush_checkpoint() is True
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 1)
    for child in ["W2", "W3"]:
        emit.on_session_spawned("s-l", creator_slot="L", child_slot=child)
    assert_drained()

    stp.reset_for_tests()
    emit.reset_caches()
    revived = SessionTreeProjection()
    revived.ensure_seeded()
    assert revived.nodes()["W3"].parent_slot == "L"
    assert revived.reading().incomplete is True
    assert "s-l" not in revived._marks


def test_session_control_records_only_a_witnessed_mint_with_the_fabric_off(_floor_monkeypatch):
    from kiro_crew.dashboard import session_control as sc

    calls: list[tuple] = []

    def _fake(sid, **kw):
        settled = kw.pop("on_settled")
        calls.append((sid, kw))
        settled(True)

    _floor_monkeypatch.setattr(sc.crew_log_emit, "on_session_spawned", _fake)
    minted = SimpleNamespace(key="W", _lineage_minted=True, _created_by="L", _created_by_sid="s-l")
    assert asyncio.run(sc._record_spawn("L", minted)) is True
    assert calls == [("s-l", {"creator_slot": "L", "child_slot": "W"})]

    calls.clear()
    # Restored (no witness), no creator session, or a caller that is not the minter.
    for caller, child in [
        ("L", SimpleNamespace(**{**vars(minted), "_lineage_minted": False})),
        ("L", SimpleNamespace(**{**vars(minted), "_created_by_sid": ""})),
        ("OTHER", minted),
    ]:
        assert asyncio.run(sc._record_spawn(caller, child)) is True
    assert calls == []


# What main at MAIN_BASE answered, from a run of it: ``<log> <self_parented>
# <limit>: <held, oldest first> <cut> <hit_cap>``. With the runtime fabric off the read
# holds the newest *limit* spawns of every child whatever *self_parented* says.
_MAIN_SPAWNED_READS = """
six none 0: . - -
six none 1: W6 cut hit
six none 3: W4,W5,W6 cut hit
six none 6: W1,W2,W3,W4,W5,W6 - -
six none 7: W1,W2,W3,W4,W5,W6 - -
six W1 0: . - -
six W1 1: W6 cut hit
six W1 3: W4,W5,W6 cut hit
six W1 6: W1,W2,W3,W4,W5,W6 - -
six W1 7: W1,W2,W3,W4,W5,W6 - -
six W2 0: . - -
six W2 1: W6 cut hit
six W2 3: W4,W5,W6 cut hit
six W2 6: W1,W2,W3,W4,W5,W6 - -
six W2 7: W1,W2,W3,W4,W5,W6 - -
six W5 0: . - -
six W5 1: W6 cut hit
six W5 3: W4,W5,W6 cut hit
six W5 6: W1,W2,W3,W4,W5,W6 - -
six W5 7: W1,W2,W3,W4,W5,W6 - -
six W6 0: . - -
six W6 1: W6 cut hit
six W6 3: W4,W5,W6 cut hit
six W6 6: W1,W2,W3,W4,W5,W6 - -
six W6 7: W1,W2,W3,W4,W5,W6 - -
six W2W4 0: . - -
six W2W4 1: W6 cut hit
six W2W4 3: W4,W5,W6 cut hit
six W2W4 6: W1,W2,W3,W4,W5,W6 - -
six W2W4 7: W1,W2,W3,W4,W5,W6 - -
six W1W2W3 0: . - -
six W1W2W3 1: W6 cut hit
six W1W2W3 3: W4,W5,W6 - hit
six W1W2W3 6: W1,W2,W3,W4,W5,W6 - -
six W1W2W3 7: W1,W2,W3,W4,W5,W6 - -
six W4W5W6 0: . - -
six W4W5W6 1: W6 cut hit
six W4W5W6 3: W4,W5,W6 cut hit
six W4W5W6 6: W1,W2,W3,W4,W5,W6 - -
six W4W5W6 7: W1,W2,W3,W4,W5,W6 - -
six W5W6 0: . - -
six W5W6 1: W6 cut hit
six W5W6 3: W4,W5,W6 cut hit
six W5W6 6: W1,W2,W3,W4,W5,W6 - -
six W5W6 7: W1,W2,W3,W4,W5,W6 - -
six all 0: . - -
six all 1: W6 - hit
six all 3: W4,W5,W6 - hit
six all 6: W1,W2,W3,W4,W5,W6 - -
six all 7: W1,W2,W3,W4,W5,W6 - -
six W1W3 0: . - -
six W1W3 1: W6 cut hit
six W1W3 3: W4,W5,W6 cut hit
six W1W3 6: W1,W2,W3,W4,W5,W6 - -
six W1W3 7: W1,W2,W3,W4,W5,W6 - -
two none 0: . - -
two none 1: W2 cut hit
two none 3: W1,W2 - -
two none 6: W1,W2 - -
two none 7: W1,W2 - -
two W1 0: . - -
two W1 1: W2 - hit
two W1 3: W1,W2 - -
two W1 6: W1,W2 - -
two W1 7: W1,W2 - -
two W2 0: . - -
two W2 1: W2 cut hit
two W2 3: W1,W2 - -
two W2 6: W1,W2 - -
two W2 7: W1,W2 - -
two W5 0: . - -
two W5 1: W2 cut hit
two W5 3: W1,W2 - -
two W5 6: W1,W2 - -
two W5 7: W1,W2 - -
two W6 0: . - -
two W6 1: W2 cut hit
two W6 3: W1,W2 - -
two W6 6: W1,W2 - -
two W6 7: W1,W2 - -
two W2W4 0: . - -
two W2W4 1: W2 cut hit
two W2W4 3: W1,W2 - -
two W2W4 6: W1,W2 - -
two W2W4 7: W1,W2 - -
two W1W2W3 0: . - -
two W1W2W3 1: W2 - hit
two W1W2W3 3: W1,W2 - -
two W1W2W3 6: W1,W2 - -
two W1W2W3 7: W1,W2 - -
two W4W5W6 0: . - -
two W4W5W6 1: W2 cut hit
two W4W5W6 3: W1,W2 - -
two W4W5W6 6: W1,W2 - -
two W4W5W6 7: W1,W2 - -
two W5W6 0: . - -
two W5W6 1: W2 cut hit
two W5W6 3: W1,W2 - -
two W5W6 6: W1,W2 - -
two W5W6 7: W1,W2 - -
two all 0: . - -
two all 1: W2 - hit
two all 3: W1,W2 - -
two all 6: W1,W2 - -
two all 7: W1,W2 - -
two W1W3 0: . - -
two W1W3 1: W2 - hit
two W1W3 3: W1,W2 - -
two W1W3 6: W1,W2 - -
two W1W3 7: W1,W2 - -
dup none 0: . - -
dup none 1: W4 cut hit
dup none 3: W3,W2,W4 cut hit
dup none 6: W1,W2,W1,W3,W2,W4 - -
dup none 7: W1,W2,W1,W3,W2,W4 - -
dup W1 0: . - -
dup W1 1: W4 cut hit
dup W1 3: W3,W2,W4 cut hit
dup W1 6: W1,W2,W1,W3,W2,W4 - -
dup W1 7: W1,W2,W1,W3,W2,W4 - -
dup W2 0: . - -
dup W2 1: W4 cut hit
dup W2 3: W3,W2,W4 cut hit
dup W2 6: W1,W2,W1,W3,W2,W4 - -
dup W2 7: W1,W2,W1,W3,W2,W4 - -
dup W5 0: . - -
dup W5 1: W4 cut hit
dup W5 3: W3,W2,W4 cut hit
dup W5 6: W1,W2,W1,W3,W2,W4 - -
dup W5 7: W1,W2,W1,W3,W2,W4 - -
dup W6 0: . - -
dup W6 1: W4 cut hit
dup W6 3: W3,W2,W4 cut hit
dup W6 6: W1,W2,W1,W3,W2,W4 - -
dup W6 7: W1,W2,W1,W3,W2,W4 - -
dup W2W4 0: . - -
dup W2W4 1: W4 cut hit
dup W2W4 3: W3,W2,W4 cut hit
dup W2W4 6: W1,W2,W1,W3,W2,W4 - -
dup W2W4 7: W1,W2,W1,W3,W2,W4 - -
dup W1W2W3 0: . - -
dup W1W2W3 1: W4 - hit
dup W1W2W3 3: W3,W2,W4 - hit
dup W1W2W3 6: W1,W2,W1,W3,W2,W4 - -
dup W1W2W3 7: W1,W2,W1,W3,W2,W4 - -
dup W4W5W6 0: . - -
dup W4W5W6 1: W4 cut hit
dup W4W5W6 3: W3,W2,W4 cut hit
dup W4W5W6 6: W1,W2,W1,W3,W2,W4 - -
dup W4W5W6 7: W1,W2,W1,W3,W2,W4 - -
dup W5W6 0: . - -
dup W5W6 1: W4 cut hit
dup W5W6 3: W3,W2,W4 cut hit
dup W5W6 6: W1,W2,W1,W3,W2,W4 - -
dup W5W6 7: W1,W2,W1,W3,W2,W4 - -
dup all 0: . - -
dup all 1: W4 - hit
dup all 3: W3,W2,W4 - hit
dup all 6: W1,W2,W1,W3,W2,W4 - -
dup all 7: W1,W2,W1,W3,W2,W4 - -
dup W1W3 0: . - -
dup W1W3 1: W4 cut hit
dup W1W3 3: W3,W2,W4 cut hit
dup W1W3 6: W1,W2,W1,W3,W2,W4 - -
dup W1W3 7: W1,W2,W1,W3,W2,W4 - -
"""

_SPAWN_LOGS = {
    "six": ["W1", "W2", "W3", "W4", "W5", "W6"],
    "two": ["W1", "W2"],
    "dup": ["W1", "W2", "W1", "W3", "W2", "W4"],
}
_SELF_PARENTED_SETS = {
    "none": [],
    "W1": ["W1"],
    "W2": ["W2"],
    "W5": ["W5"],
    "W6": ["W6"],
    "W2W4": ["W2", "W4"],
    "W1W2W3": ["W1", "W2", "W3"],
    "W4W5W6": ["W4", "W5", "W6"],
    "W5W6": ["W5", "W6"],
    "all": ["W1", "W2", "W3", "W4", "W5", "W6"],
    "W1W3": ["W1", "W3"],
}


def test_with_the_fabric_off_the_spawned_read_is_mains_for_every_input(monkeypatch):
    """Every log, self-parented set and limit of the table: the held spawns, ``cut``
    and ``hit_cap`` are the merge base's, a spare arriving at a full window included."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    dirs = {}
    for name, kids in _SPAWN_LOGS.items():
        _spawn_many(f"s-{name}", f"L{name}", kids)
        dirs[name] = crew_store.unit_dir_for(lg.KIND_SESSION, f"s-{name}")
    wrong = []
    for row in _MAIN_SPAWNED_READS.strip().splitlines():
        key, _, answer = row.partition(": ")
        name, sp, limit = key.split()
        entries, cut, hit_cap = crew_store.find_spawned_entries(
            dirs[name], int(limit), set(_SELF_PARENTED_SETS[sp])
        )
        held = ",".join(e.data["child"]["slot"] for e in entries) or "."
        got = f"{held} {'cut' if cut else '-'} {'hit' if hit_cap else '-'}"
        if got != answer:
            wrong.append(f"{key}: {got} != {answer}")
    assert wrong == []


# MAIN_BASE's release and adopt decisions, from a run of it: L spawns the
# children with the per-unit cap at 3, the listed ones have their own log naming L.
# ``<input> <child>: <release by L> <adoption by X>``.
_MAIN_TREE_DECISIONS = """
none W1: tree_not_ready tree_not_ready
none W2: tree_not_ready tree_not_ready
none W3: tree_not_ready tree_not_ready
none W4: tree_not_ready tree_not_ready
none W5: tree_not_ready tree_not_ready
none W6: tree_not_ready tree_not_ready
W5 W1: tree_not_ready tree_not_ready
W5 W2: tree_not_ready tree_not_ready
W5 W3: tree_not_ready tree_not_ready
W5 W4: tree_not_ready tree_not_ready
W5 W5: tree_not_ready tree_not_ready
W5 W6: tree_not_ready tree_not_ready
W4W5W6 W1: tree_not_ready tree_not_ready
W4W5W6 W2: tree_not_ready tree_not_ready
W4W5W6 W3: tree_not_ready tree_not_ready
W4W5W6 W4: tree_not_ready tree_not_ready
W4W5W6 W5: tree_not_ready tree_not_ready
W4W5W6 W6: tree_not_ready tree_not_ready
W2W4 W1: tree_not_ready tree_not_ready
W2W4 W2: tree_not_ready tree_not_ready
W2W4 W3: tree_not_ready tree_not_ready
W2W4 W4: tree_not_ready tree_not_ready
W2W4 W5: tree_not_ready tree_not_ready
W2W4 W6: tree_not_ready tree_not_ready
all W1: allowed checked
all W2: allowed checked
all W3: allowed checked
all W4: allowed checked
all W5: allowed checked
all W6: allowed checked
undercap W1: allowed checked
undercap W2: allowed checked
"""

_OWN_LOGS = {
    "none": [],
    "W5": ["W5"],
    "W4W5W6": ["W4", "W5", "W6"],
    "W2W4": ["W2", "W4"],
    "all": ["W1", "W2", "W3", "W4", "W5", "W6"],
    "undercap": [],
}


@pytest.mark.parametrize("own", list(_OWN_LOGS))
def test_with_the_fabric_off_release_and_adopt_read_the_tree_as_main(
    own, _floor_monkeypatch, monkeypatch
):
    """With the runtime fabric off any incomplete reading is "tree not known": release and
    adopt are refused ``tree_not_ready`` as on the merge base, whatever caused it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard.session_control_parts import session_tree as sct

    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 3)
    kids = ["W1", "W2"] if own == "undercap" else ["W1", "W2", "W3", "W4", "W5", "W6"]
    _open_creator("s-x", "X")
    _spawn_many("s-l", "L", kids)
    for child in _OWN_LOGS[own]:
        emit.on_session_opened(
            f"s-{child.lower()}",
            agent="kirocrew",
            slot=child,
            model="opus",
            cwd="/w",
            owner="o",
            parent_slot="L",
            parent_sid="s-l",
        )
    assert_drained()
    stp.reset_for_tests()
    emit.reset_caches()
    stp.projection().ensure_seeded()

    def decide(known: bool, parent: str) -> str:
        if not known:
            return "tree_not_ready"
        return "already_root" if not parent else ("allowed" if parent == "L" else "not_parent")

    got = []
    for child in kids:
        release = decide(*sct._slot_tree_parent(child)[:2])
        adopt = "checked" if sct._slot_tree_parent(child)[0] else "tree_not_ready"
        got.append(f"{own} {child}: {release} {adopt}")
    want = [row for row in _MAIN_TREE_DECISIONS.strip().splitlines() if row.startswith(f"{own} ")]
    assert got == want


# MAIN_BASE's answers past the projection's total spawn cap, from a run
# of it: TREE_UNIT_CAP at 3, L spawns W1..W5, the listed children have their own log
# naming L; live, and after a restart.
_MAIN_TOTAL_CAP = """
live all flags: incomplete=True over_cap=True
live all W1: creator=- release=tree_not_ready adopt=tree_not_ready
live all W2: creator=- release=tree_not_ready adopt=tree_not_ready
live all W3: creator=L release=tree_not_ready adopt=tree_not_ready
live all W4: creator=L release=tree_not_ready adopt=tree_not_ready
live all W5: creator=L release=tree_not_ready adopt=tree_not_ready
restart all flags: incomplete=True over_cap=True
restart all W1: creator=- release=tree_not_ready adopt=tree_not_ready
restart all W2: creator=- release=tree_not_ready adopt=tree_not_ready
restart all W3: creator=L release=tree_not_ready adopt=tree_not_ready
restart all W4: creator=L release=tree_not_ready adopt=tree_not_ready
restart all W5: creator=L release=tree_not_ready adopt=tree_not_ready
live none flags: incomplete=True over_cap=True
live none W1: creator=- release=tree_not_ready adopt=tree_not_ready
live none W2: creator=- release=tree_not_ready adopt=tree_not_ready
live none W3: creator=L release=tree_not_ready adopt=tree_not_ready
live none W4: creator=L release=tree_not_ready adopt=tree_not_ready
live none W5: creator=L release=tree_not_ready adopt=tree_not_ready
restart none flags: incomplete=True over_cap=True
restart none W1: creator=- release=tree_not_ready adopt=tree_not_ready
restart none W2: creator=- release=tree_not_ready adopt=tree_not_ready
restart none W3: creator=L release=tree_not_ready adopt=tree_not_ready
restart none W4: creator=L release=tree_not_ready adopt=tree_not_ready
restart none W5: creator=L release=tree_not_ready adopt=tree_not_ready
live W2W4 flags: incomplete=True over_cap=True
live W2W4 W1: creator=- release=tree_not_ready adopt=tree_not_ready
live W2W4 W2: creator=L release=tree_not_ready adopt=tree_not_ready
live W2W4 W3: creator=L release=tree_not_ready adopt=tree_not_ready
live W2W4 W4: creator=L release=tree_not_ready adopt=tree_not_ready
live W2W4 W5: creator=L release=tree_not_ready adopt=tree_not_ready
restart W2W4 flags: incomplete=True over_cap=True
restart W2W4 W1: creator=- release=tree_not_ready adopt=tree_not_ready
restart W2W4 W2: creator=L release=tree_not_ready adopt=tree_not_ready
restart W2W4 W3: creator=L release=tree_not_ready adopt=tree_not_ready
restart W2W4 W4: creator=L release=tree_not_ready adopt=tree_not_ready
restart W2W4 W5: creator=L release=tree_not_ready adopt=tree_not_ready
live W1 flags: incomplete=True over_cap=True
live W1 W1: creator=L release=tree_not_ready adopt=tree_not_ready
live W1 W2: creator=- release=tree_not_ready adopt=tree_not_ready
live W1 W3: creator=L release=tree_not_ready adopt=tree_not_ready
live W1 W4: creator=L release=tree_not_ready adopt=tree_not_ready
live W1 W5: creator=L release=tree_not_ready adopt=tree_not_ready
restart W1 flags: incomplete=True over_cap=True
restart W1 W1: creator=L release=tree_not_ready adopt=tree_not_ready
restart W1 W2: creator=- release=tree_not_ready adopt=tree_not_ready
restart W1 W3: creator=L release=tree_not_ready adopt=tree_not_ready
restart W1 W4: creator=L release=tree_not_ready adopt=tree_not_ready
restart W1 W5: creator=L release=tree_not_ready adopt=tree_not_ready
live W5 flags: incomplete=True over_cap=True
live W5 W1: creator=- release=tree_not_ready adopt=tree_not_ready
live W5 W2: creator=- release=tree_not_ready adopt=tree_not_ready
live W5 W3: creator=L release=tree_not_ready adopt=tree_not_ready
live W5 W4: creator=L release=tree_not_ready adopt=tree_not_ready
live W5 W5: creator=L release=tree_not_ready adopt=tree_not_ready
restart W5 flags: incomplete=True over_cap=True
restart W5 W1: creator=- release=tree_not_ready adopt=tree_not_ready
restart W5 W2: creator=- release=tree_not_ready adopt=tree_not_ready
restart W5 W3: creator=L release=tree_not_ready adopt=tree_not_ready
restart W5 W4: creator=L release=tree_not_ready adopt=tree_not_ready
restart W5 W5: creator=L release=tree_not_ready adopt=tree_not_ready
"""

_CAP_OWN = {
    "all": ["W1", "W2", "W3", "W4", "W5"],
    "none": [],
    "W2W4": ["W2", "W4"],
    "W1": ["W1"],
    "W5": ["W5"],
}


@pytest.mark.parametrize("mode", ["live", "restart"])
@pytest.mark.parametrize("own", list(_CAP_OWN))
def test_with_the_fabric_off_the_total_spawn_cap_evicts_as_main(
    mode, own, _floor_monkeypatch, monkeypatch
):
    """With the runtime fabric off the projection's total cap evicts the oldest spawns
    whoever their children are and marks the reading incomplete, as on the merge base:
    the flags, the creation parent and the release and adopt answers per child."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard.session_control_parts import session_tree as sct
    from kiro_crew.dashboard.session_control_parts.session_status import _creation_parent

    _floor_monkeypatch.setattr(stp, "TREE_UNIT_CAP", 3)
    kids = ["W1", "W2", "W3", "W4", "W5"]
    proj = stp.projection()
    proj.ensure_seeded()
    _open_creator("s-l", "L")
    _open_creator("s-x", "X")
    for child in kids:
        emit.on_session_spawned("s-l", creator_slot="L", child_slot=child)
        if child in _CAP_OWN[own]:
            emit.on_session_opened(
                f"s-{child.lower()}",
                agent="kirocrew",
                slot=child,
                model="opus",
                cwd="/w",
                owner="o",
                parent_slot="L",
                parent_sid="s-l",
            )
    assert_drained()
    if mode == "restart":
        stp.reset_for_tests()
        emit.reset_caches()
        proj = stp.projection()
        proj.ensure_seeded()
    reading = proj.reading()
    got = [f"{mode} {own} flags: incomplete={reading.incomplete} over_cap={proj._over_cap}"]
    for child in kids:
        known, parent, _ = sct._slot_tree_parent(child)
        release = (
            "tree_not_ready"
            if not known
            else ("already_root" if not parent else ("allowed" if parent == "L" else "not_parent"))
        )
        adopt = "checked" if sct._slot_tree_parent(child)[0] else "tree_not_ready"
        got.append(
            f"{mode} {own} {child}: creator={_creation_parent(child) or '-'} "
            f"release={release} adopt={adopt}"
        )
    want = [row for row in _MAIN_TOTAL_CAP.strip().splitlines() if row.startswith(f"{mode} {own} ")]
    assert got == want


def test_a_spawn_counts_only_from_the_creators_own_lineage():
    """A spawn names the creator's LOG: a chat on the creator's slot key whose own chain
    does not reach that log is not the creator, while a creator whose session moved on
    to a log that chains back to it still is."""
    proj = SessionTreeProjection()
    proj.apply(OpenedRecord(sid="s-l1", slot="L", created_at=1))
    proj.apply(OpenedRecord(sid="s-l2", slot="L", created_at=2, previous_sid="s-l1"))
    proj.apply_spawned(_spawn("W", "L", "s-l1"))
    assert proj.lineage("L", "s-l2") == {"s-l2", "s-l1"}
    assert proj.spawned_by_lineage("W", "L", proj.lineage("L", "s-l2"))
    # A resume of s-l2 announces no predecessor; its chain still reaches s-l1.
    proj.apply(OpenedRecord(sid="s-l2", slot="L", created_at=2))
    assert proj.lineage("L", "s-l2") == {"s-l2", "s-l1"}
    # A later chat that took L's key starts a chain of its own.
    proj.apply(OpenedRecord(sid="s-new", slot="L", created_at=3))
    assert proj.lineage("L", "s-new") == {"s-new"}
    assert not proj.spawned_by_lineage("W", "L", proj.lineage("L", "s-new"))
    assert not proj.spawned_by_lineage("W", "other", proj.lineage("L", "s-l2"))


def _withdraw(sid: str, child: str) -> None:
    """The entry ``fabric_session_create.take_back_edge`` writes."""
    emit._write(sid, "session/spawned", {"child": {"slot": child}, "withdrawn": True}, src=GATEWAY)


@pytest.mark.parametrize("held", ["log", "checkpoint"])
def test_a_withdrawn_spawn_is_gone_from_a_restarted_tree(runtime_fabric_on, held):
    """Read whole, or as the tail behind a checkpoint that still holds the spawn."""
    _open_creator("s-creator", "chat-mom")
    for child in ("chat-kept", "chat-gone"):
        emit.on_session_spawned("s-creator", creator_slot="chat-mom", child_slot=child)
    emit.flush()
    if held == "checkpoint":
        first = _restart()
        assert set(first.created()) == {"chat-kept", "chat-gone"}
        assert first.flush_checkpoint() is True
    _withdraw("s-creator", "chat-gone")
    emit.flush()

    assert set(_restart().created()) == {"chat-kept"}


def _entries_a_restart_reads(kids: int, monkeypatch) -> int:
    """Records decoded by the seed that meets one withdrawal behind a mark, for a creator
    whose log holds *kids* spawns."""
    from kiro_crew.crew_log import session_tree_projection_seed as seed

    sid, mom = f"s-creator-{kids}", f"chat-mom-{kids}"
    _open_creator(sid, mom)
    children = [f"kid-{kids}-{n}" for n in range(kids)]
    for child in children:
        emit.on_session_spawned(sid, creator_slot=mom, child_slot=child)
    emit.flush()
    # The boot after the cold one reads the unit whole and marks where it stopped.
    for _ in range(2):
        held = _restart()
        assert held.flush_checkpoint() is True
    _withdraw(sid, children[0])
    emit.flush()

    read: list[object] = []
    real = seed._until_skipped

    def counted(walk):
        for entry in real(walk):
            read.append(entry)
            yield entry

    with monkeypatch.context() as patch:
        patch.setattr(seed, "_until_skipped", counted)
        revived = _restart()
    assert {c for c, (slot, _at) in revived.created().items() if slot == mom} == set(children[1:])
    assert revived.flush_checkpoint() is True
    return len(read)


def test_a_withdrawal_costs_the_same_however_long_the_creators_log_is(
    runtime_fabric_on, monkeypatch
):
    """The seed reads on from its mark: never the creator's whole log again."""
    assert (
        _entries_a_restart_reads(5, monkeypatch) == _entries_a_restart_reads(20, monkeypatch) == 1
    )


def test_a_child_made_again_behind_its_withdrawal_is_held(runtime_fabric_on):
    _open_creator("s-creator", "chat-mom")
    emit.on_session_spawned("s-creator", creator_slot="chat-mom", child_slot="chat-again")
    emit.flush()
    for _ in range(2):
        held = _restart()
        assert held.flush_checkpoint() is True
    _withdraw("s-creator", "chat-again")
    emit._write("s-creator", "session/spawned", {"child": {"slot": "chat-again"}}, src=GATEWAY)
    emit._write("s-creator", "session/spawned", {"child": {"slot": "chat-brief"}}, src=GATEWAY)
    _withdraw("s-creator", "chat-brief")
    emit.flush()

    assert set(_restart().created()) == {"chat-again"}


def test_a_withdrawal_lands_though_the_writer_is_at_its_ceiling(runtime_fabric_on, monkeypatch):
    """An ordinary entry is refused there, and the failed child would stay in the tree."""
    from types import SimpleNamespace

    from kiro_crew import fabric_session_create as fsc
    from kiro_crew.crew_log import emit_runtime

    _open_creator("s-creator", "chat-mom")
    emit.on_session_spawned("s-creator", creator_slot="chat-mom", child_slot="chat-gone")
    emit.flush()
    child = type("Child", (SimpleNamespace,), {"__hash__": object.__hash__})(
        key="chat-gone", _created_by_sid="s-creator"
    )
    fsc._EDGE_WRITTEN.add(child)
    writer = emit_runtime._writer()
    monkeypatch.setattr(writer, "limits", dataclasses.replace(writer.limits, max_pending_count=0))
    # On a loop, as every create: an ordinary entry is buffered there, never inline.
    asyncio.run(_called(fsc.take_back_edge, child))
    emit.flush()

    assert set(_restart().created()) == set()


async def _called(call, *args) -> None:
    call(*args)


def test_a_withdrawal_frees_its_place_in_a_capped_read(runtime_fabric_on):
    from kiro_crew.crew_log.store_retention import SpawnWindow

    def entry(seq: int, child: str, **extra):
        return SimpleNamespace(seq=seq, data={"child": {"slot": child}, **extra})

    window = SpawnWindow(2, {"spare"})
    for e in (entry(1, "a"), entry(2, "spare"), entry(3, "a", withdrawn=True), entry(4, "b")):
        window.add(e)
    window.add(entry(5, "spare", withdrawn=True))
    assert [e.seq for e in window.entries()] == [4]
    assert (window.cut, window.hit_cap) == (False, False)


@pytest.mark.parametrize("failed", [2, 9])
def test_a_read_holds_no_more_withdrawals_than_spawns(runtime_fabric_on, monkeypatch, failed):
    """A creator's log holds one for every create that failed. A whole read keeps none, and
    a tail with more than the spawn cap is read whole instead of held."""
    from kiro_crew.crew_log import store_retention

    monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 4)
    _open_creator("s-creator", "chat-mom")
    for child in ("chat-kept", "chat-gone"):
        emit.on_session_spawned("s-creator", creator_slot="chat-mom", child_slot=child)
    emit.flush()
    for _ in range(2):
        assert _restart().flush_checkpoint() is True
    _withdraw("s-creator", "chat-gone")
    for n in range(failed - 1):
        _withdraw("s-creator", f"never-{n}")
    emit.flush()

    held: list[int] = []
    real = store_retention.SpawnWindow.takes_back

    def counted(self, entry):
        answer = real(self, entry)
        held.append(len(self.withdrawn))
        return answer

    monkeypatch.setattr(store_retention.SpawnWindow, "takes_back", counted)
    assert set(_restart().created()) == {"chat-kept"}
    assert max(held) == (2 if failed == 2 else 5)
    assert held[-1] == (2 if failed == 2 else 0)


def _withdrawn_during(monkeypatch, tree, owner, name: str, child: str) -> None:
    """*child*'s create fails right after *owner*.*name* has read the disk, once."""
    from kiro_crew.crew_log.spawn_eviction_fabric import withdraw_spawned

    real = getattr(owner, name)
    failed: list[str] = []

    def read_then_failed(*args, **kwargs):
        answer = real(*args, **kwargs)
        if not failed:
            failed.append(child)
            _withdraw("s-creator", child)
            emit.flush()
            withdraw_spawned("s-creator", child)
        return answer

    monkeypatch.setattr(stp, "projection", lambda: tree)
    monkeypatch.setattr(owner, name, read_then_failed)


@pytest.mark.parametrize("seeded_from", ["scan", "checkpoint"])
def test_a_create_that_fails_while_the_tree_is_seeded_leaves_no_child(
    runtime_fabric_on, monkeypatch, seeded_from
):
    from kiro_crew.crew_log.session_tree import SessionTree

    _open_creator("s-creator", "chat-mom")
    for child in ("chat-kept", "chat-gone"):
        emit.on_session_spawned("s-creator", creator_slot="chat-mom", child_slot=child)
    emit.flush()
    if seeded_from == "checkpoint":
        assert _restart().flush_checkpoint() is True
    stp.reset_for_tests()
    emit.reset_caches()
    tree = SessionTreeProjection()
    owner, name = (
        (SessionTree, "reading")
        if seeded_from == "scan"
        else (SessionTreeProjection, "_replay_tail")
    )
    _withdrawn_during(monkeypatch, tree, owner, name, "chat-gone")
    tree.ensure_seeded()

    assert set(tree.created()) == {"chat-kept"}
    assert tree._withdrawn_while_seeding == set()


def _seed_while_creates_fail(monkeypatch, failing: int, then=None) -> SessionTreeProjection:
    """A tree seeded from the log, with *failing* creates taken back once the scan has read."""
    from kiro_crew.crew_log import session_tree
    from kiro_crew.crew_log.spawn_eviction_fabric import withdraw_spawned

    _open_creator("s-creator", "chat-mom")
    emit.on_session_spawned("s-creator", creator_slot="chat-mom", child_slot="chat-kept")
    emit.flush()
    stp.reset_for_tests()
    emit.reset_caches()
    tree = SessionTreeProjection()
    scan = session_tree.SessionTree.reading

    def scan_then_fail(*args, **kwargs):
        answer = scan(*args, **kwargs)
        for n in range(failing):
            withdraw_spawned("s-creator", f"never-{n}")
        if then is not None:
            raise then
        return answer

    monkeypatch.setattr(stp, "projection", lambda: tree)
    monkeypatch.setattr(session_tree.SessionTree, "reading", scan_then_fail)
    tree.ensure_seeded()
    return tree


@pytest.mark.parametrize("failing, whole", [(2, True), (3, False), (9, False)])
def test_a_seed_notes_a_capped_number_of_failed_creates(
    runtime_fabric_on, monkeypatch, failing, whole
):
    """MUTATION-SENSITIVE: note every one and the set grows with the creates that fail during
    the scan; note the cap and say nothing and a child nobody made reads as a whole tree."""
    monkeypatch.setattr(stp, "TREE_UNIT_CAP", 3)
    sizes: list[int] = []
    install = SessionTreeProjection._install_seed_spawned_locked

    def sized(self, scanned):
        sizes.append(len(self._withdrawn_while_seeding))
        install(self, scanned)

    monkeypatch.setattr(SessionTreeProjection, "_install_seed_spawned_locked", sized)
    tree = _seed_while_creates_fail(monkeypatch, failing)

    assert sizes == [min(failing, 3)]
    assert set(tree.created()) == {"chat-kept"}
    assert (not tree.reading().incomplete, not tree.over_cap) == (whole, whole)
    assert tree._withdrawn_while_seeding == set()


def test_a_seed_that_fails_keeps_no_note_of_the_creates_that_failed(runtime_fabric_on, monkeypatch):
    """Left set, it would take a child made since out of the next seed's scan."""
    tree = _seed_while_creates_fail(monkeypatch, 2, then=OSError("the scan broke"))
    assert not tree._seeding and tree._withdrawn_while_seeding == set()


def test_a_child_made_again_while_the_tree_is_seeded_is_held(runtime_fabric_on, monkeypatch):
    from kiro_crew.crew_log import session_tree

    _open_creator("s-creator", "chat-mom")
    emit.on_session_spawned("s-creator", creator_slot="chat-mom", child_slot="chat-again")
    emit.flush()
    stp.reset_for_tests()
    emit.reset_caches()
    tree = SessionTreeProjection()
    _withdrawn_during(monkeypatch, tree, session_tree.SessionTree, "reading", "chat-again")
    failed_then = session_tree.SessionTree.reading

    def made_again(*args, **kwargs):
        answer = failed_then(*args, **kwargs)
        tree.apply_spawned(_spawn("chat-again", "chat-mom", "s-creator"))
        return answer

    monkeypatch.setattr(session_tree.SessionTree, "reading", made_again)
    tree.ensure_seeded()

    assert set(tree.created()) == {"chat-again"}


def test_a_create_that_fails_while_its_creator_is_read_again_leaves_no_child(
    runtime_fabric_on, monkeypatch
):
    _open_creator("s-creator", "chat-mom")
    for child in ("chat-kept", "chat-gone"):
        emit.on_session_spawned("s-creator", creator_slot="chat-mom", child_slot=child)
    emit.flush()
    tree = _restart()
    _withdrawn_during(monkeypatch, tree, crew_store, "find_spawned_entries", "chat-gone")
    tree._reconcile_spawned("s-creator", "chat-mom")

    assert set(tree.created()) == {"chat-kept"}
