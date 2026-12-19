"""A Task Runner result chat can subscribe to a resource while its own tab is open.

``api_resource_subscribe`` admits a ``taskrunner:<task>:chat:<token>`` key when
that own ``task-review-<token>`` tab is open, since wake delivery and close
retirement now resolve it; a key with no open tab, a channel and a cron session
stay refused.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.dashboard.handlers import resource_subscriptions as routes
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.mcp_gateway.resource_subscription_store import ResourceSubscriptionStore
from kiro_crew.mcp_gateway.resource_subscriptions import ResourceSubscriptionService

SERVER = "fake"
URI = "crux://reviews/CR-9"
TASK_REVIEW = "task-review-tok"
TASK_KEY = "taskrunner:task-7c2e:chat:tok"


@pytest.fixture(autouse=True)
def _clean_service() -> Iterator[None]:
    rs._UNRETIRED.clear()
    yield
    rs.set_active_service(None)
    rs._UNRETIRED.clear()


@pytest.fixture
def switch(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = SimpleNamespace(
        mcp_gateway=SimpleNamespace(resource_subscriptions=SimpleNamespace(enabled=True))
    )
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)


@pytest.fixture
def recognized(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _ok(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _ok)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *_a: False)


async def _offline_service(tmp_path: Path) -> ResourceSubscriptionService:
    store = ResourceSubscriptionStore(tmp_path / "subs.json")
    settings = McpResourceSubscriptionsConfig(enabled=True)
    service = ResourceSubscriptionService(
        store=store, socket_path=lambda: None, sink=rs.RecordingSink(), settings=lambda: settings
    )
    started = McpResourceSubscriptionsConfig(enabled=False)
    service._settings = lambda: started
    await service.start()
    service._settings = lambda: settings
    rs.set_active_service(service)
    return service


def _request(sk: str, state: Any) -> web.Request:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(
        "POST", "/api/resource-subscriptions", app=app, headers={"X-Session-Key": sk}
    )
    req["internal_auth"] = True
    req["peer_verified"] = True
    req.json = AsyncMock(return_value={"server": SERVER, "uri": URI, "instruction": "check it"})
    return req


async def _call(handler: Any, sk: str, state: Any) -> dict[str, Any]:
    resp = await handler(_request(sk, state))
    return json.loads(resp.text)


@pytest.mark.asyncio
async def test_a_task_review_result_chat_can_subscribe_while_its_tab_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: None, recognized: None
) -> None:
    service = await _offline_service(tmp_path)
    slot = SimpleNamespace(key=TASK_REVIEW, linked_session_key=TASK_KEY)
    state = SimpleNamespace(
        _slots={TASK_REVIEW: slot}, get_slot=lambda n: slot if n == TASK_REVIEW else None
    )
    seen: list[str] = []

    async def _fake_subscribe(
        session_key: str, server: str, uri: str, *, instruction: str = ""
    ) -> dict[str, Any]:
        seen.append(session_key)
        return {"result": {}}

    monkeypatch.setattr(service, "subscribe", _fake_subscribe)
    monkeypatch.setattr(
        service, "subscription", lambda *_a: SimpleNamespace(id="rsub_task000000000")
    )
    got = await _call(routes.api_resource_subscribe, TASK_KEY, state)
    assert got == {"ok": True, "id": "rsub_task000000000", "server_result": {}}
    assert seen == [TASK_KEY]


@pytest.mark.asyncio
async def test_a_task_review_result_chat_with_no_open_tab_is_refused(
    tmp_path: Path, switch: None, recognized: None
) -> None:
    service = await _offline_service(tmp_path)
    state = SimpleNamespace(_slots={}, get_slot=lambda _n: None)
    got = await _call(routes.api_resource_subscribe, TASK_KEY, state)
    assert got["refused"] == "no_dashboard_slot", got
    assert service.records(TASK_KEY) == []
