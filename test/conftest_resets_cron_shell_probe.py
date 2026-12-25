"""Per-test reset of what answered the last command-cron shell resolution.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_cron_shell_probe_state():
    """Start each test with no shell refusal noted on this thread or charged to a job.

    ``cron_script._SHELL_PROBE_STATE`` is thread-local, and the tests of a worker run
    on one thread, so a test that resolved a shell would otherwise leave its answer
    for the next test that reads it; ``_SHELL_REFUSAL_CHARGED`` would keep a job id's
    charge for a failure stamp a later test's frozen clock can repeat, and
    ``_FAILED_ON_REMOVED_INSTALL`` a shell's recorded probe cause for a later test's stamp.
    """

    def clear():
        module = sys.modules.get("kiro_crew.cron_script")
        state = getattr(module, "_SHELL_PROBE_STATE", None)
        if state is not None:
            state.__dict__.clear()
        for name in ("_SHELL_REFUSAL_CHARGED", "_FAILED_ON_REMOVED_INSTALL"):
            recorded = getattr(module, name, None)
            if recorded is not None:
                recorded.clear()

    clear()
    try:
        yield
    finally:
        clear()
