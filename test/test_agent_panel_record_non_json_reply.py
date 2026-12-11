"""The record door's reply for a record JSON cannot carry: NaN, Infinity, a lone surrogate.

``ctx.crew_log_append`` serializes its body with a plain ``json.dumps``, which writes a
float NaN or infinity as the bare tokens ``NaN`` / ``Infinity`` -- and the gateway's
``request.json()`` parses them back. The door then refuses the record, rightly, since
the crew log stores strict JSON. What it must not do is tell the script the record is
TOO BIG and to "send fewer or shorter fields": a 20-byte record shortened to 10 bytes
fails the same way, every run, and the failure the page shows names the wrong cause.

The code stays ``record_too_large`` (pinned by
``test_a_lone_surrogate_in_a_record_is_a_refusal_not_a_crash``); the TEXT must be true.
"""

from __future__ import annotations

import json

import pytest
from agent_panel_routes_helpers import _client, _crew_log_on  # noqa: F401 -- fixture by name
from test_agent_panel_routes_record import (  # noqa: F401 -- fixture by name
    RECORD_PATH,
    _headers,
    bound_cron_fixture,
)

from kiro_crew.crew_log.projection_dashboard import CUSTOM_RECORD_BYTES

#: Bodies exactly as ``ScriptContext._post`` writes them: ``json.dumps`` of the record.
_NON_JSON_BODIES = {
    "nan": json.dumps({"type": "stock_check", "data": {"ratio": float("nan")}}),
    "inf": json.dumps({"type": "stock_check", "data": {"ratio": float("inf")}}),
    "neg_inf": json.dumps({"type": "stock_check", "data": {"low": float("-inf")}}),
    "nested_nan": json.dumps(
        {"type": "stock_check", "data": {"rows": [{"p": 1.0}, {"p": float("nan")}]}}
    ),
    "lone_surrogate": '{"type": "stock_check", "data": {"s": "\\ud83d"}}',
}


async def _post_raw(c, raw: str):
    return await c.post(
        RECORD_PATH,
        data=raw.encode("utf-8"),
        headers={**_headers(), "Content-Type": "application/json"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(_NON_JSON_BODIES))
async def test_a_record_json_cannot_carry_is_not_called_too_large(bound_cron, case):
    async with _client() as c:
        resp = await _post_raw(c, _NON_JSON_BODIES[case])
        body = await resp.json()
    assert resp.status == 400, body
    # The code a script may branch on is unchanged.
    assert body["code"] == "record_too_large"
    # The words are the cause, not a size the record is nowhere near.
    assert len(_NON_JSON_BODIES[case]) < 200
    assert f"{CUSTOM_RECORD_BYTES} bytes" not in body["error"], body["error"]
    assert "fewer or shorter" not in body["error"], body["error"]
    assert "NaN" in body["error"] and "Infinity" in body["error"], body["error"]


@pytest.mark.asyncio
async def test_a_record_that_really_is_too_large_keeps_the_size_reply(bound_cron):
    """Control: an oversized plain-JSON record is still told its size."""
    raw = json.dumps({"type": "stock_check", "data": {"blob": "n" * (CUSTOM_RECORD_BYTES + 1)}})
    async with _client() as c:
        resp = await _post_raw(c, raw)
        body = await resp.json()
    assert resp.status == 400, body
    assert body["code"] == "record_too_large"
    assert f"{CUSTOM_RECORD_BYTES} bytes" in body["error"]


@pytest.mark.asyncio
async def test_a_plain_record_still_lands(bound_cron):
    """Control: finite numbers take the ordinary path."""
    raw = json.dumps({"type": "stock_check", "data": {"ratio": 0.5}})
    async with _client() as c:
        resp = await _post_raw(c, raw)
        body = await resp.json()
    assert resp.status == 200, body
    assert body["ok"] is True
