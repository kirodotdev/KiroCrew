"""A sign-in that names no slot to replace removes every slot that outranks it.

The store resolves by fixed slot order, so an older entry above a new sign-in would
be the one in use. These pin which slots the login service removes after the save,
and which it keeps.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from test_kas_login_service import (
    _authorized_google,
    _begin_oidc,
    _device_auth,
    _FakeResp,
    _FakeSession,
)

from kiro_crew.auth import store as store_module
from kiro_crew.auth.login import device
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore, TokenStoreError


def _store_higher(store: TokenStore, identity: str, state: str) -> None:
    """Store an *identity* slot that is ``lapsed`` (expired, no refresh token),
    ``rejected`` (issuer refused its refresh, recorded on disk by another process),
    ``refused`` (refused in this process only), ``blocked`` (expired, a refresh token
    but no client secret to use it), ``unregistered`` (expired, its client
    registration expired too) or ``live``."""
    expired = state != "live"
    store.save(
        KasToken(
            access_token=f"at-{identity}",
            expires_at=datetime.now(timezone.utc)
            + (timedelta(hours=-1) if expired else timedelta(hours=1)),
            provider="BuilderId" if identity == "builder_id" else "ExternalIdp",
            identity=identity,
            refresh_token=None if state == "lapsed" else f"rt-{identity}",
            client_id="cid-old",
            client_secret=None if state == "blocked" else "csec-old",
            client_secret_expires_at=(
                int(datetime.now(timezone.utc).timestamp()) - 60
                if state == "unregistered"
                else None
            ),
            token_endpoint=None if state == "blocked" else "https://idp.example/token",
        )
    )
    if state == "rejected":
        store.mark_refresh_rejected(identity, f"rt-{identity}")
        store_module._REFUSED_IN_PROCESS.clear()
    elif state == "refused":
        store.mark_refresh_rejected(identity, f"rt-{identity}")
        store._clear_refresh_rejected_unlocked(identity)


async def _sign_in_idc_from_the_card(store: TokenStore, monkeypatch) -> dict:
    """A Company SSO sign-in begun the way the dashboard card begins one: no ``replaces``."""
    service = KasLoginService(
        store,
        session=_FakeSession(
            [
                _FakeResp(
                    200, {"accessToken": "at-idc", "refreshToken": "rt-idc", "expiresIn": 3600}
                ),
                _FakeResp(
                    200,
                    {
                        "profiles": [
                            {"arn": "arn:aws:kiro:us-east-1:1:profile/p1", "profileName": "P1"}
                        ]
                    },
                ),
                _FakeResp(200, {"profiles": []}),
            ]
        ),
    )
    begin = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    return await service.poll_device(begin["login_id"])


@pytest.mark.parametrize("higher", ["external_idp", "builder_id"])
@pytest.mark.parametrize("state", ["lapsed", "rejected", "refused", "blocked", "unregistered"])
@pytest.mark.asyncio
async def test_a_new_sign_in_drops_an_unusable_slot_that_would_shadow_it(
    tmp_path, monkeypatch, higher, state
):
    """The store resolves by slot order, so a lapsed or refresh-refused
    higher slot kept winning over a Company SSO sign-in begun from the card, and
    the user read as signed out right after "Request approved". The service
    removes such a slot once the new credential lands, for every caller."""
    from kiro_crew.auth.whoami import resolve_signed_in

    store = TokenStore(tmp_path)
    _store_higher(store, higher, state)
    # A blocked slot still reads signed in, but its refresh fails. An unregistered
    # one cannot renew at all, so it reads signed out (``KasToken.is_usable``).
    assert (resolve_signed_in(store) is None) is (state != "blocked")
    result = await _sign_in_idc_from_the_card(store, monkeypatch)
    assert result["status"] == "authorized"
    signed_in = resolve_signed_in(store)
    assert signed_in is not None and signed_in.identity == "identity_center"
    assert result["replaced"] == [higher]
    assert store.load(higher) is None


@pytest.mark.parametrize("higher", ["external_idp", "builder_id"])
@pytest.mark.asyncio
async def test_a_new_sign_in_replaces_a_usable_higher_slot(tmp_path, monkeypatch, higher):
    """No caller begins one over a sign-in it can see, so a live slot landed while
    this sign-in waited: it is the older of the two."""
    from kiro_crew.auth.whoami import resolve_signed_in

    store = TokenStore(tmp_path)
    _store_higher(store, higher, "live")
    result = await _sign_in_idc_from_the_card(store, monkeypatch)
    assert result["status"] == "authorized"
    assert result["replaced"] == [higher]
    assert "code" not in result
    assert store.load(higher) is None
    assert resolve_signed_in(store).identity == "identity_center"


@pytest.mark.asyncio
async def test_a_new_sign_in_removes_every_slot_above_it(tmp_path, monkeypatch):
    from kiro_crew.auth.whoami import resolve_signed_in

    store = TokenStore(tmp_path)
    _store_higher(store, "external_idp", "lapsed")
    _store_higher(store, "builder_id", "live")
    service = KasLoginService(store, session=_FakeSession([_authorized_google()]))

    async def _fake_initiate(provider, *, session):
        return _device_auth()

    monkeypatch.setattr(device, "initiate_device_authorization", _fake_initiate)
    login_id = (await service.begin_device("google"))["login_id"]
    result = await service.poll_device(login_id)
    assert result["replaced"] == ["external_idp", "builder_id"]
    assert resolve_signed_in(store).identity == "social"


@pytest.mark.asyncio
async def test_a_new_sign_in_drops_a_slot_with_a_marker_from_before_this_change(
    tmp_path, monkeypatch
):
    """A bare refusal marker (what every install wrote so far) already makes the slot
    read signed out everywhere, so a new sign-in over it heals the vault."""
    from kiro_crew.auth.whoami import resolve_signed_in

    store = TokenStore(tmp_path)
    _store_higher(store, "builder_id", "live")
    store._refresh_rejected_path("builder_id").write_text(
        datetime.now(timezone.utc).isoformat(), encoding="utf-8"
    )
    assert resolve_signed_in(store) is None
    result = await _sign_in_idc_from_the_card(store, monkeypatch)
    assert result["replaced"] == ["builder_id"]
    assert resolve_signed_in(store).identity == "identity_center"


@pytest.mark.asyncio
async def test_a_new_sign_in_removes_a_higher_slot_whose_state_cannot_be_read(
    tmp_path, monkeypatch
):
    """An unreadable marker or entry says nothing about which sign-in is newer."""
    store = TokenStore(tmp_path)
    _store_higher(store, "builder_id", "rejected")
    store._refresh_rejected_path("builder_id").write_bytes(b"\xff\xfe")
    real_load = store.load
    monkeypatch.setattr(
        store, "load", lambda identity: None if identity == "builder_id" else real_load(identity)
    )
    result = await _sign_in_idc_from_the_card(store, monkeypatch)
    assert result["status"] == "authorized"
    assert "code" not in result
    assert real_load("builder_id") is None
    assert store.resolve().identity == "identity_center"


@pytest.mark.asyncio
async def test_a_higher_slot_that_cannot_be_removed_is_reported(tmp_path, monkeypatch):
    store = TokenStore(tmp_path)
    _store_higher(store, "builder_id", "live")

    def _refuse(identity):
        raise TokenStoreError("disk says no")

    monkeypatch.setattr(store, "delete", _refuse)
    result = await _sign_in_idc_from_the_card(store, monkeypatch)
    assert result["status"] == "authorized"
    assert result["code"] == "previous_identity_not_removed"
    assert store.load("identity_center") is not None


@pytest.mark.asyncio
async def test_a_new_sign_in_leaves_a_lower_slot_alone(tmp_path, monkeypatch):
    """A lapsed slot BELOW the new one shadows nothing, so it is not touched."""
    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at-soc",
            expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
            provider="Google",
            identity="social",
            profile_arn="arn:aws:profile/soc",
        )
    )
    result = await _sign_in_idc_from_the_card(store, monkeypatch)
    assert result["status"] == "authorized"
    assert "replaced" not in result
    assert store.load("social") is not None


@pytest.mark.parametrize(
    "body, rejected",
    [
        ('{"error": "invalid_grant"}', True),
        ("not json", True),
        ('{"error": "slow_down"}', False),
        ('{"error": "temporarily_unavailable", "error_description": "busy"}', False),
        ('["slow_down"]', True),
    ],
)
def test_a_throttled_refresh_is_not_read_as_a_refusal(body, rejected):
    """A 400 that asks the client to wait records no refusal, so a later sign-in
    does not read that renewable slot as signed out."""
    from kiro_crew.auth.refresh import RefreshRejected, _http_failure

    assert isinstance(_http_failure("SSO-OIDC", 400, body), RefreshRejected) is rejected
