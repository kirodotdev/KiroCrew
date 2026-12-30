"""Per-test reset of the shared remote MCP sessions in ``kiro_crew.mcp_gateway.remote_share``.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_remote_mcp_shares():
    """No shared remote MCP session an earlier test registered, before and after each test.

    ``mcp_gateway.remote_share._SHARES`` / ``_KEYS`` keep one share per (url, sign-in),
    holding the token reader and client factory of the test that made it, so a later
    test registering the same pair would get that test's share. Cleared in place.
    """

    def clear():
        share = sys.modules.get("kiro_crew.mcp_gateway.remote_share")
        for name in ("_SHARES", "_KEYS"):
            table = getattr(share, name, None)
            if table is not None:
                table.clear()

    clear()
    try:
        yield
    finally:
        clear()
