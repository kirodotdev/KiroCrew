"""Dev Fleet health routes and the reads behind them.

``/health`` is the gateway's 15 s liveness poll and answers from the backend alone.
``/api/health`` serves the restart handshake's start identity: the ``start_id`` of the
``service`` object Kiro Crew's ``GET /api/gateway/live-target`` answers, read through
the backend's pointer provider (the broker, whose cache and single read in flight
``test_dev_fleet_gateway_routes.py`` covers). The read is never ``fresh``, an
outage answers ``null``, and the backend starts no child process for it.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from dev_fleet_app_helpers import _reset_shutdown_admission_state  # noqa: F401 - fixture
from dev_fleet_host_fixtures import backend_pointer_fixture  # noqa: F401 - fixture

from kiro_crew.apps.builtins.dev_fleet import http_api, live, runtime, server


def _service(start_id: str | None, *, active: bool = True) -> live.GatewayService:
    return live.GatewayService(
        manager="systemd" if active else None,
        active=active,
        start_id=start_id,
        reason=None if active else "the gateway does not run as a service",
        manual_restart_command="kirocrew restart",
    )


async def _health() -> tuple[int, dict]:
    resp = await http_api.api_health(make_mocked_request("GET", "/api/health"))
    return resp.status, json.loads(resp.text)


@pytest.mark.asyncio
async def test_liveness_route_answers_ok_without_any_gateway_read(monkeypatch, backend_pointer):
    run_cmd = AsyncMock(return_value=(0, "", ""))
    monkeypatch.setattr(runtime, "_run_cmd", run_cmd)

    async with TestClient(TestServer(server.create_app())) as client:
        run_cmd.reset_mock()  # app startup's own discovery is not under test
        reads_before = len(backend_pointer.reads)
        for _ in range(25):
            resp = await client.get("/health")
            assert resp.status == 200
            assert await resp.json() == {"status": "ok"}
        assert len(backend_pointer.reads) == reads_before

    run_cmd.assert_not_awaited()


@pytest.mark.asyncio
async def test_health_start_id_comes_from_the_pointer_read(monkeypatch, backend_pointer):
    run_cmd = AsyncMock(return_value=(0, "", ""))
    monkeypatch.setattr(runtime, "_run_cmd", run_cmd)
    backend_pointer.state = live.PointerState(
        live="/wt/main", staged=None, staged_cancel_available=False, service=_service("4242")
    )

    assert await _health() == (200, {"status": "ok", "start_id": "4242"})
    assert await _health() == (200, {"status": "ok", "start_id": "4242"})
    # The broker's cached answer, never a fresh read: a restart's successor reaps
    # this backend, so the next one starts with no cache.
    assert backend_pointer.reads == [False, False]
    run_cmd.assert_not_awaited()

    backend_pointer.state = live.PointerState(
        live="/wt/main", staged=None, staged_cancel_available=False, service=_service("4343")
    )
    assert await _health() == (200, {"status": "ok", "start_id": "4343"})


@pytest.mark.asyncio
async def test_health_start_id_is_null_without_an_identity(backend_pointer):
    backend_pointer.state = live.PointerState(
        live=None, staged=None, staged_cancel_available=False, service=_service(None, active=False)
    )
    assert await _health() == (200, {"status": "ok", "start_id": None})

    # A service object the broker could not read is no identity either.
    backend_pointer.state = live.PointerState(live=None, staged=None, staged_cancel_available=False)
    assert await _health() == (200, {"status": "ok", "start_id": None})


@pytest.mark.asyncio
async def test_health_start_id_is_null_while_the_pointer_read_fails(monkeypatch):
    async def _outage(fresh: bool) -> live.PointerState:
        raise live.PointerUnavailable("gateway live-target route unreachable")

    monkeypatch.setattr(live, "_POINTER_PROVIDER", _outage)

    assert await _health() == (200, {"status": "ok", "start_id": None})
