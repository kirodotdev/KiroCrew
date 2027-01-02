"""Per-test reset of the per-session tools ``mcp_shared_policy`` caches.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_result_tools():
    """Give every test no ``submit_result`` tool and no desktop tools cached for a session.

    ``mcp_shared_policy._result_tool_by_session`` keeps the result tool the gateway
    answered for a session with its policy (``ToolPolicy.result_tool``), and
    ``_desktop_tools_sessions`` the sessions it gave the desktop agent's session tools
    (``ToolPolicy.desktop_tools``). A test that resolves a policy for ``dashboard:x`` with either would leave it listed
    for a later test on the same worker that resolves the same key. So would
    ``mcp_shared_policy_fabric._rules``, the whole policy of a session by its connection
    number. Cleared before and after, so a test that never imported the modules pays one
    dict lookup each.
    """
    _clear()
    yield
    _clear()


def _clear() -> None:
    policy = sys.modules.get("kiro_crew.mcp_shared_policy")
    if policy is not None:
        policy._result_tool_by_session.clear()
        policy._desktop_tools_sessions.clear()
        policy._command_picture_sessions.clear()
    kept = sys.modules.get("kiro_crew.mcp_shared_policy_fabric")
    if kept is not None:
        kept._rules.clear()
