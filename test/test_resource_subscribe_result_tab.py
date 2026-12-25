"""A Task Runner result chat is refused a resource subscription, open tab or not.

``api_resource_subscribe`` stays ``dashboard:`` session only: a Task Runner
result chat's close does not retire its ``taskrunner:`` records yet, so an
attested ``taskrunner:<task>:chat:<token>`` key is refused with
``no_dashboard_slot`` even while its own ``task-review-<token>`` tab is open.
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
@pytest.mark.parametrize("open_tab", [True, False], ids=["open-tab", "no-tab"])
async def test_a_task_review_result_chat_is_refused_a_resource_subscription(
    tmp_path: Path, switch: None, recognized: None, open_tab: bool
) -> None:
    service = await _offline_service(tmp_path)
    slot = SimpleNamespace(key=TASK_REVIEW, linked_session_key=TASK_KEY)
    state = SimpleNamespace(
        _slots={TASK_REVIEW: slot} if open_tab else {},
        get_slot=lambda n: slot if open_tab and n == TASK_REVIEW else None,
    )
    got = await _call(routes.api_resource_subscribe, TASK_KEY, state)
    assert got["refused"] == "no_dashboard_slot", got
    assert service.records(TASK_KEY) == []
