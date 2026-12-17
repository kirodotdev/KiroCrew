"""The ``session.tree.roots`` gauge after a worker's history is deleted.

A conductor that created workers with ``session_create`` holds one ``session/spawned``
per worker on its own log. When a person deletes a worker's history, the worker's crew
log units are removed (``crew_log.store.remove_unit``, which tells the session-tree
projection to forget the unit), but the conductor's spawn record stays and the fold
still places a node for the worker from it. The gauge's module says a root loses
children on ``session/forgotten``, and that a child is known only once its own
``session/opened`` is folded. These tests drive the real emitter, the real removal and
the real projection (in-process, then after a cold restart) and read the gauge's own
``read_roots_with_children``.
"""

from __future__ import annotations

import pytest
from crew_log_drain import assert_drained

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import emit
from kiro_crew.crew_log import otel_session_tree_roots as roots
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store as crew_store

CONDUCTORS = 10
WORKERS_EACH = 3
#: Conductors whose every worker history the person deletes.
CLEARED = 4


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Own data home per test, and no checkpoint write armed on the real pool."""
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


def _open(sid: str, slot: str, parent: str | None = None, depth: int = 0) -> None:
    emit.on_session_opened(
        sid,
        agent="kirocrew",
        slot=slot,
        model="m",
        cwd="/w",
        owner="o",
        parent_slot=parent,
        depth=depth,
    )


def _build_crews() -> None:
    """CONDUCTORS roots, each minting WORKERS_EACH workers that ran a first turn."""
    stp.projection().ensure_seeded()
    for c in range(CONDUCTORS):
        _open(f"s-c{c}", f"C{c}")
        for w in range(WORKERS_EACH):
            emit.on_session_spawned(f"s-c{c}", creator_slot=f"C{c}", child_slot=f"W{c}-{w}")
            _open(f"s-w{c}-{w}", f"W{c}-{w}", parent=f"C{c}", depth=1)
    assert_drained()


def _delete_histories(sids) -> None:
    """What a history delete does to each session: its crew log unit is removed."""
    # The emitter's cached handles hold each unit's lease, which the removal takes
    # sole, so they are dropped once the writer is quiet.
    assert_drained()
    emit.reset_caches()
    for sid in sids:
        status = crew_store.remove_unit(lg.KIND_SESSION, sid, guard=lambda _d: True)
        assert status == crew_store.REMOVE_REMOVED


def _worker_sids(conductor_indexes, workers=range(WORKERS_EACH)):
    return [f"s-w{c}-{w}" for c in conductor_indexes for w in workers]


def _restart() -> None:
    stp.reset_for_tests()
    emit.reset_caches()
    stp.projection().ensure_seeded()


def test_every_conductor_with_live_workers_counts():
    _build_crews()
    assert roots.read_roots_with_children() == CONDUCTORS


def test_a_conductor_whose_workers_were_all_deleted_stops_counting():
    _build_crews()
    _delete_histories(_worker_sids(range(CLEARED)))
    got = roots.read_roots_with_children()
    assert got == CONDUCTORS - CLEARED, (
        f"{CLEARED} of {CONDUCTORS} conductors had every worker's history deleted; the "
        f"roots gauge reported {got} branched roots, owed {CONDUCTORS - CLEARED}"
    )


def test_the_deleted_workers_stay_uncounted_after_a_restart():
    _build_crews()
    _delete_histories(_worker_sids(range(CLEARED)))
    _restart()
    got = roots.read_roots_with_children()
    assert got == CONDUCTORS - CLEARED, (
        f"after a cold restart the roots gauge reported {got} branched roots, owed "
        f"{CONDUCTORS - CLEARED}"
    )


def test_a_conductor_with_one_surviving_worker_still_counts():
    _build_crews()
    _delete_histories(_worker_sids(range(CONDUCTORS), workers=range(WORKERS_EACH - 1)))
    assert roots.read_roots_with_children() == CONDUCTORS


def _open_chain(workers: int) -> None:
    """C, then W1 created by C, W2 created by W1, and so on down to W<workers>."""
    stp.projection().ensure_seeded()
    _open("s-c", "C")
    creator = "C"
    for n in range(1, workers + 1):
        emit.on_session_spawned(f"s-{creator.lower()}", creator_slot=creator, child_slot=f"W{n}")
        _open(f"s-w{n}", f"W{n}", parent=creator, depth=n)
        creator = f"W{n}"
    assert_drained()


def test_a_conductor_still_counts_while_a_deleted_workers_own_worker_lives():
    # Deleting W1's history leaves W2's log hanging under C through the node C's
    # spawn record still places for W1.
    _open_chain(2)
    _delete_histories(["s-w1"])
    assert roots.read_roots_with_children() == 1


def test_a_conductor_drops_out_once_its_tree_places_no_logged_session_under_it():
    # Deleting W1's and W2's histories leaves W3's log, but nothing places W3 under C:
    # W3's own open names W2, and only the deleted logs said where W2 sat.
    _open_chain(3)
    _delete_histories(["s-w1", "s-w2"])
    assert roots.read_roots_with_children() == 0


def test_a_worker_counts_its_conductor_from_its_own_first_turn():
    stp.projection().ensure_seeded()
    _open("s-c", "C")
    emit.on_session_spawned("s-c", creator_slot="C", child_slot="W")
    assert_drained()
    assert roots.read_roots_with_children() == 0
    _open("s-w", "W", parent="C", depth=1)
    assert_drained()
    assert roots.read_roots_with_children() == 1
