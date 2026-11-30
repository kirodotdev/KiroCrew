"""Per-test reset of the ``kirocrew`` launcher cache, ``kiro_crew.agent._KIROCREW_BIN``.

The memo is defined in ``kiro_crew.agent_parts.kirocrew_launcher`` and the resolver
is composed onto the ``agent`` facade, so the facade's binding is the one it reads and
writes and the one this floor entry puts back (the process-cache ratchet keys the
entry on ``kirocrew_launcher`` and ``_KIROCREW_BIN``).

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
