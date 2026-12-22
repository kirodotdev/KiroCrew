"""Per-test reset of the ``submit_result`` tools ``mcp_shared_policy`` caches.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_result_tools():
    """Give every test no ``submit_result`` tool cached for a session.

    ``mcp_shared_policy._result_tool_by_session`` keeps the result tool the gateway
    answered for a session with its policy (``ToolPolicy.result_tool``). A test that
    resolves a policy for ``dashboard:x`` with a result tool would leave it listed for
    a later test on the same worker that resolves the same key. Cleared before and
    after, so a test that never imported the module pays one dict lookup.
    """
    policy = sys.modules.get("kiro_crew.mcp_shared_policy")
    if policy is not None:
        policy._result_tool_by_session.clear()
    yield
    policy = sys.modules.get("kiro_crew.mcp_shared_policy")
    if policy is not None:
        policy._result_tool_by_session.clear()
