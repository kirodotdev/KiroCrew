"""Per-test reset of what the latest Claude Code launch found as ``claude``.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_found_claude():
    """No launch yet (``kiro_crew.acp.claude_settings_sources``).

    A launch that an earlier test made with a script as ``claude`` would change which
    rules the steering list of a chat with no session gives to Claude Code.
    """

    def forget() -> None:
        module = sys.modules.get("kiro_crew.acp.claude_settings_sources")
        if module is not None:
            module._found_claude_is_program = True

    forget()
    yield
    forget()
