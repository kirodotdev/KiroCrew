"""Per-test reset of the memory guard inputs: the loop watchdog's step and the memory walk.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_guard_inputs_published():
    """No test inherits the memory guard's inputs an earlier pass published.

    ``session_memory_guard._pass`` and the notifier publish them into a module value
    the loop watchdog's off-loop step reads (``session_memory_guard_hold``).
    """

    def clear():
        module = sys.modules.get("kiro_crew.session_memory_guard_hold")
        if module is not None:
            module.reset_published()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_stall_signal_carried():
    """No test's stall WARNING names the signal an earlier test's reading set.

    ``loop_watchdog.host_memory_stalled`` keeps the last signal that read a stall in a
    module value the watchdog's "host is stalling on memory" line names.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.loop_watchdog")
        if module is not None:
            module._last_stall_signal = module.DEFAULT_STALL_SIGNAL

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_unscoped_agent_carried():
    """No test's memory walk counts an agent an earlier test recorded.

    ``acp.launch`` and the knowledge pool's ``CCWorker`` record each agent they start
    without a cgroup scope in ``unscoped_agents._UNSCOPED_AGENTS``, and while one runs the
    walk keeps every level of this process's own cgroup in the agent figure. Read by
    name: the record may not be loaded.
    """

    def clear():
        getattr(sys.modules.get("kiro_crew.unscoped_agents"), "_UNSCOPED_AGENTS", {}).clear()

    clear()
    try:
        yield
    finally:
        clear()
