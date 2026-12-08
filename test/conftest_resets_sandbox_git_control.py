"""Per-test resets of process-global ``kiro_crew.sandbox_git_control`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_git_config_walks():
    """Forget the include walks ``sandbox_git_control`` keeps per checkout.

    A kept walk is handed back only while every file it read is unchanged, so a later
    test that patches git or ``subprocess.run`` for a checkout an earlier test walked
    would read that walk instead of driving its own.
    """

    def clear():
        module = sys.modules.get("kiro_crew.sandbox_git_control")
        kept = getattr(module, "_CLOSURES", None)
        if kept is not None:
            kept.clear()

    clear()
    try:
        yield
    finally:
        clear()
