"""``POST /api/v1/crew/schedule-deliveries``: who may deliver, and the contract's shapes.

The cloud scheduler that delivers runs codes to these shapes, so they are pinned
here: the request ``{job_id, occurrence, delivery_id}``, ``200`` / ``202`` / ``503``
and the result values. Only the host's own signed session may deliver.

Synthetic data only; no network.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any, AsyncIterator

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cron_service.service.delivery import DeliveryAnswer, OccurrenceRefused
from kiro_crew.dashboard.handlers import schedule_deliveries

_PATH = "/api/v1/crew/schedule-deliveries"
_BODY = {"job_id": "ab12cd34", "occurrence": "2026-12-22T19:00:00Z", "delivery_id": "exec-1"}
_BOX = {"user": "local-app", "app": "", "auth_token": "signed.session"}


class _Crons:
    def __init__(self, answer: DeliveryAnswer | Exception) -> None:
        self.answer = answer
        self.calls: list[tuple[str, float, str]] = []

    async def run_delivered(
        self, job_id: str, occurrence: float, delivery_id: str
    ) -> DeliveryAnswer:
        self.calls.append((job_id, occurrence, delivery_id))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


async def _client(crons: _Crons | None, caller: dict[str, Any]) -> TestClient:
    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        for key, value in caller.items():
            request[key] = value
        return await handler(request)

    app = web.Application(middlewares=[auth])
    app["state"] = SimpleNamespace(crons=crons, owner_id="")
    app.router.add_post(_PATH, schedule_deliveries.api_cron_schedule_delivery)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@contextlib.asynccontextmanager
async def _box() -> AsyncIterator[tuple[TestClient, _Crons]]:
    crons = _Crons(DeliveryAnswer("ran"))
    client = await _client(crons, _BOX)
    try:
        yield client, crons
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller",
    [
        {"user": "local-app", "internal_auth": True, "auth_token": ""},
        {"user": "local-app", "app": "someapp", "auth_token": "signed.app"},
        {"user": "local-app", "app": "", "auth_token": "", "auth_tailnet_direct": True},
        {"user": "teammate@example.com", "app": "", "auth_token": "signed.session"},
        {"user": "local-app", "app": "", "auth_token": ""},
    ],
    ids=["internal_secret", "app_token", "tailnet_peer", "teammate", "no_token"],
)
async def test_only_the_box_session_may_deliver(caller: dict[str, Any]) -> None:
    crons = _Crons(DeliveryAnswer("ran"))
    client = await _client(crons, caller)
    try:
        resp = await client.post(_PATH, json=_BODY)
        assert resp.status == 403
        assert crons.calls == []
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "status", "body"),
    [
        (DeliveryAnswer("ran"), 200, {"result": "ran"}),
        (DeliveryAnswer("already_ran"), 200, {"result": "already_ran"}),
        (DeliveryAnswer("running"), 200, {"result": "running"}),
        (DeliveryAnswer("skipped", "paused"), 200, {"result": "skipped", "reason": "paused"}),
        (DeliveryAnswer("missed", "late"), 200, {"result": "missed", "reason": "late"}),
        (
            DeliveryAnswer("skipped", "dispatch_timer"),
            200,
            {"result": "skipped", "reason": "dispatch_timer"},
        ),
        (DeliveryAnswer("queued"), 202, {"result": "queued"}),
        (
            DeliveryAnswer("retry", "store_busy"),
            503,
            {"result": "retry", "reason": "store_busy", "code": "schedule_delivery_retry"},
        ),
    ],
)
async def test_each_result_has_its_status(
    answer: DeliveryAnswer, status: int, body: dict[str, str]
) -> None:
    crons = _Crons(answer)
    client = await _client(crons, _BOX)
    try:
        resp = await client.post(_PATH, json=_BODY)
        assert (resp.status, await resp.json()) == (status, body)
        if status == 503:
            assert resp.headers["Retry-After"] == "1"
        assert crons.calls == [("ab12cd34", 1797966000.0, "exec-1")]
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "occurrence",
    ["2026-12-22T19:00:00+00:00", "2026-12-22T19:00:00.000Z", "2026-12-22T19:00:00z"],
)
async def test_every_utc_spelling_is_the_same_instant(occurrence: str) -> None:
    async with _box() as (client, crons):
        resp = await client.post(_PATH, json={**_BODY, "occurrence": occurrence})
        assert resp.status == 200
        assert crons.calls[0][1] == 1797966000.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"occurrence": "2026-12-22T19:00:00"},  # no offset
        {"occurrence": "2026-12-22T11:00:00-08:00"},  # not UTC
        {"occurrence": "tomorrow"},
        {"occurrence": 1797966000},
        {"job_id": "../etc"},
        {"job_id": ""},
        {"delivery_id": ""},
        {"delivery_id": "x" * 257},
        {"delivery_id": None},
    ],
)
async def test_a_malformed_request_is_refused_before_the_service(change: dict[str, Any]) -> None:
    async with _box() as (client, crons):
        resp = await client.post(_PATH, json={**_BODY, **change})
        assert resp.status == 400
        assert crons.calls == []


@pytest.mark.asyncio
async def test_a_body_that_is_not_an_object_is_refused() -> None:
    async with _box() as (client, crons):
        resp = await client.post(_PATH, json=["x"])
        assert resp.status == 400
        assert crons.calls == []


@pytest.mark.asyncio
async def test_a_far_future_occurrence_is_a_400() -> None:
    client = await _client(_Crons(OccurrenceRefused("ahead")), _BOX)
    try:
        resp = await client.post(_PATH, json=_BODY)
        assert resp.status == 400
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_no_cron_service_yet_answers_retry() -> None:
    client = await _client(None, _BOX)
    try:
        resp = await client.post(_PATH, json=_BODY)
        assert (resp.status, (await resp.json())["result"]) == (503, "retry")
    finally:
        await client.close()
