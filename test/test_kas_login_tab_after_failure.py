"""What the browser tab says to do after a failed sign-in.

Google and GitHub fall back to a code, so their tab names it. A Work account has no code.
The loopback listener is real; the services are scripted, so no request leaves the host.
"""

from __future__ import annotations

import pytest
from test_kas_login_external_idp import loopback_shape  # noqa: F401 - fixture
from test_kas_login_external_idp import (
    _DISCOVERY,
    _FakeResp,
    _FakeSession,
    _get,
    _poll_until_terminal,
    _portal_leg,
    _query,
    _service,
)

_CODE = "with the code shown there"
_RETRY = "retry from the Kiro Crew dashboard"


async def _failed_exchange(tmp_path, provider: str) -> str:
    """The tab's page when the token exchange is refused."""
    session = _FakeSession(gets=[_FakeResp(200, dict(_DISCOVERY))], posts=[_FakeResp(400, {})])
    service = _service(tmp_path, session)
    begin = await service.begin_loopback(provider)
    state = _query(begin["auth_url"])["state"]
    if provider == "external_idp":
        _, location = await _get(begin["port"], "/signin/callback", _portal_leg(state))
        state = _query(location)["state"]
    query = {"code": "c", "state": state, "login_option": provider}
    _, page = await _get(begin["port"], "/oauth/callback", query)
    assert (await _poll_until_terminal(service, begin["login_id"]))["status"] == "error"
    return page


async def _wrong_address(tmp_path, provider: str) -> str:
    """The tab's page when the browser comes back to a path nobody serves."""
    service = _service(tmp_path, _FakeSession())
    begin = await service.begin_loopback(provider)
    state = _query(begin["auth_url"])["state"]
    _, page = await _get(begin["port"], "/oauth/callback/", {"state": state})
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["code"] == "loopback_wrong_address"
    return page


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [_failed_exchange, _wrong_address])
@pytest.mark.parametrize(
    "provider, says, never", [("external_idp", _RETRY, _CODE), ("google", _CODE, _RETRY)]
)
async def test_the_tab_names_a_code_only_when_there_is_one(
    tmp_path, loopback_shape, failure, provider, says, never  # noqa: F811 - the fixture
):
    page = await failure(tmp_path, provider)
    assert "could not finish" in page
    assert says in page
    assert never not in page
