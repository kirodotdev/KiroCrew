"""A Work account's token: its renewal keeps offline access, a switch changes its type.

The identity provider is the scripted fake session of ``test_kas_login_external_idp``,
so no request leaves the host.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from test_kas_login_external_idp import _DISCOVERY, _PROFILE_ARN, _FakeResp, _FakeSession

from kiro_crew.auth import refresh
from kiro_crew.auth.provider import KasAuthProvider
from kiro_crew.auth.refresh import RefreshRejected
from kiro_crew.auth.store import KasToken, TokenStore


def _token(**kw) -> KasToken:
    fields = dict(
        access_token="old",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider="ExternalIdp",
        identity="external_idp",
        refresh_token="rt",
        profile_arn=_PROFILE_ARN,
        auth_method="external_idp",
        client_id="cid",
        token_endpoint=_DISCOVERY["token_endpoint"],
        scopes="openid offline_access",
    )
    fields.update(kw)
    return KasToken(**fields)


# ---- renewal keeps offline access ----------------------------------------------


@pytest.mark.asyncio
async def test_renewal_asks_for_offline_access_the_provider_did_not_name():
    """The answer names only the access token's scope; the next renewal still asks."""
    answers = [
        _FakeResp(200, {"access_token": f"at{n}", "refresh_token": f"rt{n}", "scope": "openid"})
        for n in (1, 2)
    ]
    session = _FakeSession(posts=answers)
    first = await refresh._refresh(_token(), session=session)
    second = await refresh._refresh(first, session=session)
    assert [form["scope"] for _, form, _ in session.post_calls] == ["openid offline_access"] * 2
    assert second.refresh_token == "rt2"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["invalid_scope", "invalid_grant"])
async def test_a_provider_that_refuses_offline_access_is_asked_without_it(error):
    session = _FakeSession(
        posts=[_FakeResp(400, {"error": error}), _FakeResp(200, {"access_token": "new"})]
    )
    fresh = await refresh._refresh(_token(scopes="openid"), session=session)
    assert [form["scope"] for _, form, _ in session.post_calls] == [
        "openid offline_access",
        "openid",
    ]
    assert (fresh.access_token, fresh.refresh_token, fresh.scopes) == ("new", "rt", "openid")


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes, calls", [("openid", 2), ("openid offline_access", 1), (None, 1)])
async def test_a_dead_renewal_is_still_refused(scopes, calls):
    session = _FakeSession(posts=[_FakeResp(400, {"error": "invalid_grant"})] * calls)
    with pytest.raises(RefreshRejected):
        await refresh._refresh(_token(scopes=scopes), session=session)
    assert len(session.post_calls) == calls


# ---- a switch away from a Work account -----------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "auth_method, sent", [("external_idp", "external_idp"), (None, "acp_callback")]
)
async def test_the_engine_is_always_told_the_token_type(tmp_path, auth_method, sent):
    """An answer without one leaves the engine on the previous account's type."""
    store = TokenStore(tmp_path)
    identity = "external_idp" if auth_method else "social"
    store.save(_token(identity=identity, provider="Google", auth_method=auth_method))
    answer = await KasAuthProvider(store, allow_env_api_key=False).get_access_token_callback()
    assert answer["authMethod"] == sent
