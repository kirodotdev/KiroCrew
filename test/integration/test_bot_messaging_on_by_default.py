"""Kiro bot messaging on a fresh install, where its preview is on by default.

While its chat server starts, its routes answer 503 "bot messaging is starting";
once it runs, an unknown id answers 404 like any other route.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.integration

UNKNOWN = "/v1/crew/bot-messaging/conversations/no-such-conversation/messages"


async def _get(gw, path: str) -> tuple[int, dict]:
    resp = await gw.request("GET", path, timeout=FALLBACK_TIMEOUT_SECS)
    try:
        return resp.status, json.loads(await resp.read() or b"{}")
    finally:
        resp.release()


@pytest.mark.asyncio
async def test_an_unknown_id_is_404_once_the_server_runs(gateway_boot) -> None:
    async with gateway_boot() as gw:
        # 503 is allowed only until the server listens: before its start runs, or
        # while it starts.
        status, body = await _get(gw, UNKNOWN)
        assert status in (503, 404), body

        async def connected() -> bool:
            code, doc = await _get(gw, "/v1/crew/bot-messaging/status")
            return code == 200 and doc.get("connected") is True

        await async_wait_until(connected, describe=lambda: "bot messaging connected")
        status, body = await _get(gw, UNKNOWN)
        assert status == 404, body
        assert body["error"]["code"] == "not_found", body
