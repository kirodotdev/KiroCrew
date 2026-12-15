"""The fabric's own tool keeps its title on; main's title table is main's off."""

from __future__ import annotations

import pytest
from test_mcp_tool_titles import _SERVERS, _install_builtins_that_declare_agent_tools

from kiro_crew import mcp_tool_titles


@pytest.mark.parametrize(("switch", "title"), [("0", ""), ("1", "Grant worker MCP servers")])
def test_work_grant_mcp_is_titled_on_only(monkeypatch, switch, title):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", switch)
    assert mcp_tool_titles.declared_tool_title("kirocrew-dashboard", "work_grant_mcp") == title
    # A tool main titles keeps main's title either way.
    assert mcp_tool_titles.declared_tool_title("kirocrew-dashboard", "work_dispatch") == (
        "Dispatch work item"
    )


def test_off_mains_title_table_has_no_fabric_tool():
    # B=41b3bb88f3c value: sorted(mcp_tool_titles._table()["kirocrew-dashboard"]) has no
    # "work_grant_mcp".
    assert "work_grant_mcp" not in mcp_tool_titles._table()["kirocrew-dashboard"]


def test_on_the_listed_grant_row_carries_its_title(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    from kiro_crew import fabric_fields_on

    row = {"name": "session_run_queued", "description": "d", "inputSchema": {"type": "object"}}
    listed = fabric_fields_on.listed([row], server="kirocrew-dashboard")
    assert [(t["name"], t.get("title")) for t in listed] == [
        ("work_grant_mcp", "Grant worker MCP servers"),
        ("session_run_queued", None),
    ]


@pytest.mark.parametrize("server", sorted(_SERVERS))
def test_on_every_listed_tool_has_a_title_from_mains_table_or_the_fabrics(server, monkeypatch):
    """On, a listed tool is titled by main's table or by the fabric's own titles."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    from kiro_crew import fabric_fields_on, remote_dispatch
    from kiro_crew.mcp_tools import app_tools
    from kiro_crew.mcp_tools import code_channels as code_channel_tools

    # Every tool listed, as in main's title test: the gates are held open.
    _install_builtins_that_declare_agent_tools()
    monkeypatch.setattr(app_tools, "app_enabled_state", lambda _name: True)
    monkeypatch.setattr(code_channel_tools, "_toggle_on", lambda: True)
    monkeypatch.setattr(remote_dispatch, "remote_dispatch_enabled", lambda: True)
    listed = {t["name"]: t.get("title") for t in _SERVERS[server]._list_tools()}
    titles = {
        **fabric_fields_on.TOOL_TITLES.get(server, {}),
        **mcp_tool_titles._table()[server],
    }
    assert set(listed) <= set(titles), sorted(set(listed) - set(titles))
    assert listed == {name: titles[name] for name in listed}
