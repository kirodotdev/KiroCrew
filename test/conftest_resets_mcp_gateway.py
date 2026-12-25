"""Per-test resets of process-global ``kiro_crew.mcp_gateway`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

from conftest_guards import per_test_guard


@per_test_guard
def _no_call_meta_provider_kept(_floor_monkeypatch):
    """No test inherits the gateway's call-meta provider another test composed.

    ``backend_wire`` keeps the edition's MCP tooling provider, its lock and its
    once-per-process warning flag as module values (gatewayd composes the provider
    once); left set, a later test would read an earlier test's patched provider.
    """
    from kiro_crew.mcp_gateway import backend_wire

    _floor_monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", None)
    _floor_monkeypatch.setattr(backend_wire, "_CALL_META_LOCK", None)
    _floor_monkeypatch.setattr(backend_wire, "_CALL_META_FAILED_SAID", False)
