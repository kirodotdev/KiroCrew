"""One render of a fold's state per publish, with the fabric on.

A pass that moved a state renders it to refuse one no reader can render; the folder then
publishes that same render instead of making a second one.
"""

from __future__ import annotations

import threading
from collections import Counter
from contextlib import nullcontext
from dataclasses import replace
from typing import Any

import pytest
from crew_log_fold_eager_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    WORK_SLOT,
    _isolated_home,
    _slot_log,
    _work_entry,
)

from kiro_crew.crew_log import bus, eager
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import projection_registry
from kiro_crew.projection import ProjectionRegistry
from kiro_crew.testing.wait import default_timeout


@pytest.fixture(autouse=True)
def _on(runtime_fabric_on, _floor_monkeypatch):
    """Every case runs as a gateway started with the switch on, its boards published whole."""
    bus.reset_for_tests()
    bus.set_delta_boards(())
    yield
    bus.reset_for_tests()


@pytest.fixture
def renders(monkeypatch) -> Counter:
    """How often each fold's state was rendered."""
    counts: Counter = Counter()

    def counting(name: str, real):
        def render(state: "dict[str, Any]") -> "dict[str, Any]":
            counts[name] += 1
            return real(state)

        return render

    for name, fold in list(projection_registry._FOLDS.items()):
        row = replace(fold, render=counting(name, fold.render))
        monkeypatch.setitem(projection_registry._FOLDS, name, row)
    return counts


def _create_item(log, item_id: str) -> None:
    eager.note_commit(log.id, "work/recorded", _work_entry(log, item_id), board=WORK_SLOT)
    assert eager.drain(default_timeout())


def test_a_board_is_rendered_once_for_each_publish(renders):
    published: list = []
    bus.subscribe(bus.FOLD_ADVANCED, published.append, scope="slot", key=WORK_SLOT, fold="work")
    log = _slot_log("s-board", WORK_SLOT)
    for n in range(4):
        _create_item(log, f"it-{n}")
    assert [len(event.value["items"]) for event in published] == [1, 2, 3, 4]
    assert renders["work"] == 4


def test_each_fold_of_a_session_is_rendered_once_for_each_publish(renders):
    published: Counter = Counter()
    bus.subscribe(bus.FOLD_ADVANCED, lambda event: published.update([event.fold]), scope="session")
    log = _slot_log("s-turns", "chat-1")
    for _ in range(3):
        turn = log.append("turn/completed", {"turn": 1, "stop_reason": "end_turn"}, src="gateway")
        eager.note_commit(log.id, turn.type, turn.seq)
        assert eager.drain(default_timeout())
    assert published["status"] == 3
    assert {name: renders[name] for name in published} == dict(published)


def test_a_reader_during_the_publish_gets_a_render_of_its_own():
    """Whoever takes a value may change it, so no two readers share one."""
    pairs: list = []

    def read(event) -> None:
        pairs.append((event.value, crew_log.read_slot_projection(WORK_SLOT, "work").value))

    bus.subscribe(bus.FOLD_ADVANCED, read, scope="slot", key=WORK_SLOT, fold="work")
    log = _slot_log("s-read", WORK_SLOT)
    for n in range(3):
        _create_item(log, f"it-{n}")
    assert len(pairs) == 3
    for published, mine in pairs:
        assert published == mine
        assert published is not mine and published["items"] is not mine["items"]


# The kernel's pass


class _Total:
    """A fold that sums ``n``; a total below zero cannot be rendered."""

    key = "total"
    state_version = 1

    def init(self) -> dict:
        return {"n": 0}

    def apply(self, state: dict, event: dict) -> dict:
        return self.apply_owned(dict(state), event)

    def apply_owned(self, state: dict, event: dict) -> dict:
        state["n"] += event["n"]
        return state

    def view(self, state: dict) -> dict:
        if state["n"] < 0:
            raise ValueError("a total below zero")
        return {"total": state["n"]}


@pytest.fixture
def totals() -> ProjectionRegistry:
    registry = ProjectionRegistry()
    registry.register(_Total())
    registry.prime("s", [{"seq": 1, "n": 1}])
    return registry


def _state(registry: ProjectionRegistry) -> Any:
    return registry.cells("s")["total"][0]


@pytest.mark.parametrize("publishing", [True, False])
def test_a_state_no_reader_can_render_still_refuses_the_pass(totals, publishing):
    from kiro_crew.projection.checked_view_fabric import one_render

    with one_render() if publishing else nullcontext():
        with pytest.raises(ValueError):
            totals.drive_tail("s", [{"seq": 2, "n": -5}])
    assert totals.cells("s") == {"total": ({"n": 1}, 1)}


def test_a_render_is_kept_for_one_reader_of_that_state_on_that_thread(totals):
    from kiro_crew.projection.checked_view_fabric import one_render, take

    with one_render():
        totals.drive_tail("s", [{"seq": 2, "n": 1}])
        earlier = _state(totals)
        totals.drive_tail("s", [{"seq": 3, "n": 1}])
        newest = _state(totals)
        elsewhere: list = []
        reader = threading.Thread(target=lambda: elsewhere.append(take("total", newest)))
        reader.start()
        reader.join(default_timeout())
        assert elsewhere == [None]
        assert take("total", earlier) is None, "a newer pass leaves the earlier one's behind"
        assert take("total", dict(newest)) is None, "only the state that was rendered"
        assert take("another", newest) is None
        assert take("total", newest) == {"total": 3}
        assert take("total", newest) is None


def test_no_render_outlives_the_publish(totals):
    from kiro_crew.projection.checked_view_fabric import one_render, take

    with one_render():
        totals.drive_tail("s", [{"seq": 2, "n": 1}])
    assert take("total", _state(totals)) is None
    totals.drive_tail("s", [{"seq": 3, "n": 1}])
    assert take("total", _state(totals)) is None, "a reader's own pass keeps nothing"
