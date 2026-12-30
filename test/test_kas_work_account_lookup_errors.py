"""The Work account sign-in names a failed profile lookup, and waits 10 minutes.

The loopback listener is real. The identity provider and Kiro's profile lookup are the
scripted fake session of ``test_kas_login_external_idp``, so no request leaves the host.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import aiohttp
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


class _Unreachable:
    async def __aenter__(self):
        raise aiohttp.ClientConnectionError("no route")

    async def __aexit__(self, *a):
        return False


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
    assert await _approved(tmp_path, lookup) == {"status": "error", **answer}
    assert TokenStore(tmp_path).load("external_idp") is None


@pytest.mark.asyncio
async def test_a_relay_viewer_that_is_down_is_still_named(
    tmp_path, loopback_shape, monkeypatch  # noqa: F811 - the fixture
):
    """No answer came, so there is no status to show: the text says what was not reached."""

    async def _viewer() -> str:
        return "https://management.gamma.kiro.example"

    monkeypatch.setattr(service_module, "_relay_viewer_cps_url", _viewer)
    nothing = _Answer(200, {"profiles": []})
    result = await _approved(tmp_path, [_Unreachable(), nothing, nothing])
    assert (result["status"], result["code"]) == ("error", "loopback_failed")
    assert "relay viewer control plane failed" in result["error"]
    assert TokenStore(tmp_path).load("external_idp") is None


async def _approved(tmp_path, lookup) -> dict:
    """Approve a Work account in the browser; *lookup* answers the profile requests."""
    session = _FakeSession(
        gets=[_FakeResp(200, dict(_DISCOVERY))],
        posts=[_FakeResp(200, {"access_token": "at", "refresh_token": "rt"}), *lookup],
    )
    service = _service(tmp_path, session)
    begin = await service.begin_loopback("external_idp")
    state = _query(begin["auth_url"])["state"]
    _, location = await _get(begin["port"], "/signin/callback", _portal_leg(state))
    await _get(begin["port"], "/oauth/callback", {"code": "c", "state": _query(location)["state"]})
    return await _poll_until_terminal(service, begin["login_id"])


class _FrozenDateTime(datetime):
    """The service's clock, stopped."""

    AT = datetime(2030, 1, 1, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.AT


@pytest.mark.asyncio
async def test_a_work_account_has_ten_minutes_and_google_keeps_five(
    tmp_path, loopback_shape, monkeypatch  # noqa: F811 - the fixture
):
    monkeypatch.setattr(
        service_module, "datetime", _FrozenDateTime  # flake-ok: only this module's name, undone
    )
    service = _service(tmp_path, _FakeSession())
    for provider, minutes in (("external_idp", 10), ("google", 5)):
        begin = await service.begin_loopback(provider)
        deadline = datetime.fromisoformat(begin["expires_at"])
        assert deadline == _FrozenDateTime.AT + timedelta(minutes=minutes)
        await service.cancel(begin["login_id"])


@pytest.mark.asyncio
async def test_a_work_account_nobody_finishes_times_out(
    tmp_path, loopback_shape, monkeypatch  # noqa: F811 - the fixture
):
    """The listener waits by the Work account's own limit, not Google's."""
    monkeypatch.setattr(
        service_module,
        "EXTERNAL_IDP_TIMEOUT_SECS",
        0.05,  # flake-ok: the listener must time out here, so a slow machine cannot break it
    )
    service = _service(tmp_path, _FakeSession())
    begin = await service.begin_loopback("external_idp")
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "expired", "code": "loopback_timeout"}
