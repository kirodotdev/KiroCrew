"""Per-test reset of the dependency sync's process state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_dep_sync_write_refusals():
    """Clear the venv write refusals before and after each test.

    ``dep_sync.installed_package_origin`` records, per venv, that this process could
    not write its ``site-packages``, and ``venv_not_mapped_to`` answers from that
    record. A refusal one test produced (a refused probe file, a temporary venv)
    would otherwise refuse a later test's sync on the same worker.
    """

    def clear():
        dep_sync = sys.modules.get("kiro_crew.dep_sync")
        refusals = getattr(dep_sync, "_WRITE_REFUSALS", None)
        if refusals is not None:
            refusals.clear()

    clear()
    try:
        yield
    finally:
        clear()
