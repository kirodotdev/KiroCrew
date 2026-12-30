"""A turn waits briefly for the servers a gatewayd restart cut from its session.

``mcp_front_hold_fabric.hold_front_reconnects`` runs just before a prompt or a command goes
out. The report and the runtime's table of connects under way are real; the engine is not.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew.acp import mcp_front_hold_fabric as hold_mod
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_CUT = {"name": "echo", "status": "failed", "errorMessage": "fetch failed"}


def _report_frame(*servers: dict) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS, params={"sessionId": "s1", "servers": list(servers)}
    )


@pytest.fixture
def cut(monkeypatch):
    """A session whose ``echo`` was cut while it connected and is being connected again."""
    monkeypatch.setattr(hold_mod, "FRONT_HOLD_SECS", FALLBACK_TIMEOUT_SECS)
    under_way = {("s1", "echo")}
    handle = bare_session_handle("s1", runtime=SimpleNamespace(_mcp_reattempts=under_way))
    report = handle._mcp_report = McpSessionReport()
    report.fold_frame(_report_frame(_CUT))
    report.reconnecting = lambda name: ("s1", name) in under_way
    return handle, under_way


async def _holding(handle) -> asyncio.Future:
    hold = asyncio.ensure_future(hold_mod.hold_front_reconnects(handle))
    await async_wait_until(lambda: handle._mcp_report.moved is not None)
    assert not hold.done()
    return hold


@pytest.mark.asyncio
async def test_the_turn_waits_until_the_server_is_connected(cut):
    handle, _ = cut
    hold = await _holding(handle)
    handle._mcp_report.fold_frame(_report_frame({"name": "echo", "status": "connected"}))
    await asyncio.wait_for(hold, FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_a_connect_that_failed_again_ends_the_wait(cut):
    """The engine's answer changes nothing in the report: only the table says it is over."""
    handle, under_way = cut
    hold = await _holding(handle)
    under_way.clear()
    await asyncio.wait_for(hold, FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_past_the_bound_the_turn_goes_out(cut, monkeypatch):
    handle, _ = cut
    monkeypatch.setattr(hold_mod, "FRONT_HOLD_SECS", 0.0)
    await asyncio.wait_for(hold_mod.hold_front_reconnects(handle), FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["no report", "nothing asked for again", "another chat's"])
async def test_a_turn_with_no_such_server_does_not_wait(cut, why):
    handle, under_way = cut
    if why == "no report":
        handle._mcp_report = None
    elif why == "nothing asked for again":
        handle._mcp_report.reconnecting = None
    else:
        under_way.clear()
        under_way.add(("s2", "echo"))
    await asyncio.wait_for(hold_mod.hold_front_reconnects(handle), FALLBACK_TIMEOUT_SECS)
    assert getattr(handle._mcp_report, "moved", None) is None, "it never began to wait"
