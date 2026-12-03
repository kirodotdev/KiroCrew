"""The test floor ends every native skill projection a test left running.

A projection a test prepares and never releases ends from its lease finalizer
whenever a later collection frees it, during some later test, and the end's prune
reads that test's data home. ``_end_skill_projections_a_test_left`` in
``conftest_resets_acp.py`` is the floor's guard for it; the conftest's seal refuses
a guard it does not bind, so these tests drive the guard itself.
"""

from __future__ import annotations

import asyncio
import gc
import queue
import sys
import threading

import native_skill_projection_helpers
import pytest
from conftest_resets_acp import _end_skill_projections_a_test_left
from native_skill_projection_helpers import _alias_is_live

from kiro_crew import testing as testing_package
from kiro_crew.acp import skill_projection as projection
from kiro_crew.acp.skill_projection_parts import native_projection
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

native_tree = native_skill_projection_helpers.native_tree
cyclic_gc_quiesced = native_skill_projection_helpers.cyclic_gc_quiesced

_ALIAS_RECLAIM = "kiro_crew.acp.skill_projection_parts.alias_reclaim"


def _prepare(agents, project) -> projection.NativeSkillProjection:
    (agents / "custom.json").write_text('{"name":"custom"}', encoding="utf-8")
    prepared = projection.prepare_native_skill_projection(project)
    assert prepared is not None
    assert prepared._lease_finalizer is not None and prepared._lease_finalizer.alive
    return prepared


def _run_teardown(guard) -> None:
    for _ in guard:
        pass


def _teardown_thread(guard) -> tuple[threading.Thread, threading.Event]:
    """The guard's teardown on a thread of its own, and an event set once it returns."""
    returned = threading.Event()

    def run() -> None:
        _run_teardown(guard)
        returned.set()

    return threading.Thread(target=run, name="guard-teardown", daemon=True), returned


def test_a_projection_the_test_left_running_is_ended_at_its_teardown(native_tree):
    _home, agents, project = native_tree
    guard = _end_skill_projections_a_test_left()
    next(guard)
    left = _prepare(agents, project)
    alias = left.agent("custom")
    assert _alias_is_live(agents, alias)

    _run_teardown(guard)

    assert left._lease_finalizer is None
    assert not _alias_is_live(agents, alias)


def test_a_projection_registered_before_the_test_is_left_alone(native_tree):
    """A wider-scoped fixture's projection outlives the test it was set up in."""
    _home, agents, project = native_tree
    earlier = _prepare(agents, project)
    guard = _end_skill_projections_a_test_left()
    next(guard)
    mine = _prepare(agents, project)

    _run_teardown(guard)

    assert mine._lease_finalizer is None
    assert earlier._lease_finalizer is not None and earlier._lease_finalizer.alive
    earlier.release()


def test_a_projection_left_in_a_reference_cycle_is_ended_at_its_teardown(
    native_tree, cyclic_gc_quiesced
):
    """Cycle garbage stays registered until a collection frees it, and automatic
    collection is off here, so only the guard can end it before a later test does."""
    _home, agents, project = native_tree
    guard = _end_skill_projections_a_test_left()
    next(guard)
    dropped = _prepare(agents, project)
    alias = dropped.agent("custom")
    late_end = dropped._lease_finalizer
    dropped.cycle = dropped  # type: ignore[attr-defined]
    del dropped

    _run_teardown(guard)

    assert not late_end.alive
    assert not _alias_is_live(agents, alias)


def test_an_end_queued_for_the_reaper_has_run_when_the_teardown_returns(native_tree):
    """A projection the test dropped ends on the reaper. The reaper is held busy here,
    so the teardown is still waiting while that end is queued, and returns once the end
    has run."""
    _home, agents, project = native_tree
    guard = _end_skill_projections_a_test_left()
    next(guard)
    dropped = _prepare(agents, project)
    alias = dropped.agent("custom")
    taken, hold = threading.Event(), threading.Event()

    def hold_the_reaper() -> None:
        taken.set()
        hold.wait(FALLBACK_TIMEOUT_SECS)

    teardown, returned = _teardown_thread(guard)
    try:
        projection._COLLECTED_ENDS.put(hold_the_reaper)
        assert taken.wait(10), "the reaper never took the held item"
        was_enabled = gc.isenabled()
        gc.disable()  # a refcount drop, so the end queues at once
        try:
            del dropped
        finally:
            if was_enabled:
                gc.enable()
        teardown.start()
        # Parked once its marker waits behind the queued end.
        wait_until(
            lambda: returned.is_set() or projection._COLLECTED_ENDS.qsize() >= 2,
            describe=lambda: "the teardown neither returned nor queued its marker",
        )
        assert not returned.is_set(), "the teardown returned before the reaper ran the end"
        assert _alias_is_live(agents, alias), "the end ran before the held item"
    finally:
        hold.set()
    teardown.join(30)
    assert returned.is_set(), "the teardown never returned"
    assert not _alias_is_live(agents, alias)


def test_a_queue_the_test_swapped_in_is_not_waited_on(monkeypatch):
    """A test that swaps the reaper's queue for a sink of its own still has it swapped
    at this teardown, while the reaper waits on the queue it read before. The teardown
    must queue a marker on neither: nothing drains the sink, and a marker on the earlier
    queue would wake the reaper into the sink for the rest of the run."""
    parked = threading.Event()
    reaper = threading.Thread(
        target=parked.wait, args=(FALLBACK_TIMEOUT_SECS,), name="stand-in-reaper", daemon=True
    )
    reaper.start()
    earlier: queue.SimpleQueue = queue.SimpleQueue()
    sink: queue.SimpleQueue = queue.SimpleQueue()
    with monkeypatch.context() as swapped:
        swapped.setattr(projection, "_COLLECTED_ENDS", earlier)
        swapped.setattr(projection, "_REAPER", reaper)
        guard = _end_skill_projections_a_test_left()
        next(guard)
        swapped.setattr(projection, "_COLLECTED_ENDS", sink)
        try:
            _run_teardown(guard)

            assert sink.empty(), "the teardown queued a marker on the test's own queue"
            assert earlier.empty(), "the teardown queued a marker that wakes the reaper"
        finally:
            parked.set()
    reaper.join(10)
    assert not reaper.is_alive()


def test_the_test_that_first_imports_the_modules_still_waits_for_the_reaper(monkeypatch):
    """Imported during the test, the reaper's module had no queue at setup, so the
    teardown waits for the reaper on the queue it holds at teardown."""
    drained: queue.SimpleQueue = queue.SimpleQueue()
    ran: list[object] = []

    def stand_in_reaper() -> None:
        marker = drained.get(timeout=FALLBACK_TIMEOUT_SECS)
        ran.append(marker)
        marker()

    reaper = threading.Thread(target=stand_in_reaper, name="stand-in-reaper", daemon=True)
    reaper.start()
    reclaim = sys.modules[_ALIAS_RECLAIM]
    with monkeypatch.context() as swapped:
        swapped.setitem(sys.modules, _ALIAS_RECLAIM, None)
        guard = _end_skill_projections_a_test_left()
        next(guard)
        swapped.setitem(sys.modules, _ALIAS_RECLAIM, reclaim)
        swapped.setattr(projection, "_COLLECTED_ENDS", drained)
        swapped.setattr(projection, "_REAPER", reaper)

        _run_teardown(guard)

    assert len(ran) == 1, "the teardown did not wait for the reaper"
    reaper.join(10)
    assert not reaper.is_alive()


def test_the_teardown_waits_until_no_end_prune_is_owed(monkeypatch):
    """An end that arrives while another end's prune runs only asks for a pass, and the
    running prune hands that pass to a new prune thread, which a look at the prune
    threads taken before it starts would miss. So the teardown waits until no end
    prune is running or asked for."""
    polled = threading.Event()

    class _Running(set):
        def __iter__(self):
            polled.set()
            return super().__iter__()

    running = _Running({("side", "agents", "home")})
    monkeypatch.setattr(projection, "_END_PRUNE_RUNNING", running)
    guard = _end_skill_projections_a_test_left()
    next(guard)
    teardown, returned = _teardown_thread(guard)
    teardown.start()
    try:
        assert polled.wait(10), "the teardown never read the end prunes owed"
        assert not returned.is_set(), "the teardown returned while an end prune was owed"
    finally:
        with projection._END_PRUNE_GUARD:
            running.clear()
    teardown.join(30)
    assert returned.is_set(), "the teardown never returned once no prune was owed"


def test_a_projection_prepared_while_the_teardown_ran_fails_the_test(native_tree, monkeypatch):
    """Work the test left going can prepare a projection after the guard ended the rest."""
    _home, agents, project = native_tree
    guard = _end_skill_projections_a_test_left()
    next(guard)
    first = _prepare(agents, project)
    late: list[projection.NativeSkillProjection] = []
    real_release = native_projection.NativeSkillProjection.release

    def release_then_prepare_another(self) -> None:
        real_release(self)
        if not late:
            late.append(_prepare(agents, project))

    monkeypatch.setattr(
        native_projection.NativeSkillProjection, "release", release_then_prepare_another
    )
    with pytest.raises(AssertionError, match="prepared while this test's teardown"):
        _run_teardown(guard)
    monkeypatch.setattr(native_projection.NativeSkillProjection, "release", real_release)

    assert first._lease_finalizer is None
    late[0].release()


def test_the_guard_never_imports_the_projection_modules(monkeypatch):
    # A None entry makes an import in this window raise instead of building a
    # second module, and the context puts the real modules back right after.
    names = ("kiro_crew.acp.skill_projection_parts.native_projection", _ALIAS_RECLAIM)
    with monkeypatch.context() as hidden:
        for name in names:
            hidden.setitem(sys.modules, name, None)
        _run_teardown(_end_skill_projections_a_test_left())
        assert all(sys.modules[name] is None for name in names)


def test_the_teardown_imports_nothing_the_test_evicted(native_tree, monkeypatch):
    """A test's own ``sys.modules`` eviction still holds at this teardown, so an import
    there would build a second copy of the module and bind it over the package's."""
    _home, agents, project = native_tree
    shared_wait = testing_package.wait
    guard = _end_skill_projections_a_test_left()
    next(guard)
    left = _prepare(agents, project)
    with monkeypatch.context() as evicted:
        evicted.delitem(sys.modules, "kiro_crew.testing.wait")
        _run_teardown(guard)
        assert "kiro_crew.testing.wait" not in sys.modules, "the teardown imported it again"
    assert testing_package.wait is shared_wait
    assert left._lease_finalizer is None


def test_a_faked_running_loop_does_not_fail_the_teardown(monkeypatch):
    """A test that fakes a running loop still has it faked at this teardown, where
    ``wait_until`` refuses to block, so the teardown waits only when a prune is owed."""
    guard = _end_skill_projections_a_test_left()
    next(guard)
    with monkeypatch.context() as faked:
        faked.setattr(asyncio, "get_running_loop", lambda: object())
        _run_teardown(guard)
