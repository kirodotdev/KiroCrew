"""An Identity Center sign-in on Amazon's own start URL is sent to the engine as ``Internal``.

The engine reads an organization's settings (and then applies its MCP registry)
for a sign-in the host calls ``Enterprise``, and makes no such read for one it
calls ``Internal``. kiro-cli answers ``_kiro/auth/getAccessToken`` with
``Internal`` for Amazon's start URL; the vault stores ``Enterprise`` for every
Identity Center sign-in. These tests pin that Crew sends ``Internal`` for that
one start URL on every engine-facing read, that a look-alike never does, and
that every other sign-in is answered as it was.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew.auth import provider as provider_mod
from kiro_crew.auth.login.endpoints import AMZN_START_URL
from kiro_crew.auth.provider import BUILDER_ID_PROFILE_ARN, KasAuthProvider
from kiro_crew.auth.service import _canonical_start_url
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.auth.whoami import START_URL_EXTRA_KEY

pytestmark = pytest.mark.asyncio

_ARN = "arn:aws:codewhisperer:us-east-1:111122223333:profile/ORG"
_UNSET = object()


def _token(
    identity: str = "identity_center",
    provider: str = "Enterprise",
    *,
    start_url: object = _UNSET,
    profile: str | None = _ARN,
    auth_method: str | None = None,
) -> KasToken:
    token = KasToken(
        access_token=f"at-{identity}",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider=provider,
        identity=identity,
        refresh_token=f"rt-{identity}",
        profile_arn=profile,
        auth_method=auth_method,
        client_id="cid",
        client_secret="csecret",
    )
    if start_url is not _UNSET:
        token.extra[START_URL_EXTRA_KEY] = start_url
    return token


def _provider(tmp_path: Path, monkeypatch, token: KasToken) -> tuple[KasAuthProvider, TokenStore]:
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    store = TokenStore(tmp_path)
    store.save(token)
    return KasAuthProvider(store, allow_env_api_key=False), store


async def _three_answers(provider: KasAuthProvider) -> list[object]:
    """The ``provider`` value of each engine-facing read, in a fixed order."""
    peek = provider.read_token()
    credential = await provider.resolve_request_credential()
    callback = await provider.get_access_token_callback()
    assert peek is not None
    return [peek["provider"], credential["provider"], callback.get("provider")]


async def test_amazon_start_url_is_sent_as_internal_on_every_read(tmp_path: Path, monkeypatch):
    provider, store = _provider(tmp_path, monkeypatch, _token(start_url=AMZN_START_URL))
    assert await _three_answers(provider) == ["Internal", "Internal", "Internal"]
    callback = await provider.get_access_token_callback()
    assert callback["profileArn"] == _ARN
    assert callback["accessToken"] == "at-identity_center"
    assert "refreshToken" not in callback
    # Only the answer changes: the vault still holds the class the sign-in stored.
    stored = store.resolve()
    assert stored is not None and stored.provider == "Enterprise"


async def test_another_company_stays_enterprise_on_every_read(tmp_path: Path, monkeypatch):
    token = _token(start_url="https://example-corp.awsapps.com/start")
    provider, _store = _provider(tmp_path, monkeypatch, token)
    assert await _three_answers(provider) == ["Enterprise", "Enterprise", "Enterprise"]


@pytest.mark.parametrize(
    "typed",
    [
        AMZN_START_URL,
        AMZN_START_URL + "/",
        AMZN_START_URL + "/#/",
        AMZN_START_URL + "#/",
        "  " + AMZN_START_URL + "  ",
        AMZN_START_URL.replace("https://amzn", "HTTPS://AMZN"),
        AMZN_START_URL.removeprefix("https://").upper().replace("/START", "/start"),
        AMZN_START_URL.removeprefix("https://").removesuffix("/start"),
    ],
)
async def test_the_form_the_sign_in_stores_for_amazons_portal_is_internal(typed):
    """What a person types is stored in Crew's canonical form, and that form matches."""
    stored = _canonical_start_url(typed)
    assert stored == AMZN_START_URL
    assert provider_mod.kas_provider(_token(start_url=stored)) == "Internal"


@pytest.mark.parametrize(
    "start_url",
    [
        # A look-alike host.
        "https://amzn.awsapps.com.evil.example/start",
        "https://amzn.awsapps.com.start",
        "https://amzn.awsapps.com.start/start",
        "https://xamzn.awsapps.com/start",
        "https://amzn.awsapps.co/start",
        "https://evil.example/amzn.awsapps.com/start",
        "https://evil.example/#" + AMZN_START_URL,
        "https://evil.example/?next=" + AMZN_START_URL,
        "https://amzn.awsapps.com@evil.example/start",
        "https://amzn.awsapps.com:443/start",
        "http://amzn.awsapps.com/start",
        # Amazon's host, but not the stored form of its portal.
        AMZN_START_URL + "/",
        AMZN_START_URL + "#/",
        AMZN_START_URL + "/extra",
        AMZN_START_URL + "-other",
        AMZN_START_URL + "x",
        AMZN_START_URL + "?x=1",
        " " + AMZN_START_URL,
        AMZN_START_URL.upper(),
        AMZN_START_URL.replace("/start", "/START"),
        "https://amzn.awsapps.com",
        # Another organization, and nothing recorded.
        "https://example-corp.awsapps.com/start",
        "https://d-906679a6f2.awsapps.com/start",
        "",
        None,
        ["https://amzn.awsapps.com/start"],
        _UNSET,
    ],
)
async def test_any_other_recorded_start_url_stays_enterprise(start_url):
    assert provider_mod.kas_provider(_token(start_url=start_url)) == "Enterprise"


async def test_an_extra_that_is_not_a_mapping_stays_enterprise():
    token = _token()
    token.extra = [AMZN_START_URL]  # type: ignore[assignment]
    assert provider_mod.kas_provider(token) == "Enterprise"


@pytest.mark.parametrize(
    ("identity", "stored_provider"),
    [
        ("builder_id", "BuilderId"),
        ("social", "Google"),
        ("social", "Github"),
        ("external_idp", "ExternalIdp"),
        ("social", "ApiKey"),  # the shape KasAuthProvider.current builds for KIRO_API_KEY
        ("identity_center", "Internal"),
        ("identity_center", ""),
    ],
)
async def test_only_an_enterprise_identity_center_sign_in_is_relabelled(identity, stored_provider):
    """Amazon's start URL on any other sign-in changes nothing."""
    token = _token(identity, stored_provider, start_url=AMZN_START_URL)
    assert provider_mod.kas_provider(token) == stored_provider


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        (
            _token("builder_id", "BuilderId", profile=None),
            {
                "accessToken": "at-builder_id",
                "profileArn": BUILDER_ID_PROFILE_ARN,
                "provider": "BuilderId",
                "authMethod": "acp_callback",
            },
        ),
        (
            _token("social", "Google"),
            {
                "accessToken": "at-social",
                "profileArn": _ARN,
                "provider": "Google",
                "authMethod": "acp_callback",
            },
        ),
        (
            _token("social", "Github"),
            {
                "accessToken": "at-social",
                "profileArn": _ARN,
                "provider": "Github",
                "authMethod": "acp_callback",
            },
        ),
        (
            _token("external_idp", "ExternalIdp", profile=None, auth_method="external_idp"),
            {
                "accessToken": "at-external_idp",
                "provider": "ExternalIdp",
                "authMethod": "external_idp",
            },
        ),
        (
            _token(start_url="https://example-corp.awsapps.com/start"),
            {
                "accessToken": "at-identity_center",
                "profileArn": _ARN,
                "provider": "Enterprise",
                "authMethod": "acp_callback",
            },
        ),
        (
            _token(),
            {
                "accessToken": "at-identity_center",
                "profileArn": _ARN,
                "provider": "Enterprise",
                "authMethod": "acp_callback",
            },
        ),
    ],
    ids=["builder_id", "google", "github", "external_idp", "other_company", "no_start_url"],
)
async def test_every_other_sign_in_is_answered_as_before(
    tmp_path: Path, monkeypatch, token, expected
):
    # Built when the module was collected: a run that reaches this test an hour later would
    # find it expired and refresh it over the network.
    token.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    if token.identity == "external_idp":
        token.token_endpoint = "https://idp.example/token"
    provider, _store = _provider(tmp_path, monkeypatch, token)
    callback = await provider.get_access_token_callback()
    callback.pop("expiresAt")
    assert callback == expected
    assert provider.read_token() == {
        "authMethod": token.auth_method,
        "provider": token.provider,
    }
    credential = await provider.resolve_request_credential()
    assert credential == {
        "accessToken": expected["accessToken"],
        "profileArn": expected.get("profileArn"),
        "provider": token.provider,
    }


async def test_an_api_key_sign_in_is_answered_as_before(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KIRO_API_KEY", "key-value")
    provider = KasAuthProvider(TokenStore(tmp_path))
    callback = await provider.get_access_token_callback()
    callback.pop("expiresAt")
    assert callback == {
        "accessToken": "key-value",
        "provider": "ApiKey",
        "authMethod": "acp_callback",
    }
    credential = await provider.resolve_request_credential()
    assert credential == {"accessToken": "key-value", "profileArn": None, "provider": "ApiKey"}
