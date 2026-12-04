"""Per-test resets of process-global ``kiro_crew.agent_sdk.project_hook_files`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_project_hook_files_audit():
    """Start each test with no project hook-file cap report remembered.

    ``project_hook_files._truncation_audited`` reports a cap once per folder and
    file-name list, so a report one test made would silence the next test's.
    """

    def clear():
        module = sys.modules.get("kiro_crew.agent_sdk.project_hook_files")
        if module is not None:
            module._truncation_audited.clear()

    clear()
    try:
        yield
    finally:
        clear()
