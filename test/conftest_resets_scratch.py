"""Per-test resets of process-global scratch state (``kiro_crew.agent_scratch*``).

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_unpersisted_scratch_refusals():
    """Start and end each test with no in-process scratch refusal.

    ``agent_scratch_trees._REFUSED_UNPERSISTED`` refuses, for the life of the
    process, a directory whose quarantine the tree index did not take. Tests reuse
    directory names under fresh scratch roots, so a refusal one test held would
    refuse an unmarked directory in the next.
    """

    def clear():
        # getattr: prove.py runs these guards against the tree with the fix reverted.
        held = getattr(
            sys.modules.get("kiro_crew.agent_scratch_trees"), "_REFUSED_UNPERSISTED", None
        )
        if held is not None:
            held.clear()
        # The spawn parents of live bindings: a parent one test recorded would be
        # copied into the next test's owner file under a reused key.
        parents = getattr(
            sys.modules.get("kiro_crew.agent_scratch_trees"), "_TREE_INDEX_LIVE_PARENTS", None
        )
        if parents is not None:
            parents.clear()
        # A mount admission a test left pending would be revoked or flagged by the next.
        admissions = getattr(
            sys.modules.get("kiro_crew.agent_scratch_trees"), "_MOUNT_ADMISSIONS", None
        )
        if admissions is not None:
            admissions.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_unsaveable_scratch_trees():
    """Start and end each test with no quarantined tree marked as unsaveable.

    ``agent_scratch._UNSAVEABLE`` names, for the life of the process, quarantined trees
    whose work could not be saved, so the sweep does not retry them. Tests reuse those
    names under fresh data homes, so a mark one test left would skip a tree in the next.
    """

    def clear():
        held = getattr(sys.modules.get("kiro_crew.agent_scratch"), "_UNSAVEABLE", None)
        if held is not None:
            held.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_unreadable_host_processes(_floor_monkeypatch):
    """Let no process of the host hold a test's scratch tree unasked.

    The sweep keeps a tree for a live process of this user that it cannot read
    (``agent_scratch_hidden.possible_user``). One that starts on the host during a
    test, or any outside the sandbox a run is in, would keep that test's tree.
    """
    if "kiro_crew.agent_scratch" in sys.modules:
        try:
            from kiro_crew import agent_scratch_hidden
        except ImportError:
            return  # prove.py runs these guards against the tree with the fix reverted
        _floor_monkeypatch.setattr(agent_scratch_hidden, "possible_user", lambda hidden, tree: None)
        # The earliest boot time a test read would date the next test's trees.
        _floor_monkeypatch.setattr(agent_scratch_hidden, "_booted", None)


@per_test_guard
def _fresh_update_ownership(_floor_monkeypatch):
    """Give every test its own update-ownership registry, and fail one that leaks a step.

    ``update_ownership`` keeps process-wide state that production paths a test
    drives fill; a leftover entry would make a later test in the same worker see
    a gap owner that belongs to an earlier one. The registry is REBOUND, not
    cleared: ``step()`` removes its entry from the list it joined, so a step an
    earlier test left open unwinds against its own list, and the inherited state
    is put back at teardown. A step still open when this test ends is a task it
    never finished, which would own the gap in whatever test runs next, so that
    fails the test that left it.
    """
    from kiro_crew import update_ownership

    registry: list = []
    _floor_monkeypatch.setattr(update_ownership, "_live", registry)
    _floor_monkeypatch.setattr(update_ownership, "_deferred_restart_until", None)
    _floor_monkeypatch.setattr(update_ownership, "_restart_refusal", None)
    _floor_monkeypatch.setattr(update_ownership, "_refusal_probe_clears", True)
    _floor_monkeypatch.setattr(update_ownership, "_restart_commits", 0, raising=False)
    from kiro_crew import update_restart_ready

    # The "restart to use it" note is process-wide too: one test's staged update
    # must not light the next test's status frame.
    _floor_monkeypatch.setattr(update_restart_ready, "_current", None)
    yield
    open_steps = [entry.step.label for entry in registry]
    assert not open_steps, f"the test left update steps open: {open_steps}"


@per_test_guard
def _fresh_released_sessions_warning(_floor_monkeypatch):
    """Start every test with the stranded-records warning not yet given and no tick run.

    ``released_sessions.sweep`` warns once per process about records that wait on a
    backend that is not selected, so a test that drives that warning would
    otherwise silence it for every later test on the same worker. And
    ``sweep_on_tick`` records the backend it sweeps (``released_sessions.sweeps``),
    which decides whether a KAS delete is left to the sweep, so a test that runs a
    cleanup tick would otherwise change that path for later tests.
    """
    from kiro_crew import released_sessions

    _floor_monkeypatch.setattr(released_sessions, "_stranded_warned", False)
    _floor_monkeypatch.setattr(released_sessions, "_swept_backend", None)


@per_test_guard
def _reset_stripped_quarantine_trees():
    """Start each test with no tree marked as stripped or walked, and no refused delete held.

    ``agent_scratch._STRIPPED_TREES`` and ``agent_scratch_sweep_memo._WALKED`` are keyed
    by path and hold a folder's inode and times, and ``agent_scratch_sweep_memo._REFUSED``
    holds a refused delete's retry by path. A test that rebuilds a tree at a path an
    earlier test marked could have its strip, its walk or its delete skipped.
    """

    def clear():
        memo = sys.modules.get("kiro_crew.agent_scratch_sweep_memo")
        for held in (
            getattr(sys.modules.get("kiro_crew.agent_scratch"), "_STRIPPED_TREES", None),
            getattr(memo, "_WALKED", None),
            getattr(memo, "_REFUSED", None),
        ):
            if held is not None:
                held.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_kept_tree_warnings():
    """Start each test with no kept tree's live user already named.

    ``agent_scratch._KEPT_WARNED`` silences the keep WARNING for a day per tree
    and pid. A test that sweeps a tree a live process holds would otherwise find
    the line already given by an earlier test that used the same pid.
    """

    def clear():
        held = getattr(sys.modules.get("kiro_crew.agent_scratch"), "_KEPT_WARNED", None)
        if held is not None:
            held.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_scratch_moved_notes():
    """Start and end each test with no ``[SCRATCH MOVED]`` note waiting.

    ``context_assembly.scratch_moved`` keeps, for the life of the process, the note a
    resume queued for a session key's next turn. Tests reuse session keys, so a note
    one test queued would ride the next test's prompt.
    """

    def clear():
        module = sys.modules.get("kiro_crew.context_assembly.scratch_moved")
        for name in ("_PENDING", "_BUILT"):
            held = getattr(module, name, None)
            if held is not None:
                held.clear()

    clear()
    try:
        yield
    finally:
        clear()
