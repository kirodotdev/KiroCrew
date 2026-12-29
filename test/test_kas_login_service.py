"""Tests for KasLoginService — the status/begin/poll/logout orchestration.

Network is faked at two seams: begin monkeypatches the device module's
initiate step, and poll drives the service's single-shot POST through a
scripted fake aiohttp session, so no test touches the real auth service.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiohttp
import pytest

from kiro_crew.auth import service as service_mod
from kiro_crew.auth.login import device
from kiro_crew.auth.login.device import DeviceAuthorization
from kiro_crew.auth.service import (
    MAX_POLL_TRANSPORT_FAILURES,
    KasLoginService,
    SignedOutDuringLoginError,
    UnknownIdentityError,
    UnknownLoginError,
    _parse_provider,
)
from kiro_crew.auth.store import KasToken, SocialProvider, TokenStore


class _FakeResp:
    def __init__(self, status: int, payload):
        self.status = status
        self._payload = payload
        self.headers: dict[str, str] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, *, content_type: str | None = "application/json"):
        return self._payload

    async def text(self):
        # The wire form: a dict payload is a JSON body, as the issuer sends it.
        return json.dumps(self._payload) if isinstance(self._payload, dict) else str(self._payload)


class _FakeSession:
    """Returns scripted responses per POST call, in order."""

    def __init__(self, responses: list[_FakeResp] | None = None):
        self._responses = responses or []
        self.calls: list[tuple[str, dict]] = []
        self.calls_with_headers: list[tuple[str, dict, dict]] = []
        self.closed = False

    def post(self, url, *, json=None, headers=None, proxy=None):  # noqa: A002
        self.calls.append((url, json or {}))
        self.calls_with_headers.append((url, json or {}, dict(headers or {})))
        return self._responses.pop(0)

    async def close(self):
        self.closed = True


class _FailingResp:
    """A POST whose connection never completes.

    Raises from ``__aenter__``, which is where aiohttp reports a closed keep-alive
    connection, a DNS failure or a connect timeout.
    """

    def __init__(self, err: BaseException | None = None):
        self._err = err or aiohttp.ClientConnectionError("connection closed by peer")

    async def __aenter__(self):
        raise self._err

    async def __aexit__(self, *a):
        return False


class _UnreadableResp:
    """A POST that ANSWERS and then fails while its body is read."""

    def __init__(self, status: int = 200, err: BaseException | None = None):
        self.status = status
        self._err = err or asyncio.TimeoutError()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, *, content_type: str | None = "application/json"):
        raise self._err

    async def text(self):
        raise self._err


def _device_auth(expires_in_secs: float = 300) -> DeviceAuthorization:
    return DeviceAuthorization(
        device_code="dc-1",
        user_code="ABCD-EFGH",
        verification_uri="https://app.kiro.dev/account/device",
        verification_uri_complete="https://app.kiro.dev/account/device?user_code=ABCD-EFGH",
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in_secs),
        interval_secs=0.0,
    )


def _service(tmp_path, responses=None) -> tuple[KasLoginService, _FakeSession]:
    session = _FakeSession(responses)
    return KasLoginService(TokenStore(tmp_path), session=session), session


async def _begin(service: KasLoginService, monkeypatch, auth: DeviceAuthorization) -> dict:
    async def _fake_initiate(provider, *, session):
        return auth

    monkeypatch.setattr(device, "initiate_device_authorization", _fake_initiate)
    return await service.begin_device("google")


def test_parse_provider_accepts_wire_and_lower_names():
    assert _parse_provider("Google") is SocialProvider.GOOGLE
    assert _parse_provider("github") is SocialProvider.GITHUB
    with pytest.raises(ValueError):
        _parse_provider("facebook")


@pytest.mark.asyncio
async def test_status_unauthenticated(tmp_path, monkeypatch):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", "device")
    service, _ = _service(tmp_path)
    status = await service.status()
    assert status == {
        "authenticated": False,
        "provider": "",
        "identity": "",
        "transport": "device",
        "expires_at": None,
        "expired": False,
        "has_refresh_token": False,
        "refresh_rejected": False,
        "usable": False,
        "profile": None,
        "can_change_profile": False,
    }


_COMPANY_PROFILE_ARN = "arn:aws:codewhisperer:eu-central-1:123456789012:profile/ABCDEF123456"


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["identity_center", "external_idp"])
async def test_status_names_the_region_and_account_of_a_company_profile(
    tmp_path, monkeypatch, identity
):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", "device")
    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Enterprise" if identity == "identity_center" else "ExternalIdp",
            identity=identity,
            profile_arn=_COMPANY_PROFILE_ARN,
        )
    )
    status = await KasLoginService(store, session=_FakeSession()).status()
    assert status["profile"] == {"region": "eu-central-1", "account": "123456789012"}
    # The Region and account only, never the ARN itself.
    assert _COMPANY_PROFILE_ARN not in status.values()


@pytest.mark.asyncio
async def test_status_names_no_profile_for_a_social_sign_in(tmp_path, monkeypatch):
    # A social sign-in's profile is Kiro's own, so its account is not the user's.
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", "device")
    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Google",
            identity="social",
            profile_arn=_COMPANY_PROFILE_ARN,
        )
    )
    status = await KasLoginService(store, session=_FakeSession()).status()
    assert status["profile"] is None


@pytest.mark.asyncio
async def test_status_names_no_profile_for_an_unparseable_company_arn(tmp_path, monkeypatch):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", "device")
    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Enterprise",
            identity="identity_center",
            profile_arn="arn:aws:x",
        )
    )
    status = await KasLoginService(store, session=_FakeSession()).status()
    assert status["profile"] is None


@pytest.mark.asyncio
async def test_status_reports_stored_token(tmp_path, monkeypatch):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", "loopback")
    store = TokenStore(tmp_path)
    expires = datetime.now(timezone.utc) + timedelta(hours=1)
    store.save(
        KasToken(
            access_token="at",
            expires_at=expires,
            provider="Google",
            identity="social",
            profile_arn="arn:aws:x",
        )
    )
    service = KasLoginService(store, session=_FakeSession())
    status = await service.status()
    assert status["authenticated"] is True
    assert status["provider"] == "Google"
    assert status["identity"] == "social"
    assert status["transport"] == "loopback"
    # Token-free usability fields for the dashboard card: the access token is
    # live, nothing renews it, nothing has been refused, and the shared predicate
    # (KasToken.is_usable) says the identity can still answer a callback.
    assert status["expires_at"] == expires.isoformat()
    assert status["expired"] is False
    assert status["has_refresh_token"] is False
    assert status["refresh_rejected"] is False
    assert status["usable"] is True
    # Never the credential itself, under any spelling.
    assert "access_token" not in status
    assert "refresh_token" not in status
    assert "at" not in status.values()


@pytest.mark.asyncio
async def test_status_reports_expired_without_refresh_as_unusable(tmp_path, monkeypatch):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", "device")
    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at",
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            provider="Google",
            identity="social",
            profile_arn="arn:aws:x",
        )
    )
    service = KasLoginService(store, session=_FakeSession())
    status = await service.status()
    # Still "authenticated" (something is stored) but the card must say it is
    # not usable: expired access token and nothing to renew it with.
    assert status["authenticated"] is True
    assert status["expired"] is True
    assert status["has_refresh_token"] is False
    assert status["usable"] is False


@pytest.mark.asyncio
async def test_status_reports_issuer_rejection_without_flipping_usable(tmp_path, monkeypatch):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", "device")
    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at",
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            provider="Google",
            identity="social",
            refresh_token="rt",
            profile_arn="arn:aws:x",
        )
    )
    store.mark_refresh_rejected("social")
    service = KasLoginService(store, session=_FakeSession())
    status = await service.status()
    # The refusal is REPORTED so the card can say "sign in again"; `usable`
    # still reflects the shared spawn-time predicate (a refresh token is
    # present), because a lapsed Crew identity is surfaced, not silently
    # demoted to kiro-cli's login.
    assert status["refresh_rejected"] is True
    assert status["has_refresh_token"] is True
    assert status["usable"] is True


@pytest.mark.asyncio
async def test_begin_device_returns_public_fields_only(tmp_path, monkeypatch):
    service, _ = _service(tmp_path)
    result = await _begin(service, monkeypatch, _device_auth())
    assert set(result) == {"login_id", "user_code", "verification_uri_complete", "expires_at"}
    assert result["user_code"] == "ABCD-EFGH"
    # The deviceCode is the secret half of the flow; it must not be exposed.
    assert "dc-1" not in str(result)


@pytest.mark.asyncio
async def test_poll_unknown_login_id_raises(tmp_path):
    service, _ = _service(tmp_path)
    with pytest.raises(UnknownLoginError):
        await service.poll_device("nope")


@pytest.mark.asyncio
async def test_poll_pending(tmp_path, monkeypatch):
    service, session = _service(tmp_path, [_FakeResp(200, {"status": "authorization_pending"})])
    login_id = (await _begin(service, monkeypatch, _device_auth()))["login_id"]
    assert await service.poll_device(login_id) == {"status": "pending"}
    # Sends the stashed deviceCode, never the login_id, to the auth service.
    _, body = session.calls[0]
    assert body == {"deviceCode": "dc-1", "clientId": "Kiro-CLI"}


@pytest.mark.asyncio
async def test_poll_transient_http_error_stays_pending(tmp_path, monkeypatch):
    service, _ = _service(tmp_path, [_FakeResp(500, "boom")])
    login_id = (await _begin(service, monkeypatch, _device_auth()))["login_id"]
    assert await service.poll_device(login_id) == {"status": "pending"}


@pytest.mark.asyncio
async def test_poll_local_expiry_forgets_login(tmp_path, monkeypatch):
    service, session = _service(tmp_path)
    login_id = (await _begin(service, monkeypatch, _device_auth(expires_in_secs=-1)))["login_id"]
    assert await service.poll_device(login_id) == {"status": "expired"}
    assert session.calls == []  # expired locally, no wasted network poll
    with pytest.raises(UnknownLoginError):
        await service.poll_device(login_id)


@pytest.mark.asyncio
async def test_poll_authorized_saves_token_and_forgets(tmp_path, monkeypatch):
    authorized = _FakeResp(
        200,
        {
            "status": "authorized",
            "accessToken": "at-1",
            "refreshToken": "rt-1",
            "profileArn": "arn:aws:profile/x",
            "identityProvider": "google",
            "expiresIn": 3600,
        },
    )
    service, _ = _service(tmp_path, [authorized])
    login_id = (await _begin(service, monkeypatch, _device_auth()))["login_id"]
    result = await service.poll_device(login_id)
    assert result == {"status": "authorized", "provider": "Google"}
    token = TokenStore(tmp_path).load("social")
    assert token is not None
    assert token.access_token == "at-1"
    with pytest.raises(UnknownLoginError):
        await service.poll_device(login_id)


def _authorized_google() -> _FakeResp:
    return _FakeResp(
        200,
        {
            "status": "authorized",
            "accessToken": "at-new",
            "refreshToken": "rt-new",
            "profileArn": "arn:aws:profile/new",
            "identityProvider": "google",
            "expiresIn": 3600,
        },
    )


def _stored_idc(tmp_path) -> TokenStore:
    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at-idc",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Enterprise",
            identity="identity_center",
            profile_arn="arn:aws:profile/idc",
        )
    )
    return store


@pytest.mark.asyncio
async def test_switching_account_removes_the_replaced_slot_after_the_new_one_lands(
    tmp_path, monkeypatch
):
    """The store resolves by slot priority, not recency: a Google sign-in under a
    still-stored Identity Center entry would leave the agents on the OLD account
    while the card said the switch happened. Naming the slot being replaced makes
    the switch real -- and only once the new credential is on disk."""
    store = _stored_idc(tmp_path)
    assert store.resolve().identity == "identity_center"
    service = KasLoginService(store, session=_FakeSession([_authorized_google()]))

    async def _fake_initiate(provider, *, session):
        return _device_auth()

    monkeypatch.setattr(device, "initiate_device_authorization", _fake_initiate)
    login_id = (await service.begin_device("google", replaces="identity_center"))["login_id"]
    # Nothing is removed at begin: an abandoned or failed sign-in leaves the
    # previous account exactly as it was.
    assert store.load("identity_center") is not None
    result = await service.poll_device(login_id)
    assert result["status"] == "authorized"
    assert result["replaced"] == ["identity_center"]
    assert store.load("identity_center") is None
    assert store.resolve().identity == "social"
    assert store.resolve().access_token == "at-new"


@pytest.mark.asyncio
async def test_switching_account_also_clears_slots_the_user_did_not_name(tmp_path, monkeypatch):
    """A forgotten higher-priority slot would otherwise keep winning `resolve()`
    after a switch the card reported as successful. A switch means "this is the
    one account", so every other stored slot goes -- and empty slots are not
    reported as removed."""
    store = _stored_idc(tmp_path)
    store.save(
        KasToken(
            access_token="at-bid",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="BuilderId",
            identity="builder_id",
        )
    )
    assert store.resolve().identity == "builder_id"
    service = KasLoginService(store, session=_FakeSession([_authorized_google()]))

    async def _fake_initiate(provider, *, session):
        return _device_auth()

    monkeypatch.setattr(device, "initiate_device_authorization", _fake_initiate)
    # The card only knows the identity the status showed (builder_id); the
    # identity_center entry beneath it is the one it could not have named.
    login_id = (await service.begin_device("google", replaces="builder_id"))["login_id"]
    result = await service.poll_device(login_id)
    assert result["status"] == "authorized"
    assert sorted(result["replaced"]) == ["builder_id", "identity_center"]
    assert store.load("builder_id") is None
    assert store.load("identity_center") is None
    assert store.resolve().identity == "social"


@pytest.mark.asyncio
async def test_switching_account_deletes_a_slot_even_when_its_read_fails(tmp_path, monkeypatch):
    """`load` decides what is REPORTED as replaced, never whether to delete: a
    slot whose read fails transiently is exactly the one that would otherwise
    survive the switch and resolve later."""
    store = _stored_idc(tmp_path)
    real_load = store.load

    def _flaky_load(identity):
        return None if identity == "identity_center" else real_load(identity)

    monkeypatch.setattr(store, "load", _flaky_load)
    service = KasLoginService(store, session=_FakeSession([_authorized_google()]))

    async def _fake_initiate(provider, *, session):
        return _device_auth()

    monkeypatch.setattr(device, "initiate_device_authorization", _fake_initiate)
    login_id = (await service.begin_device("google", replaces="identity_center"))["login_id"]
    result = await service.poll_device(login_id)
    assert result["status"] == "authorized"
    assert "replaced" not in result  # unreadable, so not reported...
    assert real_load("identity_center") is None  # ...but gone all the same
    assert store.resolve().identity == "social"


@pytest.mark.asyncio
async def test_replacing_the_same_slot_is_a_plain_overwrite(tmp_path, monkeypatch):
    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at-old",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Github",
            identity="social",
            profile_arn="arn:aws:profile/old",
        )
    )
    service = KasLoginService(store, session=_FakeSession([_authorized_google()]))

    async def _fake_initiate(provider, *, session):
        return _device_auth()

    monkeypatch.setattr(device, "initiate_device_authorization", _fake_initiate)
    login_id = (await service.begin_device("google", replaces="social"))["login_id"]
    result = await service.poll_device(login_id)
    assert result["status"] == "authorized"
    assert "replaced" not in result  # same slot: the save already replaced it
    assert store.resolve().access_token == "at-new"


@pytest.mark.asyncio
async def test_failed_switch_keeps_the_previous_account(tmp_path, monkeypatch):
    store = _stored_idc(tmp_path)
    service = KasLoginService(
        store, session=_FakeSession([_FakeResp(200, {"status": "expired_token"})])
    )

    async def _fake_initiate(provider, *, session):
        return _device_auth()

    monkeypatch.setattr(device, "initiate_device_authorization", _fake_initiate)
    login_id = (await service.begin_device("google", replaces="identity_center"))["login_id"]
    result = await service.poll_device(login_id)
    assert result["status"] != "authorized"
    assert store.resolve().identity == "identity_center"


@pytest.mark.asyncio
async def test_begin_refuses_an_unknown_replaces_slot(tmp_path, monkeypatch):
    service, _ = _service(tmp_path)
    with pytest.raises(UnknownIdentityError):
        await service.begin_device("google", replaces="../etc")
    with pytest.raises(UnknownIdentityError):
        await service.begin_loopback("google", replaces="nope")


@pytest.mark.asyncio
async def test_cancel_during_an_authorized_device_poll_never_persists(tmp_path, monkeypatch):
    """A cancel that lands while the approving network call is in flight wins.

    The poll learns 'authorized' only after the round-trip; by then the user may
    have clicked 'start over'. The persist step re-checks registration under the
    pending lock, so the abandoned credential is never written and the poll ends
    as an unknown login rather than a silent sign-in.
    """
    release = asyncio.Event()

    class _SlowAuthorized(_FakeResp):
        async def json(self, *, content_type: str | None = "application/json"):
            await release.wait()
            return self._payload

    payload = {
        "status": "authorized",
        "accessToken": "at-1",
        "refreshToken": "rt-1",
        "profileArn": "arn:aws:profile/x",
        "identityProvider": "google",
        "expiresIn": 3600,
    }
    service, _ = _service(tmp_path, [_SlowAuthorized(200, payload)])
    login_id = (await _begin(service, monkeypatch, _device_auth()))["login_id"]
    poll = asyncio.create_task(service.poll_device(login_id))
    await asyncio.sleep(0.05)  # the poll is now blocked inside the network call
    await service.cancel(login_id)
    release.set()
    with pytest.raises(UnknownLoginError):
        await poll
    assert TokenStore(tmp_path).resolve() is None


@pytest.mark.asyncio
async def test_poll_malformed_json_stays_pending(tmp_path, monkeypatch):
    # A 200 with an undecodable body must not crash the poll; treat as pending
    # (the flow's own expiry bounds the caller's retries).
    class _BadResp(_FakeResp):
        async def json(self):
            raise ValueError("not json")

    service, _ = _service(tmp_path, [_BadResp(200, None)])
    login_id = (await _begin(service, monkeypatch, _device_auth()))["login_id"]
    assert await service.poll_device(login_id) == {"status": "pending"}


@pytest.mark.asyncio
async def test_poll_non_object_json_stays_pending(tmp_path, monkeypatch):
    service, _ = _service(tmp_path, [_FakeResp(200, ["not", "a", "dict"])])
    login_id = (await _begin(service, monkeypatch, _device_auth()))["login_id"]
    assert await service.poll_device(login_id) == {"status": "pending"}


@pytest.mark.asyncio
async def test_poll_authorized_store_write_failure_is_error(tmp_path, monkeypatch):
    authorized = _FakeResp(
        200,
        {
            "status": "authorized",
            "accessToken": "at-1",
            "refreshToken": "rt-1",
            "profileArn": "arn:aws:profile/x",
            "identityProvider": "google",
            "expiresIn": 3600,
        },
    )
    service, _ = _service(tmp_path, [authorized])
    login_id = (await _begin(service, monkeypatch, _device_auth()))["login_id"]

    def _boom(_token):
        from kiro_crew.auth.store import TokenStoreError

        raise TokenStoreError("could not persist KAS token social")

    monkeypatch.setattr(service._store, "save", _boom)
    # Approved but unpersistable: error (not authorized), and the login is dropped.
    # The code tells the dashboard not to retry on another transport — the store
    # itself is the failure, so every flavor would hit it.
    assert await service.poll_device(login_id) == {"status": "error", "code": "token_store_failed"}
    with pytest.raises(UnknownLoginError):
        await service.poll_device(login_id)


@pytest.mark.asyncio
async def test_poll_invalid_token_is_error(tmp_path, monkeypatch):
    service, _ = _service(tmp_path, [_FakeResp(200, {"status": "invalid_token"})])
    login_id = (await _begin(service, monkeypatch, _device_auth()))["login_id"]
    assert await service.poll_device(login_id) == {"status": "error"}


@pytest.mark.asyncio
async def test_poll_authorized_without_profile_arn_is_error(tmp_path, monkeypatch):
    authorized = _FakeResp(
        200,
        {"status": "authorized", "accessToken": "at", "refreshToken": "rt"},
    )
    service, _ = _service(tmp_path, [authorized])
    login_id = (await _begin(service, monkeypatch, _device_auth()))["login_id"]
    assert await service.poll_device(login_id) == {"status": "error"}
    assert TokenStore(tmp_path).load("social") is None


@pytest.mark.asyncio
async def test_logout_deletes_identity(tmp_path):
    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Google",
            identity="social",
            profile_arn="arn:aws:x",
        )
    )
    service = KasLoginService(store, session=_FakeSession())
    await service.logout("social")
    assert store.load("social") is None


@pytest.mark.asyncio
async def test_logout_unknown_identity_raises(tmp_path):
    service, _ = _service(tmp_path)
    with pytest.raises(ValueError):
        await service.logout("../../etc/passwd")


@pytest.mark.asyncio
async def test_logout_leaves_no_identity_behind(tmp_path):
    """The card shows the slot `resolve()` picks; signing out of it must not let
    the next slot down the priority order take over the agents unseen."""
    store = _stored_idc(tmp_path)
    # identity_center outranks social, so the card shows IdC. Store both and
    # sign out of the one the card names; the other must go too.
    store.save(
        KasToken(
            access_token="at-social",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Google",
            identity="social",
            profile_arn="arn:aws:x",
        )
    )
    assert store.resolve().identity == "identity_center"
    service = KasLoginService(store, session=_FakeSession())
    await service.logout("identity_center")
    assert store.load("identity_center") is None
    assert store.load("social") is None
    assert store.resolve() is None
    # Nothing stored is a no-op, not an error.
    await service.logout("social")


@pytest.mark.asyncio
async def test_logout_drops_pending_logins_so_a_late_poll_cannot_resurrect_a_credential(
    tmp_path, monkeypatch
):
    """An approval already in flight must not land AFTER sign-out reported
    success: the pending login is gone, the poll answers UnknownLoginError, and
    the vault stays empty."""
    store = _stored_idc(tmp_path)
    service = KasLoginService(store, session=_FakeSession([_authorized_google()]))

    async def _fake_initiate(provider, *, session):
        return _device_auth()

    monkeypatch.setattr(device, "initiate_device_authorization", _fake_initiate)
    login_id = (await service.begin_device("google"))["login_id"]
    await service.logout("identity_center")
    assert store.resolve() is None
    with pytest.raises(UnknownLoginError):
        await service.poll_device(login_id)
    assert store.load("social") is None
    assert store.resolve() is None


@pytest.mark.asyncio
async def test_logout_invalidates_a_begin_that_was_already_talking_to_the_issuer(
    tmp_path, monkeypatch
):
    """A begin that started before the sign-out must not register after it: its
    poll would otherwise refill the vault the user had just emptied."""
    store = _stored_idc(tmp_path)
    service = KasLoginService(store, session=_FakeSession([_authorized_google()]))
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow_initiate(provider, *, session):
        started.set()
        await release.wait()
        return _device_auth()

    monkeypatch.setattr(device, "initiate_device_authorization", _slow_initiate)
    begin = asyncio.create_task(service.begin_device("google"))
    await started.wait()
    await service.logout("identity_center")
    release.set()
    with pytest.raises(SignedOutDuringLoginError):
        await begin
    assert service._pending == {}
    assert store.resolve() is None
    # A begin started AFTER the sign-out is a normal new login.
    login_id = (await service.begin_device("google"))["login_id"]
    result = await service.poll_device(login_id)
    assert result["status"] == "authorized"
    assert store.resolve().identity == "social"


@pytest.mark.asyncio
async def test_close_closes_owned_session(tmp_path):
    service, session = _service(tmp_path)
    await service.close()
    assert session.closed is True


@pytest.mark.asyncio
async def test_begin_device_evicts_expired_pending(tmp_path, monkeypatch):
    # An abandoned login (never polled again) must not grow _pending without
    # bound: begin_device evicts entries whose device code already expired.
    service, _ = _service(tmp_path)
    stale = (await _begin(service, monkeypatch, _device_auth(expires_in_secs=-1)))["login_id"]
    live = (await _begin(service, monkeypatch, _device_auth(expires_in_secs=300)))["login_id"]
    assert stale not in service._pending
    assert live in service._pending


# ---------------------------------------------------------------------------
# SSO-OIDC flavors: Builder ID and IAM Identity Center (IdC).
# begin is faked at the builder_id module seam; poll drives the single-shot
# token POST (and, for IdC, the control-plane profile POST) through the same
# scripted fake session as the social tests.
# ---------------------------------------------------------------------------

from kiro_crew.auth.login import builder_id, control_plane  # noqa: E402
from kiro_crew.auth.service import InvalidStartUrlError, MissingStartUrlError  # noqa: E402


def _oidc_auth(expires_in_secs: float = 300) -> builder_id.DeviceAuthorization:
    return builder_id.DeviceAuthorization(
        device_code="oidc-dc-1",
        user_code="WXYZ-1234",
        verification_uri="https://device.sso.us-east-1.amazonaws.com/",
        verification_uri_complete="https://device.sso.us-east-1.amazonaws.com/?user_code=WXYZ-1234",
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in_secs),
        interval_secs=0.0,
    )


async def _begin_oidc(service, monkeypatch, provider: str, **kwargs) -> dict:
    async def _fake_register(region, *, session, scopes=builder_id.OIDC_SCOPES):
        _fake_register.scopes = scopes  # type: ignore[attr-defined]
        return builder_id.RegisteredClient(client_id="cid-1", client_secret="csec-1", scopes=scopes)

    async def _fake_start(client, *, region, start_url, session):
        _fake_start.seen = {"region": region, "start_url": start_url}  # type: ignore[attr-defined]
        return _oidc_auth()

    monkeypatch.setattr(builder_id, "register_client", _fake_register)
    monkeypatch.setattr(builder_id, "start_device_authorization", _fake_start)
    result = await service.begin_device(provider, **kwargs)
    result["_seen"] = getattr(_fake_start, "seen", {})
    result["_scopes"] = getattr(_fake_register, "scopes", None)
    return result


@pytest.mark.asyncio
async def test_begin_builder_id_uses_default_start_url(tmp_path, monkeypatch):
    service, _ = _service(tmp_path)
    result = await _begin_oidc(service, monkeypatch, "builder_id")
    assert result["user_code"] == "WXYZ-1234"
    assert result["_seen"]["start_url"] == "https://view.awsapps.com/start"
    assert result["_seen"]["region"] == "us-east-1"


@pytest.mark.asyncio
async def test_begin_idc_requires_start_url(tmp_path):
    service, _ = _service(tmp_path)
    with pytest.raises(MissingStartUrlError):
        await service.begin_device("idc")
    with pytest.raises(MissingStartUrlError):
        await service.begin_device("idc", start_url="   ")


@pytest.mark.asyncio
async def test_begin_idc_uses_company_start_url_and_region(tmp_path, monkeypatch):
    service, _ = _service(tmp_path)
    result = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start", region="eu-west-1"
    )
    assert result["_seen"] == {
        "start_url": "https://acme.awsapps.com/start",
        "region": "eu-west-1",
    }


@pytest.mark.parametrize(
    "typed",
    [
        "acme.awsapps.com/start",  # no scheme: refused by SSO-OIDC as typed
        "https://acme.awsapps.com",  # no /start: refused by SSO-OIDC as typed
        "https://acme.awsapps.com/start/#/",  # the portal's own address bar
        "  https://acme.awsapps.com/start/  ",
    ],
)
@pytest.mark.asyncio
async def test_begin_idc_sends_the_canonical_start_url(tmp_path, monkeypatch, typed):
    """What people paste is completed to the one form SSO-OIDC accepts, and the
    same form the cloud login target stores, before AWS ever sees it."""
    service, _ = _service(tmp_path)
    result = await _begin_oidc(service, monkeypatch, "idc", start_url=typed)
    assert result["_seen"]["start_url"] == "https://acme.awsapps.com/start"
    pending = service._pending[result["login_id"]]
    assert pending.start_url == "https://acme.awsapps.com/start"


@pytest.mark.parametrize(
    "typed",
    [
        "https://ssoins-0123456789abcdef.us-west-2.portal.amazonaws.com",
        "https://ssoins-0123456789abcdef.us-west-2.portal.amazonaws.com/#/",
        "ssoins-0123456789abcdef.us-west-2.portal.amazonaws.com/",
    ],
)
@pytest.mark.asyncio
async def test_begin_idc_sends_an_instance_named_portal_with_no_path(tmp_path, monkeypatch, typed):
    """SSO-OIDC answers "Invalid start url provided" to this host with ``/start``
    added, so a portal URL pasted with no path reaches AWS with no path."""
    service, _ = _service(tmp_path)
    result = await _begin_oidc(service, monkeypatch, "idc", start_url=typed)
    canonical = "https://ssoins-0123456789abcdef.us-west-2.portal.amazonaws.com"
    assert result["_seen"]["start_url"] == canonical
    assert service._pending[result["login_id"]].start_url == canonical


@pytest.mark.parametrize(
    "typed, region, used",
    [
        ("ssoins-0123456789abcdef.us-gov-west-1.portal.amazonaws.com", "", "us-gov-west-1"),
        ("https://ssoins-0123456789abcdef.portal.us-gov-east-1.app.aws/", "", "us-gov-east-1"),
        ("https://ssoins-0123456789abcdef.eu-west-1.portal.amazonaws.com", "", "eu-west-1"),
        ("https://start.us-gov-east-1.us-gov-home.awsapps.com/directory/x", "", "us-gov-east-1"),
        ("https://start.us-gov-home.awsapps.com/directory/x", "", "us-gov-west-1"),
        ("https://start.us-gov-home.awsapps.com/directory/x", "us-gov-east-1", "us-gov-east-1"),
        ("https://example.com/start.us-gov-home.awsapps.com", "", "us-east-1"),
        # A Region the person typed wins, and any other host names none.
        ("ssoins-0123456789abcdef.us-gov-west-1.portal.amazonaws.com", "us-east-1", "us-east-1"),
        ("https://acme.awsapps.com/start", "", "us-east-1"),
        ("https://ssoins-0123456789abcdef.nowhere.portal.amazonaws.com", "", "us-east-1"),
        ("https://us-gov-west-1.portal.amazonaws.com.example.com", "", "us-east-1"),
    ],
)
@pytest.mark.asyncio
async def test_begin_idc_with_no_region_uses_the_one_the_portal_host_names(
    tmp_path, monkeypatch, typed, region, used
):
    service, _ = _service(tmp_path)
    result = await _begin_oidc(service, monkeypatch, "idc", start_url=typed, region=region)
    assert result["_seen"]["region"] == used
    assert service._pending[result["login_id"]].region == used


def test_the_region_field_shows_the_region_the_gateway_uses():
    """The company sign-in form shows this Region while the URL is typed; the same rows
    run against the form in ``website/src/components/KasSsoRegionField.test.tsx``."""
    rows = json.loads(
        (Path(__file__).parent / "fixtures" / "sso_portal_regions.json").read_text("utf-8")
    )
    for row in rows:
        used = service_mod._portal_region(service_mod._canonical_start_url(row["url"]))
        assert used == row["region"], row["url"]


@pytest.mark.parametrize(
    "typed, reason",
    [
        ("http://acme.awsapps.com/start", "not_https"),
        ("https://acme.awsapps.com/start?x=1", "characters"),
        ("https://acme.awsapps.com:abc/start", "not_a_url"),
    ],
)
@pytest.mark.asyncio
async def test_begin_idc_refuses_an_unusable_start_url_before_calling_aws(
    tmp_path, monkeypatch, typed, reason
):
    service, _ = _service(tmp_path)

    async def _never(*_a, **_k):
        raise AssertionError("SSO-OIDC must not be called for a refused start URL")

    monkeypatch.setattr(builder_id, "register_client", _never)
    with pytest.raises(InvalidStartUrlError, match="awsapps.com/start") as refused:
        await service.begin_device("idc", start_url=typed)
    # The broken rule's name, which the dashboard form says in the user's language.
    assert getattr(refused.value, "reason", None) == reason
    assert service._pending == {}


@pytest.mark.asyncio
async def test_poll_builder_id_pending_then_authorized(tmp_path, monkeypatch):
    service, session = _service(
        tmp_path,
        responses=[
            _FakeResp(400, {"error": "authorization_pending"}),
            _FakeResp(200, {"accessToken": "at-1", "refreshToken": "rt-1", "expiresIn": 3600}),
        ],
    )
    begin = await _begin_oidc(service, monkeypatch, "builder_id")
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    result = await service.poll_device(begin["login_id"])
    assert result == {"status": "authorized", "provider": "BuilderId"}
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None
    assert saved.identity == "builder_id"
    assert saved.profile_arn is None
    # The registered client rides along for refresh.
    assert saved.client_id == "cid-1"


@pytest.mark.asyncio
async def test_poll_idc_resolves_profile_arn(tmp_path, monkeypatch):
    service, session = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-2", "refreshToken": "rt-2", "expiresIn": 3600}),
            _FakeResp(
                200,
                {"profiles": [{"arn": "arn:aws:kiro:us-east-1:1:profile/p1", "profileName": "P1"}]},
            ),
            # Every control plane is asked; the other one lists nothing.
            _FakeResp(200, {"profiles": []}),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    result = await service.poll_device(begin["login_id"])
    assert result == {"status": "authorized", "provider": "Enterprise"}
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None
    assert saved.identity == "identity_center"
    assert saved.profile_arn == "arn:aws:kiro:us-east-1:1:profile/p1"
    # The control-plane call went to the regional CPS (the host kiro-cli itself
    # uses) with the fresh bearer token and the CodeWhisperer-family target.
    cp_url, cp_body, cp_headers = session.calls_with_headers[1]
    assert cp_url == "https://management.us-east-1.kiro.dev/"
    assert cp_body == {"maxResults": 10}
    assert cp_headers["X-Amz-Target"] == "AmazonCodeWhispererService.ListAvailableProfiles"
    assert cp_headers["Authorization"] == "Bearer at-2"
    assert cp_headers["Content-Type"] == "application/x-amz-json-1.0"


@pytest.mark.asyncio
async def test_poll_idc_with_no_profiles_is_error_and_saves_nothing(tmp_path, monkeypatch):
    service, _ = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-3", "expiresIn": 3600}),
            # Every control plane is asked: us-east-1, then eu-central-1.
            _FakeResp(200, {"profiles": []}),
            _FakeResp(200, {"profiles": []}),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    assert await service.poll_device(begin["login_id"]) == {
        "status": "error",
        "code": "no_kiro_profile",
    }
    assert TokenStore(tmp_path).resolve() is None
    # Terminal: the entry is dropped, a re-poll is unknown.
    with pytest.raises(UnknownLoginError):
        await service.poll_device(begin["login_id"])


@pytest.mark.asyncio
async def test_poll_idc_control_plane_failure_is_error(tmp_path, monkeypatch):
    service, _ = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-4", "expiresIn": 3600}),
            _FakeResp(403, {"message": "forbidden"}),
            _FakeResp(403, {"message": "forbidden"}),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    # Every host refused, so nothing is known about the account's profiles: the
    # code must not claim there are none.
    assert await service.poll_device(begin["login_id"]) == {
        "status": "error",
        "code": "profile_lookup_failed",
        "refusal": {"status": 403},
    }
    assert TokenStore(tmp_path).resolve() is None
    with pytest.raises(UnknownLoginError):
        await service.poll_device(begin["login_id"])


@pytest.mark.asyncio
async def test_poll_idc_one_refusal_and_one_empty_list_is_lookup_failed(tmp_path, monkeypatch):
    # The refusing host may be the one that holds the profile, so an empty list
    # from the other host must not be reported as "no Kiro profile".
    service, _ = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-5", "expiresIn": 3600}),
            _FakeResp(403, {"message": "forbidden"}),
            _FakeResp(200, {"profiles": []}),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    assert await service.poll_device(begin["login_id"]) == {
        "status": "error",
        "code": "profile_lookup_failed",
        "refusal": {"status": 403},
    }
    assert TokenStore(tmp_path).resolve() is None


@pytest.mark.asyncio
async def test_poll_idc_one_refusal_and_one_profile_signs_in(tmp_path, monkeypatch):
    arn = "arn:the-answering-hosts-profile"
    service, _ = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-6", "expiresIn": 3600}),
            _FakeResp(403, {"message": "forbidden"}),
            _FakeResp(200, {"profiles": [{"arn": arn, "profileName": "P"}]}),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    assert await service.poll_device(begin["login_id"]) == {
        "status": "authorized",
        "provider": "Enterprise",
    }
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None and saved.profile_arn == arn


_US_CPS = "https://management.us-east-1.kiro.dev/"
_EU_CPS = "https://management.eu-central-1.kiro.dev/"


@pytest.mark.asyncio
async def test_poll_idc_refused_profile_lookup_logs_what_it_asked(tmp_path, monkeypatch, caplog):
    """A refused lookup names the start URL, region and control planes in its final line.

    Without them a browser approved as another user, a wrong start URL and a wrong
    region all leave the same line, and the log cannot say which one happened.
    """
    refused = _FakeResp(403, {"message": "forbidden"})
    service, _ = _service(
        tmp_path,
        responses=[_FakeResp(200, {"accessToken": "at-log", "expiresIn": 3600}), refused, refused],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start", region="eu-west-1"
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.auth.service"):
        await service.poll_device(begin["login_id"])
    [line] = [
        r.getMessage()
        for r in caplog.records
        if "could not resolve IdC profile ARN" in r.getMessage()
    ]
    assert "start URL https://acme.awsapps.com/start" in line
    assert "region eu-west-1" in line
    assert f"control planes asked: {_EU_CPS}, {_US_CPS}" in line
    assert "at-log" not in line


@pytest.mark.parametrize(
    "region, home, other",
    [("us-east-1", _US_CPS, _EU_CPS), ("eu-west-1", _EU_CPS, _US_CPS)],
)
@pytest.mark.parametrize(
    "home_answer",
    [_FakeResp(200, {"profiles": []}), _FakeResp(403, {"message": "forbidden"})],
    ids=["no-profiles", "refused"],
)
@pytest.mark.asyncio
async def test_poll_idc_finds_a_profile_on_another_regions_control_plane(
    tmp_path, monkeypatch, region, home, other, home_answer
):
    """An Identity Center whose Kiro profile is served by another region's control plane.

    For example a us-east-1 instance holding an eu-central-1 profile. The sign-in
    region's own control plane is asked first and has nothing for this account, so the
    login goes on to the other one instead of ending as "no available Kiro profiles".
    """
    arn = "arn:the-other-control-planes-profile"
    service, session = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-other", "expiresIn": 3600}),
            home_answer,
            _FakeResp(200, {"profiles": [{"arn": arn, "profileName": "Other"}]}),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start", region=region
    )
    result = await service.poll_device(begin["login_id"])
    assert result == {"status": "authorized", "provider": "Enterprise"}
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None and saved.profile_arn == arn
    assert [url for url, _ in session.calls if "kiro.dev" in url] == [home, other]


@pytest.mark.asyncio
async def test_poll_oidc_expired_token_reports_expired(tmp_path, monkeypatch):
    service, _ = _service(tmp_path, responses=[_FakeResp(400, {"error": "expired_token"})])
    begin = await _begin_oidc(service, monkeypatch, "builder_id")
    assert await service.poll_device(begin["login_id"]) == {"status": "expired"}
    with pytest.raises(UnknownLoginError):
        await service.poll_device(begin["login_id"])


@pytest.mark.asyncio
async def test_poll_oidc_multi_profile_asks_which_to_use(tmp_path, monkeypatch):
    service, _ = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-5", "expiresIn": 3600}),
            _FakeResp(
                200,
                {
                    "profiles": [
                        {"arn": "arn:one", "profileName": "One"},
                        {"arn": "arn:two", "profileName": "Two"},
                    ]
                },
            ),
            _FakeResp(200, {"profiles": []}),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    result = await service.poll_device(begin["login_id"])
    assert result["status"] == "choose_profile"
    assert [p["arn"] for p in result["profiles"]] == ["arn:one", "arn:two"]
    assert result["selected"] == "arn:one"
    assert TokenStore(tmp_path).resolve() is None


_PROFILE_ARN = "arn:aws:codewhisperer:us-east-1:305277579777:profile/W9XPAPWM3D77"


def _page(profiles: list[dict], next_token=None) -> _FakeResp:
    payload: dict = {"profiles": profiles}
    if next_token is not None:
        payload["nextToken"] = next_token
    return _FakeResp(200, payload)


@pytest.mark.asyncio
async def test_poll_idc_follows_next_token_past_an_empty_first_page(tmp_path, monkeypatch):
    """A first page with no profiles but a nextToken is not "no profiles".

    kiro-cli follows the paginator to the end, so an account whose profile only
    appears on page 2 signs in there; Crew must store that profile, not fail.
    """
    service, session = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-pg", "refreshToken": "rt-pg", "expiresIn": 3600}),
            _page([], next_token="tok-1"),
            _page([{"arn": _PROFILE_ARN, "profileName": "Kiro"}]),
            _page([]),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://d-90675371ec.awsapps.com/start"
    )
    result = await service.poll_device(begin["login_id"])
    assert result == {"status": "authorized", "provider": "Enterprise"}
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None and saved.profile_arn == _PROFILE_ARN
    first, second = session.calls_with_headers[1:3]
    assert first[0] == second[0] == "https://management.us-east-1.kiro.dev/"
    assert first[1] == {"maxResults": 10}
    assert second[1] == {"maxResults": 10, "nextToken": "tok-1"}
    assert second[2]["Authorization"] == "Bearer at-pg"


@pytest.mark.asyncio
async def test_list_available_profiles_reads_every_page_of_every_host():
    session = _FakeSession(
        [
            _page([], next_token="t1"),
            _page([{"arn": "arn:a", "profileName": "A"}], next_token="t2"),
            _page([{"arn": "arn:b", "profileName": "B"}]),
            _page([]),
        ]
    )
    listing = await control_plane.list_available_profiles("at", region="us-east-1", session=session)
    assert [p.arn for p in listing.profiles] == ["arn:a", "arn:b"]
    assert listing.pages == 3
    assert listing.url == "https://management.us-east-1.kiro.dev/"
    assert [u for u, _ in session.calls] == [_US_CPS, _US_CPS, _US_CPS, _EU_CPS]


@pytest.mark.asyncio
async def test_list_available_profiles_single_page_reads_one_page():
    session = _FakeSession([_page([{"arn": "arn:a", "profileName": "A"}]), _page([])])
    listing = await control_plane.list_available_profiles("at", region="us-east-1", session=session)
    assert [p.arn for p in listing.profiles] == ["arn:a"]
    assert listing.pages == 1
    assert [u for u, _ in session.calls] == [_US_CPS, _EU_CPS]


@pytest.mark.asyncio
async def test_list_available_profiles_page_cap_stops_a_token_loop():
    """A service that never stops handing out fresh tokens cannot hang sign-in."""
    cap = control_plane._MAX_PAGES
    # The other control plane refuses, so every host failed and the cap error is raised.
    session = _FakeSession(
        [_page([], next_token=f"t{i}") for i in range(cap)] + [_FakeResp(403, {"m": "no"})]
    )
    with pytest.raises(control_plane.ControlPlaneError, match=f"within {cap} pages"):
        await control_plane.list_available_profiles("at", region="us-east-1", session=session)
    assert len(session.calls) == cap + 1


@pytest.mark.asyncio
async def test_list_available_profiles_refuses_a_repeated_token():
    session = _FakeSession(
        [_page([], next_token="t1"), _page([], next_token="t2"), _page([], next_token="t1")]
        + [_FakeResp(403, {"m": "no"})]
    )
    with pytest.raises(control_plane.ControlPlaneError, match="repeated a page token"):
        await control_plane.list_available_profiles("at", region="us-east-1", session=session)
    assert len(session.calls) == 4


@pytest.mark.parametrize(
    "second_page",
    [
        _FakeResp(500, {"message": "boom"}),
        _FakeResp(200, {"nextToken": "t2"}),
        _FakeResp(200, ["not", "an", "object"]),
        _FakeResp(200, {"profiles": [], "nextToken": 7}),
    ],
    ids=["non-200", "no-profiles-list", "non-object", "non-string-token"],
)
@pytest.mark.asyncio
async def test_poll_idc_bad_later_page_is_error_and_saves_nothing(
    tmp_path, monkeypatch, second_page
):
    """A bad page 2 after an empty page 1 fails the sign-in: no profile was found,
    and the host that failed may be the one holding it."""
    service, _ = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-bad", "expiresIn": 3600}),
            _page([], next_token="t1"),
            second_page,
            # The other control plane lists nothing. The refusing host may hold the
            # profile, so the sign-in reports a failed lookup, not "no profile".
            _page([]),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    assert await service.poll_device(begin["login_id"]) == {
        "status": "error",
        "code": "profile_lookup_failed",
        "refusal": {"status": second_page.status},
    }
    assert TokenStore(tmp_path).resolve() is None


@pytest.mark.asyncio
async def test_poll_idc_uses_a_profile_found_before_a_bad_later_page(tmp_path, monkeypatch):
    """Page 1 lists a profile and offers a nextToken: a bad page 2 ends that host's
    listing but keeps the page-1 profile, and the next host is still asked."""
    service, session = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-first", "expiresIn": 3600}),
            _page([{"arn": _PROFILE_ARN, "profileName": "Kiro"}], next_token="t1"),
            _FakeResp(500, {"message": "boom"}),
            _page([]),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    assert await service.poll_device(begin["login_id"]) == {
        "status": "authorized",
        "provider": "Enterprise",
    }
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None and saved.profile_arn == _PROFILE_ARN
    assert [url for url, _ in session.calls if url in (_US_CPS, _EU_CPS)] == [
        _US_CPS,
        _US_CPS,
        _EU_CPS,
    ]


@pytest.mark.asyncio
async def test_poll_idc_zero_profiles_warning_names_region_host_pages_and_start_url(
    tmp_path, monkeypatch, caplog
):
    service, _ = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "secret-at", "refreshToken": "rt", "expiresIn": 3600}),
            _page([], next_token="tok-1"),
            _page([]),
            # The other control plane, asked next, lists nothing either.
            _page([]),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.auth.service"):
        assert await service.poll_device(begin["login_id"]) == {
            "status": "error",
            "code": "no_kiro_profile",
        }
    [record] = [r for r in caplog.records if "no available Kiro profiles" in r.getMessage()]
    # The whole line is compared, so each host and the start URL are pinned to
    # their own field rather than matched anywhere in the text.
    assert record.getMessage() == (
        "IdC login has no available Kiro profiles (IdC region us-east-1, control plane "
        "https://management.us-east-1.kiro.dev/, https://management.eu-central-1.kiro.dev/, "
        "3 page(s) read, start URL https://acme.awsapps.com/start)"
    )
    assert "secret-at" not in caplog.text
    assert "Bearer" not in caplog.text


@pytest.mark.asyncio
async def test_begin_oidc_rejects_url_metacharacter_regions(tmp_path):
    """A crafted region must never reach hostname interpolation.

    ``oidc_url`` builds ``https://oidc.<region>.amazonaws.com`` by string
    interpolation, so a region like ``evil.com/`` or ``x@attacker/`` would
    redirect client registration and token exchange to an attacker host.
    """
    service, _ = _service(tmp_path)
    from kiro_crew.auth.service import InvalidRegionError

    for bad in (
        "evil.com/",
        "us-east-1.evil.com",
        "us-east-1/",
        "x@attacker",
        "us-east-1:443",
        "US-EAST-1",
        "useast1",
        "us-east-",
    ):
        with pytest.raises(InvalidRegionError):
            await service.begin_device("builder_id", region=bad)
        with pytest.raises(InvalidRegionError):
            await service.begin_device("idc", start_url="https://a.awsapps.com/start", region=bad)


@pytest.mark.asyncio
async def test_begin_oidc_accepts_real_region_grammar(tmp_path, monkeypatch):
    service, _ = _service(tmp_path)
    for good in ("us-east-1", "eu-west-1", "us-gov-west-1", "ap-southeast-3"):
        result = await _begin_oidc(
            service, monkeypatch, "idc", start_url="https://a.awsapps.com/start", region=good
        )
        assert result["_seen"]["region"] == good


def test_control_plane_url_is_the_regional_cps_host():
    """IdC profile resolution must hit the CPS host kiro-cli uses, not a derived one.

    A hostname derived from the vendored client's service id has no DNS record: the
    device code gets redeemed, then the profile call dies in the resolver and the
    dashboard reads a 502 for a login that succeeded. Pin the real hosts (kiro-cli
    ``Endpoint::cps_for_region``) and the us-east-1 fallback for regions without a CPS.
    """
    assert control_plane.control_plane_url("us-east-1") == "https://management.us-east-1.kiro.dev/"
    assert (
        control_plane.control_plane_url("eu-central-1")
        == "https://management.eu-central-1.kiro.dev/"
    )
    # eu-west-1 is the EU region the dashboard picker offers, and it has no CPS
    # host of its own: its profiles live on the Frankfurt control plane, so a
    # sign-in from it asks that host first.
    assert (
        control_plane.control_plane_url("eu-west-1") == "https://management.eu-central-1.kiro.dev/"
    )
    # No dedicated CPS for that region: same fallback as kiro-cli's DEFAULT_ENDPOINT.
    assert control_plane.control_plane_url("ap-southeast-2") == control_plane.control_plane_url(
        "us-east-1"
    )
    assert "amazonaws.com" not in control_plane.control_plane_url("us-east-1")


@pytest.mark.asyncio
async def test_control_plane_tolerates_amz_json_content_type(tmp_path, monkeypatch):
    """The control plane replies application/x-amz-json-1.0, not application/json.

    aiohttp's default ``resp.json()`` gate raises ContentTypeError for that, which
    would turn EVERY IdC profile resolution into {"status": "error"}. Pin that the
    reader passes content_type=None by faking aiohttp's strict behavior.
    """

    class _AmzResp(_FakeResp):
        async def json(self, *, content_type: str | None = "application/json"):
            if content_type is not None:
                import aiohttp

                raise aiohttp.ContentTypeError(request_info=None, history=())
            return self._payload

    service, session = _service(tmp_path)
    session._responses = [
        _FakeResp(200, {"accessToken": "at-ct", "expiresIn": 3600}),
        _AmzResp(200, {"profiles": [{"arn": "arn:ct", "profileName": "CT"}]}),
        _AmzResp(200, {"profiles": []}),
    ]
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    result = await service.poll_device(begin["login_id"])
    assert result == {"status": "authorized", "provider": "Enterprise"}
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None and saved.profile_arn == "arn:ct"


@pytest.mark.asyncio
async def test_poll_oidc_undecodable_body_is_pending_not_500(tmp_path, monkeypatch):
    """A malformed token-endpoint body (proxy/LB outage page) must read as pending.

    The social poll already treats the identical condition as a transient hiccup;
    an unguarded ``resp.json()`` here would instead propagate ValueError out of
    the API handler as an uncoded 500.
    """

    class _BrokenResp(_FakeResp):
        async def json(self, *, content_type: str | None = "application/json"):
            raise ValueError("unexpected mimetype / undecodable body")

    service, session = _service(tmp_path)
    session._responses = [
        _BrokenResp(200, None),
        _FakeResp(200, {"accessToken": "at-r", "refreshToken": "rt-r", "expiresIn": 3600}),
    ]
    begin = await _begin_oidc(service, monkeypatch, "builder_id")
    # Transient: pending, entry retained; the next poll succeeds normally.
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    assert await service.poll_device(begin["login_id"]) == {
        "status": "authorized",
        "provider": "BuilderId",
    }


@pytest.mark.asyncio
async def test_oidc_malformed_200_bodies_raise_flow_error_not_crash():
    """A 200 with an unexpected JSON shape must raise BuilderIdAuthError.

    Bare KeyError/AttributeError/ValueError would escape the API handler (which
    catches only the flow's own error types) as an uncoded HTTP 500.
    """
    import aiohttp as _aiohttp  # noqa: F401  (parity with prod import path)

    cases = [
        ("register non-object", _FakeResp(200, ["not", "a", "dict"]), "register"),
        ("register missing clientId", _FakeResp(200, {"clientSecret": "s"}), "register"),
        ("device-auth non-object", _FakeResp(200, 42), "device"),
        ("device-auth missing deviceCode", _FakeResp(200, {"userCode": "U"}), "device"),
        (
            "device-auth non-numeric expiresIn",
            _FakeResp(
                200,
                {
                    "deviceCode": "d",
                    "userCode": "u",
                    "verificationUri": "v",
                    "verificationUriComplete": "vc",
                    "expiresIn": "soon",
                },
            ),
            "device",
        ),
    ]
    for label, resp, step in cases:
        session = _FakeSession([resp])
        with pytest.raises(builder_id.BuilderIdAuthError):
            if step == "register":
                await builder_id.register_client("us-east-1", session=session)
            else:
                client = builder_id.RegisteredClient(client_id="c", client_secret="s")
                await builder_id.start_device_authorization(
                    client, region="us-east-1", session=session
                )


@pytest.mark.asyncio
async def test_oidc_poll_non_object_200_is_terminal_error(tmp_path, monkeypatch):
    """A decodable-but-non-object CreateToken 200 ends the login as a coded error."""
    service, session = _service(tmp_path)
    session._responses = [_FakeResp(200, ["weird"])]
    begin = await _begin_oidc(service, monkeypatch, "builder_id")
    assert await service.poll_device(begin["login_id"]) == {"status": "error"}
    assert TokenStore(tmp_path).resolve() is None


# ---------------------------------------------------------------------------
# A poll that never reaches the issuer is a network hiccup, not a dead login.
# The dashboard treats the handler's 502 as terminal, so the budget below is
# what keeps one dropped packet from destroying an approvable login.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_poll_absorbs_consecutive_transport_failures_then_recovers(tmp_path, monkeypatch):
    service, _ = _service(
        tmp_path,
        responses=[_FailingResp() for _ in range(MAX_POLL_TRANSPORT_FAILURES)]
        + [_authorized_google()],
    )
    begin = await _begin(service, monkeypatch, _device_auth())
    for _ in range(MAX_POLL_TRANSPORT_FAILURES):
        # Reported as pending, and the login stays registered: a following poll
        # is answered rather than raising UnknownLoginError.
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    assert await service.poll_device(begin["login_id"]) == {
        "status": "authorized",
        "provider": "Google",
    }
    assert TokenStore(tmp_path).resolve() is not None


@pytest.mark.asyncio
async def test_poll_transport_failure_budget_resets_after_an_answered_poll(tmp_path, monkeypatch):
    """An answered poll clears the count, so only a SUSTAINED outage crosses it."""
    failures = [_FailingResp() for _ in range(MAX_POLL_TRANSPORT_FAILURES)]
    answered = _FakeResp(200, {"status": "authorization_pending"})
    service, _ = _service(tmp_path, responses=failures + [answered] + list(failures))
    begin = await _begin(service, monkeypatch, _device_auth())
    for _ in range(MAX_POLL_TRANSPORT_FAILURES):
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    # Fresh budget: the same number of failures is absorbed again.
    for _ in range(MAX_POLL_TRANSPORT_FAILURES):
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}


@pytest.mark.asyncio
async def test_poll_reports_a_sustained_outage(tmp_path, monkeypatch):
    """Past the budget the error is raised, so the handler answers its coded 502."""
    service, _ = _service(
        tmp_path, responses=[_FailingResp() for _ in range(MAX_POLL_TRANSPORT_FAILURES + 1)]
    )
    begin = await _begin(service, monkeypatch, _device_auth())
    for _ in range(MAX_POLL_TRANSPORT_FAILURES):
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    with pytest.raises(aiohttp.ClientConnectionError):
        await service.poll_device(begin["login_id"])


@pytest.mark.asyncio
async def test_poll_absorbs_a_connect_timeout(tmp_path, monkeypatch):
    """A timeout is the same class of hiccup as a dropped connection."""
    service, _ = _service(tmp_path, responses=[_FailingResp(asyncio.TimeoutError())])
    begin = await _begin(service, monkeypatch, _device_auth())
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}


@pytest.mark.asyncio
async def test_poll_oidc_absorbs_transport_failures_then_reports_outage(tmp_path, monkeypatch):
    """The SSO-OIDC poll carries the same budget as the social one."""
    service, _ = _service(
        tmp_path, responses=[_FailingResp() for _ in range(MAX_POLL_TRANSPORT_FAILURES + 1)]
    )
    begin = await _begin_oidc(service, monkeypatch, "builder_id")
    for _ in range(MAX_POLL_TRANSPORT_FAILURES):
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    with pytest.raises(aiohttp.ClientConnectionError):
        await service.poll_device(begin["login_id"])


@pytest.mark.asyncio
async def test_auth_session_binds_an_explicit_timeout(tmp_path):
    """aiohttp's 5-minute default would hang a poll far past its own cadence."""
    service = KasLoginService(TokenStore(tmp_path))
    try:
        session = await service._http()
        assert session.timeout.total == 30
        assert session.timeout.connect == 10
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_poll_answer_that_cannot_be_read_costs_no_budget(tmp_path, monkeypatch):
    """A body read that fails still proves the issuer is up, so it charges nothing.

    Charging it would shorten the next outage's tolerance: an answered poll would
    leave only two connection failures before the login is reported dead.
    """
    service, _ = _service(
        tmp_path,
        responses=[_UnreadableResp()]
        + [_FailingResp() for _ in range(MAX_POLL_TRANSPORT_FAILURES)]
        + [_authorized_google()],
    )
    begin = await _begin(service, monkeypatch, _device_auth())
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    # Full budget still available after the unreadable answer.
    for _ in range(MAX_POLL_TRANSPORT_FAILURES):
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    assert await service.poll_device(begin["login_id"]) == {
        "status": "authorized",
        "provider": "Google",
    }


@pytest.mark.asyncio
async def test_poll_unreadable_error_response_costs_no_budget(tmp_path, monkeypatch):
    """Same for a non-200 whose body cannot be read."""
    service, _ = _service(
        tmp_path,
        responses=[_UnreadableResp(status=503)]
        + [_FailingResp() for _ in range(MAX_POLL_TRANSPORT_FAILURES)]
        + [_FailingResp()],
    )
    begin = await _begin(service, monkeypatch, _device_auth())
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    for _ in range(MAX_POLL_TRANSPORT_FAILURES):
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    with pytest.raises(aiohttp.ClientConnectionError):
        await service.poll_device(begin["login_id"])


@pytest.mark.asyncio
async def test_poll_error_response_in_a_broken_charset_is_still_pending(tmp_path, monkeypatch):
    """A mislabelled charset makes decoding the body raise UnicodeDecodeError.

    The body is only log material, so its decode failure must not escape as an
    uncoded 500 and end an approvable login.
    """
    broken = UnicodeDecodeError("utf-8", b"\xff\xfe", 0, 1, "invalid start byte")
    service, _ = _service(
        tmp_path,
        responses=[_UnreadableResp(status=502, err=broken), _authorized_google()],
    )
    begin = await _begin(service, monkeypatch, _device_auth())
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    assert await service.poll_device(begin["login_id"]) == {
        "status": "authorized",
        "provider": "Google",
    }


@pytest.mark.asyncio
async def test_poll_oidc_answer_that_cannot_be_read_costs_no_budget(tmp_path, monkeypatch):
    """The SSO-OIDC token poll reads its body the same way, so it counts nothing."""
    service, _ = _service(
        tmp_path,
        responses=[_UnreadableResp()]
        + [_FailingResp() for _ in range(MAX_POLL_TRANSPORT_FAILURES)],
    )
    begin = await _begin_oidc(service, monkeypatch, "builder_id")
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    for _ in range(MAX_POLL_TRANSPORT_FAILURES):
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}


# --- relay viewer control plane (gamma) asked first --------------------------------

_GAMMA_CPS = "https://management.gamma.kiro.example"


def _viewer_config(monkeypatch, *, enabled: bool, url: str, prefix: str = "") -> None:
    """Point the service's config read at a tunnel section with these viewer settings."""
    from types import SimpleNamespace

    from kiro_crew.config import loader

    tunnel = SimpleNamespace(
        relay_viewer_enabled=enabled,
        relay_viewer_cps_url=url,
        relay_viewer_oidc_scope_prefix=prefix,
    )
    monkeypatch.setattr(
        loader.KiroCrewConfig,
        "load",
        classmethod(lambda cls, *a, **k: SimpleNamespace(tunnel=tunnel)),
    )


@pytest.mark.asyncio
async def test_poll_idc_asks_the_relay_viewer_control_plane_first(tmp_path, monkeypatch):
    """A gamma profile lives only at the viewer's gamma CPS, so that host is asked first."""
    _viewer_config(monkeypatch, enabled=True, url=_GAMMA_CPS)
    arn = "arn:aws:codewhisperer:us-east-1:111122223333:profile/GAMMA"
    service, session = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-g", "expiresIn": 3600}),
            _page([{"arn": arn, "profileName": "Gamma"}]),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start", region="us-west-2"
    )
    assert await service.poll_device(begin["login_id"]) == {
        "status": "authorized",
        "provider": "Enterprise",
    }
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None and saved.profile_arn == arn
    cps_calls = [c for c in session.calls_with_headers if "kiro" in c[0]]
    assert [c[0] for c in cps_calls] == [_GAMMA_CPS]
    assert cps_calls[0][2]["Authorization"] == "Bearer at-g"


@pytest.mark.parametrize(
    "enabled, url",
    [(False, _GAMMA_CPS), (True, ""), (True, "http://management.rejected.kiro.example")],
    ids=["viewer-off", "url-unset", "url-rejected"],
)
@pytest.mark.asyncio
async def test_poll_idc_without_the_viewer_asks_only_the_prod_control_planes(
    tmp_path, monkeypatch, enabled, url
):
    _viewer_config(monkeypatch, enabled=enabled, url=url)
    service, session = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-p", "expiresIn": 3600}),
            _page([]),
            _page([]),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    assert await service.poll_device(begin["login_id"]) == {
        "status": "error",
        "code": "no_kiro_profile",
    }
    assert [u for u, _ in session.calls if "kiro" in u] == [_US_CPS, _EU_CPS]


@pytest.mark.parametrize(
    "viewer_answer",
    [
        _FakeResp(403, {"message": "forbidden"}),
        _UnreadableResp(
            status=502, err=UnicodeDecodeError("utf-8", b"\xff\xfe", 0, 1, "invalid start byte")
        ),
        _FailingResp(aiohttp.ClientConnectionError("name does not resolve")),
        _FailingResp(asyncio.TimeoutError()),
        _page([]),
    ],
    ids=["refused", "refused-undecodable-body", "connect-error", "timeout", "no-profiles"],
)
@pytest.mark.asyncio
async def test_poll_idc_falls_through_to_prod_when_the_viewer_host_has_nothing(
    tmp_path, monkeypatch, viewer_answer
):
    _viewer_config(monkeypatch, enabled=True, url=_GAMMA_CPS)
    arn = "arn:aws:codewhisperer:us-east-1:111122223333:profile/PROD"
    service, session = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-f", "expiresIn": 3600}),
            viewer_answer,
            _page([{"arn": arn, "profileName": "Prod"}]),
            _page([]),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    assert await service.poll_device(begin["login_id"]) == {
        "status": "authorized",
        "provider": "Enterprise",
    }
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None and saved.profile_arn == arn
    assert [u for u, _ in session.calls if "kiro" in u] == [_GAMMA_CPS, _US_CPS, _EU_CPS]


@pytest.mark.asyncio
async def test_poll_idc_unreachable_viewer_host_and_empty_prod_is_lookup_failed(
    tmp_path, monkeypatch
):
    """The viewer host may hold the profile, so empty prod lists do not mean "no profile"."""
    _viewer_config(monkeypatch, enabled=True, url=_GAMMA_CPS)
    service, _ = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at-u", "expiresIn": 3600}),
            _FailingResp(asyncio.TimeoutError()),
            _page([]),
            _page([]),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    assert await service.poll_device(begin["login_id"]) == {
        "status": "error",
        "code": "profile_lookup_failed",
    }
    assert TokenStore(tmp_path).resolve() is None


@pytest.mark.asyncio
async def test_list_available_profiles_does_not_ask_a_prod_viewer_url_twice():
    session = _FakeSession([_page([]), _page([])])
    listing = await control_plane.list_available_profiles(
        "at", region="us-east-1", session=session, viewer_cps_url=_US_CPS.rstrip("/")
    )
    assert listing.profiles == []
    assert [u for u, _ in session.calls] == [_US_CPS.rstrip("/"), _EU_CPS]


# --- OIDC scopes change only with an explicit scope prefix ----------------------------

_PUBLIC_SCOPES = (
    "codewhisperer:completions",
    "codewhisperer:analysis",
    "codewhisperer:conversations",
)
# A made-up prefix: the tests never name a real non-prod one.
_TEST_PREFIX = "test_prefix"
_PREFIXED_SCOPES = (
    "test_prefix:completions",
    "test_prefix:analysis",
    "test_prefix:conversations",
)


@pytest.mark.parametrize(
    "enabled, url, prefix, expected",
    [
        (True, _GAMMA_CPS, "", _PUBLIC_SCOPES),
        (True, _US_CPS, "", _PUBLIC_SCOPES),
        (False, "", "", _PUBLIC_SCOPES),
        (True, _GAMMA_CPS, _TEST_PREFIX, _PREFIXED_SCOPES),
        (False, "", _TEST_PREFIX, _PREFIXED_SCOPES),
    ],
    ids=["viewer-non-prod-unset", "viewer-prod-unset", "viewer-off-unset", "set", "set-viewer-off"],
)
@pytest.mark.parametrize("provider", ["idc", "builder_id"])
@pytest.mark.asyncio
async def test_begin_oidc_changes_scopes_only_with_the_scope_prefix_setting(
    tmp_path, monkeypatch, provider, enabled, url, prefix, expected
):
    """The viewer's control plane URL never changes the scopes, prod or not; only the
    explicit prefix does, for both SSO-OIDC flows."""
    _viewer_config(monkeypatch, enabled=enabled, url=url, prefix=prefix)
    service, _ = _service(tmp_path)
    kwargs = {"start_url": "https://acme.awsapps.com/start"} if provider == "idc" else {}
    begin = await _begin_oidc(service, monkeypatch, provider, **kwargs)
    assert begin["_scopes"] == expected


@pytest.mark.parametrize(
    "prefix", ["", "Bad", "has:colon", "has space", "x" * 64, "9lead", "dash-ed"]
)
def test_an_invalid_scope_prefix_keeps_the_public_scopes(prefix):
    from kiro_crew.auth.login import endpoints

    assert endpoints.oidc_scopes(prefix) == _PUBLIC_SCOPES
    assert endpoints.oidc_scopes(_TEST_PREFIX) == _PREFIXED_SCOPES
    assert endpoints.OIDC_SCOPES == _PUBLIC_SCOPES


@pytest.mark.parametrize(
    "prefix, recorded",
    [(_TEST_PREFIX, list(_PREFIXED_SCOPES)), ("", None)],
    ids=["prefix-set", "prod"],
)
@pytest.mark.asyncio
async def test_poll_idc_records_non_default_scopes_on_the_saved_token(
    tmp_path, monkeypatch, prefix, recorded
):
    """The saved token says which scopes its registration holds, so the next sign-in
    reuses it only for the same ones; a prod token is stored exactly as before."""
    _viewer_config(monkeypatch, enabled=True, url=_GAMMA_CPS, prefix=prefix)
    arn = "arn:aws:codewhisperer:us-east-1:111122223333:profile/P"
    service, _ = _service(
        tmp_path,
        responses=[
            _FakeResp(200, {"accessToken": "at", "expiresIn": 3600}),
            _page([{"arn": arn, "profileName": "P"}]),
        ],
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    assert (await service.poll_device(begin["login_id"]))["status"] == "authorized"
    saved = TokenStore(tmp_path).resolve()
    assert saved is not None
    assert saved.extra.get(builder_id.OIDC_SCOPES_EXTRA_KEY) == recorded
