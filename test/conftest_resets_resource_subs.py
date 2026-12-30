"""Per-test reset of the process-wide MCP resource-subscription state.

Part of ``test/conftest_resets.py``, which re-exports the fixture so ``test/conftest.py``
binds it from there as before. Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_resource_subscription_state():
    """Start each test with no MCP resource-subscription state another test left.

    A session whose store removal failed stays in ``_UNRETIRED``, and the next
    service's start removes that key's records from its own store; a service left
    in ``_ACTIVE`` answers ``retire_session`` for a later test. The late-close
    sets, the remote holder's link registry (a link holds a task of the loop that
    opened it) and the daemon's live-connection table are process-wide the same way.
    """
    base = "kiro_crew.mcp_gateway."

    def clear():
        holder_http = sys.modules.get(base + "resource_holder_http")
        if holder_http is not None:
            # Leavers' pause retries run on the loop of the test that closed the link.
            for task in list(holder_http._SETTLING):
                task.cancel()
        for module_name, name in (
            ("resource_subscriptions", "_UNRETIRED"),
            ("resource_subscriptions_retire", "_LATE_RETIRES"),
            ("resource_subscriptions_budgets", "_LATE_HOLDER_CLOSES"),
            ("resource_holder_http", "_LINKS"),
            ("resource_holder_http", "_READERS"),
            ("resource_holder_http", "_ADMITTED"),
            ("resource_holder_http", "_SETTLING"),
            ("resource_holder_net", "_RETRY_UNTIL"),
            ("daemon.session_describe", "_LIVE_CONNS"),
        ):
            module = sys.modules.get(base + module_name)
            if module is not None:
                getattr(module, name).clear()
        retire = sys.modules.get(base + "resource_subscriptions_retire")
        if retire is not None:
            retire.set_active_service(None)

    clear()
    try:
        yield
    finally:
        clear()
