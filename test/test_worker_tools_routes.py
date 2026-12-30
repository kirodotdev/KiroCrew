"""A session holding the injected worker mount, sent through a real ledger route.

``test_worker_tools_mount.TestConductorRoutes`` asks ``_refuse_worker_tools_only``
directly; this drives the route handler, so the refusal is pinned at its call site
in ``work_ledger_caller._caller_key`` (rfc-dispatched-agent-worker-tools.md §6.2).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from session_control_helpers import _key, _slot

from kiro_crew import worker_tools
from kiro_crew.dashboard.handlers import work_ledger as routes


@pytest.fixture(autouse=True)
def _open_ledger_routes(_floor_monkeypatch):
    """Every earlier gate passes, so the worker-tools refusal is the one that answers."""

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    worker_tools.reset_for_tests()
    _floor_monkeypatch.setattr(routes, "_recognize_session", _recognized)
    _floor_monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    yield
    worker_tools.reset_for_tests()


def _req(state, sk: str, body: Any) -> web.Request:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(
        "POST", "/api/work-ledger/record", app=app, headers={"X-Session-Key": sk}
    )
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


def test_a_mounted_session_is_refused_the_record_route(tmp_path):
    state = _make_state(tmp_path)
    worker = _slot(state, "chat-w")
    worker_tools.record_mount(_key(worker), worker_tools.WORKER_TOOLS)

    resp = asyncio.run(
        routes.api_work_ledger_record(
            _req(state, _key(worker), {"action": "goal", "goal": "g", "round": 1})
        )
    )

    assert resp.status == 403
    assert json.loads(resp.text)["code"] == "worker_tools_only"
