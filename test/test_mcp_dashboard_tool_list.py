"""``kirocrew-dashboard``'s tool list, declared apart from its handlers.

``kiro_crew.mcp_dashboard_tool_list`` holds each tool's name, description and schema; the
server's ``TABLE`` joins one handler row to each by name. These pin the join both ways and
that the early list is the table's own list, so answering ``tools/list`` before the
handlers load cannot advertise a tool the table cannot run, or drop one it can.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import mcp_dashboard, mcp_dashboard_tool_list
from kiro_crew.mcp_session_crew import with_crew_schema
from kiro_crew.session_harness_preview import with_backend_schema
from kiro_crew.worker_guidance import with_guidance_schema


def test_every_listed_tool_has_exactly_one_row_and_every_row_a_listing() -> None:
    listed = [entry["name"] for entry in mcp_dashboard_tool_list._LISTINGS]
    rows = [tool.name for tool in mcp_dashboard.TABLE]
    assert len(listed) == len(set(listed)), "a tool is listed twice"
    assert rows == listed  # same tools, same order: no row without a listing, none left over


def test_each_row_carries_its_listing_unchanged() -> None:
    by_name = {entry["name"]: entry for entry in mcp_dashboard_tool_list._LISTINGS}
    for tool in mcp_dashboard.TABLE:
        assert tool.description is by_name[tool.name]["description"], tool.name
        assert tool.schema is by_name[tool.name]["schema"], tool.name


def test_a_row_naming_no_listed_tool_fails_at_build() -> None:
    with pytest.raises(KeyError):
        mcp_dashboard_tool_list.listed("no_such_tool")


@pytest.mark.parametrize("fabric", [False, True])
@pytest.mark.parametrize("crew", [False, True])
@pytest.mark.parametrize("harness", [False, True])
@pytest.mark.parametrize("guidance", [False, True])
def test_the_early_list_is_the_tables_list_byte_for_byte(
    fabric: bool, crew: bool, harness: bool, guidance: bool, monkeypatch: pytest.MonkeyPatch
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
    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    if fabric:
        from kiro_crew.fabric_fields_on import listed

        from_table = listed(from_table, server=mcp_dashboard_tool_list.SERVER_NAME)
    from_table = with_guidance_schema(with_backend_schema(from_table, harness), guidance)
    early = mcp_dashboard_tool_list.SERVER.list_tools()
    assert json.dumps(early) == json.dumps(from_table)
    assert mcp_dashboard._list_tools is mcp_dashboard_tool_list._list_tools
