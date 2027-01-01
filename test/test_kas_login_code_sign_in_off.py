"""A sign-in made with a code filters profiles whose organization turned codes off.

The control plane is a fake that answers by request target, so a profile list and each
profile's own setting are told apart whatever order they are asked in.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import aiohttp
import pytest
from test_kas_login_service import _begin_oidc, _FakeResp

from kiro_crew import cli_kas_login
from kiro_crew.auth.login import control_plane, device_code_setting
from kiro_crew.auth.login.device_code_setting import CODE_SIGN_IN_EXTRA_KEY
from kiro_crew.auth.login.profile_listing import ProfileListed
from kiro_crew.auth.service import KasLoginService, ProfileChoiceUnavailable
from kiro_crew.auth.store import KasToken, TokenStore

_US = "arn:aws:codewhisperer:us-east-1:111122223333:profile/USUSUSUSUSUS"
_FRA = "arn:aws:codewhisperer:eu-central-1:111122223333:profile/FRAFRAFRAFRA"
_START = "https://acme.awsapps.com/start"
_OFF = {"optInFeatures": {"deviceCodeSignIn": {"toggle": "OFF"}}}
_ON = {"optInFeatures": {"deviceCodeSignIn": {"toggle": "ON"}}}


class _Resp(_FakeResp):
    """A response whose body can also be read as a stream."""

    @property
    def content(self):
        return self

    async def iter_chunked(self, _size):
        yield (await self.text()).encode()


def _setting(value: object) -> _Resp:
    """An effective-settings answer that sets sign-in with a code to *value*."""
    entry = {
        "key": "device_code_sign_in.enabled",
        "value": json.dumps(value),
        "source": "profile#x",
        "composeBehavior": "locked",
    }
    body = {"policy": "", "configuration": [entry]}
    return _Resp(200, {"enterpriseManagementStatus": "ENABLED", "manifest": {}, "body": body})


_UNSET = _Resp(200, {"enterpriseManagementStatus": "DISABLED"})


class _ControlPlane:
    """Lists *profiles* at their Region's host and answers *settings* per ARN."""

    closed = False

    def __init__(self, profiles: list[dict], settings: dict[str, object] | None = None):
        self.profiles = profiles
        self.settings = settings or {}
        self.setting_calls: list[tuple[str, dict, dict]] = []
        self.list_down: str = ""

    def post(self, url, *, json=None, headers=None, proxy=None, allow_redirects=True):  # noqa: A002
        if url.endswith("/token"):
            return _Resp(200, {"accessToken": "at", "refreshToken": "rt", "expiresIn": 3600})
        if headers["X-Amz-Target"].endswith("ListAvailableProfiles"):
            if self.list_down and self.list_down in url:
                return _Resp(500, {})
            here = [p for p in self.profiles if control_plane.profile_region(p["arn"]) in url]
            return _Resp(200, {"profiles": here})
        assert headers["X-Amz-Target"] == control_plane.SETTINGS_TARGET
        assert allow_redirects is False
        self.setting_calls.append((url, json, headers))
        answer = self.settings.get(json["profileArn"], _UNSET)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def close(self):
        self.closed = True


def _p(arn: str, name: str, flag: dict | None = None) -> dict:
    return {"arn": arn, "profileName": name, **(flag or {})}


async def _approved(tmp_path, monkeypatch, plane: _ControlPlane):
    """The first poll of a Company SSO code sign-in the person has approved."""
    service = KasLoginService(TokenStore(tmp_path), session=plane)
    begin = await _begin_oidc(service, monkeypatch, "idc", start_url=_START)
    return service, begin["login_id"], await service.poll_device(begin["login_id"])


def _stored(tmp_path) -> KasToken | None:
    return TokenStore(tmp_path).resolve()


# --- signing in ----------------------------------------------------------------


@pytest.mark.parametrize("flag, setting", [(_OFF, None), (_OFF, _UNSET), (None, _setting(False))])
@pytest.mark.asyncio
async def test_one_of_two_profiles_with_codes_off_is_never_taken_or_offered(
    tmp_path, monkeypatch, flag, setting
):
    settings = {_US: setting} if setting else {}
    plane = _ControlPlane([_p(_US, "US", flag), _p(_FRA, "Frankfurt")], settings)
    service, login_id, result = await _approved(tmp_path, monkeypatch, plane)
    assert (result["status"], result["hidden_profiles"]) == ("authorized", 1)
    assert login_id not in service._pending
    assert _stored(tmp_path).profile_arn == _FRA
    # Each profile is asked about in its own Region.
    assert sorted(url for url, _, _ in plane.setting_calls) == [
        "https://management.eu-central-1.kiro.dev/",
        "https://management.us-east-1.kiro.dev/",
    ]


@pytest.mark.parametrize("changing", [False, True])
@pytest.mark.parametrize("viewer", ["listed", "empty", "down", "wrong-partition"])
@pytest.mark.asyncio
async def test_settings_use_only_the_viewer_that_supplied_the_listing(
    tmp_path, monkeypatch, changing, viewer
):
    from kiro_crew.auth import service as service_module

    viewer_url = (
        "https://management.us-gov-west-1.kiro.dev/"
        if viewer == "wrong-partition"
        else "https://viewer.example/"
    )

    async def _viewer():
        return viewer_url

    monkeypatch.setattr(service_module, "_relay_viewer_cps_url", _viewer)
    listed_urls = []

    class _ViewerPlane(_ControlPlane):
        def post(self, url, **kwargs):
            headers = kwargs.get("headers") or {}
            if headers.get("X-Amz-Target", "").endswith("ListAvailableProfiles"):
                listed_urls.append(url)
                if url == viewer_url:
                    assert viewer != "wrong-partition"
                    if viewer == "down":
                        return _Resp(500, {})
                    return _Resp(200, {"profiles": self.profiles if viewer == "listed" else []})
            return super().post(url, **kwargs)

    plane = _ViewerPlane([_p(_US, "US"), _p(_FRA, "Frankfurt")])
    if changing:
        _sign_in(tmp_path, with_code=True)
        await KasLoginService(TokenStore(tmp_path), session=plane).begin_profile_choice()
    else:
        await _approved(tmp_path, monkeypatch, plane)
    expected = (
        [viewer_url, viewer_url]
        if viewer == "listed"
        else [
            control_plane.control_plane_url("us-east-1"),
            control_plane.control_plane_url("eu-central-1"),
        ]
    )
    assert sorted(url for url, _, _ in plane.setting_calls) == sorted(expected)
    assert all(url in listed_urls for url, _, _ in plane.setting_calls)


@pytest.mark.parametrize("flag, setting", [(_OFF, _UNSET), (None, _setting(False))])
@pytest.mark.asyncio
async def test_the_only_profile_with_codes_off_is_refused_and_nothing_is_stored(
    tmp_path, monkeypatch, flag, setting
):
    plane = _ControlPlane([_p(_US, "US", flag)], {_US: setting})
    service, login_id, result = await _approved(tmp_path, monkeypatch, plane)
    assert result == {"status": "error", "code": "device_code_sign_in_off"}
    assert _stored(tmp_path) is None
    assert login_id not in service._pending


@pytest.mark.parametrize(
    "answer, allowed",
    [(_setting(False), False), (_setting(True), True), (_UNSET, True), (_Resp(503, {}), True)],
)
@pytest.mark.asyncio
async def test_a_registered_profile_reads_only_its_own_setting(
    tmp_path, monkeypatch, caplog, answer, allowed
):
    from kiro_crew.auth import service as service_module
    from kiro_crew.auth.login.endpoints import IdcProfile

    class PinnedPlane(_ControlPlane):
        def post(self, url, **kwargs):
            target = (kwargs.get("headers") or {}).get("X-Amz-Target", "")
            assert not target.endswith("ListAvailableProfiles")
            return super().post(url, **kwargs)

    plane = PinnedPlane([], {_US: answer})
    service = KasLoginService(TokenStore(tmp_path), session=plane)
    begin = await _begin_oidc(service, monkeypatch, "idc", start_url=_START)
    pinned = IdcProfile(scopes=(), grant_types=(), issuer_url=_START, profile_arn=_US)
    monkeypatch.setattr(service_module, "idc_profile", lambda _url: pinned)
    result = await service.poll_device(begin["login_id"])
    assert [body["profileArn"] for _, body, _ in plane.setting_calls] == [_US]
    assert begin["login_id"] not in service._pending
    if allowed:
        assert result["status"] == "authorized"
        assert _stored(tmp_path).profile_arn == _US
    else:
        assert result == {"status": "error", "code": "device_code_sign_in_off"}
        assert _stored(tmp_path) is None
    if answer.status == 503:
        assert "sign-in setting answered HTTP 503" in caplog.text


@pytest.mark.asyncio
async def test_a_hidden_profile_cannot_be_picked_by_its_arn(tmp_path, monkeypatch):
    third = _US.replace("USUSUSUSUSUS", "THIRDTHIRDTH")
    plane = _ControlPlane([_p(_US, "US"), _p(third, "Third", _OFF), _p(_FRA, "Frankfurt")])
    service, login_id, result = await _approved(tmp_path, monkeypatch, plane)
    assert [p["arn"] for p in result["profiles"]] == [_US, _FRA]
    assert result["hidden_profiles"] == 1
    assert (await service.poll_device(login_id))["hidden_profiles"] == 1
    from kiro_crew.auth.service import UnknownProfileError

    with pytest.raises(UnknownProfileError):
        await service.poll_device(login_id, third)
    assert _stored(tmp_path) is None


@pytest.mark.asyncio
async def test_the_profiles_own_setting_wins_over_the_lists_mark(tmp_path, monkeypatch):
    plane = _ControlPlane([_p(_US, "US", _OFF)], {_US: _setting(True)})
    _, _, result = await _approved(tmp_path, monkeypatch, plane)
    assert result["status"] == "authorized"
    assert "hidden_profiles" not in result


@pytest.mark.parametrize(
    "answer",
    [
        _Resp(403, {"__type": "AccessDeniedException"}),
        _Resp(429, {}),
        _Resp(500, {}),
        _Resp(302, {}),
        _Resp(200, "not json"),
        _Resp(200, {"enterpriseManagementStatus": "NOT_ELIGIBLE"}),
        _setting("off"),
        asyncio.TimeoutError(),
        aiohttp.ClientConnectionError("reset"),
    ],
)
@pytest.mark.parametrize(
    "flag, status", [(_OFF, "error"), (_ON, "authorized"), (None, "authorized")]
)
@pytest.mark.asyncio
async def test_an_unreadable_setting_leaves_the_lists_mark(
    tmp_path, monkeypatch, answer, flag, status
):
    plane = _ControlPlane([_p(_US, "US", flag)], {_US: answer})
    _, _, result = await _approved(tmp_path, monkeypatch, plane)
    assert result["status"] == status
    assert len(plane.setting_calls) == 1


@pytest.mark.parametrize("first, second", [(_OFF, None), (None, _OFF)])
@pytest.mark.asyncio
async def test_a_mark_on_either_copy_of_a_profile_listed_twice_counts(
    tmp_path, monkeypatch, first, second
):
    plane = _ControlPlane([_p(_US, "US", first), _p(_US, "US", second)], {_US: _Resp(500, {})})
    _, _, result = await _approved(tmp_path, monkeypatch, plane)
    assert result == {"status": "error", "code": "device_code_sign_in_off"}


@pytest.mark.asyncio
async def test_a_sign_in_does_not_blame_the_setting_while_a_host_is_down(tmp_path, monkeypatch):
    plane = _ControlPlane([_p(_US, "US", _OFF)])
    plane.list_down = "eu-central-1"
    _, _, result = await _approved(tmp_path, monkeypatch, plane)
    assert result == {"status": "error", "code": "profile_lookup_failed"}
    assert _stored(tmp_path) is None


@pytest.mark.asyncio
async def test_a_setting_that_never_answers_leaves_the_mark(tmp_path, monkeypatch):
    class _Stuck(_Resp):
        async def __aenter__(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(device_code_setting, "READ_TIMEOUT_SECS", 0)
    plane = _ControlPlane([_p(_US, "US", _OFF)], {_US: _Stuck(200, {})})
    _, _, result = await _approved(tmp_path, monkeypatch, plane)
    assert result["code"] == "device_code_sign_in_off"


@pytest.mark.asyncio
async def test_a_setting_that_is_too_long_leaves_the_mark(tmp_path, monkeypatch):
    monkeypatch.setattr(device_code_setting, "_MAX_ANSWER_BYTES", 20)
    plane = _ControlPlane([_p(_US, "US", _OFF)], {_US: _setting(True)})
    _, _, result = await _approved(tmp_path, monkeypatch, plane)
    assert result["code"] == "device_code_sign_in_off"


# --- a browser sign-in is not filtered -------------------------------------------


@pytest.mark.asyncio
async def test_a_browser_sign_in_keeps_a_profile_with_codes_off():
    plane = _ControlPlane([_p(_US, "US", _OFF)], {_US: _setting(False)})
    token = KasToken(
        access_token="at",
        expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
        provider="Enterprise",
        identity="identity_center",
    )
    await ProfileListed().read(token, region="us-east-1", session=plane, viewer_cps_url="")
    assert token.profile_arn == _US
    assert plane.setting_calls == []


# --- changing the profile of a stored sign-in --------------------------------------


def _sign_in(tmp_path, *, with_code: bool, identity="identity_center") -> None:
    company = identity == "identity_center"
    TokenStore(tmp_path).save(
        KasToken(
            access_token="at-stored",
            expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            provider="Enterprise" if company else "ExternalIdp",
            identity=identity,
            refresh_token="rt",
            profile_arn=_US,
            region="us-east-1",
            extra={CODE_SIGN_IN_EXTRA_KEY: True} if with_code else {},
        )
    )


@pytest.mark.parametrize("identity", ["identity_center", "external_idp"])
@pytest.mark.asyncio
async def test_a_profile_change_leaves_out_a_profile_with_codes_off(tmp_path, identity):
    _sign_in(tmp_path, with_code=True, identity=identity)
    plane = _ControlPlane([_p(_US, "US"), _p(_FRA, "Frankfurt", _OFF)])
    choice = await KasLoginService(TokenStore(tmp_path), session=plane).begin_profile_choice()
    assert [p["arn"] for p in choice["profiles"]] == [_US]
    assert choice["hidden_profiles"] == 1
    sent = {headers.get("TokenType") for _, _, headers in plane.setting_calls}
    assert sent == {"EXTERNAL_IDP" if identity == "external_idp" else None}


@pytest.mark.asyncio
async def test_a_profile_change_with_no_profile_left_says_why(tmp_path):
    _sign_in(tmp_path, with_code=True)
    plane = _ControlPlane([_p(_US, "US", _OFF), _p(_FRA, "Frankfurt")], {_FRA: _setting(False)})
    with pytest.raises(ProfileChoiceUnavailable) as refused:
        await KasLoginService(TokenStore(tmp_path), session=plane).begin_profile_choice()
    assert refused.value.code == "device_code_sign_in_off"
    assert _stored(tmp_path).profile_arn == _US


@pytest.mark.asyncio
async def test_a_profile_change_does_not_blame_the_setting_while_a_host_is_down(tmp_path):
    _sign_in(tmp_path, with_code=True)
    plane = _ControlPlane([_p(_US, "US", _OFF)])
    plane.list_down = "eu-central-1"
    with pytest.raises(ProfileChoiceUnavailable) as refused:
        await KasLoginService(TokenStore(tmp_path), session=plane).begin_profile_choice()
    assert refused.value.code == "profile_lookup_failed"


@pytest.mark.parametrize("remaining", ["other", "current", "none"])
@pytest.mark.parametrize("with_code", [True, False])
@pytest.mark.asyncio
async def test_partial_lookup_offers_a_different_profile_after_filtering(
    tmp_path, with_code, remaining
):
    _sign_in(tmp_path, with_code=with_code)
    other = _US.replace("USUSUSUSUSUS", "OTHEROTHEROT")
    plane = _ControlPlane(
        [
            _p(_US, "Current", None if remaining == "current" else _OFF),
            _p(other, "Other", None if remaining == "other" else _OFF),
        ]
    )
    plane.list_down = "eu-central-1"
    service = KasLoginService(TokenStore(tmp_path), session=plane)
    if with_code and remaining != "other":
        with pytest.raises(ProfileChoiceUnavailable) as refused:
            await service.begin_profile_choice()
        assert refused.value.code == "profile_lookup_failed"
    else:
        choice = await service.begin_profile_choice()
        assert [p["arn"] for p in choice["profiles"]] == ([other] if with_code else [_US, other])
        assert choice["current"] == ("" if with_code else _US)
        if with_code:
            assert choice["hidden_profiles"] == 1
            assert (await service.poll_device(choice["login_id"], other))["status"] == "authorized"
            assert _stored(tmp_path).profile_arn == other


@pytest.mark.asyncio
async def test_unfiltered_partial_lookup_with_one_other_profile_still_fails(tmp_path):
    _sign_in(tmp_path, with_code=False)
    other = _US.replace("USUSUSUSUSUS", "OTHEROTHEROT")
    plane = _ControlPlane([_p(other, "Other")])
    plane.list_down = "eu-central-1"
    with pytest.raises(ProfileChoiceUnavailable) as refused:
        await KasLoginService(TokenStore(tmp_path), session=plane).begin_profile_choice()
    assert refused.value.code == "profile_lookup_failed"


@pytest.mark.asyncio
async def test_a_browser_sign_ins_profile_change_offers_every_profile(tmp_path):
    _sign_in(tmp_path, with_code=False)
    plane = _ControlPlane([_p(_US, "US"), _p(_FRA, "Frankfurt", _OFF)])
    choice = await KasLoginService(TokenStore(tmp_path), session=plane).begin_profile_choice()
    assert [p["arn"] for p in choice["profiles"]] == [_US, _FRA]
    assert "hidden_profiles" not in choice
    assert plane.setting_calls == []


@pytest.mark.asyncio
async def test_the_mark_is_stored_and_outlives_a_renewal(tmp_path, monkeypatch):
    plane = _ControlPlane([_p(_US, "US")])
    service, _, _ = await _approved(tmp_path, monkeypatch, plane)
    stored = _stored(tmp_path)
    assert stored.extra[CODE_SIGN_IN_EXTRA_KEY] is True

    from kiro_crew.auth.refresh import ensure_fresh

    renewed = await ensure_fresh(
        TokenStore(tmp_path), stored, session=plane, rejected_access_token=stored.access_token
    )
    assert renewed.extra[CODE_SIGN_IN_EXTRA_KEY] is True


@pytest.mark.asyncio
async def test_the_terminal_says_how_many_were_hidden_when_sign_in_finishes(
    tmp_path, monkeypatch, capsys
):
    from test_cli_kas_login import _FakeService

    from kiro_crew.auth import service

    monkeypatch.setattr(_FakeService, "polls", [{"status": "authorized", "hidden_profiles": 1}])
    monkeypatch.setattr(_FakeService, "begun", [])
    monkeypatch.setattr(_FakeService, "picks", [])
    monkeypatch.setattr(_FakeService, "closed", 0)
    monkeypatch.setattr(service, "KasLoginService", _FakeService)
    monkeypatch.setattr(cli_kas_login, "POLL_INTERVAL_SECS", 0)
    assert (
        await cli_kas_login._run_device_login(
            TokenStore(tmp_path), provider="idc", start_url=_START, region="us-east-1"
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "don't allow sign-in with a code are hidden (1)" in output
    assert "Signed in to Kiro Crew" in output


@pytest.mark.asyncio
async def test_the_terminal_says_how_many_were_hidden_when_it_picks_a_profile(
    tmp_path, monkeypatch, capsys
):
    from test_cli_kas_login import _FakeService

    from kiro_crew.auth import service

    choice = {
        "status": "choose_profile",
        "profiles": [{"arn": _US, "name": "US"}, {"arn": _FRA, "name": "Frankfurt"}],
        "selected": _US,
        "hidden_profiles": 1,
    }
    monkeypatch.setattr(_FakeService, "polls", [choice, {"status": "authorized"}])
    monkeypatch.setattr(_FakeService, "begun", [])
    monkeypatch.setattr(_FakeService, "picks", [])
    monkeypatch.setattr(_FakeService, "closed", 0)
    monkeypatch.setattr(service, "KasLoginService", _FakeService)
    monkeypatch.setattr(cli_kas_login, "POLL_INTERVAL_SECS", 0)
    assert (
        await cli_kas_login._run_device_login(
            TokenStore(tmp_path), provider="idc", start_url=_START, region="us-east-1"
        )
        == 0
    )
    output = capsys.readouterr().out
    assert output.count("don't allow sign-in with a code are hidden (1)") == 1


def test_the_terminal_says_how_many_are_hidden(capsys):
    cli_kas_login._say_hidden({"hidden_profiles": 2})
    assert "don't allow sign-in with a code are hidden (2)" in capsys.readouterr().out
    cli_kas_login._say_hidden({})
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("transport, there", [("device", False), ("loopback", True)])
def test_the_terminal_says_why_and_names_a_browser_only_where_one_can_work(
    monkeypatch, transport, there
):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", transport)
    text = cli_kas_login._failure_text("device_code_sign_in_off")
    assert "turned off sign-in with a code" in text and "ask your admin" in text.lower()
    assert ("open its dashboard there" in text) is there
