"""Per-test reset of the harness profile table and the state that hangs off it.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_harness_profiles():
    """Start and end each test with no harness profile table installed.

    ``agent_sdk.harness_profiles`` installs its table once per process (the first
    config load) and caches the fence roots it read; ``knowledge.llm_pool`` keeps the
    profile ids it warned about once. Each would carry one test's configuration into
    the next on the same worker. Only modules already imported are touched.
    """

    def clear():
        profiles = sys.modules.get("kiro_crew.agent_sdk.harness_profiles")
        if profiles is not None:
            # By name, so the process-cache ratchet sees each one reset.
            profiles._installed = None
            profiles._file_roots = None
            profiles._snapshot_roots = None
        warned = getattr(sys.modules.get("kiro_crew.knowledge.llm_pool"), "_profiles_ignored", None)
        if warned is not None:
            warned.clear()

    clear()
    try:
        yield
    finally:
        clear()
