"""The ``work_grant_mcp`` tool: what it forwards to the route, and what it says of the answer."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.handlers import work_grant_mcp as grant

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("runtime_fabric_on")]


async def test_the_conductor_may_call_it_unasked(monkeypatch):
    from kiro_crew.agent_parts.spec_grants import _CONDUCTOR_DASHBOARD_GRANTS
    from kiro_crew.fabric_fields import granted

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert "@kirocrew-dashboard/work_grant_mcp" in granted(_CONDUCTOR_DASHBOARD_GRANTS)


async def test_the_tool_forwards_and_says_when():
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    reply = {"item_id": "it_0000abcd", "servers_added": ["slack"], "delivery": "at_turn_end"}
    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: reply})
    out = TABLE.call(
        "work_grant_mcp",
        {"item_id": "it_0000abcd", "servers": ["slack"]},
        ToolContext(dash, Caller.strict("dashboard:chat-1-100")),
    )

    assert "Granted slack" in out and "when its running turn and background commands end" in out
    assert [r.body for r in dash.requests] == [{"item_id": "it_0000abcd", "servers": ["slack"]}]


async def test_the_tool_never_says_told_when_the_route_did_not_deliver():
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    reply = {"item_id": "it_0000abcd", "servers_added": ["slack"], "delivery": "not_delivered"}
    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: reply})
    out = TABLE.call(
        "work_grant_mcp",
        {"item_id": "it_0000abcd", "servers": ["slack"]},
        ToolContext(dash, Caller.strict("dashboard:chat-1-100")),
    )

    assert "Granted slack" in out and "on the worker's record" in out, out
    assert "it is told" not in out and "was not told" in out, out


@pytest.mark.parametrize(
    ("reply", "says"),
    [
        ({"error": "Item 'it_0000abcd' is done.", "code": "item_not_open"}, "nothing was granted"),
        ({"error": "not reachable", "refused": True}, "nothing was granted"),
        ({"error": "timed out", "transport_error": True}, "outcome unknown"),
        ({"error": "500: Internal Server Error", "server_fault": True}, "outcome unknown"),
    ],
)
async def test_the_tool_says_nothing_was_granted_only_when_the_route_said_so(reply, says):
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: reply})
    out = TABLE.call(
        "work_grant_mcp",
        {"item_id": "it_0000abcd", "servers": ["slack"]},
        ToolContext(dash, Caller.strict("dashboard:chat-1-100")),
    )

    assert out.startswith("Error:") and says in out and reply["error"] in out, out
    assert ("nothing was granted" in out) == (says == "nothing was granted"), out
    if says == "outcome unknown":
        assert "read the item before granting again" in out, out


@pytest.mark.parametrize(
    "args",
    [
        {"item_id": "it_0000abcd", "servers": ["x" * 129]},
        {"item_id": "it_0000abcd", "servers": [f"s{i}" for i in range(17)]},
        {"item_id": "not-an-item", "servers": ["slack"]},
        {"item_id": "it_0000abcd", "servers": ["slack"], "extra": 1},
    ],
)
async def test_the_tool_refuses_out_of_bounds_args_before_the_route(args):
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: {}})
    out = TABLE.call(
        "work_grant_mcp", args, ToolContext(dash, Caller.strict("dashboard:chat-1-100"))
    )

    assert out.startswith("Error:") and dash.requests == []


async def test_a_grant_asked_again_names_the_servers_the_worker_was_told_of():
    """The worker holds slack; the notice owed to it, and sent now, is of puppeteer."""
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    reply = {"item_id": "it_0000abcd", "servers_added": [], "already_granted": ["slack"]}
    reply |= {"delivery": "now", "delivered_again": ["puppeteer"]}
    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: reply})
    out = TABLE.call(
        "work_grant_mcp",
        {"item_id": "it_0000abcd", "servers": ["slack"]},
        ToolContext(dash, Caller.strict("dashboard:chat-1-100")),
    )
    assert "already had puppeteer" in out and "slack" not in out, out
