"""Per-test resets of process-global ``kiro_crew.crew_log`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_crew_log_session_key_probe():
    """Start each test with no session-key probe registered for the crew log's carry.

    A gateway boot registers a probe bound to its own session map, and
    ``emit.reset_caches`` keeps it on purpose. An in-process gateway one test booted
    would otherwise have every later test on the worker run slot carries against that
    torn-down map.
    """

    def clear():
        module = sys.modules.get("kiro_crew.crew_log.emit_state")
        if module is not None:
            module._session_key_probe.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_crew_log_child_closers_owed():
    """Start each test with no child closer owed to any session's crew log.

    ``emit_runtime.owe_child_closer`` counts a closer per session id until the writer runs
    its release. A test that ends before that (the job still queued, the writer dropped)
    would leave the count behind, and a later test on the worker reusing the session id
    would read the child as pinned: its slot carry stands down and its superseded close
    never lands. Cleared in place: ``emit_runtime`` binds the same dict.
    """

    def clear():
        module = sys.modules.get("kiro_crew.crew_log.emit_state")
        if module is not None:
            module._child_closers_owed.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_crew_log_carriers():
    """Start each test with no crew log carrier remembered.

    ``late_writes._CARRIES`` keeps, for the process, what each (data home, slot, unit)
    carried and whether its log was read. ``emit.reset_caches`` clears it, but nothing
    calls that per test, so a later test on the worker reusing those names would find a
    carrier its own store never wrote, or skip reading a log it did write.
    """

    def clear():
        module = sys.modules.get("kiro_crew.crew_log.late_writes")
        if module is not None:
            module.clear()

    clear()
    try:
        yield
    finally:
        clear()
