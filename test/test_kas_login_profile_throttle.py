"""A rate-limited Kiro profile lookup ends a company sign-in under its own code.

The device code is already redeemed when the lookup runs, so a refusal there
throws an approved token away, and the person is told which refusal it was. The
network is a scripted session keyed by host; no test sleeps.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import aiohttp
import pytest
from test_kas_login_service import (
    _EU_CPS,
    _GAMMA_CPS,
    _US_CPS,
    _begin_oidc,
    _FailingResp,
    _FakeResp,
    _page,
)

from kiro_crew.auth.login import control_plane
from kiro_crew.auth.service import KasLoginService, UnknownLoginError
from kiro_crew.auth.store import TokenStore
from kiro_crew.testing.wait import await_until, finished

_ARN = "arn:aws:codewhisperer:us-east-1:111122223333:profile/AAAAAAAAAAAA"
_START = "https://acme.awsapps.com/start"
_ACCESS_TOKEN = "at-throttle-secret"
_LISTED = {"profiles": [{"arn": _ARN, "profileName": "Alpha"}]}
_THROTTLING_BODY = {
    "__type": "com.example.service#ThrottlingException",
    "message": "Too many requests, please wait before trying again.",
}


class _Resp:
    """One control-plane answer with a JSON body, as aiohttp hands it over."""

    def __init__(self, status: int, payload: dict):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, *, content_type: str | None = "application/json"):
        return self._payload

    async def text(self):
        return json.dumps(self._payload)


def _throttled() -> _Resp:
    return _Resp(429, {"message": "slow down"})


class _CutOffResp(_Resp):
    """An answer whose status arrives and whose body breaks off mid-read."""

    async def text(self):
        raise aiohttp.ClientPayloadError("response payload is not completed")

    async def json(self, *, content_type: str | None = "application/json"):
        raise aiohttp.ClientPayloadError("response payload is not completed")


class _HeldResp(_Resp):
    """An answer that says when its request arrived and waits to be released."""

    def __init__(self, status: int, payload: dict):
        super().__init__(status, payload)
        self.arrived = asyncio.Event()
        self.release = asyncio.Event()

    async def __aenter__(self):
        self.arrived.set()
        await self.release.wait()
        return self


class _HostSession:
    """Scripted answers per control-plane host; a host's last answer repeats.

    Any other URL is the SSO-OIDC token call, answered with an approved token.
    """

    def __init__(self, by_host: dict[str, list]):
        self._by_host = {url: list(answers) for url, answers in by_host.items()}
        self.calls: list[str] = []
        self.sent: list[tuple[str, object]] = []
        self.closed = False

    def post(self, url, *, json=None, headers=None, proxy=None):  # noqa: A002
        self.calls.append(url)
        self.sent.append((url, json))
        if url not in self._by_host:
            return _FakeResp(200, {"accessToken": _ACCESS_TOKEN, "expiresIn": 3600})
        answers = self._by_host[url]
        return answers.pop(0) if len(answers) > 1 else answers[0]

    async def close(self):
        return None


async def _sign_in(tmp_path, monkeypatch, us: list, eu: list | None = None):
    """Poll one approved company sign-in; its answer, the session, and a re-poll."""
    session = _HostSession({_US_CPS: us, _EU_CPS: eu or [_page([])]})
    service = KasLoginService(TokenStore(tmp_path), session=session)
    begin = await _begin_oidc(service, monkeypatch, "idc", start_url=_START)
    answer = await service.poll_device(begin["login_id"])
    return answer, session, lambda: service.poll_device(begin["login_id"])


def _stored_arn(tmp_path) -> str | None:
    saved = TokenStore(tmp_path).resolve()
    return saved.profile_arn if saved else None


@pytest.mark.parametrize(
    "refusal",
    [
        _throttled(),
        _Resp(400, _THROTTLING_BODY),
        _Resp(503, _THROTTLING_BODY),
        _CutOffResp(429, {}),
    ],
    ids=[
        "http-429",
        "throttling-exception-on-400",
        "throttling-exception-on-503",
        "http-429-body-cut-off",
    ],
)
@pytest.mark.asyncio
async def test_a_rate_limited_lookup_ends_the_sign_in_as_throttled_and_is_not_asked_again(
    tmp_path, monkeypatch, refusal
):
    answer, session, repoll = await _sign_in(tmp_path, monkeypatch, us=[refusal])
    assert (answer["status"], answer["code"]) == ("error", "profile_lookup_throttled")
    assert session.calls.count(_US_CPS) == 1
    assert session.calls.count(_EU_CPS) == 1
    assert _stored_arn(tmp_path) is None
    with pytest.raises(UnknownLoginError):
        await repoll()


@pytest.mark.asyncio
async def test_a_profile_on_another_host_signs_in_past_a_rate_limited_one(tmp_path, monkeypatch):
    answer, _, _ = await _sign_in(
        tmp_path, monkeypatch, us=[_Resp(400, _THROTTLING_BODY)], eu=[_Resp(200, _LISTED)]
    )
    assert answer == {"status": "authorized", "provider": "Enterprise"}
    assert _stored_arn(tmp_path) == _ARN


_REFUSED = _Resp(403, {"message": "no"})
_MALFORMED = _Resp(200, {"profiles": "not a list"})


@pytest.mark.parametrize(
    ("us", "eu"),
    [
        ([_throttled()], [_REFUSED]),
        ([_throttled()], [_MALFORMED]),
        ([_throttled()], [_FailingResp(asyncio.TimeoutError())]),
        ([_throttled()], [_FailingResp(aiohttp.ClientConnectionError("reset"))]),
        # The login region's host answers first; the throttled one may hold the profile.
        ([_REFUSED], [_throttled()]),
        ([_MALFORMED], [_throttled()]),
    ],
    ids=[
        "limit-then-refusal",
        "limit-then-malformed",
        "limit-then-timeout",
        "limit-then-connection-error",
        "refusal-then-limit",
        "malformed-then-limit",
    ],
)
@pytest.mark.asyncio
async def test_a_page_refused_as_rate_limited_names_the_failure_whatever_else_fails(
    tmp_path, monkeypatch, us, eu
):
    answer, _, repoll = await _sign_in(tmp_path, monkeypatch, us=us, eu=eu)
    assert (answer["status"], answer["code"]) == ("error", "profile_lookup_throttled")
    with pytest.raises(UnknownLoginError):
        await repoll()


@pytest.mark.asyncio
async def test_a_rate_limited_later_page_names_the_failure_and_is_not_asked_again():
    first_page = _Resp(200, {"profiles": [], "nextToken": "page-2"})
    session = _HostSession({_US_CPS: [first_page, _throttled()], _EU_CPS: [_page([])]})
    with pytest.raises(control_plane.ControlPlaneThrottled):
        await control_plane.list_available_profiles("at", region="us-east-1", session=session)
    tokens = [body.get("nextToken") for url, body in session.sent if url == _US_CPS]
    assert tokens == [None, "page-2"]


@pytest.mark.asyncio
async def test_a_throttled_relay_viewer_host_still_names_the_failure():
    session = _HostSession({_GAMMA_CPS: [_throttled()], _US_CPS: [_page([])], _EU_CPS: [_page([])]})
    with pytest.raises(control_plane.ControlPlaneThrottled):
        await control_plane.list_available_profiles(
            "at", region="us-east-1", session=session, viewer_cps_url=_GAMMA_CPS
        )
    assert session.calls == [_GAMMA_CPS, _US_CPS, _EU_CPS]


@pytest.mark.parametrize(
    "refusal",
    [
        _REFUSED,
        _Resp(400, {"__type": "com.example.service#ValidationException", "message": "no"}),
        _Resp(400, {"message": "no"}),
    ],
    ids=["http-403", "http-400-another-error-type", "http-400-no-error-type"],
)
@pytest.mark.asyncio
async def test_a_refusal_that_is_not_a_rate_limit_is_not_named_one(tmp_path, monkeypatch, refusal):
    answer, session, _ = await _sign_in(tmp_path, monkeypatch, us=[refusal])
    assert (answer["status"], answer["code"]) == ("error", "profile_lookup_failed")
    assert session.calls.count(_US_CPS) == 1


@pytest.mark.asyncio
async def test_a_second_poll_during_the_lookup_is_pending_and_never_presents_the_code_again(
    tmp_path, monkeypatch
):
    held = _HeldResp(200, _LISTED)
    session = _HostSession({_US_CPS: [held], _EU_CPS: [_page([])]})
    service = KasLoginService(TokenStore(tmp_path), session=session)
    begin = await _begin_oidc(service, monkeypatch, "idc", start_url=_START)
    login_id = begin["login_id"]
    first = asyncio.create_task(service.poll_device(login_id))
    try:
        await await_until(held.arrived, what="the lookup request to arrive")
        calls_before = list(session.calls)
        second = await finished(service.poll_device(login_id), "the second poll")
        assert second == {"status": "pending"}
        assert session.calls == calls_before
        # The code expiring during the lookup changes nothing: the poll in flight
        # redeemed it in time, so neither a poll nor a new login's sweep of
        # expired entries may drop this one.
        service._pending[login_id].auth.expires_at = datetime.now(timezone.utc) - timedelta(
            seconds=1
        )
        late = await finished(service.poll_device(login_id), "the poll after the code expired")
        assert late == {"status": "pending"}
        await finished(
            _begin_oidc(service, monkeypatch, "idc", start_url=_START), "a new login's start"
        )
        assert login_id in service._pending
    finally:
        held.release.set()
        answer = await await_until(first, what="the first poll to finish")
    assert answer == {"status": "authorized", "provider": "Enterprise"}
    assert _stored_arn(tmp_path) == _ARN


@pytest.mark.asyncio
async def test_no_log_line_of_a_throttled_lookup_carries_the_token(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    await _sign_in(tmp_path, monkeypatch, us=[_throttled()])
    assert caplog.records
    assert _ACCESS_TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_a_refusal_logs_its_status_and_error_type_and_none_of_its_body(
    tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    refused = {"__type": "com.example#AccessDeniedException", "message": "body-text-marker"}
    await _sign_in(
        tmp_path, monkeypatch, us=[_Resp(400, _THROTTLING_BODY)], eu=[_Resp(403, refused)]
    )
    assert "HTTP 400 ThrottlingException" in caplog.text
    assert "HTTP 403 AccessDeniedException" in caplog.text
    assert "body-text-marker" not in caplog.text
    assert _THROTTLING_BODY["message"] not in caplog.text


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        ('{"__type": "ThrottlingException"}', "ThrottlingException"),
        ('{"__type": "com.example#ThrottlingException:http://x/"}', "ThrottlingException"),
        ('{"__type": "a name with spaces"}', ""),
        ('{"__type": "com.example#Throttling Exception: too many"}', ""),
        ('{"__type": "7Throttling"}', ""),
        ('{"__type": "' + "A" * 129 + '"}', ""),
        ('{"__type": 7}', ""),
        ('["__type"]', ""),
        ("not json", ""),
        ("", ""),
    ],
)
def test_the_error_type_is_a_bare_name_or_nothing(body, kind):
    assert control_plane._error_type(body) == kind
