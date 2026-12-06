"""`session_broadcast` answers inside the MCP tool call that asked for it.

kiro-cli ends a whole MCP tool call at ``KIRO_CLI_MCP_TIMEOUT_MS``. The backend
delivers one target at a time with ``BROADCAST_TARGET_ALLOWANCE_SECS`` each, so a
full audience of slow targets takes longer than that call. A call cut off there
returns no report, and the caller's retry delivers the message to every target
again.

The backend therefore starts a target only while one allowance is left in
``BROADCAST_DELIVERY_BUDGET_SECS``, and the targets it never started come back
named, so a retry can go to just those. Slow targets here are fakes that move a
fake clock.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew import mcp_dashboard as md
from kiro_crew.acp.kas_settings_mcp import KIRO_CLI_MCP_TIMEOUT_MS
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.session_control_parts import session_messaging
from kiro_crew.mcp_dashboard import TABLE
from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
from kiro_crew.mcp_tools.table import Caller, ToolContext

ROUTE = "POST /api/session-control/broadcast"
MCP_CALL_SECS = KIRO_CLI_MCP_TIMEOUT_MS / 1000

#: Each fake target takes just under one allowance, the slowest a target can be
#: without being cut off, so the most targets fit in one call's time.
SLOW_TARGET_SECS = sc.BROADCAST_TARGET_ALLOWANCE_SECS - 0.1


@pytest.fixture(autouse=True)
def _enabled(_floor_monkeypatch):
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)


@pytest.fixture
def clock(monkeypatch) -> list[float]:
    """A fake clock the broadcast reads; the slow targets move it forward."""
    now = [0.0]
    monkeypatch.setattr(
        session_messaging, "time", SimpleNamespace(monotonic=lambda: now[0]), raising=False
    )
    return now


def _slow_targets(clock: list[float]):
    """A `send_to_target` whose every delivery takes `SLOW_TARGET_SECS` of fake time."""
    sent: list[str] = []

    async def _send(_state, **kwargs):
        sent.append(kwargs["target"])
        clock[0] += SLOW_TARGET_SECS
        return {"ok": True, "target": kwargs["target"], "started": True, "steered": False}

    return _send, sent


def _request(state, caller, body):
    request = MagicMock()
    request.app = {"state": state}
    request.path = "/api/session-control/broadcast"
    request.method = "POST"
    request.headers = {"X-Session-Key": slot_history_key(caller)}
    request.query = {}
    request.get = lambda key, default=None: (
        True if key in ("internal_auth", "peer_verified") else default
    )

    async def _json():
        return body

    request.json = _json
    return request


def _route(tmp_path, body, send):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    with patch.object(sc, "send_to_target", new=send):
        response = asyncio.run(
            handlers_sc.api_session_control_broadcast(_request(state, caller, body))
        )
    return response.status, json.loads(response.body.decode())


def _tool_request(args: dict) -> tuple[dict, float | None]:
    """The body and HTTP wait the `session_broadcast` tool sends for *args*."""
    dash = InMemoryDashboardClient(
        {ROUTE: {"ok": True, "mode": args["mode"], "requested": 0, "delivered": 0, "results": []}}
    )
    TABLE.call("session_broadcast", args, ToolContext(dash, Caller.strict("dashboard:chat-1-100")))
    (request,) = dash.requests
    return request.body, request.timeout


def _names(count: int) -> list[str]:
    return [f"chat-{index + 2}" for index in range(count)]


def test_a_full_audience_of_slow_targets_answers_inside_the_mcp_call(tmp_path, clock):
    """50 slow targets take 245 s, and kiro-cli ends the call at 120 s."""
    names = _names(sc.MAX_BROADCAST_TARGETS)
    body, http_wait = _tool_request({"message": "stop", "mode": "steer", "targets": names})
    send, sent = _slow_targets(clock)

    status, reply = _route(tmp_path, body, send)

    assert status == 200
    # The gateway's reply is due when the deliveries end, and the tool's answer still
    # has to cross the MCP hop after it: both must land before kiro-cli's deadline.
    assert http_wait is not None and http_wait < MCP_CALL_SECS
    assert clock[0] + md.BROADCAST_RESPONSE_MARGIN_SECS <= http_wait
    assert len(sent) < len(names), "the fakes are too fast to show the bound"
    rows = reply["results"]
    assert [row["target"] for row in rows] == names
    assert [row["target"] for row in rows if row["ok"]] == sent == names[: len(sent)]
    unsent = rows[len(sent) :]
    assert all(row["not_sent"] and row["code"] == "broadcast_out_of_time" for row in unsent)
    assert all("Sending to it again is safe" in row["error"] for row in unsent)
    assert reply["delivered"] == len(sent) and reply["requested"] == len(names)


def test_a_target_starts_only_while_a_whole_allowance_is_left(tmp_path, clock, monkeypatch):
    budget = 3 * sc.BROADCAST_TARGET_ALLOWANCE_SECS
    monkeypatch.setattr(  # flake-ok: the budget is read on the fake clock, never slept for
        sc, "BROADCAST_DELIVERY_BUDGET_SECS", budget, raising=False
    )
    send, sent = _slow_targets(clock)

    _, reply = _route(tmp_path, {"message": "m", "mode": "queue", "targets": _names(5)}, send)

    # 0, 4.9 and 9.8 s leave a whole allowance of the 15 s; 14.7 s does not.
    assert sent == _names(3)
    assert [row.get("not_sent", False) for row in reply["results"]] == [False] * 3 + [True] * 2


def test_the_budget_comes_from_kiro_clis_mcp_call_timeout():
    _, http_wait = _tool_request({"message": "m", "mode": "queue", "all": True})

    assert md.BROADCAST_DELIVERY_BUDGET_SECS == (
        MCP_CALL_SECS - 2 * md.BROADCAST_RESPONSE_MARGIN_SECS
    )
    assert http_wait == md.BROADCAST_DELIVERY_BUDGET_SECS + md.BROADCAST_RESPONSE_MARGIN_SECS
    # Room for several slow targets, so the budget is not a broadcast that reaches nobody.
    assert md.BROADCAST_DELIVERY_BUDGET_SECS > 10 * md.BROADCAST_TARGET_ALLOWANCE_SECS


def test_the_reply_names_the_targets_to_send_again_and_no_others():
    unsent = {"ok": False, "not_sent": True, "code": "broadcast_out_of_time", "error": "not sent"}
    dash = InMemoryDashboardClient(
        {
            ROUTE: {
                "ok": True,
                "mode": "queue",
                "requested": 3,
                "delivered": 1,
                "results": [
                    {"target": "chat-2", "ok": True, "started": True, "steered": False},
                    {"target": "chat-3", **unsent},
                    {"target": "chat-4", **unsent},
                ],
            }
        }
    )

    out = TABLE.call(
        "session_broadcast",
        {"message": "m", "mode": "queue", "all": True},
        ToolContext(dash, Caller.strict("dashboard:chat-1-100")),
    )

    last = out.splitlines()[-1]
    assert "`chat-3`, `chat-4`" in last and "chat-2" not in last
    assert "targets set to just these" in last
