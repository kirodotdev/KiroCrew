"""The Work account sign-in names a failed profile lookup, and waits 10 minutes.

The loopback listener is real. The identity provider and Kiro's profile lookup are the
scripted fake session of ``test_kas_login_external_idp``, so no request leaves the host.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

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

from kiro_crew.auth import service as service_module
from kiro_crew.auth.store import TokenStore


class _Answer(_FakeResp):
    """An answer whose body reads as the JSON Kiro sends."""

    async def text(self):
        return json.dumps(self._payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lookup, answer",
    [
        (
            [_Answer(400, {"__type": "x#AccessDeniedException"})] * 2,
            {
                "code": "profile_lookup_failed",
                "refusal": {"status": 400, "type": "AccessDeniedException"},
            },
        ),
        (
            [_Answer(429, {}), _Answer(200, {"profiles": []})],
            {"code": "profile_lookup_throttled", "refusal": {"status": 429}},
        ),
        (
            [_Answer(200, {"unexpected": 1})] * 2,
            {"code": "profile_lookup_failed", "refusal": {"status": 200}},
        ),
    ],
    ids=["refused", "throttled", "unreadable"],
)
async def test_a_failed_profile_lookup_uses_the_company_sso_codes(
    tmp_path, loopback_shape, lookup, answer  # noqa: F811 - the fixture
):
    session = _FakeSession(
        gets=[_FakeResp(200, dict(_DISCOVERY))],
        posts=[_FakeResp(200, {"access_token": "at", "refresh_token": "rt"}), *lookup],
    )
    service = _service(tmp_path, session)
    begin = await service.begin_loopback("external_idp")
    state = _query(begin["auth_url"])["state"]
    _, location = await _get(begin["port"], "/signin/callback", _portal_leg(state))
    await _get(begin["port"], "/oauth/callback", {"code": "c", "state": _query(location)["state"]})
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "error", **answer}
    assert TokenStore(tmp_path).load("external_idp") is None


@pytest.mark.asyncio
async def test_a_work_account_has_ten_minutes_and_google_keeps_five(
    tmp_path, loopback_shape  # noqa: F811 - the fixture
):
    service = _service(tmp_path, _FakeSession())
    for provider, minutes in (("external_idp", 10), ("google", 5)):
        begin = await service.begin_loopback(provider)
        left = datetime.fromisoformat(begin["expires_at"]) - datetime.now(timezone.utc)
        assert timedelta(minutes=minutes, seconds=-30) < left <= timedelta(minutes=minutes)
        await service.cancel(begin["login_id"])


@pytest.mark.asyncio
async def test_a_work_account_nobody_finishes_times_out(
    tmp_path, loopback_shape, monkeypatch  # noqa: F811 - the fixture
):
    """The listener waits by the Work account's own limit, not Google's."""
    monkeypatch.setattr(service_module, "EXTERNAL_IDP_TIMEOUT_SECS", 0.05)
    service = _service(tmp_path, _FakeSession())
    begin = await service.begin_loopback("external_idp")
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "expired", "code": "loopback_timeout"}
