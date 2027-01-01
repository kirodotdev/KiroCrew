"""Per-test resets of what running cron turns note: their agents for the spawn gate, their
mode for the asks a mode answers, and the runs whose output pipes are still held.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_cron_turn_agents():
    """Start each test with no cron turn's agent noted.

    ``cron_turn_agents._AGENTS`` maps a cron session key to the agent its streaming
    turn is judged as, process-wide. Tests reuse keys, so a note one test left would
    judge the next test's spawn under that key by the wrong profile. A tab's report
    turn note (``_SLOT_NOTES``, by slot key) goes with it, and so does the mode a run
    registers (``cron_service.run_mode``).
    """

    def clear():
        module = sys.modules.get("kiro_crew.cron_turn_agents")
        if module is not None:
            module._AGENTS.clear()
            # By name: prove.py runs these resets on a tree whose module lacks the table.
            getattr(module, "_SLOT_NOTES", {}).clear()
        module = sys.modules.get("kiro_crew.cron_service.run_mode")
        if module is not None:
            module._RUNS.clear()
            getattr(module, "_JOBS", {}).clear()
            getattr(module, "_ROUTINES", {}).clear()
            getattr(module, "_LENT", {}).clear()
            getattr(module, "_OWN", {}).clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _drop_held_cron_output_pipes():
    """Start and end every test with no cron run's output pipes held.

    ``cron_script_procs._HELD_PIPES`` keeps the pipes of a run whose child exited while a
    process it started held them, until that process closes them. A test that ends with
    that process still running would leave its pipes there, counted against
    ``MAX_HELD_READS`` by the next test on the worker. Only the entry is dropped: its
    reader thread ends once the process closes the pipes, and closing them here would
    fail that process's next write.
    """

    def drop():
        module = sys.modules.get("kiro_crew.cron_script_procs")
        held = getattr(module, "_HELD_PIPES", None)
        if held:
            held.clear()

    drop()
    try:
        yield
    finally:
        drop()


@per_test_guard
def _forget_pending_cron_effort_restores():
    """Start and end every test with no reopened cron chat's effort restore held.

    ``cron_inject._PENDING_EFFORT_RESTORES`` keeps each shielded effort restore until it
    finishes, fails or is cancelled. A test that ends while one waits on its marker read
    would leave it there for the next test on the worker. Only the reference is dropped:
    the restore itself finishes on its own read.
    """

    def drop():
        module = sys.modules.get("kiro_crew.dashboard.cron_inject")
        held = getattr(module, "_PENDING_EFFORT_RESTORES", None)
        if held:
            held.clear()

    drop()
    try:
        yield
    finally:
        drop()
