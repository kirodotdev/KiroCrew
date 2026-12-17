"""Per-test reset of the workspace root's process-wide fallback switch.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def _forget() -> None:
    for name in ("kiro_crew.config.loader", "kiro_crew.config.loader_locations"):
        module = sys.modules.get(name)
        if module is not None and hasattr(module, "_fallen_back"):
            module._fallen_back = None


@per_test_guard
def _forget_workspace_fallback():
    """Every test starts and ends with the workspace root not switched to its fallback.

    ``loader_locations._fallen_back`` keeps, for the life of the process, the fallback
    that the workspace root was switched to when the default could not be created.
    Left in place, every later test would get that test's fallback instead of its own
    resolution. Read from ``sys.modules`` so a test that never imports the module pays
    nothing; written on both the facade and the owner so each sees ``None``.
    """
    _forget()
    yield
    _forget()
