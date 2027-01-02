"""An in-gateway owner action route that raises an HTTP error answers like one that returns."""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from kiro_crew.apps import owner_action_calls


class _Registry:
    def __init__(self, exc: web.HTTPException) -> None:
        self.exc = exc

    async def call_owner_action(self, app: str, path: str, request: Any) -> web.Response:
        raise self.exc


def test_a_raised_http_error_is_the_routes_status_and_body() -> None:
    exc = web.HTTPConflict(
        text='{"code": "busy", "error": "in use"}', content_type="application/json"
    )
    answer = asyncio.run(
        owner_action_calls._in_gateway(_Registry(exc), "fleet-app", "/own", {"owner_action": {}})
    )
    assert answer == (409, {"code": "busy", "error": "in use"})


def test_a_raised_http_error_without_json_is_its_status_and_an_empty_body() -> None:
    answer = asyncio.run(
        owner_action_calls._in_gateway(
            _Registry(web.HTTPNotFound()), "fleet-app", "/own", {"owner_action": {}}
        )
    )
    assert answer == (404, {})
