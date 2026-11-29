"""Per-test reset of the resolved ``kirocrew`` launcher ``kiro_crew.agent`` caches.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_resolved_kirocrew_bin(_floor_monkeypatch):
    """Start every test with no ``kirocrew`` launcher resolved.

    ``agent._resolve_kirocrew_bin`` keeps its first answer for the process. A test
    that patches a step of that resolution (``platform_compat.IS_WINDOWS``,
    ``sys.exec_prefix``, the package path) can leave the PATH fallback's answer
    there, and on Windows ``shutil.which`` spells it ``kirocrew.EXE`` while the
    install step names the file ``kirocrew.exe``; every later test on the worker
    then reads the managed launch in the other spelling. Read from ``sys.modules``
    so a test that never imports ``kiro_crew.agent`` pays nothing.
    """
    module = sys.modules.get("kiro_crew.agent")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_KIROCREW_BIN", None)
