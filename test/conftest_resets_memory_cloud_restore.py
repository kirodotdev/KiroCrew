"""Per-test reset of the first-run memory load's process state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_memory_load_in_flight():
    """Start and end every test with no memory load in flight and no boot failure kept.

    ``memory_cloud_sync.restore_live`` keeps the running load's task (``_active_load``) and
    the last activation failure (``_boot_failure``), process-wide. A load a test abandons
    with its event loop never finishes, so a later test's load on the same worker would be
    refused as already in progress.
    """

    def clear():
        module = sys.modules.get("kiro_crew.memory_cloud_sync.restore_live")
        if module is not None:
            module._active_load = None
            module._boot_failure = None

    clear()
    try:
        yield
    finally:
        clear()
