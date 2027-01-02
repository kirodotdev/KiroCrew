"""MCP-gateway per-test resets, split from ``conftest_resets.py`` for the file cap.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest
registers each fixture as the suite conftest's own; see the import block there.
Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_stub_agent_bindings():
    """Start each test with no agent bound to any stub session token.

    ``mcp_gateway.claim._BOUND_AGENTS`` (what the gateway re-sends with each claim),
    ``mcp_gateway.claim._SENT_CLAIMS`` (the claims it replays to a restarted daemon)
    and ``mcp_gateway.daemon.identity._AGENT_BINDINGS`` (what the daemon serves a
    stub's declared env by) are process-wide, and tests reuse tokens, so one test's
    binding would grant an agent to, or send a frame for, the next test's stub.
    The daemon's confined runtimes and tokens (``_CONFINED_RUNTIMES``,
    ``_CONFINED_TOKENS``) are cleared for the same reason: one test's confining
    claim would refuse the next test's stub.
    """

    def clear():
        # An in-process ``run_gatewayd(owner_pid=...)`` sets the daemon's owner as
        # a module global; left set, it makes the next test's daemon an owned one,
        # which takes an agent binding or a confinement only from that owner.
        gatewayd = sys.modules.get("kiro_crew.mcp_gateway.gatewayd")
        if gatewayd is not None:
            gatewayd._OWNER_PID = 0
            gatewayd._OWNER_START_TIME = None
        for name, table in (
            ("kiro_crew.mcp_gateway.claim", "_BOUND_AGENTS"),
            ("kiro_crew.mcp_gateway.claim", "_CONFINED_BINDINGS"),
            ("kiro_crew.mcp_gateway.claim", "_SENT_CLAIMS"),
            ("kiro_crew.mcp_gateway.claim_fabric", "_NEXT_PASS"),
            ("kiro_crew.mcp_gateway.daemon.identity", "_AGENT_BINDINGS"),
            ("kiro_crew.mcp_gateway.daemon.identity", "_CONFINED_RUNTIMES"),
            ("kiro_crew.mcp_gateway.daemon.identity", "_CONFINED_TOKENS"),
        ):
            module = sys.modules.get(name)
            if module is not None:
                getattr(module, table).clear()
        # The claims still waiting on their stubs are keyed by token too. Read with
        # a default: a tree without the table (a base checkout) has none to clear.
        identity = sys.modules.get("kiro_crew.mcp_gateway.daemon.identity")
        if identity is not None:
            getattr(identity, "_UNMATCHED_CLAIMS", {}).clear()
            getattr(identity, "_UNMATCHED_CLAIMS_EVICTED", [0])[0] = 0

    clear()
    try:
        yield
    finally:
        clear()
