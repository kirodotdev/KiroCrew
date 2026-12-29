"""Per-test reset of the memory index install's process state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_memory_index_install(_floor_monkeypatch):
    """Start every test as a process that has not tried to install usearch.

    ``memory_index_install.ensure`` makes one attempt per switch-on and remembers it
    in ``_switched_off`` / ``_tried_since``, so a test that booted a gateway with the
    index on would make every later test on the worker skip the install it drives.
    """
    install = sys.modules.get("kiro_crew.dashboard.memory_index_install")
    if install is not None:
        _floor_monkeypatch.setattr(install, "_switched_off", 0)
        _floor_monkeypatch.setattr(install, "_tried_since", None)
