"""With the Runtime Fabric off, the work-ledger gateway routes answer as main's do.

Main at MAIN_BASE is the oracle: each text below is its answer to the same request.
The ledger is real (``test_work_ledger_tools``'s two-conductor fixture).
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures register by import
    CONDUCTOR_A,
    _clean_slots,
    _isolated_home,
    _open_route,
    _read,
    _record,
    _req,
    two_by_two,
)

from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as batch_fabric
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: Main's answer to a ``close`` carrying ``close_worker``.
MAINS_CLOSE_WORKER = {
    "code": "invalid_value",
    "error": (
        "close_worker: unknown field for tool 'work_ledger_record'; accepted fields: "
        "action, item_id, title, acceptance, worker_session_key, decision, verdict, state, "
        "goal, round, fails, concurrency_cap, new_goal, what, why, options, pick, pick_why, "
        "reason, pending_wake_at"
    ),
    "field": None,
}


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


@pytest.mark.asyncio
async def test_a_close_with_close_worker_is_refused_off_and_closes_nothing(fabric, monkeypatch):
    ids = await two_by_two()
    item = ids["item_a"]
    status, _ = await _record(
        CONDUCTOR_A, {"action": "verdict", "item_id": item, "verdict": "pass"}
    )
    assert status == 200
    closed = AsyncMock(side_effect=lambda state, key, item_id, resp: resp)
    monkeypatch.setattr(batch_fabric, "_close_worker_chat", closed)
    body = {
        "action": "close",
        "item_id": item,
        "state": "accepted",
        "verdict": "pass",
        "close_worker": True,
    }
    status, reply = await _record(CONDUCTOR_A, body)
    _status, board = await _read(CONDUCTOR_A)
    row = next(i for i in board["items"] if i["item_id"] == item)
    if fabric:
        assert status == 200 and row["state"] == "accepted", reply
        closed.assert_awaited_once()
    else:
        assert (status, reply) == (400, MAINS_CLOSE_WORKER)
        assert row["state"] not in ("accepted", "closed")
        closed.assert_not_awaited()


#: Main's answer to a read carrying ``batch``, which its schema does not know.
MAINS_BATCH = {
    "error": (
        "batch: unknown field for tool 'work_ledger_read'; accepted fields: "
        "events, item_id, state, since, compact"
    ),
    "code": "invalid_value",
    "field": "batch",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["false", "true"])
async def test_a_read_with_batch_is_refused_off_as_main_refuses_it(fabric, value):
    await two_by_two()
    resp = await routes.api_work_ledger_get(
        _req("GET", f"/api/work-ledger?batch={value}", sk=CONDUCTOR_A)
    )
    reply = json.loads(resp.text)
    if fabric:
        assert resp.status == 200 and ("accept_batch" in reply) is (value == "true"), reply
    else:
        assert (resp.status, reply) == (400, MAINS_BATCH)


#: The fabric's gateway routes: main registers none of them.
FABRIC_ROUTES = ("/api/work-ledger/dispatch", "/api/work-ledger/grant-mcp", "/api/agent-ask/watch")


def test_the_off_route_table_is_the_whole_table_without_the_fabric_routes(monkeypatch):
    """Off, every other row stays, in the recorded order, so off is main's table."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from aiohttp import web
    from test_dashboard_server_composition_contract_reach import _MCP_TABLE_FILE, _routes

    from kiro_crew.dashboard import server

    app = web.Application()
    server._register_mcp_routes(app)
    recorded = [
        line
        for line in _MCP_TABLE_FILE.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#") and line.split()[1] not in FABRIC_ROUTES
    ]
    assert len(recorded) > 100
    assert [" ".join(row) for row in _routes(app)] == recorded


@pytest.mark.asyncio
async def test_the_fabric_routes_are_unknown_paths_off(fabric):
    """Off, neither route is registered, so each is answered exactly as a path main
    never had: no handler runs, so no fence, refusal or audit line either."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import server

    app = web.Application()
    server._register_mcp_routes(app)
    registered = {r.resource.canonical for r in app.router.routes() if r.resource is not None}
    assert all((path in registered) is fabric for path in FABRIC_ROUTES)
    if fabric:
        return
    async with TestClient(TestServer(app)) as client:
        unknown = await client.post("/api/work-ledger/no-such-route", json={})
        expected = (unknown.status, await unknown.text())
        for path in FABRIC_ROUTES:
            for headers in ({}, {"X-Internal-Secret": "x"}):
                reply = await client.post(path, json={}, headers=headers)
                assert (reply.status, await reply.text()) == expected, path


#: Registers main's route table in a fresh interpreter and prints what the fabric
#: added there: the watch handler's module (loaded at its first request, so never
#: here), and the worker-seed startup hook.
_FRESH_REGISTER = """
import sys
from aiohttp import web
from kiro_crew.dashboard import server
app = web.Application()
server._register_mcp_routes(app)
print("kiro_crew.dashboard.handlers.agent_ask_watch" in sys.modules)
print(any(getattr(h, "__module__", "") == "kiro_crew.dashboard.quiet_workers" for h in app.on_startup))
"""


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_route_registration_imports_and_hooks_no_fabric_work_off(on, tmp_path):
    """Off, registering the table imports no fabric handler module and appends no
    fabric startup hook: both are boot work main does not have. On, the watch route's
    module is not imported either (``_deferred``): only the hook is added."""
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_RUNTIME_FABRIC"}
    env["KIROCREW_HOME"] = str(tmp_path)
    if on:
        env["KIROCREW_RUNTIME_FABRIC"] = "1"
    res = subprocess.run(
        [sys.executable, "-c", _FRESH_REGISTER],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.split() == ["False", str(on)]
