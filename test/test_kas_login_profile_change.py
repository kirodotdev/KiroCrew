"""A stored company sign-in changes its Kiro profile without signing in again.

``begin_profile_choice`` lists the profiles with the stored sign-in's own token and
registers a login that waits for a pick; the poll that names one of them stores it
through the sign-in's own save. The network is faked with the scripted session the
service tests use.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import aiohttp
import pytest
from test_kas_login_api import _FakeRequest, _mute_sel  # noqa: F401 - autouse here too
from test_kas_login_service import (
    _EU_CPS,
    _GAMMA_CPS,
    _US_CPS,
    _FailingResp,
    _FakeResp,
    _page,
    _service,
)

from kiro_crew import edition, lts_sign_in
from kiro_crew.auth import bridge
from kiro_crew.auth import service as auth_service
from kiro_crew.auth.login import builder_id, control_plane
from kiro_crew.auth.login.endpoints import IdcProfile
from kiro_crew.auth.provider import KasAuthProvider
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.dashboard.handlers import kas_login, kiro_usage_api
from kiro_crew.platform import enterprise_policy_fetch

_US = "arn:aws:codewhisperer:us-east-1:111122223333:profile/USUSUSUSUSUS"
_FRA = "arn:aws:codewhisperer:eu-central-1:111122223333:profile/FRAFRAFRAFRA"
_OTHER = "arn:aws:codewhisperer:us-east-1:444455556666:profile/ZZZZZZZZZZZZ"
_START = "https://acme.awsapps.com/start"
_OIDC_TOKEN_URL = "https://oidc.us-east-1.amazonaws.com/token"


def _company_token(**changes) -> KasToken:
    token = KasToken(
        access_token="at-stored",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider="Enterprise",
        identity="identity_center",
        refresh_token="rt-stored",
        profile_arn=_US,
        region="us-east-1",
        client_id="cid-1",
        client_secret="csec-1",
        extra={"start_url": _START},
    )
    return replace(token, **changes)


def _signed_in(tmp_path, **changes) -> TokenStore:
    """A vault holding one company sign-in, on the US profile unless changed."""
    store = TokenStore(tmp_path)
    store.save(_company_token(**changes))
    return store


def _p(arn: str, name: str) -> dict:
    return {"arn": arn, "profileName": name}


def _us_and_frankfurt() -> list[_FakeResp]:
    """The US control plane lists the US profile, the Frankfurt one its own."""
    return [_page([_p(_US, "US")]), _page([_p(_FRA, "Frankfurt")])]


def _stored(tmp_path) -> KasToken | None:
    return TokenStore(tmp_path).resolve()


def _never_a_device_code(monkeypatch) -> None:
    """Fail the test if a device authorization is started or its code is polled."""

    async def _never(*_a, **_k):
        raise AssertionError("a profile change must not start or poll a device code")

    for name in ("register_client", "start_device_authorization", "poll_token_once"):
        monkeypatch.setattr(builder_id, name, _never)


async def _choosing(tmp_path, *, listings=None, **changes):
    """A service whose stored sign-in has just been offered its profiles."""
    store = _signed_in(tmp_path, **changes)
    service, session = _service(tmp_path, responses=listings or _us_and_frankfurt())
    choice = await service.begin_profile_choice()
    return service, session, store, choice


# --- the reporter's case -------------------------------------------------------


@pytest.mark.asyncio
async def test_a_us_company_sign_in_changes_to_frankfurt_and_back_without_a_device_code(
    tmp_path, monkeypatch
):
    _never_a_device_code(monkeypatch)
    _signed_in(tmp_path)
    service, session = _service(tmp_path, responses=_us_and_frankfurt() + _us_and_frankfurt())

    choice = await service.begin_profile_choice()
    login_id = choice.pop("login_id")
    assert choice == {
        "status": "choose_profile",
        "profiles": [
            {"arn": _US, "name": "US", "region": "us-east-1"},
            {"arn": _FRA, "name": "Frankfurt", "region": "eu-central-1"},
        ],
        "selected": _US,
        "current": _US,
    }
    assert _stored(tmp_path).profile_arn == _US
    assert await service.poll_device(login_id, _FRA) == {
        "status": "authorized",
        "provider": "Enterprise",
    }
    assert _stored(tmp_path).profile_arn == _FRA
    assert login_id not in service._pending

    back = await service.begin_profile_choice()
    assert (back["selected"], back["current"]) == (_FRA, _FRA)
    assert (await service.poll_device(back["login_id"], _US))["status"] == "authorized"
    after = _stored(tmp_path)
    assert after.profile_arn == _US
    # The same sign-in throughout: only the profile moved.
    assert (after.access_token, after.refresh_token) == ("at-stored", "rt-stored")
    assert [url for url, _ in session.calls] == [_US_CPS, _EU_CPS, _US_CPS, _EU_CPS]


@pytest.mark.asyncio
async def test_a_stored_profile_that_is_no_longer_listed_leaves_every_listed_one_pickable(
    tmp_path,
):
    service, _, _, choice = await _choosing(tmp_path, profile_arn=_OTHER)
    # The first is only preselected: no listed profile is the one in use.
    assert (choice["selected"], choice["current"]) == (_US, "")
    assert (await service.poll_device(choice["login_id"], _US))["status"] == "authorized"
    assert _stored(tmp_path).profile_arn == _US


# --- only a listed profile can be stored ---------------------------------------


@pytest.mark.asyncio
async def test_an_unlisted_profile_is_refused_and_nothing_is_stored(tmp_path, monkeypatch):
    service, _, store, choice = await _choosing(tmp_path)
    marker = store.signin_generation()
    with pytest.raises(auth_service.UnknownProfileError):
        await service.poll_device(choice["login_id"], _OTHER)
    audited: list[tuple] = []

    async def _audit(request, *args, **kwargs):
        audited.append(args)

    monkeypatch.setattr(kas_login, "_audit", _audit)
    resp = await kas_login.api_kas_login_poll(
        _FakeRequest(service, {"login_id": choice["login_id"], "profile_arn": _OTHER})
    )
    assert resp.status == 400
    assert json.loads(resp.text)["code"] == "unknown_profile"
    assert audited == []
    assert _stored(tmp_path).profile_arn == _US
    assert store.signin_generation() == marker
    assert (await service.poll_device(choice["login_id"]))["status"] == "choose_profile"


# --- a sign-out, a cancel or another sign-in during the choice wins ------------


@pytest.mark.asyncio
async def test_a_cancel_during_the_choice_wins(tmp_path):
    service, _, _, choice = await _choosing(tmp_path)
    await service.cancel(choice["login_id"])
    with pytest.raises(auth_service.UnknownLoginError):
        await service.poll_device(choice["login_id"], _FRA)
    assert _stored(tmp_path).profile_arn == _US


@pytest.mark.asyncio
async def test_an_in_process_sign_out_during_the_choice_wins(tmp_path):
    service, _, _, choice = await _choosing(tmp_path)
    await service.logout("identity_center")
    with pytest.raises(auth_service.UnknownLoginError):
        await service.poll_device(choice["login_id"], _FRA)
    assert _stored(tmp_path) is None


@pytest.mark.asyncio
async def test_a_sign_out_in_another_process_during_the_choice_wins(tmp_path):
    service, _, store, choice = await _choosing(tmp_path)
    # What `kirocrew kas logout` in a shell does.
    store.delete("identity_center")
    store.bump_signout_generation()
    resp = await kas_login.api_kas_login_poll(
        _FakeRequest(service, {"login_id": choice["login_id"], "profile_arn": _FRA})
    )
    assert resp.status == 409
    assert json.loads(resp.text)["code"] == "signed_out_during_login"
    assert _stored(tmp_path) is None
    assert choice["login_id"] not in service._pending


@pytest.mark.asyncio
async def test_a_sign_out_while_the_profiles_are_listed_wins(tmp_path, monkeypatch):
    _signed_in(tmp_path)
    service, _ = _service(tmp_path)

    async def _sign_out_then_list(*_a, **_k):
        await service.logout("identity_center")
        return control_plane.ProfileListing(
            profiles=[control_plane.KiroProfile(_US, "US"), control_plane.KiroProfile(_FRA, "FRA")],
            url=_US_CPS,
            pages=1,
        )

    monkeypatch.setattr(control_plane, "list_available_profiles", _sign_out_then_list)
    with pytest.raises(auth_service.SignedOutDuringLoginError):
        await service.begin_profile_choice()
    assert service._pending == {}
    assert _stored(tmp_path) is None


@pytest.mark.asyncio
async def test_another_sign_in_during_the_choice_wins(tmp_path):
    service, _, store, choice = await _choosing(tmp_path)
    # Another account signs in to the same slot (a second tab, `kirocrew kas login`).
    store.bump_signin_generation()
    store.save(_company_token(access_token="at-other", profile_arn=_OTHER))
    assert await service.poll_device(choice["login_id"], _FRA) == {
        "status": "error",
        "code": "sign_in_changed",
    }
    after = _stored(tmp_path)
    assert (after.access_token, after.profile_arn) == ("at-other", _OTHER)
    assert choice["login_id"] not in service._pending


@pytest.mark.asyncio
async def test_two_choices_open_at_once_store_only_the_first_pick(tmp_path):
    _signed_in(tmp_path)
    service, _ = _service(tmp_path, responses=_us_and_frankfurt() + _us_and_frankfurt())
    first = await service.begin_profile_choice()
    second = await service.begin_profile_choice()
    assert (await service.poll_device(first["login_id"], _FRA))["status"] == "authorized"
    assert await service.poll_device(second["login_id"], _US) == {
        "status": "error",
        "code": "sign_in_changed",
    }
    assert _stored(tmp_path).profile_arn == _FRA


@pytest.mark.asyncio
async def test_a_refresh_during_the_choice_is_kept(tmp_path):
    service, _, store, choice = await _choosing(tmp_path)
    # What the refresher writes: new tokens, no sign-in marker.
    store.save(_company_token(access_token="at-renewed", refresh_token="rt-renewed"))
    assert (await service.poll_device(choice["login_id"], _FRA))["status"] == "authorized"
    after = _stored(tmp_path)
    assert (after.access_token, after.refresh_token) == ("at-renewed", "rt-renewed")
    assert after.profile_arn == _FRA


@pytest.mark.asyncio
async def test_a_refresh_rejection_during_the_choice_is_kept(tmp_path):
    service, _, store, choice = await _choosing(tmp_path)
    store.mark_refresh_rejected("identity_center", _stored(tmp_path).refresh_token)
    rejected = store.refresh_rejected("identity_center")
    assert rejected is not None

    assert (await service.poll_device(choice["login_id"], _FRA))["status"] == "authorized"
    assert _stored(tmp_path).profile_arn == _FRA
    assert store.refresh_rejected("identity_center") == rejected
    assert (await service.status())["refresh_rejected"] is True


@pytest.mark.asyncio
async def test_a_slot_that_no_longer_reads_stores_nothing(tmp_path):
    service, _, store, choice = await _choosing(tmp_path)
    store.delete("identity_center")
    assert await service.poll_device(choice["login_id"], _FRA) == {
        "status": "error",
        "code": "signed_out_during_login",
    }
    assert _stored(tmp_path) is None


@pytest.mark.asyncio
async def test_past_the_deadline_the_pick_is_expired_and_the_next_begin_sweeps_it(tmp_path):
    service, session, _, choice = await _choosing(tmp_path)
    pending = service._pending[choice["login_id"]]
    soon = datetime.now(timezone.utc) + timedelta(minutes=9)
    assert soon < pending.choice_deadline
    pending.choice_deadline = datetime.now(timezone.utc) - timedelta(seconds=1)
    session._responses.extend(_us_and_frankfurt())
    again = await service.begin_profile_choice()
    assert list(service._pending) == [again["login_id"]]
    service._pending[again["login_id"]].choice_deadline = pending.choice_deadline
    assert await service.poll_device(again["login_id"], _FRA) == {"status": "expired"}
    assert _stored(tmp_path).profile_arn == _US


# --- the stored sign-in's own token --------------------------------------------


@pytest.mark.asyncio
async def test_a_lapsed_access_token_is_renewed_before_the_profiles_are_listed(tmp_path):
    renewed = _FakeResp(200, {"accessToken": "at-renewed", "expiresIn": 3600})
    service, session, _, choice = await _choosing(
        tmp_path,
        listings=[renewed, *_us_and_frankfurt()],
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    assert [url for url, _ in session.calls] == [_OIDC_TOKEN_URL, _US_CPS, _EU_CPS]
    asked_with = {headers["Authorization"] for _, _, headers in session.calls_with_headers[1:]}
    assert asked_with == {"Bearer at-renewed"}
    assert (await service.poll_device(choice["login_id"], _FRA))["status"] == "authorized"
    after = _stored(tmp_path)
    assert (after.access_token, after.profile_arn) == ("at-renewed", _FRA)


@pytest.mark.parametrize(
    ("answer", "changes", "code", "refused"),
    [
        (_FakeResp(400, {"error": "invalid_grant"}), {}, "sign_in_expired", True),
        (None, {"refresh_token": None}, "sign_in_expired", False),
        (_FakeResp(500, {"message": "boom"}), {}, "profile_lookup_failed", False),
    ],
    ids=["refresh-refused", "no-refresh-token", "issuer-error"],
)
@pytest.mark.asyncio
async def test_a_sign_in_that_cannot_be_renewed_offers_no_choice(
    tmp_path, answer, changes, code, refused
):
    store = _signed_in(
        tmp_path, expires_at=datetime.now(timezone.utc) - timedelta(minutes=1), **changes
    )
    service, session = _service(tmp_path, responses=[answer] if answer else [])
    with pytest.raises(auth_service.ProfileChoiceUnavailable) as err:
        await service.begin_profile_choice()
    assert err.value.code == code
    assert all(url == _OIDC_TOKEN_URL for url, _ in session.calls)
    assert service._pending == {}
    assert _stored(tmp_path).profile_arn == _US
    # A refusal is recorded, so the card says the sign-in expired.
    assert (store.refresh_rejected("identity_center") is not None) is refused


@pytest.mark.asyncio
async def test_control_planes_that_refuse_offer_no_choice(tmp_path):
    _signed_in(tmp_path)
    refusals = [_FakeResp(403, {"message": "no"}), _FakeResp(403, {"message": "no"})]
    service, _ = _service(tmp_path, responses=refusals)
    with pytest.raises(auth_service.ProfileChoiceUnavailable) as err:
        await service.begin_profile_choice()
    assert err.value.code == "profile_lookup_failed"
    assert service._pending == {}


@pytest.mark.asyncio
async def test_a_control_plane_that_is_down_is_a_502_and_offers_no_choice(tmp_path):
    _signed_in(tmp_path)
    service, _ = _service(
        tmp_path, responses=[_FailingResp(aiohttp.ClientConnectionError("down"))] * 2
    )
    resp = await kas_login.api_kas_login_begin_profile_choice(_FakeRequest(service))
    assert resp.status == 502
    assert json.loads(resp.text)["code"] == "auth_service_unreachable"
    assert service._pending == {}
    assert _stored(tmp_path).profile_arn == _US


@pytest.mark.asyncio
async def test_a_profile_on_a_second_page_is_offered(tmp_path):
    listings = [_page([_p(_US, "US")], next_token="t2"), _page([_p(_FRA, "Frankfurt")]), _page([])]
    _, session, _, choice = await _choosing(tmp_path, listings=listings)
    assert [p["arn"] for p in choice["profiles"]] == [_US, _FRA]
    assert [url for url, _ in session.calls] == [_US_CPS, _US_CPS, _EU_CPS]


@pytest.mark.asyncio
async def test_the_relay_viewers_control_plane_is_asked_first_and_its_listing_is_final(
    tmp_path, monkeypatch
):
    async def _viewer() -> str:
        return _GAMMA_CPS

    monkeypatch.setattr(auth_service, "_relay_viewer_cps_url", _viewer)
    listings = [_page([_p(_US, "US"), _p(_FRA, "Frankfurt")])]
    _, session, _, choice = await _choosing(tmp_path, listings=listings)
    assert [p["arn"] for p in choice["profiles"]] == [_US, _FRA]
    assert [url for url, _ in session.calls] == [_GAMMA_CPS]


# --- nothing changes for a sign-in with nothing to choose ----------------------


@pytest.mark.asyncio
async def test_one_profile_offers_no_choice_and_changes_nothing(tmp_path):
    store = _signed_in(tmp_path)
    marker = store.signin_generation()
    service, _ = _service(tmp_path, responses=[_page([_p(_US, "US")]), _page([])])
    resp = await kas_login.api_kas_login_begin_profile_choice(_FakeRequest(service))
    assert resp.status == 409
    assert json.loads(resp.text)["code"] == "no_other_profile"
    assert service._pending == {}
    assert _stored(tmp_path).profile_arn == _US
    assert store.signin_generation() == marker


@pytest.mark.parametrize(
    "listings",
    [
        pytest.param(
            lambda: [_page([_p(_US, "US")]), _FakeResp(503, {"message": "down"})],
            id="the-second-control-plane-fails",
        ),
        pytest.param(
            lambda: [_FakeResp(503, {"message": "down"}), _page([_p(_FRA, "Frankfurt")])],
            id="the-first-control-plane-fails",
        ),
    ],
)
@pytest.mark.asyncio
async def test_one_profile_listed_while_a_control_plane_fails_is_a_failed_lookup(
    tmp_path, listings
):
    """The failed host may hold the other profile, so "one profile" would be false."""
    store = _signed_in(tmp_path)
    marker = store.signin_generation()
    service, _ = _service(tmp_path, responses=listings())
    resp = await kas_login.api_kas_login_begin_profile_choice(_FakeRequest(service))
    assert resp.status == 409
    assert json.loads(resp.text)["code"] == "profile_lookup_failed"
    assert service._pending == {}
    assert _stored(tmp_path).profile_arn == _US
    assert store.signin_generation() == marker


@pytest.mark.asyncio
async def test_two_profiles_are_offered_though_a_control_plane_fails(tmp_path):
    listings = [_page([_p(_US, "US"), _p(_FRA, "Frankfurt")]), _FakeResp(503, {"message": "down"})]
    _, _, _, choice = await _choosing(tmp_path, listings=listings)
    assert [p["arn"] for p in choice["profiles"]] == [_US, _FRA]


def _pinned_by_an_edition(monkeypatch) -> None:
    pinned = IdcProfile(("scope",), ("grant",), "https://issuer.example", profile_arn=_US)
    monkeypatch.setattr(auth_service, "idc_profile", lambda start_url: pinned)


def _an_lts_build(monkeypatch) -> None:
    monkeypatch.setattr(edition, "is_lts", lambda: True)


@pytest.mark.parametrize(
    ("stored", "setup"),
    [
        (None, None),
        ({"identity": "builder_id", "provider": "BuilderId", "profile_arn": None}, None),
        ({"identity": "social", "provider": "Google"}, None),
        ({"identity": "external_idp", "provider": "ExternalIdp"}, None),
        ({}, _pinned_by_an_edition),
        ({}, _an_lts_build),
    ],
    ids=["signed-out", "builder-id", "social", "external-idp", "edition-pinned", "lts"],
)
@pytest.mark.asyncio
async def test_a_sign_in_whose_profile_is_fixed_offers_no_choice_and_asks_nobody(
    tmp_path, monkeypatch, stored, setup
):
    if stored is not None:
        _signed_in(tmp_path, **stored)
    if setup is not None:
        setup(monkeypatch)
    service, session = _service(tmp_path)
    assert (await service.status())["can_change_profile"] is False
    with pytest.raises(auth_service.ProfileChoiceUnavailable) as err:
        await service.begin_profile_choice()
    assert err.value.code == "profile_not_changeable"
    assert session.calls == []
    assert service._pending == {}


@pytest.mark.asyncio
async def test_status_offers_the_change_to_a_company_sign_in(tmp_path):
    _signed_in(tmp_path)
    service, _ = _service(tmp_path)
    assert (await service.status())["can_change_profile"] is True


# --- after the change ----------------------------------------------------------


@pytest.mark.asyncio
async def test_after_the_change_a_running_chat_and_the_credits_read_the_new_profile(
    tmp_path, monkeypatch
):
    """What a chat that is already running does, and where the credits are read.

    The vault's identity fingerprint moves, which is what makes the check before a
    chat's next turn retire its agent process and start one on the new profile. A
    token callback from a process still running already answers the new profile,
    and the credit reading goes to the new profile's Region.
    """
    monkeypatch.setattr(bridge, "default_token_store", lambda: TokenStore(tmp_path))
    service, session, store, choice = await _choosing(tmp_path)
    before = bridge.vault_identity_fingerprint()
    assert kiro_usage_api._usage_endpoint(_stored(tmp_path).profile_arn) == _US_CPS

    assert (await service.poll_device(choice["login_id"], _FRA))["status"] == "authorized"

    assert bridge.vault_identity_fingerprint() not in ("", before)
    callback = await KasAuthProvider(store, session=session).get_access_token_callback()
    assert callback["profileArn"] == _FRA
    assert kiro_usage_api._usage_endpoint(_stored(tmp_path).profile_arn) == _EU_CPS


@pytest.mark.asyncio
async def test_the_lts_account_lock_still_reads_another_profile_as_an_account_change(
    tmp_path, monkeypatch
):
    """The lock compares profiles, so no route may hand an LTS gateway another one."""
    started_with = enterprise_policy_fetch.profile_scope(_US)
    monkeypatch.setattr(enterprise_policy_fetch, "pinned_scope", lambda: started_with)
    service, _, _, choice = await _choosing(tmp_path)
    assert lts_sign_in.account_lock_allows(_stored(tmp_path).profile_arn) is True
    assert (await service.poll_device(choice["login_id"], _FRA))["status"] == "authorized"
    assert lts_sign_in.account_lock_allows(_stored(tmp_path).profile_arn) is False


# --- no token leaves the gateway -----------------------------------------------


@pytest.mark.asyncio
async def test_no_token_reaches_the_answer_a_repr_or_a_log(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    renewed = _FakeResp(200, {"accessToken": "at-renewed", "refreshToken": "rt-renewed"})
    service, _, _, choice = await _choosing(
        tmp_path,
        listings=[renewed, *_us_and_frankfurt()],
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    shown = json.dumps(choice) + repr(service._pending[choice["login_id"]])
    resp = await kas_login.api_kas_login_poll(
        _FakeRequest(service, {"login_id": choice["login_id"], "profile_arn": _FRA})
    )
    shown += resp.text + caplog.text
    shown = shown.replace(choice["login_id"], "<login-id>")
    for secret in ("at-stored", "rt-stored", "at-renewed", "rt-renewed", "csec-1"):
        assert secret not in shown


# --- the route -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_route_answers_the_choice_and_audits_it(tmp_path, monkeypatch):
    audited: list[tuple] = []

    async def _audit(request, *args, **kwargs):
        audited.append(args)

    monkeypatch.setattr(kas_login, "_audit", _audit)
    _signed_in(tmp_path)
    service, _ = _service(tmp_path, responses=_us_and_frankfurt())
    resp = await kas_login.api_kas_login_begin_profile_choice(_FakeRequest(service))
    assert resp.status == 200
    body = json.loads(resp.text)
    assert body["status"] == "choose_profile"
    assert body["login_id"] in service._pending
    assert audited == [("kas_login_begin_profile_choice", "success")]
