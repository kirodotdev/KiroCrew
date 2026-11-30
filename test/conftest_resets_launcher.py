"""Per-test reset of the ``kirocrew`` launcher cache, ``kiro_crew.agent._KIROCREW_BIN``.

The memo is declared in ``kiro_crew.agent_parts.kirocrew_launcher``, but
``_facade_compose`` runs that owner's functions on ``kiro_crew.agent``'s globals, so
the value they fill lives on ``kiro_crew.agent`` and the reset below clears it there.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_resolved_kirocrew_bin():
    """Forget the resolved ``kirocrew`` launcher before and after each test.

    ``agent._resolve_kirocrew_bin`` caches its answer for the life of the process and
    returns it while the file still exists. A test that resolves it while
    ``platform_compat.IS_WINDOWS``, ``sys.exec_prefix`` or the install walk is
    patched caches a launcher chosen under those patches, and every later test on
    the worker gets that answer instead of its own (on Windows: ``kirocrew.EXE``
    from the PATH step where the install's own step names ``kirocrew.exe``). Read
    from ``sys.modules`` so a test that never imports the agent module pays nothing.
    """
    agent = sys.modules.get("kiro_crew.agent")
    if agent is not None:
        agent._KIROCREW_BIN = None
    yield
    agent = sys.modules.get("kiro_crew.agent")
    if agent is not None:
        agent._KIROCREW_BIN = None
