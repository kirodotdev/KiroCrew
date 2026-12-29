"""Per-test reset of the restart's per-process state: the build the restart-resume records
name, the restarts held as claimed or pending, and how this start found the last exit.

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


@per_test_guard
def _forget_boot_exit_proof():
    """Start each test with the last gateway's exit not read yet.

    ``crash_dump_store.crashed_boot_id`` reads it once per process and keeps it, so
    a test whose data home holds a crash would otherwise decide for the next; the
    steps of this start's restore are kept the same way.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.crash_dump_store")
        if module is not None:
            module._boot_unclean_exit = None
            module._restore_ended.clear()

    clear()
    try:
        yield
    finally:
        clear()
