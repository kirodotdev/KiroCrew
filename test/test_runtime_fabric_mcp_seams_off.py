"""Switch-off pins for the MCP-selection lane's seams: off is main's answer.

Each test runs with ``KIROCREW_RUNTIME_FABRIC=0`` and pins the value main
(41b3bb88f3c) gives, so a seam whose switch read is lost (forced on) turns red here.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef


@pytest.fixture(autouse=True)
def _switch_off(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def test_off_a_childs_server_list_reads_no_spec(monkeypatch):
    """Main has no ``mcp_servers`` on a child: off, a list sent anyway changes nothing
    and no spec is read for it (a stale spec would otherwise refuse the create)."""
    from kiro_crew.dashboard.session_control_parts import worker_mcp_servers

    def no_read(*args, **kwargs):
        raise AssertionError("a spec was read with the switch off")

    monkeypatch.setattr(worker_mcp_servers, "_child_spec", no_read)
    record = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew-worker")
    out = asyncio.run(
        worker_mcp_servers.mcp_selection_for_child(
            ["slack"], record, None, None, None, "kas", None
        )
    )
    assert out == (record, {})
