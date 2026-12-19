"""Main's own tests for ``test_mcp_dashboard_tool_list.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import mcp_dashboard, mcp_dashboard_tool_list
from kiro_crew.mcp_session_crew import with_crew_schema
from kiro_crew.session_harness_preview import with_backend_schema
from kiro_crew.worker_guidance import with_guidance_schema


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


@pytest.mark.parametrize("crew", [False, True])
@pytest.mark.parametrize("harness", [False, True])
@pytest.mark.parametrize("guidance", [False, True])
def test_the_early_list_is_the_tables_list_byte_for_byte(
    crew: bool, harness: bool, guidance: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under every preview switch, the list the server answers before its handlers load is
    the one the table it serves calls with builds."""
    monkeypatch.setattr("kiro_crew.remote_dispatch.remote_dispatch_enabled", lambda: crew)
    monkeypatch.setattr(
        "kiro_crew.session_harness_preview.session_harness_enabled", lambda: harness
    )
    monkeypatch.setattr("kiro_crew.worker_guidance.enabled", lambda cfg=None: guidance)
    from_table = with_crew_schema(mcp_dashboard.TABLE.list(), crew)
    if not crew:
        from_table = [t for t in from_table if t["name"] != "crew_list"]
    from_table = with_guidance_schema(with_backend_schema(from_table, harness), guidance)
    early = mcp_dashboard_tool_list.SERVER.list_tools()
    assert json.dumps(early) == json.dumps(from_table)
    assert mcp_dashboard._list_tools is mcp_dashboard_tool_list._list_tools
