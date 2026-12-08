"""The session tree's creation map is built once per tree change, not once per ask.

A Bot's ``workers`` read asks ``creator_of`` once per child it draws, and the eager
fold asks once more per worker entry. Each ask rebuilding the map walks every record
and spawn the home holds, so the read grew with the whole home's history.
"""

from __future__ import annotations

from typing import Any

import pytest
from crew_log_drain import assert_drained

from kiro_crew.crew_log import projection as crew_log

MATE = "member-dm:tide"
WORKERS = 30


class _CountingDict(dict):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.walks = 0

    def values(self):  # type: ignore[override]
        self.walks += 1
        return super().values()


@pytest.fixture
def tree(tmp_path, _floor_monkeypatch):
    from kiro_crew.crew_log import emit
    from kiro_crew.crew_log import session_tree_projection as stp

    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    _floor_monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_NoPool", (), {"submit": staticmethod(lambda *a, **k: None)}),
    )
    crew_log.forget_slot_folds()
    stp.reset_for_tests()
    try:
        emit.on_session_opened("s-mate", agent="kirocrew", slot=MATE, model="m", cwd="/w")
        for i in range(WORKERS):
            sid = f"s-w{i}"
            emit.on_session_spawned("s-mate", creator_slot=MATE, child_slot=f"w{i}")
            emit.on_session_opened(
                sid, agent="kirocrew-worker", slot=f"w{i}", model="m", cwd="/w", parent_slot=MATE
            )
            emit.on_turn_started(sid, 1, actor="crew", depth=1)
            emit.on_turn_completed(sid, 1, stop_reason="end_turn")
        assert_drained()
        proj = stp.projection()
        proj.ensure_seeded()
        assert proj.seeded_for_current_store
        yield proj
    finally:
        emit.reset_caches()
        stp.reset_for_tests()
        crew_log.forget_slot_folds()


def _count_walks(proj: Any) -> "tuple[_CountingDict, _CountingDict]":
    with proj._lock:
        proj._records = _CountingDict(proj._records)
        proj._spawned = _CountingDict(proj._spawned)
    return proj._records, proj._spawned


def test_a_workers_read_walks_the_tree_once_per_change_not_once_per_child(tree):
    crew_log.read_slot_projection(MATE, "workers")
    records, spawned = _count_walks(tree)
    for _ in range(3):
        value = crew_log.read_slot_projection(MATE, "workers").value
    assert len(value["items"]) == 12
    # One build of the creation map at most (the swap above is not a tree change, so
    # zero is the warm answer); the main build walked both once per child per read.
    assert records.walks <= 1 and spawned.walks <= 1, (records.walks, spawned.walks)


def test_creator_of_asks_after_a_tree_change_see_the_change(tree):
    from kiro_crew.crew_log import emit
    from kiro_crew.crew_log import session_tree_projection as stp

    records, spawned = _count_walks(tree)
    tree.nodes()
    assert [stp.creator_of(f"w{i}") for i in range(WORKERS)] == [MATE] * WORKERS
    assert records.walks + spawned.walks <= 2 + 2, (records.walks, spawned.walks)
    emit.on_session_spawned("s-mate", creator_slot=MATE, child_slot="w-new")
    assert_drained()
    assert stp.creator_of("w-new") == MATE
    assert "w-new" in stp.created_children(MATE)
    emit.on_session_opened("s-other", agent="kirocrew", slot="member-dm:quill", model="m", cwd="/w")
    emit.on_session_opened(
        "s-late",
        agent="kirocrew-worker",
        slot="w-late",
        model="m",
        cwd="/w",
        parent_slot="member-dm:quill",
    )
    assert_drained()
    assert stp.creator_of("w-late") == "member-dm:quill"


@pytest.mark.parametrize("change", ["retract", "forget", "store"])
def test_a_warm_map_answers_like_a_cold_build_after_each_change(
    tree, change, tmp_path, _floor_monkeypatch
):
    from kiro_crew.crew_log import emit
    from kiro_crew.crew_log import session_tree_projection as stp

    emit.on_session_opened(
        "s-late",
        agent="kirocrew-worker",
        slot="w-late",
        model="m",
        cwd="/w",
        parent_slot="member-dm:quill",
    )
    emit.on_session_spawned("s-mate", creator_slot=MATE, child_slot="w-new")
    assert_drained()
    tree.nodes()
    before = tree.created()
    assert before["w-late"][0] == "member-dm:quill" and before["w-new"][0] == MATE
    if change == "retract":
        stp.retract_unit_parent("s-late")
    elif change == "forget":
        stp.forget_unit("s-mate")
    else:
        _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "other"))
        tree.ensure_seeded()
    tree.nodes()
    warm = tree.created()
    with tree._lock:
        tree._nodes = None
    # A writer that moved the map without resetting the fold would leave the warm
    # answer equal to ``before``; the cold build is what a fresh walk says now.
    assert warm != before and warm == tree.created()
