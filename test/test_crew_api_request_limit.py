"""One request limit per grant across the Crew API routes that serve apps.

``crew_api_auth.judge_app_credential`` counts each request it lets in for the
credential's grant, once per request and outside ``OWN_LIMIT_ROUTES``. Past
``REQUESTS_PER_MINUTE``, or the lower number the owner set for the grant, in the last
minute the request is ``429 rate_limited`` with ``Retry-After``, and no handler runs.
"""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest
import test_crew_api_app_credential as kit
from aiohttp.test_utils import make_mocked_request
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_knowledge_terms as knowledge_terms
from kiro_crew.dashboard import crew_api_memory_terms as memory_terms

# The fixtures of the app credential tests, registered here under their own names.
audit, clock, store = kit.audit, kit.clock, kit.store

LIMIT = 3
OWNER = "U_HOST_OWNER"


@pytest.fixture
def minute(monkeypatch) -> list[float]:
    """No counted request yet, a limit of :data:`LIMIT`, and a clock the test moves."""
    now = [100.0]
    monkeypatch.setattr(crew_api_auth, "_requests", {})
    monkeypatch.setattr(crew_api_auth, "REQUESTS_PER_MINUTE", LIMIT)
    monkeypatch.setattr(crew_api_auth, "_now", lambda: now[0])
    return now


async def _models(token: str):
    return await kit._send(path="/v1/models", headers=kit._bearer(token))


async def _real_request(path: str, token: str):
    """A real request from this machine, so a second judgement of it sees the first."""
    request = make_mocked_request(
        "GET",
        path,
        headers={"Authorization": f"Bearer {token}"},
        transport=Mock(
            get_extra_info=lambda name, default=None: (
                ("127.0.0.1", 5476) if name in ("peername", "sockname") else default
            )
        ),
    )
    request._match_info = await kit._crew_api_router().resolve(request)
    return request


@pytest.mark.asyncio
async def test_a_grant_past_its_limit_is_429_until_its_oldest_request_leaves_the_minute(
    store, clock, audit, minute
) -> None:
    tokens = kit._grant(store, clock, scope="responses:write")
    for _ in range(LIMIT):
        resp, _, ran = await _models(tokens["access_token"])
        assert (resp.status, ran) == (200, True)
    minute[0] += 10
    resp, _, ran = await _models(tokens["access_token"])
    assert (resp.status, ran) == (429, False)
    assert resp.headers["Retry-After"] == "50"
    error = json.loads(resp.body)["error"]
    assert (error["type"], error["code"], error["retry_after"]) == (
        "rate_limit_error",
        "rate_limited",
        50,
    )
    row = audit.log_api_access.call_args.kwargs
    assert (row["caller"], row["outcome"], row["error"]) == (
        f"app:{tokens['grant_id']}",
        "denied",
        "rate_limited",
    )
    # The count is the grant's own: another app's grant is still served.
    other = kit._grant(store, clock, client_id="other-app", scope="responses:write")
    resp, _, ran = await _models(other["access_token"])
    assert (resp.status, ran) == (200, True)
    # Once the first requests are a minute old, the grant is served again.
    minute[0] += 50
    resp, _, ran = await _models(tokens["access_token"])
    assert (resp.status, ran) == (200, True)


@pytest.mark.asyncio
async def test_a_recheck_and_a_bot_wake_are_not_counted(store, clock, minute) -> None:
    tokens = kit._grant(store, clock, scope="bots:wake")
    token = tokens["access_token"]
    request = await _real_request("/v1/crew/info", token)
    assert await crew_api_auth.judge_app_credential(request, token) is crew_api_auth.ADMITTED
    assert await crew_api_auth.recheck_app_credential(request) is None
    assert len(crew_api_auth._requests[tokens["grant_id"]]) == 1
    for _ in range(LIMIT - 1):
        resp, _, ran = await kit._send(path="/v1/crew/info", headers=kit._bearer(token))
        assert (resp.status, ran) == (200, True)
    # The wake keeps its own hourly limits and their headers, so it is not refused here.
    resp, _, ran = await kit._send(
        path="/v1/crew/bots/helper/wake", method="POST", headers=kit._bearer(token)
    )
    assert (resp.status, ran) == (200, True)
    resp, _, ran = await kit._send(path="/v1/crew/info", headers=kit._bearer(token))
    assert (resp.status, ran) == (429, False)


@pytest.mark.asyncio
async def test_a_grant_the_owner_lowered_is_429_past_its_own_number(store, clock, minute) -> None:
    tokens = kit._grant(store, clock, scope="responses:write")
    for _ in range(2):
        resp, _, ran = await _models(tokens["access_token"])
        assert (resp.status, ran) == (200, True)
        minute[0] += 10
    # Lowered below what it made this minute: it waits until fewer than 1 are left, so
    # until its newest request, not its oldest, is a minute old.
    store.update(tokens["grant_id"], pause=False, bots=None, caller=OWNER, rate_limit=1)
    resp, _, ran = await _models(tokens["access_token"])
    assert (resp.status, ran) == (429, False)
    assert resp.headers["Retry-After"] == "50"
    assert "(1 a minute)" in json.loads(resp.body)["error"]["message"]
    # Another app's grant keeps the gateway's number.
    other = kit._grant(store, clock, client_id="other-app", scope="responses:write")
    for _ in range(LIMIT):
        resp, _, ran = await _models(other["access_token"])
        assert (resp.status, ran) == (200, True)
    assert (await _models(other["access_token"]))[0].status == 429


def test_a_grant_that_stops_calling_is_dropped_once_its_newest_request_leaves_the_minute(
    minute,
) -> None:
    assert crew_api_auth._spend_request("expired", LIMIT) is None
    minute[0] += crew_api_auth.REQUEST_WINDOW_SECS - 1
    assert crew_api_auth._spend_request("renewed", LIMIT) is None
    assert set(crew_api_auth._requests) == {"expired", "renewed"}
    minute[0] += 1
    assert crew_api_auth._spend_request("renewed", LIMIT) is None
    assert set(crew_api_auth._requests) == {"renewed"}


def test_the_consent_notices_name_the_limit() -> None:
    for notice in (knowledge_terms.NOTICE, memory_terms.NOTICE):
        assert f"search at most {crew_api_auth.REQUESTS_PER_MINUTE} times a minute" in notice
