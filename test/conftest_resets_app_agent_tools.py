"""Per-test reset of the third-party agent-tool declarations ``app_agent_tools`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_third_party_agent_tools():
    """Give every test no third-party ``agentTools`` declarations read before it.

    ``app_agent_tools._third_party_cache`` keeps the declarations it read, keyed by
    the apps directory's path and each ``app.json``'s name, modification time and
    size. Two tests that write the same manifest under the same apps path within one
    clock tick produce the same key, so the later test would get the earlier test's
    declarations. Cleared before and after, so a test that never imported the module
    pays one dict lookup.
    """
    tools = sys.modules.get("kiro_crew.apps.app_agent_tools")
    if tools is not None:
        tools._third_party_cache = None
    yield
    tools = sys.modules.get("kiro_crew.apps.app_agent_tools")
    if tools is not None:
        tools._third_party_cache = None
