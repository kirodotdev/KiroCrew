"""A Work account's token: its renewal keeps offline access, a switch changes its type.

The identity provider is the scripted fake session of ``test_kas_login_external_idp``,
so no request leaves the host.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from test_kas_login_external_idp import _DISCOVERY, _PROFILE_ARN, _FakeResp, _FakeSession

from kiro_crew.auth import refresh
from kiro_crew.auth.provider import KasAuthProvider
from kiro_crew.auth.refresh import RefreshError, RefreshRejected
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


class _Refusal(_FakeResp):
    """An error answer whose body reads as the JSON a provider sends."""

    async def text(self):
        return json.dumps(self._payload)


def _refusal(status: int, error: str) -> _Refusal:
    return _Refusal(status, {"error": error} if error else {})


async def _renew(tmp_path, posts, **token):
    """Renew through ``ensure_fresh``: its refusal marker and 30 s hold are part of it."""
    store = TokenStore(tmp_path)
    due = _token(expires_at=datetime.now(timezone.utc), **token)
    store.save(due)
    session = _FakeSession(posts=posts)

    async def ask():
        return await refresh.ensure_fresh(store, due, session=session)

    return store, session, ask


def _scopes(session) -> list[str | None]:
    return [form.get("scope") for _, form, _ in session.post_calls]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, error",
    [
        (400, "invalid_scope"),
        (403, "invalid_scope"),
        (400, "invalid_grant"),
        (400, ""),
        (403, ""),
    ],
)
async def test_a_provider_that_refuses_offline_access_is_asked_without_it(tmp_path, status, error):
    """The first refusal is neither held nor recorded: the second request decides."""
    answers = [_refusal(status, error), _FakeResp(200, {"access_token": "new"})]
    store, session, ask = await _renew(tmp_path, answers, scopes="openid")
    fresh = await ask()
    assert _scopes(session) == ["openid offline_access", "openid"]
    assert (fresh.access_token, fresh.refresh_token, fresh.scopes) == ("new", "rt", "openid")
    assert store.refresh_rejected("external_idp") is None
    assert refresh._held_failures == {}


@pytest.mark.asyncio
async def test_a_scope_refused_twice_keeps_the_sign_in_and_is_held(tmp_path):
    answers = [_refusal(400, "invalid_scope"), _refusal(400, "invalid_scope")]
    store, session, ask = await _renew(tmp_path, answers, scopes="openid")
    for _ in range(2):  # the second ask is answered from memory
        with pytest.raises(RefreshError) as caught:
            await ask()
        assert not isinstance(caught.value, RefreshRejected)
    assert _scopes(session) == ["openid offline_access", "openid"]
    assert store.refresh_rejected("external_idp") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes, calls", [("openid", 2), ("openid offline_access", 1), (None, 1)])
async def test_a_dead_sign_in_still_ends(tmp_path, scopes, calls):
    answers = [_refusal(400, "invalid_grant") for _ in range(calls)]
    store, session, ask = await _renew(tmp_path, answers, scopes=scopes)
    with pytest.raises(RefreshRejected):
        await ask()
    assert len(session.post_calls) == calls
    assert store.refresh_rejected("external_idp") is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, ends",
    [("slow_down", False), ("temporarily_unavailable", False), ("expired_token", True)],
)
async def test_an_answer_another_scope_cannot_change_starts_no_second_try(tmp_path, error, ends):
    """The first answer reaches the rules at once: a wait is held, an expiry ends the sign-in."""
    store, session, ask = await _renew(tmp_path, [_refusal(400, error)], scopes="openid")
    for _ in range(2):  # the second ask reaches no provider
        with pytest.raises(RefreshError) as caught:
            await ask()
        assert isinstance(caught.value, RefreshRejected) is ends
    assert _scopes(session) == ["openid offline_access"]
    assert (store.refresh_rejected("external_idp") is not None) is ends


@pytest.mark.asyncio
async def test_an_answer_without_a_scope_stores_the_scope_that_was_sent(tmp_path):
    answers = [_FakeResp(200, {"access_token": "new"})]
    store, _, ask = await _renew(tmp_path, answers, scopes="openid")
    assert (await ask()).scopes == "openid offline_access"
    stored = store.load("external_idp")
    assert stored is not None and stored.scopes == "openid offline_access"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503])
async def test_a_busy_provider_is_not_asked_a_second_time(tmp_path, status):
    store, session, ask = await _renew(
        tmp_path, [_refusal(status, "invalid_scope")], scopes="openid"
    )
    with pytest.raises(RefreshError) as caught:
        await ask()
    assert not isinstance(caught.value, RefreshRejected)
    assert _scopes(session) == ["openid offline_access"]
    assert store.refresh_rejected("external_idp") is None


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
