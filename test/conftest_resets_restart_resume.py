"""Per-test reset of the restart's per-process state: the build the restart-resume records
name, the chats its loop guard remembers, and the restarts held as claimed or pending.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_running_build():
    """Start each test with no build read.

    ``dashboard.restart_resume.running_build`` reads the build once per process and
    keeps it, so a test that patches the version or the checkout would otherwise get
    the build an earlier test read.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.restart_resume")
        if module is not None:
            module._running_build = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_loop_guard_resumes(_floor_monkeypatch):
    """Start each test with no chat the restart's loop guard remembers.

    ``dashboard.restart_resume._resumed_after_stop`` keeps, for the life of the
    process, each chat a boot resumed after a stop that left no user-stop mark, and
    ``_held_this_boot`` the chats that boot's take held back. One left by an earlier
    test would make the next test's stop record a chat as held that it never resumed.
    Each test gets empty ones and the undo puts the originals back. A run that never
    imported the module pays one lookup.
    """
    module = sys.modules.get("kiro_crew.dashboard.restart_resume")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_resumed_after_stop", {})
        _floor_monkeypatch.setattr(module, "_held_this_boot", [])


@per_test_guard
def _reset_restart_pending_holds(_floor_monkeypatch):
    """Start each test with no restart of the gateway claimed or pending.

    ``kiro_crew.restart_pending`` keeps every restart a test accepted until it execs or
    gives up. One left held, by a test that ended with its restart task still waiting,
    makes the next test's ``POST /api/restart`` and cutover see a restart under way,
    and its removal-lease grant refuse. Each test gets an empty table and the undo
    puts the original back. A run that never imported the module pays one lookup.
    """
    module = sys.modules.get("kiro_crew.restart_pending")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_HOLDERS", {})
