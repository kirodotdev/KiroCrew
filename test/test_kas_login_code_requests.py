"""What every request of a sign-in with a code shares: the proxy lookup and AWS's refusals."""

from __future__ import annotations

import json
import threading

import pytest
from test_kas_login_service import _FakeResp, _FakeSession

from kiro_crew.auth.login import builder_id, device
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import SocialProvider, TokenStore

_PAGE = "https://stand-in.example/device"
_CODES = {
    "deviceCode": "d",
    "userCode": "ABCD-EFGH",
    "verificationUri": _PAGE,
    "verificationUriComplete": _PAGE + "?c",
}
_CLIENT = {"clientId": "cid", "clientSecret": "csec"}
_AWS_TOKEN = {"accessToken": "at", "refreshToken": "rt", "expiresIn": 3600}
_SOCIAL_TOKEN = {"status": "authorized", "profileArn": "arn:x", **_AWS_TOKEN}


@pytest.mark.parametrize(
    "provider, answers, token",
    [
        ("builder_id", [_CLIENT, _CODES], _AWS_TOKEN),
        ("google", [_CODES], _SOCIAL_TOKEN),
    ],
)
@pytest.mark.asyncio
async def test_every_request_looks_up_the_proxy_off_the_event_loop(
    tmp_path, monkeypatch, provider, answers, token
):
    threads: list[int] = []
    for module in ("service", "login.builder_id", "login.device"):
        monkeypatch.setattr(
            f"kiro_crew.auth.{module}.resolve_proxy",
            lambda _url: threads.append(threading.get_ident()),
        )
    session = _FakeSession([_FakeResp(200, a) for a in (*answers, token, token)])
    service = KasLoginService(TokenStore(tmp_path), session=session)
    begin = await service.begin_device(provider)
    auth = service._pending[begin["login_id"]].auth
    assert (await service.poll_device(begin["login_id"]))["status"] == "authorized"
    # The shell command's own poll.
    if provider == "builder_id":
        client = builder_id.RegisteredClient("cid", "csec")
        await builder_id.poll_token(client, auth, region="us-east-1", session=session)
    else:
        await device.poll_device_token(auth, SocialProvider.GOOGLE, session=session)
    assert len(threads) == len(session.calls) == len(answers) + 2
    assert threading.get_ident() not in threads


class _Unreadable(_FakeResp):
    async def text(self):
        return b"\xff".decode()


@pytest.mark.parametrize(
    "refusal, says",
    [
        (
            _FakeResp(401, {"error": "invalid_client", "message": "private words"}),
            " invalid_client",
        ),
        (_FakeResp(400, {"error": "private words, not a name"}), ""),
        (_FakeResp(503, "private words"), ""),
        (_FakeResp(503, json.dumps(["private words"])), ""),
        (_Unreadable(407, None), ""),
    ],
)
@pytest.mark.asyncio
async def test_a_refusal_keeps_the_status_and_the_name_only(refusal, says):
    with pytest.raises(builder_id.BuilderIdAuthError) as registering:
        await builder_id.register_client("us-east-1", session=_FakeSession([refusal]))
    assert str(registering.value) == f"RegisterClient failed: HTTP {refusal.status}{says}"
    client = builder_id.RegisteredClient("cid", "csec")
    with pytest.raises(builder_id.BuilderIdAuthError) as asking:
        await builder_id.start_device_authorization(
            client, region="us-east-1", session=_FakeSession([refusal])
        )
    assert str(asking.value) == f"StartDeviceAuthorization failed: HTTP {refusal.status}{says}"
