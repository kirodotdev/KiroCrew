"""Company sign-ins and their Kiro profiles: the picker's gaps beside kiro-cli.

An External IdP sign-in with several profiles asks which one to use, as an
IAM Identity Center one does, and can change it later. The profile switcher lists
a sign-in's one profile instead of refusing. A company sign-in with no profile is
told to ask its administrator. The network is faked with the
scripted sessions the service tests use; the loopback listener is real.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from test_kas_login_external_idp import loopback_shape  # noqa: F401 - fixture
from test_kas_login_external_idp import (
    _DISCOVERY,
)
from test_kas_login_external_idp import _FakeResp as _IdpResp
from test_kas_login_external_idp import _FakeSession as _IdpSession
from test_kas_login_external_idp import (
    _get,
    _poll_until_terminal,
    _portal_leg,
    _query,
)
from test_kas_login_service import _page, _service

from kiro_crew import cli_kas_login
from kiro_crew.auth import service as auth_service
from kiro_crew.auth.login import control_plane
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.testing.wait import async_wait_until

_A = "arn:aws:codewhisperer:us-east-1:111122223333:profile/AAAAAAAAAAAA"
_B = "arn:aws:codewhisperer:us-east-1:111122223333:profile/BBBBBBBBBBBB"
_START = "https://acme.awsapps.com/start"


def _p(arn: str, name: str) -> dict:
    return {"arn": arn, "profileName": name}


def _stored(tmp_path, identity: str) -> KasToken | None:
    return TokenStore(tmp_path).load(identity)


# --- External IdP: asked to pick, not given the first (C4) --------------------


async def _idp_approved(tmp_path, profiles: list[dict], page: list | None = None):
    """An External IdP sign-in whose browser legs are done; its poll is next.

    *page*, when given, receives the text the browser tab was answered with.
    """
    session = _IdpSession(
        gets=[_IdpResp(200, dict(_DISCOVERY))],
        posts=[
            _IdpResp(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3600}),
            _IdpResp(200, {"profiles": profiles}),
            _IdpResp(200, {"profiles": []}),
        ],
    )
    service = KasLoginService(TokenStore(tmp_path), session=session)
    begin = await service.begin_loopback("external_idp", region="us-east-1")
    port = begin["port"]
    _, location = await _get(
        port, "/signin/callback", _portal_leg(_query(begin["auth_url"])["state"])
    )
    _, text = await _get(port, "/oauth/callback", {"code": "c", "state": _query(location)["state"]})
    if page is not None:
        page.append(text)
    return service, begin["login_id"]


@pytest.mark.usefixtures("loopback_shape")
@pytest.mark.asyncio
async def test_external_idp_with_two_profiles_asks_and_stores_the_pick(tmp_path):
    page: list[str] = []
    service, login_id = await _idp_approved(tmp_path, [_p(_A, "Alpha"), _p(_B, "Beta")], page)
    # The browser tab sends the user back to pick, never "Login complete".
    assert "choose a Kiro profile" in page[0]
    assert "Login complete" not in page[0]
    first = await _poll_until_terminal(service, login_id)
    assert first == {
        "status": "choose_profile",
        "profiles": [
            {"arn": _A, "name": "Alpha", "region": "us-east-1"},
            {"arn": _B, "name": "Beta", "region": "us-east-1"},
        ],
        # Only highlighted: nothing is stored until the user picks.
        "selected": _A,
    }
    assert _stored(tmp_path, "external_idp") is None
    # Asked again, it waits the same way and never picks by itself.
    assert (await service.poll_device(login_id))["status"] == "choose_profile"
    assert _stored(tmp_path, "external_idp") is None

    assert await service.poll_device(login_id, _B) == {
        "status": "authorized",
        "provider": "ExternalIdp",
    }
    assert _stored(tmp_path, "external_idp").profile_arn == _B
    assert login_id not in service._pending


@pytest.mark.usefixtures("loopback_shape")
@pytest.mark.asyncio
async def test_external_idp_pick_wait_lasts_the_choice_window_then_stores_nothing(tmp_path):
    before = datetime.now(timezone.utc)
    service, login_id = await _idp_approved(tmp_path, [_p(_A, "Alpha"), _p(_B, "Beta")])
    approved = datetime.now(timezone.utc)
    pending = service._pending[login_id]
    # The deadline is counted from approval, before any poll sees the token.
    deadline = pending.listed.choice_deadline
    assert before + auth_service.PROFILE_CHOICE_WAIT <= deadline
    assert deadline <= approved + auth_service.PROFILE_CHOICE_WAIT
    assert auth_service._expires_at(pending) == deadline
    assert (await _poll_until_terminal(service, login_id))["status"] == "choose_profile"
    assert pending.choice_deadline == deadline
    pending.choice_deadline = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert await service.poll_device(login_id, _B) == {
        "status": "expired",
        "code": "profile_choice_expired",
    }
    assert _stored(tmp_path, "external_idp") is None


@pytest.mark.usefixtures("loopback_shape")
@pytest.mark.asyncio
async def test_a_first_poll_after_the_choice_window_offers_nothing(tmp_path):
    service, login_id = await _idp_approved(tmp_path, [_p(_A, "Alpha"), _p(_B, "Beta")])
    pending = service._pending[login_id]
    pending.listed.choice_deadline = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert await _poll_until_terminal(service, login_id) == {
        "status": "expired",
        "code": "profile_choice_expired",
    }
    assert login_id not in service._pending
    assert _stored(tmp_path, "external_idp") is None


@pytest.mark.usefixtures("loopback_shape")
@pytest.mark.asyncio
async def test_external_idp_unlisted_pick_is_refused(tmp_path):
    service, login_id = await _idp_approved(tmp_path, [_p(_A, "Alpha"), _p(_B, "Beta")])
    await _poll_until_terminal(service, login_id)
    with pytest.raises(auth_service.UnknownProfileError):
        await service.poll_device(login_id, "arn:aws:codewhisperer:us-east-1:1:profile/X")
    assert _stored(tmp_path, "external_idp") is None


# --- External IdP with no profile: a coded answer, not a raw string (C19) -----


@pytest.mark.usefixtures("loopback_shape")
@pytest.mark.asyncio
async def test_external_idp_with_no_profile_answers_the_coded_no_profile(tmp_path):
    page: list[str] = []
    service, login_id = await _idp_approved(tmp_path, [], page)
    # The tab names the administrator, not a device code that does not exist.
    assert "Ask your administrator" in page[0]
    assert "code" not in page[0]
    assert await _poll_until_terminal(service, login_id) == {
        "status": "error",
        "code": "no_kiro_profile",
    }
    assert _stored(tmp_path, "external_idp") is None


def test_the_cli_tells_a_sign_in_with_no_profile_to_contact_the_administrator():
    assert "Ask your administrator" in cli_kas_login._FAILURE_TEXT["no_kiro_profile"]
    assert "Kiro subscription" not in cli_kas_login._FAILURE_TEXT["no_kiro_profile"]


# --- the profile switcher (C5, C7) ---------------------------------------------


def _company(identity: str, **changes) -> KasToken:
    token = KasToken(
        access_token="at-stored",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider="ExternalIdp" if identity == "external_idp" else "Enterprise",
        identity=identity,
        refresh_token="rt-stored",
        profile_arn=_A,
        region="us-east-1",
        auth_method="external_idp" if identity == "external_idp" else None,
        token_endpoint="https://idp.example.com/token" if identity == "external_idp" else None,
        client_id="cid-1",
        client_secret="csec-1",
        extra={} if identity == "external_idp" else {"start_url": _START},
    )
    return replace(token, **changes)


@pytest.mark.asyncio
async def test_an_external_idp_sign_in_can_change_its_profile(tmp_path):
    TokenStore(tmp_path).save(_company("external_idp"))
    service, session = _service(
        tmp_path, responses=[_page([_p(_A, "Alpha"), _p(_B, "Beta")]), _page([])]
    )
    assert (await service.status())["can_change_profile"] is True
    choice = await service.begin_profile_choice()
    assert [p["arn"] for p in choice["profiles"]] == [_A, _B]
    assert choice["current"] == _A
    # The listing sends the External IdP token type, as the sign-in's own does.
    assert all(h.get("TokenType") == "EXTERNAL_IDP" for _, _, h in session.calls_with_headers)
    assert (await service.poll_device(choice["login_id"], _B))["status"] == "authorized"
    stored = _stored(tmp_path, "external_idp")
    assert stored.profile_arn == _B
    assert (stored.access_token, stored.refresh_token) == ("at-stored", "rt-stored")


@pytest.mark.asyncio
async def test_the_switcher_shows_a_sign_ins_one_profile(tmp_path):
    TokenStore(tmp_path).save(_company("identity_center"))
    service, _ = _service(tmp_path, responses=[_page([_p(_A, "Alpha")]), _page([])])
    choice = await service.begin_profile_choice()
    login_id = choice.pop("login_id")
    assert choice == {
        "status": "choose_profile",
        "profiles": [{"arn": _A, "name": "Alpha", "region": "us-east-1"}],
        "selected": _A,
        "current": _A,
    }
    await service.cancel(login_id)
    assert _stored(tmp_path, "identity_center").profile_arn == _A


@pytest.mark.asyncio
async def test_the_switcher_with_no_profile_says_to_contact_the_administrator(tmp_path):
    TokenStore(tmp_path).save(_company("identity_center"))
    service, _ = _service(tmp_path, responses=[_page([]), _page([])])
    with pytest.raises(auth_service.ProfileChoiceUnavailable) as err:
        await service.begin_profile_choice()
    assert err.value.code == "no_kiro_profile"
    assert "Ask your administrator" in str(err.value)
    assert service._pending == {}


# --- choice windows ---------------------------------------------------------


@pytest.mark.usefixtures("loopback_shape")
@pytest.mark.asyncio
async def test_an_approved_sign_in_still_listing_is_not_expired_by_the_callback_deadline(
    tmp_path, monkeypatch
):
    gate = asyncio.Event()
    real = control_plane.list_available_profiles

    async def _slow(*args, **kwargs):
        await gate.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(control_plane, "list_available_profiles", _slow)
    session = _IdpSession(
        gets=[_IdpResp(200, dict(_DISCOVERY))],
        posts=[
            _IdpResp(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3600}),
            _IdpResp(200, {"profiles": [_p(_A, "Alpha"), _p(_B, "Beta")]}),
            _IdpResp(200, {"profiles": []}),
        ],
    )
    service = KasLoginService(TokenStore(tmp_path), session=session)
    begin = await service.begin_loopback("external_idp", region="us-east-1")
    port, login_id = begin["port"], begin["login_id"]
    _, location = await _get(
        port, "/signin/callback", _portal_leg(_query(begin["auth_url"])["state"])
    )
    tab = asyncio.create_task(
        _get(port, "/oauth/callback", {"code": "c", "state": _query(location)["state"]})
    )
    pending = service._pending[login_id]
    await async_wait_until(
        lambda: pending.listed.choice_deadline is not None, describe=lambda: "never approved"
    )
    # The callback's own deadline has passed; the pick's has not.
    pending.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert await service.poll_device(login_id) == {"status": "pending"}
    gate.set()
    await tab
    assert (await _poll_until_terminal(service, login_id))["status"] == "choose_profile"
